from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils.cache import add_never_cache_headers
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views import View

from .views_checkout import authorize_order_access
from apps.orders.models import Order
from apps.orders.receipts import receipt_download


class OrderReceiptView(View):
    def get(self, request, receipt_number):
        order = get_object_or_404(Order, receipt_number=receipt_number)
        if not authorize_order_access(request, order):
            raise Http404
        response = receipt_download(order)
        if response is None:
            raise Http404
        return response


@method_decorator(never_cache, name="dispatch")
class LegacyReceiptVerificationRedirectView(View):
    """Old public verification links now lead to the staff dashboard.

    No receipt data is ever returned here — verification is an authenticated
    Store Manager action. The customer-facing QR was updated accordingly.
    """

    def get(self, request):
        return self._redirect()

    def post(self, request):
        return self._redirect()

    @staticmethod
    def _redirect():
        response = redirect("admin-dashboard")
        response["Referrer-Policy"] = "same-origin"
        response["X-Robots-Tag"] = "noindex, nofollow"
        add_never_cache_headers(response)
        return response
