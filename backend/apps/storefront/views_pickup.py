from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.utils.cache import add_never_cache_headers
from django.views import View

from apps.orders.invoice import has_completed_order_payment
from apps.orders.models import Order, PickupCollection
from apps.orders.pickup import PICKUP_REGIONS, issue_pickup_code, prepare_pickup, release_pickup

from .admin_spa import _staff_user
from .views_checkout import authorize_order_access


def pickup_response(request, template, context, status=200):
    response = render(request, template, context, status=status)
    response["Referrer-Policy"] = "same-origin"
    response["X-Robots-Tag"] = "noindex, nofollow"
    add_never_cache_headers(response)
    return response


def limit_attempts(key, limit):
    if cache.add(key, 1, timeout=60):
        return False
    try:
        return cache.incr(key) > limit
    except ValueError:
        cache.add(key, 1, timeout=60)
        return False


class CustomerPickupView(View):
    def post(self, request, receipt_number):
        order = get_object_or_404(Order, receipt_number=receipt_number)
        access = (
            request.user.is_authenticated and order.user_id == request.user.pk
            if order.user_id
            else not getattr(request.user, "is_staff", False) and authorize_order_access(request, order)
        )
        if not access:
            raise Http404
        context = {"order": order}
        if limit_attempts(f"pickup-code:{order.pk}", 5):
            context["error"] = "Please wait a minute before generating another code."
            return pickup_response(request, "storefront/customer_pickup.html", context, 429)

        try:
            context["code"] = issue_pickup_code(order.pk)
        except ValueError as exc:
            context["error"] = str(exc)
            return pickup_response(request, "storefront/customer_pickup.html", context, 400)
        return pickup_response(request, "storefront/customer_pickup.html", context)


class StaffPickupView(View):
    def dispatch(self, request, *args, **kwargs):
        self.staff = _staff_user(request)
        if self.staff is None or not any(self.staff.has_perm(f"orders.{name}") for name in ("prepare_pickup", "release_pickup")):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def _render(self, request, order=None, error="", notice="", status=200):
        pickup = PickupCollection.objects.filter(order=order).first() if order else None
        return pickup_response(request, "storefront/staff_pickup.html", {
            "order": order, "pickup": pickup, "error": error, "notice": notice,
            "verified": has_completed_order_payment(order) if order else False,
            "can_prepare": self.staff.has_perm("orders.prepare_pickup"),
            "can_release": self.staff.has_perm("orders.release_pickup"),
        }, status)

    @staticmethod
    def _find(reference):
        return Order.objects.filter(
            receipt_number=reference.strip().upper(), delivery_region__in=PICKUP_REGIONS,
        ).prefetch_related("items__product").first() if reference else None

    def get(self, request):
        reference = request.GET.get("order", "")
        order = self._find(reference)
        return self._render(request, order, error="Pickup order not found." if reference and not order else "")

    def post(self, request):
        order = self._find(request.POST.get("order", ""))
        if not order:
            return self._render(request, error="Pickup order not found.", status=404)
        if limit_attempts(f"pickup-staff:{self.staff.pk}", 20):
            return self._render(request, order, error="Please wait a minute before trying again.", status=429)
        try:
            action = request.POST.get("action")
            if action == "prepare":
                prepare_pickup(order.pk, self.staff)
                notice = "Order is ready. The customer can generate a pickup code from their order page."
            elif action == "release":
                release_pickup(order.pk, self.staff, request.POST.get("code", "").strip())
                notice = "Collection recorded."
            else:
                raise ValueError("Choose a collection action.")
        except ValueError as exc:
            return self._render(request, order, error=str(exc), status=400)
        return self._render(request, order, notice=notice)
