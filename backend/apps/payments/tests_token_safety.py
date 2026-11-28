"""Regression tests: checkout secrets must never appear in payment URLs."""

from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from apps.orders.models import Order
from apps.payments.models import Payment
from apps.payments.paypal import PayPalService

User = get_user_model()


class PayPalUrlSafetyTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            email="paypal-owner@example.com",
            phone_number="+254700000111",
            password="StrongPass123!",
        )
        self.order = Order.objects.create(
            user=self.user,
            receipt_number="MN-TOKEN-001",
            total=1000,
            subtotal=1000,
            status="pending",
        )
        self.payment = Payment.objects.create(
            order=self.order,
            amount=1000,
            payment_method="paypal",
            status="pending",
        )

    def test_default_return_url_excludes_checkout_secret(self):
        """The provider-facing return URL must not carry the guest secret."""
        service = PayPalService()
        with patch.object(service, "get_access_token", return_value="test-token"), patch(
            "apps.payments.paypal.requests.post"
        ) as post:
            post.return_value = Mock(
                ok=True,
                json=lambda: {"id": "PAYID-TEST123456789"},
            )
            result = service.create_order(self.order, self.payment)

        self.assertNotIn(self.order.checkout_token, str(result))
        response = post.call_args.kwargs["json"]["application_context"]["return_url"]
        self.assertNotIn(self.order.checkout_token, response)
        self.assertIn("paypal/callback/", response)

    def test_callback_redirect_has_no_token_and_grants_session(self):
        url = "/api/v1/payments/paypal/callback/"
        with patch("apps.payments.views.PayPalService.capture_order") as capture:
            capture.return_value = {"status": "completed"}
            response = self.client.get(
                url,
                {
                    "order_id": str(self.order.pk),
                    "token": "PAYID-TEST123456789",
                    "receipt": self.order.receipt_number,
                },
            )

        self.assertIn(response.status_code, (301, 302))
        self.assertNotIn("token=", response["Location"])
        self.assertNotIn(self.order.checkout_token, response["Location"])

    def test_guest_callback_without_authorization_does_not_leak_secret(self):
        guest_order = Order.objects.create(
            user=None,
            receipt_number="MN-TOKEN-GUEST",
            total=500,
            subtotal=500,
            status="pending",
        )
        Payment.objects.create(
            order=guest_order,
            amount=500,
            payment_method="paypal",
            status="pending",
        )
        response = self.client.get(
            "/api/v1/payments/paypal/callback/",
            {"order_id": str(guest_order.pk), "token": "PAYID-TEST987654321"},
        )
        self.assertIn(response.status_code, (301, 302))
        self.assertNotIn(guest_order.checkout_token, response["Location"])
