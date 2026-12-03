"""
Production Django settings for G-10 Self Help Group Management System.

Usage:
    DJANGO_SETTINGS_MODULE=g10_system.settings_prod

Security invariants enforced here:
- `DEBUG` is unconditionally `False`.
- Requires a strong, non-default `SECRET_KEY` and explicit `ALLOWED_HOSTS`.
- Enforces HTTPS/TLS (with reverse-proxy `X-Forwarded-Proto` support), 1-year HSTS,
  `HttpOnly` + `Secure` session and CSRF cookies, and `X-Frame-Options: DENY`.
- Serves compressed, content-hashed static files via WhiteNoise (`STORAGES`).
- Uses shared cache (`file` / `redis` / `database`) so brute-force login throttling
  works consistently across multiple Gunicorn / Waitress workers.
- Writes structured rotating logs (`g10_app.log` and `g10_security.log`).
"""

import os
from pathlib import Path

from g10_system.settings import *  # noqa: F401,F403
from g10_system.settings import (
    BASE_DIR,
    DATABASES,
    INSTALLED_APPS,
    MIDDLEWARE,
    TEMPLATES,
    _get_bool,
    _get_list,
)

# =============================================================================
# 1. Strict Production Guardrails
# =============================================================================

DEBUG = False

if not SECRET_KEY or SECRET_KEY.startswith("django-insecure-") or len(SECRET_KEY) < 32:
    raise ValueError(
        "Production requires a strong SECRET_KEY (>= 32 characters) configured in .env."
    )

ALLOWED_HOSTS = _get_list("ALLOWED_HOSTS", default="")
if not ALLOWED_HOSTS:
    raise ValueError(
        "Production requires explicit ALLOWED_HOSTS in .env (e.g. ALLOWED_HOSTS=g10.example.org)."
    )

CSRF_TRUSTED_ORIGINS = _get_list("CSRF_TRUSTED_ORIGINS", default="")

# Strongly recommended independent Fernet key for Next-of-Kin / ID encryption at rest
if not G10_DATA_ENCRYPTION_KEY and _get_bool("G10_REQUIRE_DEDICATED_ENCRYPTION_KEY", default=False):
    raise ValueError(
        "G10_DATA_ENCRYPTION_KEY must be set independently in production."
    )

# =============================================================================
# 2. HTTPS, Reverse-Proxy, HSTS & Cookie Hardening
# =============================================================================

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = _get_bool("USE_X_FORWARDED_HOST", default=True)

SECURE_SSL_REDIRECT = _get_bool("SECURE_SSL_REDIRECT", default=True)
SECURE_REDIRECT_EXEMPT = [r"^health/$"]  # Allow local/Nginx HTTP liveness probes

SECURE_HSTS_SECONDS = int(os.environ.get("SECURE_HSTS_SECONDS", "31536000"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = _get_bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", default=True)
SECURE_HSTS_PRELOAD = _get_bool("SECURE_HSTS_PRELOAD", default=True)

SESSION_COOKIE_SECURE = _get_bool("SESSION_COOKIE_SECURE", default=True)
CSRF_COOKIE_SECURE = _get_bool("CSRF_COOKIE_SECURE", default=True)
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"

# =============================================================================
# 3. WhiteNoise Static Files (Compressed + Content-Hashed + 1-Year Cache) & Templates
# =============================================================================

MIDDLEWARE = list(MIDDLEWARE)
if "whitenoise.middleware.WhiteNoiseMiddleware" not in MIDDLEWARE:
    sec_idx = MIDDLEWARE.index("django.middleware.security.SecurityMiddleware") + 1
    MIDDLEWARE.insert(sec_idx, "whitenoise.middleware.WhiteNoiseMiddleware")
if "django.middleware.gzip.GZipMiddleware" not in MIDDLEWARE:
    wn_idx = MIDDLEWARE.index("whitenoise.middleware.WhiteNoiseMiddleware") + 1
    MIDDLEWARE.insert(wn_idx, "django.middleware.gzip.GZipMiddleware")

WHITENOISE_MAX_AGE = int(os.environ.get("WHITENOISE_MAX_AGE", "31536000"))

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

# Optimized cached template loader for production (eliminates per-request disk reads)
TEMPLATES = [
    {
        **TEMPLATES[0],
        "APP_DIRS": False,
        "OPTIONS": {
            **TEMPLATES[0]["OPTIONS"],
            "loaders": [
                (
                    "django.template.loaders.cached.Loader",
                    [
                        "django.template.loaders.filesystem.Loader",
                        "django.template.loaders.app_directories.Loader",
                    ],
                ),
            ],
        },
    }
]

# =============================================================================
# 4. Database Connection Health Checks & Shared Multi-Worker Cache
# =============================================================================

DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
if "sqlite3" not in DATABASES["default"]["ENGINE"]:
    DATABASES["default"].setdefault(
        "CONN_MAX_AGE", int(os.environ.get("DB_CONN_MAX_AGE", "60"))
    )

_CACHE_MODE = os.environ.get("G10_CACHE_BACKEND", "file").strip().lower()
if _CACHE_MODE == "redis":
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/1"),
        }
    }
elif _CACHE_MODE == "database":
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": os.environ.get("G10_CACHE_TABLE", "g10_cache_table"),
        }
    }
else:
    _CACHE_DIR = Path(os.environ.get("G10_CACHE_DIR", str(BASE_DIR / "cache")))
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
            "LOCATION": str(_CACHE_DIR),
        }
    }

# =============================================================================
# 5. Production SMTP Email (Django 6.1 MAILERS API) & Admin Error Notifications
# =============================================================================

_EMAIL_HOST = os.environ.get("EMAIL_HOST", "").strip()
if _EMAIL_HOST:
    _USE_SSL = _get_bool("EMAIL_USE_SSL", default=False)
    _USE_TLS = _get_bool("EMAIL_USE_TLS", default=not _USE_SSL)
    MAILERS = {
        "default": {
            "BACKEND": os.environ.get(
                "EMAIL_BACKEND",
                "django.core.mail.backends.smtp.EmailBackend",
            ),
            "OPTIONS": {
                "host": _EMAIL_HOST,
                "port": int(os.environ.get("EMAIL_PORT", "465" if _USE_SSL else "587")),
                "username": os.environ.get("EMAIL_HOST_USER", ""),
                "password": os.environ.get("EMAIL_HOST_PASSWORD", ""),
                "use_tls": _USE_TLS,
                "use_ssl": _USE_SSL,
                "timeout": int(os.environ.get("EMAIL_TIMEOUT", "15")),
            },
        }
    }

SERVER_EMAIL = os.environ.get("SERVER_EMAIL", DEFAULT_FROM_EMAIL)

# Parse DJANGO_ADMINS="Chairperson:chair@g10.or.ke,Admin:admin@g10.or.ke"
_raw_admins = _get_list("DJANGO_ADMINS", default="")
ADMINS = []
for _entry in _raw_admins:
    if ":" in _entry:
        _name, _email = _entry.split(":", 1)
        ADMINS.append((_name.strip(), _email.strip()))
    elif "@" in _entry:
        ADMINS.append(("G-10 Admin", _entry.strip()))

# =============================================================================
# 6. Structured Rotating Logging (Application + Security)
# =============================================================================

G10_LOG_DIR = Path(os.environ.get("G10_LOG_DIR", str(BASE_DIR / "logs")))
G10_LOG_DIR.mkdir(parents=True, exist_ok=True)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "[{asctime}] {levelname} {name} ({process:d}): {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
        "app_file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": str(G10_LOG_DIR / "g10_app.log"),
            "maxBytes": 10 * 1024 * 1024,  # 10 MB
            "backupCount": 10,
            "formatter": "verbose",
            "encoding": "utf-8",
        },
        "security_file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": str(G10_LOG_DIR / "g10_security.log"),
            "maxBytes": 10 * 1024 * 1024,  # 10 MB
            "backupCount": 15,
            "formatter": "verbose",
            "encoding": "utf-8",
        },
    },
    "root": {
        "handlers": ["console", "app_file"],
        "level": os.environ.get("DJANGO_LOG_LEVEL", "INFO"),
    },
    "loggers": {
        "django": {
            "handlers": ["console", "app_file"],
            "level": os.environ.get("DJANGO_LOG_LEVEL", "INFO"),
            "propagate": False,
        },
        "django.security": {
            "handlers": ["console", "security_file"],
            "level": "WARNING",
            "propagate": False,
        },
        "g10": {
            "handlers": ["console", "app_file"],
            "level": "INFO",
            "propagate": False,
        },
    },
}
