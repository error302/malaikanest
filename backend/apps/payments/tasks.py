import datetime
import logging

from django.utils import timezone

logger = logging.getLogger("apps.payments")

try:
    from celery import shared_task
except ImportError:

    def shared_task(func=None, **kwargs):
        if func is not None:
            return func

        def decorator(f):
            return f

        return decorator


@shared_task
def verify_mpesa_payment_async(payment_id):
    from .mpesa_verification import verify_payment

    return verify_payment(payment_id)


@shared_task
def process_mpesa_query_queue():
    from django.core.management import call_command

    call_command("process_mpesa_queries")


@shared_task
def reconcile_payments_task(stale_minutes=30, limit=200):
    from .models import Payment
    from .services import audit_log
    from .mpesa_verification import schedule_verification

    cutoff = timezone.now() - datetime.timedelta(minutes=stale_minutes)
    payments = (
        Payment.objects.filter(payment_method="mpesa", status="initiated", created_at__lt=cutoff)
        .exclude(mpesa_checkout_request_id__isnull=True)
        .order_by("created_at")[:limit]
    )

    queued = 0
    for p in payments:
        try:
            schedule_verification(Payment.objects.filter(pk=p.pk))
            queued += 1
            audit_log(
                payment=p,
                event_type="reconcile_queued",
                payload={"payment_id": p.id, "stale_minutes": stale_minutes},
                checkout_request_id=p.checkout_request_id,
                notes="Queued by reconcile_payments_task",
                source="celery"
            )
        except Exception as exc:
            logger.error("reconcile_payments_task: failed to queue payment %s: %s", p.id, exc)

    logger.info("reconcile_payments_task: queued %s payments", queued)
    return f"queued {queued}"
