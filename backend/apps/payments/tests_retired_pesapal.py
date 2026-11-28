from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from apps.orders.models import Order
from apps.payments.models import Payment
from apps.payments.tasks import reconcile_payments_task


class RetiredPesapalTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            "retired-provider@example.test", "+254701999006",
        )
        self.client = APIClient()

    def test_old_provider_routes_are_unavailable(self):
        for prefix in ("/api/payments/", "/api/v1/payments/"):
            for action in ("initiate", "callback", "ipn"):
                with self.subTest(prefix=prefix, action=action):
                    self.assertEqual(self.client.get(f"{prefix}pesapal/{action}/").status_code, 404)

    def test_order_checkout_and_payment_api_reject_retired_method(self):
        self.client.force_authenticate(self.user)
        checkout = self.client.post(
            "/api/v1/orders/cart/checkout/", {"payment_method": "pesapal"}, format="json",
        )
        self.assertEqual(checkout.status_code, 400)
        self.assertFalse(Order.objects.exists())

        order = Order.objects.create(user=self.user, total=Decimal("850.00"))
        payment = self.client.post(
            "/api/v1/payments/initiate/",
            {"order_id": str(order.pk), "payment_method": "pesapal"},
            format="json",
        )
        self.assertEqual(payment.status_code, 400)
        self.assertFalse(Payment.objects.exists())

    def test_reconciliation_queues_mpesa_and_preserves_old_records(self):
        old_order = Order.objects.create(user=self.user, total=Decimal("850.00"), payment_method="pesapal")
        old = Payment.objects.create(
            order=old_order, amount=old_order.total, payment_method="pesapal",
            status="initiated", pesapal_tracking_id="legacy-record",
        )
        mpesa_order = Order.objects.create(user=self.user, total=Decimal("950.00"), payment_method="mpesa")
        mpesa = Payment.objects.create(
            order=mpesa_order, amount=mpesa_order.total, payment_method="mpesa",
            status="initiated", mpesa_checkout_request_id="local-mpesa-reconcile",
        )
        with patch("apps.payments.mpesa_verification.schedule_verification") as schedule:
            self.assertEqual(reconcile_payments_task(stale_minutes=-1), "queued 1")
        self.assertEqual([queryset.get().pk for (queryset,), _ in schedule.call_args_list], [mpesa.pk])
        old.refresh_from_db()
        self.assertEqual(old.status, "initiated")
        self.assertEqual(old.pesapal_tracking_id, "legacy-record")
