"""
Account Approval, Registration & User Lifecycle Management Services (System Admin Only).

Enforces strict System Admin authorization, records both `AccountApprovalLog` and
immutable `core.AuditLog` entries with client IP attribution, and dispatches
fail-silent email + in-app notifications using live System Settings.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import (
    AccountApprovalAction,
    AccountApprovalLog,
    AccountStatus,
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

