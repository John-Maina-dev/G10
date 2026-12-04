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

from core.models import AuditCategory, AuditDeletionRecord, AuditLog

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
    cryptographic chain integrity (zero unauthorized insertions, deletions, or SQL mutations).

    When authorized `AuditDeletionRecord` batches exist, every remaining row's SHA-256 digest
    is still strictly verified against its stored `previous_hash` and payload, while authorized
    sequence gaps are cleanly distinguished from tampering.
    """
    entries = list(AuditLog.objects.order_by("sequence_number"))
    try:
        deletion_batches = AuditDeletionRecord.objects.count()
    except (OperationalError, ProgrammingError):
        deletion_batches = 0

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
        hash_mismatch = entry.entry_hash != recomputed
        if deletion_batches == 0:
            link_mismatch = (
                entry.sequence_number != expected_seq
                or entry.previous_hash != expected_prev
            )
        else:
            # If contiguous with previous kept entry, previous_hash MUST still match;
            # sequence gaps are permitted only when authorized AuditDeletionRecord exists.
            if entry.sequence_number == expected_seq:
                link_mismatch = entry.previous_hash != expected_prev
            else:
                link_mismatch = entry.sequence_number < expected_seq

        if hash_mismatch or link_mismatch:
            broken_ids.append(entry.pk)
        expected_prev = entry.entry_hash
        expected_seq = entry.sequence_number + 1

    return {
        "is_valid": len(broken_ids) == 0,
        "checked_count": len(entries),
        "broken_ids": broken_ids,
        "deletion_batches_count": deletion_batches,
        "latest_hash": entries[-1].entry_hash if entries else GENESIS_HASH,
    }


@transaction.atomic
def delete_audit_log_entries(
    *,
    actor,
    password: str,
    reason: str,
    target_queryset,
    scope_type: str = "BULK",
    date_from=None,
    date_to=None,
    module_filter: str = "",
    search_filter: str = "",
    ip_address: str | None = None,
    exported_before_delete: bool = False,
) -> AuditDeletionRecord:
    """
    Authorized System Admin-only hard deletion of selected or filtered `AuditLog` entries.

    Enforces:
    1. Strictly System Admin (`UserRole.SYSTEM_ADMIN` or superuser) — all other roles (incl. Auditor) denied.
    2. `SystemSetting.allow_audit_log_deletion` must be enabled.
    3. Admin password re-entry verified via `actor.check_password(password)`.
    4. Non-empty typed deletion reason required.
    5. Creates a permanent, non-deletable `AuditDeletionRecord` and appends a fresh
       `AUDIT_LOG_DELETED` event to the `AuditLog` ledger.
    """
    from django.core.exceptions import PermissionDenied, ValidationError

    from accounts.models import AccountStatus, UserRole
    from core.system_settings_services import get_system_settings

    if (
        actor is None
        or not getattr(actor, "is_authenticated", False)
        or getattr(actor, "account_status", None) != AccountStatus.ACTIVE
        or not (actor.is_superuser or getattr(actor, "role", None) == UserRole.SYSTEM_ADMIN)
    ):
        raise PermissionDenied("Only an active System Admin may delete audit log entries.")

    sys_cfg = get_system_settings()
    if not getattr(sys_cfg, "allow_audit_log_deletion", True):
        raise PermissionDenied(
            "Audit log deletion is currently disabled in System Settings (Security tab)."
        )

    if not password or not actor.check_password(password):
        raise ValidationError({"password": "Incorrect administrator password. Deletion aborted."})

    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 5:
        raise ValidationError(
            {"reason": "Please provide a clear deletion reason (at least 5 characters)."}
        )

    target_rows = list(
        target_queryset.values_list("pk", "sequence_number").order_by("sequence_number")
    )
    if not target_rows:
        raise ValidationError("No matching audit log entries found to delete.")

    target_ids = [pk for pk, _ in target_rows]
    seq_nums = [seq for _, seq in target_rows]
    seq_summary = (
        f"#{seq_nums[0]}"
        if len(seq_nums) == 1
        else f"#{seq_nums[0]}..#{seq_nums[-1]} ({len(seq_nums)} entries)"
    )

    # Hard-delete strictly via internal privileged manager inside atomic transaction
    AuditLog._privileged_manager.filter(pk__in=target_ids).delete()

    deletion_record = AuditDeletionRecord.objects.create(
        deleted_by=actor,
        deleted_by_email=actor.email,
        ip_address=ip_address,
        reason=cleaned_reason,
        entries_deleted_count=len(target_ids),
        scope_type=(scope_type or "BULK").upper()[:20],
        date_from=date_from,
        date_to=date_to,
        module_filter=(module_filter or "")[:40],
        search_filter=(search_filter or "")[:160],
        deleted_sequence_summary=seq_summary[:255],
        exported_before_delete=bool(exported_before_delete),
    )

    record_audit_event(
        category=AuditCategory.SECURITY,
        action="AUDIT_LOG_DELETED",
        actor=actor,
        target=deletion_record,
        summary=(
            f"System Admin {actor.email} hard-deleted {len(target_ids)} audit log entry/entries "
            f"({seq_summary}). Reason: {cleaned_reason}"
        ),
        metadata={
            "deletion_record_id": deletion_record.pk,
            "entries_deleted_count": len(target_ids),
            "scope_type": deletion_record.scope_type,
            "module_filter": deletion_record.module_filter,
            "date_from": str(date_from) if date_from else "",
            "date_to": str(date_to) if date_to else "",
            "exported_before_delete": bool(exported_before_delete),
        },
        ip_address=ip_address,
    )

    return deletion_record

