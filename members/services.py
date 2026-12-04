"""
Super Admin / System Admin member deletion, archiving, personal-data purge, and restoration services.

Accounting & Statutory Integrity Rules:
1. Strictly ONLY an active Super Admin / System Admin (`can_delete_members`) may delete,
   archive, purge, or restore a member profile. All other roles (including Chairperson, Secretary,
   Treasurer, Chief Whip, Auditor, and Member) receive `PermissionDenied` (HTTP 403).
2. Rule A — permanent hard-deletion is allowed ONLY when the member has zero financial history and
   zero `on_delete=PROTECT` governance/statutory records (empty auto-generated zero-paid
   contribution schedules and zero-contribution holding shells are cleaned up safely). Their Next of
   Kin and (by default) linked user account are deleted with them.
3. Rule B — a member WITH records is never cascade-deleted (that would wipe shares, loans, receipts
   and break group totals). Instead the System Admin may:
   a) Archive (default): hide the member, block login, keep every record (`archive_member_record`).
   b) Purge personal data (`purge_member_personal_data`): after exporting the full statement (PDF and
      Excel), typing the member number, re-entering their password and giving a reason, personal
      details (name, ID, phone, email, photo, signature, next of kin) are erased and the member becomes
      'Deleted member <number>', while every ledger line, receipt, loan and contribution stays.
4. Deletion/purge is blocked by open loans, open welfare refunds, unpaid/open exit cases, pending
   votes, held offices, a System Admin login link, or the admin's own record
   (`get_member_deletion_blockers`).
5. Every delete, archive and purge writes a permanent, non-deletable `MemberDeletionRecord` AND an
   immutable `core.AuditLog` event; each requires password re-entry and a typed reason.
"""

from datetime import timedelta

from django.contrib.auth.hashers import make_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.utils import timezone

from accounts.models import AccountStatus
from accounts.permissions import can_delete_members
from core.audit import record_audit_event
from core.models import AuditCategory
from members.models import Member, MemberDeletionOption, MemberDeletionRecord, MemberStatus

STATEMENT_EXPORT_MAX_AGE = timedelta(hours=24)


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


def get_member_deletion_blockers(member: Member, actor=None) -> list[dict]:
    """
    Return every operational blocker that must be resolved or reassigned before `member`
    can be permanently deleted or have personal data purged.

    Each blocker is `{"code", "label", "detail"}`. Codes: SELF, ADMIN_ACCOUNT, OPEN_LOAN,
    PENDING_VOTE, OPEN_WELFARE_REFUND, UNPAID_EXIT_REFUND, OPEN_EXIT, LAST_OFFICER, OFFICE.
    """
    from accounts.models import User, UserRole
    from finance.models import ExpulsionRecommendation, ExpulsionStatus
    from governance.leadership_models import (
        AGMElectionStatus,
        ElectionCandidate,
        OfficeBearerTerm,
        OfficeTitle,
        TermStatus,
    )
    from governance.models import ExitStatus, MembershipExit
    from loans.models import LIVE_LOAN_STATUSES, LoanApplication, LoanStatus
    from welfare.models import WelfareClaim, WelfareClaimStatus

    blockers: list[dict] = []

    def _add(code: str, label: str, detail: str) -> None:
        blockers.append({"code": code, "label": label, "detail": detail})

    # 0. Own record / System Admin login link
    if actor is not None and member.user_id and member.user_id == getattr(actor, "pk", None):
        _add(
            "SELF",
            "Your own member record",
            "A System Admin cannot delete or purge their own member record.",
        )
    linked_user = member.user
    if linked_user is not None and (
        linked_user.is_superuser or linked_user.role == UserRole.SYSTEM_ADMIN
    ):
        _add(
            "ADMIN_ACCOUNT",
            "Linked System Admin login",
            f"{linked_user.email} is a System Admin account; unlink or change its role first.",
        )

    # 1. Open loans (disbursed / active / defaulted)
    open_loans = list(
        LoanApplication.objects.filter(member=member, status__in=LIVE_LOAN_STATUSES).values_list(
            "loan_number", "status"
        )
    )
    if open_loans:
        _add(
            "OPEN_LOAN",
            f"Open loan(s): {len(open_loans)}",
            ", ".join(f"{num} ({st})" for num, st in open_loans)
            + " — clear or resolve the loan(s) first.",
        )

    # 2. Pending votes
    vote_details: list[str] = []
    own_pending = list(
        LoanApplication.objects.filter(
            member=member,
            status__in=[LoanStatus.SUBMITTED, LoanStatus.VOTING, LoanStatus.APPROVED],
        ).values_list("loan_number", "status")
    )
    if own_pending:
        vote_details.append(
            "own loan application(s) awaiting vote/disbursement: "
            + ", ".join(f"{n} ({s})" for n, s in own_pending)
        )
    if member.status == MemberStatus.ACTIVE:
        awaiting_vote = list(
            LoanApplication.objects.filter(status=LoanStatus.VOTING)
            .exclude(member=member)
            .exclude(approval_votes__voter=member)
            .values_list("loan_number", flat=True)
        )
        if awaiting_vote:
            vote_details.append(
                "has not yet voted on loan(s): " + ", ".join(awaiting_vote)
            )
    pending_expulsions = list(
        ExpulsionRecommendation.objects.filter(
            member=member,
            status__in=[ExpulsionStatus.RECOMMENDED, ExpulsionStatus.PASSED],
        ).values_list("pk", flat=True)
    )
    if pending_expulsions:
        vote_details.append(f"{len(pending_expulsions)} expulsion recommendation(s) not yet concluded")
    open_candidacies = list(
        ElectionCandidate.objects.filter(
            member=member,
            election__status__in=[
                AGMElectionStatus.NOMINATIONS_OPEN,
                AGMElectionStatus.VOTING_OPEN,
                AGMElectionStatus.RESULTS_DECLARED,
            ],
        ).values_list("election__election_code", flat=True)
    )
    if open_candidacies:
        vote_details.append("candidate in open AGM election(s): " + ", ".join(open_candidacies))
    if vote_details:
        _add("PENDING_VOTE", "Pending vote", "; ".join(vote_details))

    # 3. Open welfare refund (advance paid out, not yet fully refunded)
    open_claims = list(
        WelfareClaim.objects.filter(
            member=member,
            status__in=[WelfareClaimStatus.DISBURSED, WelfareClaimStatus.REFUNDING],
        ).values_list("claim_number", flat=True)
    )
    if open_claims:
        _add(
            "OPEN_WELFARE_REFUND",
            f"Open welfare refund(s): {len(open_claims)}",
            ", ".join(open_claims) + " — the welfare advance must be fully refunded first.",
        )

    # 4. Unpaid exit refund / open exit case
    open_exits = list(
        MembershipExit.objects.filter(member=member)
        .exclude(status__in=[ExitStatus.SETTLED, ExitStatus.WITHDRAWN])
        .values_list("exit_code", "status")
    )
    unpaid_exit = [c for c, s in open_exits if s == ExitStatus.APPROVED_FOR_SETTLEMENT]
    other_exit = [c for c, s in open_exits if s != ExitStatus.APPROVED_FOR_SETTLEMENT]
    if unpaid_exit:
        _add(
            "UNPAID_EXIT_REFUND",
            f"Unpaid exit refund(s): {len(unpaid_exit)}",
            ", ".join(unpaid_exit) + " — the Treasurer must settle the exit refund first.",
        )
    if other_exit:
        _add(
            "OPEN_EXIT",
            f"Open membership exit case(s): {len(other_exit)}",
            ", ".join(other_exit) + " — conclude or withdraw the exit case first.",
        )

    # 5. Held offices (active office-bearer terms and officer login roles)
    office_to_role = {
        OfficeTitle.CHAIRPERSON: UserRole.CHAIRPERSON,
        OfficeTitle.SECRETARY: UserRole.SECRETARY,
        OfficeTitle.TREASURER: UserRole.TREASURER,
        OfficeTitle.CHIEF_WHIP: UserRole.CHIEF_WHIP,
    }
    role_to_label = {
        UserRole.CHAIRPERSON: "Chairperson",
        UserRole.SECRETARY: "Secretary",
        UserRole.TREASURER: "Treasurer",
        UserRole.CHIEF_WHIP: "Chief Whip",
        UserRole.AUDITOR: "Auditor",
    }
    held_roles: set[str] = set()
    for office in OfficeBearerTerm.objects.filter(
        member=member, status=TermStatus.ACTIVE
    ).values_list("office", flat=True):
        held_roles.add(office_to_role.get(office, office))
    if linked_user is not None and linked_user.role in role_to_label:
        held_roles.add(linked_user.role)

    exclude_user_pk = member.user_id or 0
    for role in sorted(held_roles):
        label = role_to_label.get(role, str(role).replace("_", " ").title())
        office_code = next((o for o, r in office_to_role.items() if r == role), None)
        other_terms = (
            OfficeBearerTerm.objects.filter(office=office_code, status=TermStatus.ACTIVE)
            .exclude(member=member)
            .exists()
            if office_code
            else False
        )
        other_users = (
            User.objects.filter(role=role, account_status=AccountStatus.ACTIVE, is_active=True)
            .exclude(pk=exclude_user_pk)
            .exists()
        )
        if role in {UserRole.CHAIRPERSON, UserRole.SECRETARY, UserRole.TREASURER} and not (
            other_terms or other_users
        ):
            _add(
                "LAST_OFFICER",
                f"Last {label}",
                f"This member is the only {label}; reassign the office to another member first.",
            )
        else:
            _add(
                "OFFICE",
                f"Holds office: {label}",
                f"Reassign or end the {label} term before deleting this member.",
            )

    return blockers


def format_blockers(blockers: list[dict]) -> str:
    return " | ".join(f"{b['label']} — {b['detail']}" for b in blockers)


def assert_member_deletable(member: Member, actor=None) -> None:
    """Raise `ValidationError(code='has_blockers')` listing every blocker, if any."""
    blockers = get_member_deletion_blockers(member, actor)
    if blockers:
        raise ValidationError(
            f"Deletion blocked for member {member.member_number}: {format_blockers(blockers)}",
            code="has_blockers",
        )


def _record_member_deletion(
    *,
    actor,
    member_number: str,
    option: str,
    reason: str,
    counts: dict | None = None,
    linked_user_action: str = "",
    pdf_exported: bool = False,
    xlsx_exported: bool = False,
    ip_address: str | None = None,
) -> MemberDeletionRecord:
    counts = dict(counts or {})
    return MemberDeletionRecord.objects.create(
        deleted_by=actor,
        deleted_by_email=actor.email,
        ip_address=ip_address,
        reason=reason,
        member_number=member_number,
        option_used=option,
        records_kept_counts=counts,
        total_records_kept=sum(int(v) for v in counts.values()),
        linked_user_action=linked_user_action[:60],
        statement_exported_pdf=pdf_exported,
        statement_exported_xlsx=xlsx_exported,
    )


def _delete_member_media(member: Member) -> None:
    """Remove stored photo, thumbnail and signature files (safe when empty/missing)."""
    for field_name in ("photo", "photo_thumbnail", "signature"):
        try:
            getattr(member, field_name).delete(save=False)
        except Exception:
            pass


@transaction.atomic
def delete_member_record(
    *,
    member: Member,
    actor,
    password: str,
    reason: str,
    also_delete_user: bool = True,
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

    if member.user_id and member.user_id == actor.pk:
        raise ValidationError(
            "A System Admin cannot delete their own member record.",
            code="self_delete",
        )

    blockers = get_member_deletion_blockers(member, actor)
    history = inspect_member_history(member)
    if not history["can_hard_delete"]:
        extra = f" Additional blockers: {format_blockers(blockers)}" if blockers else ""
        raise ValidationError(
            f"Cannot permanently delete member {member.member_number} ({member.full_name}) "
            f"because protected records exist ({history['summary']}). "
            f"Use 'Archive Member' instead to hide them from active lists while preserving "
            f"all financial and constitutional records.{extra}",
            code="has_protected_history",
        )
    if blockers:
        raise ValidationError(
            f"Deletion blocked for member {member.member_number}: {format_blockers(blockers)}",
            code="has_blockers",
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
    nok_deleted_count = member.next_of_kin.count()
    _delete_member_media(member)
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
    snapshot["next_of_kin_deleted"] = nok_deleted_count
    if user_delete_note:
        snapshot["linked_user_preserved_reason"] = user_delete_note

    if linked_user is None:
        user_action = "none (no linked account)"
    elif user_deleted:
        user_action = "linked account deleted"
    elif also_delete_user:
        user_action = "linked account preserved"
    else:
        user_action = "linked account kept"
    deletion_record = _record_member_deletion(
        actor=actor,
        member_number=snapshot["member_number"],
        option=MemberDeletionOption.HARD_DELETE,
        reason=cleaned_reason,
        counts={},
        linked_user_action=user_action,
        ip_address=ip_address,
    )
    snapshot["deletion_record_id"] = deletion_record.pk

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
    history_for_record = inspect_member_history(member)
    deletion_record = _record_member_deletion(
        actor=actor,
        member_number=member.member_number,
        option=MemberDeletionOption.ARCHIVE,
        reason=cleaned_reason,
        counts=history_for_record["counts"],
        linked_user_action=(
            "linked account archived" if linked_user_archived else "linked account unchanged"
        ),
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
                    also_delete_user=True,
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



# =============================================================================
# Rule B(b): Purge personal data while keeping every accounting record
# =============================================================================


def get_statement_export_status(member: Member) -> dict:
    """Report whether fresh (<= 24h) full-statement PDF and Excel exports exist for `member`."""
    now = timezone.now()

    def _fresh(ts) -> bool:
        return bool(ts and (now - ts) <= STATEMENT_EXPORT_MAX_AGE)

    pdf_ok = _fresh(member.statement_pdf_exported_at)
    xlsx_ok = _fresh(member.statement_xlsx_exported_at)
    return {
        "pdf_ok": pdf_ok,
        "xlsx_ok": xlsx_ok,
        "both_ok": pdf_ok and xlsx_ok,
        "pdf_at": member.statement_pdf_exported_at,
        "xlsx_at": member.statement_xlsx_exported_at,
        "max_age_hours": int(STATEMENT_EXPORT_MAX_AGE.total_seconds() // 3600),
    }


def _scrub_linked_user_for_purge(*, user, member_number: str, actor, password: str, reason: str, ip_address):
    """
    Remove the purged member's login: hard-delete it when it has no accounting trail, otherwise
    anonymise it, make the password unusable, and archive it (kicking out active sessions).
    """
    from accounts.models import AccountApprovalAction, AccountApprovalLog, User
    from accounts.services import delete_user_account, inspect_user_financial_history

    fresh = User.objects.filter(pk=user.pk).first()
    if fresh is None:
        return "linked account already removed"

    if not inspect_user_financial_history(fresh)["has_history"]:
        try:
            delete_user_account(
                user=fresh,
                actor=actor,
                password=password,
                reason=f"Linked member {member_number} personal data purged: {reason}",
                ip_address=ip_address,
            )
            return "linked account deleted"
        except (ValidationError, models.ProtectedError):
            fresh = User.objects.filter(pk=user.pk).first()
            if fresh is None:
                return "linked account deleted"

    prev_status = fresh.account_status
    now = timezone.now()
    User.objects.filter(pk=fresh.pk).update(
        first_name="Deleted",
        last_name=f"member {member_number}",
        email=f"deleted.{member_number.lower()}.{fresh.pk}@purged.invalid",
        phone_number=f"+254{fresh.pk:012d}",
        id_number="",
        password=make_password(None),
        is_active=False,
        account_status=AccountStatus.ARCHIVED,
        must_change_password=False,
        status_reason=f"Personal data of member {member_number} purged.",
        status_changed_by=actor,
        status_changed_at=now,
        status_change_ip=ip_address,
    )
    AccountApprovalLog.objects.create(
        user=fresh,
        action=AccountApprovalAction.ARCHIVED,
        from_status=prev_status,
        to_status=AccountStatus.ARCHIVED,
        performed_by=actor,
        ip_address=ip_address,
        reason=f"Linked member {member_number} personal data purged; login anonymised and disabled.",
    )
    return "linked account anonymised and disabled"


@transaction.atomic
def purge_member_personal_data(
    *,
    member: Member,
    actor,
    password: str,
    reason: str,
    confirm_member_number: str,
    ip_address: str | None = None,
) -> dict:
    """
    Rule B(b): erase a member's personal details while keeping the accounting trail intact.

    Preconditions (all enforced):
    - actor is an active System Admin / Super Admin, re-enters their password, gives a reason;
    - the member HAS financial/group records (otherwise use permanent delete);
    - full statement exported as BOTH PDF and Excel within the last 24 hours;
    - the member number is typed exactly;
    - no operational blockers (open loan/welfare refund/exit refund, pending vote, held office,
      System Admin link, or the admin's own record).

    Effects: name -> 'Deleted member <number>'; ID number, phone, email, photo, signature and all
    Next of Kin erased; the linked login is removed/anonymised and disabled. Every ledger line,
    receipt, loan, fine and contribution stays, so group totals still add up.
    """
    _require_super_admin_for_member_delete(actor)
    cleaned_reason = _verify_password_and_reason(actor=actor, password=password, reason=reason)

    member = Member.objects.select_for_update().select_related("user").get(pk=member.pk)
    if member.is_personal_data_purged:
        raise ValidationError(f"Personal data of member {member.member_number} was already purged.")

    if member.user_id and member.user_id == actor.pk:
        raise ValidationError("A System Admin cannot purge their own member record.", code="self_delete")

    history = inspect_member_history(member)
    if not history["has_blocking_history"]:
        raise ValidationError(
            f"Member {member.member_number} has no financial or group records; use 'Delete Member "
            f"Permanently' instead of a personal-data purge."
        )

    export = get_statement_export_status(member)
    if not export["both_ok"]:
        missing = [n for n, ok in (("PDF", export["pdf_ok"]), ("Excel", export["xlsx_ok"])) if not ok]
        raise ValidationError(
            f"Export the member's full statement ({' and '.join(missing)}) within the last "
            f"{export['max_age_hours']} hours before purging personal data."
        )

    if (confirm_member_number or "").strip().upper() != member.member_number.upper():
        raise ValidationError(
            {"confirm_member_number": f"Type the member number exactly ({member.member_number}) to confirm."}
        )

    assert_member_deletable(member, actor)

    member_number = member.member_number
    linked_user = member.user
    nok_count = member.next_of_kin.count()
    prev_status = member.status

    # 1. Erase Next of Kin (confidential personal data) and stored media
    member.next_of_kin.all().delete()
    _delete_member_media(member)

    # 2. Replace the member with a non-identifying placeholder (ledger/receipts keep their FK)
    member.full_name = f"Deleted member {member_number}"
    member.id_number = None
    member.phone = None
    member.email = None
    member.photo = None
    member.photo_thumbnail = None
    member.signature = None
    member.user = None
    member.is_personal_data_purged = True
    member.purged_at = timezone.now()
    if member.status in {MemberStatus.ACTIVE, MemberStatus.SUSPENDED}:
        member.status = MemberStatus.ARCHIVED
    member.updated_by = actor
    member.save(
        update_fields=[
            "full_name",
            "id_number",
            "phone",
            "email",
            "photo",
            "photo_thumbnail",
            "signature",
            "user",
            "is_personal_data_purged",
            "purged_at",
            "status",
            "updated_by",
            "updated_at",
        ]
    )

    # 3. Remove / anonymise the linked login
    user_action = "none (no linked account)"
    if linked_user is not None:
        user_action = _scrub_linked_user_for_purge(
            user=linked_user,
            member_number=member_number,
            actor=actor,
            password=password,
            reason=cleaned_reason,
            ip_address=ip_address,
        )

    record = _record_member_deletion(
        actor=actor,
        member_number=member_number,
        option=MemberDeletionOption.PURGE_PERSONAL_DATA,
        reason=cleaned_reason,
        counts=history["counts"],
        linked_user_action=user_action,
        pdf_exported=True,
        xlsx_exported=True,
        ip_address=ip_address,
    )

    record_audit_event(
        category=AuditCategory.PRIVACY_ID,
        action="MEMBER_PERSONAL_DATA_PURGED",
        actor=actor,
        target=member,
        target_repr=f"Deleted member {member_number}",
        summary=(
            f"System Admin {actor.email} purged personal data of member {member_number} "
            f"(name, ID, phone, email, photo, signature, {nok_count} next-of-kin record(s) erased; "
            f"{sum(history['counts'].values())} financial/group record(s) kept). Reason: {cleaned_reason}"
        ),
        metadata={
            "member_number": member_number,
            "from_status": prev_status,
            "records_kept": history["counts"],
            "next_of_kin_erased": nok_count,
            "linked_user_action": user_action,
            "deletion_record_id": record.pk,
            "reason": cleaned_reason,
        },
        ip_address=ip_address,
    )

    return {
        "member_number": member_number,
        "records_kept": history["counts"],
        "total_records_kept": sum(history["counts"].values()),
        "next_of_kin_erased": nok_count,
        "linked_user_action": user_action,
        "deletion_record_id": record.pk,
    }
