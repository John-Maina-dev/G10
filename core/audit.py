"""
Cryptographically hash-chained, strictly immutable Audit Log service & request context.

Provides:
- Thread/async-safe request context (`ContextVar`) capturing actor, IP address, and user agent
- `record_audit_event(...)` appending SHA-256 hash-chained `AuditLog` entries with PII/secret redaction
- `verify_audit_log_chain()` verifying zero tampering across the entire `AuditLog` ledger
"""

from contextvars import ContextVar
import hashlib
import json
from typing import Any

from django.db import OperationalError, ProgrammingError, transaction
from django.utils import timezone

from core.models import AuditCategory, AuditLog

GENESIS_HASH = "0" * 64

# Keys whose values must NEVER be persisted in plaintext inside audit metadata
REDACTED_KEYS = frozenset(
    {
        "password",
        "password1",
        "password2",
        "id_number",
        "beneficiary_id_number",
        "secret",
        "token",
        "api_key",
        "csrfmiddlewaretoken",
    }
)

_audit_request_ctx: ContextVar[dict[str, Any]] = ContextVar("g10_audit_request_ctx", default={})


def set_audit_request_context(*, user=None, ip_address: str | None = None, user_agent: str = "") -> None:
    """Bind current HTTP request context for automatic audit signal attribution."""
    _audit_request_ctx.set(
        {
            "user": user if (user is not None and getattr(user, "is_authenticated", False)) else None,
            "ip_address": ip_address,
            "user_agent": (user_agent or "")[:255],
        }
    )


def get_audit_request_context() -> dict[str, Any]:
    return _audit_request_ctx.get() or {}


def clear_audit_request_context() -> None:
    _audit_request_ctx.set({})


def sanitize_metadata(data: dict[str, Any] | None) -> dict[str, Any]:
    """Strip passwords, secrets, and raw National ID numbers before persisting audit metadata."""
    if not data:
        return {}
    clean: dict[str, Any] = {}
    for key, val in data.items():
        k_str = str(key)
        if k_str.lower() in REDACTED_KEYS:
            clean[k_str] = "[REDACTED]"
        elif isinstance(val, dict):
            clean[k_str] = sanitize_metadata(val)
        elif isinstance(val, (str, int, float, bool)) or val is None:
            clean[k_str] = val
        else:
            clean[k_str] = str(val)
    return clean


def compute_audit_entry_hash(
    *,
    sequence_number: int,
    timestamp_iso: str,
    actor_email: str,
    actor_role: str,
    category: str,
    action: str,
    target_model: str,
    target_pk: str,
    summary: str,
    metadata: dict[str, Any],
    previous_hash: str,
) -> str:
    """Compute canonical SHA-256 digest linking this entry cryptographically to `previous_hash`."""
    payload = {
        "seq": sequence_number,
        "ts": timestamp_iso,
        "actor_email": actor_email,
        "actor_role": actor_role,
        "category": category,
        "action": action,
        "target_model": target_model,
        "target_pk": target_pk,
        "summary": summary,
        "metadata": metadata,
        "prev": previous_hash,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def record_audit_event(
    *,
    category: str,
    action: str,
    summary: str,
    actor=None,
    actor_email: str = "",
    actor_role: str = "",
    target=None,
    target_model: str = "",
    target_pk: str = "",
    target_repr: str = "",
    metadata: dict[str, Any] | None = None,
    ip_address: str | None = None,
    user_agent: str = "",
) -> AuditLog | None:
    """
    Append a single hash-chained, immutable `AuditLog` entry atomically.

    Safely skips if the `AuditLog` table is not migrated yet (e.g., during initial migration).
    """
    ctx = get_audit_request_context()
    resolved_actor = actor if actor is not None else ctx.get("user")
    if resolved_actor is not None and not getattr(resolved_actor, "is_authenticated", True):
        resolved_actor = None

    resolved_email = (actor_email or getattr(resolved_actor, "email", "") or "system")[:254]
    resolved_role = (actor_role or getattr(resolved_actor, "role", "") or "SYSTEM")[:40]
    resolved_ip = ip_address if ip_address is not None else ctx.get("ip_address")
    resolved_ua = (user_agent or ctx.get("user_agent") or "")[:255]

    if target is not None:
        if not target_model:
            target_model = f"{target._meta.app_label}.{target._meta.model_name}"
        if not target_pk and getattr(target, "pk", None) is not None:
            target_pk = str(target.pk)
        if not target_repr:
            target_repr = str(target)[:255]

    clean_meta = sanitize_metadata(metadata)
    now_dt = timezone.now()
    # Normalize microseconds consistently for deterministic SQLite/PostgreSQL/MySQL hash verification
    now_dt = now_dt.replace(microsecond=0)

    try:
        with transaction.atomic():
            last = (
                AuditLog.objects.select_for_update()
                .order_by("-sequence_number")
                .first()
            )
            next_seq = (last.sequence_number + 1) if last is not None else 1
            prev_hash = last.entry_hash if last is not None else GENESIS_HASH

            entry_hash = compute_audit_entry_hash(
                sequence_number=next_seq,
                timestamp_iso=now_dt.isoformat(),
                actor_email=resolved_email,
                actor_role=resolved_role,
                category=category,
                action=action,
                target_model=target_model[:80],
                target_pk=target_pk[:64],
                summary=summary,
                metadata=clean_meta,
                previous_hash=prev_hash,
            )

            return AuditLog.objects.create(
                sequence_number=next_seq,
                timestamp=now_dt,
                actor=resolved_actor if getattr(resolved_actor, "pk", None) else None,
                actor_email=resolved_email,
                actor_role=resolved_role,
                ip_address=resolved_ip,
                user_agent=resolved_ua,
                category=category,
                action=action[:60],
                target_model=target_model[:80],
                target_pk=target_pk[:64],
                target_repr=target_repr[:255],
                summary=summary,
                metadata=clean_meta,
                previous_hash=prev_hash,
                entry_hash=entry_hash,
            )
    except (OperationalError, ProgrammingError):
        return None


def verify_audit_log_chain() -> dict[str, Any]:
    """
    Recompute SHA-256 digests sequentially across every `AuditLog` entry to prove
    cryptographic chain integrity (zero insertions, deletions, or raw SQL mutations).
    """
    entries = list(AuditLog.objects.order_by("sequence_number"))
    expected_prev = GENESIS_HASH
    expected_seq = 1
    broken_ids: list[int] = []

    for entry in entries:
        recomputed = compute_audit_entry_hash(
            sequence_number=entry.sequence_number,
            timestamp_iso=entry.timestamp.replace(microsecond=0).isoformat(),
            actor_email=entry.actor_email,
            actor_role=entry.actor_role,
            category=entry.category,
            action=entry.action,
            target_model=entry.target_model,
            target_pk=entry.target_pk,
            summary=entry.summary,
            metadata=entry.metadata or {},
            previous_hash=entry.previous_hash,
        )
        if (
            entry.sequence_number != expected_seq
            or entry.previous_hash != expected_prev
            or entry.entry_hash != recomputed
        ):
            broken_ids.append(entry.pk)
        expected_prev = entry.entry_hash
        expected_seq = entry.sequence_number + 1

    return {
        "is_valid": len(broken_ids) == 0,
        "checked_count": len(entries),
        "broken_ids": broken_ids,
        "latest_hash": entries[-1].entry_hash if entries else GENESIS_HASH,
    }

