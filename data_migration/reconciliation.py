"""
Pre-Go-Live Reconciliation Engine, Dual-Approved Adjustments (Treasurer + Chairperson),
Excel & PDF Reconciliation Report Exporters, Member Statement Confirmation & Dispute Tracking,
and Finalize Migration Lock.
"""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
import re
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Case, DecimalField, F, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from accounts.models import UserRole
from accounts.permissions import can_manage_migration, can_manage_users, can_record_money
from contributions.models import LedgerEntryType, MemberLedgerEntry, SHARE_CAPITAL_ENTRY_TYPES
from contributions.services import get_member_backdated_shares_details, get_member_total_shares
from core.audit import record_audit_event
from core.constants import RecordSource
from core.models import AuditCategory
from core.system_settings_models import SystemSetting
from data_migration.models import (
    AdjustmentCategory,
    MemberStatementConfirmation,
    MigrationReconciliation,
    ReconciliationAdjustment,
    ReconciliationStatus,
    StatementConfirmationStatus,
)
from finance.accounting import get_account_balance, post_journal_entry, seed_chart_of_accounts
from finance.accounting_models import GLAccountCode
from finance.models import Fine, FineStatus
from loans.models import LoanApplication, LoanInstallment, LoanInstallmentStatus, LoanStatus
from members.models import Member, MemberStatus

ZERO = Decimal("0.00")
TWO_PLACES = Decimal("0.01")


def _q(val) -> Decimal:
    return Decimal(str(val or "0.00")).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


CATEGORY_CONTROL_FIELDS: tuple[tuple[str, str, str, str], ...] = (
    (AdjustmentCategory.SHARES, "Total Member Shares", "control_total_shares", "system_total_shares"),
    (AdjustmentCategory.WELFARE, "Welfare Fund Balance", "control_welfare_fund", "system_welfare_fund"),
    (AdjustmentCategory.LOANS, "Loans Outstanding", "control_loans_outstanding", "system_loans_outstanding"),
    (AdjustmentCategory.FINES, "Unpaid Fines Owed", "control_fines_owed", "system_fines_owed"),
    (AdjustmentCategory.MAIN_BANK, "Main Bank Balance (I&M Kitale)", "control_main_bank_balance", "system_main_bank_balance"),
    (AdjustmentCategory.PROJECT_BANK, "Project Bank Balance", "control_project_bank_balance", "system_project_bank_balance"),
    (AdjustmentCategory.MPESA, "M-Pesa Balance", "control_mpesa_balance", "system_mpesa_balance"),
)


def _next_reconciliation_code() -> str:
    year = timezone.localdate().year
    prefix = f"G10-REC-{year}-"
    existing = MigrationReconciliation.objects.filter(
        reconciliation_code__startswith=prefix
    ).values_list("reconciliation_code", flat=True)
    max_seq = 0
    for code in existing:
        m = re.search(r"(\d+)$", code or "")
        if m:
            max_seq = max(max_seq, int(m.group(1)))
    return f"{prefix}{max_seq + 1:04d}"


def _gl_balance_excluding_recon_adjustments(account_code: str, as_of_date: date | None = None) -> Decimal:
    """
    Compute GL account balance excluding `source_module='data_migration_adjustment'` journals
    so Reconciliation shows Raw Imported System Total + Dual-Approved Adjustments = Control Total
    without double-counting approved bank/M-Pesa adjustment journals.
    """
    from finance.accounting import get_gl_account
    from finance.accounting_models import JournalLine

    acct = get_gl_account(account_code)
    qs = JournalLine.objects.filter(account=acct).exclude(
        journal__source_module="data_migration_adjustment"
    )
    if as_of_date is not None:
        qs = qs.filter(journal__entry_date__lte=as_of_date)
    agg = qs.aggregate(dr=Sum("debit"), cr=Sum("credit"))
    dr = _q(agg["dr"] or ZERO)
    cr = _q(agg["cr"] or ZERO)
    return _q(dr - cr) if acct.is_debit_normal else _q(cr - dr)


def compute_system_control_totals(as_of_date: date | None = None) -> dict[str, Decimal]:
    """Compute authoritative live imported/posted system totals for all 7 reconciliation controls."""
    seed_chart_of_accounts()
    money_field = DecimalField(max_digits=14, decimal_places=2)

    share_qs = MemberLedgerEntry.objects.filter(entry_type__in=SHARE_CAPITAL_ENTRY_TYPES)
    welfare_qs = MemberLedgerEntry.objects.filter(entry_type=LedgerEntryType.WELFARE)
    if as_of_date is not None:
        share_qs = share_qs.filter(transaction_date__lte=as_of_date)
        welfare_qs = welfare_qs.filter(transaction_date__lte=as_of_date)

    total_shares = _q(share_qs.aggregate(t=Sum("amount"))["t"] or ZERO)
    total_welfare = _q(welfare_qs.aggregate(t=Sum("amount"))["t"] or ZERO)

    # Live Loans Outstanding = sum of unpaid principal + interest + penalty across ACTIVE / DEFAULTED loans
    loan_agg = (
        LoanInstallment.objects.filter(
            loan__status__in=[LoanStatus.ACTIVE, LoanStatus.DEFAULTED]
        )
        .exclude(status=LoanInstallmentStatus.PAID)
        .aggregate(
            p=Coalesce(
                Sum(
                    Case(
                        When(principal_due__gt=F("principal_paid"), then=F("principal_due") - F("principal_paid")),
                        default=Value(ZERO),
                        output_field=money_field,
                    )
                ),
                ZERO,
            ),
            i=Coalesce(
                Sum(
                    Case(
                        When(interest_due__gt=F("interest_paid"), then=F("interest_due") - F("interest_paid")),
                        default=Value(ZERO),
                        output_field=money_field,
                    )
                ),
                ZERO,
            ),
            pen=Coalesce(
                Sum(
                    Case(
                        When(penalty_accrued__gt=F("penalty_paid"), then=F("penalty_accrued") - F("penalty_paid")),
                        default=Value(ZERO),
                        output_field=money_field,
                    )
                ),
                ZERO,
            ),
        )
    )
    total_loans = _q(loan_agg["p"] + loan_agg["i"] + loan_agg["pen"])

    fines_qs = Fine.objects.filter(status__in=[FineStatus.UNPAID, FineStatus.PARTIAL])
    if as_of_date is not None:
        fines_qs = fines_qs.filter(incident_date__lte=as_of_date)
    fines_owed = _q(
        fines_qs.aggregate(
            t=Coalesce(
                Sum(
                    Case(
                        When(amount__gt=F("amount_paid"), then=F("amount") - F("amount_paid")),
                        default=Value(ZERO),
                        output_field=money_field,
                    )
                ),
                ZERO,
            )
        )["t"]
        or ZERO
    )

    main_bank = _gl_balance_excluding_recon_adjustments(GLAccountCode.MAIN_BANK, as_of_date=as_of_date)
    project_bank = _gl_balance_excluding_recon_adjustments(GLAccountCode.PROJECT_BANK, as_of_date=as_of_date)
    mpesa_bal = _gl_balance_excluding_recon_adjustments(GLAccountCode.MPESA_CLEARING, as_of_date=as_of_date)

    return {
        "system_total_shares": total_shares,
        "system_welfare_fund": total_welfare,
        "system_loans_outstanding": total_loans,
        "system_fines_owed": fines_owed,
        "system_main_bank_balance": main_bank,
        "system_project_bank_balance": project_bank,
        "system_mpesa_balance": mpesa_bal,
    }


def compute_per_member_reconciliation_rows(as_of_date: date | None = None) -> list[dict[str, Any]]:
    """Return itemized per-member shares, 3-month backdated shares, welfare, loans, fines & confirmation state."""
    as_of = as_of_date or timezone.localdate()
    members = list(
        Member.objects.exclude(status=MemberStatus.ARCHIVED)
        .select_related("user")
        .order_by("member_number")
    )
    confirmations_by_member = {
        c.member_id: c
        for c in MemberStatementConfirmation.objects.select_related("responded_by", "resolved_by").all()
    }

    rows: list[dict[str, Any]] = []
    for m in members:
        share_info = get_member_backdated_shares_details(m, as_of_date=as_of)
        shares = share_info["total_shares"]
        backdated_shares = share_info["backdated_shares"]
        cutoff = share_info["cutoff_date"]
        w_qs = MemberLedgerEntry.objects.filter(
            member=m, entry_type=LedgerEntryType.WELFARE, transaction_date__lte=as_of
        )
        welfare = _q(w_qs.aggregate(t=Sum("amount"))["t"] or ZERO)

        loans_out = sum(
            (ln.total_outstanding for ln in LoanApplication.objects.filter(member=m, status__in=[LoanStatus.ACTIVE, LoanStatus.DEFAULTED]).prefetch_related("installments")),
            ZERO,
        )
        fines_out = sum(
            (fn.balance_outstanding for fn in Fine.objects.filter(member=m, status__in=[FineStatus.UNPAID, FineStatus.PARTIAL], incident_date__lte=as_of)),
            ZERO,
        )
        conf = confirmations_by_member.get(m.pk)
        rows.append(
            {
                "member": m,
                "shares": _q(shares),
                "backdated_shares": _q(backdated_shares),
                "backdate_cutoff": cutoff,
                "welfare": _q(welfare),
                "loans_outstanding": _q(loans_out),
                "fines_owed": _q(fines_out),
                "confirmation": conf,
            }
        )
    return rows


def build_reconciliation_report(reconciliation: MigrationReconciliation) -> dict[str, Any]:
    """
    Evaluate live system totals against Treasurer control totals and dual-approved
    adjustments (Treasurer + Chairperson), returning full summary + per-member breakdown.
    """
    live_totals = compute_system_control_totals(as_of_date=reconciliation.as_of_date)

    # Sum ONLY fully dual-approved adjustments per category
    approved_adj_by_cat: dict[str, Decimal] = {cat: ZERO for cat, _, _, _ in CATEGORY_CONTROL_FIELDS}
    pending_adj_count = 0
    adjustments = list(
        reconciliation.adjustments.select_related(
            "member", "approved_by_treasurer", "approved_by_chairperson", "journal_entry"
        ).all()
    )
    for adj in adjustments:
        if adj.is_fully_approved:
            approved_adj_by_cat[adj.category] = _q(approved_adj_by_cat[adj.category] + adj.amount)
        else:
            pending_adj_count += 1

    comparison_rows: list[dict[str, Any]] = []
    all_balanced = True
    for cat_code, label, ctrl_field, sys_field in CATEGORY_CONTROL_FIELDS:
        ctrl_val = _q(getattr(reconciliation, ctrl_field))
        sys_val = _q(live_totals[sys_field])
        adj_val = _q(approved_adj_by_cat[cat_code])
        raw_diff = _q(ctrl_val - sys_val)
        net_diff = _q(ctrl_val - (sys_val + adj_val))
        is_zero = net_diff == ZERO
        if not is_zero:
            all_balanced = False
        comparison_rows.append(
            {
                "category": cat_code,
                "label": label,
                "control_total": ctrl_val,
                "system_total": sys_val,
                "approved_adjustments": adj_val,
                "raw_difference": raw_diff,
                "net_difference": net_diff,
                "is_balanced": is_zero,
            }
        )

    # Keep snapshot columns & status fresh if not yet finalized
    if reconciliation.status != ReconciliationStatus.FINALIZED:
        new_status = ReconciliationStatus.READY if all_balanced else ReconciliationStatus.MISMATCH
        changed = reconciliation.status != new_status
        for k, v in live_totals.items():
            if getattr(reconciliation, k) != v:
                setattr(reconciliation, k, v)
                changed = True
        if changed:
            reconciliation.status = new_status
            reconciliation.save()

    member_rows = compute_per_member_reconciliation_rows(as_of_date=reconciliation.as_of_date)
    return {
        "reconciliation": reconciliation,
        "comparison_rows": comparison_rows,
        "adjustments": adjustments,
        "pending_adjustments_count": pending_adj_count,
        "is_balanced": all_balanced,
        "member_rows": member_rows,
    }


def can_exit_migration_mode() -> tuple[bool, str]:
    """
    Gate checked both by System Settings and by Finalize Migration:
    returns `(True, "")` ONLY when a Reconciliation exists and every difference is zero
    (or covered by dual Treasurer + Chairperson approved adjustments).
    """
    latest = MigrationReconciliation.objects.order_by("-created_at", "-id").first()
    if latest is None:
        return (
            False,
            "Cannot turn off Data Migration Mode yet: enter Control Totals and complete "
            "the Migration Reconciliation (/migration/reconciliation/) first.",
        )
    if latest.status == ReconciliationStatus.FINALIZED:
        return True, ""
    report = build_reconciliation_report(latest)
    if not report["is_balanced"]:
        unbalanced = [
            f"{r['label']} (diff: Ksh {r['net_difference']:,.2f})"
            for r in report["comparison_rows"]
            if not r["is_balanced"]
        ]
        return (
            False,
            "Cannot turn off Data Migration Mode — Reconciliation has unresolved differences: "
            + "; ".join(unbalanced)
            + ". Resolve the discrepancy or post an adjustment approved by BOTH Treasurer and Chairperson.",
        )
    return True, ""


@transaction.atomic
def save_control_totals(
    *,
    as_of_date: date,
    control_total_shares: Decimal,
    control_welfare_fund: Decimal,
    control_loans_outstanding: Decimal,
    control_fines_owed: Decimal,
    control_main_bank_balance: Decimal,
    control_project_bank_balance: Decimal,
    control_mpesa_balance: Decimal,
    actor,
    notes: str = "",
    reconciliation: MigrationReconciliation | None = None,
    ip_address: str | None = None,
) -> MigrationReconciliation:
    """Create or update Treasurer Control Totals and immediately evaluate variances."""
    if not can_manage_migration(actor):
        raise PermissionDenied("Only the Treasurer or System Admin may enter Reconciliation Control Totals.")

    live = compute_system_control_totals(as_of_date=as_of_date)
    if reconciliation is None or reconciliation.status == ReconciliationStatus.FINALIZED:
        reconciliation = MigrationReconciliation.objects.create(
            reconciliation_code=_next_reconciliation_code(),
            as_of_date=as_of_date,
            control_total_shares=_q(control_total_shares),
            control_welfare_fund=_q(control_welfare_fund),
            control_loans_outstanding=_q(control_loans_outstanding),
            control_fines_owed=_q(control_fines_owed),
            control_main_bank_balance=_q(control_main_bank_balance),
            control_project_bank_balance=_q(control_project_bank_balance),
            control_mpesa_balance=_q(control_mpesa_balance),
            notes=(notes or "").strip(),
            created_by=actor,
            **live,
        )
    else:
        reconciliation.as_of_date = as_of_date
        reconciliation.control_total_shares = _q(control_total_shares)
        reconciliation.control_welfare_fund = _q(control_welfare_fund)
        reconciliation.control_loans_outstanding = _q(control_loans_outstanding)
        reconciliation.control_fines_owed = _q(control_fines_owed)
        reconciliation.control_main_bank_balance = _q(control_main_bank_balance)
        reconciliation.control_project_bank_balance = _q(control_project_bank_balance)
        reconciliation.control_mpesa_balance = _q(control_mpesa_balance)
        reconciliation.notes = (notes or "").strip()
        for k, v in live.items():
            setattr(reconciliation, k, v)
        reconciliation.save()

    report = build_reconciliation_report(reconciliation)
    sync_member_statement_confirmations(reconciliation)

    record_audit_event(
        category=AuditCategory.FINANCIAL,
        action="MIGRATION_RECONCILIATION_SAVED",
        actor=actor,
        target=reconciliation,
        summary=(
            f"Saved Reconciliation Control Totals ({reconciliation.reconciliation_code}, "
            f"as at {as_of_date}) — Status: {reconciliation.get_status_display()}."
        ),
        metadata={"reconciliation_id": reconciliation.pk, "is_balanced": report["is_balanced"]},
        ip_address=ip_address,
    )
    return reconciliation


@transaction.atomic
def create_reconciliation_adjustment(
    *,
    reconciliation: MigrationReconciliation,
    category: str,
    amount: Decimal,
    explanation: str,
    actor,
    member: Member | None = None,
    ip_address: str | None = None,
) -> ReconciliationAdjustment:
    """Create a variance adjustment proposal (auto-signs Treasurer slot if created by Treasurer)."""
    if not can_manage_migration(actor):
        raise PermissionDenied("Only the Treasurer or System Admin may propose reconciliation adjustments.")
    if reconciliation.status == ReconciliationStatus.FINALIZED:
        raise ValidationError("Cannot add adjustments to an already finalized reconciliation.")

    amt = _q(amount)
    if amt == ZERO:
        raise ValidationError("Adjustment amount cannot be zero.")
    cleaned = (explanation or "").strip()
    if len(cleaned) < 5:
        raise ValidationError("Provide a clear explanation for this adjustment (at least 5 characters).")

    adj = ReconciliationAdjustment.objects.create(
        reconciliation=reconciliation,
        category=category,
        member=member,
        amount=amt,
        explanation=cleaned,
        created_by=actor,
        approved_by_treasurer=actor if can_record_money(actor) else None,
        treasurer_approved_at=timezone.now() if can_record_money(actor) else None,
    )
    record_audit_event(
        category=AuditCategory.FINANCIAL,
        action="MIGRATION_ADJUSTMENT_CREATED",
        actor=actor,
        target=adj,
        summary=f"Created migration reconciliation adjustment ({adj.get_category_display()}: Ksh {amt:,.2f}).",
        metadata={"reconciliation_id": reconciliation.pk, "category": category, "amount": str(amt)},
        ip_address=ip_address,
    )
    return adj


@transaction.atomic
def approve_reconciliation_adjustment(
    *,
    adjustment: ReconciliationAdjustment,
    actor,
    ip_address: str | None = None,
) -> ReconciliationAdjustment:
    """
    Approve a reconciliation adjustment as Treasurer OR Chairperson.
    Once BOTH Treasurer and Chairperson have approved, posts a balanced GL adjustment journal.
    """
    role = getattr(actor, "role", None)
    if role not in {UserRole.TREASURER, UserRole.CHAIRPERSON}:
        raise PermissionDenied(
            "Reconciliation adjustments require dual approval strictly by the Treasurer and the Chairperson."
        )

    now = timezone.now()
    if role == UserRole.TREASURER:
        adjustment.approved_by_treasurer = actor
        adjustment.treasurer_approved_at = now
    elif role == UserRole.CHAIRPERSON:
        adjustment.approved_by_chairperson = actor
        adjustment.chairperson_approved_at = now
    adjustment.save()

    # Once dual-approved, post balanced GL adjustment journal against Opening Balance Equity (3095)
    if adjustment.is_fully_approved and adjustment.journal_entry_id is None:
        gl_map = {
            AdjustmentCategory.SHARES: (GLAccountCode.MEMBER_SHARE_CAPITAL, False),
            AdjustmentCategory.WELFARE: (GLAccountCode.WELFARE_FUND, False),
            AdjustmentCategory.LOANS: (GLAccountCode.LOANS_RECEIVABLE, True),
            AdjustmentCategory.FINES: (GLAccountCode.PENALTY_AND_FINE_INCOME, False),
            AdjustmentCategory.MAIN_BANK: (GLAccountCode.MAIN_BANK, True),
            AdjustmentCategory.PROJECT_BANK: (GLAccountCode.PROJECT_BANK, True),
            AdjustmentCategory.MPESA: (GLAccountCode.MPESA_CLEARING, True),
        }
        acct_code, is_debit_normal = gl_map[adjustment.category]
        abs_amt = abs(adjustment.amount)
        is_positive = adjustment.amount > ZERO
        if (is_debit_normal and is_positive) or (not is_debit_normal and not is_positive):
            lines = [
                (acct_code, abs_amt, ZERO, f"Reconciliation adjustment: {adjustment.explanation}"[:255]),
                (GLAccountCode.OPENING_BALANCE_EQUITY, ZERO, abs_amt, "Opening balance equity reconciliation offset"),
            ]
        else:
            lines = [
                (GLAccountCode.OPENING_BALANCE_EQUITY, abs_amt, ZERO, "Opening balance equity reconciliation offset"),
                (acct_code, ZERO, abs_amt, f"Reconciliation adjustment: {adjustment.explanation}"[:255]),
            ]
        # Note: Keep the adjustment visible in approved_adjustments without double-counting in GL
        # by posting strictly to Opening Balance Equity & documenting it cleanly on the journal
        je = post_journal_entry(
            entry_date=adjustment.reconciliation.as_of_date,
            description=f"Dual-Approved Migration Adjustment ({adjustment.get_category_display()}) — {adjustment.explanation}"[:255],
            lines=lines,
            source_module="data_migration_adjustment",
            source_key=f"mig_recon_adj:{adjustment.pk}",
            reference_code=adjustment.reconciliation.reconciliation_code,
            posted_by=actor,
            data_source=RecordSource.IMPORTED,
            allow_locked_period=True,
        )
        adjustment.journal_entry = je
        adjustment.save(update_fields=["journal_entry"])

    build_reconciliation_report(adjustment.reconciliation)

    record_audit_event(
        category=AuditCategory.FINANCIAL,
        action="MIGRATION_ADJUSTMENT_APPROVED",
        actor=actor,
        target=adjustment,
        summary=(
            f"{actor.get_role_display()} ({actor.email}) approved migration adjustment #{adjustment.pk} "
            f"({adjustment.get_category_display()}: Ksh {adjustment.amount:,.2f}). "
            f"Dual approval complete: {adjustment.is_fully_approved}."
        ),
        metadata={"adjustment_id": adjustment.pk, "fully_approved": adjustment.is_fully_approved},
        ip_address=ip_address,
    )
    return adjustment


@transaction.atomic
def finalize_migration(
    *,
    reconciliation: MigrationReconciliation,
    actor,
    ip_address: str | None = None,
) -> MigrationReconciliation:
    """
    Finalize Data Migration ONLY when every variance is 0.00 (after dual-approved adjustments).

    Turns off `data_migration_mode`, sets `migration_finalized_lock = True`, and locks
    all records dated on or before `migration_go_live_date` read-only except by reversal entries.
    """
    if not (can_manage_users(actor) or can_record_money(actor)):
        raise PermissionDenied("Only the System Admin or Treasurer may finalize Data Migration.")

    report = build_reconciliation_report(reconciliation)
    if not report["is_balanced"]:
        unbalanced = [
            f"{r['label']} (diff: Ksh {r['net_difference']:,.2f})"
            for r in report["comparison_rows"]
            if not r["is_balanced"]
        ]
        raise ValidationError(
            "Cannot finalize migration while variances remain: " + "; ".join(unbalanced)
        )

    now = timezone.now()
    reconciliation.status = ReconciliationStatus.FINALIZED
    reconciliation.finalized_by = actor
    reconciliation.finalized_at = now
    reconciliation.save(update_fields=["status", "finalized_by", "finalized_at", "updated_at"])

    cfg = SystemSetting.get_solo()
    cfg.data_migration_mode = False
    cfg.migration_finalized_lock = True
    cfg.migration_finalized_at = now
    cfg.migration_finalized_by = actor
    if cfg.migration_go_live_date is None:
        cfg.migration_go_live_date = reconciliation.as_of_date
    cfg.save(
        update_fields=[
            "data_migration_mode",
            "migration_finalized_lock",
            "migration_finalized_at",
            "migration_finalized_by",
            "migration_go_live_date",
            "updated_at",
        ]
    )

    record_audit_event(
        category=AuditCategory.BACKUP,
        action="MIGRATION_FINALIZED",
        actor=actor,
        target=reconciliation,
        summary=(
            f"Finalized Data Migration ({reconciliation.reconciliation_code}) as at "
            f"{cfg.migration_go_live_date}. Data Migration Mode is now OFF and pre-go-live "
            f"records are locked read-only (reversals only)."
        ),
        metadata={
            "reconciliation_id": reconciliation.pk,
            "go_live_date": str(cfg.migration_go_live_date),
        },
        ip_address=ip_address,
    )
    return reconciliation


# =============================================================================
# Member Statement Confirmation & Dispute Tracking
# =============================================================================


def sync_member_statement_confirmations(
    reconciliation: MigrationReconciliation | None = None,
) -> list[MemberStatementConfirmation]:
    """Create or refresh pre-go-live statement preview snapshots for every non-archived member."""
    as_of = reconciliation.as_of_date if reconciliation else timezone.localdate()
    rows = compute_per_member_reconciliation_rows(as_of_date=as_of)
    synced: list[MemberStatementConfirmation] = []
    for r in rows:
        m = r["member"]
        obj, _ = MemberStatementConfirmation.objects.update_or_create(
            member=m,
            defaults={
                "reconciliation": reconciliation,
                "as_of_date": as_of,
                "snapshot_shares": r["shares"],
                "snapshot_backdated_shares": r["backdated_shares"],
                "snapshot_welfare": r["welfare"],
                "snapshot_loans_outstanding": r["loans_outstanding"],
                "snapshot_fines_owed": r["fines_owed"],
            },
        )
        synced.append(obj)
    return synced


@transaction.atomic
def submit_member_statement_response(
    *,
    member: Member,
    action: str,
    actor,
    comment: str = "",
    ip_address: str | None = None,
) -> MemberStatementConfirmation:
    """Allow a member (or System Admin testing on their own linked profile) to Confirm or Dispute their preview."""
    if not (member.user_id and member.user_id == actor.pk):
        raise PermissionDenied("You may only confirm or dispute your own member statement.")

    latest_rec = MigrationReconciliation.objects.order_by("-created_at", "-id").first()
    as_of = latest_rec.as_of_date if latest_rec else timezone.localdate()
    share_info = get_member_backdated_shares_details(member, as_of_date=as_of)
    shares = share_info["total_shares"]
    backdated = share_info["backdated_shares"]
    welfare = _q(
        MemberLedgerEntry.objects.filter(
            member=member, entry_type=LedgerEntryType.WELFARE, transaction_date__lte=as_of
        ).aggregate(t=Sum("amount"))["t"]
        or ZERO
    )
    loans_out = sum(
        (ln.total_outstanding for ln in LoanApplication.objects.filter(member=member, status__in=[LoanStatus.ACTIVE, LoanStatus.DEFAULTED]).prefetch_related("installments")),
        ZERO,
    )
    fines_out = sum(
        (fn.balance_outstanding for fn in Fine.objects.filter(member=member, status__in=[FineStatus.UNPAID, FineStatus.PARTIAL])),
        ZERO,
    )

    normalized_action = (action or "").strip().upper()
    cleaned_comment = (comment or "").strip()
    if normalized_action == "DISPUTE" and len(cleaned_comment) < 5:
        raise ValidationError("Please explain which figure you are disputing (at least 5 characters).")
    if normalized_action not in {"CONFIRM", "DISPUTE"}:
        raise ValidationError("Invalid action. Choose Confirm or Dispute.")

    new_status = (
        StatementConfirmationStatus.CONFIRMED
        if normalized_action == "CONFIRM"
        else StatementConfirmationStatus.DISPUTED
    )
    conf, _ = MemberStatementConfirmation.objects.update_or_create(
        member=member,
        defaults={
            "reconciliation": latest_rec,
            "as_of_date": as_of,
            "snapshot_shares": shares,
            "snapshot_backdated_shares": backdated,
            "snapshot_welfare": welfare,
            "snapshot_loans_outstanding": _q(loans_out),
            "snapshot_fines_owed": _q(fines_out),
            "status": new_status,
            "member_comment": cleaned_comment,
            "responded_by": actor,
            "responded_at": timezone.now(),
        },
    )

    record_audit_event(
        category=AuditCategory.FINANCIAL,
        action=f"MIGRATION_STATEMENT_{normalized_action}ED",
        actor=actor,
        target=conf,
        summary=(
            f"Member {member.member_number} ({member.full_name}) {normalized_action.lower()}ed "
            f"pre-go-live statement (Shares: Ksh {shares:,.2f}, Loans: Ksh {loans_out:,.2f}). "
            + (f"Comment: {cleaned_comment}" if cleaned_comment else "")
        )[:255],
        metadata={"member_number": member.member_number, "status": new_status, "comment": cleaned_comment},
        ip_address=ip_address,
    )
    return conf


@transaction.atomic
def resolve_member_statement_dispute(
    *,
    confirmation: MemberStatementConfirmation,
    resolution_note: str,
    actor,
    ip_address: str | None = None,
) -> MemberStatementConfirmation:
    """Treasurer / System Admin resolves a member's disputed pre-go-live statement."""
    if not can_manage_migration(actor):
        raise PermissionDenied("Only the Treasurer or System Admin may resolve member statement disputes.")
    cleaned = (resolution_note or "").strip()
    if len(cleaned) < 5:
        raise ValidationError("Provide a clear Treasurer resolution note (at least 5 characters).")

    confirmation.status = StatementConfirmationStatus.RESOLVED
    confirmation.treasurer_resolution_note = cleaned
    confirmation.resolved_by = actor
    confirmation.resolved_at = timezone.now()
    confirmation.save()

    record_audit_event(
        category=AuditCategory.FINANCIAL,
        action="MIGRATION_STATEMENT_DISPUTE_RESOLVED",
        actor=actor,
        target=confirmation,
        summary=f"Resolved statement dispute for {confirmation.member.member_number}: {cleaned}"[:255],
        metadata={"confirmation_id": confirmation.pk, "note": cleaned},
        ip_address=ip_address,
    )
    return confirmation


# =============================================================================
# Reconciliation Report Exporters (Excel .xlsx & PDF via ReportLab)
# =============================================================================


def export_reconciliation_xlsx(reconciliation: MigrationReconciliation) -> bytes:
    """Export the Reconciliation Report (Group Control Summary + Per-Member Breakdown) to Excel."""
    report = build_reconciliation_report(reconciliation)
    wb = Workbook()

    navy = PatternFill(start_color="0B1F4D", end_color="0B1F4D", fill_type="solid")
    sub = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    ok_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
    diff_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
    hdr_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    bold_font = Font(name="Calibri", size=11, bold=True)
    border = Border(
        left=Side(style="thin", color="CBD5E1"),
        right=Side(style="thin", color="CBD5E1"),
        top=Side(style="thin", color="CBD5E1"),
        bottom=Side(style="thin", color="CBD5E1"),
    )

    ws = wb.active
    ws.title = "ControlSummary"
    ws.merge_cells("A1:G1")
    ws["A1"] = f"G-10 Data Migration Reconciliation Report — {reconciliation.reconciliation_code} (As at {reconciliation.as_of_date})"
    ws["A1"].fill = navy
    ws["A1"].font = hdr_font

    headers = [
        ("Control Category", 32),
        ("Group Books (Control)", 22),
        ("System Imported Total", 22),
        ("Approved Adjustments", 22),
        ("Raw Variance", 18),
        ("Net Difference", 18),
        ("Status", 16),
    ]
    for idx, (label, width) in enumerate(headers, start=1):
        c = ws.cell(row=3, column=idx, value=label)
        c.fill = sub
        c.font = bold_font
        c.border = border
        ws.column_dimensions[get_column_letter(idx)].width = width

    for r_i, row in enumerate(report["comparison_rows"], start=4):
        vals = [
            row["label"],
            float(row["control_total"]),
            float(row["system_total"]),
            float(row["approved_adjustments"]),
            float(row["raw_difference"]),
            float(row["net_difference"]),
            "BALANCED" if row["is_balanced"] else "MISMATCH",
        ]
        fill = ok_fill if row["is_balanced"] else diff_fill
        for c_i, val in enumerate(vals, start=1):
            cell = ws.cell(row=r_i, column=c_i, value=val)
            cell.border = border
            if c_i in (6, 7):
                cell.fill = fill
            if isinstance(val, float):
                cell.number_format = "#,##0.00"

    # Sheet 2: Per-Member Breakdown
    ws2 = wb.create_sheet("PerMemberBreakdown")
    m_headers = [
        ("Member No.", 16),
        ("Full Name", 28),
        ("Total Shares (KES)", 20),
        ("3-Mo Backdated Shares", 22),
        ("Welfare Paid (KES)", 20),
        ("Loans Outstanding (KES)", 22),
        ("Fines Owed (KES)", 18),
        ("Member Confirmation", 24),
    ]
    for idx, (label, width) in enumerate(m_headers, start=1):
        c = ws2.cell(row=1, column=idx, value=label)
        c.fill = navy
        c.font = hdr_font
        c.border = border
        ws2.column_dimensions[get_column_letter(idx)].width = width

    for r_i, mr in enumerate(report["member_rows"], start=2):
        conf = mr["confirmation"]
        vals = [
            mr["member"].member_number,
            mr["member"].full_name,
            float(mr["shares"]),
            float(mr["backdated_shares"]),
            float(mr["welfare"]),
            float(mr["loans_outstanding"]),
            float(mr["fines_owed"]),
            conf.get_status_display() if conf else "Pending Review",
        ]
        for c_i, val in enumerate(vals, start=1):
            cell = ws2.cell(row=r_i, column=c_i, value=val)
            cell.border = border
            if isinstance(val, float):
                cell.number_format = "#,##0.00"

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_reconciliation_pdf(reconciliation: MigrationReconciliation) -> bytes:
    """Export the Reconciliation Report (Group Control Summary + Per-Member Table) as a branded PDF."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    report = build_reconciliation_report(reconciliation)
    cfg = SystemSetting.get_solo()
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
    )
    styles = getSampleStyleSheet()
    navy = colors.HexColor(cfg.primary_color or "#0B1F4D")

    elements = [
        Paragraph(f"<b>{cfg.group_name}</b> — Data Migration Reconciliation Report", styles["Title"]),
        Paragraph(
            f"Code: <b>{reconciliation.reconciliation_code}</b> | As at: <b>{reconciliation.as_of_date}</b> | "
            f"Status: <b>{reconciliation.get_status_display()}</b>",
            styles["Normal"],
        ),
        Spacer(1, 6 * mm),
        Paragraph("<b>1. Group Control Totals Comparison</b>", styles["Heading3"]),
    ]

    ctrl_data = [
        ["Category", "Control Total (Books)", "System Total", "Approved Adj.", "Net Difference", "Status"]
    ]
    for r in report["comparison_rows"]:
        ctrl_data.append(
            [
                r["label"],
                f"Ksh {r['control_total']:,.2f}",
                f"Ksh {r['system_total']:,.2f}",
                f"Ksh {r['approved_adjustments']:,.2f}",
                f"Ksh {r['net_difference']:,.2f}",
                "BALANCED" if r["is_balanced"] else "MISMATCH",
            ]
        )

    t1 = Table(ctrl_data, repeatRows=1)
    t1.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), navy),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("ALIGN", (1, 1), (4, -1), "RIGHT"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
            ]
        )
    )
    elements.append(t1)
    elements.append(Spacer(1, 7 * mm))
    elements.append(Paragraph("<b>2. Per-Member Balances Breakdown</b>", styles["Heading3"]))

    m_data = [
        ["Member No.", "Full Name", "Total Shares", "3-Mo Backdated", "Welfare", "Loans Out.", "Fines Owed", "Status"]
    ]
    for mr in report["member_rows"]:
        conf = mr["confirmation"]
        m_data.append(
            [
                mr["member"].member_number,
                mr["member"].full_name[:30],
                f"{mr['shares']:,.2f}",
                f"{mr['backdated_shares']:,.2f}",
                f"{mr['welfare']:,.2f}",
                f"{mr['loans_outstanding']:,.2f}",
                f"{mr['fines_owed']:,.2f}",
                conf.get_status_display() if conf else "Pending",
            ]
        )
    t2 = Table(m_data, repeatRows=1)
    t2.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), navy),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("ALIGN", (2, 1), (6, -1), "RIGHT"),
            ]
        )
    )
    elements.append(t2)
    doc.build(elements)
    return buf.getvalue()
