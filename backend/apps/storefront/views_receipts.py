import re

from django.core.cache import cache
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.utils.cache import add_never_cache_headers
from django.views import View

from apps.core.utils import get_client_ip
from apps.orders.invoice import has_completed_order_payment
from apps.orders.models import Invoice, Order
from apps.orders.receipts import receipt_download, short_fingerprint, token_digest

from .views_checkout import authorize_order_access

RECEIPT_CODE = re.compile(r"[A-Za-z0-9_-]{43}")


class OrderReceiptView(View):
    def get(self, request, receipt_number):
        order = get_object_or_404(Order, receipt_number=receipt_number)
        if not authorize_order_access(request, order):
            raise Http404
        response = receipt_download(order)
        if response is None:
            raise Http404
        return response


class ReceiptVerificationView(View):
    @staticmethod
    def _render(request, context=None, status=200):
        response = render(request, "storefront/receipt_verify.html", context or {}, status=status)
        response["Referrer-Policy"] = "same-origin"
        response["X-Robots-Tag"] = "noindex, nofollow"
        add_never_cache_headers(response)
        return response

    def get(self, request):
        return self._render(request)

    def post(self, request):
        key = f"public-receipt-verify:{get_client_ip(request)}"
        if cache.add(key, 1, timeout=60):
            attempts = 1
        else:
            try:
                attempts = cache.incr(key)
            except ValueError:
                cache.add(key, 1, timeout=60)
                attempts = 1
        if attempts > 12:
            return self._render(request, {"result": "Try again in a minute."}, status=429)

        token = request.POST.get("verification_code", "")
        if not RECEIPT_CODE.fullmatch(token):
            return self._render(request, {"result": "Receipt could not be verified."}, status=404)
        invoice = Invoice.objects.defer("receipt_pdf").select_related("order").filter(
            receipt_token_hash=token_digest(token),
        ).first()
        if invoice is None:
            return self._render(request, {"result": "Receipt could not be verified."}, status=404)
        if invoice.order.status == Order.STATUS_REFUNDED:
            return self._render(request, {"result": "This payment has been refunded."})
        if invoice.receipt_amount != invoice.order.total or not has_completed_order_payment(invoice.order):
            return self._render(request, {"result": "This receipt requires review."})
        return self._render(request, {
            "result": "Verified payment",
            "receipt_number": invoice.invoice_number,
            "amount": invoice.receipt_amount,
            "issued": invoice.receipt_issued_at,
            "fingerprint": short_fingerprint(invoice.receipt_fingerprint) if invoice.receipt_fingerprint else "",
        })
