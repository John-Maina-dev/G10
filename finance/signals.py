"""
Automatic double-entry General Ledger postings from ALL G-10 modules via Django signals,
plus automatic Chart of Accounts seeding after `finance` migrations.

Every handler is strictly idempotent via `JournalEntry.source_key` and safely skips
before the GL tables exist (e.g., during initial migration bootstrap).
"""

from decimal import Decimal

from django.db import OperationalError, ProgrammingError
from django.db.models.signals import post_migrate, post_save
from django.dispatch import receiver

from contributions.models import LedgerEntryType, MemberLedgerEntry, PaymentMethod
from core.constants import RecordSource
from finance.accounting import post_journal_entry, seed_chart_of_accounts
from finance.accounting_models import GLAccountCode
from finance.models import FinePayment
from investments.models import (
    MainToProjectTransfer,
    ProfitDistribution,
    ProjectCashflow,
    ProjectCashflowType,
    TransferStatus,
)
from loans.models import LoanRepayment, RepaymentSource

ZERO = Decimal("0.00")


def _safe_post(**kwargs):
    """Post a journal entry, safely ignoring OperationalError before GL tables are migrated."""
    try:
        return post_journal_entry(**kwargs)
    except (OperationalError, ProgrammingError):
        return None


@receiver(post_migrate)
def auto_seed_chart_of_accounts(sender, **kwargs):
    """Automatically seed the G-10 Chart of Accounts whenever `finance` migrates."""
    if sender.name == "finance":
        seed_chart_of_accounts()


# =============================================================================
# 1. Contributions, Loans Disbursement/Fees, Welfare, Investments & Dividends Ledger
# =============================================================================


@receiver(post_save, sender=MemberLedgerEntry)
def post_member_ledger_entry_to_gl(sender, instance: MemberLedgerEntry, created: bool, **kwargs):
    """Automatically post double-entry GL journals for member ledger transactions."""
    if not created or instance.amount <= ZERO:
        return
    if getattr(instance, "data_source", RecordSource.LIVE) == RecordSource.IMPORTED:
        # Data Migration importer posts exact historical/opening-balance GL journals and tracks them for rollback.
        return

    et = instance.entry_type
    amt = instance.amount
    ref = instance.reference_code or (instance.receipt.receipt_number if instance.receipt_id else "")
    desc = f"{instance.member.member_number}: {instance.description}"

    is_mpesa_inflow = False
    if instance.receipt_id and getattr(instance.receipt, "payment_method", "") == PaymentMethod.MPESA:
        is_mpesa_inflow = True
    elif (instance.reference_code or "").upper().startswith("MPESA"):
        is_mpesa_inflow = True
    elif "M-PESA" in (instance.description or "").upper():
        is_mpesa_inflow = True

    inflow_dr = GLAccountCode.MPESA_CLEARING if is_mpesa_inflow else GLAccountCode.MAIN_BANK

    # Mapping of MemberLedgerEntry types -> (source_module, debit_code, credit_code)
    # Note: LOAN_REPAYMENT & FINE_PAYMENT are posted by their dedicated LoanRepayment / FinePayment
    # signals to capture exact Principal/Interest/Penalty splits without double-counting.
    mapping: dict[str, tuple[str, str, str]] = {
        LedgerEntryType.ENTRY_SHARE_DEPOSIT: (
            "contributions",
            inflow_dr,
            GLAccountCode.MEMBER_SHARE_CAPITAL,
        ),
        LedgerEntryType.ENTRY_SHARE_INSTALLMENT: (
            "contributions",
            inflow_dr,
            GLAccountCode.MEMBER_SHARE_CAPITAL,
        ),
        LedgerEntryType.MONTHLY_SHARE: (
            "contributions",
            inflow_dr,
            GLAccountCode.MEMBER_SHARE_CAPITAL,
        ),
        LedgerEntryType.WELFARE: (
            "welfare",
            inflow_dr,
            GLAccountCode.WELFARE_FUND,
        ),
        LedgerEntryType.DEFAULT_PENALTY_PAYMENT: (
            "contributions",
            inflow_dr,
            GLAccountCode.PENALTY_AND_FINE_INCOME,
        ),
        LedgerEntryType.ADVANCE_CREDIT: (
            "mpesa",
            inflow_dr,
            GLAccountCode.MEMBER_ADVANCES,
        ),
        LedgerEntryType.LOAN_DISBURSEMENT: (
            "loans",
            GLAccountCode.LOANS_RECEIVABLE,
            GLAccountCode.MAIN_BANK,
        ),
        LedgerEntryType.LOAN_PROCESSING_FEE: (
            "loans",
            GLAccountCode.LOANS_RECEIVABLE,
            GLAccountCode.LOAN_PROCESSING_FEE_INCOME,
        ),
        LedgerEntryType.WELFARE_PAYOUT: (
            "welfare",
            GLAccountCode.WELFARE_ADVANCES_RECEIVABLE,
            GLAccountCode.MAIN_BANK,
        ),
        LedgerEntryType.WELFARE_REFUND: (
            "welfare",
            inflow_dr,
            GLAccountCode.WELFARE_ADVANCES_RECEIVABLE,
        ),
        LedgerEntryType.INVESTMENT_CONTRIBUTION: (
            "investments",
            inflow_dr,
            GLAccountCode.INVESTMENT_PROJECT_CAPITAL,
        ),
        LedgerEntryType.DIVIDEND_PAYOUT: (
            "dividends",
            GLAccountCode.DISTRIBUTIONS_PAID,
            GLAccountCode.MAIN_BANK,
        ),
        LedgerEntryType.EXIT_SHARE_REFUND: (
            "governance",
            GLAccountCode.MEMBER_SHARE_CAPITAL,
            GLAccountCode.MAIN_BANK,
        ),
    }

    target = mapping.get(et)
    if target is None:
        return

    src_mod, dr_code, cr_code = target
    _safe_post(
        entry_date=instance.transaction_date,
        description=desc,
        lines=[
            (dr_code, amt, ZERO, instance.description),
            (cr_code, ZERO, amt, instance.description),
        ],
        source_module=src_mod,
        source_key=f"member_ledger:{instance.pk}",
        reference_code=ref,
        posted_by=instance.recorded_by,
        data_source=getattr(instance, "data_source", RecordSource.LIVE),
    )


# =============================================================================
# 2. Loan Repayments (Exact Split Across Principal / Interest Income / Penalty Income)
# =============================================================================


@receiver(post_save, sender=LoanRepayment)
def post_loan_repayment_to_gl(sender, instance: LoanRepayment, created: bool, **kwargs):
    """Post exact Principal, Interest Income, and Penalty Income double-entry split on every loan repayment."""
    if not created or instance.total_amount <= ZERO:
        return
    if getattr(instance, "data_source", RecordSource.LIVE) == RecordSource.IMPORTED:
        return

    # Determine Debit account based on constitutional repayment source
    if instance.source == RepaymentSource.AGM_SHARE_DEDUCTION:
        debit_code = GLAccountCode.MEMBER_SHARE_CAPITAL
    elif instance.source == RepaymentSource.DIVIDEND_OFFSET:
        debit_code = GLAccountCode.DISTRIBUTIONS_PAID
    elif instance.source == RepaymentSource.TOP_UP_OFFSET:
        debit_code = GLAccountCode.LOANS_RECEIVABLE
    elif instance.payment_method == PaymentMethod.MPESA:
        debit_code = GLAccountCode.MPESA_CLEARING
    else:
        debit_code = GLAccountCode.MAIN_BANK

    lines: list[tuple[str, Decimal, Decimal, str]] = [
        (
            debit_code,
            instance.total_amount,
            ZERO,
            f"Loan repayment ({instance.get_source_display()}) — {instance.loan.loan_number}",
        )
    ]
    if instance.principal_portion > ZERO:
        lines.append(
            (
                GLAccountCode.LOANS_RECEIVABLE,
                ZERO,
                instance.principal_portion,
                f"Principal repaid — {instance.loan.loan_number}",
            )
        )
    if instance.interest_portion > ZERO:
        lines.append(
            (
                GLAccountCode.LOAN_INTEREST_INCOME,
                ZERO,
                instance.interest_portion,
                f"Loan interest income — {instance.loan.loan_number}",
            )
        )
    if instance.penalty_portion > ZERO:
        lines.append(
            (
                GLAccountCode.PENALTY_AND_FINE_INCOME,
                ZERO,
                instance.penalty_portion,
                f"Loan late penalty income — {instance.loan.loan_number}",
            )
        )

    # Guard for rare direct fixture creation where total_amount > split sum
    credited = instance.principal_portion + instance.interest_portion + instance.penalty_portion
    if credited != instance.total_amount and len(lines) == 1:
        lines.append(
            (
                GLAccountCode.LOANS_RECEIVABLE,
                ZERO,
                instance.total_amount,
                f"Repayment allocation — {instance.loan.loan_number}",
            )
        )

    _safe_post(
        entry_date=instance.payment_date,
        description=f"Loan Repayment {instance.receipt_number} ({instance.loan.loan_number})",
        lines=lines,
        source_module="loans",
        source_key=f"loan_repayment:{instance.pk}",
        reference_code=instance.receipt_number,
        posted_by=instance.recorded_by,
        data_source=getattr(instance, "data_source", RecordSource.LIVE),
    )


# =============================================================================
# 3. Constitutional Fines Collected (Chief Whip Raised -> Treasurer Collected)
# =============================================================================


@receiver(post_save, sender=FinePayment)
def post_fine_payment_to_gl(sender, instance: FinePayment, created: bool, **kwargs):
    """Post Treasurer fine collection as DR Main Bank / CR Penalty & Fine Income."""
    if not created or instance.amount <= ZERO:
        return
    if getattr(instance, "data_source", RecordSource.LIVE) == RecordSource.IMPORTED:
        return
    debit_code = (
        GLAccountCode.MPESA_CLEARING
        if instance.payment_method == PaymentMethod.MPESA
        else GLAccountCode.MAIN_BANK
    )
    _safe_post(
        entry_date=instance.payment_date,
        description=(
            f"Fine Collection {instance.receipt_number} — {instance.fine.fine_number} "
            f"({instance.fine.get_fine_type_display()})"
        ),
        lines=[
            (debit_code, instance.amount, ZERO, f"Fine paid by {instance.fine.member.full_name}"),
            (GLAccountCode.PENALTY_AND_FINE_INCOME, ZERO, instance.amount, instance.fine.get_fine_type_display()),
        ],
        source_module="fines",
        source_key=f"fine_payment:{instance.pk}",
        reference_code=instance.receipt_number,
        posted_by=instance.collected_by,
        data_source=getattr(instance, "data_source", RecordSource.LIVE),
    )


# =============================================================================
# 4. Investment Project Account Transfers, Income/Expenses & Profit Distributions
# =============================================================================


@receiver(post_save, sender=MainToProjectTransfer)
def post_project_transfer_to_gl(sender, instance: MainToProjectTransfer, created: bool, **kwargs):
    """Post Main-to-Project bank transfer as DR Project Bank Account / CR Main I&M Bank."""
    if not created or instance.status != TransferStatus.EXECUTED or instance.amount <= ZERO:
        return
    if getattr(instance, "data_source", RecordSource.LIVE) == RecordSource.IMPORTED:
        return
    _safe_post(
        entry_date=instance.transfer_date,
        description=(
            f"Main-to-Project Transfer {instance.transfer_reference} — "
            f"{instance.project_account.project.project_code}"
        ),
        lines=[
            (GLAccountCode.PROJECT_BANK, instance.amount, ZERO, f"Funded {instance.project_account.account_number}"),
            (GLAccountCode.MAIN_BANK, ZERO, instance.amount, f"Fed from {instance.source_account_name}"),
        ],
        source_module="investments",
        source_key=f"project_transfer:{instance.pk}",
        reference_code=instance.transfer_reference,
        posted_by=instance.executed_by,
    )


@receiver(post_save, sender=ProjectCashflow)
def post_project_cashflow_to_gl(sender, instance: ProjectCashflow, created: bool, **kwargs):
    """Post Investment Project income & operating expenses against `1020 Project Bank Account`."""
    if not created or instance.amount <= ZERO:
        return
    if getattr(instance, "data_source", RecordSource.LIVE) == RecordSource.IMPORTED:
        return
    if instance.entry_type == ProjectCashflowType.INCOME:
        lines = [
            (GLAccountCode.PROJECT_BANK, instance.amount, ZERO, instance.description),
            (GLAccountCode.INVESTMENT_PROJECT_INCOME, ZERO, instance.amount, instance.get_category_display()),
        ]
    else:
        lines = [
            (GLAccountCode.INVESTMENT_PROJECT_EXPENSE, instance.amount, ZERO, instance.description),
            (GLAccountCode.PROJECT_BANK, ZERO, instance.amount, instance.get_category_display()),
        ]
    _safe_post(
        entry_date=instance.transaction_date,
        description=f"Project {instance.get_entry_type_display()} {instance.entry_code} ({instance.project.project_code})",
        lines=lines,
        source_module="investments",
        source_key=f"project_cashflow:{instance.pk}",
        reference_code=instance.entry_code,
        posted_by=instance.recorded_by,
    )


@receiver(post_save, sender=ProfitDistribution)
def post_profit_distribution_to_gl(sender, instance: ProfitDistribution, created: bool, **kwargs):
    """Post Investment Project profit distribution batch as DR Distributions Paid / CR Project Bank."""
    if not created or instance.total_amount <= ZERO:
        return
    if getattr(instance, "data_source", RecordSource.LIVE) == RecordSource.IMPORTED:
        return
    _safe_post(
        entry_date=instance.distribution_date,
        description=(
            f"Project Profit Distribution {instance.distribution_code} — "
            f"{instance.project.project_code} ({instance.period_label})"
        ),
        lines=[
            (GLAccountCode.DISTRIBUTIONS_PAID, instance.total_amount, ZERO, instance.period_label),
            (GLAccountCode.PROJECT_BANK, ZERO, instance.total_amount, f"Distributed from {instance.project.project_code}"),
        ],
        source_module="investments",
        source_key=f"profit_distribution:{instance.pk}",
        reference_code=instance.distribution_code,
        posted_by=instance.recorded_by,
    )


# =============================================================================
# 5. Governance Exit 10% Deduction Forfeiture Recognition (on Exit Settlement)
# =============================================================================


def _connect_governance_exit_signal():
    """Lazily connect MembershipExit 10% forfeiture income posting without circular imports."""
    try:
        from governance.models import ExitStatus, MembershipExit
    except Exception:
        return

    @receiver(post_save, sender=MembershipExit, weak=False)
    def post_exit_deduction_income_to_gl(sender, instance: MembershipExit, **kwargs):
        if instance.status != ExitStatus.SETTLED or instance.exit_deduction_amount <= ZERO:
            return
        _safe_post(
            entry_date=instance.settled_date or instance.effective_date,
            description=(
                f"Exit Share Deduction Retained ({instance.exit_code} — "
                f"{instance.exit_deduction_pct:.2f}%)"
            ),
            lines=[
                (
                    GLAccountCode.MEMBER_SHARE_CAPITAL,
                    instance.exit_deduction_amount,
                    ZERO,
                    f"10% exit deduction — {instance.member.member_number}",
                ),
                (
                    GLAccountCode.EXIT_DEDUCTION_INCOME,
                    ZERO,
                    instance.exit_deduction_amount,
                    f"Exit forfeiture income — {instance.exit_code}",
                ),
            ],
            source_module="governance",
            source_key=f"exit_deduction:{instance.pk}",
            reference_code=instance.exit_code,
            posted_by=instance.settled_by,
        )


_connect_governance_exit_signal()

