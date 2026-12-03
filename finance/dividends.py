"""
Annual Dividend Engine for G-10 Self Help Group.

Constitutional rules implemented with exact `Decimal` arithmetic:
1. Dividend Pool = realized penalties (loan late penalties + monthly share default
   penalties + constitutional fines collected) + realized loan interest collected
   for the financial year.
2. Member Share Basis = each member's share contributions made in that financial year
   (entry share deposits/installments + monthly share contributions).
3. AGM >6-Month Arrears Share Deduction = loan arrears older than the constitutional
   threshold (6 months) are deducted from the member's cumulative shares at the AGM.
4. Pre-Payout Arrears Offsets = remaining overdue loan arrears and past-due monthly/entry
   share & penalty arrears are automatically offset against the member's gross dividend
   before net cash payout.
5. Approval & Payout Audit = Draft Schedule -> AGM Approval (Chair/Secretary) ->
   Treasurer Execution & Payout Record (`G10-DIVP-YYYY-NNNN`).
"""

import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import User, UserRole
from accounts.permissions import (
    can_enact_governance_votes,
    can_prepare_dividends,
    can_record_money,
)
from contributions.models import (
    EntryShareInstallment,
    LedgerEntryType,
    MemberLedgerEntry,
    MonthlyShareContribution,
    PaymentMethod,
)
from contributions.services import (
    add_months,
    get_member_total_shares,
    record_contribution_payment,
)
from core.constants import ConstitutionKey
from core.models import NotificationCategory
from core.notifications import notify_user, notify_users
from core.services import get_int_setting
from finance.models import (
    AGMArrearsFlag,
    AGMArrearsFlagStatus,
    DividendAllocation,
    DividendCycle,
    DividendCycleStatus,
    DividendOffsetRecord,
    DividendOffsetType,
    FinePayment,
)
from finance.services import (
    _compute_loan_overdue_arrears,
    execute_agm_share_deduction,
    scan_and_flag_agm_loan_arrears,
)
from loans.models import (
    LIVE_LOAN_STATUSES,
    LoanApplication,
    LoanRepayment,
    RepaymentSource,
)
from loans.services import record_loan_repayment
from members.models import Member

ZERO = Decimal("0.00")
TWO_PLACES = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")

YEAR_SHARE_CONTRIBUTION_ENTRY_TYPES: tuple[str, ...] = (
    LedgerEntryType.ENTRY_SHARE_DEPOSIT,
    LedgerEntryType.ENTRY_SHARE_INSTALLMENT,
    LedgerEntryType.MONTHLY_SHARE,
)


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


def compute_loan_calendar_months_overdue(loan: LoanApplication, as_of_date: date) -> int:
    """
    Compute the maximum full calendar months overdue across all unpaid installments
    on `loan`, complementing `loan.max_months_overdue` even before penalty batch runs.
    """
    max_months = loan.max_months_overdue
    for inst in loan.installments.all():
        if inst.balance_remaining <= ZERO or inst.due_date >= as_of_date:
            continue
        months = 0
        while add_months(inst.due_date, months + 1) <= as_of_date:
            months += 1
        if months > max_months:
            max_months = months
    return max_months


# =============================================================================
# 1. Annual Dividend Pool & Year Share Basis Calculation
# =============================================================================


def compute_annual_dividend_pool(
    financial_year: int,
    as_of_date: date | None = None,
) -> dict:
    """
    Compute the exact constitutional Annual Dividend Pool for `financial_year`:
    `pool = realized loan interest + realized penalties (loan late penalties +
     monthly share default penalties + constitutional fines collected)`.
    """
    period_start = date(financial_year, 1, 1)
    year_end = date(financial_year, 12, 31)
    cutoff = as_of_date or year_end
    period_end = min(cutoff, year_end)

    repayments_qs = LoanRepayment.objects.filter(
        payment_date__range=(period_start, period_end)
    )
    rep_agg = repayments_qs.aggregate(
        interest=Sum("interest_portion"),
        penalties=Sum("penalty_portion"),
    )
    loan_interest_pool = _q(rep_agg["interest"] or ZERO)
    loan_penalties_pool = _q(rep_agg["penalties"] or ZERO)

    share_default_penalties_pool = _q(
        MemberLedgerEntry.objects.filter(
            entry_type=LedgerEntryType.DEFAULT_PENALTY_PAYMENT,
            transaction_date__range=(period_start, period_end),
        ).aggregate(t=Sum("amount"))["t"]
        or ZERO
    )
    fines_pool = _q(
        FinePayment.objects.filter(
            payment_date__range=(period_start, period_end)
        ).aggregate(t=Sum("amount"))["t"]
        or ZERO
    )

    total_penalties_pool = _q(
        loan_penalties_pool + share_default_penalties_pool + fines_pool
    )
    total_dividend_pool = _q(loan_interest_pool + total_penalties_pool)

    return {
        "financial_year": financial_year,
        "period_start": period_start,
        "period_end": period_end,
        "as_of_date": cutoff,
        "loan_interest_pool": loan_interest_pool,
        "loan_penalties_pool": loan_penalties_pool,
        "share_default_penalties_pool": share_default_penalties_pool,
        "fines_pool": fines_pool,
        "total_penalties_pool": total_penalties_pool,
        "total_dividend_pool": total_dividend_pool,
    }


def get_member_year_share_contributions(
    member: Member,
    period_start: date,
    period_end: date,
) -> Decimal:
    """Sum positive share contributions paid by `member` within `[period_start, period_end]`."""
    total = (
        MemberLedgerEntry.objects.filter(
            member=member,
            entry_type__in=YEAR_SHARE_CONTRIBUTION_ENTRY_TYPES,
            transaction_date__range=(period_start, period_end),
        ).aggregate(t=Sum("amount"))["t"]
        or ZERO
    )
    return _q(max(ZERO, total))


def _get_member_share_arrears_breakdown(member: Member, as_of_date: date) -> dict:
    """Return member's past-due monthly share + default penalty arrears and overdue entry share arrears."""
    monthly_rows = [
        obs
        for obs in MonthlyShareContribution.objects.filter(
            member=member,
            due_date__lte=as_of_date,
            valid_reason_excuse=False,
        ).order_by("year", "month")
        if obs.total_arrears > ZERO
    ]
    monthly_total = _q(sum((obs.total_arrears for obs in monthly_rows), ZERO))

    entry_rows = [
        inst
        for inst in EntryShareInstallment.objects.filter(
            entry_account__member=member,
            due_date__lt=as_of_date,
        ).order_by("installment_number")
        if inst.balance_remaining > ZERO
    ]
    entry_total = _q(sum((inst.balance_remaining for inst in entry_rows), ZERO))

    return {
        "monthly_rows": monthly_rows,
        "monthly_total": monthly_total,
        "entry_rows": entry_rows,
        "entry_total": entry_total,
        "total_share_arrears": _q(monthly_total + entry_total),
    }


def _preview_member_arrears_and_agm_deduction(member: Member, as_of_date: date) -> dict:
    """
    Preview a member's >6-month AGM share deduction, remaining overdue loan arrears,
    and past-due share/penalty arrears without mutating database balances.
    """
    threshold_months = get_int_setting(ConstitutionKey.LOAN_ARREARS_AGM_DEDUCTION_MONTHS)
    live_loans = list(
        LoanApplication.objects.filter(member=member, status__in=LIVE_LOAN_STATUSES)
        .prefetch_related("installments")
        .order_by("disbursed_date", "id")
    )

    over6m_arrears = ZERO
    regular_loan_arrears = ZERO
    for loan in live_loans:
        overdue = _compute_loan_overdue_arrears(loan, as_of_date)
        if overdue <= ZERO:
            continue
        eff_months = compute_loan_calendar_months_overdue(loan, as_of_date)
        if eff_months > threshold_months:
            over6m_arrears = _q(over6m_arrears + overdue)
        else:
            regular_loan_arrears = _q(regular_loan_arrears + overdue)

    available_shares = max(ZERO, get_member_total_shares(member, as_of_date=as_of_date))
    planned_agm_deduction = _q(min(available_shares, over6m_arrears))
    unrecovered_over6m = _q(max(ZERO, over6m_arrears - planned_agm_deduction))
    loan_arrears_for_offset = _q(regular_loan_arrears + unrecovered_over6m)

    share_info = _get_member_share_arrears_breakdown(member, as_of_date)
    return {
        "planned_agm_share_deduction": planned_agm_deduction,
        "loan_arrears_before_offset": loan_arrears_for_offset,
        "share_arrears_before_offset": share_info["total_share_arrears"],
    }


# =============================================================================
# 2. Generate, Regenerate, Approve & Cancel Annual Dividend Schedule
# =============================================================================


@transaction.atomic
def generate_annual_dividend_schedule(
    *,
    financial_year: int,
    generated_by,
    as_of_date: date | None = None,
) -> DividendCycle:
    """
    Generate a DRAFT Annual Dividend Schedule for AGM approval.

    - Scans and flags all >6-month overdue loans for AGM share deduction.
    - Computes the exact pool (loan interest + penalties for the year).
    - Splits the pool proportionally by each member's share contributions in `financial_year`
      with penny-exact reconciliation.
    - Previews AGM >6-month share deductions, loan arrears offsets, share arrears offsets,
      and net dividend payouts without modifying member ledgers until AGM approval & payout.
    """
    if not can_prepare_dividends(generated_by):
        raise PermissionDenied(
            "Only the Treasurer, Chairperson, or Secretary may prepare annual dividend schedules."
        )

    existing_active = DividendCycle.objects.filter(
        financial_year=financial_year
    ).exclude(status=DividendCycleStatus.CANCELLED)
    if existing_active.exists():
        raise ValidationError(
            f"An active dividend cycle already exists for FY {financial_year}. "
            f"Refresh the existing draft or cancel it before creating another."
        )

    pool_info = compute_annual_dividend_pool(financial_year, as_of_date=as_of_date)
    cutoff = pool_info["as_of_date"]

    # Ensure >6-month loan arrears flags are up to date for the AGM
    scan_and_flag_agm_loan_arrears(as_of_date=cutoff, actor=generated_by)

    total_pool = pool_info["total_dividend_pool"]
    if total_pool <= ZERO:
        raise ValidationError(
            f"No distributable penalties or loan interest were collected in FY {financial_year} "
            f"(pool is Ksh 0.00)."
        )

    # Gather every member's share contributions for the year (plus any member with an active AGM flag)
    all_members = list(Member.objects.all().order_by("member_number"))
    flagged_member_ids = set(
        AGMArrearsFlag.objects.filter(status=AGMArrearsFlagStatus.FLAGGED).values_list(
            "member_id", flat=True
        )
    )

    member_rows: list[tuple[Member, Decimal]] = []
    total_year_shares = ZERO
    for m in all_members:
        yr_shares = get_member_year_share_contributions(
            m, pool_info["period_start"], pool_info["period_end"]
        )
        if yr_shares > ZERO or m.pk in flagged_member_ids:
            member_rows.append((m, yr_shares))
            total_year_shares = _q(total_year_shares + yr_shares)

    if total_year_shares <= ZERO:
        raise ValidationError(
            f"No member share contributions were recorded in FY {financial_year} "
            f"to compute dividend distribution weights."
        )

    cycle_code = _next_code(DividendCycle, "cycle_code", f"G10-DIV-{financial_year}-")
    cycle = DividendCycle.objects.create(
        cycle_code=cycle_code,
        financial_year=financial_year,
        period_start=pool_info["period_start"],
        period_end=pool_info["period_end"],
        as_of_date=cutoff,
        loan_interest_pool=pool_info["loan_interest_pool"],
        loan_penalties_pool=pool_info["loan_penalties_pool"],
        share_default_penalties_pool=pool_info["share_default_penalties_pool"],
        fines_pool=pool_info["fines_pool"],
        total_penalties_pool=pool_info["total_penalties_pool"],
        total_dividend_pool=total_pool,
        total_year_share_contributions=total_year_shares,
        status=DividendCycleStatus.DRAFT,
        generated_by=generated_by,
    )

    # Penny-exact gross dividend allocation weighted strictly by that year's share contributions
    gross_amounts: list[Decimal] = []
    for _, yr_shares in member_rows:
        if yr_shares > ZERO:
            gross_amounts.append(_q((total_pool * yr_shares) / total_year_shares))
        else:
            gross_amounts.append(ZERO)

    diff = _q(total_pool - sum(gross_amounts, ZERO))
    if diff != ZERO:
        largest_idx = max(range(len(member_rows)), key=lambda i: member_rows[i][1])
        gross_amounts[largest_idx] = _q(gross_amounts[largest_idx] + diff)

    tot_gross = ZERO
    tot_agm_ded = ZERO
    tot_loan_off = ZERO
    tot_share_off = ZERO
    tot_net = ZERO

    for (member, yr_shares), gross in zip(member_rows, gross_amounts):
        weight_pct = _q4((yr_shares * Decimal("100")) / total_year_shares) if yr_shares > ZERO else ZERO
        preview = _preview_member_arrears_and_agm_deduction(member, cutoff)

        loan_offset = _q(min(gross, preview["loan_arrears_before_offset"]))
        rem_after_loan = _q(gross - loan_offset)
        share_offset = _q(min(rem_after_loan, preview["share_arrears_before_offset"]))
        net_payout = _q(gross - loan_offset - share_offset)

        DividendAllocation.objects.create(
            cycle=cycle,
            member=member,
            year_share_contributions=yr_shares,
            contribution_weight_pct=weight_pct,
            gross_dividend=gross,
            agm_over6m_share_deduction=preview["planned_agm_share_deduction"],
            loan_arrears_before_offset=preview["loan_arrears_before_offset"],
            share_arrears_before_offset=preview["share_arrears_before_offset"],
            loan_arrears_offset=loan_offset,
            share_arrears_offset=share_offset,
            net_payout_amount=net_payout,
        )

        tot_gross = _q(tot_gross + gross)
        tot_agm_ded = _q(tot_agm_ded + preview["planned_agm_share_deduction"])
        tot_loan_off = _q(tot_loan_off + loan_offset)
        tot_share_off = _q(tot_share_off + share_offset)
        tot_net = _q(tot_net + net_payout)

    cycle.total_gross_dividends = tot_gross
    cycle.total_agm_share_deductions = tot_agm_ded
    cycle.total_loan_arrears_offset = tot_loan_off
    cycle.total_share_arrears_offset = tot_share_off
    cycle.total_net_payout = tot_net
    cycle.save(
        update_fields=[
            "total_gross_dividends",
            "total_agm_share_deductions",
            "total_loan_arrears_offset",
            "total_share_arrears_offset",
            "total_net_payout",
            "updated_at",
        ]
    )
    return cycle


@transaction.atomic
def approve_dividend_schedule(
    *,
    cycle: DividendCycle,
    approved_by,
    agm_meeting_reference: str,
    approval_notes: str = "",
) -> DividendCycle:
    """
    Record AGM approval of a DRAFT Annual Dividend Schedule.

    RBAC: Chairperson or Secretary (`can_enact_governance_votes`).
    """
    if not can_enact_governance_votes(approved_by):
        raise PermissionDenied(
            "Only the Chairperson or Secretary may record AGM approval of a dividend schedule."
        )
    if not (agm_meeting_reference or "").strip():
        raise ValidationError({"agm_meeting_reference": "AGM meeting reference is required."})

    locked = DividendCycle.objects.select_for_update().get(pk=cycle.pk)
    if locked.status != DividendCycleStatus.DRAFT:
        raise ValidationError("Only DRAFT dividend schedules can be approved.")

    locked.status = DividendCycleStatus.APPROVED
    locked.agm_meeting_reference = agm_meeting_reference.strip()
    locked.approved_by = approved_by
    locked.approved_at = timezone.now()
    locked.approval_notes = (approval_notes or "").strip()
    locked.save(
        update_fields=[
            "status",
            "agm_meeting_reference",
            "approved_by",
            "approved_at",
            "approval_notes",
            "updated_at",
        ]
    )

    treasurers = User.objects.filter(role=UserRole.TREASURER, is_active=True)
    notify_users(
        recipients=treasurers,
        category=NotificationCategory.CONTRIBUTION,
        title=f"AGM Dividend Schedule Approved: {locked.cycle_code}",
        message=(
            f"FY {locked.financial_year} dividend schedule (Pool: Ksh {locked.total_dividend_pool:,.2f}) "
            f"was approved at {locked.agm_meeting_reference}. Ready for Treasurer payout & offsets."
        ),
        link_url=locked.get_absolute_url(),
    )

    cycle.refresh_from_db()
    return cycle


@transaction.atomic
def cancel_dividend_cycle(*, cycle: DividendCycle, cancelled_by) -> DividendCycle:
    """Cancel an unpaid (DRAFT or APPROVED) dividend schedule."""
    if not can_prepare_dividends(cancelled_by):
        raise PermissionDenied("You do not have permission to cancel dividend schedules.")
    locked = DividendCycle.objects.select_for_update().get(pk=cycle.pk)
    if locked.status == DividendCycleStatus.PAID:
        raise ValidationError("Cannot cancel a dividend cycle that has already been paid out.")
    if locked.status == DividendCycleStatus.CANCELLED:
        raise ValidationError("Dividend cycle is already cancelled.")
    locked.status = DividendCycleStatus.CANCELLED
    locked.save(update_fields=["status", "updated_at"])
    cycle.refresh_from_db()
    return cycle


# =============================================================================
# 3. Execute Approved Dividend Payout (AGM >6m Deductions + Offsets + Net Payout)
# =============================================================================


@transaction.atomic
def execute_dividend_payout(
    *,
    cycle: DividendCycle,
    paid_by,
    payout_date: date | None = None,
    payout_method: str = PaymentMethod.EFT,
    payout_reference: str = "",
    payout_notes: str = "",
) -> DividendCycle:
    """
    Atomically execute an AGM-approved Annual Dividend Cycle (STRICTLY Treasurer ONLY):
    1. Deducts any >6-month loan arrears directly from members' shares at the AGM
       (`execute_agm_share_deduction` -> negative `SHARE_ADJUSTMENT` + `AGM_SHARE_DEDUCTION` repayment).
    2. Offsets any remaining overdue loan arrears against each member's gross dividend
       (`RepaymentSource.DIVIDEND_OFFSET`).
    3. Offsets any past-due monthly/entry share & default penalty arrears against the
       remaining gross dividend (`record_contribution_payment`).
    4. Issues numbered payout records (`G10-DIVP-YYYY-NNNN`), posts `DIVIDEND_PAYOUT`
       ledger entries for net cash payouts, and marks the cycle `PAID`.
    """
    if not can_record_money(paid_by):
        raise PermissionDenied(
            "Only the Treasurer is permitted to execute annual dividend payouts and arrears offsets."
        )

    locked_cycle = DividendCycle.objects.select_for_update().get(pk=cycle.pk)
    if locked_cycle.status != DividendCycleStatus.APPROVED:
        raise ValidationError(
            "Only AGM-APPROVED dividend schedules can be paid out. Approve the schedule first."
        )

    tx_date = payout_date or timezone.localdate()
    agm_ref = locked_cycle.agm_meeting_reference or locked_cycle.cycle_code

    # Refresh >6-month AGM arrears flags right before executing deductions
    scan_and_flag_agm_loan_arrears(as_of_date=tx_date, actor=paid_by)

    # Ensure any member newly flagged >6 months overdue after draft generation is included
    existing_member_ids = set(
        locked_cycle.allocations.values_list("member_id", flat=True)
    )
    newly_flagged_member_ids = set(
        AGMArrearsFlag.objects.filter(status=AGMArrearsFlagStatus.FLAGGED)
        .exclude(member_id__in=existing_member_ids)
        .values_list("member_id", flat=True)
    )
    for m_id in newly_flagged_member_ids:
        DividendAllocation.objects.create(
            cycle=locked_cycle,
            member_id=m_id,
            notes="Auto-added at AGM payout to process >6-month loan arrears share deduction.",
        )

    allocations = list(
        locked_cycle.allocations.select_for_update()
        .select_related("member")
        .order_by("member__member_number")
    )

    tot_agm_ded = ZERO
    tot_loan_off = ZERO
    tot_share_off = ZERO
    tot_net = ZERO

    for alloc in allocations:
        member = alloc.member
        actual_agm_ded = ZERO

        # --- Step A: Deduct >6-month loan arrears from member's shares at the AGM ---
        active_flags = list(
            AGMArrearsFlag.objects.filter(
                member=member,
                status=AGMArrearsFlagStatus.FLAGGED,
            ).select_related("loan")
        )
        for flag in active_flags:
            avail_shares = get_member_total_shares(member, as_of_date=tx_date)
            overdue_now = _compute_loan_overdue_arrears(flag.loan, tx_date)
            if avail_shares <= ZERO or overdue_now <= ZERO or flag.loan.total_outstanding <= ZERO:
                continue
            deducted_flag = execute_agm_share_deduction(
                flag=flag,
                agm_reference=agm_ref,
                agm_date=tx_date,
                executed_by=paid_by,
                notes=f"Executed during FY {locked_cycle.financial_year} AGM dividend cycle ({locked_cycle.cycle_code}).",
            )
            actual_agm_ded = _q(actual_agm_ded + deducted_flag.deducted_amount)
            DividendOffsetRecord.objects.create(
                allocation=alloc,
                offset_type=DividendOffsetType.AGM_OVER6M_SHARE_DEDUCTION,
                amount=deducted_flag.deducted_amount,
                loan=deducted_flag.loan,
                loan_repayment=deducted_flag.loan_repayment,
                agm_arrears_flag=deducted_flag,
                description=(
                    f"AGM >6-month loan arrears deducted from shares — "
                    f"Loan {deducted_flag.loan.loan_number} ({agm_ref})"
                ),
            )

        # --- Step B: Offset remaining overdue loan arrears from gross dividend ---
        remaining_div = alloc.gross_dividend
        live_loans = list(
            LoanApplication.objects.filter(member=member, status__in=LIVE_LOAN_STATUSES)
            .prefetch_related("installments")
            .order_by("disbursed_date", "id")
        )
        live_loan_arrears_total = ZERO
        actual_loan_offset = ZERO
        for loan in live_loans:
            overdue_amt = _compute_loan_overdue_arrears(loan, tx_date)
            if overdue_amt <= ZERO:
                continue
            live_loan_arrears_total = _q(live_loan_arrears_total + overdue_amt)
            if remaining_div <= ZERO:
                continue
            apply_loan = _q(min(remaining_div, overdue_amt, loan.total_outstanding))
            if apply_loan <= ZERO:
                continue
            repayment = record_loan_repayment(
                loan=loan,
                amount=apply_loan,
                recorded_by=paid_by,
                payment_date=tx_date,
                payment_method=payout_method,
                payment_reference=locked_cycle.cycle_code,
                source=RepaymentSource.DIVIDEND_OFFSET,
                notes=f"Auto-offset from FY {locked_cycle.financial_year} annual dividend ({locked_cycle.cycle_code}).",
            )
            actual_loan_offset = _q(actual_loan_offset + apply_loan)
            remaining_div = _q(remaining_div - apply_loan)
            DividendOffsetRecord.objects.create(
                allocation=alloc,
                offset_type=DividendOffsetType.DIVIDEND_LOAN_OFFSET,
                amount=apply_loan,
                loan=loan,
                loan_repayment=repayment,
                description=(
                    f"Dividend offset applied to overdue loan {loan.loan_number} "
                    f"(Receipt {repayment.receipt_number})"
                ),
            )

        # --- Step C: Offset past-due monthly/entry share & penalty arrears from remaining dividend ---
        share_info = _get_member_share_arrears_breakdown(member, tx_date)
        live_share_arrears_total = share_info["total_share_arrears"]
        actual_share_offset = ZERO

        for obs in share_info["monthly_rows"]:
            if remaining_div <= ZERO:
                break
            pen_apply = _q(min(remaining_div, obs.penalty_arrears))
            rem_after_pen = _q(remaining_div - pen_apply)
            sh_apply = _q(min(rem_after_pen, obs.share_arrears))
            total_apply = _q(pen_apply + sh_apply)
            if total_apply <= ZERO:
                continue
            receipt = record_contribution_payment(
                member=member,
                recorded_by=paid_by,
                payment_date=tx_date,
                payment_method=payout_method,
                payment_reference=locked_cycle.cycle_code,
                period_year=obs.year,
                period_month=obs.month,
                monthly_share_amount=sh_apply,
                penalty_amount=pen_apply,
                notes=(
                    f"Share arrears auto-offset from FY {locked_cycle.financial_year} "
                    f"annual dividend ({locked_cycle.cycle_code})."
                ),
            )
            actual_share_offset = _q(actual_share_offset + total_apply)
            remaining_div = _q(remaining_div - total_apply)
            DividendOffsetRecord.objects.create(
                allocation=alloc,
                offset_type=DividendOffsetType.DIVIDEND_SHARE_ARREARS_OFFSET,
                amount=total_apply,
                contribution_receipt=receipt,
                description=(
                    f"Dividend offset applied to {obs.period_label} share/penalty arrears "
                    f"(Receipt {receipt.receipt_number})"
                ),
            )

        if remaining_div > ZERO and share_info["entry_total"] > ZERO:
            entry_apply = _q(min(remaining_div, share_info["entry_total"]))
            if entry_apply > ZERO:
                receipt = record_contribution_payment(
                    member=member,
                    recorded_by=paid_by,
                    payment_date=tx_date,
                    payment_method=payout_method,
                    payment_reference=locked_cycle.cycle_code,
                    entry_share_amount=entry_apply,
                    notes=(
                        f"Overdue entry share auto-offset from FY {locked_cycle.financial_year} "
                        f"annual dividend ({locked_cycle.cycle_code})."
                    ),
                )
                actual_share_offset = _q(actual_share_offset + entry_apply)
                remaining_div = _q(remaining_div - entry_apply)
                DividendOffsetRecord.objects.create(
                    allocation=alloc,
                    offset_type=DividendOffsetType.DIVIDEND_SHARE_ARREARS_OFFSET,
                    amount=entry_apply,
                    contribution_receipt=receipt,
                    description=(
                        f"Dividend offset applied to overdue entry share arrears "
                        f"(Receipt {receipt.receipt_number})"
                    ),
                )

        # --- Step D: Issue Dividend Payout Record & Ledger Entry ---
        net_payout = _q(alloc.gross_dividend - actual_loan_offset - actual_share_offset)
        payout_receipt = _next_code(
            DividendAllocation,
            "payout_receipt_number",
            f"G10-DIVP-{locked_cycle.financial_year}-",
        )
        payout_ledger = None
        if net_payout > ZERO:
            payout_ledger = MemberLedgerEntry.objects.create(
                member=member,
                entry_type=LedgerEntryType.DIVIDEND_PAYOUT,
                amount=net_payout,
                transaction_date=tx_date,
                recorded_by=paid_by,
                reference_code=payout_receipt,
                description=(
                    f"Annual Dividend Net Payout ({payout_receipt}) — FY {locked_cycle.financial_year} "
                    f"(Gross Ksh {alloc.gross_dividend:,.2f}, Offsets Ksh {actual_loan_offset + actual_share_offset:,.2f})"
                ),
            )

        alloc.agm_over6m_share_deduction = actual_agm_ded
        alloc.loan_arrears_before_offset = live_loan_arrears_total
        alloc.share_arrears_before_offset = live_share_arrears_total
        alloc.loan_arrears_offset = actual_loan_offset
        alloc.share_arrears_offset = actual_share_offset
        alloc.net_payout_amount = net_payout
        alloc.is_paid = True
        alloc.paid_date = tx_date
        alloc.payout_receipt_number = payout_receipt
        alloc.payout_ledger_entry = payout_ledger
        alloc.save()

        tot_agm_ded = _q(tot_agm_ded + actual_agm_ded)
        tot_loan_off = _q(tot_loan_off + actual_loan_offset)
        tot_share_off = _q(tot_share_off + actual_share_offset)
        tot_net = _q(tot_net + net_payout)

        if member.user_id:
            notify_user(
                recipient=member.user,
                category=NotificationCategory.CONTRIBUTION,
                title=f"FY {locked_cycle.financial_year} Annual Dividend Paid ({payout_receipt})",
                message=(
                    f"Gross dividend: Ksh {alloc.gross_dividend:,.2f} | "
                    f"Loan offset: Ksh {actual_loan_offset:,.2f} | "
                    f"Share arrears offset: Ksh {actual_share_offset:,.2f} | "
                    f"AGM >6m share deduction: Ksh {actual_agm_ded:,.2f} | "
                    f"Net cash payout: Ksh {net_payout:,.2f}."
                ),
                link_url=locked_cycle.get_absolute_url(),
            )

    locked_cycle.total_agm_share_deductions = tot_agm_ded
    locked_cycle.total_loan_arrears_offset = tot_loan_off
    locked_cycle.total_share_arrears_offset = tot_share_off
    locked_cycle.total_net_payout = tot_net
    locked_cycle.status = DividendCycleStatus.PAID
    locked_cycle.paid_by = paid_by
    locked_cycle.paid_at = timezone.now()
    locked_cycle.payout_date = tx_date
    locked_cycle.payout_method = payout_method
    locked_cycle.payout_reference = (payout_reference or "").strip()
    locked_cycle.payout_notes = (payout_notes or "").strip()
    locked_cycle.save()

    cycle.refresh_from_db()
    return cycle


# =============================================================================
# 4. Member Dividends Summary (Member Statement Integration)
# =============================================================================


def get_member_dividends_summary(member: Member, *, include_allocations: bool = True) -> dict:
    """Aggregate a member's paid annual dividends, arrears offsets, and net payouts via SQL."""
    qs = DividendAllocation.objects.filter(member=member, is_paid=True)
    agg = qs.aggregate(
        years_cnt=Count("id"),
        gross=Coalesce(Sum("gross_dividend"), ZERO),
        loan_off=Coalesce(Sum("loan_arrears_offset"), ZERO),
        share_off=Coalesce(Sum("share_arrears_offset"), ZERO),
        agm_ded=Coalesce(Sum("agm_over6m_share_deduction"), ZERO),
        net=Coalesce(Sum("net_payout_amount"), ZERO),
    )
    paid_allocs = (
        list(qs.select_related("cycle").order_by("-cycle__financial_year"))
        if include_allocations and agg["years_cnt"]
        else []
    )
    total_loan_offset = _q(agg["loan_off"])
    total_share_offset = _q(agg["share_off"])
    return {
        "allocations": paid_allocs,
        "years_paid_count": int(agg["years_cnt"] or 0),
        "total_gross_dividends": _q(agg["gross"]),
        "total_loan_offsets": total_loan_offset,
        "total_share_offsets": total_share_offset,
        "total_offsets": _q(total_loan_offset + total_share_offset),
        "total_agm_share_deductions": _q(agg["agm_ded"]),
        "total_net_payout": _q(agg["net"]),
    }
