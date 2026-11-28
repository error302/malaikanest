"""Receipt integrity codes and authoritative verification."""

from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.orders.models import Invoice, Order
from apps.orders.receipts import issue_receipt, short_code, short_fingerprint, token_digest
from apps.payments.models import Payment


class ReceiptFingerprintTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="receipt-fp@example.com", password="test-password", phone_number="+254700000009"
        )
        self.order = Order.objects.create(
            user=self.user, total=Decimal("1299.00"), subtotal=Decimal("1299.00"),
            status="paid", paid_at=timezone.now(), payment_method="mpesa",
            receipt_number="MN-FP-001",
        )
        Payment.objects.create(
            order=self.order, amount=Decimal("1299.00"), status="completed",
            completed_at=timezone.now(), payment_method="mpesa",
        )

    def test_issued_receipt_has_unique_fingerprint_and_printed_codes(self):
        with patch("apps.orders.receipts.secrets.token_urlsafe", return_value="a" * 43):
            invoice = issue_receipt(self.order)
        self.assertIsNotNone(invoice)
        self.assertEqual(len(invoice.receipt_fingerprint), 64)
        self.assertEqual(invoice.receipt_token_hash, token_digest("a" * 43))
        pdf = bytes(invoice.receipt_pdf)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertIn(short_code(invoice.receipt_token_hash).encode(), pdf)
        self.assertIn(short_fingerprint(invoice.receipt_fingerprint).encode(), pdf)

    def test_staff_verification_shows_authoritative_fingerprint(self):
        from rest_framework.test import APIClient

        with patch("apps.orders.receipts.secrets.token_urlsafe", return_value="b" * 43):
            invoice = issue_receipt(self.order)
        staff = get_user_model().objects.create_superuser(
            email="fp-admin@example.com", password="test-password", phone_number="+254700000124"
        )
        client = APIClient()
        client.force_authenticate(staff)
        response = client.post(
            "/api/v1/orders/admin/receipts/verify/", {"verification_code": "b" * 43}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["verified"])
        self.assertEqual(response.data["fingerprint"], short_fingerprint(invoice.receipt_fingerprint))
        self.assertEqual(response.data["receipt_number"], invoice.invoice_number)

    def test_unpaid_order_never_gets_a_fingerprint(self):
        unpaid = Order.objects.create(
            user=self.user, total=Decimal("500.00"), status="pending", payment_method="mpesa"
        )
        self.assertIsNone(issue_receipt(unpaid))
        self.assertFalse(Invoice.objects.filter(order=unpaid).exists())
