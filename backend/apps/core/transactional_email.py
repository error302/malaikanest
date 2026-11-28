"""Dispatch semantically unique notifications with durable delivery state."""
from datetime import timedelta
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from apps.orders.invoice import has_completed_order_payment
from apps.orders.models import Order, PickupCollection
from apps.orders.receipts import issue_receipt

from .email_service import EmailService
from .models import EmailLog, TransactionalEmail

ORDER_MESSAGES = {
    "order_processing": ("We’re preparing your order", "We’ve started preparing the items in your order."),
    "order_shipped": ("Your order has been dispatched", "Your order has left our shop."),
    "order_delivered": ("Your order has been delivered", "Your order has been marked delivered."),
    "pickup_ready": ("Your order is ready for collection", "Open your order to get your single-use pickup code. Collection is at Tawakal Toto Shop in Likoni, Mombasa."),
    "pickup_collected": ("Your order has been collected", "The shop has recorded your order collection."),
    "payment_failed": ("Your payment was not completed", "Your cart is still available. You can return to checkout to try again."),
}


def queue(kind, object_id, *, generation=None):
    if kind not in {
        *ORDER_MESSAGES, "verification", "welcome", "password_reset", "password_changed",
        "order_confirmation", "payment_confirmation",
    }:
        raise ValueError("Unknown transactional email kind")
    key = f"{kind}:{object_id}"
    if generation:
        key += f":{generation}"
    event, _ = TransactionalEmail.objects.get_or_create(
        event_key=key, defaults={"kind": kind, "object_id": str(object_id)},
    )
    return event


def _order_link(order):
    path = reverse("storefront:order_status", args=[order.receipt_number])
    query = "?" + urlencode({"token": order.checkout_token}) if order.user_id is None else ""
    return f"https://malaikanest.com{path}{query}"


def _send(event):
    kind = event.kind
    if kind == "verification":
        from apps.accounts.services import AuthService

        generation = event.event_key.rpartition(":")[2]
        user = get_user_model().objects.filter(
            pk=event.object_id, is_active=True, is_email_verified=False,
            verification_token=generation, verification_token_expires__gt=timezone.now(),
        ).first()
        if user is None:
            return False, "record_unavailable"
        token = AuthService.email_verification_token(user)
        return EmailService.send_verification(
            user.email, f"https://malaikanest.com/verify-email/#{token}", user.first_name,
        )
    if kind == "password_reset":
        from apps.accounts.services import AuthService

        generation = event.event_key.rpartition(":")[2]
        user = get_user_model().objects.filter(
            pk=event.object_id, is_active=True, role=get_user_model().ROLE_CUSTOMER, is_staff=False, is_superuser=False,
            password_reset_token=generation, password_reset_expires__gt=timezone.now(),
        ).first()
        if user is None:
            return False, "record_unavailable"
        token = AuthService.password_reset_link_token(user)
        return EmailService.send_password_reset(user.email, f"https://malaikanest.com/account/reset/#{token}")
    if kind == "password_changed":
        user = get_user_model().objects.filter(pk=event.object_id, is_active=True, is_email_verified=True).first()
        if user is None:
            return False, "record_unavailable"
        context = {
            "title": "Your Malaika Nest password was changed",
            "description": "Your previous sign-in sessions have ended. If you did not make this change, reset your password or contact us right away.",
            "action_label": "Get help with your account",
            "action_url": "https://malaikanest.com/contact/",
        }
        return _send_message(event, user.email, context)
    if kind == "welcome":
        user = get_user_model().objects.filter(pk=event.object_id, is_email_verified=True, is_active=True).first()
        if user is None:
            return False, "record_unavailable"
        context = {
            "title": "Welcome to the Malaika Nest family",
            "description": "Thank you for joining us. We look forward to helping you find thoughtful clothes and essentials for your little ones.",
            "action_url": "https://malaikanest.com/products/",
            "action_label": "Explore the shop",
        }
        return _send_message(event, user.email, context)

    order = Order.objects.select_related("user").filter(pk=event.object_id).first()
    if not order or not order.customer_email:
        return False, "record_unavailable"
    if kind == "order_confirmation":
        if EmailLog.objects.filter(order_id=str(order.pk), email_type=kind, success=True).exists():
            return True, "already_sent"
        return EmailService.send_order_confirmation(order)
    if kind == "payment_confirmation":
        if EmailLog.objects.filter(order_id=str(order.pk), email_type=kind, success=True).exists():
            return True, "already_sent"
        invoice = issue_receipt(order)
        if invoice is None:
            return False, "record_unavailable"
        success, result = EmailService.send_payment_confirmation(order, invoice)
        if success and invoice.sent_at is None:
            invoice.sent_at = timezone.now()
            invoice.save(update_fields=["sent_at"])
        return success, result
    if kind == "payment_failed":
        if order.paid_at or not order.inventory_restored or order.status != Order.STATUS_CANCELLED:
            return False, "record_unavailable"
    else:
        if not has_completed_order_payment(order):
            return False, "record_unavailable"
        if kind == "pickup_ready" and not PickupCollection.objects.filter(order=order, consumed_at__isnull=True).exists():
            return False, "record_unavailable"
        if kind == "pickup_collected" and not PickupCollection.objects.filter(order=order, consumed_at__isnull=False).exists():
            return False, "record_unavailable"
    title, description = ORDER_MESSAGES[kind]
    context = {
        "title": title,
        "description": description,
        "reference": order.receipt_number,
        "action_url": _order_link(order),
        "action_label": "View your order",
    }
    if kind == "order_shipped" and order.tracking_number:
        context["tracking_number"] = order.tracking_number
    return _send_message(event, order.customer_email, context, str(order.pk))


def _send_message(event, recipient, context, order_id=None):
    text = "\n\n".join([context["title"], context["description"], context["action_url"]])
    return EmailService.send(
        event.kind, [recipient], context["title"], "emails/transactional_update.html",
        context, text_body=text, order_id=order_id,
    )


def deliver(event_id):
    with transaction.atomic():
        event = TransactionalEmail.objects.select_for_update().get(pk=event_id)
        if event.state != "pending" or event.next_attempt_at > timezone.now():
            return event.state
        event.state = "sending"
        event.attempts += 1
        event.save(update_fields=["state", "attempts", "updated_at"])

    try:
        ok, result = _send(event)
    except Exception:
        ok, result = False, "delivery_uncertain"

    now = timezone.now()
    if ok:
        event.state, event.sent_at, event.failure = "sent", now, ""
    elif result == "smtp_transient_rejection" and event.attempts < 5:
        event.state = "pending"
        event.next_attempt_at = now + timedelta(minutes=2 ** event.attempts)
        event.failure = result
    elif result in {"record_unavailable", "no_recipient", "smtp_permanent_rejection", "smtp_transient_rejection"}:
        event.state, event.failure = "failed", result
    else:
        # SMTP can time out after accepting a message. Review uncertain sends
        # instead of automatically retransmitting potentially delivered mail.
        event.state, event.failure = "review", "delivery_uncertain"
    event.save(update_fields=["state", "sent_at", "failure", "next_attempt_at", "updated_at"])
    return event.state


def process_due(limit=10):
    now = timezone.now()
    TransactionalEmail.objects.filter(
        state="sending", updated_at__lt=now - timedelta(minutes=10),
    ).update(state="review", failure="delivery_uncertain")
    due = list(TransactionalEmail.objects.filter(
        state="pending", next_attempt_at__lte=now,
    ).order_by("next_attempt_at").values_list("pk", flat=True)[:limit])
    return [deliver(event_id) for event_id in due]
