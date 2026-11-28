from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.orders.models import Order, PickupCollection
from apps.payments.models import Payment


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PickupCollectionTests(TestCase):
    def setUp(self):
        cache.clear()
        users = get_user_model()
        self.owner = users.objects.create_user(email="pickup-shopper@example.test", phone_number="+254700000022")
        self.staff = users.objects.create_superuser(email="pickup-manager@example.test", phone_number="+254700000023")
        self.order = Order.objects.create(
            user=self.owner, delivery_region="mombasa_pickup", total=Decimal("300"),
            status=Order.STATUS_PAID, payment_method="mpesa", paid_at=timezone.now(),
        )
        self.payment = Payment.objects.create(
            order=self.order, amount=self.order.total, payment_method="mpesa",
            status="completed", completed_at=timezone.now(),
        )
        self.staff_client = Client()
        self.staff_client.force_login(self.staff)
        self.owner_client = Client()
        self.owner_client.force_login(self.owner)
        self.staff_url = reverse("storefront:staff_pickup")
        self.code_url = reverse("storefront:customer_pickup", args=[self.order.receipt_number])
        self.reference = {"order": self.order.receipt_number}

    def issue(self, code="t" * 32):
        self.assertEqual(self.staff_client.post(
            self.staff_url, {**self.reference, "action": "prepare"},
        ).status_code, 200)
        with patch("apps.orders.pickup.secrets.token_urlsafe", return_value=code):
            response = self.owner_client.post(self.code_url)
        self.assertContains(response, code)
        return code

    def release(self, code):
        return self.staff_client.post(self.staff_url, {**self.reference, "action": "release", "code": code})

    def test_staff_and_customer_can_complete_paid_pickup_exactly_once(self):
        self.assertEqual(self.owner_client.post(
            self.staff_url, {**self.reference, "action": "prepare"},
        ).status_code, 403)
        self.assertEqual(self.owner_client.post(self.code_url).status_code, 400)
        code = self.issue()
        self.assertEqual(self.staff_client.post(self.code_url).status_code, 404)
        self.assertEqual(self.release("wrong").status_code, 400)
        self.assertContains(self.release(code), "Collection recorded.")
        self.assertEqual(self.release(code).status_code, 400)
        pickup = PickupCollection.objects.get(order=self.order)
        self.assertEqual(pickup.consumed_by, self.staff)
        self.assertEqual(pickup.code_hash, "")

    def test_expired_and_refunded_pickup_credentials_cannot_release_orders(self):
        code = self.issue()
        PickupCollection.objects.filter(order=self.order).update(
            code_expires_at=timezone.now() - timedelta(seconds=1)
        )
        self.assertEqual(self.release(code).status_code, 400)
        code = self.issue(code="s" * 32)
        self.order.status = Order.STATUS_REFUNDED
        self.order.save(update_fields=["status"])
        self.assertEqual(self.release(code).status_code, 400)
        self.assertIsNone(PickupCollection.objects.get(order=self.order).consumed_at)

    def test_unverified_and_delivery_orders_cannot_be_prepared_for_pickup(self):
        self.payment.status = "failed"
        self.payment.save(update_fields=["status"])
        self.assertEqual(self.staff_client.post(
            self.staff_url, {**self.reference, "action": "prepare"},
        ).status_code, 400)
        self.order.delivery_region = "nairobi"
        self.order.save(update_fields=["delivery_region"])
        self.assertEqual(self.staff_client.post(
            self.staff_url, {**self.reference, "action": "prepare"},
        ).status_code, 404)

class ConcurrentPickupReleaseTests(TransactionTestCase):
    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_only_one_request_can_consume_a_pickup_code(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connection, connections
        from apps.orders.pickup import issue_pickup_code, prepare_pickup, release_pickup

        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row locks are required for this concurrency test.")
        staff = get_user_model().objects.create_superuser(
            email="pickup-concurrency@example.test", phone_number="+254700000099",
        )
        order = Order.objects.create(
            user=staff, total=Decimal("300"), delivery_region="mombasa_pickup",
            status=Order.STATUS_PAID, payment_method="mpesa", paid_at=timezone.now(),
        )
        Payment.objects.create(
            order=order, amount=order.total, payment_method="mpesa", status="completed", completed_at=timezone.now(),
        )
        prepare_pickup(order.pk, staff)
        code = issue_pickup_code(order.pk)
        ready = Barrier(2, timeout=5)

        def claim():
            try:
                ready.wait()
                release_pickup(order.pk, get_user_model().objects.get(pk=staff.pk), code)
                return True
            except ValueError:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(claim) for _ in range(2)]
            self.assertCountEqual([result.result(timeout=10) for result in results], [True, False])
