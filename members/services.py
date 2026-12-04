"""
Super Admin / System Admin member deletion, archiving, and restoration services.

Accounting & Statutory Integrity Rules:
1. Strictly ONLY an active Super Admin / System Admin (`can_delete_members`) may delete,
   archive, or restore a member profile. All other roles (including Chairperson, Secretary,
   Treasurer, Chief Whip, Auditor, and Member) receive `PermissionDenied` (HTTP 403).
2. Permanent hard-deletion is allowed ONLY when the member has zero financial history and
   zero `on_delete=PROTECT` governance/statutory records (empty auto-generated zero-paid
   contribution schedules and zero-contribution holding shells are cleaned up safely).
3. If the member has financial or protected statutory history, permanent deletion is blocked
   with a clear itemized explanation and the Super Admin is offered `archive_member_record()`
   instead (`MemberStatus.ARCHIVED`, hidden from active directory, disables linked user login
   if enabled, preserves 100% of ledger & statutory records, and remains restorable).
4. Every deletion, archive, and restoration requires Super Admin password re-entry (for
   delete/archive) and a typed reason, and writes an immutable `core.AuditLog` record.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction

from accounts.models import AccountStatus
from accounts.permissions import can_delete_members
from core.audit import record_audit_event
from core.models import AuditCategory
from members.models import Member, MemberStatus


def _require_super_admin_for_member_delete(actor) -> None:
    if not can_delete_members(actor):
        raise PermissionDenied(
            "Only an active Super Admin / System Admin may delete, archive, or restore member records."
        )


def _verify_password_and_reason(*, actor, password: str, reason: str) -> str:
    if not password or not actor.check_password(password):
        raise ValidationError({"password": "Incorrect administrator password. Action aborted."})
    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 5:
        raise ValidationError(
            {"reason": "Please provide a clear reason (at least 5 characters)."}
        )
    return cleaned_reason


def inspect_member_history(member: Member) -> dict:
    """
    Inspect every financial, ledger, M-Pesa, and `on_delete=PROTECT` governance/statutory
    record referencing `member`.

    Returns:
        {
            "has_financial_history": bool,
            "has_protected_records": bool,
            "has_blocking_history": bool,
            "can_hard_delete": bool,
            "financial_counts": dict[str, int],
            "protected_other_counts": dict[str, int],
            "counts": dict[str, int],
            "summary": str,
        }
    """
    from contributions.models import (
        ContributionReceipt,
        EntryShareInstallment,
        MemberLedgerEntry,
        MonthlyShareContribution,
        WelfareContribution,
    )
    from finance.models import (
        AGMArrearsFlag,
        DividendAllocation,
        ExpulsionRecommendation,
        Fine,
        MemberSuspension,
    )
    from governance.models import (
        AuditCommitteeApprovalVote,
        AuditCommitteeMember,
        DissolutionMemberPayout,
        ElectionBallot,
        ElectionCandidate,
        MemberCertificate,
        MembershipExit,
        OfficeBearerTerm,
        OfficerHandover,
    )
    from investments.models import (
        InvestmentShareVesting,
        ProfitDistributionPayout,
        ProjectAccountSignatory,
        ProjectMemberContribution,
        ProjectMemberHolding,
    )
    from loans.models import LoanApplication, LoanApprovalVote
    from meetings.models import MeetingAttendance
    from welfare.models import InterimWelfareCommitteeMember, WelfareClaim, WelfareRefund

    financial_counts: dict[str, int] = {}
    protected_other_counts: dict[str, int] = {}

    def _add_fin(label: str, count: int) -> None:
        if count > 0:
            financial_counts[label] = count

    def _add_other(label: str, count: int) -> None:
        if count > 0:
            protected_other_counts[label] = count

    # 1. Financial / monetary records (strictly non-destructible accounting trail)
    _add_fin("Contribution Receipts", ContributionReceipt.objects.filter(member=member).count())
    _add_fin("Ledger Entries", MemberLedgerEntry.objects.filter(member=member).count())
    _add_fin(
        "Paid Monthly Shares",
        MonthlyShareContribution.objects.filter(member=member, amount_paid__gt=0).count(),
    )
    _add_fin(
        "Paid Welfare Levies",
        WelfareContribution.objects.filter(member=member, amount_paid__gt=0).count(),
    )
    _add_fin(
        "Paid Entry Share Installments",
        EntryShareInstallment.objects.filter(
            entry_account__member=member, amount_paid__gt=0
        ).count(),
    )
    _add_fin("Loans", LoanApplication.objects.filter(member=member).count())
    _add_fin("Welfare Claims", WelfareClaim.objects.filter(member=member).count())
    _add_fin("Welfare Refunds", WelfareRefund.objects.filter(payer_member=member).count())
    _add_fin("Fines", Fine.objects.filter(member=member).count())
    _add_fin("Dividend Allocations", DividendAllocation.objects.filter(member=member).count())
    _add_fin(
        "Investment Contributions",
        ProjectMemberContribution.objects.filter(member=member).count(),
    )
    _add_fin(
        "Investment Holdings",
        ProjectMemberHolding.objects.filter(member=member, amount_contributed__gt=0).count(),
    )
    _add_fin(
        "Investment Profit Payouts",
        ProfitDistributionPayout.objects.filter(member=member).count(),
    )
    _add_fin(
        "Investment Share Vestings",
        InvestmentShareVesting.objects.filter(deceased_member=member).count(),
    )
    _add_fin(
        "Dissolution Payouts",
        DissolutionMemberPayout.objects.filter(member=member).count(),
    )

    try:
        from mpesa.models import MpesaTransaction

        _add_fin("M-Pesa Transactions", MpesaTransaction.objects.filter(member=member).count())
    except Exception:
        pass

    # 2. Protected statutory / governance / voting / attendance records (`on_delete=PROTECT`)
    known_protect_models = {
        (ContributionReceipt, "member"),
        (MemberLedgerEntry, "member"),
        (LoanApplication, "member"),
        (WelfareClaim, "member"),
        (WelfareRefund, "payer_member"),
        (Fine, "member"),
        (DividendAllocation, "member"),
        (ProjectMemberContribution, "member"),
        (ProjectMemberHolding, "member"),
        (ProfitDistributionPayout, "member"),
        (InvestmentShareVesting, "deceased_member"),
        (DissolutionMemberPayout, "member"),
    }
    try:
        from mpesa.models import MpesaTransaction

        known_protect_models.add((MpesaTransaction, "member"))
    except Exception:
        pass

    explicit_other_checks = [
        ("Loan Approval Votes", LoanApprovalVote, "voter"),
        ("Meeting Attendance Records", MeetingAttendance, "member"),
        ("Welfare Committee Appointments", InterimWelfareCommitteeMember, "member"),
        ("Investment Signatory Mandates", ProjectAccountSignatory, "member"),
        ("AGM Arrears Flags", AGMArrearsFlag, "member"),
        ("Suspension Records", MemberSuspension, "member"),
        ("Expulsion Recommendations", ExpulsionRecommendation, "member"),
        ("Membership Exit Records", MembershipExit, "member"),
        ("Membership Certificates", MemberCertificate, "member"),
        ("Election Candidacies", ElectionCandidate, "member"),
        ("Election Ballots", ElectionBallot, "voter_member"),
        ("Office Bearer Terms", OfficeBearerTerm, "member"),
        ("Officer Handovers", OfficerHandover, "incoming_member"),
        ("Audit Committee Appointments", AuditCommitteeMember, "member"),
        ("Audit Committee Votes", AuditCommitteeApprovalVote, "voter_member"),
    ]
    for label, model_cls, field_name in explicit_other_checks:
        known_protect_models.add((model_cls, field_name))
        _add_other(label, model_cls.objects.filter(**{field_name: member}).count())

    # 3. Dynamic safety net: catch any future `on_delete=PROTECT` relation pointing to Member
    for rel in Member._meta.related_objects:
        if rel.field.remote_field.on_delete is models.PROTECT:
            key = (rel.related_model, rel.field.name)
            if key in known_protect_models:
                continue
            cnt = rel.related_model.objects.filter(**{rel.field.name: member}).count()
            if cnt > 0:
                label = str(rel.related_model._meta.verbose_name_plural).title()
                _add_other(label, cnt)

    combined = {**financial_counts, **protected_other_counts}
    has_fin = len(financial_counts) > 0
    has_other = len(protected_other_counts) > 0
    has_blocking = has_fin or has_other
    summary = (
        ", ".join(f"{k}: {v}" for k, v in combined.items())
        if has_blocking
        else "No financial or protected statutory records."
    )

    return {
        "has_financial_history": has_fin,
        "has_protected_records": has_other,
        "has_blocking_history": has_blocking,
        "can_hard_delete": not has_blocking,
        "financial_counts": financial_counts,
        "protected_other_counts": protected_other_counts,
        "counts": combined,
        "summary": summary,
    }


@transaction.atomic
def delete_member_record(
    *,
    member: Member,
    actor,
    password: str,
    reason: str,
    also_delete_user: bool = False,
    ip_address: str | None = None,
) -> dict:
    """
    Permanently hard-delete a `Member` record ONLY if they have zero financial history
    and zero protected statutory/governance records.

    Safe auto-generated zero-paid contribution shells (`EntryShareAccount`, `MonthlyShareContribution`,
    `WelfareContribution`, zero-contribution `ProjectMemberHolding`, `NextOfKin`, `RegularMeetingRollCall`)
    are cleaned up automatically.
    """
    _require_super_admin_for_member_delete(actor)
    cleaned_reason = _verify_password_and_reason(actor=actor, password=password, reason=reason)

    if also_delete_user and member.user_id and member.user_id == actor.pk:
        raise ValidationError(
            "You cannot delete your own linked Super Admin / System Admin login account. "
            "Uncheck 'Also delete linked user account' if you only want to remove the member profile."
        )

    history = inspect_member_history(member)
    if not history["can_hard_delete"]:
        raise ValidationError(
            f"Cannot permanently delete member {member.member_number} ({member.full_name}) "
            f"because protected records exist ({history['summary']}). "
            f"Use 'Archive Member' instead to hide them from active lists while preserving "
            f"all financial and constitutional records.",
            code="has_protected_history",
        )

    from investments.models import ProjectMemberHolding

    linked_user = member.user
    snapshot = {
        "member_id": member.pk,
        "member_number": member.member_number,
        "full_name": member.full_name,
        "email": member.email,
        "phone": member.phone,
        "membership_type": member.membership_type,
        "status": member.status,
        "linked_user_email": linked_user.email if linked_user else "",
        "also_delete_user": bool(also_delete_user),
        "reason": cleaned_reason,
    }

    # Remove any empty zero-contribution investment holding shell (which uses PROTECT FK)
    ProjectMemberHolding.objects.filter(member=member, amount_contributed=0).delete()

    # Delete member (safely cascades NextOfKin, unpaid empty schedules, roll calls)
    member.delete()

    user_deleted = False
    user_delete_note = ""
    if also_delete_user and linked_user is not None:
        from accounts.models import User
        from accounts.services import delete_user_account

        # Re-fetch fresh User instance so stale reverse OneToOne cache (`member_profile` with pk=None) is cleared
        fresh_linked_user = User.objects.filter(pk=linked_user.pk).first()
        if fresh_linked_user is not None:
            try:
                delete_user_account(
                    user=fresh_linked_user,
                    actor=actor,
                    password=password,
                    reason=f"Linked member {snapshot['member_number']} permanently deleted: {cleaned_reason}",
                    ip_address=ip_address,
                )
                user_deleted = True
            except ValidationError as exc:
                user_delete_note = "; ".join(exc.messages)

    snapshot["linked_user_deleted"] = user_deleted
    if user_delete_note:
        snapshot["linked_user_preserved_reason"] = user_delete_note

    record_audit_event(
        category=AuditCategory.GOVERNANCE,
        action="MEMBER_HARD_DELETED",
        actor=actor,
        target_model="members.member",
        target_pk=str(snapshot["member_id"]),
        target_repr=f"{snapshot['member_number']} — {snapshot['full_name']}",
        summary=(
            f"Super Admin {actor.email} permanently deleted member {snapshot['member_number']} "
            f"({snapshot['full_name']}). Reason: {cleaned_reason}"
        ),
        metadata=snapshot,
        ip_address=ip_address,
    )

    return snapshot


@transaction.atomic
def archive_member_record(
    *,
    member: Member,
    actor,
    password: str,
    reason: str,
    archive_linked_user: bool = True,
    ip_address: str | None = None,
) -> Member:
    """
    Archive a member (`MemberStatus.ARCHIVED`): hides from active directory and excludes
    from active constitutional counts while preserving 100% of financial & statutory history.

    When `archive_linked_user=True`, also archives the linked user login account (unless it
    belongs to the acting admin or is the last active System Admin).
    """
    _require_super_admin_for_member_delete(actor)
    cleaned_reason = _verify_password_and_reason(actor=actor, password=password, reason=reason)

    if member.status == MemberStatus.ARCHIVED:
        raise ValidationError(f"Member {member.member_number} is already archived.")

    prev_status = member.status
    member.status = MemberStatus.ARCHIVED
    member.updated_by = actor
    member.save(update_fields=["status", "updated_by", "updated_at"])

    linked_user_archived = False
    linked_user = member.user
    if (
        archive_linked_user
        and linked_user is not None
        and linked_user.pk != actor.pk
        and linked_user.account_status != AccountStatus.ARCHIVED
    ):
        from accounts.services import archive_user_account

        try:
            archive_user_account(
                user=linked_user,
                actor=actor,
                password=password,
                reason=f"Linked member {member.member_number} archived: {cleaned_reason}",
                ip_address=ip_address,
            )
            linked_user_archived = True
        except ValidationError:
            # Keep member archived even if linked user is e.g. the last active System Admin
            linked_user_archived = False

    record_audit_event(
        category=AuditCategory.GOVERNANCE,
        action="MEMBER_ARCHIVED",
        actor=actor,
        target=member,
        summary=(
            f"Super Admin {actor.email} archived member {member.member_number} ({member.full_name}; "
            f"previous status: {prev_status}). Financial & statutory records preserved. Reason: {cleaned_reason}"
        ),
        metadata={
            "member_number": member.member_number,
            "from_status": prev_status,
            "to_status": MemberStatus.ARCHIVED,
            "linked_user_archived": linked_user_archived,
            "reason": cleaned_reason,
        },
        ip_address=ip_address,
    )
    return member


@transaction.atomic
def restore_archived_member(
    *,
    member: Member,
    actor,
    reason: str = "",
    restore_linked_user: bool = False,
    ip_address: str | None = None,
) -> Member:
    """Restore an ARCHIVED member back to ACTIVE status (respecting MAX_MEMBER_LIMIT)."""
    _require_super_admin_for_member_delete(actor)

    if member.status != MemberStatus.ARCHIVED:
        raise ValidationError("Only archived members can be restored via this action.")

    cleaned_reason = (reason or "Restored from archive by Super Admin.").strip()
    member.status = MemberStatus.ACTIVE
    member.updated_by = actor
    # Enforce constitutional MAX_MEMBER_LIMIT cap cleanly before saving
    member.full_clean()
    member.save(update_fields=["status", "updated_by", "updated_at"])

    linked_user_restored = False
    linked_user = member.user
    if (
        restore_linked_user
        and linked_user is not None
        and linked_user.account_status == AccountStatus.ARCHIVED
    ):
        from accounts.services import restore_archived_user

        restore_archived_user(
            user=linked_user,
            actor=actor,
            reason=f"Linked member {member.member_number} restored: {cleaned_reason}",
            ip_address=ip_address,
        )
        linked_user_restored = True

    record_audit_event(
        category=AuditCategory.GOVERNANCE,
        action="MEMBER_RESTORED",
        actor=actor,
        target=member,
        summary=(
            f"Super Admin {actor.email} restored archived member {member.member_number} "
            f"({member.full_name}) to ACTIVE. {cleaned_reason}"
        ),
        metadata={
            "member_number": member.member_number,
            "linked_user_restored": linked_user_restored,
            "reason": cleaned_reason,
        },
        ip_address=ip_address,
    )
    return member


@transaction.atomic
def bulk_delete_members(
    *,
    member_ids: list[int],
    actor,
    password: str,
    reason: str,
    archive_if_history: bool = False,
    ip_address: str | None = None,
) -> dict:
    """
    Bulk delete selected members (Super Admin / System Admin only; requires password & reason).

    Members with zero financial/protected history are permanently hard-deleted.
    Members with financial or protected statutory records are NEVER hard-deleted:
    if `archive_if_history=True` they are archived; otherwise returned in `needs_archive`.
    """
    _require_super_admin_for_member_delete(actor)
    cleaned_reason = _verify_password_and_reason(actor=actor, password=password, reason=reason)

    targets = list(Member.objects.select_related("user").filter(pk__in=member_ids).order_by("id"))
    deleted: list[str] = []
    archived: list[str] = []
    needs_archive: list[dict] = []
    blocked: list[str] = []

    for m in targets:
        history = inspect_member_history(m)
        label = f"{m.member_number} ({m.full_name})"
        if history["can_hard_delete"]:
            try:
                delete_member_record(
                    member=m,
                    actor=actor,
                    password=password,
                    reason=cleaned_reason,
                    also_delete_user=False,
                    ip_address=ip_address,
                )
                deleted.append(label)
            except ValidationError as exc:
                blocked.append(f"{label}: {'; '.join(exc.messages)}")
        else:
            if archive_if_history:
                if m.status == MemberStatus.ARCHIVED:
                    blocked.append(f"{label}: already archived")
                    continue
                try:
                    archive_member_record(
                        member=m,
                        actor=actor,
                        password=password,
                        reason=cleaned_reason,
                        archive_linked_user=True,
                        ip_address=ip_address,
                    )
                    archived.append(label)
                except ValidationError as exc:
                    blocked.append(f"{label}: {'; '.join(exc.messages)}")
            else:
                needs_archive.append({"id": m.pk, "label": label, "summary": history["summary"]})

    return {
        "deleted": deleted,
        "archived": archived,
        "needs_archive": needs_archive,
        "blocked": blocked,
    }

