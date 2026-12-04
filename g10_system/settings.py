"""
Django settings for the G-10 Self Help Group Management System (g10_system).

Environment variables are loaded from `.env` in the project root.
Development defaults to SQLite, with built-in `.env` switches for
PostgreSQL and MySQL.
"""

import os
from pathlib import Path

from django.contrib.messages import constants as messages
from dotenv import load_dotenv

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# Load environment variables from `.env` if present.
load_dotenv(BASE_DIR / ".env")


def _get_bool(env_var: str, default: bool = False) -> bool:
    """Parse boolean environment variables safely."""
    value = os.environ.get(env_var)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _get_list(env_var: str, default: str = "") -> list[str]:
    """Parse comma-separated environment variables into a clean list."""
    raw_value = os.environ.get(env_var, default)
    return [item.strip() for item in raw_value.split(",") if item.strip()]


# =============================================================================
# Core Security & Debug Configuration
# =============================================================================

DEBUG = _get_bool("DEBUG", default=True)

SECRET_KEY = os.environ.get(
    "SECRET_KEY",
    "django-insecure-g10-dev-only-set-secret-key-in-env",
)
if not DEBUG and SECRET_KEY.startswith("django-insecure-"):
    raise ValueError("A strong SECRET_KEY must be set in .env when DEBUG=False.")

ALLOWED_HOSTS = _get_list("ALLOWED_HOSTS", default="127.0.0.1,localhost")

CSRF_TRUSTED_ORIGINS = _get_list("CSRF_TRUSTED_ORIGINS", default="")


# =============================================================================
# Application Definition
# =============================================================================

DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
]

# G-10 domain apps (registered empty during Phase 0 scaffolding).
LOCAL_APPS = [
    "core.apps.CoreConfig",
    "accounts.apps.AccountsConfig",
    "members.apps.MembersConfig",
    "contributions.apps.ContributionsConfig",
    "loans.apps.LoansConfig",
    "welfare.apps.WelfareConfig",
    "investments.apps.InvestmentsConfig",
    "meetings.apps.MeetingsConfig",
    "finance.apps.FinanceConfig",
    "governance.apps.GovernanceConfig",
    "reports.apps.ReportsConfig",
    "mpesa.apps.MpesaConfig",
    "data_migration.apps.DataMigrationConfig",
]

INSTALLED_APPS = DJANGO_APPS + LOCAL_APPS

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.gzip.GZipMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "core.middleware.AuditAndSessionSecurityMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "g10_system.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "g10_system.context_processors.group_context",
                "accounts.context_processors.role_permissions_context",
                "core.context_processors.constitution_context",
            ],
        },
    },
]

WSGI_APPLICATION = "g10_system.wsgi.application"
ASGI_APPLICATION = "g10_system.asgi.application"


# =============================================================================
# Database Configuration (SQLite default; ready for PostgreSQL or MySQL)
# =============================================================================

DB_ENGINE = os.environ.get("DB_ENGINE", "sqlite").strip().lower()

if DB_ENGINE == "sqlite":
    sqlite_name = os.environ.get("DB_NAME", "db.sqlite3")
    sqlite_path = Path(sqlite_name)
    if not sqlite_path.is_absolute():
        sqlite_path = BASE_DIR / sqlite_path
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": sqlite_path,
        }
    }
elif DB_ENGINE in {"postgresql", "postgres"}:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("DB_NAME", "g10_db"),
            "USER": os.environ.get("DB_USER", "g10_user"),
            "PASSWORD": os.environ.get("DB_PASSWORD", ""),
            "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
            "PORT": os.environ.get("DB_PORT", "5432"),
            "CONN_MAX_AGE": int(os.environ.get("DB_CONN_MAX_AGE", "60")),
        }
    }
elif DB_ENGINE == "mysql":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.mysql",
            "NAME": os.environ.get("DB_NAME", "g10_db"),
            "USER": os.environ.get("DB_USER", "g10_user"),
            "PASSWORD": os.environ.get("DB_PASSWORD", ""),
            "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
            "PORT": os.environ.get("DB_PORT", "3306"),
            "CONN_MAX_AGE": int(os.environ.get("DB_CONN_MAX_AGE", "60")),
            "OPTIONS": {
                "charset": "utf8mb4",
                "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
            },
        }
    }
else:
    raise ValueError(
        f"Unsupported DB_ENGINE='{DB_ENGINE}'. Use 'sqlite', 'postgresql', or 'mysql'."
    )


# =============================================================================
# Authentication & Password Validation
# =============================================================================

AUTH_USER_MODEL = "accounts.User"

AUTHENTICATION_BACKENDS = [
    "accounts.backends.EmailOrPhoneBackend",
    "django.contrib.auth.backends.ModelBackend",
]

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"


# =============================================================================
# Internationalization, Timezone & Currency (Kenya / KES)
# =============================================================================

LANGUAGE_CODE = "en-us"
TIME_ZONE = os.environ.get("TIME_ZONE", "Africa/Nairobi")

USE_I18N = True
USE_TZ = True

# Group identity & monetary formatting defaults (all money stored as Decimal)
GROUP_NAME = "G-10 Self Help Group"
GROUP_LOCATION = "Kitale, Kenya"
GROUP_FORMATION_DATE = "28 April 2019"
CURRENCY_CODE = os.environ.get("CURRENCY_CODE", "KES")
CURRENCY_SYMBOL = os.environ.get("CURRENCY_SYMBOL", "Ksh")
CURRENCY_DECIMAL_PLACES = 2


# =============================================================================
# Static & Media Files Configuration
# =============================================================================

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"


# =============================================================================
# Messages (Mapped to Bootstrap 5 Alert Classes)
# =============================================================================

MESSAGE_TAGS = {
    messages.DEBUG: "secondary",
    messages.INFO: "info",
    messages.SUCCESS: "success",
    messages.WARNING: "warning",
    messages.ERROR: "danger",
}


# =============================================================================
# Email & SMS-Ready Notification Backends
# =============================================================================

DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "noreply@g10-kitale.or.ke")

MAILERS = {
    "default": {
        "BACKEND": os.environ.get(
            "EMAIL_BACKEND",
            "django.core.mail.backends.console.EmailBackend",
        ),
    },
}

# Pluggable SMS gateway (defaults to safe console logger; switch to 'africastalking' in production)
G10_SMS_ENABLED = _get_bool("G10_SMS_ENABLED", default=True)
G10_SMS_BACKEND = os.environ.get("G10_SMS_BACKEND", "console")
AFRICASTALKING_USERNAME = os.environ.get("AFRICASTALKING_USERNAME", "sandbox")
AFRICASTALKING_API_KEY = os.environ.get("AFRICASTALKING_API_KEY", "")
AFRICASTALKING_SENDER_ID = os.environ.get("AFRICASTALKING_SENDER_ID", "G10KITALE")


# =============================================================================
# Session Security, Cookie Protection, Upload Limits & PII Encryption Key
# =============================================================================

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = _get_bool("SESSION_COOKIE_SECURE", default=not DEBUG)
SESSION_COOKIE_AGE = int(os.environ.get("SESSION_COOKIE_AGE", "1800"))  # 30 minutes
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_SAVE_EVERY_REQUEST = True
G10_SESSION_IDLE_TIMEOUT_SECONDS = int(os.environ.get("G10_SESSION_IDLE_TIMEOUT_SECONDS", "1800"))

CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = _get_bool("CSRF_COOKIE_SECURE", default=not DEBUG)

SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"

if not DEBUG:
    SECURE_SSL_REDIRECT = _get_bool("SECURE_SSL_REDIRECT", default=True)
    SECURE_HSTS_SECONDS = int(os.environ.get("SECURE_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True

# Enforce strict request & upload size caps (10 MB)
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

# Dedicated PII encryption key (falls back to SECRET_KEY in local dev; set independently in production)
G10_DATA_ENCRYPTION_KEY = os.environ.get("G10_DATA_ENCRYPTION_KEY", "")

# Login brute-force throttling (per IP + identifier)
G10_LOGIN_MAX_ATTEMPTS = int(os.environ.get("G10_LOGIN_MAX_ATTEMPTS", "5"))
G10_LOGIN_LOCKOUT_SECONDS = int(os.environ.get("G10_LOGIN_LOCKOUT_SECONDS", "900"))

# =============================================================================
# Caching (Local dev/test defaults to LocMemCache; production uses DB or File cache)
# =============================================================================

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "g10-local-cache",
    }
}
