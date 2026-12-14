from rest_framework.authentication import SessionAuthentication
from apps.accounts.authentication import CookieJWTAuthentication
import csv
import datetime
import logging
import re

from django.db.models import Count, DecimalField, ExpressionWrapper, F, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth
from django.http import HttpResponse
from django.urls import reverse
from rest_framework import status
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from django.utils import timezone

logger = logging.getLogger(__name__)

from apps.accounts.models import User
from apps.core.utils import get_client_ip
from apps.orders.models import Cart, Invoice, Order, OrderItem
from apps.payments.models import Payment
from apps.products.models import Inventory, Product

from .invoice import has_completed_order_payment, save_invoice_pdf
from .receipts import short_fingerprint, token_digest

RECEIPT_CODE = re.compile(r"[A-Za-z0-9_-]{43}")


class AdminAnalyticsView(APIView):
    authentication_classes = [CookieJWTAuthentication, SessionAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        period = request.query_params.get("payment_days", "30")
        if period not in {"7", "30", "90", "all"}:
            return Response({"detail": "Choose 7, 30 or 90 days, or all time."}, status=400)
        completed = Payment.objects.filter(status="completed")
        if period != "all":
            first_day = timezone.localdate() - datetime.timedelta(days=int(period) - 1)
            start = timezone.make_aware(datetime.datetime.combine(first_day, datetime.time.min))
            completed = completed.filter(completed_at__gte=start, completed_at__lte=timezone.now())
        payment_totals = list(
            completed.values("payment_method").annotate(amount=Sum("amount"), count=Count("pk"))
            .order_by("payment_method")
        )
        total_received = sum(row["amount"] for row in payment_totals)
        open_orders = Order.objects.filter(status__in=[Order.STATUS_PENDING, Order.STATUS_INITIATED])
        paid_orders = Order.objects.filter(status__in=[Order.STATUS_PAID, Order.STATUS_PROCESSING, Order.STATUS_SHIPPED, Order.STATUS_DELIVERED])
        paid_orders_count = paid_orders.count()
        total_revenue = paid_orders.aggregate(total=Coalesce(Sum("total"), Value(0, output_field=DecimalField(max_digits=14, decimal_places=2))))["total"]
        total_orders = Order.objects.count()
        pending_orders = Order.objects.filter(status="pending").count()
        total_users = User.objects.count()
        total_products = Product.objects.count()

        six_months_ago = datetime.date.today() - datetime.timedelta(days=180)
        monthly = (
            paid_orders.filter(created_at__date__gte=six_months_ago)
            .annotate(month=TruncMonth("created_at"))
            .values("month")
            .annotate(revenue=Coalesce(Sum("total"), Value(0, output_field=DecimalField(max_digits=14, decimal_places=2))), orders=Count("id"))
            .order_by("month")
        )
        monthly_data = [
            {
                "month": m["month"].strftime("%Y-%m") if m["month"] else None,
                "revenue": float(m["revenue"] or 0),
                "orders": m["orders"],
            }
            for m in monthly
        ]

        low_stock = (
            Inventory.objects.filter(product__is_active=True, product__status="published")
            .annotate(available_quantity=F("quantity") - F("reserved"))
            .filter(available_quantity__lte=5).select_related("product")
            .order_by("available_quantity", "product__name")[:50]
        )
        low_stock_list = [
            {
                "product": inv.product.name,
                "slug": inv.product.slug,
                "available": inv.available(),
                "quantity": inv.quantity,
            }
            for inv in low_stock
        ]

        recent_orders = Order.objects.select_related("user").order_by("-created_at")[:10]
        recent_orders_list = [
            {
                "id": order.id,
                "order_number": order.receipt_number,
                "customer_name": order.customer_name,
                "customer_email": order.customer_email or "",
                "total": str(order.total),
                "status": order.status,
                "created_at": order.created_at.isoformat(),
            }
            for order in recent_orders
        ]

        return Response(
            {
                "total_revenue": float(total_revenue or 0),
                "total_orders": total_orders,
                "paid_orders": paid_orders_count,
                "pending_orders": pending_orders,
                "total_users": total_users,
                "total_products": total_products,
                "monthly": monthly_data,
                "low_stock": low_stock_list,
                "recent_orders": recent_orders_list,
                "payments": {
                    "received": f"{total_received:.2f}",
                    "by_method": [
                        {"method": row["payment_method"], "amount": f"{row['amount']:.2f}", "count": row["count"]}
                        for row in payment_totals
                    ],
                    "awaiting_payment": open_orders.count(),
                    "to_dispatch": Order.objects.filter(status__in=[Order.STATUS_PAID, Order.STATUS_PROCESSING]).count(),
                },
            }
        )


class AdminReportsView(APIView):
    """Detailed reports API with date filtering."""

    permission_classes = [IsAdminUser]

    def get(self, request):
        days = int(request.query_params.get("days", 30))
        start_date = datetime.date.today() - datetime.timedelta(days=days)

        orders = Order.objects.filter(created_at__date__gte=start_date)
        paid_orders = orders.filter(status__in=[Order.STATUS_PAID, Order.STATUS_PROCESSING, Order.STATUS_SHIPPED, Order.STATUS_DELIVERED])
        total_revenue = paid_orders.aggregate(total=Coalesce(Sum("total"), Value(0, output_field=DecimalField(max_digits=14, decimal_places=2))))["total"] or 0
        total_orders = orders.count()
        paid_orders_count = paid_orders.count()
        average_order_value = float(total_revenue) / paid_orders_count if paid_orders_count else 0

        distinct_users = set(paid_orders.exclude(user__isnull=True).values_list("user_id", flat=True))
        distinct_guests = set(
            paid_orders.filter(user__isnull=True).exclude(guest_email__isnull=True).exclude(guest_email="").values_list("guest_email", flat=True)
        )
        total_customers = len(distinct_users) + len(distinct_guests)

        top_products_rollup = {}
        for item in OrderItem.objects.filter(order__in=paid_orders).select_related("product"):
            product_name = item.product.name if item.product_id else "Unknown Product"
            bucket = top_products_rollup.setdefault(product_name, {"name": product_name, "quantity": 0, "revenue": 0.0})
            bucket["quantity"] += item.quantity
            bucket["revenue"] += float(item.price * item.quantity)

        top_products = sorted(top_products_rollup.values(), key=lambda product: (-product["revenue"], -product["quantity"], product["name"]))[:5]

        status_counts = orders.values("status").annotate(count=Count("id")).order_by("status")
        orders_by_status = [{"status": row["status"], "count": row["count"]} for row in status_counts]

        six_months_ago = datetime.date.today() - datetime.timedelta(days=180)
        monthly = (
            Order.objects.filter(status__in=[Order.STATUS_PAID, Order.STATUS_PROCESSING, Order.STATUS_SHIPPED, Order.STATUS_DELIVERED], created_at__date__gte=six_months_ago)
            .annotate(month=TruncMonth("created_at"))
            .values("month")
            .annotate(revenue=Coalesce(Sum("total"), Value(0, output_field=DecimalField(max_digits=14, decimal_places=2))))
            .order_by("month")
        )
        revenue_by_month = [
            {
                "month": month["month"].strftime("%Y-%m") if month["month"] else None,
                "revenue": float(month["revenue"] or 0),
            }
            for month in monthly
        ]

        recent_transactions = [
            {
                "id": order.id,
                "order_number": order.receipt_number,
                "customer": order.customer_name,
                "amount": float(order.total),
                "status": order.status,
                "date": order.created_at.isoformat(),
            }
            for order in orders.select_related("user").order_by("-created_at")[:10]
        ]

        return Response(
            {
                "totalRevenue": float(total_revenue),
                "totalOrders": total_orders,
                "paidOrders": paid_orders_count,
                "averageOrderValue": round(average_order_value, 2),
                "totalCustomers": total_customers,
                "topProducts": top_products,
                "ordersByStatus": orders_by_status,
                "revenueByMonth": revenue_by_month,
                "recentTransactions": recent_transactions,
                "period": f"{days} days",
            }
        )


class OrdersCSVExportView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="orders_{datetime.date.today().isoformat()}.csv"'

        writer = csv.writer(response)
        writer.writerow(["id", "user_email", "total", "status", "receipt_number", "created_at"])

        for order in Order.objects.select_related("user").iterator():
            writer.writerow(
                [
                    order.id,
                    order.customer_email or "",
                    str(order.total),
                    order.status,
                    order.receipt_number,
                    order.created_at.isoformat(),
                ]
            )

        return response


class InvoiceListView(APIView):
    """Admin view to list invoices in the shape expected by the dashboard."""

    permission_classes = [IsAdminUser]

    def get(self, request):
        page = max(int(request.query_params.get("page", 1)), 1)
        page_size = min(max(int(request.query_params.get("page_size", 25)), 1), 100)
        search = (request.query_params.get("search") or "").strip().lower()
        invoice_status = (request.query_params.get("invoice_status") or "").strip().lower()
        payment_status = (request.query_params.get("payment_status") or "").strip().lower()

        invoices = list(Invoice.objects.defer("receipt_pdf").select_related("order", "order__user").order_by("-created_at"))

        if search:
            invoices = [
                invoice
                for invoice in invoices
                if search in invoice.invoice_number.lower()
                or search in (invoice.order.customer_name or "").lower()
                or search in (invoice.order.customer_email or "").lower()
            ]

        def derived_invoice_status(invoice):
            return "sent" if invoice.sent_at else "generated"

        def derived_payment_status(invoice):
            return invoice.order.status

        if invoice_status:
            invoices = [invoice for invoice in invoices if derived_invoice_status(invoice) == invoice_status]
        if payment_status:
            invoices = [invoice for invoice in invoices if derived_payment_status(invoice) == payment_status]

        total_count = len(invoices)
        start = (page - 1) * page_size
        end = start + page_size
        invoices_page = invoices[start:end]

        results = [
            {
                "id": invoice.id,
                "invoice_number": invoice.invoice_number,
                "order": {
                    "id": invoice.order.id,
                    "order_number": invoice.order.receipt_number,
                    "customer_name": invoice.order.customer_name,
                    "customer_email": invoice.order.customer_email,
                    "total": str(invoice.order.total),
                    "status": invoice.order.status,
                },
                "subtotal": str(invoice.order.subtotal or 0),
                "tax": str(invoice.order.tax_amount or 0),
                "shipping": str(invoice.order.delivery_fee or 0),
                "total_amount": str(invoice.order.total),
                "currency": "KES",
                "payment_status": derived_payment_status(invoice),
                "invoice_status": derived_invoice_status(invoice),
                "generated_at": invoice.created_at.isoformat() if invoice.created_at else None,
                "sent_at": invoice.sent_at.isoformat() if invoice.sent_at else None,
                "download_count": invoice.download_count,
                "pdf_file": reverse("admin-invoice-download", args=[invoice.pk]) if invoice.receipt_issued_at else None,
            }
            for invoice in invoices_page
        ]

        return Response(
            {
                "count": total_count,
                "results": results,
                "page": page,
                "page_size": page_size,
                "total_pages": (total_count + page_size - 1) // page_size,
            }
        )


class InvoiceDetailView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, invoice_id):
        try:
            invoice = Invoice.objects.defer("receipt_pdf").select_related("order", "order__user").get(id=invoice_id)
        except Invoice.DoesNotExist:
            return Response({"detail": "Invoice not found"}, status=status.HTTP_404_NOT_FOUND)

        order = invoice.order
        return Response(
            {
                "id": invoice.id,
                "invoice_number": invoice.invoice_number,
                "order_id": order.id,
                "customer": {
                    "name": order.customer_name,
                    "email": order.customer_email,
                    "phone": order.customer_phone,
                },
                "billing": {
                    "name": order.billing_name,
                    "address": order.billing_address,
                    "city": order.billing_city,
                    "region": order.billing_region,
                },
                "shipping": {
                    "name": order.shipping_name,
                    "address": order.shipping_address,
                    "city": order.shipping_city,
                    "region": order.shipping_region,
                },
                "items": [
                    {
                        "name": item.product.name,
                        "quantity": item.quantity,
                        "price": float(item.price),
                        "total": float(item.price * item.quantity),
                    }
                    for item in order.items.all()
                ],
                "totals": {
                    "subtotal": float(order.subtotal or 0),
                    "tax": float(order.tax_amount or 0),
                    "shipping": float(order.delivery_fee or 0),
                    "discount": float(order.discount_amount or 0),
                    "total": float(order.total),
                },
                "payment": {
                    "method": order.get_payment_method_display() if order.payment_method else "M-Pesa",
                    "transaction_id": order.transaction_id or order.mpesa_receipt_number or "Pending",
                },
                "status": order.status,
                "dates": {
                    "created": order.created_at.isoformat(),
                    "paid": order.paid_at.isoformat() if order.paid_at else None,
                    "generated": invoice.created_at.isoformat() if invoice.created_at else None,
                    "sent": invoice.sent_at.isoformat() if invoice.sent_at else None,
                },
                "download_count": invoice.download_count,
                "has_pdf": bool(invoice.receipt_issued_at),
            }
        )


class InvoiceDownloadView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, invoice_id):
        try:
            invoice = Invoice.objects.defer("receipt_pdf").select_related("order").get(id=invoice_id)
        except Invoice.DoesNotExist:
            return Response({"detail": "Invoice not found"}, status=status.HTTP_404_NOT_FOUND)

        from .receipts import receipt_download

        response = receipt_download(invoice.order)
        if response is None:
            return Response(
                {"detail": "A paid receipt is not available for this order."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return response


class InvoiceRegenerateView(APIView):
    permission_classes = [IsAdminUser]

    def post(self, request, invoice_id):
        try:
            invoice = Invoice.objects.defer("receipt_pdf").select_related("order").get(id=invoice_id)
        except Invoice.DoesNotExist:
            return Response({"detail": "Invoice not found"}, status=status.HTTP_404_NOT_FOUND)

        new_invoice = save_invoice_pdf(invoice.order)
        if not new_invoice:
            return Response({"detail": "Failed to regenerate invoice"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response(
            {
                "detail": "Invoice regenerated successfully",
                "invoice_number": new_invoice.invoice_number,
                "pdf_url": reverse("admin-invoice-download", args=[new_invoice.pk]),
            }
        )


class InvoiceResendView(APIView):
    permission_classes = [IsAdminUser]

    def post(self, request, invoice_id):
        from .tasks import resend_invoice_email

        try:
            invoice = Invoice.objects.defer("receipt_pdf").select_related("order").get(id=invoice_id)
        except Invoice.DoesNotExist:
            return Response({"detail": "Invoice not found"}, status=status.HTTP_404_NOT_FOUND)

        from .invoice import has_completed_order_payment
        if not has_completed_order_payment(invoice.order):
            return Response({"detail": "A paid receipt is not available until payment is confirmed."}, status=status.HTTP_403_FORBIDDEN)

        try:
            resend_invoice_email.delay(invoice.order.id)
            return Response({"detail": "Invoice resend queued successfully"})
        except Exception as exc:
            return Response({"detail": f"Failed to queue email: {exc}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class AdminAbandonedCartsView(APIView):
    """Lists carts that still hold items but were last touched more than
    `abandoned_after_hours` ago. Supports ?abandoned=true&limit=N for the admin UI."""

    permission_classes = [IsAdminUser]
    abandoned_after_hours = 1

    def get(self, request):
        try:
            limit = int(request.query_params.get("limit", 50))
        except (TypeError, ValueError):
            limit = 50
        limit = max(1, min(limit, 200))

        cutoff = timezone.now() - datetime.timedelta(hours=self.abandoned_after_hours)

        carts = (
            Cart.objects.filter(items__isnull=False, updated_at__lte=cutoff)
            .select_related("user")
            .prefetch_related("items__product", "items__variant")
            .distinct()
            .order_by("-updated_at")[:limit]
        )

        results = []
        for cart in carts:
            items = []
            for item in cart.items.all():
                items.append(
                    {
                        "id": item.id,
                        "product": {
                            "id": item.product_id,
                            "name": getattr(item.product, "name", "Item"),
                            "price": str(getattr(item.product, "price", item.unit_price)),
                            "image": (
                                item.product.get_image_url()
                                if hasattr(item.product, "get_image_url")
                                else ""
                            )
                            or "",
                        },
                        "variant": (
                            {
                                "color_label": getattr(item.variant, "color", "") or "",
                                "size_label": getattr(item.variant, "size", "") or "",
                            }
                            if item.variant_id
                            else None
                        ),
                        "quantity": item.quantity,
                        "unit_price": str(item.unit_price),
                    }
                )
            if not items:
                continue
            results.append(
                {
                    "id": cart.id,
                    "user": (
                        {
                            "email": cart.user.email,
                            "first_name": cart.user.first_name,
                            "last_name": cart.user.last_name,
                        }
                        if cart.user_id
                        else None
                    ),
                    "session_key": cart.session_key,
                    "created_at": cart.created_at.isoformat(),
                    "updated_at": cart.updated_at.isoformat(),
                    "items": items,
                }
            )

        return Response({"results": results, "meta": {"count": len(results)}})


class AdminCartReminderView(APIView):
    """Sends an abandoned-cart reminder email for a specific cart."""

    permission_classes = [IsAdminUser]

    def post(self, request):
        cart_id = request.data.get("cart_id")
        if not cart_id:
            return Response({"detail": "cart_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            cart = Cart.objects.select_related("user").get(id=cart_id)
        except Cart.DoesNotExist:
            return Response({"detail": "Cart not found"}, status=status.HTTP_404_NOT_FOUND)

        email = cart.user.email if cart.user_id else None
        if not email:
            return Response(
                {"detail": "This cart has no associated customer email to remind."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            from .tasks import send_abandoned_cart_reminder

            # The reminder task scans and emails all currently-abandoned carts
            # (including this one). Run async when a broker is available.
            send_abandoned_cart_reminder.delay()
            return Response({"detail": f"Reminder queued (will include {email})"})
        except Exception as exc:
            logger.warning("Abandoned cart reminder scheduling failed: %s", exc)
            return Response(
                {"detail": "Reminder scheduling is not available on this environment."},
                status=status.HTTP_501_NOT_IMPLEMENTED,
            )


class AdminReceiptVerificationView(APIView):
    """Staff-only receipt verification inside the Store Manager dashboard.

    Receipt verification is deliberately NOT public: only an authenticated
    staff member may resolve a receipt code to authoritative payment data.
    """

    authentication_classes = [CookieJWTAuthentication, SessionAuthentication]
    permission_classes = [IsAdminUser]

    def post(self, request):
        from django.core.cache import cache

        key = f"admin-receipt-verify:{request.user.pk}"
        if cache.add(key, 1, timeout=60):
            attempts = 1
        else:
            try:
                attempts = cache.incr(key)
            except ValueError:
                cache.add(key, 1, timeout=60)
                attempts = 1
        if attempts > 30:
            return Response({"detail": "Too many attempts. Try again shortly."}, status=429)

        code = (request.data.get("verification_code") or "").strip()
        if not RECEIPT_CODE.fullmatch(code):
            return Response({"verified": False, "detail": "Invalid verification code."}, status=404)

        invoice = Invoice.objects.defer("receipt_pdf").select_related("order").filter(
            receipt_token_hash=token_digest(code),
        ).first()
        if invoice is None:
            logger.info("ADMIN_RECEIPT_VERIFY outcome=not_found actor=%s ip=%s", request.user.pk, get_client_ip(request))
            return Response({"verified": False, "detail": "Receipt not found."}, status=404)

        order = invoice.order
        refunded = order.status == Order.STATUS_REFUNDED
        paid = has_completed_order_payment(order)
        consistent = invoice.receipt_amount == order.total
        logger.info(
            "ADMIN_RECEIPT_VERIFY outcome=%s invoice=%s actor=%s ip=%s",
            "refunded" if refunded else ("review" if not (paid and consistent) else "verified"),
            invoice.invoice_number, request.user.pk, get_client_ip(request),
        )
        if refunded:
            return Response({"verified": False, "detail": "This payment has been refunded.",
                             "receipt_number": invoice.invoice_number})
        if not paid or not consistent:
            return Response({"verified": False, "detail": "This receipt requires review.",
                             "receipt_number": invoice.invoice_number})

        payment = order.payment if hasattr(order, "payment") else None
        return Response({
            "verified": True,
            "receipt_number": invoice.invoice_number,
            "order_number": order.receipt_number,
            "amount": str(invoice.receipt_amount),
            "issued": invoice.receipt_issued_at,
            "fingerprint": short_fingerprint(invoice.receipt_fingerprint) if invoice.receipt_fingerprint else "",
            "customer_name": order.customer_name,
            "customer_email": order.customer_email,
            "customer_phone": order.customer_phone,
            "payment_method": order.get_payment_method_display(),
            "provider_reference": order.mpesa_receipt_number or order.transaction_id or "",
            "order_status": order.get_status_display(),
            "collection_status": order.get_collection_status_display() if hasattr(order, "get_collection_status_display") else "",
        })



