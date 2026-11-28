import re
import secrets

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from rest_framework import serializers as drf_serializers

from .models import User
from .serializers import RegisterSerializer
from .security import log_auth_event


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
    def password_reset_link_token(user):
        generation = user.password_reset_token
        payload = f"{user.pk}:{user.email}:{user.password}:{user.token_version}:{generation}"
        signature = salted_hmac("malaika.password-reset", payload, algorithm="sha256").hexdigest()
        return f"{generation}.{signature}"

    @staticmethod
    def request_password_reset(email):
        from apps.core.transactional_email import queue

        if not isinstance(email, str) or not email.strip():
            raise ValueError("Email is required")
        with transaction.atomic():
            user = User.objects.select_for_update().filter(
                email__iexact=email.strip(), is_active=True, role=User.ROLE_CUSTOMER,
                is_staff=False, is_superuser=False,
            ).first()
            if user is None:
                return True
            now = timezone.now()
            if user.password_reset_expires and user.password_reset_expires > now + timezone.timedelta(minutes=13):
                return True
            generation = "r2." + secrets.token_urlsafe(18)
            user.password_reset_token = generation
            user.password_reset_expires = now + timezone.timedelta(minutes=15)
            user.save(update_fields=["password_reset_token", "password_reset_expires"])
            queue("password_reset", user.pk, generation=generation)
        return True

    @staticmethod
    def confirm_password_reset(token, new_password):
        from apps.core.transactional_email import queue
        from .serializers import validate_password_strength

        invalid = "This reset link is invalid or expired. Request a new link."
        if not isinstance(token, str) or len(token) != 92:
            raise ValueError(invalid)
        if not isinstance(new_password, str) or not 8 <= len(new_password) <= 128:
            raise ValueError("Choose a password between 8 and 128 characters.")
        signed = re.fullmatch(r"(r2\.[A-Za-z0-9_-]{24})\.[a-f0-9]{64}", token)
        if signed is None:
            raise ValueError(invalid)

        with transaction.atomic():
            user = User.objects.select_for_update().filter(
                password_reset_token=signed[1], password_reset_expires__gt=timezone.now(),
                is_active=True, role=User.ROLE_CUSTOMER, is_staff=False, is_superuser=False,
            ).first()
            if not user or not constant_time_compare(AuthService.password_reset_link_token(user), token):
                raise ValueError(invalid)
            try:
                validate_password_strength(new_password)
                validate_password(new_password, user=user)
            except drf_serializers.ValidationError as exc:
                raise ValueError(str(exc.detail[0])) from exc
            except ValidationError as exc:
                raise ValueError(exc.messages[0]) from exc

            user.set_password(new_password)
            user.password_reset_token = None
            user.password_reset_expires = None
            user.token_version += 1
            user.save(update_fields=["password", "password_reset_token", "password_reset_expires", "token_version"])
            queue("password_changed", user.pk, generation=str(user.token_version))
        return True
