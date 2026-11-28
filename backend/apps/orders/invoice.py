"""Payment eligibility and compatibility helpers for paid receipts."""
from django.db.models import F

from .models import Order


def has_completed_order_payment(order):
    """Consult persisted order and payment records before issuing paid documents."""
    return Order.objects.filter(
        pk=order.pk,
        paid_at__isnull=False,
        status__in=(Order.STATUS_PAID, Order.STATUS_PROCESSING, Order.STATUS_SHIPPED, Order.STATUS_DELIVERED),
        payment__status="completed",
        payment__payment_method=F("payment_method"),
        payment__amount=F("total"),
        payment__completed_at__isnull=False,
    ).exists()


def generate_invoice_pdf(order, invoice_number=None):
    """Return the canonical PDF and receipt number for legacy Python callers."""
    invoice = save_invoice_pdf(order)
    if invoice is None:
        return None, None
    return bytes(invoice.receipt_pdf), invoice.invoice_number


def save_invoice_pdf(order):
    from .receipts import issue_receipt

    return issue_receipt(order)
