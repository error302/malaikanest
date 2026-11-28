import re
import smtplib
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.services import AuthService
from apps.orders.models import Order

from .models import EmailLog, TransactionalEmail
from .transactional_email import deliver, process_due, queue


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class TransactionalEmailTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            "customer@example.test", "+254701000778", first_name="Ruth",
        )

    def test_verification_preview_is_read_only_and_welcome_is_sent_once(self):
        self.assertTrue(AuthService.start_email_verification(self.user))
        self.user.refresh_from_db()
        generation = self.user.verification_token
        self.assertEqual(process_due(), ["sent"])
        message, = mail.outbox
        token = re.search(r"/verify-email/#([A-Za-z0-9_.-]+)", message.body)[1]
        self.assertNotEqual(token, generation)
        with self.assertRaises(ValueError):
            AuthService.verify_email(generation)
        client = Client(enforce_csrf_checks=True)
        path = reverse("storefront:verify_email")
        preview = client.get(path)
        self.assertEqual(preview.status_code, 200)
        self.assertNotIn(token, preview.content.decode())
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_email_verified)
        self.assertEqual(client.post(path, {"token": token}).status_code, 403)
        csrf = client.cookies["csrftoken"].value
        self.assertEqual(client.post(path, {"token": token, "csrfmiddlewaretoken": csrf}).status_code, 200)
        self.assertEqual(client.post(path, {"token": token, "csrfmiddlewaretoken": csrf}).status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_email_verified)
        self.assertFalse(self.user.is_staff)
        self.assertIsNone(self.user.verification_token)
        self.assertEqual(process_due(), ["sent"])
        self.assertEqual(process_due(), [])
        self.assertEqual(len(mail.outbox), 2)

    def test_resend_supersedes_the_previous_verification_message(self):
        AuthService.start_email_verification(self.user)
        self.user.refresh_from_db()
        old_token = AuthService.email_verification_token(self.user)
        AuthService.start_email_verification(self.user)
        self.assertEqual(TransactionalEmail.objects.count(), 1)
        get_user_model().objects.filter(pk=self.user.pk).update(
            verification_token_expires=timezone.now() + timedelta(hours=23),
        )
        AuthService.start_email_verification(self.user)
        with self.assertRaises(ValueError):
            AuthService.verify_email(old_token)
        self.assertCountEqual(process_due(), ["failed", "sent"])
        self.assertEqual(len(mail.outbox), 1)

    def test_order_creation_queues_once_and_unpaid_order_cannot_send_paid_receipt(self):
        order = Order.objects.create(user=self.user, total=550)
        event = queue("order_confirmation", order.pk)
        self.assertEqual(TransactionalEmail.objects.count(), 1)
        self.assertEqual(deliver(event.pk), "sent")
        self.assertEqual(deliver(event.pk), "sent")
        blocked = queue("payment_confirmation", order.pk)
        self.assertEqual(deliver(blocked.pk), "failed")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(EmailLog.objects.filter(success=True).count(), 1)

    def test_delivery_recovers_from_explicit_rejection_without_retrying_ambiguous_delivery(self):
        AuthService.start_email_verification(self.user)
        event = TransactionalEmail.objects.get()
        with patch("apps.core.email_service.EmailMultiAlternatives.send", side_effect=smtplib.SMTPDataError(451, b"temp")):
            self.assertEqual(deliver(event.pk), "pending")
        self.assertEqual(process_due(), [])
        TransactionalEmail.objects.filter(pk=event.pk).update(next_attempt_at=timezone.now() - timedelta(seconds=1))
        with patch("apps.core.email_service.EmailMultiAlternatives.send", return_value=0) as send:
            self.assertEqual(deliver(event.pk), "review")
            self.assertEqual(deliver(event.pk), "review")
            send.assert_called_once()
        event.refresh_from_db()
        self.assertEqual(event.attempts, 2)
        self.assertFalse(EmailLog.objects.filter(success=True).exists())
