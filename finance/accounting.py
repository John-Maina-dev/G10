"""
Double-Entry General Ledger, Chart of Accounts, 3-of-4 I&M Bank Signatory Vouchers,
Petty Cash Imprest, General Income & Expenses, Bank Reconciliation, and
Annual Financial Report services for G-10 Self Help Group.

All monetary arithmetic strictly uses `Decimal` quantized to 2 decimal places.
"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, ProgrammingError, transaction
from django.db.models import Sum
from django.utils import timezone

from accounts.models import User, UserRole
from accounts.permissions import (
    can_enact_governance_votes,
    can_record_money,
)
from contributions.models import PaymentMethod
from core.constants import ConstitutionKey, RecordSource
from core.migration_guard import assert_date_not_locked_by_finalized_migration
from core.models import NotificationCategory
from core.notifications import notify_users
from core.services import get_int_setting, get_text_setting
from finance.accounting_models import (
    AccountType,
    BankReconciliation,
    BankReconciliationItem,
    BankReconciliationItemType,
    BankReconciliationStatus,
    GLAccount,
    GLAccountCode,
    JournalEntry,
    JournalLine,
    MainBankSignatory,
    NormalBalance,
    OperatingTransaction,
    OperatingTransactionType,
    PaymentVoucher,
    PaymentVoucherApproval,
    PaymentVoucherStatus,
    PettyCashTransaction,
    PettyCashType,
    SignatorySeat,
    VoucherApprovalDecision,
)
from members.models import Member

ZERO = Decimal("0.00")
TWO_PLACES = Decimal("0.01")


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
# 1. Chart of Accounts Seed & Double-Entry General Ledger Engine
# =============================================================================


@dataclass(frozen=True)
class GLAccountSeed:
    code: str
    name: str
    account_type: str
    normal_balance: str
    is_bank_account: bool = False
    description: str = ""


DEFAULT_CHART_OF_ACCOUNTS: tuple[GLAccountSeed, ...] = (
    # Assets (1000s)
    GLAccountSeed(
        GLAccountCode.MAIN_BANK,
        "Main Bank Account — I&M Bank Kitale",
        AccountType.ASSET,
        NormalBalance.DEBIT,
        is_bank_account=True,
        description="Official G-10 group main bank account at I&M Bank, Kitale (3-of-4 signatories).",
    ),
    GLAccountSeed(
        GLAccountCode.MPESA_CLEARING,
        "M-Pesa Clearing Account (Paybill / Till)",
        AccountType.ASSET,
        NormalBalance.DEBIT,
        is_bank_account=True,
        description="Clearing account holding incoming M-Pesa STK Push & C2B payments prior to banking into I&M Bank Kitale.",
    ),
    GLAccountSeed(
        GLAccountCode.PROJECT_BANK,
        "Investment Project Bank Account",
        AccountType.ASSET,
        NormalBalance.DEBIT,
        is_bank_account=True,
        description="Dedicated separate project bank account(s) fed from the main bank account.",
    ),
    GLAccountSeed(
        GLAccountCode.PETTY_CASH,
        "Petty Cash Imprest Fund",
        AccountType.ASSET,
        NormalBalance.DEBIT,
        description="Treasurer petty cash float for routine administrative & meeting expenses.",
    ),
    GLAccountSeed(
        GLAccountCode.LOANS_RECEIVABLE,
        "Loans Receivable (Principal)",
        AccountType.ASSET,
        NormalBalance.DEBIT,
        description="Outstanding principal balance across Emergency, Short-Term, and Long-Term member loans.",
    ),
    GLAccountSeed(
        GLAccountCode.WELFARE_ADVANCES_RECEIVABLE,
        "Welfare Advances Receivable",
        AccountType.ASSET,
        NormalBalance.DEBIT,
        description="Refundable welfare payouts advanced to members/families pending Treasurer refund.",
    ),
    # Liabilities (2000s)
    GLAccountSeed(
        GLAccountCode.ACCOUNTS_PAYABLE,
        "Accounts Payable & Accrued Expenses",
        AccountType.LIABILITY,
        NormalBalance.CREDIT,
        description="Short-term supplier bills and accrued group liabilities.",
    ),
    GLAccountSeed(
        GLAccountCode.REFUNDS_PAYABLE,
        "Member Refunds & Dividends Payable",
        AccountType.LIABILITY,
        NormalBalance.CREDIT,
        description="Approved member refunds or dividends awaiting settlement.",
    ),
    GLAccountSeed(
        GLAccountCode.MEMBER_ADVANCES,
        "Member Advance Payments (Unapplied Credit)",
        AccountType.LIABILITY,
        NormalBalance.CREDIT,
        description="Overpayments and advance member credits awaiting future obligation allocation.",
    ),
    # Equity & Member Funds (3000s)
    GLAccountSeed(
        GLAccountCode.MEMBER_SHARE_CAPITAL,
        "Member Share Capital",
        AccountType.EQUITY,
        NormalBalance.CREDIT,
        description="Cumulative founding/joining entry shares and Ksh 15,000 monthly member share contributions.",
    ),
    GLAccountSeed(
        GLAccountCode.INVESTMENT_PROJECT_CAPITAL,
        "Member Investment Project Capital",
        AccountType.EQUITY,
        NormalBalance.CREDIT,
        description="Member Ksh 500,000 investment contributions pooled for group projects.",
    ),
    GLAccountSeed(
        GLAccountCode.WELFARE_FUND,
        "Welfare Fund",
        AccountType.EQUITY,
        NormalBalance.CREDIT,
        description="Dedicated member welfare reserve funded by Ksh 1,500 monthly welfare levies.",
    ),
    GLAccountSeed(
        GLAccountCode.DISTRIBUTIONS_PAID,
        "Dividends & Profit Distributions Paid",
        AccountType.EQUITY,
        NormalBalance.DEBIT,
        description="Contra-equity account recording annual dividends and investment profit distributions paid.",
    ),
    GLAccountSeed(
        GLAccountCode.RETAINED_EARNINGS,
        "Retained Earnings / Accumulated Surplus",
        AccountType.EQUITY,
        NormalBalance.CREDIT,
        description="Undistributed historical net surplus accumulated across prior financial years.",
    ),
    GLAccountSeed(
        GLAccountCode.OPENING_BALANCE_EQUITY,
        "Opening Balance Equity (Data Migration Cut-Over)",
        AccountType.EQUITY,
        NormalBalance.CREDIT,
        description="Offsetting equity clearing account for member, fund, loan, and bank opening balances brought in during Data Migration.",
    ),
    # Income / Revenue (4000s)
    GLAccountSeed(
        GLAccountCode.LOAN_INTEREST_INCOME,
        "Loan Interest Income",
        AccountType.INCOME,
        NormalBalance.CREDIT,
        description="Realized interest collected on Emergency (2%), Short-Term (6%), and Long-Term (15% p.a.) loans.",
    ),
    GLAccountSeed(
        GLAccountCode.LOAN_PROCESSING_FEE_INCOME,
        "Loan Processing Fee Income",
        AccountType.INCOME,
        NormalBalance.CREDIT,
        description="0.5% processing fees earned on Short-Term and Long-Term approved loans.",
    ),
    GLAccountSeed(
        GLAccountCode.PENALTY_AND_FINE_INCOME,
        "Penalty & Fine Income",
        AccountType.INCOME,
        NormalBalance.CREDIT,
        description="5% compounded late loan penalties, Ksh 2,000 monthly share default penalties, and constitutional fines.",
    ),
    GLAccountSeed(
        GLAccountCode.INVESTMENT_PROJECT_INCOME,
        "Investment Project Income",
        AccountType.INCOME,
        NormalBalance.CREDIT,
        description="Rental, property sale, lease, and interest revenue earned on investment projects.",
    ),
    GLAccountSeed(
        GLAccountCode.EXIT_DEDUCTION_INCOME,
        "Exit Deduction / Forfeiture Income",
        AccountType.INCOME,
        NormalBalance.CREDIT,
        description="10% constitutional share deductions retained by the group on resignation or expulsion.",
    ),
    GLAccountSeed(
        GLAccountCode.OTHER_INCOME,
        "Other Operating Income",
        AccountType.INCOME,
        NormalBalance.CREDIT,
        description="Bank deposit interest, grants, and miscellaneous group income.",
    ),
    # Expenses (5000s)
    GLAccountSeed(
        GLAccountCode.ADMIN_MEETING_EXPENSE,
        "Administrative & Meeting Expenses",
        AccountType.EXPENSE,
        NormalBalance.DEBIT,
        description="Regular meeting, AGM venue, hospitality, and stationery expenses.",
    ),
    GLAccountSeed(
        GLAccountCode.BANK_CHARGES_EXPENSE,
        "Bank Charges & Commissions",
        AccountType.EXPENSE,
        NormalBalance.DEBIT,
        description="I&M Bank ledger fees, EFT/RTGS transfer fees, and cheque book charges.",
    ),
    GLAccountSeed(
        GLAccountCode.LEGAL_AUDIT_EXPENSE,
        "Legal, Audit & Statutory Expenses",
        AccountType.EXPENSE,
        NormalBalance.DEBIT,
        description="Registrar of Societies filing fees, lawyer fees, and audit committee costs.",
    ),
    GLAccountSeed(
        GLAccountCode.INVESTMENT_PROJECT_EXPENSE,
        "Investment Project Operating Expenses",
        AccountType.EXPENSE,
        NormalBalance.DEBIT,
        description="Land rates, survey, development, legal, and maintenance costs on investment projects.",
    ),
    GLAccountSeed(
        GLAccountCode.PETTY_CASH_OFFICE_EXPENSE,
        "Petty Cash & General Office Expenses",
        AccountType.EXPENSE,
        NormalBalance.DEBIT,
        description="Routine office, transport, and sundry petty cash disbursements.",
    ),
)


def seed_chart_of_accounts() -> tuple[int, int]:
    """Idempotently seed all default G-10 Chart of Accounts entries."""
    created_count = 0
    try:
        with transaction.atomic():
            for item in DEFAULT_CHART_OF_ACCOUNTS:
                _, created = GLAccount.objects.get_or_create(
                    code=item.code,
                    defaults={
                        "name": item.name,
                        "account_type": item.account_type,
                        "normal_balance": item.normal_balance,
                        "is_bank_account": item.is_bank_account,
                        "is_system_account": True,
                        "is_active": True,
                        "description": item.description,
                    },
                )
                if created:
                    created_count += 1
    except (OperationalError, ProgrammingError):
        return 0, len(DEFAULT_CHART_OF_ACCOUNTS)
    return created_count, len(DEFAULT_CHART_OF_ACCOUNTS)


def get_gl_account(code: str) -> GLAccount:
    """Fetch a `GLAccount` by canonical code, auto-seeding if not yet populated."""
    acct = GLAccount.objects.filter(code=code).first()
    if acct is None:
        seed_chart_of_accounts()
        acct = GLAccount.objects.get(code=code)
    return acct


def bank_account_code_for_payment_method(payment_method: str) -> str:
    """Map a payment method (MPESA, CASH, BANK_DEPOSIT, EFT, etc.) to its canonical GL cash/bank account."""
    if payment_method == PaymentMethod.MPESA:
        return GLAccountCode.MPESA_CLEARING
    if payment_method == PaymentMethod.CASH:
        return GLAccountCode.PETTY_CASH
    return GLAccountCode.MAIN_BANK


@transaction.atomic
def post_journal_entry(
    *,
    entry_date: date,
    description: str,
    lines: list[tuple[str | GLAccount, Decimal, Decimal, str]],
    source_module: str = "finance",
    source_key: str | None = None,
    reference_code: str = "",
    posted_by=None,
    data_source: str = RecordSource.LIVE,
    import_batch_id: int | None = None,
    is_reversal: bool = False,
    reverses_journal: JournalEntry | None = None,
    allow_locked_period: bool = False,
) -> JournalEntry:
    """
    Create a strictly balanced double-entry `JournalEntry` + `JournalLine` rows.

    Each tuple in `lines` is `(account_code_or_obj, debit_amount, credit_amount, memo)`.
    Enforces:
    - Idempotency on `source_key` (returns existing entry if already posted).
    - Post-finalization read-only lock on dates <= `migration_go_live_date` unless `is_reversal=True`.
    - Every line has strictly positive debit XOR positive credit.
    - `sum(debits) == sum(credits) > Decimal("0.00")`.
    """
    if source_key:
        existing = JournalEntry.objects.filter(source_key=source_key).first()
        if existing is not None:
            return existing

    assert_date_not_locked_by_finalized_migration(
        entry_date,
        is_reversal=is_reversal,
        allow_adjustment=allow_locked_period,
    )

    if not lines or len(lines) < 2:
        raise ValidationError("A double-entry journal must contain at least 2 posting lines.")

    prepared_lines: list[tuple[GLAccount, Decimal, Decimal, str]] = []
    total_dr = ZERO
    total_cr = ZERO

    for acct_ref, dr, cr, memo in lines:
        dr_q = _q(dr or ZERO)
        cr_q = _q(cr or ZERO)
        if dr_q < ZERO or cr_q < ZERO:
            raise ValidationError("Journal line debit/credit amounts cannot be negative.")
        if dr_q > ZERO and cr_q > ZERO:
            raise ValidationError("A journal line cannot contain both debit and credit values.")
        if dr_q == ZERO and cr_q == ZERO:
            continue
        acct = acct_ref if isinstance(acct_ref, GLAccount) else get_gl_account(acct_ref)
        prepared_lines.append((acct, dr_q, cr_q, (memo or "")[:255]))
        total_dr = _q(total_dr + dr_q)
        total_cr = _q(total_cr + cr_q)

    if len(prepared_lines) < 2 or total_dr <= ZERO:
        raise ValidationError("Journal entry must have positive balanced debits and credits.")
    if total_dr != total_cr:
        raise ValidationError(
            f"Unbalanced double-entry journal rejected: Debits Ksh {total_dr:,.2f} != Credits Ksh {total_cr:,.2f}."
        )

    entry_no = _next_code(JournalEntry, "entry_number", f"G10-JE-{entry_date.year}-")
    journal = JournalEntry.objects.create(
        entry_number=entry_no,
        entry_date=entry_date,
        description=(description or "")[:255],
        source_module=source_module,
        source_key=source_key,
        reference_code=(reference_code or "")[:60],
        posted_by=posted_by,
        data_source=data_source or RecordSource.LIVE,
        import_batch_id=import_batch_id,
        is_reversal=bool(is_reversal),
        reverses_journal=reverses_journal,
    )
    JournalLine.objects.bulk_create(
        [
            JournalLine(
                journal=journal,
                account=acct,
                debit=dr_q,
                credit=cr_q,
                memo=memo,
            )
            for acct, dr_q, cr_q, memo in prepared_lines
        ]
    )
    return journal


@transaction.atomic
def create_reversal_journal_entry(
    *,
    original_journal: JournalEntry,
    reason: str,
    posted_by,
    reversal_date: date | None = None,
) -> JournalEntry:
    """
    Post an immutable reversing double-entry journal swapping debits and credits of
    `original_journal`. Permitted even after Data Migration finalization locks the
    pre-go-live period read-only.
    """
    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 5:
        raise ValidationError("Provide a clear reversal reason (at least 5 characters).")

    orig_lines = list(original_journal.lines.select_related("account").all())
    if not orig_lines:
        raise ValidationError("Original journal entry has no posting lines to reverse.")

    rev_date = reversal_date or timezone.localdate()
    swapped = [
        (
            ln.account,
            ln.credit,
            ln.debit,
            f"REVERSAL of {original_journal.entry_number}: {ln.memo}"[:255],
        )
        for ln in orig_lines
    ]
    return post_journal_entry(
        entry_date=rev_date,
        description=f"REVERSAL of {original_journal.entry_number} — {cleaned_reason}"[:255],
        lines=swapped,
        source_module="finance_reversal",
        source_key=f"reversal:{original_journal.pk}:{rev_date.isoformat()}:{timezone.now().timestamp():.0f}",
        reference_code=original_journal.entry_number,
        posted_by=posted_by,
        data_source=RecordSource.LIVE,
        is_reversal=True,
        reverses_journal=original_journal,
    )


def get_account_balance(
    account: GLAccount | str,
    *,
    as_of_date: date | None = None,
    start_date: date | None = None,
) -> Decimal:
    """
    Compute the net signed balance of `account` in its natural direction:
    - Debit-normal accounts (Assets, Expenses, Distributions Paid): `Debits - Credits`
    - Credit-normal accounts (Liabilities, Equity, Income): `Credits - Debits`
    """
    acct = account if isinstance(account, GLAccount) else get_gl_account(account)
    qs = JournalLine.objects.filter(account=acct)
    if start_date is not None:
        qs = qs.filter(journal__entry_date__gte=start_date)
    if as_of_date is not None:
        qs = qs.filter(journal__entry_date__lte=as_of_date)

    agg = qs.aggregate(dr=Sum("debit"), cr=Sum("credit"))
    dr = _q(agg["dr"] or ZERO)
    cr = _q(agg["cr"] or ZERO)
    return _q(dr - cr) if acct.is_debit_normal else _q(cr - dr)


def get_account_balances(codes: list[str], *, as_of_date: date | None = None) -> dict[str, Decimal]:
    """Compute signed GL balances for multiple account codes in a SINGLE grouped SQL query."""
    qs = JournalLine.objects.filter(account__code__in=codes)
    if as_of_date is not None:
        qs = qs.filter(journal__entry_date__lte=as_of_date)
    rows = qs.values("account__code", "account__normal_balance").annotate(
        dr=Sum("debit"),
        cr=Sum("credit"),
    )
    balances = {code: ZERO for code in codes}
    for row in rows:
        dr = _q(row["dr"] or ZERO)
        cr = _q(row["cr"] or ZERO)
        is_debit = row["account__normal_balance"] == NormalBalance.DEBIT
        balances[row["account__code"]] = _q(dr - cr) if is_debit else _q(cr - dr)
    return balances


# =============================================================================
# 2. Main I&M Bank Signatories (4 Seats; Any 3 Sign) & Payment-Approval Workflow
# =============================================================================


@transaction.atomic
def appoint_main_bank_signatory(
    *,
    seat: str,
    user: User,
    appointed_by,
    member: Member | None = None,
    bank_mandate_reference: str = "",
    appointed_date: date | None = None,
) -> MainBankSignatory:
    """
    Appoint a signatory to one of the 4 constitutional I&M Bank Kitale main account seats:
    Chairperson, Treasurer, Secretary, and one appointed member.
    """
    if not can_enact_governance_votes(appointed_by):
        raise PermissionDenied(
            "Only the Chairperson or Secretary may appoint Main Bank Account signatories."
        )
    max_sigs = get_int_setting(ConstitutionKey.BANK_MAIN_TOTAL_SIGNATORIES)

    # Enforce strict seat-to-role alignment for officer seats
    seat_role_map = {
        SignatorySeat.CHAIRPERSON: UserRole.CHAIRPERSON,
        SignatorySeat.TREASURER: UserRole.TREASURER,
        SignatorySeat.SECRETARY: UserRole.SECRETARY,
    }
    expected_role = seat_role_map.get(seat)
    if expected_role and user.role != expected_role:
        raise ValidationError(
            f"The {SignatorySeat(seat).label} signatory seat must be held by a user with role "
            f"'{UserRole(expected_role).label}'."
        )

    if MainBankSignatory.objects.filter(seat=seat, is_active=True).exists():
        raise ValidationError(
            f"The {SignatorySeat(seat).label} signatory seat already has an active signatory. "
            f"Deactivate the current holder before appointing a replacement."
        )
    if MainBankSignatory.objects.filter(user=user, is_active=True).exists():
        raise ValidationError(f"{user.display_name} is already an active main bank signatory.")
    if MainBankSignatory.objects.filter(is_active=True).count() >= max_sigs:
        raise ValidationError(
            f"Constitutional limit of {max_sigs} active main bank signatories is already reached."
        )

    linked_member = member or getattr(user, "member_profile", None)
    return MainBankSignatory.objects.create(
        seat=seat,
        user=user,
        member=linked_member,
        bank_mandate_reference=(bank_mandate_reference or "").strip(),
        appointed_date=appointed_date or timezone.localdate(),
        appointed_by=appointed_by,
        is_active=True,
    )


@transaction.atomic
def remove_main_bank_signatory(
    *,
    signatory: MainBankSignatory,
    removed_by,
    removed_date: date | None = None,
) -> MainBankSignatory:
    """Deactivate a Main Bank Account signatory (Chairperson or Secretary)."""
    if not can_enact_governance_votes(removed_by):
        raise PermissionDenied("Only the Chairperson or Secretary may remove main bank signatories.")
    locked = MainBankSignatory.objects.select_for_update().get(pk=signatory.pk)
    if not locked.is_active:
        raise ValidationError("Signatory is already inactive.")
    locked.is_active = False
    locked.removed_date = removed_date or timezone.localdate()
    locked.save(update_fields=["is_active", "removed_date"])
    signatory.refresh_from_db()
    return signatory


@transaction.atomic
def create_payment_voucher(
    *,
    payee_name: str,
    amount: Decimal,
    debit_account: GLAccount,
    description: str,
    initiated_by,
    bank_account: GLAccount | None = None,
    voucher_date: date | None = None,
    payment_method: str = PaymentMethod.EFT,
    payment_reference: str = "",
    supporting_document=None,
) -> PaymentVoucher:
    """
    Create a bank payment voucher requiring 3-of-4 signatory approvals before Treasurer execution.

    May be initiated by Treasurer, Chairperson, Secretary, or an active Main Bank Signatory.
    """
    is_active_sig = MainBankSignatory.objects.filter(user=initiated_by, is_active=True).exists()
    if not (can_record_money(initiated_by) or can_enact_governance_votes(initiated_by) or is_active_sig):
        raise PermissionDenied(
            "Only the Treasurer, Chairperson, Secretary, or an active bank signatory may raise payment vouchers."
        )

    amount = _q(amount)
    if amount <= ZERO:
        raise ValidationError({"amount": "Voucher amount must be greater than zero."})
    if not (payee_name or "").strip():
        raise ValidationError({"payee_name": "Payee name is required."})

    v_date = voucher_date or timezone.localdate()
    bank_gl = bank_account or get_gl_account(GLAccountCode.MAIN_BANK)
    if not bank_gl.is_bank_account:
        raise ValidationError({"bank_account": "Selected source account must be a bank GL account."})
    if debit_account.pk == bank_gl.pk:
        raise ValidationError("Debit account and source bank account cannot be identical.")

    req_sigs = get_int_setting(ConstitutionKey.BANK_MAIN_REQUIRED_SIGNATORIES)
    v_number = _next_code(PaymentVoucher, "voucher_number", f"G10-PV-{v_date.year}-")
    voucher = PaymentVoucher.objects.create(
        voucher_number=v_number,
        voucher_date=v_date,
        payee_name=payee_name.strip(),
        amount=amount,
        bank_account=bank_gl,
        debit_account=debit_account,
        payment_method=payment_method,
        payment_reference=(payment_reference or "").strip(),
        description=(description or "").strip(),
        supporting_document=supporting_document,
        required_approvals=req_sigs,
        status=PaymentVoucherStatus.PENDING_APPROVAL,
        initiated_by=initiated_by,
    )

    sig_users = [s.user for s in MainBankSignatory.objects.filter(is_active=True).select_related("user")]
    if sig_users:
        notify_users(
            recipients=sig_users,
            category=NotificationCategory.GOVERNANCE,
            title=f"Signatory Approval Needed ({req_sigs} required): {v_number}",
            message=(
                f"Payment Voucher {v_number} to {voucher.payee_name} for Ksh {amount:,.2f} "
                f"({debit_account.name}) awaits {req_sigs} bank signatory approvals."
            ),
            link_url=voucher.get_absolute_url(),
        )
    return voucher


@transaction.atomic
def sign_payment_voucher(
    *,
    voucher: PaymentVoucher,
    signer: User,
    decision: str = VoucherApprovalDecision.APPROVED,
    comment: str = "",
) -> PaymentVoucherApproval:
    """
    Record an active Main Bank Signatory's approval or rejection on `voucher`.

    - Strictly restricted to active `MainBankSignatory` holders (4-seat mandate).
    - Prevents duplicate signing by the same signatory.
    - Automatically transitions `PENDING_APPROVAL -> APPROVED` once `required_approvals` (3)
      distinct active signatories have approved, or `-> REJECTED` on a rejection.
    """
    signatory = MainBankSignatory.objects.filter(user=signer, is_active=True).first()
    if signatory is None:
        raise PermissionDenied(
            "Only an active designated Main Bank Account signatory (Chairperson, Treasurer, "
            "Secretary, or appointed 4th member) may sign payment vouchers."
        )

    locked = PaymentVoucher.objects.select_for_update().get(pk=voucher.pk)
    if locked.status != PaymentVoucherStatus.PENDING_APPROVAL:
        raise ValidationError(
            f"Cannot sign voucher in '{locked.get_status_display()}' status."
        )
    if PaymentVoucherApproval.objects.filter(voucher=locked, signatory=signatory).exists():
        raise ValidationError("You have already recorded your signatory decision on this voucher.")

    if decision == VoucherApprovalDecision.REJECTED and not (comment or "").strip():
        raise ValidationError({"comment": "Please provide a reason when rejecting a payment voucher."})

    approval = PaymentVoucherApproval.objects.create(
        voucher=locked,
        signatory=signatory,
        decision=decision,
        signed_by=signer,
        comment=(comment or "").strip(),
    )

    if decision == VoucherApprovalDecision.REJECTED:
        locked.status = PaymentVoucherStatus.REJECTED
        locked.save(update_fields=["status", "updated_at"])
    elif locked.approvals_count >= locked.required_approvals:
        locked.status = PaymentVoucherStatus.APPROVED
        locked.save(update_fields=["status", "updated_at"])
        treasurers = User.objects.filter(role=UserRole.TREASURER, is_active=True)
        notify_users(
            recipients=treasurers,
            category=NotificationCategory.CONTRIBUTION,
            title=f"Payment Voucher Approved ({locked.approvals_count}/{locked.required_approvals}): {locked.voucher_number}",
            message=(
                f"Payment Voucher {locked.voucher_number} to {locked.payee_name} "
                f"(Ksh {locked.amount:,.2f}) has {locked.approvals_count} signatory approvals and is ready for execution."
            ),
            link_url=locked.get_absolute_url(),
        )

    voucher.refresh_from_db()
    return approval


@transaction.atomic
def execute_payment_voucher(
    *,
    voucher: PaymentVoucher,
    executed_by: User,
    executed_date: date | None = None,
    payment_reference: str = "",
) -> PaymentVoucher:
    """
    Execute a 3-signatory-approved PaymentVoucher and post its double-entry GL journal.

    STRICT RBAC: Only the Treasurer (`can_record_money`) may execute payments.
    STRICT MANDATE: Blocks execution unless `status == APPROVED` AND `approvals_count >= required_approvals` (3).
    """
    if not can_record_money(executed_by):
        raise PermissionDenied("Only the Treasurer is permitted to execute payment vouchers.")

    locked = PaymentVoucher.objects.select_for_update().select_related(
        "bank_account", "debit_account"
    ).get(pk=voucher.pk)
    if (
        locked.status != PaymentVoucherStatus.APPROVED
        or locked.approvals_count < locked.required_approvals
    ):
        raise ValidationError(
            f"Constitutional signatory rule: Payment Voucher {locked.voucher_number} requires "
            f"{locked.required_approvals} active signatory approvals before execution "
            f"(currently {locked.approvals_count})."
        )

    tx_date = executed_date or timezone.localdate()
    ref = (payment_reference or "").strip() or locked.payment_reference or locked.voucher_number

    journal = post_journal_entry(
        entry_date=tx_date,
        description=f"Payment Voucher {locked.voucher_number} — {locked.payee_name}: {locked.description[:140]}",
        lines=[
            (locked.debit_account, locked.amount, ZERO, f"Paid to {locked.payee_name}"),
            (locked.bank_account, ZERO, locked.amount, f"{locked.get_payment_method_display()} Ref {ref}"),
        ],
        source_module="payment_voucher",
        source_key=f"payment_voucher:{locked.pk}",
        reference_code=locked.voucher_number,
        posted_by=executed_by,
    )

    locked.status = PaymentVoucherStatus.EXECUTED
    locked.executed_by = executed_by
    locked.executed_date = tx_date
    locked.executed_at = timezone.now()
    locked.payment_reference = ref
    locked.journal_entry = journal
    locked.save()
    voucher.refresh_from_db()
    return voucher


# =============================================================================
# 3. Petty Cash Imprest & General Operating Income / Expenses (Treasurer Only)
# =============================================================================


def get_petty_cash_balance(as_of_date: date | None = None) -> Decimal:
    """Return current live GL balance of `1030 Petty Cash Imprest Fund`."""
    return get_account_balance(GLAccountCode.PETTY_CASH, as_of_date=as_of_date)


@transaction.atomic
def record_petty_cash_transaction(
    *,
    transaction_type: str,
    amount: Decimal,
    payee_or_source: str,
    description: str,
    recorded_by: User,
    expense_account: GLAccount | None = None,
    transaction_date: date | None = None,
    voucher_reference: str = "",
) -> PettyCashTransaction:
    """
    Record a Petty Cash float replenishment, cash disbursement, or return to bank (Treasurer only).

    Automatically posts balanced double-entry GL journal and prevents negative petty cash balance.
    """
    if not can_record_money(recorded_by):
        raise PermissionDenied("Only the Treasurer is permitted to record petty cash transactions.")

    tx_date = transaction_date or timezone.localdate()
    amount = _q(amount)
    if amount <= ZERO:
        raise ValidationError({"amount": "Petty cash amount must be greater than zero."})

    petty_gl = get_gl_account(GLAccountCode.PETTY_CASH)
    main_bank_gl = get_gl_account(GLAccountCode.MAIN_BANK)

    if transaction_type in {PettyCashType.DISBURSEMENT, PettyCashType.RETURN_TO_BANK}:
        current_bal = get_petty_cash_balance(as_of_date=tx_date)
        if amount > current_bal:
            raise ValidationError(
                {
                    "amount": (
                        f"Insufficient petty cash float: requested Ksh {amount:,.2f} exceeds "
                        f"available petty cash balance (Ksh {current_bal:,.2f})."
                    )
                }
            )

    exp_gl = None
    if transaction_type == PettyCashType.DISBURSEMENT:
        exp_gl = expense_account or get_gl_account(GLAccountCode.PETTY_CASH_OFFICE_EXPENSE)
        if exp_gl.account_type != AccountType.EXPENSE:
            raise ValidationError({"expense_account": "Select an Expense GL account for petty cash disbursements."})

    code = _next_code(PettyCashTransaction, "transaction_code", f"G10-PC-{tx_date.year}-")
    tx = PettyCashTransaction.objects.create(
        transaction_code=code,
        transaction_type=transaction_type,
        transaction_date=tx_date,
        amount=amount,
        payee_or_source=payee_or_source.strip(),
        expense_account=exp_gl,
        voucher_reference=(voucher_reference or "").strip(),
        description=description.strip(),
        recorded_by=recorded_by,
    )

    if transaction_type == PettyCashType.REPLENISHMENT:
        lines = [
            (petty_gl, amount, ZERO, f"Petty cash replenishment ({code})"),
            (main_bank_gl, ZERO, amount, f"Transferred to petty cash ({payee_or_source})"),
        ]
    elif transaction_type == PettyCashType.DISBURSEMENT:
        lines = [
            (exp_gl, amount, ZERO, f"{payee_or_source}: {description}"),
            (petty_gl, ZERO, amount, f"Petty cash disbursement ({code})"),
        ]
    else:  # RETURN_TO_BANK
        lines = [
            (main_bank_gl, amount, ZERO, f"Petty cash surplus returned ({code})"),
            (petty_gl, ZERO, amount, f"Returned to main bank ({payee_or_source})"),
        ]

    journal = post_journal_entry(
        entry_date=tx_date,
        description=f"Petty Cash {tx.get_transaction_type_display()} ({code}) — {description}",
        lines=lines,
        source_module="petty_cash",
        source_key=f"petty_cash:{tx.pk}",
        reference_code=code,
        posted_by=recorded_by,
    )
    tx.journal_entry = journal
    tx.save(update_fields=["journal_entry"])
    return tx


@transaction.atomic
def record_operating_transaction(
    *,
    transaction_type: str,
    amount: Decimal,
    category_account: GLAccount,
    counterparty: str,
    description: str,
    recorded_by: User,
    bank_account: GLAccount | None = None,
    transaction_date: date | None = None,
    payment_method: str = PaymentMethod.EFT,
    payment_reference: str = "",
) -> OperatingTransaction:
    """
    Record general group operating income or expense directly to the General Ledger (Treasurer only).
    """
    if not can_record_money(recorded_by):
        raise PermissionDenied("Only the Treasurer is permitted to record operating income or expenses.")

    tx_date = transaction_date or timezone.localdate()
    amount = _q(amount)
    if amount <= ZERO:
        raise ValidationError({"amount": "Amount must be greater than zero."})

    bank_gl = bank_account or get_gl_account(GLAccountCode.MAIN_BANK)
    if not bank_gl.is_bank_account:
        raise ValidationError({"bank_account": "Select a valid bank GL account."})

    if transaction_type == OperatingTransactionType.INCOME and category_account.account_type != AccountType.INCOME:
        raise ValidationError({"category_account": "Operating Income requires an Income (40xx) GL account."})
    if transaction_type == OperatingTransactionType.EXPENSE and category_account.account_type != AccountType.EXPENSE:
        raise ValidationError({"category_account": "Operating Expense requires an Expense (50xx) GL account."})

    code = _next_code(OperatingTransaction, "transaction_code", f"G10-OP-{tx_date.year}-")
    op_tx = OperatingTransaction.objects.create(
        transaction_code=code,
        transaction_type=transaction_type,
        transaction_date=tx_date,
        amount=amount,
        bank_account=bank_gl,
        category_account=category_account,
        counterparty=counterparty.strip(),
        payment_method=payment_method,
        payment_reference=(payment_reference or "").strip(),
        description=description.strip(),
        recorded_by=recorded_by,
    )

    if transaction_type == OperatingTransactionType.INCOME:
        lines = [
            (bank_gl, amount, ZERO, f"Received from {counterparty}"),
            (category_account, ZERO, amount, description),
        ]
    else:
        lines = [
            (category_account, amount, ZERO, f"{counterparty}: {description}"),
            (bank_gl, ZERO, amount, f"{op_tx.get_payment_method_display()} {payment_reference}".strip()),
        ]

    journal = post_journal_entry(
        entry_date=tx_date,
        description=f"{op_tx.get_transaction_type_display()} ({code}) — {counterparty}: {description}",
        lines=lines,
        source_module="operating",
        source_key=f"operating:{op_tx.pk}",
        reference_code=code,
        posted_by=recorded_by,
    )
    op_tx.journal_entry = journal
    op_tx.save(update_fields=["journal_entry"])
    return op_tx


# =============================================================================
# 4. Bank Reconciliation (I&M Bank Kitale Statement vs. General Ledger Book)
# =============================================================================


def _recompute_reconciliation(recon: BankReconciliation) -> BankReconciliation:
    """Recompute book balance, timing items, adjusted bank balance, variance, and status."""
    book_bal = get_account_balance(recon.bank_account, as_of_date=recon.statement_date)
    items = list(recon.items.all())

    deposits_in_transit = _q(
        sum(
            (i.amount for i in items if i.item_type == BankReconciliationItemType.DEPOSIT_IN_TRANSIT),
            ZERO,
        )
    )
    unpresented_cheques = _q(
        sum(
            (i.amount for i in items if i.item_type == BankReconciliationItemType.UNPRESENTED_CHEQUE),
            ZERO,
        )
    )
    adjusted_bank = _q(recon.statement_closing_balance + deposits_in_transit - unpresented_cheques)
    variance = _q(adjusted_bank - book_bal)

    recon.book_balance = book_bal
    recon.deposits_in_transit_total = deposits_in_transit
    recon.unpresented_cheques_total = unpresented_cheques
    recon.adjusted_bank_balance = adjusted_bank
    recon.variance = variance
    if variance == ZERO:
        recon.status = BankReconciliationStatus.RECONCILED
        if recon.reconciled_at is None:
            recon.reconciled_at = timezone.now()
    else:
        recon.status = BankReconciliationStatus.DRAFT
    recon.save()
    return recon


@transaction.atomic
def create_bank_reconciliation(
    *,
    bank_account: GLAccount,
    statement_date: date,
    statement_closing_balance: Decimal,
    reconciled_by: User,
    statement_reference: str = "",
    notes: str = "",
) -> BankReconciliation:
    """Start a bank statement vs. GL book reconciliation (Treasurer only)."""
    if not can_record_money(reconciled_by):
        raise PermissionDenied("Only the Treasurer is permitted to perform bank reconciliations.")
    if not bank_account.is_bank_account:
        raise ValidationError({"bank_account": "Bank reconciliation requires a bank GL account."})

    code = _next_code(BankReconciliation, "reconciliation_code", f"G10-RECON-{statement_date.year}-")
    recon = BankReconciliation.objects.create(
        reconciliation_code=code,
        bank_account=bank_account,
        statement_date=statement_date,
        statement_reference=(statement_reference or "").strip(),
        statement_closing_balance=_q(statement_closing_balance),
        reconciled_by=reconciled_by,
        notes=(notes or "").strip(),
    )
    return _recompute_reconciliation(recon)


@transaction.atomic
def add_bank_reconciliation_item(
    *,
    reconciliation: BankReconciliation,
    item_type: str,
    amount: Decimal,
    description: str,
    recorded_by: User,
    item_date: date | None = None,
) -> BankReconciliationItem:
    """
    Add a timing item (deposit in transit / unpresented cheque) OR post an unrecorded
    bank charge / bank interest directly to the General Ledger and recompute variance!
    """
    if not can_record_money(recorded_by):
        raise PermissionDenied("Only the Treasurer is permitted to update bank reconciliations.")

    locked = BankReconciliation.objects.select_for_update().select_related("bank_account").get(
        pk=reconciliation.pk
    )
    amount = _q(amount)
    if amount <= ZERO:
        raise ValidationError({"amount": "Reconciling item amount must be greater than zero."})
    i_date = item_date or locked.statement_date

    item = BankReconciliationItem.objects.create(
        reconciliation=locked,
        item_type=item_type,
        item_date=i_date,
        description=description.strip(),
        amount=amount,
    )

    # Unrecorded bank charges & bank interest are automatically posted to the GL book!
    if item_type == BankReconciliationItemType.BANK_CHARGE:
        charge_gl = get_gl_account(GLAccountCode.BANK_CHARGES_EXPENSE)
        journal = post_journal_entry(
            entry_date=i_date,
            description=f"Bank Charge via Reconciliation ({locked.reconciliation_code}) — {description}",
            lines=[
                (charge_gl, amount, ZERO, description),
                (locked.bank_account, ZERO, amount, f"Bank statement charge ({locked.statement_reference})"),
            ],
            source_module="bank_reconciliation",
            source_key=f"bank_recon_item:{item.pk}",
            reference_code=locked.reconciliation_code,
            posted_by=recorded_by,
        )
        item.posted_journal_entry = journal
        item.save(update_fields=["posted_journal_entry"])
    elif item_type == BankReconciliationItemType.BANK_INTEREST:
        inc_gl = get_gl_account(GLAccountCode.OTHER_INCOME)
        journal = post_journal_entry(
            entry_date=i_date,
            description=f"Bank Interest via Reconciliation ({locked.reconciliation_code}) — {description}",
            lines=[
                (locked.bank_account, amount, ZERO, f"Bank interest credited ({locked.statement_reference})"),
                (inc_gl, ZERO, amount, description),
            ],
            source_module="bank_reconciliation",
            source_key=f"bank_recon_item:{item.pk}",
            reference_code=locked.reconciliation_code,
            posted_by=recorded_by,
        )
        item.posted_journal_entry = journal
        item.save(update_fields=["posted_journal_entry"])

    _recompute_reconciliation(locked)
    reconciliation.refresh_from_db()
    return item


# =============================================================================
# 5. Trial Balance & Printable Annual Financial Report (Income Statement + Balance Sheet)
# =============================================================================


def get_trial_balance(as_of_date: date | None = None) -> dict:
    """Build a complete Trial Balance proving `Total Debits == Total Credits` across all GL accounts."""
    seed_chart_of_accounts()
    accounts = list(GLAccount.objects.filter(is_active=True).order_by("code"))

    rows: list[dict] = []
    total_debits = ZERO
    total_credits = ZERO

    for acct in accounts:
        qs = JournalLine.objects.filter(account=acct)
        if as_of_date is not None:
            qs = qs.filter(journal__entry_date__lte=as_of_date)
        agg = qs.aggregate(dr=Sum("debit"), cr=Sum("credit"))
        dr = _q(agg["dr"] or ZERO)
        cr = _q(agg["cr"] or ZERO)
        net = _q(dr - cr)
        if net == ZERO and dr == ZERO and cr == ZERO:
            continue
        dr_bal = net if net > ZERO else ZERO
        cr_bal = -net if net < ZERO else ZERO
        total_debits = _q(total_debits + dr_bal)
        total_credits = _q(total_credits + cr_bal)
        rows.append(
            {
                "account": acct,
                "total_debits_posted": dr,
                "total_credits_posted": cr,
                "debit_balance": dr_bal,
                "credit_balance": cr_bal,
                "natural_balance": _q(dr - cr) if acct.is_debit_normal else _q(cr - dr),
            }
        )

    return {
        "as_of_date": as_of_date or timezone.localdate(),
        "rows": rows,
        "total_debits": total_debits,
        "total_credits": total_credits,
        "is_balanced": total_debits == total_credits,
        "difference": _q(total_debits - total_credits),
    }


def get_annual_financial_report(financial_year: int) -> dict:
    """
    Generate the complete Annual Financial Report for `financial_year` (Jan 1 – Dec 31):
    1. Income & Expenditure Statement (for the year)
    2. Balance Sheet / Statement of Financial Position (as of Dec 31)
    3. Trial Balance (as of Dec 31, proving Debits == Credits)
    4. Exact Accounting Equation Verification (`Total Assets == Total Liabilities + Total Equity`)
    """
    seed_chart_of_accounts()
    period_start = date(financial_year, 1, 1)
    period_end = date(financial_year, 12, 31)

    all_accounts = list(GLAccount.objects.filter(is_active=True).order_by("code"))

    # --- 1. Income & Expenditure Statement (for `financial_year`) ---
    income_rows: list[dict] = []
    expense_rows: list[dict] = []
    total_income = ZERO
    total_expenses = ZERO

    for acct in all_accounts:
        if acct.account_type == AccountType.INCOME:
            bal = get_account_balance(acct, start_date=period_start, as_of_date=period_end)
            income_rows.append({"account": acct, "amount": bal})
            total_income = _q(total_income + bal)
        elif acct.account_type == AccountType.EXPENSE:
            bal = get_account_balance(acct, start_date=period_start, as_of_date=period_end)
            expense_rows.append({"account": acct, "amount": bal})
            total_expenses = _q(total_expenses + bal)

    net_surplus_for_year = _q(total_income - total_expenses)

    # Prior-year cumulative net surplus (before Jan 1 of `financial_year`) rolled into Retained Earnings
    prior_end = date(financial_year - 1, 12, 31)
    prior_income = _q(
        sum(
            (
                get_account_balance(a, as_of_date=prior_end)
                for a in all_accounts
                if a.account_type == AccountType.INCOME
            ),
            ZERO,
        )
    )
    prior_expenses = _q(
        sum(
            (
                get_account_balance(a, as_of_date=prior_end)
                for a in all_accounts
                if a.account_type == AccountType.EXPENSE
            ),
            ZERO,
        )
    )
    prior_retained_surplus = _q(prior_income - prior_expenses)

    # --- 2. Balance Sheet (as of Dec 31 of `financial_year`) ---
    asset_rows: list[dict] = []
    liability_rows: list[dict] = []
    equity_rows: list[dict] = []
    total_assets = ZERO
    total_liabilities = ZERO
    total_equity = ZERO

    for acct in all_accounts:
        if acct.account_type == AccountType.ASSET:
            bal = get_account_balance(acct, as_of_date=period_end)
            asset_rows.append({"account": acct, "amount": bal})
            total_assets = _q(total_assets + bal)
        elif acct.account_type == AccountType.LIABILITY:
            bal = get_account_balance(acct, as_of_date=period_end)
            liability_rows.append({"account": acct, "amount": bal})
            total_liabilities = _q(total_liabilities + bal)
        elif acct.account_type == AccountType.EQUITY:
            bal = get_account_balance(acct, as_of_date=period_end)
            # Debit-normal contra-equity (e.g. 3040 Distributions Paid) reduces total equity
            signed_equity = -bal if acct.is_debit_normal else bal
            equity_rows.append({"account": acct, "amount": signed_equity})
            total_equity = _q(total_equity + signed_equity)

    # Include Accumulated Prior Surplus + Current Year Net Surplus in Equity
    total_equity_with_surplus = _q(total_equity + prior_retained_surplus + net_surplus_for_year)
    total_liabilities_and_equity = _q(total_liabilities + total_equity_with_surplus)
    balance_sheet_diff = _q(total_assets - total_liabilities_and_equity)

    # --- 3. Trial Balance & Banking Summary ---
    trial_balance = get_trial_balance(as_of_date=period_end)
    vouchers_executed = PaymentVoucher.objects.filter(
        status=PaymentVoucherStatus.EXECUTED,
        executed_date__range=(period_start, period_end),
    )
    vouchers_total = _q(vouchers_executed.aggregate(t=Sum("amount"))["t"] or ZERO)

    return {
        "financial_year": financial_year,
        "period_start": period_start,
        "period_end": period_end,
        "bank_institution": get_text_setting(ConstitutionKey.BANK_ACCOUNT_INSTITUTION),
        "income_rows": income_rows,
        "expense_rows": expense_rows,
        "total_income": total_income,
        "total_expenses": total_expenses,
        "net_surplus_for_year": net_surplus_for_year,
        "prior_retained_surplus": prior_retained_surplus,
        "asset_rows": asset_rows,
        "liability_rows": liability_rows,
        "equity_rows": equity_rows,
        "total_assets": total_assets,
        "total_liabilities": total_liabilities,
        "total_equity": total_equity_with_surplus,
        "total_liabilities_and_equity": total_liabilities_and_equity,
        "is_balance_sheet_balanced": balance_sheet_diff == ZERO,
        "balance_sheet_diff": balance_sheet_diff,
        "trial_balance": trial_balance,
        "main_bank_balance": get_account_balance(GLAccountCode.MAIN_BANK, as_of_date=period_end),
        "project_bank_balance": get_account_balance(GLAccountCode.PROJECT_BANK, as_of_date=period_end),
        "petty_cash_balance": get_account_balance(GLAccountCode.PETTY_CASH, as_of_date=period_end),
        "vouchers_executed_count": vouchers_executed.count(),
        "vouchers_executed_total": vouchers_total,
    }

