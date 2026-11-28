"""Issue and serve private, immutable customer payment receipts."""
import hashlib
import io
import secrets
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from django.contrib.staticfiles import finders
from django.db import transaction
from django.db.models import F
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .invoice import has_completed_order_payment
from .models import Invoice, Order

NAIROBI = ZoneInfo("Africa/Nairobi")
OFFICIAL_SITE = "https://malaikanest.com"


def token_digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _receipt_pdf(order, invoice, token):
    styles = getSampleStyleSheet()
    normal = styles["BodyText"]
    output = io.BytesIO()

    def paragraph(value):
        return Paragraph(escape(str(value)), normal)

    def amount(value):
        return f"KES {value:,.2f}"

    logo = finders.find("nest-home/original-malaika-logo.webp")
    content = []
    if logo:
        content.append(Image(logo, width=56, height=56, hAlign="LEFT"))
    issued = timezone.localtime(invoice.receipt_issued_at, NAIROBI)
    content.extend([
        Paragraph("Malaika Nest · Payment receipt", styles["Title"]),
        paragraph(f"Receipt {invoice.invoice_number} · Order {order.receipt_number}"),
        paragraph(issued.strftime("%d %b %Y, %H:%M EAT")),
        paragraph(f"Paid by {order.customer_name or 'Guest customer'}"),
        paragraph(f"Payment method: {order.payment.get_payment_method_display()}"),
    ])
    reference = order.mpesa_receipt_number or order.transaction_id
    if reference:
        content.append(paragraph(f"Payment reference: {reference}"))

    rows = [["Item", "Qty", "Each", "Total"]]
    for item in order.items.select_related("product").order_by("created_at", "pk"):
        details = item.variant_details if isinstance(item.variant_details, dict) else {}
        option = " / ".join(str(details.get(key)) for key in ("size_label", "color_label") if details.get(key))
        name = item.product_name or item.product.name
        rows.append([paragraph(f"{name} ({option})" if option else name), str(item.quantity),
                     amount(item.price), amount(item.total_price)])
    table = Table(rows, colWidths=[235, 34, 88, 88], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#182a35")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.HexColor("#f4f0eb"), colors.white]),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    content.extend([Spacer(1, 12), table, Spacer(1, 12)])
    for label, value in (
        ("Subtotal", order.subtotal), ("Delivery", order.delivery_fee),
        ("Discount", order.discount_amount), ("Tax", order.tax_amount), ("Total paid", order.total),
    ):
        content.append(paragraph(f"{label}: {amount(value)}"))

    # A fragment keeps the verification credential out of request paths and
    # referrer logs. The verification page submits the code in a POST body.
    verification_url = f"{OFFICIAL_SITE}{reverse('storefront:receipt_verify')}#{token}"
    qr = QrCodeWidget(verification_url, barWidth=98, barHeight=98, barBorder=4)
    drawing = Drawing(98, 98)
    drawing.add(qr)
    content.extend([
        Spacer(1, 12), paragraph("Scan to verify this payment receipt. Order collection requires separate authorization."),
        drawing, paragraph("Malaika Nest · Likoni, Mombasa · +254 726 771 321"),
        paragraph("Commercial payment receipt. Tax invoices are issued separately where applicable."),
    ])
    SimpleDocTemplate(output, title=f"Payment receipt {invoice.invoice_number}").build(content)
    return output.getvalue()


def issue_receipt(order):
    """Create one PDF per verified payment and keep the original bytes private."""
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=order.pk)
        if not has_completed_order_payment(order):
            return None
        invoice, _ = Invoice.objects.get_or_create(
            order=order, defaults={"invoice_number": f"MN-R-{order.pk.hex[:20].upper()}"},
        )
        if invoice.receipt_pdf:
            return invoice
        if not invoice.invoice_number:
            invoice.invoice_number = f"MN-R-{order.pk.hex[:20].upper()}"
        token = secrets.token_urlsafe(32)
        invoice.receipt_issued_at = timezone.now()
        invoice.receipt_amount = order.total
        document = _receipt_pdf(order, invoice, token)
        invoice.receipt_pdf = document
        invoice.receipt_token_hash = token_digest(token)
        invoice.receipt_document_hash = hashlib.sha256(document).hexdigest()
        invoice.save(update_fields=[
            "invoice_number", "receipt_pdf", "receipt_token_hash", "receipt_document_hash",
            "receipt_issued_at", "receipt_amount", "updated_at",
        ])
        return invoice


def receipt_download(order):
    invoice = issue_receipt(order)
    if not invoice:
        return None
    document = bytes(invoice.receipt_pdf)
    if not secrets.compare_digest(hashlib.sha256(document).hexdigest(), invoice.receipt_document_hash):
        return None
    Invoice.objects.filter(pk=invoice.pk).update(download_count=F("download_count") + 1)
    response = HttpResponse(document, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{invoice.invoice_number}.pdf"'
    response["Referrer-Policy"] = "no-referrer"
    add_never_cache_headers(response)
    return response
