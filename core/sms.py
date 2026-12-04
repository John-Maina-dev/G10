"""
SMS-ready pluggable notification integration for G-10 Self Help Group (Kitale, Kenya).

Supports switching SMS providers via `settings.G10_SMS_BACKEND`:
- `"console"` (default): Safe development/logging backend (no external HTTP traffic).
- `"memory"`: Stores dispatched SMS dicts in `core.sms.sms_outbox` for automated tests.
- `"africastalking"`: Production-ready Kenya Africa's Talking HTTP gateway using
  `AFRICASTALKING_USERNAME`, `AFRICASTALKING_API_KEY`, and `AFRICASTALKING_SENDER_ID`.
"""

from dataclasses import dataclass
import json
import logging
import re
import urllib.parse
import urllib.request
import uuid

from django.conf import settings

logger = logging.getLogger("g10.sms")

# In-memory test outbox (analogous to django.core.mail.outbox)
sms_outbox: list[dict] = []


def normalize_kenya_phone(raw_phone: str) -> str:
    """Normalize Kenyan numbers (`07...`, `01...`, `254...`, `+254...`) to E.164 `+254...`."""
    cleaned = re.sub(r"[\s\-()]+", "", (raw_phone or "").strip())
    if not cleaned:
        return ""
    if cleaned.startswith("+"):
        return cleaned
    if cleaned.startswith("254") and len(cleaned) >= 12:
        return f"+{cleaned}"
    if cleaned.startswith("0") and len(cleaned) >= 10:
        return f"+254{cleaned[1:]}"
    return cleaned


@dataclass(frozen=True)
class SMSMessageResult:
    success: bool
    provider: str
    recipient_phone: str
    status: str  # SENT | QUEUED | FAILED | SKIPPED
    provider_message_id: str = ""
    error: str = ""


class BaseSMSBackend:
    """Abstract SMS provider adapter interface."""

    provider_name = "base"

    def send(self, *, phone_number: str, message: str) -> SMSMessageResult:
        raise NotImplementedError


class ConsoleSMSBackend(BaseSMSBackend):
    """Development/console SMS adapter — logs formatted SMS payloads safely."""

    provider_name = "console"

    def send(self, *, phone_number: str, message: str) -> SMSMessageResult:
        msg_id = f"CONSOLE-{uuid.uuid4().hex[:10].upper()}"
        logger.info("[G10 SMS | %s] To %s: %s", msg_id, phone_number, message)
        return SMSMessageResult(
            success=True,
            provider=self.provider_name,
            recipient_phone=phone_number,
            status="QUEUED",
            provider_message_id=msg_id,
        )


class InMemorySMSBackend(BaseSMSBackend):
    """Test SMS adapter capturing dispatched SMS messages into `core.sms.sms_outbox`."""

    provider_name = "memory"

    def send(self, *, phone_number: str, message: str) -> SMSMessageResult:
        msg_id = f"MEM-{uuid.uuid4().hex[:10].upper()}"
        sms_outbox.append(
            {
                "id": msg_id,
                "to": phone_number,
                "message": message,
                "provider": self.provider_name,
            }
        )
        return SMSMessageResult(
            success=True,
            provider=self.provider_name,
            recipient_phone=phone_number,
            status="SENT",
            provider_message_id=msg_id,
        )


class AfricasTalkingSMSBackend(BaseSMSBackend):
    """Production-ready Kenya Africa's Talking SMS HTTP adapter (zero external packages)."""

    provider_name = "africastalking"

    def send(self, *, phone_number: str, message: str) -> SMSMessageResult:
        username = getattr(settings, "AFRICASTALKING_USERNAME", "sandbox")
        api_key = getattr(settings, "AFRICASTALKING_API_KEY", "")
        sender_id = getattr(settings, "AFRICASTALKING_SENDER_ID", "")
        try:
            from core.system_settings_services import get_system_settings

            sys_cfg = get_system_settings()
            if sys_cfg.sms_username:
                username = sys_cfg.sms_username
            if sys_cfg.sms_api_key:
                api_key = sys_cfg.sms_api_key
            if sys_cfg.sms_sender_id:
                sender_id = sys_cfg.sms_sender_id
        except Exception:
            pass
        if not api_key:
            return SMSMessageResult(
                success=False,
                provider=self.provider_name,
                recipient_phone=phone_number,
                status="SKIPPED",
                error="SMS API key is not configured.",
            )

        endpoint = (
            "https://api.sandbox.africastalking.com/version1/messaging"
            if username == "sandbox"
            else "https://api.africastalking.com/version1/messaging"
        )
        payload = {"username": username, "to": phone_number, "message": message}
        if sender_id:
            payload["from"] = sender_id
        encoded = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=encoded,
            headers={
                "apiKey": api_key,
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            recipients = body.get("SMSMessageData", {}).get("Recipients", [])
            first = recipients[0] if recipients else {}
            return SMSMessageResult(
                success=True,
                provider=self.provider_name,
                recipient_phone=phone_number,
                status="SENT",
                provider_message_id=str(first.get("messageId", "")),
            )
        except Exception as exc:  # pragma: no cover - external network path
            return SMSMessageResult(
                success=False,
                provider=self.provider_name,
                recipient_phone=phone_number,
                status="FAILED",
                error=str(exc)[:255],
            )


def get_sms_backend() -> BaseSMSBackend:
    """Resolve the active SMS backend from System Settings (respecting test `memory` override)."""
    setting_backend = (getattr(settings, "G10_SMS_BACKEND", "console") or "console").strip().lower()
    if setting_backend == "memory":
        return InMemorySMSBackend()
    backend_name = setting_backend
    try:
        from core.system_settings_services import get_system_settings

        sys_cfg = get_system_settings()
        if sys_cfg.sms_provider:
            backend_name = sys_cfg.sms_provider.strip().lower()
    except Exception:
        pass
    if backend_name == "africastalking":
        return AfricasTalkingSMSBackend()
    return ConsoleSMSBackend()


def dispatch_sms(*, phone_number: str, message: str) -> SMSMessageResult:
    """Normalize phone number and dispatch an SMS via the configured pluggable gateway."""
    from core.migration_guard import is_migration_mode_active

    normalized = normalize_kenya_phone(phone_number)
    if is_migration_mode_active():
        return SMSMessageResult(
            success=False,
            provider="migration_guard",
            recipient_phone=normalized,
            status="SKIPPED",
            error="SMS dispatch is suppressed while Data Migration Mode is active.",
        )
    if not normalized:
        return SMSMessageResult(
            success=False,
            provider=get_sms_backend().provider_name,
            recipient_phone="",
            status="SKIPPED",
            error="Recipient has no valid phone number.",
        )
    sms_enabled = bool(getattr(settings, "G10_SMS_ENABLED", True))
    if sms_enabled:
        try:
            from core.system_settings_services import get_system_settings

            sms_enabled = bool(get_system_settings().sms_enabled)
        except Exception:
            pass
    if not sms_enabled:
        return SMSMessageResult(
            success=False,
            provider=get_sms_backend().provider_name,
            recipient_phone=normalized,
            status="SKIPPED",
            error="SMS notifications are currently disabled in System Settings.",
        )
    backend = get_sms_backend()
    return backend.send(phone_number=normalized, message=message[:480])

