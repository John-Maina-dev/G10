"""
Account Approval, Registration & User Lifecycle Management Services (System Admin Only).

Enforces strict System Admin authorization, records both `AccountApprovalLog` and
immutable `core.AuditLog` entries with client IP attribution, and dispatches
fail-silent email + in-app notifications using live System Settings.
"""

from datetime import timedelta
import hashlib
import secrets
from urllib.parse import quote

from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import (
    AccountApprovalAction,
    AccountApprovalLog,
    AccountStatus,
    AdminPasswordResetLink,
    ResetLinkStatus,
    User,
    UserRole,
)
from accounts.permissions import can_manage_users
from core.audit import record_audit_event
from core.models import AuditCategory, NotificationCategory
from core.notifications import notify_users


def _require_system_admin(actor) -> None:
    if not can_manage_users(actor):
        raise PermissionDenied("Only a System Admin may approve, reject, or manage user accounts.")


def _send_direct_account_email(*, to_email: str, subject: str, body: str) -> None:
    """Send transactional approval/rejection/reset email via live System Settings (fail silently)."""
    if not to_email:
        return
    try:
        from core.system_settings_services import send_email_with_system_settings

        send_email_with_system_settings(
            subject=subject,
            body=body,
            recipient_list=[to_email],
            fail_silently=True,
        )
    except Exception:
        # Never block registration or approval workflows if SMTP is not yet configured
        pass


def _render_template_or_default(event_key: str, default_subject: str, default_body: str, ctx: dict) -> tuple[str, str]:
    try:
        from core.system_settings_services import render_notification_template

        return render_notification_template(event_key, ctx, default_subject, default_body)
    except Exception:
        return default_subject.format(**ctx), default_body.format(**ctx)


@transaction.atomic
def register_pending_user(
    *,
    full_name: str,
    id_number: str,
    phone_number: str,
    email: str,
    password: str,
    ip_address: str | None = None,
) -> User:
    """Create a self-registered PENDING user account and notify all active System Admins."""
    parts = (full_name or "").strip().split(None, 1)
    first_name = parts[0] if parts else ""
    last_name = parts[1] if len(parts) > 1 else ""

    user = User.objects.create_user(
        email=email,
        phone_number=phone_number,
        password=password,
        first_name=first_name,
        last_name=last_name,
        id_number=(id_number or "").strip(),
        role=UserRole.MEMBER,
        account_status=AccountStatus.PENDING,
    )

    AccountApprovalLog.objects.create(
        user=user,
        action=AccountApprovalAction.REGISTERED,
        from_status="",
        to_status=AccountStatus.PENDING,
        performed_by=None,
        ip_address=ip_address,
        reason="Self-registration submitted via public registration portal.",
    )
    record_audit_event(
        category=AuditCategory.AUTH,
        action="USER_SELF_REGISTERED",
        actor=None,
        actor_email=user.email,
        actor_role="PENDING_APPLICANT",
        target=user,
        summary=f"New registration submitted by {user.display_name} ({user.email}) — awaiting System Admin approval.",
        ip_address=ip_address,
    )

    # Notify all active System Admins (in-app + email, fail silently)
    admins = list(
        User.objects.filter(
            role=UserRole.SYSTEM_ADMIN,
            account_status=AccountStatus.ACTIVE,
            is_active=True,
        )
    )
    if admins:
        detail_url = reverse("accounts:user_detail", kwargs={"pk": user.pk})
        notify_users(
            recipients=admins,
            category=NotificationCategory.GOVERNANCE,
            title=f"New Account Registration Pending Approval: {user.display_name}",
            message=(
                f"{user.display_name} ({user.email}, {user.phone_number}, ID: {user.id_number or 'N/A'}) "
                f"has registered and is awaiting your approval."
            ),
            link_url=detail_url,
            send_email=True,
            send_sms=False,
        )
    return user


@transaction.atomic
def approve_user_account(
    *,
    user: User,
    approved_by: User,
    role: str | None = None,
    member=None,
    reason: str = "",
    ip_address: str | None = None,
) -> User:
    """Approve a user account (optionally assigning a role and linking an existing Member record)."""
    _require_system_admin(approved_by)
    now = timezone.now()
    prev_status = user.account_status

    assigned_role = role if role in UserRole.values else user.role
    user.role = assigned_role
    user.account_status = AccountStatus.ACTIVE
    user.is_active = True
    user.approved_by = approved_by
    user.approved_at = now
    user.status_changed_by = approved_by
    user.status_changed_at = now
    user.status_change_ip = ip_address
    user.status_reason = (reason or "").strip()
    user.rejection_reason = ""
    user.save()

    linked_ref = ""
    if member is not None:
        if member.user_id and member.user_id != user.pk:
            raise ValidationError(
                f"Member {member.member_number} ({member.full_name}) is already linked to another user account."
            )
        member.user = user
        member.save(update_fields=["user", "updated_at"])
        linked_ref = f"{member.member_number} — {member.full_name}"

    AccountApprovalLog.objects.create(
        user=user,
        action=AccountApprovalAction.APPROVED,
        from_status=prev_status,
        to_status=AccountStatus.ACTIVE,
        performed_by=approved_by,
        ip_address=ip_address,
        reason=(reason or "Approved by System Admin.").strip(),
        assigned_role=user.role,
        linked_member_ref=linked_ref,
    )
    record_audit_event(
        category=AuditCategory.RBAC,
        action="USER_ACCOUNT_APPROVED",
        actor=approved_by,
        target=user,
        summary=(
            f"Approved account {user.email} (Role: {user.get_role_display()}"
            + (f", Linked Member: {linked_ref}" if linked_ref else "")
            + ")."
        ),
        metadata={"from_status": prev_status, "role": user.role, "linked_member": linked_ref},
        ip_address=ip_address,
    )

    # Notify approved user (in-app + email via System Settings)
    from core.system_settings_services import get_system_settings

    sys_cfg = get_system_settings()
    ctx = {
        "member_name": user.display_name,
        "group_name": sys_cfg.group_name,
        "role": user.get_role_display(),
        "reason": reason or "Approved",
    }
    subject, body = _render_template_or_default(
        "account_approved",
        f"[{sys_cfg.group_name}] Your Account Has Been Approved",
        (
            "Hello {member_name},\n\n"
            "Your account on the {group_name} portal has been approved by the System Admin "
            "(Role: {role}). You may now sign in using your email or phone number.\n\n"
            "— {group_name}"
        ),
        ctx,
    )
    _send_direct_account_email(to_email=user.email, subject=subject, body=body)
    notify_users(
        recipients=[user],
        category=NotificationCategory.GENERAL,
        title="Account Approved",
        message=f"Your account has been approved as {user.get_role_display()}.",
        link_url=reverse("accounts:profile"),
        send_email=False,
    )
    return user


@transaction.atomic
def reject_user_account(
    *,
    user: User,
    rejected_by: User,
    reason: str,
    ip_address: str | None = None,
) -> User:
    """Reject a pending/user account with a required reason and notify the applicant by email."""
    _require_system_admin(rejected_by)
    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        raise ValidationError("A rejection reason is strictly required.")
    if user.pk == rejected_by.pk:
        raise ValidationError("You cannot reject your own System Admin account.")

    now = timezone.now()
    prev_status = user.account_status
    user.account_status = AccountStatus.REJECTED
    user.is_active = False
    user.rejected_by = rejected_by
    user.rejected_at = now
    user.rejection_reason = cleaned_reason
    user.status_reason = cleaned_reason
    user.status_changed_by = rejected_by
    user.status_changed_at = now
    user.status_change_ip = ip_address
    user.save()

    AccountApprovalLog.objects.create(
        user=user,
        action=AccountApprovalAction.REJECTED,
        from_status=prev_status,
        to_status=AccountStatus.REJECTED,
        performed_by=rejected_by,
        ip_address=ip_address,
        reason=cleaned_reason,
    )
    record_audit_event(
        category=AuditCategory.RBAC,
        action="USER_ACCOUNT_REJECTED",
        actor=rejected_by,
        target=user,
        summary=f"Rejected account {user.email}. Reason: {cleaned_reason}",
        metadata={"from_status": prev_status, "reason": cleaned_reason},
        ip_address=ip_address,
    )

    from core.system_settings_services import get_system_settings

    sys_cfg = get_system_settings()
    ctx = {
        "member_name": user.display_name,
        "group_name": sys_cfg.group_name,
        "reason": cleaned_reason,
    }
    subject, body = _render_template_or_default(
        "account_rejected",
        f"[{sys_cfg.group_name}] Account Registration Decision",
        (
            "Hello {member_name},\n\n"
            "Your account registration for {group_name} was not approved.\n"
            "Reason: {reason}\n\n"
            "If you believe this was in error, please contact the System Admin or Secretary.\n\n"
            "— {group_name}"
        ),
        ctx,
    )
    _send_direct_account_email(to_email=user.email, subject=subject, body=body)
    return user


@transaction.atomic
def change_user_account_status(
    *,
    user: User,
    new_status: str,
    actor: User,
    reason: str = "",
    ip_address: str | None = None,
) -> User:
    """Suspend, reactivate, or deactivate a user account (strictly System Admin only)."""
    _require_system_admin(actor)
    if new_status not in {AccountStatus.SUSPENDED, AccountStatus.ACTIVE, AccountStatus.DEACTIVATED}:
        raise ValidationError("Unsupported status transition.")
    if user.pk == actor.pk and new_status != AccountStatus.ACTIVE:
        raise ValidationError("You cannot suspend or deactivate your own System Admin account.")

    prev_status = user.account_status
    now = timezone.now()
    user.account_status = new_status
    user.is_active = new_status == AccountStatus.ACTIVE
    user.status_reason = (reason or "").strip()
    user.status_changed_by = actor
    user.status_changed_at = now
    user.status_change_ip = ip_address
    if new_status == AccountStatus.ACTIVE and not user.approved_at:
        user.approved_by = actor
        user.approved_at = now
    user.save()

    action_map = {
        AccountStatus.SUSPENDED: AccountApprovalAction.SUSPENDED,
        AccountStatus.ACTIVE: AccountApprovalAction.REACTIVATED,
        AccountStatus.DEACTIVATED: AccountApprovalAction.DEACTIVATED,
    }
    AccountApprovalLog.objects.create(
        user=user,
        action=action_map[new_status],
        from_status=prev_status,
        to_status=new_status,
        performed_by=actor,
        ip_address=ip_address,
        reason=(reason or f"Status changed to {new_status}.").strip(),
    )
    record_audit_event(
        category=AuditCategory.RBAC,
        action=f"USER_ACCOUNT_{new_status}",
        actor=actor,
        target=user,
        summary=f"Changed {user.email} account status from {prev_status} to {new_status}. {reason}".strip(),
        metadata={"from_status": prev_status, "to_status": new_status, "reason": reason},
        ip_address=ip_address,
    )
    return user


@transaction.atomic
def admin_reset_user_password(
    *,
    user: User,
    new_password: str,
    actor: User,
    force_change: bool = True,
    ip_address: str | None = None,
) -> User:
    """System Admin resets a user's password and optionally forces change at next login."""
    _require_system_admin(actor)
    user.set_password(new_password)
    user.must_change_password = bool(force_change)
    user.save(update_fields=["password", "must_change_password"])

    AccountApprovalLog.objects.create(
        user=user,
        action=AccountApprovalAction.PASSWORD_RESET,
        from_status=user.account_status,
        to_status=user.account_status,
        performed_by=actor,
        ip_address=ip_address,
        reason="Temporary password set by System Admin"
        + (" (password change forced on next login)." if force_change else "."),
    )
    record_audit_event(
        category=AuditCategory.SECURITY,
        action="ADMIN_PASSWORD_RESET",
        actor=actor,
        target=user,
        summary=f"System Admin reset password for {user.email} (force_change={force_change}).",
        ip_address=ip_address,
    )
    return user


@transaction.atomic
def set_force_password_change(
    *,
    user: User,
    actor: User,
    force: bool = True,
    ip_address: str | None = None,
) -> User:
    """Toggle `must_change_password` flag on a user account."""
    _require_system_admin(actor)
    user.must_change_password = bool(force)
    user.save(update_fields=["must_change_password"])
    AccountApprovalLog.objects.create(
        user=user,
        action=AccountApprovalAction.FORCE_PASSWORD_CHANGE,
        from_status=user.account_status,
        to_status=user.account_status,
        performed_by=actor,
        ip_address=ip_address,
        reason="Forced password change on next login enabled." if force else "Forced password change cleared.",
    )
    return user


@transaction.atomic
def bulk_approve_users(
    *,
    user_ids: list[int],
    approved_by: User,
    ip_address: str | None = None,
) -> int:
    """Bulk-approve multiple PENDING user accounts."""
    _require_system_admin(approved_by)
    pending_users = User.objects.filter(pk__in=user_ids, account_status=AccountStatus.PENDING)
    count = 0
    for u in pending_users:
        approve_user_account(
            user=u,
            approved_by=approved_by,
            reason="Bulk-approved by System Admin.",
            ip_address=ip_address,
        )
        count += 1
    return count


# =============================================================================
# PART 2: SAFE USER DELETION vs ARCHIVING (SYSTEM ADMIN ONLY)
# =============================================================================


def inspect_user_financial_history(user: User) -> dict:
    """
    Inspect every financial & ledger module for history linked to `user` (either as a
    member or as an officer who recorded protected financial records).

    Returns `{"has_history": bool, "counts": dict[str, int], "summary": str}`.
    """
    from contributions.models import (
        ContributionReceipt,
        EntryShareInstallment,
        MemberLedgerEntry,
        MonthlyShareContribution,
        WelfareContribution,
    )
    from finance.accounting_models import (
        BankReconciliation,
        JournalEntry,
        MainBankSignatory,
        OperatingTransaction,
        PaymentVoucher,
        PaymentVoucherApproval,
        PettyCashTransaction,
    )
    from finance.models import DividendAllocation, Fine, FinePayment
    from investments.models import (
        ProfitDistributionPayout,
        ProjectMemberContribution,
        ProjectMemberHolding,
    )
    from loans.models import LoanApplication, LoanRepayment
    from welfare.models import WelfareClaim, WelfareRefund

    counts: dict[str, int] = {}

    def _add(label: str, n: int) -> None:
        if n > 0:
            counts[label] = counts.get(label, 0) + n

    member = getattr(user, "member_profile", None)
    if member is not None and member.pk is None:
        member = None
    if member is not None:
        _add("Ledger Entries", MemberLedgerEntry.objects.filter(member=member).count())
        _add("Contribution Receipts", ContributionReceipt.objects.filter(member=member).count())
        _add(
            "Monthly Share Payments",
            MonthlyShareContribution.objects.filter(member=member, amount_paid__gt=0).count(),
        )
        _add(
            "Welfare Contributions",
            WelfareContribution.objects.filter(member=member, amount_paid__gt=0).count(),
        )
        _add(
            "Entry Share Payments",
            EntryShareInstallment.objects.filter(
                entry_account__member=member, amount_paid__gt=0
            ).count(),
        )
        _add("Loans", LoanApplication.objects.filter(member=member).count())
        _add("Welfare Claims", WelfareClaim.objects.filter(member=member).count())
        _add("Welfare Refunds", WelfareRefund.objects.filter(claim__member=member).count())
        _add("Fines", Fine.objects.filter(member=member).count())
        _add("Fine Payments", FinePayment.objects.filter(fine__member=member).count())
        _add("Dividend Allocations", DividendAllocation.objects.filter(member=member).count())
        _add("Investment Contributions", ProjectMemberContribution.objects.filter(member=member).count())
        _add(
            "Investment Holdings",
            ProjectMemberHolding.objects.filter(member=member, amount_contributed__gt=0).count(),
        )
        _add("Investment Payouts", ProfitDistributionPayout.objects.filter(member=member).count())

    # Check M-Pesa transactions if the `mpesa` app is installed and migrated
    try:
        from mpesa.models import MpesaTransaction

        if member is not None:
            _add("M-Pesa Transactions", MpesaTransaction.objects.filter(member=member).count())
        else:
            _add("M-Pesa Transactions", MpesaTransaction.objects.filter(initiated_by=user).count())
    except Exception:
        pass

    # Check officer/treasurer/signatory financial records protected by on_delete=PROTECT
    _add("Issued Receipts", ContributionReceipt.objects.filter(issued_by=user).count())
    _add("Recorded Ledger Entries", MemberLedgerEntry.objects.filter(recorded_by=user).count())
    _add("Recorded Loan Repayments", LoanRepayment.objects.filter(recorded_by=user).count())
    _add("Raised / Collected Fines", Fine.objects.filter(raised_by=user).count() + FinePayment.objects.filter(collected_by=user).count())
    _add("Payment Vouchers / Approvals", PaymentVoucher.objects.filter(initiated_by=user).count() + PaymentVoucher.objects.filter(executed_by=user).count() + PaymentVoucherApproval.objects.filter(signatory__user=user).count())
    _add("Bank Signatory Mandates", MainBankSignatory.objects.filter(user=user).count())
    _add("Petty Cash / Operating / Reconciliations", PettyCashTransaction.objects.filter(recorded_by=user).count() + OperatingTransaction.objects.filter(recorded_by=user).count() + BankReconciliation.objects.filter(reconciled_by=user).count())
    _add("GL Journal Postings", JournalEntry.objects.filter(posted_by=user).count())

    has_history = len(counts) > 0
    summary = (
        ", ".join(f"{k}: {v}" for k, v in counts.items())
        if has_history
        else "No financial or ledger history."
    )
    return {
        "has_history": has_history,
        "counts": counts,
        "summary": summary,
    }


def _guard_user_delete_or_archive(*, target: User, actor: User, password: str, reason: str) -> str:
    """Enforce System Admin role, non-self, non-last-System-Admin, password re-entry & reason."""
    _require_system_admin(actor)

    if target.pk == actor.pk:
        raise ValidationError("You cannot delete or archive your own System Admin account.")

    if target.role == UserRole.SYSTEM_ADMIN or target.is_superuser:
        other_active_admins = (
            User.objects.filter(
                account_status=AccountStatus.ACTIVE,
                role=UserRole.SYSTEM_ADMIN,
            )
            .exclude(pk=target.pk)
            .exists()
        )
        if not other_active_admins:
            raise ValidationError(
                "Cannot delete or archive the last remaining active System Admin account."
            )

    if not password or not actor.check_password(password):
        raise ValidationError({"password": "Incorrect administrator password. Action aborted."})

    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 5:
        raise ValidationError(
            {"reason": "Please provide a clear reason (at least 5 characters)."}
        )
    return cleaned_reason


@transaction.atomic
def delete_user_account(
    *,
    user: User,
    actor: User,
    password: str,
    reason: str,
    ip_address: str | None = None,
) -> dict:
    """
    Permanently hard-delete a user ONLY if they have zero financial history.

    If any financial history exists, raises `ValidationError(code='has_financial_history')`
    explaining why hard-deletion is blocked and directing the admin to Archive instead.
    """
    cleaned_reason = _guard_user_delete_or_archive(
        target=user, actor=actor, password=password, reason=reason
    )
    history = inspect_user_financial_history(user)
    if history["has_history"]:
        raise ValidationError(
            f"Cannot permanently delete {user.display_name} ({user.email}) because financial "
            f"history exists ({history['summary']}). Use 'Archive User' instead to disable login "
            f"while preserving all accounting records.",
            code="has_financial_history",
        )

    snapshot = {
        "user_id": user.pk,
        "email": user.email,
        "full_name": user.display_name,
        "phone_number": user.phone_number,
        "role": user.role,
        "account_status": user.account_status,
        "reason": cleaned_reason,
    }

    # Unlink member profile if one was linked (keeps member register safe if needed)
    member = getattr(user, "member_profile", None)
    if member is not None and member.pk is None:
        member = None
    if member is not None:
        member.user = None
        member.save(update_fields=["user"])

    user.delete()

    record_audit_event(
        category=AuditCategory.RBAC,
        action="USER_ACCOUNT_HARD_DELETED",
        actor=actor,
        target_model="accounts.user",
        target_pk=str(snapshot["user_id"]),
        target_repr=f"{snapshot['full_name']} <{snapshot['email']}>",
        summary=(
            f"Permanently deleted user {snapshot['email']} (Role: {snapshot['role']}, no financial history). "
            f"Reason: {cleaned_reason}"
        ),
        metadata=snapshot,
        ip_address=ip_address,
    )
    return snapshot


@transaction.atomic
def archive_user_account(
    *,
    user: User,
    actor: User,
    password: str,
    reason: str,
    ip_address: str | None = None,
) -> User:
    """
    Archive a user account (`AccountStatus.ARCHIVED`, `is_active=False`):
    prevents login, kicks out active sessions, hides from active user list, preserves
    100% of financial & audit history, and remains restorable by System Admin.
    """
    cleaned_reason = _guard_user_delete_or_archive(
        target=user, actor=actor, password=password, reason=reason
    )
    prev_status = user.account_status
    now = timezone.now()
    user.account_status = AccountStatus.ARCHIVED
    user.is_active = False
    user.status_reason = cleaned_reason
    user.status_changed_by = actor
    user.status_changed_at = now
    user.status_change_ip = ip_address
    user.save()

    AccountApprovalLog.objects.create(
        user=user,
        action=AccountApprovalAction.ARCHIVED,
        from_status=prev_status,
        to_status=AccountStatus.ARCHIVED,
        performed_by=actor,
        ip_address=ip_address,
        reason=cleaned_reason,
    )
    record_audit_event(
        category=AuditCategory.RBAC,
        action="USER_ACCOUNT_ARCHIVED",
        actor=actor,
        target=user,
        summary=f"Archived user {user.email} (financial records preserved). Reason: {cleaned_reason}",
        metadata={"from_status": prev_status, "reason": cleaned_reason},
        ip_address=ip_address,
    )
    return user


@transaction.atomic
def restore_archived_user(
    *,
    user: User,
    actor: User,
    reason: str = "",
    ip_address: str | None = None,
) -> User:
    """Restore an ARCHIVED user back to ACTIVE status."""
    _require_system_admin(actor)
    if user.account_status != AccountStatus.ARCHIVED:
        raise ValidationError("Only archived accounts can be restored via this action.")

    prev_status = user.account_status
    now = timezone.now()
    cleaned_reason = (reason or "Restored from archive by System Admin.").strip()
    user.account_status = AccountStatus.ACTIVE
    user.is_active = True
    user.status_reason = cleaned_reason
    user.status_changed_by = actor
    user.status_changed_at = now
    user.status_change_ip = ip_address
    user.save()

    AccountApprovalLog.objects.create(
        user=user,
        action=AccountApprovalAction.RESTORED,
        from_status=prev_status,
        to_status=AccountStatus.ACTIVE,
        performed_by=actor,
        ip_address=ip_address,
        reason=cleaned_reason,
    )
    record_audit_event(
        category=AuditCategory.RBAC,
        action="USER_ACCOUNT_RESTORED",
        actor=actor,
        target=user,
        summary=f"Restored archived user {user.email} to ACTIVE. {cleaned_reason}",
        metadata={"from_status": prev_status, "reason": cleaned_reason},
        ip_address=ip_address,
    )
    return user


@transaction.atomic
def bulk_delete_users(
    *,
    user_ids: list[int],
    actor: User,
    password: str,
    reason: str,
    archive_if_history: bool = False,
    ip_address: str | None = None,
) -> dict:
    """
    Bulk delete selected users (requiring password & reason).

    Users with financial history are NEVER hard-deleted; if `archive_if_history=True` they are
    archived, otherwise they are reported in `needs_archive` so the UI offers archiving them.
    """
    _require_system_admin(actor)
    if not password or not actor.check_password(password):
        raise ValidationError({"password": "Incorrect administrator password. Bulk action aborted."})
    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 5:
        raise ValidationError({"reason": "Please provide a clear reason (at least 5 characters)."})

    targets = list(User.objects.filter(pk__in=user_ids).order_by("id"))
    deleted_emails: list[str] = []
    archived_emails: list[str] = []
    needs_archive: list[dict] = []
    blocked: list[str] = []

    for u in targets:
        try:
            _guard_user_delete_or_archive(
                target=u, actor=actor, password=password, reason=cleaned_reason
            )
        except ValidationError as exc:
            blocked.append(f"{u.email}: {'; '.join(exc.messages)}")
            continue

        history = inspect_user_financial_history(u)
        if history["has_history"]:
            if archive_if_history:
                archive_user_account(
                    user=u,
                    actor=actor,
                    password=password,
                    reason=cleaned_reason,
                    ip_address=ip_address,
                )
                archived_emails.append(u.email)
            else:
                needs_archive.append({"id": u.pk, "email": u.email, "summary": history["summary"]})
        else:
            delete_user_account(
                user=u,
                actor=actor,
                password=password,
                reason=cleaned_reason,
                ip_address=ip_address,
            )
            deleted_emails.append(u.email)

    return {
        "deleted": deleted_emails,
        "archived": archived_emails,
        "needs_archive": needs_archive,
        "blocked": blocked,
    }


# =============================================================================
# PART 3: ADMIN-SENT SINGLE-USE PASSWORD RESET LINKS (EMAIL, SMS, COPY, WA.ME)
# =============================================================================

RESET_LINK_MAX_PER_HOUR = 5
RESET_LINK_COOLDOWN_SECONDS = 30


def _hash_reset_token(raw_token: str) -> str:
    return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()


def build_whatsapp_reset_share_url(*, phone_number: str, full_name: str, group_name: str, reset_url: str, expiry_hours: int) -> str:
    """Build a `https://wa.me/...` share URL with a prefilled password reset message."""
    digits = "".join(ch for ch in (phone_number or "") if ch.isdigit())
    if digits.startswith("0") and len(digits) >= 10:
        digits = "254" + digits[1:]
    msg = (
        f"Hello {full_name}, here is your secure single-use password reset link for "
        f"{group_name}: {reset_url}\n"
        f"This link expires in {expiry_hours} hour(s) and can only be used once."
    )
    encoded = quote(msg)
    return f"https://wa.me/{digits}?text={encoded}" if digits else f"https://wa.me/?text={encoded}"


@transaction.atomic
def invalidate_user_reset_links(
    *,
    user: User,
    actor: User,
    ip_address: str | None = None,
    log_event: bool = True,
) -> int:
    """Invalidate all active (`SENT`/`OPENED`) admin password reset links for `user`."""
    _require_system_admin(actor)
    now = timezone.now()
    count = AdminPasswordResetLink.objects.filter(
        user=user,
        status__in=[ResetLinkStatus.SENT, ResetLinkStatus.OPENED],
    ).update(status=ResetLinkStatus.INVALIDATED, invalidated_at=now)

    if count > 0 and log_event:
        AccountApprovalLog.objects.create(
            user=user,
            action=AccountApprovalAction.RESET_LINK_INVALIDATED,
            from_status=user.account_status,
            to_status=user.account_status,
            performed_by=actor,
            ip_address=ip_address,
            reason=f"Invalidated {count} previous password reset link(s).",
        )
        record_audit_event(
            category=AuditCategory.SECURITY,
            action="ADMIN_PASSWORD_RESET_LINKS_INVALIDATED",
            actor=actor,
            target=user,
            summary=f"System Admin invalidated {count} active password reset link(s) for {user.email}.",
            metadata={"invalidated_count": count},
            ip_address=ip_address,
        )
    return count


@transaction.atomic
def create_admin_password_reset_link(
    *,
    user: User,
    actor: User,
    base_url: str,
    ip_address: str | None = None,
    send_email: bool = True,
    send_sms: bool = True,
    skip_cooldown: bool = False,
) -> dict:
    """
    Generate a cryptographically random, single-use, time-limited password reset link
    for an ACTIVE user, invalidate all prior links, enforce anti-spam rate limits,
    deliver by Email + SMS (if configured), and return `{link, raw_url, wa_url, expiry_hours}`.

    The System Admin never sees or sets the user's password.
    """
    _require_system_admin(actor)

    if user.account_status != AccountStatus.ACTIVE:
        raise ValidationError(
            f"Cannot send a password reset link to {user.display_name} because their account "
            f"status is '{user.get_account_status_display()}'. Only ACTIVE accounts can reset passwords."
        )

    # Anti-spam rate limits per target user (hourly cap + short cooldown)
    cooldown_key = f"g10:reset_link_cd:{user.pk}"
    hourly_key = f"g10:reset_link_hr:{user.pk}"
    if not skip_cooldown and cache.get(cooldown_key):
        raise ValidationError(
            f"A reset link was just issued for {user.email}. Please wait {RESET_LINK_COOLDOWN_SECONDS} seconds before resending."
        )
    hourly_count = int(cache.get(hourly_key, 0) or 0)
    if hourly_count >= RESET_LINK_MAX_PER_HOUR:
        raise ValidationError(
            f"Rate limit reached: maximum {RESET_LINK_MAX_PER_HOUR} password reset links per hour for {user.email}."
        )

    from core.system_settings_services import get_system_settings

    sys_cfg = get_system_settings()
    expiry_hours = max(1, int(getattr(sys_cfg, "password_reset_link_expiry_hours", 24) or 24))

    # Automatically invalidate any previous active links
    invalidate_user_reset_links(user=user, actor=actor, ip_address=ip_address, log_event=False)

    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_reset_token(raw_token)
    expires_at = timezone.now() + timedelta(hours=expiry_hours)

    reset_path = reverse("accounts:admin_reset_link_confirm", args=[raw_token])
    reset_url = f"{base_url.rstrip('/')}{reset_path}"
    wa_url = build_whatsapp_reset_share_url(
        phone_number=user.phone_number,
        full_name=user.display_name,
        group_name=sys_cfg.group_name,
        reset_url=reset_url,
        expiry_hours=expiry_hours,
    )

    email_sent = False
    if send_email and user.email:
        subject = f"[{sys_cfg.group_name}] Set Your New Password (Expires in {expiry_hours}h)"
        body = (
            f"Hello {user.display_name},\n\n"
            f"The System Admin has sent you a secure, single-use link to set a new password "
            f"for your {sys_cfg.group_name} account:\n\n"
            f"{reset_url}\n\n"
            f"This link expires in {expiry_hours} hour(s) and can only be used once. "
            f"Any previous reset links have been invalidated.\n\n"
            f"— {sys_cfg.group_name}"
        )
        _send_direct_account_email(to_email=user.email, subject=subject, body=body)
        email_sent = True

    sms_sent = False
    if send_sms and user.phone_number and getattr(sys_cfg, "sms_enabled", True):
        try:
            from core.sms import dispatch_sms

            sms_res = dispatch_sms(
                phone_number=user.phone_number,
                message=(
                    f"{sys_cfg.short_name}: Reset your password (valid {expiry_hours}h): {reset_url}"
                ),
            )
            sms_sent = bool(sms_res.success)
        except Exception:
            sms_sent = False

    link = AdminPasswordResetLink.objects.create(
        user=user,
        created_by=actor,
        token_hash=token_hash,
        status=ResetLinkStatus.SENT,
        expires_at=expires_at,
        sent_via_email=email_sent,
        sent_via_sms=sms_sent,
        created_ip=ip_address,
    )

    cache.set(cooldown_key, 1, timeout=RESET_LINK_COOLDOWN_SECONDS)
    cache.set(hourly_key, hourly_count + 1, timeout=3600)

    AccountApprovalLog.objects.create(
        user=user,
        action=AccountApprovalAction.RESET_LINK_SENT,
        from_status=user.account_status,
        to_status=user.account_status,
        performed_by=actor,
        ip_address=ip_address,
        reason=(
            f"Sent single-use password reset link (expires in {expiry_hours}h; "
            f"email={'yes' if email_sent else 'no'}, sms={'yes' if sms_sent else 'no'})."
        ),
    )
    record_audit_event(
        category=AuditCategory.SECURITY,
        action="ADMIN_PASSWORD_RESET_LINK_SENT",
        actor=actor,
        target=user,
        summary=(
            f"System Admin issued single-use password reset link #{link.pk} for {user.email} "
            f"(expires in {expiry_hours}h)."
        ),
        metadata={
            "reset_link_id": link.pk,
            "expiry_hours": expiry_hours,
            "sent_via_email": email_sent,
            "sent_via_sms": sms_sent,
        },
        ip_address=ip_address,
    )

    return {
        "link": link,
        "reset_url": reset_url,
        "wa_url": wa_url,
        "expiry_hours": expiry_hours,
    }


def resolve_admin_reset_link(
    raw_token: str,
    *,
    ip_address: str | None = None,
    mark_opened: bool = False,
) -> tuple[AdminPasswordResetLink | None, str]:
    """
    Validate a raw reset token and return `(link_or_none, error_message)`.

    Automatically updates expired links to `EXPIRED`, blocks non-ACTIVE accounts,
    and optionally marks `SENT -> OPENED` on first visit with audit trail logging.
    """
    token_hash = _hash_reset_token(raw_token)
    link = (
        AdminPasswordResetLink.objects.select_related("user")
        .filter(token_hash=token_hash)
        .first()
    )
    if link is None:
        return None, "This password reset link is invalid or does not exist."

    if link.status == ResetLinkStatus.USED:
        return None, "This password reset link has already been used."
    if link.status == ResetLinkStatus.INVALIDATED:
        return None, "This password reset link was invalidated because a newer link was issued or it was revoked."

    now = timezone.now()
    if link.status == ResetLinkStatus.EXPIRED or now > link.expires_at:
        if link.status != ResetLinkStatus.EXPIRED:
            link.status = ResetLinkStatus.EXPIRED
            link.save(update_fields=["status"])
        return None, "This password reset link has expired. Please request a new link from the System Admin."

    if link.user.account_status != AccountStatus.ACTIVE:
        return None, link.user.get_login_blocked_message()

    if mark_opened and link.status == ResetLinkStatus.SENT:
        link.status = ResetLinkStatus.OPENED
        link.opened_at = now
        link.save(update_fields=["status", "opened_at"])
        AccountApprovalLog.objects.create(
            user=link.user,
            action=AccountApprovalAction.RESET_LINK_OPENED,
            from_status=link.user.account_status,
            to_status=link.user.account_status,
            performed_by=link.user,
            ip_address=ip_address,
            reason=f"User opened password reset link #{link.pk}.",
        )
        record_audit_event(
            category=AuditCategory.SECURITY,
            action="PASSWORD_RESET_LINK_OPENED",
            actor=link.user,
            target=link.user,
            summary=f"{link.user.email} opened admin-issued password reset link #{link.pk}.",
            metadata={"reset_link_id": link.pk},
            ip_address=ip_address,
        )

    return link, ""


@transaction.atomic
def complete_admin_reset_link(
    *,
    raw_token: str,
    new_password: str,
    ip_address: str | None = None,
) -> User:
    """Consume a valid single-use reset link atomically, set the user's new password, and audit."""
    from accounts.forms import validate_dynamic_password_strength

    token_hash = _hash_reset_token(raw_token)
    link = (
        AdminPasswordResetLink.objects.select_for_update()
        .select_related("user")
        .filter(token_hash=token_hash)
        .first()
    )
    if link is None or link.status not in {ResetLinkStatus.SENT, ResetLinkStatus.OPENED}:
        raise ValidationError("This password reset link is no longer valid.")

    now = timezone.now()
    if now > link.expires_at:
        link.status = ResetLinkStatus.EXPIRED
        link.save(update_fields=["status"])
        raise ValidationError("This password reset link has expired.")

    user = link.user
    if user.account_status != AccountStatus.ACTIVE:
        raise ValidationError(user.get_login_blocked_message())

    validate_dynamic_password_strength(new_password, user=user)

    user.set_password(new_password)
    user.must_change_password = False
    user.save(update_fields=["password", "must_change_password"])

    link.status = ResetLinkStatus.USED
    link.used_at = now
    link.used_ip = ip_address
    link.save(update_fields=["status", "used_at", "used_ip"])

    AccountApprovalLog.objects.create(
        user=user,
        action=AccountApprovalAction.RESET_LINK_USED,
        from_status=user.account_status,
        to_status=user.account_status,
        performed_by=user,
        ip_address=ip_address,
        reason=f"User set a new password via single-use reset link #{link.pk}.",
    )
    record_audit_event(
        category=AuditCategory.SECURITY,
        action="PASSWORD_RESET_LINK_USED",
        actor=user,
        target=user,
        summary=f"{user.email} completed password reset using admin-issued link #{link.pk}.",
        metadata={"reset_link_id": link.pk},
        ip_address=ip_address,
    )
    return user


# =============================================================================
# DELETABLE ACCOUNT APPROVAL & STATUS AUDIT TRAIL (SYSTEM ADMIN / SUPER ADMIN)
# =============================================================================


@transaction.atomic
def delete_account_approval_logs(
    *,
    actor: User,
    password: str,
    reason: str,
    target_user: User | None = None,
    scope: str = "bulk",
    log_id: int | None = None,
    log_ids: list[int] | None = None,
    date_from=None,
    date_to=None,
    action_filter: str = "",
    search_query: str = "",
    exported_before_delete: bool = False,
    ip_address: str | None = None,
) -> dict:
    """
    Authorized System Admin / Super Admin-only hard deletion of `AccountApprovalLog` entries
    from a user's detail page or the global Account Approval Log screen.

    Supports:
    - `scope="single"` (`log_id` required)
    - `scope="bulk"` (`log_ids` required)
    - `scope="all"` (all entries for `target_user`, or all filtered entries if `target_user` is None)
    - `scope="filtered"` / `"date_range"` (all entries matching `target_user`, `date_from`, `date_to`, `action_filter`, `search_query`)

    Enforces:
    1. Strictly active System Admin or Super Admin (`is_superuser` or `role == SYSTEM_ADMIN`).
    2. Both `SystemSetting.allow_approval_log_deletion` ("Allow deletion of approval and status logs")
       and `SystemSetting.allow_audit_log_deletion` must be enabled.
    3. Admin password re-entry verified via `actor.check_password(password)`.
    4. Typed deletion reason (at least 5 characters).
    5. Creates a permanent `core.AuditDeletionRecord` (who, when, IP, reason, count, date range,
       user concerned, exported flag) and appends an `ACCOUNT_APPROVAL_LOG_DELETED` event to `core.AuditLog`.
    """
    from datetime import datetime as _dt
    from django.db.models import Q as _Q
    from core.models import AuditDeletionRecord
    from core.system_settings_services import get_system_settings

    if (
        actor is None
        or not getattr(actor, "is_authenticated", False)
        or not getattr(actor, "is_active", False)
        or getattr(actor, "account_status", None) != AccountStatus.ACTIVE
        or not (actor.is_superuser or getattr(actor, "role", None) == UserRole.SYSTEM_ADMIN)
    ):
        raise PermissionDenied(
            "Only an active System Admin / Super Admin may delete Account Approval & Status Audit Trail entries."
        )

    sys_cfg = get_system_settings()
    if not getattr(sys_cfg, "allow_approval_log_deletion", True):
        raise PermissionDenied(
            "Deletion of Account Approval and Status logs is currently disabled in System Settings (Security tab)."
        )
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

    normalized_scope = (scope or "bulk").strip().lower()
    qs = AccountApprovalLog.objects.select_related("user").all()
    if target_user is not None:
        qs = qs.filter(user=target_user)

    if normalized_scope == "single":
        if not log_id:
            raise ValidationError("Select an approval trail entry to delete.")
        qs = qs.filter(pk=log_id)
        scope_type = "SINGLE"
    elif normalized_scope == "bulk":
        valid_ids = [int(i) for i in (log_ids or []) if str(i).isdigit()]
        if not valid_ids:
            raise ValidationError("Select at least one approval trail entry to delete.")
        qs = qs.filter(pk__in=valid_ids)
        scope_type = "BULK"
    elif normalized_scope in {"all", "filtered", "date_range"}:
        if normalized_scope == "date_range" and not (date_from or date_to):
            raise ValidationError("Specify at least a From Date or To Date for date-range deletion.")
        if target_user is None and not (
            date_from or date_to or (action_filter or "").strip() or (search_query or "").strip()
        ):
            raise ValidationError(
                "Apply at least one filter (user, date range, action or search) before deleting filtered entries."
            )
        if date_from:
            start_dt = timezone.make_aware(_dt.combine(date_from, _dt.min.time()))
            qs = qs.filter(created_at__gte=start_dt)
        if date_to:
            end_dt = timezone.make_aware(_dt.combine(date_to, _dt.max.time()))
            qs = qs.filter(created_at__lte=end_dt)
        if action_filter and action_filter in AccountApprovalAction.values:
            qs = qs.filter(action=action_filter)
        cleaned_q = (search_query or "").strip()
        if cleaned_q:
            qs = qs.filter(
                _Q(user__email__icontains=cleaned_q)
                | _Q(user__first_name__icontains=cleaned_q)
                | _Q(user__last_name__icontains=cleaned_q)
                | _Q(reason__icontains=cleaned_q)
                | _Q(action__icontains=cleaned_q)
            )
        scope_type = "FILTERED"
    else:
        raise ValidationError("Invalid deletion scope specified.")

    rows = list(qs.values_list("pk", "action", "user_id", "user__email").order_by("id"))
    if not rows:
        raise ValidationError("No matching Account Approval & Status Audit Trail entries found to delete.")

    deleted_ids = [pk for pk, _, _, _ in rows]
    deleted_count = len(deleted_ids)

    distinct_users = {(uid, uemail) for _, _, uid, uemail in rows if uid is not None}
    resolved_target_user = target_user
    resolved_target_email = target_user.email if target_user is not None else ""
    if resolved_target_user is None:
        if len(distinct_users) == 1:
            only_uid, only_email = next(iter(distinct_users))
            resolved_target_user = User.objects.filter(pk=only_uid).first()
            resolved_target_email = only_email or ""
        elif len(distinct_users) > 1:
            resolved_target_email = f"Multiple users ({len(distinct_users)})"

    who_label = resolved_target_email or "all users"
    id_summary = (
        f"ApprovalLog #{deleted_ids[0]} ({who_label})"
        if deleted_count == 1
        else f"ApprovalLogs #{deleted_ids[0]}..#{deleted_ids[-1]} ({deleted_count} entries; {who_label})"
    )

    AccountApprovalLog.objects.filter(pk__in=deleted_ids).delete()

    deletion_record = AuditDeletionRecord.objects.create(
        deleted_by=actor,
        deleted_by_email=actor.email,
        ip_address=ip_address,
        reason=cleaned_reason,
        entries_deleted_count=deleted_count,
        scope_type=scope_type,
        date_from=date_from,
        date_to=date_to,
        module_filter="ACCOUNT_APPROVAL_LOG",
        target_user=resolved_target_user,
        target_user_email=resolved_target_email[:254],
        search_filter=(f"user:{resolved_target_email}" if resolved_target_email else (search_query or ""))[:160],
        deleted_sequence_summary=id_summary[:255],
        exported_before_delete=bool(exported_before_delete),
    )

    record_audit_event(
        category=AuditCategory.SECURITY,
        action="ACCOUNT_APPROVAL_LOG_DELETED",
        actor=actor,
        target=resolved_target_user,
        target_repr=resolved_target_email or "Account Approval Logs",
        summary=(
            f"System Admin {actor.email} deleted {deleted_count} Account Approval & Status Audit Trail "
            f"entry/entries ({who_label}). Reason: {cleaned_reason}"
        ),
        metadata={
            "target_user_id": resolved_target_user.pk if resolved_target_user else None,
            "target_user_email": resolved_target_email,
            "deleted_count": deleted_count,
            "scope": normalized_scope,
            "date_from": date_from.isoformat() if date_from else None,
            "date_to": date_to.isoformat() if date_to else None,
            "exported_before_delete": bool(exported_before_delete),
            "deletion_record_id": deletion_record.pk,
            "reason": cleaned_reason,
        },
        ip_address=ip_address,
    )

    return {
        "deleted_count": deleted_count,
        "deletion_record_id": deletion_record.pk,
        "scope": normalized_scope,
        "target_user_email": resolved_target_email,
    }


