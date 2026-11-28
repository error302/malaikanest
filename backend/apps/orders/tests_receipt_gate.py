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
