"""
Services for constitutional Fines (Chief Whip raises, Treasurer collects) and
Discipline Tracking (>6-month AGM share deduction, Suspensions, 2/3 Expulsions).

Every fine amount, arrears month threshold, and exit deduction percentage is
read dynamically from `core.ConstitutionSetting` using `Decimal`.
"""

import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Case, Count, DecimalField, F, Q, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import User, UserRole
from accounts.permissions import (
    can_enact_governance_votes,
    can_manage_discipline,
    can_raise_fines,
    can_record_money,
)
from contributions.models import LedgerEntryType, MemberLedgerEntry, PaymentMethod
from contributions.services import add_months, get_member_total_shares
from core.constants import ConstitutionKey
from core.models import NotificationCategory, check_two_thirds_majority
from core.notifications import notify_user, notify_users
from core.services import (
    get_decimal_setting,
    get_int_setting,
    get_rate_fraction,
)
from finance.models import (
    AGMArrearsFlag,
    AGMArrearsFlagStatus,
    ExpulsionRecommendation,
    ExpulsionStatus,
    FINE_TYPE_SETTING_KEY_MAP,
    Fine,
    FinePayment,
    FineStatus,
    FineType,
    MemberSuspension,
    SuspensionStatus,
)
from loans.models import LIVE_LOAN_STATUSES, LoanApplication, LoanStatus, RepaymentSource
from loans.services import get_member_loan_summary, record_loan_repayment
from members.models import Member, MemberStatus

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")


def _q(val: Decimal) -> Decimal:
    return Decimal(val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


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


# =============================================================================
# 1. Constitutional Fines (Raised by Chief Whip, Collected by Treasurer)
# =============================================================================


def get_fine_amount_for_type(fine_type: str) -> Decimal:
    """Read the authoritative Ksh amount for `fine_type` from `ConstitutionSetting`."""
    setting_key = FINE_TYPE_SETTING_KEY_MAP.get(fine_type)
    if not setting_key:
        raise ValidationError(f"Unsupported fine type '{fine_type}'.")
    return _q(get_decimal_setting(setting_key))


def get_all_fine_rates() -> list[dict]:
    """Return all 5 constitutional fine types with their live amounts from settings."""
    return [
        {
            "fine_type": ft_value,
            "label": ft_label,
            "setting_key": FINE_TYPE_SETTING_KEY_MAP[ft_value],
            "amount": get_fine_amount_for_type(ft_value),
        }
        for ft_value, ft_label in FineType.choices
    ]


@transaction.atomic
def raise_fine(
    *,
    member: Member,
    fine_type: str,
    raised_by,
    incident_date: date | None = None,
    meeting_reference: str = "",
    description: str = "",
) -> Fine:
    """
    Raise a constitutional fine for `member` using the live amount from `ConstitutionSetting`.

    STRICT RBAC: Only the Chief Whip (`can_raise_fines`) may raise fines.
    """
    if not can_raise_fines(raised_by):
        raise PermissionDenied("Only the Chief Whip is permitted to raise constitutional fines.")

    inc_date = incident_date or timezone.localdate()
    amount = get_fine_amount_for_type(fine_type)
    fine_number = _next_code(Fine, "fine_number", f"G10-FN-{inc_date.year}-")
    fine_label = FineType(fine_type).label

    ledger_entry = MemberLedgerEntry.objects.create(
        member=member,
        entry_type=LedgerEntryType.FINE_CHARGE,
        amount=amount,
        transaction_date=inc_date,
        recorded_by=raised_by,
        reference_code=fine_number,
        description=(
            f"Fine Charged ({fine_number}): {fine_label}"
            + (f" — {meeting_reference.strip()}" if (meeting_reference or "").strip() else "")
        ),
    )

    fine = Fine.objects.create(
        fine_number=fine_number,
        member=member,
        fine_type=fine_type,
        amount=amount,
        incident_date=inc_date,
        meeting_reference=(meeting_reference or "").strip(),
        description=(description or "").strip(),
        status=FineStatus.UNPAID,
        raised_by=raised_by,
        charge_ledger_entry=ledger_entry,
    )

    if member.user_id:
        notify_user(
            recipient=member.user,
            category=NotificationCategory.CONTRIBUTION,
            title=f"Constitutional Fine Raised: {fine.fine_number}",
            message=(
                f"A fine of Ksh {fine.amount:,.2f} ({fine_label}) has been raised by the Chief Whip"
                + (f" for {fine.meeting_reference}" if fine.meeting_reference else "")
                + ". Please settle with the Treasurer."
            ),
            link_url=fine.get_absolute_url(),
        )

    return fine


@transaction.atomic
def collect_fine_payment(
    *,
    fine: Fine,
    amount: Decimal,
    collected_by,
    payment_date: date | None = None,
    payment_method: str = PaymentMethod.BANK_DEPOSIT,
    payment_reference: str = "",
    notes: str = "",
    allow_automated_mpesa: bool = False,
    custom_receipt_number: str = "",
    is_backdated: bool = False,
    backdate_reason: str = "",
) -> FinePayment:
    """
    Collect payment against a constitutional fine and post to `MemberLedgerEntry`.

    STRICT RBAC: Only the Treasurer (`can_record_money`) may collect money
    (unless `allow_automated_mpesa=True` from the verified Daraja callback processor).
    """
    from core.audit import record_audit_event
    from core.constants import RecordSource
    from core.migration_guard import assert_date_not_locked_by_finalized_migration
    from core.models import AuditCategory

    if not allow_automated_mpesa and not can_record_money(collected_by):
        raise PermissionDenied("Only the Treasurer is permitted to collect fine payments.")

    tx_date = payment_date or timezone.localdate()
    assert_date_not_locked_by_finalized_migration(tx_date)

    cleaned_backdate_reason = (backdate_reason or "").strip()
    if is_backdated and len(cleaned_backdate_reason) < 5:
        raise ValidationError(
            {"backdate_reason": "Provide a clear reason for this backdated entry (at least 5 characters)."}
        )
    cleaned_custom_receipt = (custom_receipt_number or "").strip().upper()
    if cleaned_custom_receipt and FinePayment.objects.filter(receipt_number=cleaned_custom_receipt).exists():
        raise ValidationError(
            {"original_receipt_number": f"Fine receipt number '{cleaned_custom_receipt}' already exists."}
        )
    source_tag = RecordSource.BACKDATED if is_backdated else RecordSource.LIVE

    amount = _q(amount)
    if amount <= ZERO:
        raise ValidationError({"amount": "Payment amount must be greater than zero."})

    locked_fine = Fine.objects.select_for_update().select_related("member").get(pk=fine.pk)
    if locked_fine.status in {FineStatus.PAID, FineStatus.WAIVED}:
        raise ValidationError("This fine is already settled or waived.")
    if amount > locked_fine.balance_outstanding:
        raise ValidationError(
            {
                "amount": (
                    f"Payment (Ksh {amount:,.2f}) exceeds unpaid fine balance "
                    f"(Ksh {locked_fine.balance_outstanding:,.2f})."
                )
            }
        )

    receipt_number = cleaned_custom_receipt or _next_code(
        FinePayment, "receipt_number", f"G10-FRCT-{tx_date.year}-"
    )
    ledger_entry = MemberLedgerEntry.objects.create(
        member=locked_fine.member,
        entry_type=LedgerEntryType.FINE_PAYMENT,
        amount=amount,
        transaction_date=tx_date,
        recorded_by=collected_by,
        reference_code=receipt_number,
        description=(
            f"Fine Payment ({receipt_number}) — {locked_fine.fine_number} "
            f"({locked_fine.get_fine_type_display()})"
        ),
        data_source=source_tag,
        backdate_reason=cleaned_backdate_reason[:255],
    )

    payment = FinePayment.objects.create(
        receipt_number=receipt_number,
        fine=locked_fine,
        amount=amount,
        payment_date=tx_date,
        payment_method=payment_method,
        payment_reference=(payment_reference or "").strip(),
        collected_by=collected_by,
        ledger_entry=ledger_entry,
        notes=(notes or "").strip(),
        data_source=source_tag,
        backdate_reason=cleaned_backdate_reason[:255],
    )
    if is_backdated:
        record_audit_event(
            category=AuditCategory.FINANCIAL,
            action="BACKDATED_ENTRY_RECORDED",
            actor=collected_by,
            target=payment,
            summary=(
                f"Backdated fine payment {receipt_number} for {locked_fine.fine_number} "
                f"(date: {tx_date}, amount: Ksh {amount:,.2f}). Reason: {cleaned_backdate_reason}"
            )[:255],
            metadata={"fine_number": locked_fine.fine_number, "payment_date": str(tx_date), "reason": cleaned_backdate_reason},
        )

    locked_fine.amount_paid = _q(locked_fine.amount_paid + amount)
    if locked_fine.amount_paid >= locked_fine.amount:
        locked_fine.status = FineStatus.PAID
        locked_fine.paid_at = timezone.now()
    else:
        locked_fine.status = FineStatus.PARTIAL
    locked_fine.save(update_fields=["amount_paid", "status", "paid_at", "updated_at"])

    if locked_fine.member.user_id:
        notify_user(
            recipient=locked_fine.member.user,
            category=NotificationCategory.CONTRIBUTION,
            title=f"Fine Payment Receipt: {receipt_number}",
            message=(
                f"Treasurer received Ksh {amount:,.2f} toward fine {locked_fine.fine_number}. "
                f"Remaining fine balance: Ksh {locked_fine.balance_outstanding:,.2f}."
            ),
            link_url=locked_fine.get_absolute_url(),
        )

    fine.refresh_from_db()
    return payment


def get_member_fines_summary(member: Member) -> dict:
    """Aggregate constitutional fine totals for a member via a single SQL query."""
    money_field = DecimalField(max_digits=14, decimal_places=2)
    agg = Fine.objects.filter(member=member).aggregate(
        total_raised=Coalesce(
            Sum("amount", filter=~Q(status=FineStatus.WAIVED)),
            ZERO,
        ),
        total_paid=Coalesce(Sum("amount_paid"), ZERO),
        total_unpaid=Coalesce(
            Sum(
                Case(
                    When(
                        ~Q(status=FineStatus.WAIVED) & Q(amount__gt=F("amount_paid")),
                        then=F("amount") - F("amount_paid"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        ),
        unpaid_count=Count(
            "id",
            filter=~Q(status=FineStatus.WAIVED) & Q(amount__gt=F("amount_paid")),
        ),
    )
    return {
        "total_raised": _q(agg["total_raised"]),
        "total_paid": _q(agg["total_paid"]),
        "total_unpaid": _q(agg["total_unpaid"]),
        "unpaid_count": int(agg["unpaid_count"] or 0),
    }


def get_member_unpaid_fines_total(member: Member) -> Decimal:
    return get_member_fines_summary(member)["total_unpaid"]


def get_group_fines_totals() -> dict:
    """Aggregate group-wide fine totals via a single SQL query."""
    money_field = DecimalField(max_digits=14, decimal_places=2)
    agg = Fine.objects.aggregate(
        total_raised=Coalesce(
            Sum("amount", filter=~Q(status=FineStatus.WAIVED)),
            ZERO,
        ),
        total_collected=Coalesce(Sum("amount_paid"), ZERO),
        total_unpaid=Coalesce(
            Sum(
                Case(
                    When(
                        ~Q(status=FineStatus.WAIVED) & Q(amount__gt=F("amount_paid")),
                        then=F("amount") - F("amount_paid"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        ),
        unpaid_count=Count(
            "id",
            filter=~Q(status=FineStatus.WAIVED) & Q(amount__gt=F("amount_paid")),
        ),
    )
    return {
        "total_raised": _q(agg["total_raised"]),
        "total_collected": _q(agg["total_collected"]),
        "total_unpaid": _q(agg["total_unpaid"]),
        "unpaid_count": int(agg["unpaid_count"] or 0),
    }


# =============================================================================
# 2. Discipline: Arrears > 6 Months Flagged for AGM Deduction from Shares
# =============================================================================


def _compute_loan_overdue_arrears(loan: LoanApplication, as_of_date: date) -> Decimal:
    """Sum remaining unpaid balances of all installments strictly past `due_date`."""
    overdue = [
        inst.balance_remaining
        for inst in loan.installments.all()
        if inst.due_date < as_of_date and inst.balance_remaining > ZERO
    ]
    return _q(sum(overdue, ZERO))


@transaction.atomic
def scan_and_flag_agm_loan_arrears(
    as_of_date: date | None = None,
    actor=None,
) -> dict[str, int]:
    """
    Scan all live loans for arrears exceeding `LOAN_ARREARS_AGM_DEDUCTION_MONTHS` (default 6 months)
    and create/update `AGMArrearsFlag` entries for deduction from shares at the AGM.
    """
    today = as_of_date or timezone.localdate()
    threshold_months = get_int_setting(ConstitutionKey.LOAN_ARREARS_AGM_DEDUCTION_MONTHS)

    flagged_new = 0
    flagged_updated = 0
    resolved_count = 0

    live_loans = list(
        LoanApplication.objects.filter(status__in=LIVE_LOAN_STATUSES)
        .select_related("member")
        .prefetch_related("installments")
    )
    qualifying_loan_ids: set[int] = set()

    for loan in live_loans:
        max_overdue = loan.max_months_overdue
        for inst in loan.installments.all():
            if inst.balance_remaining <= ZERO or inst.due_date >= today:
                continue
            cal_months = 0
            while add_months(inst.due_date, cal_months + 1) <= today:
                cal_months += 1
            if cal_months > max_overdue:
                max_overdue = cal_months
        overdue_arrears = _compute_loan_overdue_arrears(loan, today)
        if max_overdue > threshold_months and overdue_arrears > ZERO:
            qualifying_loan_ids.add(loan.pk)
            member_shares = get_member_total_shares(loan.member, as_of_date=today)
            existing = AGMArrearsFlag.objects.filter(
                loan=loan, status=AGMArrearsFlagStatus.FLAGGED
            ).first()
            if existing:
                existing.months_overdue = max_overdue
                existing.arrears_amount = overdue_arrears
                existing.member_shares_snapshot = member_shares
                existing.save(
                    update_fields=["months_overdue", "arrears_amount", "member_shares_snapshot"]
                )
                flagged_updated += 1
            else:
                AGMArrearsFlag.objects.create(
                    member=loan.member,
                    loan=loan,
                    months_overdue=max_overdue,
                    arrears_amount=overdue_arrears,
                    member_shares_snapshot=member_shares,
                    status=AGMArrearsFlagStatus.FLAGGED,
                    notes=(
                        f"Auto-flagged: {max_overdue} months overdue "
                        f"(exceeds constitutional {threshold_months}-month AGM share deduction limit)."
                    ),
                )
                flagged_new += 1
                if loan.member.user_id:
                    notify_user(
                        recipient=loan.member.user,
                        category=NotificationCategory.LOAN_STATUS,
                        title=f"AGM Share Deduction Flag: {loan.loan_number}",
                        message=(
                            f"Your loan {loan.loan_number} has arrears of Ksh {overdue_arrears:,.2f} "
                            f"({max_overdue} months overdue, exceeding {threshold_months} months) and has been "
                            f"flagged for deduction from your shares at the AGM."
                        ),
                        link_url=loan.get_absolute_url(),
                    )

    # Auto-resolve flags whose loans are cleared or no longer >6 months overdue
    for flag in AGMArrearsFlag.objects.filter(status=AGMArrearsFlagStatus.FLAGGED).exclude(
        loan_id__in=qualifying_loan_ids
    ):
        flag.status = AGMArrearsFlagStatus.RESOLVED
        flag.executed_by = actor
        flag.executed_at = timezone.now()
        flag.notes = (flag.notes + " | Resolved: loan no longer exceeds 6-month arrears threshold.").strip(" |")
        flag.save(update_fields=["status", "executed_by", "executed_at", "notes"])
        resolved_count += 1

    return {
        "flagged_new": flagged_new,
        "flagged_updated": flagged_updated,
        "resolved_count": resolved_count,
    }


@transaction.atomic
def execute_agm_share_deduction(
    *,
    flag: AGMArrearsFlag,
    agm_reference: str,
    agm_date: date,
    executed_by,
    notes: str = "",
) -> AGMArrearsFlag:
    """
    Execute an AGM deduction of >6-month loan arrears directly from the member's shares.

    STRICT RBAC: Only the Treasurer (`can_record_money`) may execute ledger deductions.
    Atomically reduces member share capital (`SHARE_ADJUSTMENT` < 0) and applies
    a matching `AGM_SHARE_DEDUCTION` repayment to the defaulted loan.
    """
    if not can_record_money(executed_by):
        raise PermissionDenied(
            "Only the Treasurer is permitted to execute AGM share deductions."
        )
    if not (agm_reference or "").strip():
        raise ValidationError({"agm_reference": "AGM meeting reference is required."})

    locked_flag = AGMArrearsFlag.objects.select_for_update().select_related(
        "member", "loan"
    ).get(pk=flag.pk)
    if locked_flag.status != AGMArrearsFlagStatus.FLAGGED:
        raise ValidationError("Only actively FLAGGED arrears records can be deducted at the AGM.")

    member_shares = get_member_total_shares(locked_flag.member, as_of_date=agm_date)
    overdue_arrears = _compute_loan_overdue_arrears(locked_flag.loan, agm_date)
    loan_outstanding = locked_flag.loan.total_outstanding
    deduct_amount = _q(min(member_shares, overdue_arrears, loan_outstanding))

    if deduct_amount <= ZERO:
        raise ValidationError(
            "Cannot execute AGM share deduction: either member shares or overdue loan arrears is Ksh 0.00."
        )

    # 1. Deduct from member's share capital in MemberLedgerEntry (signed SHARE_ADJUSTMENT)
    share_entry = MemberLedgerEntry.objects.create(
        member=locked_flag.member,
        entry_type=LedgerEntryType.SHARE_ADJUSTMENT,
        amount=-deduct_amount,
        transaction_date=agm_date,
        recorded_by=executed_by,
        reference_code=agm_reference.strip()[:50],
        description=(
            f"AGM Loan Arrears Share Deduction ({agm_reference.strip()}) — "
            f"Loan {locked_flag.loan.loan_number}"
        ),
    )

    # 2. Apply matching repayment to the loan
    repayment = record_loan_repayment(
        loan=locked_flag.loan,
        amount=deduct_amount,
        recorded_by=executed_by,
        payment_date=agm_date,
        payment_method=PaymentMethod.EFT,
        payment_reference=agm_reference.strip()[:100],
        source=RepaymentSource.AGM_SHARE_DEDUCTION,
        notes=f"Deducted from shares at {agm_reference.strip()}. {notes}".strip(),
    )

    locked_flag.member_shares_snapshot = member_shares
    locked_flag.arrears_amount = overdue_arrears
    locked_flag.deducted_amount = deduct_amount
    locked_flag.agm_reference = agm_reference.strip()
    locked_flag.agm_date = agm_date
    locked_flag.share_deduction_ledger_entry = share_entry
    locked_flag.loan_repayment = repayment
    locked_flag.status = AGMArrearsFlagStatus.DEDUCTED_AT_AGM
    locked_flag.executed_by = executed_by
    locked_flag.executed_at = timezone.now()
    if notes:
        locked_flag.notes = notes.strip()
    locked_flag.save()

    if locked_flag.member.user_id:
        notify_user(
            recipient=locked_flag.member.user,
            category=NotificationCategory.LOAN_STATUS,
            title=f"AGM Share Deduction Executed: {locked_flag.loan.loan_number}",
            message=(
                f"Ksh {deduct_amount:,.2f} has been deducted from your shares at {agm_reference.strip()} "
                f"to offset overdue arrears on loan {locked_flag.loan.loan_number} (Receipt {repayment.receipt_number})."
            ),
            link_url=locked_flag.loan.get_absolute_url(),
        )

    flag.refresh_from_db()
    return flag


# =============================================================================
# 3. Discipline: Suspension Rules & Reinstatement
# =============================================================================


@transaction.atomic
def suspend_member(
    *,
    member: Member,
    reason_category: str,
    reason_details: str,
    issued_by,
    start_date: date | None = None,
    end_date: date | None = None,
    reinstatement_conditions: str = "",
    require_fines_cleared: bool = True,
) -> MemberSuspension:
    """
    Suspend an ACTIVE member, setting `member.status = SUSPENDED` (blocking new loans & voting).

    RBAC: Chief Whip, Chairperson, or Secretary (`can_manage_discipline`).
    """
    if not can_manage_discipline(issued_by):
        raise PermissionDenied(
            "Only the Chief Whip, Chairperson, or Secretary may issue a member suspension."
        )

    locked_member = Member.objects.select_for_update().get(pk=member.pk)
    if locked_member.status != MemberStatus.ACTIVE:
        raise ValidationError(
            f"Only Active members can be suspended (current status: {locked_member.get_status_display()})."
        )

    s_date = start_date or timezone.localdate()
    if end_date is not None and end_date < s_date:
        raise ValidationError({"end_date": "Suspension end date cannot be earlier than start date."})

    suspension = MemberSuspension.objects.create(
        member=locked_member,
        reason_category=reason_category,
        reason_details=(reason_details or "").strip(),
        start_date=s_date,
        end_date=end_date,
        reinstatement_conditions=(reinstatement_conditions or "").strip(),
        require_fines_cleared=require_fines_cleared,
        status=SuspensionStatus.ACTIVE,
        issued_by=issued_by,
    )

    locked_member.status = MemberStatus.SUSPENDED
    locked_member.updated_by = issued_by
    locked_member.save(update_fields=["status", "updated_by", "updated_at"])

    if locked_member.user_id:
        notify_user(
            recipient=locked_member.user,
            category=NotificationCategory.GOVERNANCE,
            title="Membership Suspension Notice",
            message=(
                f"Your G-10 membership has been suspended effective {s_date.strftime('%d %b %Y')} "
                f"({suspension.get_reason_category_display()}). While suspended, loan applications "
                f"and voting rights are paused until reinstatement."
            ),
            link_url=locked_member.get_absolute_url(),
        )

    member.refresh_from_db()
    return suspension


@transaction.atomic
def lift_member_suspension(
    *,
    suspension: MemberSuspension,
    lifted_by,
    lift_notes: str = "",
    override_fines_check: bool = False,
) -> MemberSuspension:
    """
    Lift an ACTIVE suspension and reinstate the member to `ACTIVE`.

    RBAC: Chairperson or Secretary (`can_enact_governance_votes`).
    Enforces `require_fines_cleared` unless explicitly overridden with recorded justification.
    """
    if not can_enact_governance_votes(lifted_by):
        raise PermissionDenied(
            "Only the Chairperson or Secretary may lift a member suspension."
        )

    locked_susp = MemberSuspension.objects.select_for_update().select_related("member").get(
        pk=suspension.pk
    )
    if locked_susp.status != SuspensionStatus.ACTIVE:
        raise ValidationError("Only an ACTIVE suspension can be lifted.")

    if locked_susp.require_fines_cleared and not override_fines_check:
        unpaid_fines = get_member_unpaid_fines_total(locked_susp.member)
        if unpaid_fines > ZERO:
            raise ValidationError(
                f"Cannot lift suspension: member still has Ksh {unpaid_fines:,.2f} in unpaid "
                f"constitutional fines. Clear fines with the Treasurer first."
            )

    locked_susp.status = SuspensionStatus.LIFTED
    locked_susp.lifted_by = lifted_by
    locked_susp.lifted_at = timezone.now()
    locked_susp.lift_notes = (lift_notes or "").strip()
    locked_susp.save(update_fields=["status", "lifted_by", "lifted_at", "lift_notes"])

    member = locked_susp.member
    member.status = MemberStatus.ACTIVE
    member.updated_by = lifted_by
    member.save(update_fields=["status", "updated_by", "updated_at"])

    if member.user_id:
        notify_user(
            recipient=member.user,
            category=NotificationCategory.GOVERNANCE,
            title="Membership Reinstated",
            message=(
                f"Your G-10 suspension has been lifted by {lifted_by.display_name}. "
                f"Your membership status is now Active."
            ),
            link_url=member.get_absolute_url(),
        )

    suspension.refresh_from_db()
    return suspension


# =============================================================================
# 4. Discipline: Expulsion Recommendations Requiring a 2/3 Vote Record
# =============================================================================


@transaction.atomic
def recommend_expulsion(
    *,
    member: Member,
    grounds: str,
    summary_of_charges: str,
    recommended_by,
    related_suspension: MemberSuspension | None = None,
    recommendation_date: date | None = None,
) -> ExpulsionRecommendation:
    """
    File a formal expulsion recommendation requiring a 2/3 general-meeting vote.

    RBAC: Chief Whip, Chairperson, or Secretary (`can_manage_discipline`).
    """
    if not can_manage_discipline(recommended_by):
        raise PermissionDenied(
            "Only the Chief Whip, Chairperson, or Secretary may file an expulsion recommendation."
        )
    if member.status in {MemberStatus.EXPELLED, MemberStatus.DECEASED}:
        raise ValidationError(
            f"Cannot recommend expulsion for a member with status '{member.get_status_display()}'."
        )

    rec_date = recommendation_date or timezone.localdate()
    case_number = _next_code(ExpulsionRecommendation, "case_number", f"G10-EXP-{rec_date.year}-")
    rec = ExpulsionRecommendation.objects.create(
        case_number=case_number,
        member=member,
        grounds=grounds,
        summary_of_charges=(summary_of_charges or "").strip(),
        related_suspension=related_suspension,
        recommended_by=recommended_by,
        recommendation_date=rec_date,
        status=ExpulsionStatus.RECOMMENDED,
    )

    officers = User.objects.filter(
        role__in=[UserRole.CHAIRPERSON, UserRole.SECRETARY], is_active=True
    )
    notify_users(
        recipients=officers,
        category=NotificationCategory.GOVERNANCE,
        title=f"Expulsion Recommendation Filed: {case_number}",
        message=(
            f"{recommended_by.display_name} recommended expulsion of {member.full_name} "
            f"({member.member_number}) on grounds of '{rec.get_grounds_display()}'. "
            f"A 2/3 majority vote at a general meeting is required."
        ),
        link_url=rec.get_absolute_url(),
    )
    return rec


@transaction.atomic
def record_expulsion_vote(
    *,
    recommendation: ExpulsionRecommendation,
    meeting_reference: str,
    vote_date: date,
    total_eligible_members: int,
    votes_for_expulsion: int,
    recorded_by,
    votes_against: int = 0,
    votes_abstained: int = 0,
    vote_notes: str = "",
) -> ExpulsionRecommendation:
    """
    Record the official general-meeting vote tally for an expulsion recommendation.

    Evaluates exact constitutional **2/3 majority rule** (`votes_for * 3 >= total_eligible * 2`):
    - >= 2/3 -> status becomes `PASSED` (eligible to enact).
    - < 2/3 -> status becomes `FAILED` (dismissed; cannot enact expulsion).

    RBAC: Chairperson or Secretary (`can_enact_governance_votes`).
    """
    if not can_enact_governance_votes(recorded_by):
        raise PermissionDenied(
            "Only the Chairperson or Secretary may record an expulsion 2/3 vote outcome."
        )
    if not (meeting_reference or "").strip():
        raise ValidationError({"meeting_reference": "General meeting reference is required."})

    locked = ExpulsionRecommendation.objects.select_for_update().get(pk=recommendation.pk)
    if locked.status != ExpulsionStatus.RECOMMENDED:
        raise ValidationError("Vote outcome can only be recorded on RECOMMENDED cases.")

    locked.meeting_reference = meeting_reference.strip()
    locked.vote_date = vote_date
    locked.total_eligible_members = total_eligible_members
    locked.votes_for_expulsion = votes_for_expulsion
    locked.votes_against = votes_against or 0
    locked.votes_abstained = votes_abstained or 0
    locked.vote_recorded_by = recorded_by
    locked.vote_recorded_at = timezone.now()
    locked.vote_notes = (vote_notes or "").strip()
    locked.full_clean()

    if check_two_thirds_majority(votes_for_expulsion, total_eligible_members):
        locked.status = ExpulsionStatus.PASSED
    else:
        locked.status = ExpulsionStatus.FAILED

    locked.save()
    recommendation.refresh_from_db()
    return recommendation


@transaction.atomic
def enact_expulsion(
    *,
    recommendation: ExpulsionRecommendation,
    enacted_by,
) -> ExpulsionRecommendation:
    """
    Enact a PASSED 2/3 expulsion vote:
    - Strictly blocks enactment unless `status == PASSED` AND `meets_two_thirds_rule == True`.
    - Sets `member.status = MemberStatus.EXPELLED`.
    - Escalates any active suspension on the member to `ESCALATED`.
    - Snapshots constitutional 10% share deduction (`EXIT_SHARE_DEDUCTION_PCT`) & net refund estimate.

    RBAC: Chairperson or Secretary (`can_enact_governance_votes`).
    """
    if not can_enact_governance_votes(enacted_by):
        raise PermissionDenied(
            "Only the Chairperson or Secretary may enact an approved expulsion."
        )

    locked = ExpulsionRecommendation.objects.select_for_update().select_related("member").get(
        pk=recommendation.pk
    )
    if locked.status != ExpulsionStatus.PASSED or not locked.meets_two_thirds_rule:
        raise ValidationError(
            "Expulsion cannot be enacted without a passed 2/3 majority vote record."
        )

    member = Member.objects.select_for_update().get(pk=locked.member_id)
    gross_shares = get_member_total_shares(member)
    deduction_pct = _q(get_decimal_setting(ConstitutionKey.EXIT_SHARE_DEDUCTION_PCT))
    deduction_fraction = get_rate_fraction(ConstitutionKey.EXIT_SHARE_DEDUCTION_PCT)
    deduction_amount = _q(gross_shares * deduction_fraction)

    unpaid_fines = get_member_unpaid_fines_total(member)
    loan_summary = get_member_loan_summary(member)
    total_obligations = _q(unpaid_fines + loan_summary["total_outstanding"])
    net_refund = _q(max(ZERO, gross_shares - deduction_amount - total_obligations))

    # Update member status -> EXPELLED
    member.status = MemberStatus.EXPELLED
    member.updated_by = enacted_by
    member.save(update_fields=["status", "updated_by", "updated_at"])

    # Close any active suspensions as escalated
    MemberSuspension.objects.filter(
        member=member, status=SuspensionStatus.ACTIVE
    ).update(status=SuspensionStatus.ESCALATED)

    locked.status = ExpulsionStatus.ENACTED
    locked.enacted_by = enacted_by
    locked.enacted_at = timezone.now()
    locked.gross_shares_snapshot = gross_shares
    locked.exit_deduction_pct_snapshot = deduction_pct
    locked.exit_deduction_amount = deduction_amount
    locked.outstanding_obligations_snapshot = total_obligations
    locked.estimated_net_refund = net_refund
    locked.save()

    if member.user_id:
        notify_user(
            recipient=member.user,
            category=NotificationCategory.GOVERNANCE,
            title=f"Expulsion Resolution Enacted ({locked.case_number})",
            message=(
                f"Following a 2/3 majority vote ({locked.votes_for_expulsion}/{locked.total_eligible_members}) "
                f"at {locked.meeting_reference}, your membership has been terminated. "
                f"Estimated share refund after {deduction_pct:.2f}% constitutional deduction and obligations: "
                f"Ksh {net_refund:,.2f}."
            ),
            link_url=locked.get_absolute_url(),
        )

    recommendation.refresh_from_db()
    return recommendation

