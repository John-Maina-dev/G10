"""
Financial calculation & workflow services for the `contributions` app.

All monetary calculations use `Decimal` (quantized to 2 decimal places) and
read every constitutional amount, window, and threshold dynamically from
`core.ConstitutionSetting` via `core.services`.
"""

import calendar
import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Case, Count, DecimalField, F, Q, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.permissions import can_record_money
from contributions.models import (
    ContributionReceipt,
    EntryShareAccount,
    EntryShareInstallment,
    EntryShareStatus,
    InstallmentStatus,
    InstallmentType,
    LedgerEntryType,
    MemberLedgerEntry,
    MembershipDefaultFlag,
    MonthlyShareContribution,
    MonthlyShareStatus,
    PaymentMethod,
    SHARE_CAPITAL_ENTRY_TYPES,
    WelfareContribution,
    WelfareStatus,
)
from core.constants import ConstitutionKey, GROUP_FORMATION_DATE
from core.services import get_decimal_setting, get_int_setting
from members.models import Member, MemberStatus, MembershipType

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")


def _q(amount: Decimal) -> Decimal:
    """Quantize a Decimal cleanly to 2 decimal places."""
    return Decimal(amount).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


# =============================================================================
# Calendar & Installment Schedule Math
# =============================================================================


def month_end_date(year: int, month: int) -> date:
    """Return the last calendar day of `(year, month)`."""
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, last_day)


def add_months(source_date: date, months: int) -> date:
    """Add `months` calendar months to `source_date`, clamping day to month end."""
    zero_based_month = (source_date.month - 1) + months
    target_year = source_date.year + (zero_based_month // 12)
    target_month = (zero_based_month % 12) + 1
    max_day = calendar.monthrange(target_year, target_month)[1]
    return date(target_year, target_month, min(source_date.day, max_day))


def subtract_months(source_date: date, months: int) -> date:
    """Subtract `months` calendar months from `source_date`, clamping day to month end."""
    return add_months(source_date, -months)


def split_amount_into_installments(total: Decimal, count: int) -> list[Decimal]:
    """
    Split `total` into `count` Decimal installments whose sum equals `total` exactly.

    Any rounding remainder cent(s) are placed on the final installment.
    """
    total = _q(total)
    if count <= 0:
        raise ValidationError("Installment count must be at least 1.")
    if total <= ZERO:
        return [ZERO] * count

    base = (total / Decimal(count)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    parts = [base] * count
    diff = total - sum(parts, ZERO)
    parts[-1] = _q(parts[-1] + diff)
    return parts


# =============================================================================
# Entry Share Schedule (Founding 100k / 3 mo; Joining 200k deposit + 300k / 5 mo)
# =============================================================================


@transaction.atomic
def ensure_entry_share_schedule(member: Member, as_of_date: date | None = None) -> EntryShareAccount:
    """
    Idempotently create a member's `EntryShareAccount` and `EntryShareInstallment` schedule
    reading every amount and deadline dynamically from `ConstitutionSetting`.

    - Founding member: total `FOUNDING_ENTRY_SHARE` across `FOUNDING_ENTRY_SHARE_MONTHS`
      starting from group formation (`28 April 2019`).
    - Joining member: `JOINING_CASH_DEPOSIT` (Installment #0, due on `date_joined`) plus
      balance (`JOINING_ENTRY_SHARE - JOINING_CASH_DEPOSIT`) across `JOINING_BALANCE_MONTHS`
      monthly installments (#1..#N).
    """
    existing = EntryShareAccount.objects.filter(member=member).first()
    if existing is not None:
        return existing

    today = as_of_date or timezone.localdate()

    if member.membership_type == MembershipType.FOUNDING:
        total_required = _q(get_decimal_setting(ConstitutionKey.FOUNDING_ENTRY_SHARE))
        required_deposit = ZERO
        balance_required = total_required
        months = get_int_setting(ConstitutionKey.FOUNDING_ENTRY_SHARE_MONTHS)
        start_date = GROUP_FORMATION_DATE
        due_date = add_months(start_date, months)
    else:
        total_required = _q(get_decimal_setting(ConstitutionKey.JOINING_ENTRY_SHARE))
        required_deposit = _q(get_decimal_setting(ConstitutionKey.JOINING_CASH_DEPOSIT))
        # Derive balance consistently even if joining entry share or deposit is amended
        balance_required = _q(max(ZERO, total_required - required_deposit))
        months = get_int_setting(ConstitutionKey.JOINING_BALANCE_MONTHS)
        start_date = member.date_joined
        due_date = add_months(start_date, months)

    account = EntryShareAccount.objects.create(
        member=member,
        membership_type=member.membership_type,
        total_required=total_required,
        required_deposit=required_deposit,
        balance_required=balance_required,
        start_date=start_date,
        due_date=due_date,
    )

    installments: list[EntryShareInstallment] = []
    if required_deposit > ZERO:
        dep_status = InstallmentStatus.OVERDUE if today > start_date else InstallmentStatus.PENDING
        installments.append(
            EntryShareInstallment(
                entry_account=account,
                installment_number=0,
                installment_type=InstallmentType.DEPOSIT,
                due_date=start_date,
                amount_due=required_deposit,
                status=dep_status,
            )
        )

    if balance_required > ZERO and months > 0:
        parts = split_amount_into_installments(balance_required, months)
        for idx, part_amount in enumerate(parts, start=1):
            inst_due = add_months(start_date, idx)
            inst_status = InstallmentStatus.OVERDUE if today > inst_due else InstallmentStatus.PENDING
            installments.append(
                EntryShareInstallment(
                    entry_account=account,
                    installment_number=idx,
                    installment_type=InstallmentType.INSTALLMENT,
                    due_date=inst_due,
                    amount_due=part_amount,
                    status=inst_status,
                )
            )

    EntryShareInstallment.objects.bulk_create(installments)
    account.refresh_status(as_of_date=today)
    account.save(update_fields=["status", "updated_at"])
    return account


# =============================================================================
# Monthly Share (15k) & Welfare (1.5k) Obligation Generation
# =============================================================================


@transaction.atomic
def ensure_monthly_obligations(
    year: int,
    month: int,
    member: Member | None = None,
) -> tuple[int, int]:
    """
    Idempotently generate `MonthlyShareContribution` and `WelfareContribution`
    obligations for `(year, month)` using live `ConstitutionSetting` values.

    Returns `(shares_created, welfare_created)`.
    """
    due = month_end_date(year, month)
    share_amount = _q(get_decimal_setting(ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION))
    welfare_amount = _q(get_decimal_setting(ConstitutionKey.MONTHLY_WELFARE_CONTRIBUTION))

    if member is not None:
        members = [member]
    else:
        members = list(
            Member.objects.filter(
                status=MemberStatus.ACTIVE,
                date_joined__lte=due,
            )
        )

    shares_created = 0
    welfare_created = 0
    for m in members:
        _, s_created = MonthlyShareContribution.objects.get_or_create(
            member=m,
            year=year,
            month=month,
            defaults={
                "due_date": due,
                "amount_due": share_amount,
            },
        )
        if s_created:
            shares_created += 1

        _, w_created = WelfareContribution.objects.get_or_create(
            member=m,
            year=year,
            month=month,
            defaults={
                "due_date": due,
                "amount_due": welfare_amount,
            },
        )
        if w_created:
            welfare_created += 1

    return shares_created, welfare_created


# =============================================================================
# Receipt Numbering & Treasurer Payment Recording
# =============================================================================


def generate_next_receipt_number(receipt_date: date) -> str:
    """
    Generate sequential yearly Treasurer receipt numbers: `G10-RCT-YYYY-0001`.

    Automatically continues after the highest imported or custom paper receipt number
    and honors `SystemSetting.next_receipt_number` so imported numbers never collide.
    """
    prefix = f"G10-RCT-{receipt_date.year}-"
    existing_numbers = ContributionReceipt.objects.select_for_update().filter(
        receipt_number__startswith=prefix
    ).values_list("receipt_number", flat=True)

    max_seq = 0
    for code in existing_numbers:
        match = re.search(r"(\d+)$", code or "")
        if match:
            max_seq = max(max_seq, int(match.group(1)))

    # Also honor SystemSetting.next_receipt_number floor (updated on historical imports/custom receipts)
    try:
        from core.system_settings_models import SystemSetting

        floor_seq = max(1, int(SystemSetting.get_solo().next_receipt_number or 1))
    except Exception:
        floor_seq = 1

    next_seq = max(max_seq + 1, floor_seq)
    return f"{prefix}{next_seq:04d}"


@transaction.atomic
def record_contribution_payment(
    *,
    member: Member,
    recorded_by,
    payment_date: date | None = None,
    payment_method: str = PaymentMethod.BANK_DEPOSIT,
    payment_reference: str = "",
    period_year: int | None = None,
    period_month: int | None = None,
    entry_share_amount: Decimal = ZERO,
    monthly_share_amount: Decimal = ZERO,
    welfare_amount: Decimal = ZERO,
    penalty_amount: Decimal = ZERO,
    notes: str = "",
    allow_automated_mpesa: bool = False,
    custom_receipt_number: str = "",
    is_backdated: bool = False,
    backdate_reason: str = "",
) -> ContributionReceipt:
    """
    Record a member's contribution payment, update schedules/obligations, write
    immutable `MemberLedgerEntry` rows, and issue a numbered `ContributionReceipt`.

    STRICT RBAC: Only the Treasurer (`can_record_money(recorded_by)`) may invoke this
    (unless `allow_automated_mpesa=True` from the verified Daraja callback processor).
    Supports optional `is_backdated=True` (marked `BACKDATED`, audited, preserves original
    `custom_receipt_number` and advances the receipt sequence cleanly).
    """
    from core.audit import record_audit_event
    from core.constants import RecordSource
    from core.migration_guard import assert_date_not_locked_by_finalized_migration
    from core.models import AuditCategory

    if not allow_automated_mpesa and not can_record_money(recorded_by):
        raise PermissionDenied("Only the Treasurer is permitted to record money.")

    tx_date = payment_date or timezone.localdate()
    assert_date_not_locked_by_finalized_migration(tx_date)

    cleaned_backdate_reason = (backdate_reason or "").strip()
    if is_backdated and len(cleaned_backdate_reason) < 5:
        raise ValidationError(
            {"backdate_reason": "Provide a clear reason for this backdated entry (at least 5 characters)."}
        )

    cleaned_custom_receipt = (custom_receipt_number or "").strip().upper()
    if cleaned_custom_receipt:
        if ContributionReceipt.objects.filter(receipt_number=cleaned_custom_receipt).exists():
            raise ValidationError(
                {
                    "original_receipt_number": (
                        f"Receipt number '{cleaned_custom_receipt}' already exists. Receipt numbers must be unique."
                    )
                }
            )
    source_tag = RecordSource.BACKDATED if is_backdated else RecordSource.LIVE

    year = period_year or tx_date.year
    month = period_month or tx_date.month

    entry_share_amount = _q(entry_share_amount or ZERO)
    monthly_share_amount = _q(monthly_share_amount or ZERO)
    welfare_amount = _q(welfare_amount or ZERO)
    penalty_amount = _q(penalty_amount or ZERO)

    for field_name, amt in (
        ("entry_share_amount", entry_share_amount),
        ("monthly_share_amount", monthly_share_amount),
        ("welfare_amount", welfare_amount),
        ("penalty_amount", penalty_amount),
    ):
        if amt < ZERO:
            raise ValidationError({field_name: "Payment amount cannot be negative."})

    total_amount = _q(entry_share_amount + monthly_share_amount + welfare_amount + penalty_amount)
    if total_amount <= ZERO:
        raise ValidationError("Enter at least one positive contribution amount to record.")

    # Pre-validate entry share cap before creating receipt
    entry_account = None
    if entry_share_amount > ZERO:
        entry_account = ensure_entry_share_schedule(member, as_of_date=tx_date)
        if entry_share_amount > entry_account.balance_outstanding:
            raise ValidationError(
                {
                    "entry_share_amount": (
                        f"Payment (Ksh {entry_share_amount:,.2f}) exceeds remaining entry share "
                        f"balance (Ksh {entry_account.balance_outstanding:,.2f})."
                    )
                }
            )

    # Pre-validate penalty cap before creating receipt
    monthly_obligation = None
    if monthly_share_amount > ZERO or penalty_amount > ZERO:
        ensure_monthly_obligations(year, month, member=member)
        monthly_obligation = MonthlyShareContribution.objects.select_for_update().get(
            member=member, year=year, month=month
        )
        if penalty_amount > ZERO and penalty_amount > monthly_obligation.penalty_arrears:
            raise ValidationError(
                {
                    "penalty_amount": (
                        f"Penalty payment (Ksh {penalty_amount:,.2f}) exceeds unpaid penalty "
                        f"for {monthly_obligation.period_label} (Ksh {monthly_obligation.penalty_arrears:,.2f})."
                    )
                }
            )

    final_receipt_no = cleaned_custom_receipt or generate_next_receipt_number(tx_date)
    receipt = ContributionReceipt.objects.create(
        receipt_number=final_receipt_no,
        member=member,
        receipt_date=tx_date,
        payment_method=payment_method,
        payment_reference=(payment_reference or "").strip(),
        total_amount=total_amount,
        issued_by=recorded_by,
        notes=(notes or "").strip(),
        data_source=source_tag,
        backdate_reason=cleaned_backdate_reason[:255],
    )
    if cleaned_custom_receipt:
        m_seq = re.search(r"(\d+)$", cleaned_custom_receipt)
        if m_seq:
            from core.system_settings_models import SystemSetting

            cfg = SystemSetting.get_solo()
            seq_num = int(m_seq.group(1))
            if seq_num + 1 > (cfg.next_receipt_number or 1):
                cfg.next_receipt_number = seq_num + 1
                cfg.save(update_fields=["next_receipt_number"])

    # 1. Allocate Entry Share payment across Deposit (#0) then Installments (#1..#N)
    if entry_share_amount > ZERO and entry_account is not None:
        remaining = entry_share_amount
        installments = list(
            entry_account.installments.select_for_update().order_by("installment_number")
        )
        for inst in installments:
            if remaining <= ZERO:
                break
            need = inst.balance_remaining
            if need <= ZERO:
                continue
            applied = min(remaining, need)
            inst.amount_paid = _q(inst.amount_paid + applied)
            inst.paid_date = tx_date
            inst.refresh_status(as_of_date=tx_date)
            inst.save()

            is_deposit = inst.installment_type == InstallmentType.DEPOSIT
            MemberLedgerEntry.objects.create(
                member=member,
                receipt=receipt,
                entry_type=(
                    LedgerEntryType.ENTRY_SHARE_DEPOSIT
                    if is_deposit
                    else LedgerEntryType.ENTRY_SHARE_INSTALLMENT
                ),
                amount=applied,
                transaction_date=tx_date,
                entry_installment=inst,
                recorded_by=recorded_by,
                description=(
                    "Entry Share — Cash Deposit"
                    if is_deposit
                    else f"Entry Share — Installment #{inst.installment_number}"
                ),
            )
            remaining = _q(remaining - applied)

        entry_account.refresh_status(as_of_date=tx_date)
        entry_account.save()

    # 2. Allocate Monthly Share Contribution
    if monthly_share_amount > ZERO and monthly_obligation is not None:
        monthly_obligation.amount_paid = _q(monthly_obligation.amount_paid + monthly_share_amount)
        monthly_obligation.paid_date = tx_date
        if monthly_obligation.amount_paid >= monthly_obligation.amount_due:
            monthly_obligation.status = MonthlyShareStatus.PAID
        elif monthly_obligation.status != MonthlyShareStatus.DEFAULTED:
            monthly_obligation.status = MonthlyShareStatus.PARTIAL
        monthly_obligation.save()

        MemberLedgerEntry.objects.create(
            member=member,
            receipt=receipt,
            entry_type=LedgerEntryType.MONTHLY_SHARE,
            amount=monthly_share_amount,
            transaction_date=tx_date,
            period_year=year,
            period_month=month,
            monthly_share=monthly_obligation,
            recorded_by=recorded_by,
            description=f"Monthly Share Contribution ({monthly_obligation.period_label})",
        )

    # 3. Allocate Default Penalty Payment
    if penalty_amount > ZERO and monthly_obligation is not None:
        monthly_obligation.penalty_paid = _q(monthly_obligation.penalty_paid + penalty_amount)
        monthly_obligation.save()

        MemberLedgerEntry.objects.create(
            member=member,
            receipt=receipt,
            entry_type=LedgerEntryType.DEFAULT_PENALTY_PAYMENT,
            amount=penalty_amount,
            transaction_date=tx_date,
            period_year=year,
            period_month=month,
            monthly_share=monthly_obligation,
            recorded_by=recorded_by,
            description=f"Monthly Share Default Penalty Payment ({monthly_obligation.period_label})",
        )

    # 4. Allocate Monthly Welfare Contribution
    if welfare_amount > ZERO:
        ensure_monthly_obligations(year, month, member=member)
        welfare_obligation = WelfareContribution.objects.select_for_update().get(
            member=member, year=year, month=month
        )
        welfare_obligation.amount_paid = _q(welfare_obligation.amount_paid + welfare_amount)
        welfare_obligation.paid_date = tx_date
        if welfare_obligation.amount_paid >= welfare_obligation.amount_due:
            welfare_obligation.status = WelfareStatus.PAID
        else:
            welfare_obligation.status = WelfareStatus.PARTIAL
        welfare_obligation.save()

        MemberLedgerEntry.objects.create(
            member=member,
            receipt=receipt,
            entry_type=LedgerEntryType.WELFARE,
            amount=welfare_amount,
            transaction_date=tx_date,
            period_year=year,
            period_month=month,
            welfare_contribution=welfare_obligation,
            recorded_by=recorded_by,
            description=f"Monthly Welfare Contribution ({welfare_obligation.period_label})",
        )

    if is_backdated:
        MemberLedgerEntry.objects.filter(receipt=receipt).update(
            data_source=RecordSource.BACKDATED,
            backdate_reason=cleaned_backdate_reason[:255],
        )
        record_audit_event(
            category=AuditCategory.FINANCIAL,
            action="BACKDATED_ENTRY_RECORDED",
            actor=recorded_by,
            target=receipt,
            summary=(
                f"Backdated contribution receipt {receipt.receipt_number} for {member.member_number} "
                f"(date: {tx_date}, amount: Ksh {total_amount:,.2f}). Reason: {cleaned_backdate_reason}"
            )[:255],
            metadata={
                "receipt_number": receipt.receipt_number,
                "payment_date": str(tx_date),
                "amount": str(total_amount),
                "reason": cleaned_backdate_reason,
            },
        )

    # Re-evaluate 3-month missed flag in case arrears were cleared
    evaluate_member_default_flag(member, as_of_date=tx_date, resolved_by=recorded_by)
    return receipt


# =============================================================================
# Automatic Month-End Default Penalties (Ksh 2,000) & 3-Month Missed Flag
# =============================================================================


@transaction.atomic
def evaluate_member_default_flag(
    member: Member,
    as_of_date: date | None = None,
    resolved_by=None,
) -> MembershipDefaultFlag | None:
    """
    Evaluate whether a member has missed the constitutional threshold of monthly
    share contributions (`SHARE_DEFAULT_EXPULSION_MONTHS`, default 3) without valid reason.

    - Raises or updates an active `MembershipDefaultFlag` once missed months >= threshold.
    - Automatically resolves any active flag if unpaid defaulted months drop below threshold.
    """
    today = as_of_date or timezone.localdate()
    threshold = get_int_setting(ConstitutionKey.SHARE_DEFAULT_EXPULSION_MONTHS)

    missed_qs = list(
        MonthlyShareContribution.objects.filter(
            member=member,
            due_date__lt=today,
            valid_reason_excuse=False,
        )
        .exclude(status=MonthlyShareStatus.EXCUSED)
        .order_by("year", "month")
    )
    missed = [obs for obs in missed_qs if obs.amount_paid < obs.amount_due]
    active_flag = MembershipDefaultFlag.objects.filter(member=member, is_active=True).first()

    if len(missed) >= threshold:
        periods_csv = ", ".join(obs.period_code for obs in missed)
        total_share_arrears = sum((obs.share_arrears for obs in missed), ZERO)
        total_penalty_arrears = sum((obs.penalty_arrears for obs in missed), ZERO)

        if active_flag is not None:
            active_flag.missed_months_count = len(missed)
            active_flag.missed_periods = periods_csv
            active_flag.total_share_arrears = _q(total_share_arrears)
            active_flag.total_penalty_arrears = _q(total_penalty_arrears)
            active_flag.save()
            return active_flag

        return MembershipDefaultFlag.objects.create(
            member=member,
            missed_months_count=len(missed),
            missed_periods=periods_csv,
            total_share_arrears=_q(total_share_arrears),
            total_penalty_arrears=_q(total_penalty_arrears),
            is_active=True,
        )

    if active_flag is not None:
        active_flag.is_active = False
        active_flag.resolved_at = timezone.now()
        active_flag.resolved_by = resolved_by
        active_flag.resolution_note = (
            f"Automatically resolved: missed unexcused months dropped to {len(missed)} "
            f"(below constitutional threshold of {threshold})."
        )
        active_flag.save()
    return None


@transaction.atomic
def process_month_end_defaults(
    as_of_date: date | None = None,
    recorded_by=None,
) -> dict[str, int]:
    """
    Assess all past-due obligations after month end (`due_date < as_of_date`):
    1. Automatically applies `FINE_MONTHLY_SHARE_DEFAULT` (default Ksh 2,000.00) to
       every unpaid/partially paid, unexcused `MonthlyShareContribution` once past month end,
       recording a `DEFAULT_PENALTY_CHARGE` ledger entry.
    2. Marks overdue `WelfareContribution` and `EntryShareInstallment` / `EntryShareAccount`.
    3. Raises/updates automatic `MembershipDefaultFlag` when a member has missed >= 3 months.

    Strictly skipped during Data Migration Mode, and never applies automatic penalties to
    historical obligations with `due_date <= migration_go_live_date`.
    """
    from core.migration_guard import get_migration_go_live_date, is_migration_mode_active

    if is_migration_mode_active():
        return {
            "penalties_applied": 0,
            "welfare_marked_overdue": 0,
            "active_default_flags": 0,
            "skipped_migration_mode": True,
        }

    today = as_of_date or timezone.localdate()
    go_live_date = get_migration_go_live_date()
    default_fine = _q(get_decimal_setting(ConstitutionKey.FINE_MONTHLY_SHARE_DEFAULT))

    penalties_applied = 0
    affected_member_ids: set[int] = set()

    # 1. Assess monthly share defaults strictly after month end (`due_date < today`)
    past_due_shares = (
        MonthlyShareContribution.objects.select_for_update()
        .select_related("member")
        .filter(
            due_date__lt=today,
            valid_reason_excuse=False,
        )
        .exclude(status__in=[MonthlyShareStatus.PAID, MonthlyShareStatus.EXCUSED])
    )
    if go_live_date is not None:
        past_due_shares = past_due_shares.filter(due_date__gt=go_live_date)
    for obs in past_due_shares:
        if obs.amount_paid >= obs.amount_due:
            obs.status = MonthlyShareStatus.PAID
            obs.save(update_fields=["status", "updated_at"])
            continue

        affected_member_ids.add(obs.member_id)
        if obs.penalty_applied_at is None:
            obs.status = MonthlyShareStatus.DEFAULTED
            obs.penalty_amount = default_fine
            obs.penalty_applied_at = timezone.now()
            obs.save(update_fields=["status", "penalty_amount", "penalty_applied_at", "updated_at"])

            MemberLedgerEntry.objects.create(
                member=obs.member,
                entry_type=LedgerEntryType.DEFAULT_PENALTY_CHARGE,
                amount=default_fine,
                transaction_date=today,
                period_year=obs.year,
                period_month=obs.month,
                monthly_share=obs,
                recorded_by=recorded_by,
                description=(
                    f"Auto default penalty for missed monthly share ({obs.period_label})"
                ),
            )
            penalties_applied += 1
        elif obs.status != MonthlyShareStatus.DEFAULTED:
            obs.status = MonthlyShareStatus.DEFAULTED
            obs.save(update_fields=["status", "updated_at"])

    # 2. Mark past-due unpaid welfare obligations overdue
    welfare_overdue_count = 0
    for w in WelfareContribution.objects.filter(due_date__lt=today).exclude(
        status__in=[WelfareStatus.PAID, WelfareStatus.OVERDUE]
    ):
        if w.amount_paid < w.amount_due:
            w.status = WelfareStatus.OVERDUE
            w.save(update_fields=["status", "updated_at"])
            welfare_overdue_count += 1

    # 3. Refresh past-due entry share installments & accounts
    for inst in EntryShareInstallment.objects.select_related("entry_account").filter(
        due_date__lt=today
    ).exclude(status=InstallmentStatus.PAID):
        prev = inst.status
        if inst.refresh_status(as_of_date=today) != prev:
            inst.save(update_fields=["status"])
            inst.entry_account.refresh_status(as_of_date=today)
            inst.entry_account.save(update_fields=["status", "updated_at"])

    # 4. Evaluate 3-month default flags across active/affected members
    flags_active = 0
    eval_members = Member.objects.filter(
        status=MemberStatus.ACTIVE
    ) | Member.objects.filter(pk__in=affected_member_ids)
    for member in eval_members.distinct():
        flag = evaluate_member_default_flag(member, as_of_date=today, resolved_by=recorded_by)
        if flag and flag.is_active:
            flags_active += 1

    return {
        "penalties_applied": penalties_applied,
        "welfare_marked_overdue": welfare_overdue_count,
        "active_default_flags": flags_active,
    }


@transaction.atomic
def excuse_monthly_share_obligation(
    obligation: MonthlyShareContribution,
    excuse_note: str,
    excused_by,
    as_of_date: date | None = None,
) -> MonthlyShareContribution:
    """
    Mark a monthly share obligation as excused for a valid reason, waiving any
    unpaid default penalty and re-evaluating the member's 3-month default flag.
    """
    obligation.valid_reason_excuse = True
    obligation.excuse_note = (excuse_note or "").strip()
    if obligation.amount_paid < obligation.amount_due:
        obligation.status = MonthlyShareStatus.EXCUSED
    # Waive unpaid portion of penalty if previously assessed
    if obligation.penalty_amount > obligation.penalty_paid:
        obligation.penalty_amount = obligation.penalty_paid
    obligation.save()

    evaluate_member_default_flag(
        obligation.member,
        as_of_date=as_of_date or timezone.localdate(),
        resolved_by=excused_by,
    )
    return obligation


# =============================================================================
# Share Totals & "Shares Backdated Three Months" Calculator (Used by Loans!)
# =============================================================================


def get_member_total_shares(member: Member, as_of_date: date | None = None) -> Decimal:
    """
    Compute a member's total Share Capital as of `as_of_date` (inclusive).

    Includes Entry Share deposits, Entry Share installments, Monthly Shares,
    and Share Adjustments. Strictly excludes Welfare and Default Penalties.
    """
    qs = MemberLedgerEntry.objects.filter(
        member=member,
        entry_type__in=SHARE_CAPITAL_ENTRY_TYPES,
    )
    if as_of_date is not None:
        qs = qs.filter(transaction_date__lte=as_of_date)

    total = qs.aggregate(total=Sum("amount"))["total"] or ZERO
    return _q(total)


def get_member_shares_backdated_three_months(
    member: Member,
    as_of_date: date | None = None,
    months: int | None = None,
) -> Decimal:
    """
    Constitutional loan-eligibility calculator:
    Computes a member's total shares backdated by `LOAN_BACKDATE_MONTHS` (default: 3 months)
    from `as_of_date` (defaults to today in `Africa/Nairobi`).

    Example: on 2026-06-15 with 3-month backdate, sums all share ledger entries
    with `transaction_date <= 2026-03-15`.
    """
    reference_date = as_of_date or timezone.localdate()
    backdate_months = (
        months
        if months is not None
        else get_int_setting(ConstitutionKey.LOAN_BACKDATE_MONTHS)
    )
    cutoff_date = subtract_months(reference_date, backdate_months)
    return get_member_total_shares(member, as_of_date=cutoff_date)


# Clean alias for cross-app readability (e.g. `loans` module)
calculate_backdated_shares = get_member_shares_backdated_three_months


def get_member_backdated_shares_details(
    member: Member,
    as_of_date: date | None = None,
    months: int | None = None,
) -> dict:
    """Return full details of a member's current and backdated share balances in a single SQL query."""
    reference_date = as_of_date or timezone.localdate()
    backdate_months = (
        months
        if months is not None
        else get_int_setting(ConstitutionKey.LOAN_BACKDATE_MONTHS)
    )
    cutoff_date = subtract_months(reference_date, backdate_months)
    agg = MemberLedgerEntry.objects.filter(
        member=member,
        entry_type__in=SHARE_CAPITAL_ENTRY_TYPES,
        transaction_date__lte=reference_date,
    ).aggregate(
        total=Coalesce(Sum("amount"), ZERO),
        backdated=Coalesce(
            Sum("amount", filter=Q(transaction_date__lte=cutoff_date)),
            ZERO,
        ),
    )
    return {
        "as_of_date": reference_date,
        "backdate_months": backdate_months,
        "cutoff_date": cutoff_date,
        "total_shares": _q(agg["total"]),
        "backdated_shares": _q(agg["backdated"]),
    }


def get_member_contributions_summary(
    member: Member,
    as_of_date: date | None = None,
) -> dict:
    """Aggregate complete Decimal contribution, arrears, and flag summary via SQL aggregations."""
    today = as_of_date or timezone.localdate()
    backdate_info = get_member_backdated_shares_details(member, as_of_date=today)

    entry_account = EntryShareAccount.objects.filter(member=member).first()
    entry_required = entry_account.total_required if entry_account else member.entry_share_required
    entry_paid = entry_account.amount_paid if entry_account else ZERO
    entry_balance = entry_account.balance_outstanding if entry_account else entry_required

    money_field = DecimalField(max_digits=14, decimal_places=2)
    monthly_agg = MonthlyShareContribution.objects.filter(member=member).aggregate(
        shares_paid=Coalesce(Sum("amount_paid"), ZERO),
        share_arrears=Coalesce(
            Sum(
                Case(
                    When(
                        due_date__lt=today,
                        valid_reason_excuse=False,
                        amount_due__gt=F("amount_paid"),
                        then=F("amount_due") - F("amount_paid"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        ),
        penalties_charged=Coalesce(Sum("penalty_amount"), ZERO),
        penalties_paid=Coalesce(Sum("penalty_paid"), ZERO),
        penalty_arrears=Coalesce(
            Sum(
                Case(
                    When(
                        penalty_amount__gt=F("penalty_paid"),
                        then=F("penalty_amount") - F("penalty_paid"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        ),
        missed_months=Count(
            "id",
            filter=Q(
                due_date__lt=today,
                valid_reason_excuse=False,
                amount_paid__lt=F("amount_due"),
            ),
        ),
    )

    welfare_agg = WelfareContribution.objects.filter(member=member).aggregate(
        welfare_paid=Coalesce(Sum("amount_paid"), ZERO),
        welfare_arrears=Coalesce(
            Sum(
                Case(
                    When(
                        due_date__lt=today,
                        amount_due__gt=F("amount_paid"),
                        then=F("amount_due") - F("amount_paid"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        ),
    )

    active_flag = MembershipDefaultFlag.objects.filter(member=member, is_active=True).first()

    monthly_share_arrears = _q(monthly_agg["share_arrears"])
    welfare_arrears = _q(welfare_agg["welfare_arrears"])
    penalty_arrears = _q(monthly_agg["penalty_arrears"])

    return {
        "total_shares": backdate_info["total_shares"],
        "backdated_shares": backdate_info["backdated_shares"],
        "backdate_cutoff_date": backdate_info["cutoff_date"],
        "backdate_months": backdate_info["backdate_months"],
        "entry_account": entry_account,
        "entry_share_required": _q(entry_required),
        "entry_share_paid": _q(entry_paid),
        "entry_share_balance": _q(entry_balance),
        "monthly_shares_paid": _q(monthly_agg["shares_paid"]),
        "monthly_share_arrears": monthly_share_arrears,
        "welfare_paid": _q(welfare_agg["welfare_paid"]),
        "welfare_arrears": welfare_arrears,
        "penalties_charged": _q(monthly_agg["penalties_charged"]),
        "penalties_paid": _q(monthly_agg["penalties_paid"]),
        "penalty_arrears": penalty_arrears,
        "total_arrears": _q(monthly_share_arrears + welfare_arrears + penalty_arrears),
        "missed_months_count": int(monthly_agg["missed_months"] or 0),
        "active_default_flag": active_flag,
    }


def get_group_contributions_totals(as_of_date: date | None = None) -> dict:
    """Aggregate group-wide share capital, welfare pool, arrears, and active default flags via SQL."""
    today = as_of_date or timezone.localdate()
    money_field = DecimalField(max_digits=14, decimal_places=2)

    ledger_agg = MemberLedgerEntry.objects.aggregate(
        total_shares=Coalesce(
            Sum("amount", filter=Q(entry_type__in=SHARE_CAPITAL_ENTRY_TYPES)),
            ZERO,
        ),
        total_welfare=Coalesce(
            Sum("amount", filter=Q(entry_type=LedgerEntryType.WELFARE)),
            ZERO,
        ),
    )

    share_arr_agg = MonthlyShareContribution.objects.filter(due_date__lt=today).aggregate(
        share_arrears=Coalesce(
            Sum(
                Case(
                    When(
                        valid_reason_excuse=False,
                        amount_due__gt=F("amount_paid"),
                        then=F("amount_due") - F("amount_paid"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        ),
        penalty_arrears=Coalesce(
            Sum(
                Case(
                    When(
                        penalty_amount__gt=F("penalty_paid"),
                        then=F("penalty_amount") - F("penalty_paid"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        ),
    )

    welfare_arrears = WelfareContribution.objects.filter(due_date__lt=today).aggregate(
        total=Coalesce(
            Sum(
                Case(
                    When(
                        amount_due__gt=F("amount_paid"),
                        then=F("amount_due") - F("amount_paid"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        )
    )["total"]

    active_flags_count = MembershipDefaultFlag.objects.filter(is_active=True).count()
    share_arrears = _q(share_arr_agg["share_arrears"])
    penalty_arrears = _q(share_arr_agg["penalty_arrears"])
    welfare_arrears = _q(welfare_arrears)

    return {
        "total_share_capital": _q(ledger_agg["total_shares"]),
        "total_welfare_collected": _q(ledger_agg["total_welfare"]),
        "total_share_arrears": share_arrears,
        "total_penalty_arrears": penalty_arrears,
        "total_welfare_arrears": welfare_arrears,
        "total_arrears": _q(share_arrears + penalty_arrears + welfare_arrears),
        "active_flags_count": active_flags_count,
    }

