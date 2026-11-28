"""Authenticator enrolment and access checks for privileged staff sessions."""
from base64 import b64encode
from io import BytesIO

import qrcode
from django.conf import settings
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache
from django_otp import login as otp_login
from django_otp.plugins.otp_totp.models import TOTPDevice

from .models import User


def is_privileged(user):
    return bool(
        user and user.is_authenticated and user.is_active
        and (user.is_staff or user.is_superuser or user.role == User.ROLE_ADMIN)
    )


def has_verified_staff_session(request, user):
    session_user = getattr(getattr(request, "_request", request), "user", None)
    device = getattr(session_user, "otp_device", None)
    return bool(session_user and session_user.pk == user.pk and device and device.confirmed)


def staff_mfa_needed(request, user):
    if not is_privileged(user) or has_verified_staff_session(request, user):
        return False
    return settings.STAFF_MFA_ENFORCE or TOTPDevice.objects.filter(user=user, confirmed=True).exists()


class StaffMfaMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not staff_mfa_needed(request, request.user):
            return self.get_response(request)
        exits = {reverse("staff-mfa"), reverse("admin:logout"), reverse("storefront:signout")}
        if request.path_info in exits:
            return self.get_response(request)
        if request.path_info.startswith("/api/"):
            return JsonResponse({"detail": "Confirm your staff authenticator to continue."}, status=403)
        if request.method in {"GET", "HEAD"}:
            return redirect("staff-mfa")
        return HttpResponseForbidden("Confirm your staff authenticator to continue.")


@method_decorator(never_cache, name="dispatch")
class StaffMfaView(View):
    setup_key = "staff_authenticator_setup"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('admin:login')}?next={reverse('staff-mfa')}")
        if not request.user.is_active or not request.user.is_staff:
            raise PermissionDenied
        authorized = getattr(settings, "ADMIN_AUTHORIZED_EMAILS", [])
        if authorized and request.user.email.lower() not in {email.lower() for email in authorized}:
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def _current_setup(self, request):
        setup = request.session.get(self.setup_key, {})
        if setup.get("expires", 0) <= timezone.now().timestamp():
            return None
        return setup.get("device")

    def _render(self, request, error="", status=200):
        context = {"error": error}
        if has_verified_staff_session(request, request.user):
            context["state"] = "verified"
        elif TOTPDevice.objects.filter(user=request.user, confirmed=True).exists():
            context["state"] = "challenge"
        elif settings.STAFF_MFA_ENFORCE:
            context["state"] = "contact"
        else:
            pending = TOTPDevice.objects.filter(
                user=request.user, pk=self._current_setup(request), confirmed=False,
            ).first()
            if pending:
                image = BytesIO()
                qrcode.make(pending.config_url).save(image, format="PNG")
                context.update(state="setup", qr_image=b64encode(image.getvalue()).decode("ascii"))
            else:
                context["state"] = "enroll"
        response = render(request, "storefront/staff_mfa.html", context, status=status)
        response["Referrer-Policy"] = "same-origin"
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response

    def get(self, request):
        return self._render(request)

    def post(self, request):
        if request.POST.get("action") == "start":
            return self._start(request)
        return self._confirm(request)

    def _start(self, request):
        if settings.STAFF_MFA_ENFORCE:
            raise PermissionDenied
        now = timezone.now()
        key = f"staff-mfa-password:{request.user.pk}"
        cache.add(key, 0, timeout=120)
        try:
            attempts = cache.incr(key)
        except ValueError:
            cache.add(key, 1, timeout=120)
            attempts = 1
        if attempts > 5:
            return self._render(request, "Please wait two minutes and try again.", 429)
        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=request.user.pk, is_staff=True, is_active=True)
            if TOTPDevice.objects.filter(user=user, confirmed=True).exists():
                raise PermissionDenied
            if not user.check_password(request.POST.get("password", "")):
                return self._render(request, "Enter your current Store Manager password.", 400)
            TOTPDevice.objects.filter(user=user, confirmed=False).delete()
            device = TOTPDevice.objects.create(user=user, name="Store Manager", confirmed=False, tolerance=1)
        request.session.cycle_key()
        request.session[self.setup_key] = {"device": device.pk, "expires": now.timestamp() + 600}
        return redirect("staff-mfa")

    def _confirm(self, request):
        value = request.POST.get("code", "").strip()
        if len(value) != 6 or not value.isascii() or not value.isdigit():
            return self._render(request, "Enter the six-digit code from your authenticator.", 400)
        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=request.user.pk, is_staff=True, is_active=True)
            devices = TOTPDevice.objects.select_for_update().filter(user=user, confirmed=True)
            device = devices.order_by("pk").first()
            enrolling = device is None and not settings.STAFF_MFA_ENFORCE
            if enrolling:
                device = TOTPDevice.objects.select_for_update().filter(
                    user=user, pk=self._current_setup(request), confirmed=False,
                ).first()
            if not device or not device.verify_token(value):
                return self._render(request, "That code could not be confirmed. Wait for the next code and try again.", 400)
            if enrolling:
                device.confirmed = True
                device.save(update_fields=["confirmed"])
                LogEntry.objects.create(
                    user_id=user.pk, content_type=ContentType.objects.get_for_model(User),
                    object_id=str(user.pk), object_repr="Staff account",
                    action_flag=CHANGE, change_message="Staff authenticator enrolled.",
                )
        request.session.pop(self.setup_key, None)
        request.session.cycle_key()
        otp_login(request, device)
        return redirect("admin-dashboard")
