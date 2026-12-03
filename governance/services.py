"""
Business-logic service layer for G-10 Governance:
1. Membership Exits (Resignation w/ 3-month notice via Secretary, Expulsion w/ 2/3 vote,
   Automatic triggers for 3 months unpaid shares & 3 consecutive missed meetings, Death)
2. Constitutional Refund Calculator (10% deduction on resignation/expulsion, 100% less
   obligations on death paid to Next of Kin/Trustee, investment shares vesting on death)
3. Group Dissolution Calculator & AGM 2/3 + Registrar Approval Plan (proportional share
   and investment refunds)
4. Official Member Certificate Generator (dual-signed by Chairperson and Secretary)
"""

import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import User, UserRole
from accounts.permissions import (
    can_enact_governance_votes,
    can_manage_discipline,
    can_record_money,
    can_vest_investment_shares,
)
from contributions.models import (
    LedgerEntryType,
    MemberLedgerEntry,
    MembershipDefaultFlag,
    PaymentMethod,
)
from contributions.services import (
    add_months,
    get_member_contributions_summary,
    get_member_total_shares,
    process_month_end_defaults,
)
from core.constants import ConstitutionKey
from core.models import NotificationCategory, check_two_thirds_majority
from core.notifications import notify_user, notify_users
from core.services import get_decimal_setting, get_int_setting
from finance.models import ExpulsionRecommendation, ExpulsionStatus
from finance.services import get_member_fines_summary
from governance.models import (
    AttendanceStatus,
    CertificateStatus,
    DissolutionMemberPayout,
    DissolutionPlan,
    DissolutionProjectPool,
    DissolutionStatus,
    ExitStatus,
    ExitType,
    MemberCertificate,
    MembershipExit,
    RegularMeetingRollCall,
)
from investments.models import InvestmentProject, InvestmentProjectStatus, ProjectMemberHolding
from investments.services import (
    get_member_investments_summary,
    vest_deceased_member_project_shares,
)
from loans.services import get_member_loan_summary
from members.models import Member, MemberStatus, NextOfKin
from welfare.services import get_member_welfare_summary

ZERO = Decimal("0.00")
TWO_PLACES = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")


def _q(val: Decimal) -> Decimal:
    return Decimal(val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _q4(val: Decimal) -> Decimal:
    return Decimal(val).quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)


def _next_code(model_cls, field_name: str, prefix: str) -> str:
    codes = model_cls.objects.select_for_update().filter(
        **{f"{field_name}__startswith": prefix}
    ).values_list(field_name, flat=True)
    max_seq = 0
    for code in codes:
        match = re.search(r"(\d+)$", code or "")
        if match:
            max_seq = max(max_seq, int(match.group(1)))
    return f"{prefix}{max_seq + 1:04d}"


def _revoke_active_certificates(member: Member, reason: str) -> None:
    MemberCertificate.objects.filter(
        member=member,
        status__in=[
            CertificateStatus.PENDING_SIGNATURES,
            CertificateStatus.PARTIALLY_SIGNED,
            CertificateStatus.ISSUED,
        ],
    ).update(status=CertificateStatus.REVOKED, notes=reason)


def _get_member_obligations_breakdown(member: Member, as_of_date: date) -> dict:
    """Compute all outstanding obligations owed by a member to the group."""
    loan_summary = get_member_loan_summary(member)
    fines_summary = get_member_fines_summary(member)
    contrib_summary = get_member_contributions_summary(member, as_of_date=as_of_date)
    welfare_summary = get_member_welfare_summary(member)

    outstanding_loans = _q(loan_summary["total_outstanding"])
    unpaid_fines = _q(fines_summary["total_unpaid"])
    share_penalty_arrears = _q(contrib_summary["penalty_arrears"])
    welfare_advances = _q(welfare_summary["outstanding_refund"])
    total = _q(outstanding_loans + unpaid_fines + share_penalty_arrears + welfare_advances)
    return {
        "outstanding_loans": outstanding_loans,
        "unpaid_fines": unpaid_fines,
        "share_penalty_arrears": share_penalty_arrears,
        "welfare_advances_outstanding": welfare_advances,
        "total_obligations": total,
    }


# =============================================================================
# 1. Constitutional Exit Refund Calculator
# =============================================================================


def calculate_member_exit_refund(
    member: Member,
    exit_type: str,
    as_of_date: date | None = None,
) -> dict:
    """
    Calculate the exact constitutional exit refund for `member` under `exit_type`:
    - Resignation / Expulsion / Auto-Triggers: 10% deduction from total shares
      (`EXIT_SHARE_DEDUCTION_PCT`), less all obligations.
    - Death: 100% of shares (`DEATH_SHARE_REFUND_PCT`, 0% deduction) less all
      obligations, payable to Next of Kin / Trustee; investment shares vest in Next of Kin.
    """
    today = as_of_date or timezone.localdate()
    gross_shares = _q(max(ZERO, get_member_total_shares(member, as_of_date=today)))

    if exit_type == ExitType.DEATH:
        death_refund_pct = _q(get_decimal_setting(ConstitutionKey.DEATH_SHARE_REFUND_PCT))
        deduction_pct = _q(max(ZERO, Decimal("100.00") - death_refund_pct))
    else:
        deduction_pct = _q(get_decimal_setting(ConstitutionKey.EXIT_SHARE_DEDUCTION_PCT))

    deduction_amount = _q((gross_shares * deduction_pct) / Decimal("100"))
    obligations = _get_member_obligations_breakdown(member, today)
    net_raw = gross_shares - deduction_amount - obligations["total_obligations"]
    net_refund = _q(max(ZERO, net_raw))
    deficit = _q(max(ZERO, -net_raw))

    inv_summary = get_member_investments_summary(member)
    return {
        "member": member,
        "exit_type": exit_type,
        "as_of_date": today,
        "gross_shares": gross_shares,
        "exit_deduction_pct": deduction_pct,
        "exit_deduction_amount": deduction_amount,
        **obligations,
        "net_refund_payable": net_refund,
        "member_deficit_owed": deficit,
        "investment_holdings": inv_summary["holdings"],
        "total_invested": inv_summary["total_invested"],
        "investments_disposition": (
            "Vest 100% to Nominated Next of Kin / Trustee"
            if exit_type == ExitType.DEATH
            else "Separate Investment Project Holding (retained or bought out separately)"
        ),
    }


def _apply_refund_snapshot(exit_record: MembershipExit, calc: dict) -> None:
    exit_record.gross_shares = calc["gross_shares"]
    exit_record.exit_deduction_pct = calc["exit_deduction_pct"]
    exit_record.exit_deduction_amount = calc["exit_deduction_amount"]
    exit_record.outstanding_loans = calc["outstanding_loans"]
    exit_record.unpaid_fines = calc["unpaid_fines"]
    exit_record.share_penalty_arrears = calc["share_penalty_arrears"]
    exit_record.welfare_advances_outstanding = calc["welfare_advances_outstanding"]
    exit_record.total_obligations = calc["total_obligations"]
    exit_record.net_refund_payable = calc["net_refund_payable"]
    exit_record.member_deficit_owed = calc["member_deficit_owed"]


# =============================================================================
# 2. Resignation (3-Month Written Notice via Secretary)
# =============================================================================


@transaction.atomic
def submit_resignation_notice(
    *,
    member: Member,
    notice_date: date,
    submitted_by,
    resignation_letter=None,
    reason_notes: str = "",
) -> MembershipExit:
    """
    Submit a written resignation notice to the Secretary.

    Computes `effective_date = add_months(notice_date, RESIGNATION_NOTICE_MONTHS)` (3 months).
    If filed directly by the Secretary, acknowledges receipt immediately; otherwise notifies
    the Secretary to formally receive/acknowledge the letter.
    """
    is_secretary = getattr(submitted_by, "role", None) == UserRole.SECRETARY
    is_own_member = member.user_id is not None and member.user_id == submitted_by.id
    if not (is_secretary or is_own_member):
        raise PermissionDenied(
            "Resignation notices must be submitted by the member themselves or recorded by the Secretary."
        )
    if member.status not in {MemberStatus.ACTIVE, MemberStatus.SUSPENDED}:
        raise ValidationError(
            f"Cannot submit resignation for member with status '{member.get_status_display()}'."
        )
    if MembershipExit.objects.filter(
        member=member,
        status__in=[
            ExitStatus.NOTICE_PENDING,
            ExitStatus.APPROVED_FOR_SETTLEMENT,
        ],
    ).exists():
        raise ValidationError(f"Member {member.full_name} already has an open membership exit record.")

    notice_months = get_int_setting(ConstitutionKey.RESIGNATION_NOTICE_MONTHS)
    eff_date = add_months(notice_date, notice_months)
    exit_code = _next_code(MembershipExit, "exit_code", f"G10-EXT-{notice_date.year}-")
    calc = calculate_member_exit_refund(member, ExitType.RESIGNATION, as_of_date=notice_date)

    exit_rec = MembershipExit(
        exit_code=exit_code,
        member=member,
        exit_type=ExitType.RESIGNATION,
        status=ExitStatus.NOTICE_PENDING,
        notice_date=notice_date,
        required_notice_months=notice_months,
        effective_date=eff_date,
        resignation_letter=resignation_letter,
        reason_notes=(reason_notes or "").strip(),
        initiated_by=submitted_by,
        payee_name=member.full_name,
    )
    if is_secretary:
        exit_rec.received_by_secretary = submitted_by
        exit_rec.secretary_acknowledged_at = timezone.now()
    _apply_refund_snapshot(exit_rec, calc)
    exit_rec.save()

    officers = User.objects.filter(
        role__in=[UserRole.SECRETARY, UserRole.CHAIRPERSON],
        is_active=True,
    )
    notify_users(
        recipients=officers,
        category=NotificationCategory.GOVERNANCE,
        title=f"Resignation Notice Filed: {exit_code}",
        message=(
            f"{member.full_name} ({member.member_number}) submitted resignation notice dated "
            f"{notice_date.strftime('%d %b %Y')}. {notice_months}-month notice ends "
            f"{eff_date.strftime('%d %b %Y')}."
        ),
        link_url=exit_rec.get_absolute_url(),
    )
    return exit_rec


@transaction.atomic
def acknowledge_resignation_notice(
    *,
    exit_record: MembershipExit,
    secretary_user,
) -> MembershipExit:
    """Strictly Secretary-only acknowledgement of a member's written resignation letter."""
    if getattr(secretary_user, "role", None) != UserRole.SECRETARY:
        raise PermissionDenied("Only the Secretary may formally receive and acknowledge resignation letters.")
    locked = MembershipExit.objects.select_for_update().get(pk=exit_record.pk)
    if locked.exit_type != ExitType.RESIGNATION or locked.status != ExitStatus.NOTICE_PENDING:
        raise ValidationError("Only pending resignation notices can be acknowledged.")
    locked.received_by_secretary = secretary_user
    locked.secretary_acknowledged_at = timezone.now()
    locked.save(update_fields=["received_by_secretary", "secretary_acknowledged_at", "updated_at"])
    exit_record.refresh_from_db()
    return exit_record


@transaction.atomic
def finalize_resignation_exit(
    *,
    exit_record: MembershipExit,
    finalized_by,
    as_of_date: date | None = None,
) -> MembershipExit:
    """
    Finalize a resignation once the Secretary has acknowledged the letter AND the
    constitutional 3-month notice period has elapsed (`as_of_date >= effective_date`).
    """
    if not can_enact_governance_votes(finalized_by):
        raise PermissionDenied("Only the Chairperson or Secretary may finalize a resignation exit.")

    locked = MembershipExit.objects.select_for_update().select_related("member").get(pk=exit_record.pk)
    if locked.exit_type != ExitType.RESIGNATION or locked.status != ExitStatus.NOTICE_PENDING:
        raise ValidationError("Only NOTICE_PENDING resignations can be finalized.")
    if locked.received_by_secretary_id is None:
        raise ValidationError(
            "The Secretary must formally receive and acknowledge the written resignation letter first."
        )

    today = as_of_date or timezone.localdate()
    if locked.effective_date and today < locked.effective_date:
        days_left = (locked.effective_date - today).days
        raise ValidationError(
            f"Constitutional {locked.required_notice_months}-month notice period has not elapsed yet. "
            f"Effective date is {locked.effective_date.strftime('%d %b %Y')} ({days_left} day(s) remaining)."
        )

    calc = calculate_member_exit_refund(locked.member, ExitType.RESIGNATION, as_of_date=today)
    _apply_refund_snapshot(locked, calc)
    locked.status = ExitStatus.APPROVED_FOR_SETTLEMENT
    locked.confirmed_by = finalized_by
    locked.confirmed_at = timezone.now()
    locked.payee_name = locked.member.full_name
    locked.save()

    member = locked.member
    member.status = MemberStatus.RESIGNED
    member.updated_by = finalized_by
    member.save(update_fields=["status", "updated_by", "updated_at"])
    _revoke_active_certificates(member, f"Revoked upon resignation ({locked.exit_code}).")

    treasurers = User.objects.filter(role=UserRole.TREASURER, is_active=True)
    notify_users(
        recipients=treasurers,
        category=NotificationCategory.CONTRIBUTION,
        title=f"Resignation Refund Ready for Settlement: {locked.exit_code}",
        message=(
            f"{member.full_name}'s resignation is finalized. Gross shares Ksh {locked.gross_shares:,.2f}, "
            f"{locked.exit_deduction_pct:.2f}% deduction Ksh {locked.exit_deduction_amount:,.2f}, "
            f"obligations Ksh {locked.total_obligations:,.2f} -> Net refund: Ksh {locked.net_refund_payable:,.2f}."
        ),
        link_url=locked.get_absolute_url(),
    )

    exit_record.refresh_from_db()
    return exit_record


# =============================================================================
# 3. Expulsion Exit (Requires Verified 2/3 Majority Vote Record)
# =============================================================================


@transaction.atomic
def record_expulsion_exit(
    *,
    member: Member,
    recorded_by,
    expulsion_recommendation: ExpulsionRecommendation | None = None,
    meeting_reference: str = "",
    vote_date: date | None = None,
    total_eligible_members: int | None = None,
    votes_in_favor: int | None = None,
    votes_against: int = 0,
    votes_abstained: int = 0,
    reason_notes: str = "",
) -> MembershipExit:
    """
    Create and confirm an Expulsion Exit backed strictly by a verified 2/3 majority vote.

    Accepts either an already-PASSED/ENACTED `finance.ExpulsionRecommendation` OR a direct
    general-meeting 2/3 vote record. Applies the 10% exit share deduction (`EXIT_SHARE_DEDUCTION_PCT`).
    """
    if not can_enact_governance_votes(recorded_by):
        raise PermissionDenied("Only the Chairperson or Secretary may enact an expulsion exit.")

    if expulsion_recommendation is not None:
        if expulsion_recommendation.member_id != member.pk:
            raise ValidationError("Linked expulsion recommendation belongs to a different member.")
        if expulsion_recommendation.status not in {ExpulsionStatus.PASSED, ExpulsionStatus.ENACTED}:
            raise ValidationError("Linked expulsion recommendation has not passed a 2/3 vote.")
        meeting_reference = expulsion_recommendation.meeting_reference
        vote_date = expulsion_recommendation.vote_date or timezone.localdate()
        total_eligible_members = expulsion_recommendation.total_eligible_members
        votes_in_favor = expulsion_recommendation.votes_for_expulsion
        votes_against = expulsion_recommendation.votes_against
        votes_abstained = expulsion_recommendation.votes_abstained

    if not (meeting_reference or "").strip():
        raise ValidationError({"meeting_reference": "General meeting reference is required for expulsion."})
    if not total_eligible_members or total_eligible_members <= 0 or votes_in_favor is None:
        raise ValidationError("A complete 2/3 majority vote record is required for expulsion.")
    if votes_in_favor + (votes_against or 0) + (votes_abstained or 0) > total_eligible_members:
        raise ValidationError("Total votes cast cannot exceed total eligible members.")
    if not check_two_thirds_majority(votes_in_favor, total_eligible_members):
        raise ValidationError(
            f"Constitutional 2/3 majority NOT met ({votes_in_favor}/{total_eligible_members}). "
            f"Expulsion cannot be enacted."
        )

    v_date = vote_date or timezone.localdate()
    exit_code = _next_code(MembershipExit, "exit_code", f"G10-EXT-{v_date.year}-")
    calc = calculate_member_exit_refund(member, ExitType.EXPULSION, as_of_date=v_date)

    exit_rec = MembershipExit(
        exit_code=exit_code,
        member=member,
        exit_type=ExitType.EXPULSION,
        status=ExitStatus.APPROVED_FOR_SETTLEMENT,
        effective_date=v_date,
        expulsion_recommendation=expulsion_recommendation,
        meeting_reference=meeting_reference.strip(),
        vote_date=v_date,
        total_eligible_members=total_eligible_members,
        votes_in_favor=votes_in_favor,
        votes_against=votes_against or 0,
        votes_abstained=votes_abstained or 0,
        reason_notes=(reason_notes or "").strip(),
        initiated_by=recorded_by,
        confirmed_by=recorded_by,
        confirmed_at=timezone.now(),
        payee_name=member.full_name,
    )
    _apply_refund_snapshot(exit_rec, calc)
    exit_rec.save()

    member.status = MemberStatus.EXPELLED
    member.updated_by = recorded_by
    member.save(update_fields=["status", "updated_by", "updated_at"])
    _revoke_active_certificates(member, f"Revoked upon expulsion ({exit_code}).")

    if expulsion_recommendation is not None and expulsion_recommendation.status == ExpulsionStatus.PASSED:
        expulsion_recommendation.status = ExpulsionStatus.ENACTED
        expulsion_recommendation.enacted_by = recorded_by
        expulsion_recommendation.enacted_at = timezone.now()
        expulsion_recommendation.save(update_fields=["status", "enacted_by", "enacted_at", "updated_at"])

    return exit_rec


# =============================================================================
# 4. Automatic Triggers (3 Months Unpaid Shares & 3 Consecutive Missed Meetings)
# =============================================================================


@transaction.atomic
def record_regular_meeting_roll_call(
    *,
    member: Member,
    meeting_date: date,
    meeting_reference: str,
    status: str,
    recorded_by,
    notes: str = "",
) -> RegularMeetingRollCall:
    """Record a member's attendance for a regular first-Sunday monthly meeting."""
    if not can_manage_discipline(recorded_by):
        raise PermissionDenied(
            "Only the Chief Whip, Chairperson, or Secretary may record regular meeting roll calls."
        )
    entry, _ = RegularMeetingRollCall.objects.update_or_create(
        member=member,
        meeting_date=meeting_date,
        defaults={
            "meeting_reference": (meeting_reference or "").strip() or f"Regular Meeting — {meeting_date}",
            "status": status,
            "recorded_by": recorded_by,
            "notes": (notes or "").strip(),
        },
    )
    return entry


def get_member_consecutive_absences(member: Member, as_of_date: date | None = None) -> tuple[int, list[date]]:
    """Return `(streak_count, missed_dates)` of trailing consecutive missed regular meetings."""
    qs = RegularMeetingRollCall.objects.filter(member=member)
    if as_of_date is not None:
        qs = qs.filter(meeting_date__lte=as_of_date)
    streak_dates: list[date] = []
    for entry in qs.order_by("-meeting_date"):
        if entry.is_absent:
            streak_dates.append(entry.meeting_date)
        else:
            break
    streak_dates.reverse()
    return len(streak_dates), streak_dates


@transaction.atomic
def scan_automatic_exit_triggers(
    *,
    as_of_date: date | None = None,
    actor=None,
) -> dict[str, int]:
    """
    Scan all active/suspended members for the two constitutional automatic loss-of-membership triggers:
    1. Non-payment of minimum monthly shares for >= 3 months without valid reason
       (`SHARE_DEFAULT_EXPULSION_MONTHS`).
    2. Absence from >= 3 consecutive regular meetings (`CONSECUTIVE_ABSENCE_EXPULSION_COUNT`).

    Creates `MembershipExit(status=TRIGGERED_REVIEW)` dossiers for Chairperson/Secretary action.
    """
    today = as_of_date or timezone.localdate()
    share_months_limit = get_int_setting(ConstitutionKey.SHARE_DEFAULT_EXPULSION_MONTHS)
    absence_limit = get_int_setting(ConstitutionKey.CONSECUTIVE_ABSENCE_EXPULSION_COUNT)

    # Refresh monthly share default flags first
    process_month_end_defaults(as_of_date=today, recorded_by=actor)

    triggered_share_default = 0
    triggered_absences = 0

    officers = User.objects.filter(
        role__in=[UserRole.CHAIRPERSON, UserRole.SECRETARY], is_active=True
    )

    # Trigger A: >= 3 months unpaid monthly shares without valid reason
    active_flags = MembershipDefaultFlag.objects.filter(
        is_active=True,
        missed_months_count__gte=share_months_limit,
        member__status__in=[MemberStatus.ACTIVE, MemberStatus.SUSPENDED],
    ).select_related("member")

    for flag in active_flags:
        exists = MembershipExit.objects.filter(
            member=flag.member,
            exit_type=ExitType.AUTO_SHARE_DEFAULT,
            status__in=[ExitStatus.TRIGGERED_REVIEW, ExitStatus.APPROVED_FOR_SETTLEMENT],
        ).exists()
        if exists:
            continue
        exit_code = _next_code(MembershipExit, "exit_code", f"G10-EXT-{today.year}-")
        calc = calculate_member_exit_refund(flag.member, ExitType.AUTO_SHARE_DEFAULT, as_of_date=today)
        rec = MembershipExit(
            exit_code=exit_code,
            member=flag.member,
            exit_type=ExitType.AUTO_SHARE_DEFAULT,
            status=ExitStatus.TRIGGERED_REVIEW,
            effective_date=today,
            default_flag=flag,
            trigger_summary=(
                f"Automatic constitutional trigger: missed {flag.missed_months_count} monthly share "
                f"contribution(s) without valid reason ({flag.missed_periods}); limit is {share_months_limit} months."
            ),
            initiated_by=actor,
            payee_name=flag.member.full_name,
        )
        _apply_refund_snapshot(rec, calc)
        rec.save()
        triggered_share_default += 1
        notify_users(
            recipients=officers,
            category=NotificationCategory.GOVERNANCE,
            title=f"Auto-Exit Trigger (3m Unpaid Shares): {flag.member.member_number}",
            message=rec.trigger_summary,
            link_url=rec.get_absolute_url(),
        )

    # Trigger B: >= 3 consecutive missed regular meetings
    live_members = Member.objects.filter(status__in=[MemberStatus.ACTIVE, MemberStatus.SUSPENDED])
    for member in live_members:
        streak, missed_dates = get_member_consecutive_absences(member, as_of_date=today)
        if streak < absence_limit:
            continue
        exists = MembershipExit.objects.filter(
            member=member,
            exit_type=ExitType.AUTO_MEETING_ABSENCE,
            status__in=[ExitStatus.TRIGGERED_REVIEW, ExitStatus.APPROVED_FOR_SETTLEMENT],
        ).exists()
        if exists:
            continue
        exit_code = _next_code(MembershipExit, "exit_code", f"G10-EXT-{today.year}-")
        calc = calculate_member_exit_refund(member, ExitType.AUTO_MEETING_ABSENCE, as_of_date=today)
        dates_csv = ", ".join(d.strftime("%d %b %Y") for d in missed_dates)
        rec = MembershipExit(
            exit_code=exit_code,
            member=member,
            exit_type=ExitType.AUTO_MEETING_ABSENCE,
            status=ExitStatus.TRIGGERED_REVIEW,
            effective_date=today,
            trigger_summary=(
                f"Automatic constitutional trigger: absent from {streak} consecutive regular "
                f"meetings ({dates_csv}); constitutional limit is {absence_limit}."
            ),
            initiated_by=actor,
            payee_name=member.full_name,
        )
        _apply_refund_snapshot(rec, calc)
        rec.save()
        triggered_absences += 1
        notify_users(
            recipients=officers,
            category=NotificationCategory.GOVERNANCE,
            title=f"Auto-Exit Trigger (3 Missed Meetings): {member.member_number}",
            message=rec.trigger_summary,
            link_url=rec.get_absolute_url(),
        )

    return {
        "triggered_share_default": triggered_share_default,
        "triggered_absences": triggered_absences,
    }


@transaction.atomic
def confirm_automatic_exit(
    *,
    exit_record: MembershipExit,
    confirmed_by,
    as_of_date: date | None = None,
) -> MembershipExit:
    """Confirm an auto-triggered loss of membership (applies 10% exit share deduction)."""
    if not can_enact_governance_votes(confirmed_by):
        raise PermissionDenied("Only the Chairperson or Secretary may confirm automatic exits.")
    locked = MembershipExit.objects.select_for_update().select_related("member").get(pk=exit_record.pk)
    if locked.status != ExitStatus.TRIGGERED_REVIEW:
        raise ValidationError("Only TRIGGERED_REVIEW automatic exit records can be confirmed.")

    today = as_of_date or timezone.localdate()
    calc = calculate_member_exit_refund(locked.member, locked.exit_type, as_of_date=today)
    _apply_refund_snapshot(locked, calc)
    locked.status = ExitStatus.APPROVED_FOR_SETTLEMENT
    locked.effective_date = today
    locked.confirmed_by = confirmed_by
    locked.confirmed_at = timezone.now()
    locked.save()

    member = locked.member
    member.status = MemberStatus.EXPELLED
    member.updated_by = confirmed_by
    member.save(update_fields=["status", "updated_by", "updated_at"])
    _revoke_active_certificates(member, f"Revoked upon automatic loss of membership ({locked.exit_code}).")

    exit_record.refresh_from_db()
    return exit_record


@transaction.atomic
def dismiss_exit_record(*, exit_record: MembershipExit, dismissed_by, reason: str = "") -> MembershipExit:
    """Withdraw a pending resignation or dismiss an auto-triggered exit with valid reason."""
    if not can_enact_governance_votes(dismissed_by):
        raise PermissionDenied("Only the Chairperson or Secretary may dismiss or withdraw exits.")
    locked = MembershipExit.objects.select_for_update().get(pk=exit_record.pk)
    if locked.status not in {ExitStatus.NOTICE_PENDING, ExitStatus.TRIGGERED_REVIEW}:
        raise ValidationError("Only pending notices or triggered reviews can be withdrawn/dismissed.")
    locked.status = ExitStatus.WITHDRAWN
    if reason:
        locked.reason_notes = f"{locked.reason_notes}\nDismissed/Withdrawn: {reason.strip()}".strip()
    locked.save(update_fields=["status", "reason_notes", "updated_at"])
    exit_record.refresh_from_db()
    return exit_record


# =============================================================================
# 5. Death Exit (100% Less Obligations + Next-of-Kin Investment Share Vesting)
# =============================================================================


@transaction.atomic
def record_death_exit(
    *,
    member: Member,
    death_date: date,
    recorded_by,
    death_certificate_ref: str = "",
    notes: str = "",
) -> MembershipExit:
    """
    Record a member's passing:
    - Marks member `DECEASED` and revokes active certificates.
    - Calculates 100% of shares (`0%` deduction) less all obligations payable to Next of Kin/Trustee.
    - If recorded by the Secretary (`can_vest_investment_shares`), automatically vests all
      unvested investment project holdings to the deceased member's confidential Next of Kin!
    """
    if not can_enact_governance_votes(recorded_by):
        raise PermissionDenied("Only the Chairperson or Secretary may record a member's death exit.")

    member.status = MemberStatus.DECEASED
    member.updated_by = recorded_by
    member.save(update_fields=["status", "updated_by", "updated_at"])
    _revoke_active_certificates(member, f"Closed upon death of member ({death_date}).")

    exit_code = _next_code(MembershipExit, "exit_code", f"G10-EXT-{death_date.year}-")
    calc = calculate_member_exit_refund(member, ExitType.DEATH, as_of_date=death_date)

    exit_rec = MembershipExit(
        exit_code=exit_code,
        member=member,
        exit_type=ExitType.DEATH,
        status=ExitStatus.APPROVED_FOR_SETTLEMENT,
        effective_date=death_date,
        death_date=death_date,
        death_certificate_ref=(death_certificate_ref or "").strip(),
        reason_notes=(notes or "").strip(),
        initiated_by=recorded_by,
        confirmed_by=recorded_by,
        confirmed_at=timezone.now(),
    )
    _apply_refund_snapshot(exit_rec, calc)

    # Secretary has confidential Next of Kin access: populate payee & vest investment shares immediately
    if can_vest_investment_shares(recorded_by):
        nominees = list(NextOfKin.objects.filter(member=member).order_by("-is_trustee", "-is_primary"))
        if nominees:
            exit_rec.payee_name = ", ".join(
                f"{n.full_name} ({'Trustee' if n.is_trustee else n.get_relationship_display()})"
                for n in nominees
            )
            unvested_holdings = list(
                ProjectMemberHolding.objects.filter(
                    member=member, is_vested_to_nok=False, amount_contributed__gt=ZERO
                )
            )
            vested_total = ZERO
            for holding in unvested_holdings:
                vest_deceased_member_project_shares(
                    holding=holding,
                    vested_by=recorded_by,
                    vested_date=death_date,
                    death_certificate_ref=death_certificate_ref,
                    notes=f"Auto-vested during death exit {exit_code}.",
                )
                vested_total = _q(vested_total + holding.amount_contributed)
            if unvested_holdings or ProjectMemberHolding.objects.filter(member=member, is_vested_to_nok=True).exists():
                exit_rec.investment_shares_vested = True
                exit_rec.vested_investments_total = _q(
                    sum(
                        (
                            h.amount_contributed
                            for h in ProjectMemberHolding.objects.filter(member=member, is_vested_to_nok=True)
                        ),
                        ZERO,
                    )
                )
    else:
        exit_rec.payee_name = f"Next of Kin / Trustee of late {member.full_name} (Pending Secretary Confirmation)"

    exit_rec.save()

    if not can_vest_investment_shares(recorded_by):
        secretaries = User.objects.filter(role=UserRole.SECRETARY, is_active=True)
        notify_users(
            recipients=secretaries,
            category=NotificationCategory.GOVERNANCE,
            title=f"Action Required: Confirm Next of Kin & Vest Shares ({exit_code})",
            message=(
                f"Death exit recorded for late {member.full_name}. Please confirm confidential "
                f"Next of Kin payee and vest any investment project shares."
            ),
            link_url=exit_rec.get_absolute_url(),
        )
    return exit_rec


@transaction.atomic
def vest_death_exit_investments(*, exit_record: MembershipExit, secretary_user) -> MembershipExit:
    """Strictly Secretary-only action to confirm confidential Next of Kin payee & vest all investment shares."""
    if not can_vest_investment_shares(secretary_user):
        raise PermissionDenied(
            "Confidential Next of Kin rule: ONLY the Secretary may confirm Next of Kin and vest shares."
        )
    locked = MembershipExit.objects.select_for_update().select_related("member").get(pk=exit_record.pk)
    if locked.exit_type != ExitType.DEATH:
        raise ValidationError("Investment share vesting applies only to DEATH exits.")

    member = locked.member
    nominees = list(NextOfKin.objects.filter(member=member).order_by("-is_trustee", "-is_primary"))
    if not nominees:
        raise ValidationError(f"No confidential Next of Kin record exists for {member.full_name}.")

    locked.payee_name = ", ".join(
        f"{n.full_name} ({'Trustee' if n.is_trustee else n.get_relationship_display()})"
        for n in nominees
    )
    unvested = list(
        ProjectMemberHolding.objects.filter(
            member=member, is_vested_to_nok=False, amount_contributed__gt=ZERO
        )
    )
    for holding in unvested:
        vest_deceased_member_project_shares(
            holding=holding,
            vested_by=secretary_user,
            vested_date=locked.death_date or timezone.localdate(),
            death_certificate_ref=locked.death_certificate_ref,
            notes=f"Vested via death exit {locked.exit_code}.",
        )
    vested_sum = sum(
        (
            h.amount_contributed
            for h in ProjectMemberHolding.objects.filter(member=member, is_vested_to_nok=True)
        ),
        ZERO,
    )
    locked.investment_shares_vested = True
    locked.vested_investments_total = _q(vested_sum)
    locked.save(
        update_fields=["payee_name", "investment_shares_vested", "vested_investments_total", "updated_at"]
    )
    exit_record.refresh_from_db()
    return exit_record


# =============================================================================
# 6. Treasurer Exit Refund Settlement
# =============================================================================


@transaction.atomic
def settle_membership_exit(
    *,
    exit_record: MembershipExit,
    settled_by,
    settled_date: date | None = None,
    payee_name: str = "",
    payout_method: str = PaymentMethod.EFT,
    payout_reference: str = "",
) -> MembershipExit:
    """
    Execute final share refund settlement for a confirmed membership exit (STRICTLY Treasurer ONLY).

    Posts a negative `SHARE_ADJUSTMENT` closing out the member's share capital to Ksh 0.00
    and an `EXIT_SHARE_REFUND` ledger entry for the net cash paid to the member / Next of Kin.
    """
    if not can_record_money(settled_by):
        raise PermissionDenied("Only the Treasurer is permitted to settle membership exit refunds.")

    locked = MembershipExit.objects.select_for_update().select_related("member").get(pk=exit_record.pk)
    if locked.status != ExitStatus.APPROVED_FOR_SETTLEMENT:
        raise ValidationError("Only APPROVED_FOR_SETTLEMENT exit records can be settled.")

    tx_date = settled_date or timezone.localdate()
    final_payee = (payee_name or "").strip() or locked.payee_name or locked.member.full_name
    if locked.exit_type == ExitType.DEATH and not final_payee:
        raise ValidationError({"payee_name": "Next of Kin or Trustee recipient name is required for death payouts."})

    # Recompute exact balances as of settlement date
    calc = calculate_member_exit_refund(locked.member, locked.exit_type, as_of_date=tx_date)
    _apply_refund_snapshot(locked, calc)

    share_closure_entry = None
    if locked.gross_shares > ZERO:
        share_closure_entry = MemberLedgerEntry.objects.create(
            member=locked.member,
            entry_type=LedgerEntryType.SHARE_ADJUSTMENT,
            amount=-locked.gross_shares,
            transaction_date=tx_date,
            recorded_by=settled_by,
            reference_code=locked.exit_code,
            description=(
                f"Share Account Closure ({locked.exit_code} — {locked.get_exit_type_display()}): "
                f"Gross Ksh {locked.gross_shares:,.2f}, Ded. Ksh {locked.exit_deduction_amount:,.2f}, "
                f"Obligations Ksh {locked.total_obligations:,.2f}"
            ),
        )

    refund_entry = None
    if locked.net_refund_payable > ZERO:
        refund_entry = MemberLedgerEntry.objects.create(
            member=locked.member,
            entry_type=LedgerEntryType.EXIT_SHARE_REFUND,
            amount=locked.net_refund_payable,
            transaction_date=tx_date,
            recorded_by=settled_by,
            reference_code=locked.exit_code,
            description=(
                f"Exit Share Refund Paid ({locked.exit_code}) to {final_payee} "
                f"[{PaymentMethod(payout_method).label}]"
            ),
        )

    locked.status = ExitStatus.SETTLED
    locked.settled_by = settled_by
    locked.settled_date = tx_date
    locked.settled_at = timezone.now()
    locked.payee_name = final_payee
    locked.payout_method = payout_method
    locked.payout_reference = (payout_reference or "").strip()
    locked.share_closure_ledger_entry = share_closure_entry
    locked.refund_ledger_entry = refund_entry
    locked.save()

    exit_record.refresh_from_db()
    return exit_record


# =============================================================================
# 7. Group Dissolution Calculator & AGM 2/3 + Registrar Workflow
# =============================================================================


def _proportional_split(total_pool: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Penny-exact proportional allocation of `total_pool` across non-negative `weights`."""
    total_pool = _q(total_pool)
    weight_sum = sum(weights, ZERO)
    if total_pool <= ZERO or weight_sum <= ZERO:
        return [ZERO] * len(weights)

    parts = [_q((total_pool * w) / weight_sum) if w > ZERO else ZERO for w in weights]
    diff = _q(total_pool - sum(parts, ZERO))
    if diff != ZERO:
        largest_idx = max(range(len(weights)), key=lambda i: weights[i])
        parts[largest_idx] = _q(parts[largest_idx] + diff)
    return parts


def calculate_dissolution_preview(
    *,
    as_of_date: date | None = None,
    distributable_share_pool: Decimal | None = None,
    project_pool_overrides: dict[int, Decimal] | None = None,
) -> dict:
    """
    Calculate proportional refunds of ALL group shares and investment project holdings
    on group dissolution without mutating database state.

    - Shares refunded in exact proportion to each member's cumulative share balance.
    - Investments refunded in exact proportion to each member's holding per project
      (routing deceased vested holdings to their vested Next of Kin / Trustee).
    - Member obligations deducted from gross dissolution refund.
    """
    today = as_of_date or timezone.localdate()
    overrides = project_pool_overrides or {}

    all_members = list(Member.objects.all().order_by("member_number"))
    member_shares_map: dict[int, Decimal] = {}
    for m in all_members:
        sh = _q(max(ZERO, get_member_total_shares(m, as_of_date=today)))
        if sh > ZERO:
            member_shares_map[m.pk] = sh

    total_shares_basis = _q(sum(member_shares_map.values(), ZERO))
    share_pool = (
        _q(distributable_share_pool)
        if distributable_share_pool is not None
        else total_shares_basis
    )

    # Active investment projects with contributions
    projects = list(
        InvestmentProject.objects.exclude(status=InvestmentProjectStatus.CANCELLED)
        .prefetch_related("holdings__member", "holdings__vestings")
        .order_by("project_code")
    )
    project_pools_info: list[dict] = []
    member_inv_basis: dict[int, Decimal] = {}
    member_inv_refund: dict[int, Decimal] = {}
    vested_labels: dict[int, str] = {}

    total_inv_basis = ZERO
    total_inv_pool = ZERO

    for project in projects:
        holdings = [h for h in project.holdings.all() if h.amount_contributed > ZERO]
        if not holdings:
            continue
        proj_basis = _q(sum((h.amount_contributed for h in holdings), ZERO))
        proj_pool = _q(overrides[project.pk]) if project.pk in overrides else proj_basis
        weights = [h.amount_contributed for h in holdings]
        refunds = _proportional_split(proj_pool, weights)

        project_pools_info.append(
            {
                "project": project,
                "total_contributed_basis": proj_basis,
                "distributable_amount": proj_pool,
            }
        )
        total_inv_basis = _q(total_inv_basis + proj_basis)
        total_inv_pool = _q(total_inv_pool + proj_pool)

        for h, p_ref in zip(holdings, refunds):
            member_inv_basis[h.member_id] = _q(member_inv_basis.get(h.member_id, ZERO) + h.amount_contributed)
            member_inv_refund[h.member_id] = _q(member_inv_refund.get(h.member_id, ZERO) + p_ref)
            if h.is_vested_to_nok:
                v_names = ", ".join(v.beneficiary_name for v in h.vestings.all())
                if v_names:
                    vested_labels[h.member_id] = f"{v_names} (Next of Kin — {h.member.full_name})"

    # Combine every member who holds shares OR investment equity
    participating_members = [
        m for m in all_members if (m.pk in member_shares_map or m.pk in member_inv_basis)
    ]
    share_weights = [member_shares_map.get(m.pk, ZERO) for m in participating_members]
    share_refunds = _proportional_split(share_pool, share_weights)

    rows: list[dict] = []
    tot_obligations = ZERO
    tot_net = ZERO

    for m, sh_basis, sh_refund in zip(participating_members, share_weights, share_refunds):
        inv_b = member_inv_basis.get(m.pk, ZERO)
        inv_r = member_inv_refund.get(m.pk, ZERO)
        gross_total = _q(sh_refund + inv_r)
        oblig = _get_member_obligations_breakdown(m, today)["total_obligations"]
        net_payout = _q(max(ZERO, gross_total - oblig))
        share_pct = (
            _q4((sh_basis * Decimal("100")) / total_shares_basis)
            if total_shares_basis > ZERO and sh_basis > ZERO
            else ZERO
        )
        recipient = vested_labels.get(m.pk, m.full_name)

        rows.append(
            {
                "member": m,
                "recipient_label": recipient,
                "member_shares_basis": sh_basis,
                "share_proportion_pct": share_pct,
                "proportional_share_refund": sh_refund,
                "member_investments_basis": inv_b,
                "proportional_investment_refund": inv_r,
                "gross_dissolution_refund": gross_total,
                "obligations_deducted": oblig,
                "net_dissolution_payout": net_payout,
            }
        )
        tot_obligations = _q(tot_obligations + oblig)
        tot_net = _q(tot_net + net_payout)

    return {
        "as_of_date": today,
        "total_member_shares_basis": total_shares_basis,
        "distributable_share_pool": share_pool,
        "total_investments_basis": total_inv_basis,
        "distributable_investments_pool": total_inv_pool,
        "total_obligations_deducted": tot_obligations,
        "total_net_payout": tot_net,
        "project_pools": project_pools_info,
        "member_rows": rows,
    }


@transaction.atomic
def create_dissolution_plan(
    *,
    title: str,
    created_by,
    as_of_date: date | None = None,
    distributable_share_pool: Decimal | None = None,
    project_pool_overrides: dict[int, Decimal] | None = None,
    notes: str = "",
) -> DissolutionPlan:
    """Create a DRAFT Dissolution Plan with proportional share & investment refund schedules."""
    if not (can_enact_governance_votes(created_by) or can_record_money(created_by)):
        raise PermissionDenied(
            "Only the Chairperson, Secretary, or Treasurer may prepare a dissolution plan."
        )
    if not (title or "").strip():
        raise ValidationError({"title": "Dissolution plan title is required."})

    preview = calculate_dissolution_preview(
        as_of_date=as_of_date,
        distributable_share_pool=distributable_share_pool,
        project_pool_overrides=project_pool_overrides,
    )
    if not preview["member_rows"]:
        raise ValidationError("No member shares or investments exist to build a dissolution schedule.")

    today = preview["as_of_date"]
    plan_code = _next_code(DissolutionPlan, "plan_code", f"G10-DISS-{today.year}-")
    plan = DissolutionPlan.objects.create(
        plan_code=plan_code,
        title=title.strip(),
        as_of_date=today,
        status=DissolutionStatus.DRAFT,
        total_member_shares_basis=preview["total_member_shares_basis"],
        distributable_share_pool=preview["distributable_share_pool"],
        total_investments_basis=preview["total_investments_basis"],
        distributable_investments_pool=preview["distributable_investments_pool"],
        total_obligations_deducted=preview["total_obligations_deducted"],
        total_net_payout=preview["total_net_payout"],
        created_by=created_by,
        notes=(notes or "").strip(),
    )

    for pp in preview["project_pools"]:
        DissolutionProjectPool.objects.create(
            plan=plan,
            project=pp["project"],
            total_contributed_basis=pp["total_contributed_basis"],
            distributable_amount=pp["distributable_amount"],
        )

    for row in preview["member_rows"]:
        DissolutionMemberPayout.objects.create(
            plan=plan,
            member=row["member"],
            recipient_label=row["recipient_label"],
            member_shares_basis=row["member_shares_basis"],
            share_proportion_pct=row["share_proportion_pct"],
            proportional_share_refund=row["proportional_share_refund"],
            member_investments_basis=row["member_investments_basis"],
            proportional_investment_refund=row["proportional_investment_refund"],
            gross_dissolution_refund=row["gross_dissolution_refund"],
            obligations_deducted=row["obligations_deducted"],
            net_dissolution_payout=row["net_dissolution_payout"],
        )

    return plan


@transaction.atomic
def record_dissolution_agm_vote(
    *,
    plan: DissolutionPlan,
    recorded_by,
    is_agm: bool,
    agm_meeting_reference: str,
    agm_date: date,
    total_eligible_members: int,
    votes_in_favor: int,
    votes_against: int = 0,
    votes_abstained: int = 0,
) -> DissolutionPlan:
    """
    Record the dissolution vote — strictly enforcing BOTH:
    1. Held at an Annual General Meeting (`is_agm == True`), AND
    2. Passed by exact 2/3 majority (`votes_in_favor * 3 >= total_eligible_members * 2`).
    """
    if not can_enact_governance_votes(recorded_by):
        raise PermissionDenied("Only the Chairperson or Secretary may record an AGM dissolution vote.")
    if not is_agm:
        raise ValidationError(
            "Constitutional rule: Group dissolution may ONLY be voted on at an Annual General Meeting (AGM)."
        )
    if not (agm_meeting_reference or "").strip():
        raise ValidationError({"agm_meeting_reference": "AGM meeting reference is required."})
    if total_eligible_members <= 0 or votes_in_favor + votes_against + votes_abstained > total_eligible_members:
        raise ValidationError("Invalid vote counts provided.")
    if not check_two_thirds_majority(votes_in_favor, total_eligible_members):
        raise ValidationError(
            f"Constitutional 2/3 AGM majority NOT met ({votes_in_favor}/{total_eligible_members})."
        )

    locked = DissolutionPlan.objects.select_for_update().get(pk=plan.pk)
    if locked.status != DissolutionStatus.DRAFT:
        raise ValidationError("Only DRAFT dissolution plans can record an AGM vote.")

    locked.is_agm = True
    locked.agm_meeting_reference = agm_meeting_reference.strip()
    locked.agm_date = agm_date
    locked.total_eligible_members = total_eligible_members
    locked.votes_in_favor = votes_in_favor
    locked.votes_against = votes_against
    locked.votes_abstained = votes_abstained
    locked.status = DissolutionStatus.AGM_APPROVED
    locked.save()
    plan.refresh_from_db()
    return plan


@transaction.atomic
def submit_dissolution_to_registrar(
    *,
    plan: DissolutionPlan,
    submitted_by,
    registrar_submission_reference: str,
    registrar_submitted_date: date | None = None,
    registrar_submission_document=None,
) -> DissolutionPlan:
    """Record formal submission of the AGM-passed dissolution resolution to the Registrar of Societies."""
    if not can_enact_governance_votes(submitted_by):
        raise PermissionDenied("Only the Chairperson or Secretary may submit dissolution filings to the Registrar.")
    if not (registrar_submission_reference or "").strip():
        raise ValidationError({"registrar_submission_reference": "Registrar filing reference is required."})

    locked = DissolutionPlan.objects.select_for_update().get(pk=plan.pk)
    if locked.status != DissolutionStatus.AGM_APPROVED or not locked.meets_two_thirds_rule:
        raise ValidationError(
            "Dissolution requires a passed AGM 2/3 majority vote before submission to the Registrar."
        )

    locked.registrar_submission_reference = registrar_submission_reference.strip()
    locked.registrar_submitted_date = registrar_submitted_date or timezone.localdate()
    if registrar_submission_document is not None:
        locked.registrar_submission_document = registrar_submission_document
    locked.status = DissolutionStatus.SUBMITTED_TO_REGISTRAR
    locked.save()
    plan.refresh_from_db()
    return plan


@transaction.atomic
def record_dissolution_registrar_approval(
    *,
    plan: DissolutionPlan,
    recorded_by,
    registrar_reference: str,
    registrar_approval_date: date,
    registrar_approval_document=None,
) -> DissolutionPlan:
    """Record formal Registrar of Societies approval authorizing execution of dissolution refunds."""
    if not can_enact_governance_votes(recorded_by):
        raise PermissionDenied("Only the Chairperson or Secretary may record Registrar approval.")
    if not (registrar_reference or "").strip():
        raise ValidationError({"registrar_reference": "Registrar of Societies reference is required."})

    locked = DissolutionPlan.objects.select_for_update().get(pk=plan.pk)
    if (
        locked.status not in {DissolutionStatus.AGM_APPROVED, DissolutionStatus.SUBMITTED_TO_REGISTRAR}
        or not locked.meets_two_thirds_rule
    ):
        raise ValidationError(
            "Dissolution requires a passed AGM 2/3 vote before Registrar approval can be recorded."
        )

    locked.registrar_approved = True
    locked.registrar_reference = registrar_reference.strip()
    locked.registrar_approval_date = registrar_approval_date
    if registrar_approval_document is not None:
        locked.registrar_approval_document = registrar_approval_document
    locked.status = DissolutionStatus.REGISTRAR_APPROVED
    locked.save()
    plan.refresh_from_db()
    return plan


@transaction.atomic
def cancel_dissolution_plan(
    *,
    plan: DissolutionPlan,
    cancelled_by,
    reason: str,
) -> DissolutionPlan:
    """Cancel an unexecuted dissolution plan (Chairperson or Secretary)."""
    if not can_enact_governance_votes(cancelled_by):
        raise PermissionDenied("Only the Chairperson or Secretary may cancel a dissolution plan.")
    if not (reason or "").strip():
        raise ValidationError({"reason": "Please provide a reason for cancelling the dissolution plan."})

    locked = DissolutionPlan.objects.select_for_update().get(pk=plan.pk)
    if locked.status == DissolutionStatus.EXECUTED:
        raise ValidationError("An executed dissolution plan cannot be cancelled.")
    if locked.status == DissolutionStatus.CANCELLED:
        raise ValidationError("Dissolution plan is already cancelled.")

    locked.status = DissolutionStatus.CANCELLED
    locked.cancellation_reason = reason.strip()
    locked.cancelled_by = cancelled_by
    locked.cancelled_at = timezone.now()
    locked.save()
    plan.refresh_from_db()
    return plan


@transaction.atomic
def execute_dissolution_plan(
    *,
    plan: DissolutionPlan,
    executed_by,
    payout_date: date | None = None,
) -> DissolutionPlan:
    """
    Execute proportional dissolution refunds across all members (STRICTLY Treasurer ONLY).

    Enforces BOTH AGM 2/3 majority AND Registrar of Societies approval!
    Also cleanly concludes any active Office Bearer terms upon group dissolution.
    """
    if not can_record_money(executed_by):
        raise PermissionDenied("Only the Treasurer is permitted to execute dissolution payouts.")

    locked = DissolutionPlan.objects.select_for_update().get(pk=plan.pk)
    if (
        locked.status != DissolutionStatus.REGISTRAR_APPROVED
        or not locked.meets_two_thirds_rule
        or not locked.registrar_approved
    ):
        raise ValidationError(
            "Dissolution payouts cannot be executed until BOTH an AGM 2/3 majority vote AND "
            "Registrar of Societies approval are verified."
        )

    tx_date = payout_date or timezone.localdate()
    for mp in locked.member_payouts.select_for_update().select_related("member"):
        if mp.member_shares_basis > ZERO:
            MemberLedgerEntry.objects.create(
                member=mp.member,
                entry_type=LedgerEntryType.SHARE_ADJUSTMENT,
                amount=-mp.member_shares_basis,
                transaction_date=tx_date,
                recorded_by=executed_by,
                reference_code=locked.plan_code,
                description=f"Group Dissolution Share Closure ({locked.plan_code})",
            )
        entry = None
        if mp.net_dissolution_payout > ZERO:
            entry = MemberLedgerEntry.objects.create(
                member=mp.member,
                entry_type=LedgerEntryType.EXIT_SHARE_REFUND,
                amount=mp.net_dissolution_payout,
                transaction_date=tx_date,
                recorded_by=executed_by,
                reference_code=locked.plan_code,
                description=(
                    f"Dissolution Proportional Refund ({locked.plan_code}) to {mp.recipient_label} "
                    f"(Shares Ksh {mp.proportional_share_refund:,.2f} + Investments Ksh {mp.proportional_investment_refund:,.2f})"
                ),
            )
        mp.is_paid = True
        mp.paid_date = tx_date
        mp.ledger_entry = entry
        mp.save(update_fields=["is_paid", "paid_date", "ledger_entry"])

    # Close any active Office Bearer terms cleanly as DISSOLVED
    from governance.leadership_models import OfficeBearerTerm, TermStatus

    OfficeBearerTerm.objects.filter(status=TermStatus.ACTIVE).update(
        status=TermStatus.DISSOLVED,
        actual_end_date=tx_date,
        end_reason=f"Concluded upon group dissolution ({locked.plan_code}).",
    )

    locked.status = DissolutionStatus.EXECUTED
    locked.executed_by = executed_by
    locked.executed_at = timezone.now()
    locked.save(update_fields=["status", "executed_by", "executed_at", "updated_at"])
    plan.refresh_from_db()
    return plan


# =============================================================================
# 8. Member Certificate Generator (Dual-Signed by Chairperson & Secretary)
# =============================================================================


@transaction.atomic
def create_member_certificate(
    *,
    member: Member,
    initiated_by,
    issue_date: date | None = None,
    notes: str = "",
) -> MemberCertificate:
    """
    Create an official G-10 Member Certificate for an active member.

    Initiator (Chairperson or Secretary) automatically applies their signature;
    the counterpart officer is notified to co-sign before the PDF certificate is issued.
    """
    role = getattr(initiated_by, "role", None)
    if role not in {UserRole.CHAIRPERSON, UserRole.SECRETARY}:
        raise PermissionDenied(
            "Only the Chairperson or Secretary may initiate and sign a Member Certificate."
        )
    if member.status != MemberStatus.ACTIVE:
        raise ValidationError(
            f"Member Certificates can only be issued for Active members "
            f"({member.full_name} is {member.get_status_display()})."
        )

    i_date = issue_date or timezone.localdate()
    cert_no = _next_code(MemberCertificate, "certificate_number", f"G10-CERT-{i_date.year}-")
    shares_snap = _q(max(ZERO, get_member_total_shares(member, as_of_date=i_date)))
    now = timezone.now()

    cert = MemberCertificate(
        certificate_number=cert_no,
        member=member,
        issue_date=i_date,
        shares_snapshot=shares_snap,
        status=CertificateStatus.PARTIALLY_SIGNED,
        notes=(notes or "").strip(),
    )
    if role == UserRole.CHAIRPERSON:
        cert.chairperson_user = initiated_by
        cert.chairperson_name = initiated_by.display_name
        cert.chairperson_signed_at = now
        counterpart_role = UserRole.SECRETARY
    else:
        cert.secretary_user = initiated_by
        cert.secretary_name = initiated_by.display_name
        cert.secretary_signed_at = now
        counterpart_role = UserRole.CHAIRPERSON

    cert.save()

    counterparts = User.objects.filter(role=counterpart_role, is_active=True)
    notify_users(
        recipients=counterparts,
        category=NotificationCategory.GOVERNANCE,
        title=f"Co-Signature Needed: Member Certificate {cert_no}",
        message=(
            f"{initiated_by.display_name} signed Member Certificate {cert_no} for "
            f"{member.full_name} ({member.member_number}). Please co-sign to issue the PDF certificate."
        ),
        link_url=cert.get_absolute_url(),
    )
    return cert


@transaction.atomic
def sign_member_certificate(*, certificate: MemberCertificate, signer) -> MemberCertificate:
    """
    Apply Chairperson or Secretary co-signature to a Member Certificate.

    Once BOTH Chairperson and Secretary have signed, status becomes `ISSUED`
    and the official printable PDF certificate is unlocked.
    """
    role = getattr(signer, "role", None)
    if role not in {UserRole.CHAIRPERSON, UserRole.SECRETARY}:
        raise PermissionDenied(
            "Only the Chairperson or Secretary may sign a G-10 Member Certificate."
        )

    locked = MemberCertificate.objects.select_for_update().select_related("member").get(
        pk=certificate.pk
    )
    if locked.status == CertificateStatus.REVOKED:
        raise ValidationError("Cannot sign a revoked certificate.")

    now = timezone.now()
    if role == UserRole.CHAIRPERSON:
        if locked.is_chairperson_signed:
            raise ValidationError("This certificate has already been signed by the Chairperson.")
        locked.chairperson_user = signer
        locked.chairperson_name = signer.display_name
        locked.chairperson_signed_at = now
    else:
        if locked.is_secretary_signed:
            raise ValidationError("This certificate has already been signed by the Secretary.")
        locked.secretary_user = signer
        locked.secretary_name = signer.display_name
        locked.secretary_signed_at = now

    if locked.is_fully_signed:
        locked.status = CertificateStatus.ISSUED
    else:
        locked.status = CertificateStatus.PARTIALLY_SIGNED
    locked.save()

    if locked.status == CertificateStatus.ISSUED and locked.member.user_id:
        notify_user(
            recipient=locked.member.user,
            category=NotificationCategory.GOVERNANCE,
            title=f"Official Member Certificate Issued: {locked.certificate_number}",
            message=(
                f"Your G-10 Membership Certificate ({locked.certificate_number}) has been signed "
                f"by both Chairperson ({locked.chairperson_name}) and Secretary ({locked.secretary_name}) "
                f"and is ready for PDF download."
            ),
            link_url=locked.get_absolute_url(),
        )

    certificate.refresh_from_db()
    return certificate
