import re
import secrets
from datetime import timedelta

from django.contrib.admin.models import CHANGE, LogEntry
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from .invoice import has_completed_order_payment
from .models import Order, PickupCollection
from .receipts import token_digest

PICKUP_CODE = re.compile(r"[A-Za-z0-9_-]{32}")
PICKUP_REGIONS = {"mombasa_pickup", "pickup"}


def _require_staff(user, permission):
    if not user.is_active or not user.is_staff or not user.has_perm(f"orders.{permission}"):
        raise PermissionDenied


def _eligible_order(order_id):
    order = Order.objects.select_for_update().get(pk=order_id)
    if (
        order.delivery_region not in PICKUP_REGIONS
        or order.status not in {Order.STATUS_PAID, Order.STATUS_PROCESSING}
        or order.inventory_restored
        or (order.checkout_preserves_cart and not order.inventory_deducted_at)
        or not has_completed_order_payment(order)
    ):
        raise ValueError("Collection requires an eligible pickup order with verified payment and stock.")
    return order


def _log(order, user, message):
    LogEntry.objects.log_actions(
        user_id=user.pk, queryset=[order], action_flag=CHANGE,
        change_message=message, single_object=True,
    )


@transaction.atomic
def prepare_pickup(order_id, user):
    _require_staff(user, "prepare_pickup")
    order = _eligible_order(order_id)
    pickup, created = PickupCollection.objects.get_or_create(
        order=order, defaults={"ready_by": user, "ready_at": timezone.now()},
    )
    if pickup.consumed_at:
        raise ValueError("This order was already collected.")
    if created:
        _log(order, user, "Marked pickup order ready.")
        from apps.core.transactional_email import queue

        queue("pickup_ready", order.pk)
    return pickup


@transaction.atomic
def issue_pickup_code(order_id):
    order = _eligible_order(order_id)
    pickup = PickupCollection.objects.filter(order=order, consumed_at__isnull=True).first()
    if not pickup:
        raise ValueError("The shop has not marked this order ready for collection.")
    code = secrets.token_urlsafe(24)
    pickup.code_hash = token_digest(code)
    pickup.code_expires_at = timezone.now() + timedelta(hours=24)
    pickup.save(update_fields=["code_hash", "code_expires_at", "updated_at"])
    return code


@transaction.atomic
def release_pickup(order_id, user, code):
    _require_staff(user, "release_pickup")
    order = _eligible_order(order_id)
    pickup = PickupCollection.objects.filter(order=order, consumed_at__isnull=True).first()
    now = timezone.now()
    if (
        not pickup or not pickup.code_expires_at or pickup.code_expires_at <= now
        or not PICKUP_CODE.fullmatch(code)
        or not secrets.compare_digest(pickup.code_hash, token_digest(code))
    ):
        raise ValueError("This collection code is invalid, expired, or has already been used.")
    pickup.consumed_at = now
    pickup.consumed_by = user
    pickup.code_hash = ""
    pickup.save(update_fields=["consumed_at", "consumed_by", "code_hash", "updated_at"])
    _log(order, user, "Released pickup order with a verified single-use code.")
    from apps.core.transactional_email import queue

    queue("pickup_collected", order.pk)
    return pickup
