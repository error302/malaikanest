from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.orders.models import Cart, CartItem, Order
from apps.orders.services import CheckoutInProgress, OrderService
from apps.payments.models import Payment
from apps.products.models import Category, Inventory, Product


class CheckoutCartLifecycleTests(TestCase):
    def setUp(self):
        category = Category.objects.create(name="Baby", slug="baby-payment-test")
        self.product = Product.objects.create(
            category=category, name="Blanket", slug="blanket-payment-test",
            price=Decimal("300"), status="published", is_active=True, stock=6,
        )
        self.inventory = Inventory.objects.create(product=self.product, quantity=6)
        self.cart = Cart.objects.create()
        self.line = CartItem.objects.create(cart=self.cart, product=self.product, quantity=2)
        self.order = self.checkout()

    def checkout(self):
        return OrderService.process_checkout(cart=self.cart, payment_method="mpesa")

    def mark_payment_confirmed(self):
        self.order.transition_to(Order.STATUS_PAID, publish=False)
        Payment.objects.create(
            order=self.order, amount=self.order.total, payment_method="mpesa",
            status="completed", completed_at=timezone.now(),
        )

    def test_pending_checkout_preserves_cart_and_blocks_duplicate_checkout(self):
        self.assertEqual(self.cart.items.get().quantity, 2)
        with self.assertRaises(CheckoutInProgress):
            self.checkout()
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.reserved, 2)

    def test_cancellation_releases_stock_and_allows_new_checkout(self):
        OrderService.cancel_order(self.order)
        self.inventory.refresh_from_db()
        self.assertEqual((self.inventory.quantity, self.inventory.reserved), (6, 0))
        self.assertEqual(self.cart.items.get().quantity, 2)
        self.assertNotEqual(self.checkout().pk, self.order.pk)

    def test_verified_payment_removes_only_purchased_quantity_once(self):
        other_cart = Cart.objects.create()
        CartItem.objects.create(cart=other_cart, product=self.product, quantity=2)
        OrderService.process_checkout(cart=other_cart, payment_method="mpesa")
        CartItem.objects.filter(pk=self.line.pk).update(quantity=3)

        with self.assertRaises(ValueError):
            OrderService.settle_paid_checkout(self.order.pk)
        self.mark_payment_confirmed()
        self.assertEqual(OrderService.settle_paid_checkout(self.order.pk), "success")
        self.assertEqual(OrderService.settle_paid_checkout(self.order.pk), "already settled")
        self.inventory.refresh_from_db()
        self.assertEqual((self.inventory.quantity, self.inventory.reserved), (4, 2))
        self.assertEqual(self.cart.items.get().quantity, 1)
        self.assertEqual(other_cart.items.get().quantity, 2)

    def test_removed_and_readded_line_survives_payment(self):
        self.line.delete()
        replacement = CartItem.objects.create(cart=self.cart, product=self.product, quantity=1)
        self.mark_payment_confirmed()
        OrderService.settle_paid_checkout(self.order.pk)
        self.assertEqual(self.cart.items.get(), replacement)


    def test_authoritative_mpesa_verification_settles_new_checkout(self):
        from apps.payments.mpesa_verification import verify_payment

        payment = Payment.objects.create(
            order=self.order, amount=self.order.total, payment_method="mpesa",
            mpesa_checkout_request_id="TEST-CHECKOUT", mpesa_merchant_request_id="TEST-MERCHANT",
            mpesa_sent_amount=int(self.order.total), mpesa_next_query_at=timezone.now(),
        )
        with patch("apps.payments.mpesa_verification.query_provider", return_value={
            "ResponseCode": "0", "ResultCode": "0",
            "CheckoutRequestID": payment.checkout_request_id,
            "MerchantRequestID": payment.mpesa_merchant_request_id,
        }) as query:
            self.assertEqual(verify_payment(payment.pk), "completed")
            self.assertEqual(verify_payment(payment.pk), "already completed")
        query.assert_called_once()
        self.assertFalse(self.cart.items.exists())
        self.inventory.refresh_from_db()
        self.assertEqual((self.inventory.quantity, self.inventory.reserved), (4, 0))
