from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.email_service import EmailService
from apps.orders.invoice import generate_invoice_pdf, save_invoice_pdf
from apps.orders.models import Invoice, Order
from apps.payments.models import Payment


class ReceiptPaymentGateTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="receipt-test@example.com", password="test-password", phone_number="+254700000001"
        )
        self.order = Order.objects.create(user=self.user, total=Decimal("100.00"), status="pending", payment_method="mpesa")
        self.payment = Payment.objects.create(order=self.order, amount=Decimal("100.00"), status="initiated")

    def test_unpaid_order_cannot_generate_receipt_or_send_paid_email(self):
        self.assertEqual(generate_invoice_pdf(self.order), (None, None))
        self.assertIsNone(save_invoice_pdf(self.order))
        self.assertFalse(Invoice.objects.filter(order=self.order).exists())
        with patch.object(EmailService, "send") as send:
            self.assertFalse(EmailService.send_payment_confirmation(self.order)[0])
            self.assertFalse(EmailService.send_invoice(self.order)[0])
            send.assert_not_called()

    def test_paid_order_requires_matching_completed_payment(self):
        self.order.status = "paid"
        self.order.paid_at = timezone.now()
        self.order.save(update_fields=["status", "paid_at"])
        self.assertEqual(generate_invoice_pdf(self.order), (None, None))
        self.payment.status = "completed"
        self.payment.completed_at = timezone.now()
        self.payment.amount = Decimal("99.00")
        self.payment.save(update_fields=["status", "amount", "completed_at"])
        self.assertEqual(generate_invoice_pdf(self.order), (None, None))
        self.payment.amount = Decimal("100.00")
        self.payment.save(update_fields=["amount"])
        pdf, _ = generate_invoice_pdf(self.order)
        self.assertTrue(pdf.startswith(b"%PDF"))

    def test_receipt_from_another_order_is_not_emailed(self):
        other = Order.objects.create(user=self.user, total=Decimal("100.00"))
        invoice = Invoice.objects.create(order=other, invoice_number="OTHER-ORDER")
        self.order.status = "paid"
        self.order.paid_at = timezone.now()
        self.order.save(update_fields=["status", "paid_at"])
        self.payment.status = "completed"
        self.payment.completed_at = timezone.now()
        self.payment.save(update_fields=["status", "completed_at"])
        with patch.object(EmailService, "send") as send:
            self.assertFalse(EmailService.send_invoice(self.order, invoice)[0])
            self.assertFalse(EmailService.send_payment_confirmation(self.order, invoice)[0])
            send.assert_not_called()

    def test_other_customer_cannot_access_paid_receipt(self):
        self.order.status = "paid"
        self.order.paid_at = timezone.now()
        self.order.save(update_fields=["status", "paid_at"])
        self.payment.status = "completed"
        self.payment.completed_at = timezone.now()
        self.payment.save(update_fields=["status", "completed_at"])
        other = get_user_model().objects.create_user(
            email="other-receipt@example.com", password="test-password", phone_number="+254700000002"
        )
        client = APIClient()
        client.force_authenticate(other)
        self.assertEqual(client.get(f"/api/v1/orders/orders/{self.order.pk}/invoice/").status_code, 404)

    def test_staff_cannot_download_or_resend_unpaid_invoice(self):
        from apps.orders.admin_views import InvoiceDownloadView, InvoiceResendView
        from rest_framework.test import APIRequestFactory, force_authenticate
        staff = get_user_model().objects.create_user(
            email="staff-receipt@example.com", password="test-password", phone_number="+254700000003", is_staff=True
        )
        invoice = Invoice.objects.create(order=self.order, invoice_number="TEST-STAFF")
        factory = APIRequestFactory()
        for view, method in ((InvoiceDownloadView, factory.get), (InvoiceResendView, factory.post)):
            request = method("/receipt/")
            force_authenticate(request, user=staff)
            with patch("apps.orders.tasks.resend_invoice_email.delay") as send:
                response = view.as_view()(request, invoice_id=invoice.pk)
                self.assertEqual(response.status_code, 403)
                send.assert_not_called()

    def test_private_receipt_is_immutable_and_verification_is_staff_only(self):
        from django.core.cache import cache
        from django.urls import reverse
        from apps.orders.receipts import issue_receipt, token_digest

        cache.clear()
        self.order.status = Order.STATUS_PAID
        self.order.paid_at = timezone.now()
        self.order.save(update_fields=["status", "paid_at"])
        self.payment.status = "completed"
        self.payment.completed_at = timezone.now()
        self.payment.save(update_fields=["status", "completed_at"])
        token = "a" * 43
        with patch("apps.orders.receipts.secrets.token_urlsafe", return_value=token):
            receipt = issue_receipt(self.order)
        self.assertTrue(bytes(receipt.receipt_pdf).startswith(b"%PDF"))
        self.assertFalse(receipt.pdf_file)
        self.assertEqual(receipt.receipt_token_hash, token_digest(token))
        self.assertEqual(bytes(issue_receipt(self.order).receipt_pdf), bytes(receipt.receipt_pdf))

        # The old public page no longer returns receipt data.
        public_url = reverse("storefront:receipt_verify")
        response = self.client.post(public_url, {"verification_code": token})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(receipt.invoice_number, response.content.decode("utf-8"))
        self.assertIn("no-store", response.headers["Cache-Control"])

        admin_url = "/api/v1/orders/admin/receipts/verify/"
        # Anonymous and ordinary customers cannot use the staff endpoint.
        self.assertIn(self.client.post(admin_url, {"verification_code": token}, format="json").status_code, (401, 403))
        customer = APIClient()
        customer.force_authenticate(self.user)
        self.assertEqual(customer.post(admin_url, {"verification_code": token}, format="json").status_code, 403)

        staff = get_user_model().objects.create_superuser(
            email="receipt-verify-admin@example.com", password="test-password", phone_number="+254700000005"
        )
        manager = APIClient()
        manager.force_authenticate(staff)
        result = manager.post(admin_url, {"verification_code": token}, format="json")
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.data["verified"])
        self.assertEqual(result.data["receipt_number"], receipt.invoice_number)
        self.assertEqual(result.data["order_number"], self.order.receipt_number)
        self.assertEqual(manager.post(admin_url, {"verification_code": "b" * 43}, format="json").status_code, 404)

        download_url = reverse("storefront:order_receipt", args=[self.order.receipt_number])
        self.assertEqual(self.client.get(download_url).status_code, 404)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(download_url).content, bytes(receipt.receipt_pdf))
        Invoice.objects.filter(pk=receipt.pk).update(receipt_pdf=b"changed")
        self.assertEqual(self.client.get(download_url).status_code, 404)

        self.order.status = Order.STATUS_REFUNDED
        self.order.save(update_fields=["status"])
        result = manager.post(admin_url, {"verification_code": token}, format="json")
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.data["verified"])
        self.assertIn("refunded", result.data["detail"])

    def test_manager_cannot_turn_unconfirmed_orders_into_sales(self):
        from django.urls import reverse

        staff = get_user_model().objects.create_superuser(
            email="sale-admin@example.com", password="test-password", phone_number="+254700000004"
        )
        client = APIClient()
        client.force_authenticate(staff)
        status_url = reverse("admin-orders-update-status", args=[self.order.pk])
        detail_url = reverse("admin-orders-detail", args=[self.order.pk])
        response = client.patch(status_url, {"status": "paid"}, format="json")
        self.assertEqual(response.status_code, 400)
        response = client.patch(detail_url, {"status": "paid", "total": "0.01"}, format="json")
        self.assertEqual(response.status_code, 405)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_PENDING)
        self.assertEqual(self.order.total, Decimal("100.00"))
        self.assertIsNone(self.order.paid_at)

    def test_unpaid_owner_cannot_download_cached_invoice(self):
        Invoice.objects.create(order=self.order, invoice_number="TEST-UNPAID")
        client = APIClient()
        client.force_authenticate(self.user)
        response = client.get(f"/api/v1/orders/orders/{self.order.pk}/invoice/")
        self.assertEqual(response.status_code, 403)


class GuestPaymentAuthorizationTests(TestCase):
    def test_public_order_reference_cannot_authorize_payment_actions(self):
        from django.contrib.auth.models import AnonymousUser
        from rest_framework.request import Request
        from rest_framework.parsers import JSONParser
        from rest_framework.test import APIRequestFactory
        from apps.payments.views import resolve_order_for_request

        order = Order.objects.create(total=Decimal("100.00"), guest_email="guest@example.com")
        factory = APIRequestFactory()
        request = Request(factory.post("/payment/", {"receipt_number": order.receipt_number}, format="json"), parsers=[JSONParser()])
        request.user = AnonymousUser()
        self.assertIsNone(resolve_order_for_request(request, order.pk))
        request = Request(factory.post("/payment/", {"checkout_token": order.checkout_token}, format="json"), parsers=[JSONParser()])
        request.user = AnonymousUser()
        self.assertEqual(resolve_order_for_request(request, order.pk), order)
