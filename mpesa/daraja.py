"""
Safaricom Daraja API client (Lipa na M-Pesa Online STK Push, STK Query, and C2B Registration).

- Uses ONLY Python's standard library (`urllib.request`, `base64`, `json`) — zero extra packages,
  100% cPanel Passenger friendly (no Celery, Redis, or Node).
- Reads live encrypted credentials from `SystemSetting` (falling back to `.env` if unset).
- Caches OAuth Bearer token in Django's cache until `(expires_in - 60)` seconds.
- NEVER logs consumer secrets, passkeys, or OAuth tokens.
"""

import base64
from datetime import datetime
from decimal import Decimal
import json
import os
import re
import urllib.error
import urllib.request

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.utils import timezone

DARAJA_SANDBOX_BASE = "https://sandbox.safaricom.co.ke"
DARAJA_PROD_BASE = "https://api.safaricom.co.ke"
OAUTH_TOKEN_CACHE_KEY_PREFIX = "g10:mpesa:oauth_token_v1:"


class DarajaAPIError(Exception):
    """Raised when Safaricom Daraja returns an HTTP or API error."""

    def __init__(self, message: str, *, payload: dict | None = None, status_code: int | None = None):
        super().__init__(message)
        self.payload = payload or {}
        self.status_code = status_code


def normalize_mpesa_phone(raw_phone: str) -> str:
    """
    Strictly normalize Kenyan Safaricom phone numbers into Daraja format `2547XXXXXXXX` / `2541XXXXXXXX`.

    Accepts `07XXXXXXXX`, `01XXXXXXXX`, `+2547XXXXXXXX`, `2547XXXXXXXX`, with spaces/dashes.
    """
    cleaned = re.sub(r"[\s\-()]+", "", (raw_phone or "").strip())
    if cleaned.startswith("+"):
        cleaned = cleaned[1:]
    if cleaned.startswith("0") and len(cleaned) == 10 and cleaned[1] in {"7", "1"}:
        cleaned = "254" + cleaned[1:]
    if not re.fullmatch(r"254[17]\d{8}", cleaned):
        raise ValidationError(
            "Enter a valid Kenyan M-Pesa number (e.g. 0712345678 or 254712345678)."
        )
    return cleaned


def get_mpesa_config() -> dict:
    """Resolve live Daraja configuration from System Settings with `.env` fallbacks."""
    from core.system_settings_services import get_system_settings

    sys_cfg = get_system_settings()
    env = (sys_cfg.mpesa_environment or os.environ.get("MPESA_ENVIRONMENT") or "sandbox").strip().lower()
    if env not in {"sandbox", "production"}:
        env = "sandbox"

    base_url = DARAJA_PROD_BASE if env == "production" else DARAJA_SANDBOX_BASE
    consumer_key = (sys_cfg.mpesa_consumer_key or os.environ.get("MPESA_CONSUMER_KEY") or "").strip()
    consumer_secret = (sys_cfg.mpesa_consumer_secret or os.environ.get("MPESA_CONSUMER_SECRET") or "").strip()
    shortcode = (sys_cfg.mpesa_business_shortcode or os.environ.get("MPESA_BUSINESS_SHORTCODE") or "").strip()
    tx_type = (sys_cfg.mpesa_transaction_type or os.environ.get("MPESA_TRANSACTION_TYPE") or "CustomerPayBillOnline").strip()
    passkey = (sys_cfg.mpesa_passkey or os.environ.get("MPESA_PASSKEY") or "").strip()
    callback_base_url = (sys_cfg.mpesa_callback_base_url or os.environ.get("MPESA_CALLBACK_BASE_URL") or "").strip().rstrip("/")
    callback_secret = (sys_cfg.mpesa_callback_secret or os.environ.get("MPESA_CALLBACK_SECRET") or "").strip()
    allowed_ips_raw = sys_cfg.mpesa_allowed_ips or os.environ.get("MPESA_ALLOWED_IPS") or ""
    allowed_ips = [ip.strip() for ip in allowed_ips_raw.replace("\n", ",").split(",") if ip.strip()]

    return {
        "enabled": bool(sys_cfg.mpesa_enabled),
        "environment": env,
        "is_sandbox": env != "production",
        "api_base_url": base_url,
        "consumer_key": consumer_key,
        "consumer_secret": consumer_secret,
        "business_shortcode": shortcode,
        "transaction_type": tx_type,
        "passkey": passkey,
        "callback_base_url": callback_base_url,
        "callback_secret": callback_secret,
        "allowed_ips": allowed_ips,
        "cooldown_seconds": int(sys_cfg.mpesa_cooldown_seconds or 60),
        "pending_timeout_minutes": int(sys_cfg.mpesa_pending_timeout_minutes or 15),
    }


def _daraja_http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: dict | None = None,
    timeout: int = 25,
) -> dict:
    """Execute an HTTPS JSON request to Safaricom Daraja using Python stdlib `urllib`."""
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req_headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", errors="replace")
        try:
            err_payload = json.loads(raw_err)
        except Exception:
            err_payload = {"raw_error": raw_err[:300]}
        msg = (
            err_payload.get("errorMessage")
            or err_payload.get("ResponseDescription")
            or err_payload.get("fault", {}).get("faultstring")
            or f"Safaricom Daraja HTTP {exc.code}"
        )
        raise DarajaAPIError(str(msg), payload=err_payload, status_code=exc.code) from exc
    except Exception as exc:
        raise DarajaAPIError(f"Network error contacting Safaricom Daraja: {exc}") from exc


def get_daraja_access_token(*, force_refresh: bool = False) -> str:
    """
    Fetch and cache the Daraja OAuth 2.0 Bearer token until shortly before expiry.

    Token cache key is scoped per environment & consumer key prefix so switching
    between Sandbox and Production never reuses a stale token.
    """
    cfg = get_mpesa_config()
    if not cfg["consumer_key"] or not cfg["consumer_secret"]:
        raise DarajaAPIError("M-Pesa Consumer Key and Consumer Secret must be configured in System Settings.")

    cache_key = f"{OAUTH_TOKEN_CACHE_KEY_PREFIX}{cfg['environment']}:{cfg['consumer_key'][:12]}"
    if not force_refresh:
        cached = cache.get(cache_key)
        if cached:
            return str(cached)

    basic_raw = f"{cfg['consumer_key']}:{cfg['consumer_secret']}".encode("utf-8")
    basic_b64 = base64.b64encode(basic_raw).decode("ascii")
    url = f"{cfg['api_base_url']}/oauth/v1/generate?grant_type=client_credentials"
    data = _daraja_http_json(
        url,
        method="GET",
        headers={"Authorization": f"Basic {basic_b64}"},
    )
    token = (data.get("access_token") or "").strip()
    if not token:
        raise DarajaAPIError("Daraja OAuth response did not contain an access_token.", payload=data)

    try:
        expires_in = int(data.get("expires_in", 3599))
    except (TypeError, ValueError):
        expires_in = 3599
    ttl = max(60, expires_in - 60)
    cache.set(cache_key, token, timeout=ttl)
    return token


def test_daraja_connection() -> dict:
    """Test Daraja OAuth connectivity (forces fresh token fetch) and return status dict."""
    cfg = get_mpesa_config()
    token = get_daraja_access_token(force_refresh=True)
    return {
        "ok": bool(token),
        "environment": cfg["environment"],
        "shortcode": cfg["business_shortcode"],
        "message": (
            f"Successfully authenticated with Safaricom Daraja ({cfg['environment'].upper()}) "
            f"for shortcode {cfg['business_shortcode'] or 'not set'}."
        ),
    }


def _stk_timestamp_and_password(shortcode: str, passkey: str) -> tuple[str, str]:
    ts = timezone.localtime(timezone.now()).strftime("%Y%m%d%H%M%S")
    raw = f"{shortcode}{passkey}{ts}".encode("utf-8")
    pwd = base64.b64encode(raw).decode("ascii")
    return ts, pwd


def initiate_stk_push(
    *,
    phone_number: str,
    amount: Decimal,
    account_reference: str,
    transaction_desc: str,
    callback_url: str,
) -> dict:
    """Send Lipa na M-Pesa Online STK Push request to Daraja and return JSON response."""
    cfg = get_mpesa_config()
    if not cfg["business_shortcode"] or not cfg["passkey"]:
        raise DarajaAPIError("M-Pesa Business Shortcode and Passkey must be configured in System Settings.")
    if not callback_url:
        raise DarajaAPIError("M-Pesa Callback Base URL must be configured in System Settings.")

    token = get_daraja_access_token()
    timestamp, password = _stk_timestamp_and_password(cfg["business_shortcode"], cfg["passkey"])
    # Daraja requires integer KES amount >= 1
    int_amount = max(1, int(Decimal(amount).quantize(Decimal("1"))))
    payload = {
        "BusinessShortCode": cfg["business_shortcode"],
        "Password": password,
        "Timestamp": timestamp,
        "TransactionType": cfg["transaction_type"],
        "Amount": int_amount,
        "PartyA": phone_number,
        "PartyB": cfg["business_shortcode"],
        "PhoneNumber": phone_number,
        "CallBackURL": callback_url,
        "AccountReference": (account_reference or "G10")[:12],
        "TransactionDesc": (transaction_desc or "G-10 Payment")[:13],
    }
    url = f"{cfg['api_base_url']}/mpesa/stkpush/v1/processrequest"
    return _daraja_http_json(
        url,
        method="POST",
        headers={"Authorization": f"Bearer {token}"},
        body=payload,
    )


def query_stk_push_status(checkout_request_id: str) -> dict:
    """Query Safaricom Daraja STK Push Query API as a fallback when callback hasn't arrived."""
    cfg = get_mpesa_config()
    if not cfg["business_shortcode"] or not cfg["passkey"]:
        raise DarajaAPIError("M-Pesa Shortcode and Passkey are required for STK status query.")

    token = get_daraja_access_token()
    timestamp, password = _stk_timestamp_and_password(cfg["business_shortcode"], cfg["passkey"])
    payload = {
        "BusinessShortCode": cfg["business_shortcode"],
        "Password": password,
        "Timestamp": timestamp,
        "CheckoutRequestID": checkout_request_id,
    }
    url = f"{cfg['api_base_url']}/mpesa/stkpushquery/v1/query"
    return _daraja_http_json(
        url,
        method="POST",
        headers={"Authorization": f"Bearer {token}"},
        body=payload,
    )


def register_c2b_urls(*, validation_url: str, confirmation_url: str) -> dict:
    """Register C2B Validation & Confirmation URLs with Safaricom Daraja."""
    cfg = get_mpesa_config()
    if not cfg["business_shortcode"]:
        raise DarajaAPIError("M-Pesa Business Shortcode must be configured before registering C2B URLs.")
    token = get_daraja_access_token()
    payload = {
        "ShortCode": cfg["business_shortcode"],
        "ResponseType": "Completed",
        "ConfirmationURL": confirmation_url,
        "ValidationURL": validation_url,
    }
    url = f"{cfg['api_base_url']}/mpesa/c2b/v1/registerurl"
    return _daraja_http_json(
        url,
        method="POST",
        headers={"Authorization": f"Bearer {token}"},
        body=payload,
    )


def parse_daraja_timestamp(raw_val) -> datetime | None:
    """Parse Daraja `YYYYMMDDHHMMSS` timestamp integer/string into timezone-aware datetime."""
    if not raw_val:
        return None
    s = str(raw_val).strip()
    try:
        dt = datetime.strptime(s[:14], "%Y%m%d%H%M%S")
        return timezone.make_aware(dt, timezone.get_current_timezone())
    except Exception:
        return None

