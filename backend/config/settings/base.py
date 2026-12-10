import os
import urllib.parse
from pathlib import Path
from datetime import timedelta
from django.core.exceptions import ImproperlyConfigured
from corsheaders.defaults import default_headers

# Load environment variables from the environment-specific dotenv file.
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent

settings_module = os.getenv("DJANGO_SETTINGS_MODULE", "")
production_env_requested = (
    os.getenv("DJANGO_ENV", "").lower() == "prod"
    or os.getenv("ENVIRONMENT", "").lower() == "production"
    or os.getenv("DJANGO_PRODUCTION", "").lower() in {"1", "true", "yes"}
    or settings_module.endswith(".prod")
)

env_files = [BASE_DIR / ".env"]
if production_env_requested:
    env_files = [BASE_DIR / ".env.production", *env_files]

for env_file in env_files:
    if env_file.exists():
        load_dotenv(env_file, override=False)

def get_env_or_crash(var_name):
    import os
    from django.core.exceptions import ImproperlyConfigured
    val = os.getenv(var_name)
    if not val:
        raise ImproperlyConfigured(f"{var_name} environment variable is strictly required by the Behavioral Contract.")
    return val

SECRET_KEY = get_env_or_crash("SECRET_KEY")

# Admin URL prefix (default: /manage-store/). Backwards-compatible with legacy ADMIN_URL_SECRET.
PASSWORD_RESET_TIMEOUT = 3600
ADMIN_URL_PREFIX = (os.getenv("ADMIN_URL_PREFIX") or os.getenv("ADMIN_URL_SECRET") or "manage-store").strip("/")

# Authorized admin emails — only these emails can access Django admin / manage-store
# Comma-separated list. In production, must be set. In dev, defaults to allow all staff.
ADMIN_AUTHORIZED_EMAILS = [
    e.strip().lower() for e in os.getenv("ADMIN_AUTHORIZED_EMAILS", "").split(",") if e.strip()
]

ALLOWED_HOSTS = [
    h.strip() for h in os.getenv("ALLOWED_HOSTS", "localhost").split(",") if h.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "django_filters",
    "corsheaders",
    "django_celery_beat",
    # Cloudinary media storage backend (used in prod via STORAGES["default"]).
    "cloudinary_storage",
    "cloudinary",
    "channels",
    "apps.accounts",
    "apps.products",
    "apps.orders",
    "apps.payments",
    "apps.core",
    # Phase 5 backend hardening
    "drf_spectacular",
    "django_extensions",
    # TOTP 2FA for Admin
    "django_otp",
    "django_otp.plugins.otp_totp",
    "apps.storefront",
]

MIDDLEWARE = [
    "django.middleware.gzip.GZipMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "apps.core.middleware.SecurityHeadersMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django_otp.middleware.OTPMiddleware",
    "apps.accounts.staff_mfa.StaffMfaMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.core.idempotency.IdempotencyMiddleware",
    "apps.core.middleware.RateLimitMiddleware",
    "apps.core.middleware.RequestLoggingMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.storefront.context_processors.storefront_context",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels.layers.InMemoryChannelLayer",
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Auth redirects — the Django defaults (/accounts/login/) don't exist on this
# site; without these, login-required redirects 404.
LOGIN_URL = "/account/signin/"
LOGIN_REDIRECT_URL = "/account/"
LOGOUT_REDIRECT_URL = "/"

AUTH_USER_MODEL = "accounts.User"

# Custom authentication backend for email-based login
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Nairobi"
USE_I18N = True
USE_L10N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
# Public distribution certificate from Play Console's Digital Asset Links JSON.
PLAY_APP_SIGNING_SHA256 = os.getenv(
    "PLAY_APP_SIGNING_SHA256",
    "21:81:3C:CC:C2:E9:D3:47:05:67:EA:50:3A:21:ED:FD:79:D9:42:97:42:6D:8B:DA:6F:48:A9:E5:F8:78:AE:2F",
)

# Versioned static assets can be cached for a year (we bump ?v= on every change).
WHITENOISE_MAX_AGE = 31536000


def storefront_static_headers(headers, path, url):
    # The dashboard document references hashed Vite assets and must revalidate.
    if url == "/static/adminapp/index.html":
        headers["Cache-Control"] = "no-store"


WHITENOISE_ADD_HEADERS_FUNCTION = storefront_static_headers
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "apps.accounts.authentication.CookieJWTAuthentication",
        "apps.accounts.authentication.StoreStaffSessionAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticatedOrReadOnly",
    ),
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.ScopedRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "mpesa_callback": "120/min",
        "anon": "1200/hour",
        "user": "5000/hour",
        "payments": "10/minute",
        "login": "5/minute",
        "password_reset": "5/hour",
        # Referenced by PasswordResetConfirmThrottle (apps/accounts/views.py).
        # The class also pins rate="10/hour", but keep the scope defined so the
        # throttle can never raise ImproperlyConfigured.
        "password_reset_confirm": "10/hour",
        # Each of these throttles also pins its rate in code; keep the scopes
        # declared here so a future refactor can't raise ImproperlyConfigured.
        "register": "2/hour",
        "resend_verification": "3/hour",
        "contact_form": "5/hour",
        "data_export": "1/day",
        "cart": "60/minute",  # Cart operations
        "order": "20/minute",  # Order operations
    },
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 24,
    "DEFAULT_RENDERER_CLASSES": [
        "apps.core.renderers.StandardJSONRenderer",
    ],
    "EXCEPTION_HANDLER": "apps.core.exceptions.custom_exception_handler",
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

# OpenAPI schema generation (Phase 5) — served at /api/schema/.
SPECTACULAR_SETTINGS = {
    "TITLE": "Malaika Nest API",
    "DESCRIPTION": "E-commerce platform for baby and children's clothing in Kenya.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "CONTACT": {"name": "Malaika Nest", "email": "hello@malaikanest.com"},
    "LICENSE": {"name": "Proprietary"},
    "SERVE_PERMISSIONS": ["rest_framework.permissions.AllowAny"],
}

SIMPLE_JWT = {
    "ALGORITHM": "HS256",
    "SIGNING_KEY": os.getenv("SIMPLE_JWT_SECRET") or SECRET_KEY,
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=int(os.getenv("ACCESS_TOKEN_MINUTES", "15"))),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=int(os.getenv("REFRESH_TOKEN_DAYS", "7"))),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_COOKIE": "refresh_token",
    "AUTH_COOKIE_SECURE": os.getenv("AUTH_COOKIE_SECURE", "true").strip().lower() in {"1", "true", "yes", "on"},
    "AUTH_COOKIE_HTTP_ONLY": True,
    "AUTH_COOKIE_SAMESITE": os.getenv("AUTH_COOKIE_SAMESITE", "Lax"),
}

# SECURITY: require a dedicated SIMPLE_JWT_SECRET in production so a leaked
# session-cookie SECRET_KEY doesn't also expose the JWT signing key. In
# development we fall back to SECRET_KEY so local setup "just works".
if production_env_requested and not os.getenv("SIMPLE_JWT_SECRET"):
    raise ImproperlyConfigured(
        "SIMPLE_JWT_SECRET environment variable is strictly required in production. "
        "Reusing SECRET_KEY for JWT signing is rejected."
    )

# TOTP 2FA for Admin (django-otp)
OTP_TOTP_ISSUER = "Malaika Nest Admin"
OTP_TOTP_DIGITS = 6
OTP_TOTP_INTERVAL = 30
OTP_TOTP_THROTTLE_FACTOR = 1  # Allow 1 attempt per interval
STAFF_MFA_ENFORCE = os.getenv("STAFF_MFA_ENFORCE", "false").strip().lower() == "true"

# Optional cookie domain so auth works across www/non-www.
# Example: ".malaikanest.com"
AUTH_COOKIE_DOMAIN = os.getenv("AUTH_COOKIE_DOMAIN") or None

_cors_env = os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:3000")
CORS_ALLOWED_ORIGINS = [u.strip() for u in _cors_env.split(",") if u.strip()]

# Essential for session cookies (guest cart) and HTTPOnly JWTs to work across domains
CORS_ALLOW_CREDENTIALS = True

# Allow common cache headers sent by browsers/proxies during CORS preflight.
CORS_ALLOW_HEADERS = list(default_headers) + [
    "cache-control",
    "pragma",
    "expires",
    "x-no-auth-redirect",
]

# Valid redirect hosts for open redirect protection
VALID_REDIRECT_HOSTS = [
    "malaikanest.com",
    "www.malaikanest.com",
    "api.malaikanest.com",
]

_csrf_env = os.getenv("CSRF_TRUSTED_ORIGINS", "")
if _csrf_env:
    CSRF_TRUSTED_ORIGINS = [u.strip() for u in _csrf_env.split(",") if u.strip()]
else:

    def _ensure_scheme(origin):
        return origin if origin.startswith("http") else f"https://{origin}"

    CSRF_TRUSTED_ORIGINS = [_ensure_scheme(u) for u in CORS_ALLOWED_ORIGINS]

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

#
# Email
# - Dev/local: console backend by default (no env required)
# - Prod: SMTP backend with required env vars
#
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "Malaika Nest <hello@malaikanest.com>")

_email_host = (os.getenv("EMAIL_HOST") or "").strip()
if production_env_requested:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = get_env_or_crash("EMAIL_HOST")
    EMAIL_PORT = int(os.getenv("EMAIL_PORT", 587))
    EMAIL_HOST_USER = get_env_or_crash("EMAIL_HOST_USER")
    EMAIL_HOST_PASSWORD = get_env_or_crash("EMAIL_HOST_PASSWORD")
    EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").strip().lower() in {"1", "true", "yes", "on"}
else:
    if _email_host:
        EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
        EMAIL_HOST = _email_host
        EMAIL_PORT = int(os.getenv("EMAIL_PORT", 587))
        EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
        EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
        EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").strip().lower() in {"1", "true", "yes", "on"}
    else:
        EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# Redis + Celery
REDIS_URL = os.getenv("REDIS_URL", os.getenv("REDIS_TLS_URL", "redis://127.0.0.1:6379/0"))
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", REDIS_URL)
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", CELERY_BROKER_URL)
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_ENABLE_UTC = True
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_TRACK_STARTED = True

CELERY_BEAT_SCHEDULE = {
    "mpesa-verification-queue": {
        "task": "apps.payments.tasks.process_mpesa_query_queue",
        "schedule": timedelta(seconds=10),
    },
    # Transactional Outbox relay (system-design-101: event-driven / reliable
    # messaging). Polls OutboxEvent rows every 30s and dispatches them to the
    # async workers so payment side effects (reduce inventory, invoice, email,
    # restock) are never lost on process crashes.
    "outbox-process-every-30s": {
        "task": "apps.core.tasks.process_outbox",
        "schedule": timedelta(seconds=30),
    },
    # Lightweight RED alerting (system-design-101: monitoring). Detects payment
    # failure spikes and pages admins via the existing critical-alert task.
    "payments-failure-alert-every-5-min": {
        "task": "apps.core.tasks.payments_failure_alert",
        "schedule": timedelta(minutes=5),
    },
    # Reconcile any M-Pesa payments where the callback was missed or delayed.
    # Runs every 15 minutes — catches payments that have been initiated but
    # have no callback after 5+ minutes.  Limit 500 prevents runaway queries.
    "payments-reconcile-every-15-min": {
        "task": "apps.payments.tasks.reconcile_payments_task",
        "schedule": timedelta(minutes=15),
        "args": (5, 500),
    },
    "cleanup-old-guest-carts-hourly": {
        "task": "apps.orders.tasks.cleanup_old_guest_carts",
        "schedule": timedelta(hours=1),
    },
    "products-low-stock-daily": {
        "task": "apps.products.tasks.low_stock_check",
        "schedule": timedelta(days=1),
    },
    # Cancel pending orders older than 24h and restore their inventory
    # reservations. Without this, abandoned checkouts lock up stock forever
    # (system-design-101: inventory reservation leak prevention).
    "orders-cancel-stale-pending-hourly": {
        "task": "apps.orders.tasks.cancel_stale_pending_orders",
        "schedule": timedelta(hours=1),
    },
    # GDPR data export archive cleanup — deletes expired archives every 6 hours.
    "data-export-cleanup-every-6-hours": {
        "task": "apps.core.tasks.clean_expired_data_exports",
        "schedule": timedelta(hours=6),
    },
    # Lightweight SMTP health check — alerts admins if Brevo SMTP goes down.
    "email-health-check-every-30-min": {
        "task": "apps.core.tasks.email_health_check",
        "schedule": timedelta(minutes=30),
    },
}

# Default DB pooling value used by dev/prod settings.
DB_CONN_MAX_AGE = int(os.getenv("DB_CONN_MAX_AGE", "600"))

# Media storage: filesystem by default; switch to Cloudinary when configured.
_cloud_name = os.getenv("CLOUDINARY_CLOUD_NAME") or os.getenv("CLOUDINARY_NAME") or os.getenv("CLOUDINARY_CLOUD")
_cloud_key = os.getenv("CLOUDINARY_API_KEY") or os.getenv("CLOUDINARY_KEY")
_cloud_secret = os.getenv("CLOUDINARY_API_SECRET") or os.getenv("CLOUDINARY_SECRET")

if _cloud_name and _cloud_key and _cloud_secret:
    # The Cloudinary SDK reads Django settings at import time. Defer its
    # import until the configured application or storage backend is loaded.
    CLOUDINARY = {
        "cloud_name": _cloud_name,
        "api_key": _cloud_key,
        "api_secret": _cloud_secret,
        "secure": True,
        "force_version": False,
    }
    STORAGES = {
        "default": {"BACKEND": "cloudinary_storage.storage.MediaCloudinaryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
else:
    STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }

# Baseline security (prod overrides tighten).
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
SECURE_SSL_REDIRECT = False
SECURE_HSTS_SECONDS = 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
X_FRAME_OPTIONS = "DENY"

# Custom: where the frontend should send missing-content traffic.
CONTENT_NOT_FOUND_URL = os.getenv("CONTENT_NOT_FOUND_URL", "/")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {module} {process:d} {thread:d} {message}",
            "style": "{",
        },
        "simple": {
            "format": "{levelname} {asctime} {module} {message}",
            "style": "{",
        },
        "json": {
            "()": "apps.core.logging.JsonFormatter",
        },
    },
    "handlers": {
        "file": {
            "level": "INFO",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": BASE_DIR / "logs" / "kenya_ecom.log",
            "maxBytes": 1024 * 1024 * 10,
            "backupCount": 5,
            "formatter": "verbose",
        },
        "console": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
        "console_json": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "formatter": "json",
        },
    },
    "loggers": {
        "django": {
            "handlers": ["file", "console"],
            "level": "INFO",
            "propagate": True,
        },
        "apps": {
            "handlers": ["file", "console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

# Structured JSON logging (Phase 5). Enabled when STRUCTURED_LOGGING is set
# (e.g. "1"/"true"). Keeps existing file logging intact; routes the console
# handler through apps.core.logging.JsonFormatter so logs are grep/aggregator
# friendly (JSON lines with request_id, method, path, status, duration_ms).
if os.getenv("STRUCTURED_LOGGING", "").strip().lower() in {"1", "true", "yes", "on"}:
    LOGGING["loggers"]["django"]["handlers"] = ["file", "console_json"]
    LOGGING["loggers"]["apps"]["handlers"] = ["file", "console_json"]

try:
    LOG_DIR = BASE_DIR / "logs"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    import logging as _log
    _log.warning("Could not create logs directory at %s", BASE_DIR / "logs")


# ── Read replica (system-design-101: database replication) ─────────────────────
# Opt-in: set REPLICA_DATABASE_URL (or DATABASE_REPLICA_URL) to a Postgres read
# replica and reads will be routed there via config.db_router.ReplicaRouter while
# all writes/migrations stay on "default". When unset, this is a no-op and the app
# behaves exactly as before (single primary).
def configure_read_replica(databases):
    replica_url = os.getenv("REPLICA_DATABASE_URL") or os.getenv("DATABASE_REPLICA_URL")
    if not replica_url:
        return []

    parsed = urllib.parse.urlparse(replica_url)
    host = (parsed.hostname or "").strip().lower()
    sslmode = "disable" if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local") else "require"
    databases["replica"] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": parsed.path[1:] if parsed.path else "postgres",
        "USER": parsed.username,
        "PASSWORD": parsed.password,
        "HOST": parsed.hostname,
        "PORT": parsed.port or 5432,
        "CONN_MAX_AGE": globals().get("DB_CONN_MAX_AGE", 600),
        "OPTIONS": {"sslmode": sslmode, "connect_timeout": 10},
    }
    return ["config.db_router.ReplicaRouter"]


# ── Sentry error tracking (Phase 5) ───────────────────────────────────────────
# Opt-in via SENTRY_DSN. No-op (zero import cost) when unset. Only enabled in
# production deployments that provide a DSN.
if os.getenv("SENTRY_DSN"):
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.celery import CeleryIntegration

    sentry_sdk.init(
        dsn=os.getenv("SENTRY_DSN"),
        integrations=[DjangoIntegration(), CeleryIntegration()],
        traces_sample_rate=float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.1")),
        send_default_pii=False,
        environment="production" if production_env_requested else "development",
    )
