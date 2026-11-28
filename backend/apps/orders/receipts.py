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
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .invoice import has_completed_order_payment
from .models import Invoice, Order

NAIROBI = ZoneInfo("Africa/Nairobi")
OFFICIAL_SITE = "https://malaikanest.com"
INK = colors.HexColor("#2D1810")
MUTED = colors.HexColor("#7A6A5F")
ACCENT = colors.HexColor("#B07D5A")
PALE = colors.HexColor("#F7F0E8")
LINE = colors.HexColor("#E4D8CC")


def token_digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def short_code(token_hash):
    """Human-readable 8-character reference taken from the secret's hash."""
    return f"{token_hash[:4].upper()}-{token_hash[4:8].upper()}"


def short_fingerprint(fingerprint):
    return "-".join(fingerprint[i:i + 4].upper() for i in range(0, 16, 4))


def fingerprint_payload(order, invoice, token_hash):
    """Canonical facts hashed into the printed receipt fingerprint."""
    issued = timezone.localtime(invoice.receipt_issued_at, NAIROBI)
    lines = [
        "MALAIKA-NEST-RECEIPT-v1",
        invoice.invoice_number,
        order.receipt_number,
        issued.strftime("%Y-%m-%dT%H:%M:%S%z"),
        f"{order.total:.2f}",
        order.payment_method or "",
        order.transaction_id or "",
        token_hash,
    ]
    for item in order.items.select_related("product").order_by("created_at", "pk"):
        name = item.product_name or item.product.name
        lines.append(f"{name}|{item.quantity}|{item.price}|{item.total_price}")
    return "\n".join(lines)


def _money(value):
    return f"KES {value:,.2f}"


def _receipt_pdf(order, invoice, token, fingerprint):
    styles = getSampleStyleSheet()
    body = styles["BodyText"]
    small = ParagraphStyle("Small", parent=body, fontSize=8, leading=11, textColor=MUTED)
    cell = ParagraphStyle("Cell", parent=body, fontSize=9, leading=12)
    right = ParagraphStyle("Right", parent=cell, alignment=TA_RIGHT)
    output = io.BytesIO()

    def p(value, style=body):
        return Paragraph(escape(str(value)), style)

    issued = timezone.localtime(invoice.receipt_issued_at, NAIROBI)
    token_hash = token_digest(token)
    # Verification lives in the authenticated Store Manager, not a public page.
    # The token stays in a fragment so it is not sent in HTTP requests or logs.
    verify_url = f"{OFFICIAL_SITE}{reverse('admin-dashboard')}#verify/{token}"

    logo = finders.find("storefront/logo-email.png")
    if not logo:
        logo = finders.find("nest-home/original-malaika-logo.webp")
    content = []
    if logo:
        content.append(Image(logo, width=38, height=46, hAlign="LEFT"))
    content.extend([
        Spacer(1, 4),
        Paragraph("Malaika Nest", styles["Title"]),
        p("Payment receipt · Likoni, Mombasa, Kenya", small),
        Spacer(1, 10),
    ])

    paid = Table([[Paragraph("PAYMENT CONFIRMED", ParagraphStyle(
        "Paid", parent=body, fontSize=10, leading=13, textColor=colors.white))]],
        colWidths=[470])
    paid.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#3F6B4E")),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    content.extend([paid, Spacer(1, 10)])

    reference = order.mpesa_receipt_number or order.transaction_id or "—"
    meta = [
        [p("Receipt no.", small), p(invoice.invoice_number, cell)],
        [p("Order no.", small), p(order.receipt_number, cell)],
        [p("Issued", small), p(issued.strftime("%d %b %Y, %H:%M EAT"), cell)],
        [p("Paid by", small), p(order.customer_name or "Guest customer", cell)],
        [p("Payment method", small), p(order.payment.get_payment_method_display(), cell)],
        [p("Provider reference", small), p(reference, cell)],
    ]
    meta_table = Table(meta, colWidths=[120, 350])
    meta_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LINEBELOW", (0, -1), (-1, -1), 0.6, LINE),
    ]))
    content.extend([meta_table, Spacer(1, 14)])

    rows = [[p("Item", small), p("Qty", small), p("Each", small), p("Total", small)]]
    for item in order.items.select_related("product").order_by("created_at", "pk"):
        details = item.variant_details if isinstance(item.variant_details, dict) else {}
        option = " / ".join(str(details.get(key)) for key in ("size_label", "color_label") if details.get(key))
        name = item.product_name or item.product.name
        rows.append([
            p(f"{name} ({option})" if option else name, cell),
            p(item.quantity, cell), p(_money(item.price), cell), p(_money(item.total_price), cell),
        ])
    items_table = Table(rows, colWidths=[245, 34, 92, 99], repeatRows=1)
    items_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), INK),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [PALE, colors.white]),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LINEBELOW", (0, -1), (-1, -1), 0.8, INK),
    ]))
    content.extend([items_table, Spacer(1, 8)])

    totals = [
        [p("Subtotal", cell), p(_money(order.subtotal), right)],
        [p("Delivery", cell), p(_money(order.delivery_fee), right)],
        [p("Discount", cell), p(_money(order.discount_amount), right)],
        [p("Tax", cell), p(_money(order.tax_amount), right)],
        [Paragraph("<b>Total paid</b>", cell), Paragraph(f"<b>{_money(order.total)}</b>", right)],
    ]
    totals_table = Table(totals, colWidths=[370, 100])
    totals_table.setStyle(TableStyle([
        ("BACKGROUND", (0, -1), (-1, -1), PALE),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    content.extend([totals_table, Spacer(1, 16)])

    qr = QrCodeWidget(verify_url, barWidth=104, barHeight=104, barBorder=4)
    drawing = Drawing(104, 104)
    drawing.add(qr)
    verification = [
        [drawing, [
            Paragraph("<b>Verify this receipt (Store Manager)</b>", body),
            p(f"Staff: scan the code or open {OFFICIAL_SITE}/manage/dashboard/ and choose Verify a receipt.", small),
            p(f"Verification code: {short_code(token_hash)}", cell),
            p(f"Fingerprint: {short_fingerprint(fingerprint)}", cell),
            p("Verification is performed by authorized staff against the server record. "
              "A PDF or screenshot alone is not proof. Collecting goods needs a separate authorization.", small),
        ]],
    ]
    vtable = Table(verification, colWidths=[112, 358])
    vtable.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), PALE),
        ("BOX", (0, 0), (-1, -1), 0.6, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    content.extend([
        vtable, Spacer(1, 12),
        p("Malaika Nest · Likoni, Mombasa · +254 726 771 321 · hello@malaikanest.com", small),
        p("Commercial payment receipt. Tax invoices are issued separately where applicable.", small),
    ])
    # Uncompressed streams keep the verification text selectable/searchable in
    # ordinary PDF viewers, so customers can compare the printed code.
    SimpleDocTemplate(
        output, title=f"Payment receipt {invoice.invoice_number}", pageCompression=0,
    ).build(content)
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
        token_hash = token_digest(token)
        invoice.receipt_issued_at = timezone.now()
        invoice.receipt_amount = order.total
        fingerprint = hashlib.sha256(
            fingerprint_payload(order, invoice, token_hash).encode("utf-8")
        ).hexdigest()
        document = _receipt_pdf(order, invoice, token, fingerprint)
        invoice.receipt_pdf = document
        invoice.receipt_token_hash = token_hash
        invoice.receipt_document_hash = hashlib.sha256(document).hexdigest()
        invoice.receipt_fingerprint = fingerprint
        invoice.save(update_fields=[
            "invoice_number", "receipt_pdf", "receipt_token_hash", "receipt_document_hash",
            "receipt_fingerprint", "receipt_issued_at", "receipt_amount", "updated_at",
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
