"""
JWT Authentication with Refresh Token Rotation
Provides secure token handling with automatic rotation
"""
import logging
from datetime import timedelta
from django.utils import timezone
from django.conf import settings
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import PermissionDenied
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.settings import api_settings

logger = logging.getLogger('security')


def is_authorized_admin(email: str) -> bool:
    """Check if an email is authorized for admin access."""
    authorized = getattr(settings, 'ADMIN_AUTHORIZED_EMAILS', [])
    if not authorized:
        # No allowlist configured: allow staff, but say so loudly. The old code
        # checked settings.PRODUCTION, which is never defined — that silently
        # took the "development" branch in production too. Set
        # ADMIN_AUTHORIZED_EMAILS to actually enforce a second gate.
        logger.warning("ADMIN_AUTHORIZED_EMAILS is not configured; staff access is allowed without the email allowlist")
        return True
    return email.lower() in [e.lower() for e in authorized]


class StoreStaffSessionAuthentication(SessionAuthentication):
    """Allow the classic staff sign-in to authorize Store Manager API requests."""

    def authenticate(self, request):
        user = getattr(request._request, "user", None)
        if not user or not user.is_staff:
            return None
        # Check if user's email is authorized for admin access
        if user.is_staff and not is_authorized_admin(user.email):
            logger.warning(f"Unauthorized admin access attempt from email: {user.email}")
            return None
        return super().authenticate(request)


class CookieJWTAuthentication(JWTAuthentication):
    """
    Custom authentication class that checks for the 'access_token' in
    HTTPOnly/secure cookies instead of just the Authorization header.
    Enforces explicit CSRF checks on mutating requests when cookie-authenticated
    and verifies User.token_version to reject revoked tokens immediately.
    """
    def enforce_csrf(self, request):
        from rest_framework.authentication import CSRFCheck
        from rest_framework import exceptions

        def dummy_get_response(request):
            return None

        check = CSRFCheck(dummy_get_response)
        check.process_request(request)
        reason = check.process_view(request, None, (), {})
        if reason:
            raise exceptions.PermissionDenied(f"CSRF Failed: {reason}")

    def authenticate(self, request):
        # Default behavior: checks Authorization header first
        header = self.get_header(request)
        is_cookie_auth = False

        if header is None:
            # If no Authorization header, look for cookie
            raw_token = request.COOKIES.get('access_token')
            if not raw_token:
                return None
            is_cookie_auth = True
        else:
            raw_token = self.get_raw_token(header)
            if raw_token is None:
                return None

        # G05: When authenticating mutating requests via cookie, require valid CSRF
        if is_cookie_auth and request.method not in ("GET", "HEAD", "OPTIONS", "TRACE"):
            self.enforce_csrf(request)

        # Important: if the cookie contains an expired/invalid token we should
        # treat it as "no credentials" instead of hard-failing the request.
        # Otherwise public endpoints and the refresh endpoint get stuck in 401 loops.
        try:
            validated_token = self.get_validated_token(raw_token)

            # Validate against cache blacklist if present
            from django.core.cache import cache
            jti = validated_token.payload.get('jti')
            if jti and cache.get(f"blacklisted_jti_{jti}"):
                if header is not None:
                    raise InvalidToken("Token has been blacklisted")
                return None

        except (InvalidToken, TokenError):
            # If the client explicitly sent an Authorization header, keep strict behavior.
            if header is not None:
                raise
            return None

        user = self.get_user(validated_token)
        from .staff_mfa import staff_mfa_needed

        if staff_mfa_needed(request, user):
            raise PermissionDenied("Confirm your staff authenticator to continue.")
        return user, validated_token

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if not user.is_active:
            raise InvalidToken("User account is disabled")

        # G05: Verify token_version against current user state
        token_version = validated_token.payload.get("token_version", 1)
        if getattr(user, "token_version", 1) != token_version:
            raise InvalidToken("Token has been revoked (password changed or logged out)")

        # Restrict admin access to authorized emails only
        if user.is_staff and not is_authorized_admin(user.email):
            logger.warning(f"Unauthorized admin access attempt via JWT from email: {user.email}")
            raise InvalidToken("Unauthorized admin access")

        return user


class JWTAuthenticationWithRotation(JWTAuthentication):
    """
    JWT Authentication with automatic refresh token rotation.
    Implements refresh token rotation to prevent token reuse attacks.
    """
    
    def authenticate(self, request):
        result = super().authenticate(request)
        
        if result is None:
            return None
            
        user, validated_token = result
        from .staff_mfa import staff_mfa_needed

        if staff_mfa_needed(request, user):
            raise PermissionDenied("Confirm your staff authenticator to continue.")
        
        # Check if token is about to expire (within 5 minutes)
        if self._token_is_expiring_soon(validated_token):
            # Token is expiring soon, but we don't auto-refresh here
            # The frontend should use the refresh endpoint
            pass
        
        # Log successful authentication
        logger.info(f"User {user.email} authenticated successfully")
        
        return (user, validated_token)
    
    def _token_is_expiring_soon(self, token, threshold_minutes=5):
        """Check if token will expire within threshold minutes"""
        try:
            exp = token.payload.get('exp')
            if exp:
                from datetime import datetime
                expiry = datetime.fromtimestamp(exp, tz=timezone.utc)
                threshold = timedelta(minutes=threshold_minutes)
                return expiry - timezone.now() < threshold
        except Exception:
            logger.debug("Token expiry check failed")
        return False
    
    def get_user(self, validated_token):
        """
        Override to add additional security checks
        """
        user = super().get_user(validated_token)
        
        # Check if user is active
        if not user.is_active:
            raise InvalidToken("User account is disabled")
        
        # Restrict admin access to authorized emails only
        if user.is_staff and not is_authorized_admin(user.email):
            logger.warning(f"Unauthorized admin access attempt via JWT rotation from email: {user.email}")
            raise InvalidToken("Unauthorized admin access")
        
        return user


class TokenRotationMixin:
    """
    Mixin to handle refresh token rotation
    """
    
    @classmethod
    def get_token(cls, user):
        from rest_framework_simplejwt.tokens import RefreshToken
        
        # Invalidate any existing tokens for this user
        # This prevents token reuse after logout
        token = RefreshToken.for_user(user)
        
        # Add custom claims
        token['email'] = user.email
        token['role'] = user.role
        token['is_admin'] = user.is_staff

        # Set absolute expiry
        from datetime import timedelta
        from django.conf import settings

        # Add token version for invalidation. User.token_version is the source of
        # truth (the dead `user.profile.token_version` reference has been removed);
        # bumping it on password change/logout-everywhere revokes outstanding tokens.
        token['token_version'] = user.token_version
        
        return token
    
    def refresh(self, request):
        """
        Override to implement refresh token rotation
        """
        from rest_framework.response import Response
        from rest_framework import status
        
        try:
            refresh_token = request.data.get('refresh')
            
            if not refresh_token:
                return Response(
                    {'detail': 'Refresh token is required'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            # Validate the refresh token
            token = RefreshToken(refresh_token)
            
            # Check token version
            token_version = token.payload.get('token_version', 1)

            # Get user and check version
            user = self.user_from_token(token)
            # A bumped token_version means the user changed their password (or hit
            # logout-everywhere); treat the token as revoked.
            if user.token_version != token_version:
                # Token was invalidated
                return Response(
                    {'detail': 'Token has been revoked'},
                    status=status.HTTP_401_UNAUTHORIZED
                )
            
            # Generate new tokens (rotation)
            new_token = self.get_token(user)
            
            # Blacklist old refresh token
            token.blacklist()
            
            return Response({
                'access': str(new_token.access_token),
                'refresh': str(new_token),
            })
            
        except TokenError as e:
            return Response(
                {'detail': str(e)},
                status=status.HTTP_401_UNAUTHORIZED
            )


def invalidate_all_user_tokens(user):
    """
    Invalidate all tokens for a user by incrementing their token version.
    Call this when the user changes password or is disabled/logged out everywhere.
    Outstanding refresh tokens will fail the version check at refresh time.
    """
    from django.db import transaction

    with transaction.atomic():
        # Refresh to avoid lost updates and ensure we bump the latest value.
        user = type(user).objects.select_for_update().get(pk=user.pk)
        user.token_version += 1
        # NOTE: User has no `updated_at` field (it extends AbstractBaseUser, not
        # BaseModel) — naming it in update_fields raises ValueError and, inside
        # the password-reset atomic block, silently rolls the password change back.
        user.save(update_fields=["token_version"])
        logger.warning(f"All tokens invalidated for user {user.email}")
