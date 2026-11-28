from django.conf import settings
from django.db import transaction
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils import timezone
from django.utils.crypto import get_random_string
import logging
import re
import secrets
from urllib.parse import urlencode

from rest_framework import serializers as drf_serializers

from .models import User
from .serializers import RegisterSerializer
from .security import log_auth_event
from .authentication import invalidate_all_user_tokens

logger = logging.getLogger("apps.accounts")


def _ensure_aware(dt):
    if not dt:
        return dt
    return timezone.make_aware(dt, timezone.get_current_timezone()) if timezone.is_naive(dt) else dt


def _get_frontend_origin():
    candidates = [
        getattr(settings, "FRONTEND_URL", ""),
        getattr(settings, "SITE_URL", ""),
        *(getattr(settings, "CORS_ALLOWED_ORIGINS", []) or []),
    ]

    allowed_hosts = [host for host in getattr(settings, "ALLOWED_HOSTS", []) if host and host not in {"*", "localhost", "127.0.0.1"}]
    if allowed_hosts:
        candidates.append(f"https://{allowed_hosts[0]}")

    for candidate in candidates:
        value = (candidate or "").strip().rstrip("/")
        if not value:
            continue
        # Never email links to a dev machine — a localhost CORS entry used to
        # win the candidate order and every emailed link 404'd for customers.
        if "localhost" in value or "127.0.0.1" in value or "0.0.0.0" in value:
            continue
        if value.startswith(("http://", "https://")):
            return value
        if "." in value:
            return f"https://{value.lstrip('/')}"

    return "https://malaikanest.com"


def _build_frontend_url(path, **params):
    origin = _get_frontend_origin()
    clean_path = "/" + str(path or "").lstrip("/")
    query = urlencode({key: value for key, value in params.items() if value})
    return f"{origin}{clean_path}" + (f"?{query}" if query else "")


class AuthService:
    @staticmethod
    def register_user(data, ip, user_agent):
        serializer = RegisterSerializer(data=data)

        # Anti-enumeration: if the email/phone already exists, do NOT surface a
        # validation error (that is an account-existence oracle). Instead accept
        # the request and return the same generic success response as a fresh
        # signup — the real user simply gets no email. Throttling (2/hour/IP)
        # plus the captcha gate keep this from being abused as a spam channel.
        try:
            serializer.is_valid(raise_exception=True)
        except drf_serializers.ValidationError as exc:
            flat = []
            for v in (exc.detail.values() if hasattr(exc.detail, "values") else [exc.detail]):
                flat.extend(v if hasattr(v, "__iter__") and not isinstance(v, str) else [v])
            joined = " ".join(str(v) for v in flat)
            if "already exists" in joined:
                log_auth_event(
                    "register_duplicate_suppressed",
                    email=data.get("email", ""),
                    ip=ip,
                    user_agent=user_agent,
                )
                return (
                    {
                        "message": "Registration successful. Please check your email to verify your account.",
                    },
                    False,
                )
            raise

        user = serializer.save(is_active=True)

        email_sent = AuthService.start_email_verification(user)

        log_auth_event("register_success", email=user.email, ip=ip, user_agent=user_agent, email_sent=email_sent)

        return user, email_sent

    @staticmethod
    def email_verification_token(user):
        # The generation stored on the user is not a credential. The signature
        # also requires the application secret and is tied to this email.
        payload = f"{user.pk}:{user.email}:{user.verification_token}"
        signature = salted_hmac("malaika.email-verification", payload, algorithm="sha256").hexdigest()
        return f"{user.verification_token}.{signature}"

    @staticmethod
    def start_email_verification(user):
        from apps.core.transactional_email import queue

        with transaction.atomic():
            current = User.objects.select_for_update().get(pk=user.pk)
            if current.is_email_verified or not current.is_active:
                return False
            now = timezone.now()
            expires_at = current.verification_token_expires
            if expires_at and expires_at > now + timezone.timedelta(hours=23, minutes=58):
                return True
            generation = "v2." + secrets.token_urlsafe(18)
            current.verification_token = generation
            current.verification_token_expires = now + timezone.timedelta(hours=24)
            current.save(update_fields=["verification_token", "verification_token_expires"])
            queue("verification", current.pk, generation=generation)
        return True

    @staticmethod
    def verify_email(token):
        from apps.core.transactional_email import queue

        invalid = "This verification link is invalid or expired. Request a new one from your account."
        if not isinstance(token, str) or len(token) > 92:
            raise ValueError(invalid)
        signed = re.fullmatch(r"(v2\.[A-Za-z0-9_-]{24})\.[a-f0-9]{64}", token)
        legacy = re.fullmatch(r"[A-Za-z0-9]{64}", token)
        if not signed and not legacy:
            raise ValueError(invalid)
        with transaction.atomic():
            eligible = User.objects.select_for_update().filter(
                verification_token_expires__gt=timezone.now(),
                is_active=True, is_email_verified=False,
            )
            if signed:
                user = eligible.filter(verification_token=signed[1]).first()
                if not user or not constant_time_compare(AuthService.email_verification_token(user), token):
                    raise ValueError(invalid)
            else:
                user = eligible.filter(verification_token=token).first()
                if not user:
                    raise ValueError(invalid)
            user.is_email_verified = True
            user.verification_token = None
            user.verification_token_expires = None
            user.save(update_fields=["is_email_verified", "verification_token", "verification_token_expires"])
            queue("welcome", user.pk)
        return True

    @staticmethod
    def resend_verification_email(email):
        if not isinstance(email, str) or not email.strip():
            raise ValueError("Email is required")
        user = User.objects.filter(email__iexact=email.strip(), is_active=True, is_email_verified=False).first()
        if user:
            AuthService.start_email_verification(user)
        return True

    @staticmethod
    def is_email_configured():
        if getattr(settings, "EMAIL_BACKEND", None) == "django.core.mail.backends.console.EmailBackend":
            return True
        return all([
            getattr(settings, "EMAIL_HOST", None),
            getattr(settings, "EMAIL_HOST_USER", None),
            getattr(settings, "EMAIL_HOST_PASSWORD", None),
            getattr(settings, "DEFAULT_FROM_EMAIL", None),
        ])

    @staticmethod
    def request_password_reset(email):
        if not AuthService.is_email_configured():
            logger.error("Email not configured.")
            raise RuntimeError("Password reset is not configured. Please contact support.")

        if not email:
            raise ValueError("Email is required")

        try:
            user = User.objects.get(email=email, is_staff=False)
        except User.DoesNotExist:
            return True

        # 6-digit OTP code. The same code works via the email link or typed
        # into the reset form, so customers can reset from any device.
        import secrets
        token = f"{secrets.randbelow(1000000):06d}"
        user.password_reset_token = token
        user.password_reset_expires = timezone.now() + timezone.timedelta(minutes=15)
        user.save()

        # Server-rendered reset page (the Next.js route this used to point at
        # is not part of the lean production deployment).
        reset_url = _build_frontend_url("account/reset/", token=token)

        from apps.core.email_service import EmailService
        ok, msg = EmailService.send_password_reset(email, reset_url, code=token)
        if not ok:
            logger.error("Failed to send password reset email: %s", msg)
            raise RuntimeError("Failed to send reset email. Please try again later.")

        return True

    @staticmethod
    def confirm_password_reset(token, new_password):
        if not token or not new_password:
            raise ValueError("Token and new password are required")

        user = User.objects.filter(password_reset_token=token, is_staff=False).order_by('pk').first()
        if user is None:
            raise ValueError("Invalid token")

        expires_at = _ensure_aware(user.password_reset_expires)
        if not expires_at or expires_at < timezone.now():
            raise ValueError("Token has expired")

        from .serializers import validate_password_strength
        try:
            validate_password_strength(new_password)
        except Exception as e:
            raise ValueError(str(e))

        user.set_password(new_password)
        user.password_reset_token = None
        user.password_reset_expires = None
        user.save()

        # Invalidate any outstanding refresh tokens (password reset = logout everywhere).
        invalidate_all_user_tokens(user)

        return True
