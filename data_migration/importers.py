"""
Chunked, transactional Data Migration Import Engine, GL Double-Entry Poster,
Post-Import Snapshot Recalculator, and Full Batch Rollback Service.

Every imported record:
- Is stamped `data_source = RecordSource.IMPORTED` and `import_batch_id = batch.pk`
- Posts balanced double-entry GL journals dated at the original historical date
  (or against `3095 Opening Balance Equity` for cut-over Opening Balances)
- Never triggers notifications, SMS, emails, auto-penalties, or retroactive approvals
- Records created PKs in `ImportBatch.created_objects_manifest` for 100% atomic rollback
"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Any

from django.apps import apps
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone

from accounts.permissions import can_manage_migration
from contributions.models import (
    ContributionReceipt,
    EntryShareAccount,
    EntryShareInstallment,
    EntryShareStatus,
    InstallmentStatus,
    InstallmentType,
    LedgerEntryType,
    MemberLedgerEntry,
    MonthlyShareContribution,
    MonthlyShareStatus,
    PaymentMethod,
    WelfareContribution,
    WelfareStatus,
)
from contributions.services import (
    add_months,
    generate_next_receipt_number,
    month_end_date,
    split_amount_into_installments,
)
from core.audit import record_audit_event
from core.cache_utils import invalidate_dashboard_cache
from core.constants import ConstitutionKey, RecordSource
from core.migration_guard import is_migration_finalized
from core.models import AuditCategory
from core.services import get_decimal_setting_as_of, get_int_setting_as_of
from core.system_settings_models import SystemSetting
from data_migration.models import (
    ImportBatch,
    ImportBatchStatus,
    MigrationDataType,
)
from data_migration.validators import (
    ValidationResult,
    parse_tabular_file,
    validate_migration_rows,
)
from finance.accounting import (
    bank_account_code_for_payment_method,
    post_journal_entry,
    seed_chart_of_accounts,
)
from finance.accounting_models import GLAccountCode, JournalEntry
from finance.models import (
    DividendAllocation,
    DividendCycle,
    DividendCycleStatus,
    Fine,
    FinePayment,
    FineStatus,
    FineType,
)
from governance.leadership_models import OfficeBearerTerm, TermStatus
from investments.models import (
    InvestmentProject,
    InvestmentProjectStatus,
    ProjectMemberContribution,
    ProjectMemberHolding,
)
from loans.models import (
    InterestMethod,
    LoanApplication,
    LoanInstallment,
    LoanInstallmentStatus,
    LoanRepayment,
    LoanStatus,
    LoanType,
    RepaymentSource,
)
from loans.services import generate_repayment_schedule
from meetings.models import Meeting, MeetingAttendance, MeetingStatus
from members.models import Member, NextOfKin
from welfare.models import WelfareClaim, WelfareClaimStatus, WelfareRefund

ZERO = Decimal("0.00")
TWO_PLACES = Decimal("0.01")


def _q(val: Decimal) -> Decimal:
    return Decimal(val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _next_batch_code() -> str:
    year = timezone.localdate().year
    prefix = f"G10-IMP-{year}-"
    existing = ImportBatch.objects.filter(batch_code__startswith=prefix).values_list(
        "batch_code", flat=True
    )
    max_seq = 0
    for code in existing:
        m = re.search(r"(\d+)$", code or "")
        if m:
            max_seq = max(max_seq, int(m.group(1)))
    return f"{prefix}{max_seq + 1:04d}"


def _next_code_simple(model_cls, field_name: str, prefix: str) -> str:
    existing = model_cls.objects.filter(**{f"{field_name}__startswith": prefix}).values_list(
        field_name, flat=True
    )
    max_seq = 0
    for code in existing:
        m = re.search(r"(\d+)$", code or "")
        if m:
            max_seq = max(max_seq, int(m.group(1)))
    return f"{prefix}{max_seq + 1:04d}"


def _sync_receipt_sequence_floor(imported_receipt_numbers: list[str]) -> None:
    """Ensure `SystemSetting.next_receipt_number` stays strictly higher than any imported receipt sequence."""
    highest = 0
    for rno in imported_receipt_numbers:
        m = re.search(r"(\d+)$", rno or "")
        if m:
            highest = max(highest, int(m.group(1)))
    if highest > 0:
        cfg = SystemSetting.get_solo()
        if highest + 1 > (cfg.next_receipt_number or 1):
            cfg.next_receipt_number = highest + 1
            cfg.save(update_fields=["next_receipt_number"])


def _track(manifest: dict[str, list[int]], obj) -> None:
    if obj is None or getattr(obj, "pk", None) is None:
        return
    key = f"{obj._meta.app_label}.{obj._meta.model_name}"
    manifest.setdefault(key, []).append(obj.pk)


def _iter_chunks(items: list[Any], chunk_size: int):
    step = max(1, int(chunk_size or 200))
    for i in range(0, len(items), step):
        yield items[i : i + step]


def _build_opening_balance_loan_schedule(
    *,
    loan: LoanApplication,
    opening_principal: Decimal,
    opening_interest: Decimal,
    opening_penalty: Decimal,
    next_due_date: date,
    remaining_installments: int,
) -> list[LoanInstallment]:
    """
    Generate remaining `LoanInstallment` rows for an active running loan brought in
    via Opening Balance mode (outstanding principal, interest to date, penalty to date,
    next due date, remaining instalments).
    """
    n = max(1, int(remaining_installments))
    prin_parts = split_amount_into_installments(opening_principal, n)
    int_parts = split_amount_into_installments(opening_interest, n)
    installments: list[LoanInstallment] = []
    running_bal = _q(opening_principal)

    for idx in range(n):
        p_due = prin_parts[idx]
        i_due = int_parts[idx]
        pen_acc = _q(opening_penalty) if idx == 0 else ZERO
        closing = _q(max(ZERO, running_bal - p_due))
        due = add_months(next_due_date, idx)
        installments.append(
            LoanInstallment(
                loan=loan,
                installment_number=idx + 1,
                due_date=due,
                opening_balance=running_bal,
                principal_due=p_due,
                interest_due=i_due,
                closing_balance=closing,
                penalty_accrued=pen_acc,
                status=LoanInstallmentStatus.PENDING,
            )
        )
        running_bal = closing
    return installments


def _import_chunk(
    *,
    data_type: str,
    chunk: list[dict[str, Any]],
    batch: ImportBatch,
    actor,
    manifest: dict[str, list[int]],
    imported_receipts: list[str],
    state: dict[str, Any],
) -> tuple[int, int]:
    """Import one chunk of validated rows inside the batch atomic transaction."""
    created_rows = 0
    updated_rows = 0

    if data_type == MigrationDataType.MEMBERS:
        for row in chunk:
            m = Member.objects.create(
                member_number=row["member_number"],
                full_name=row["full_name"],
                id_number=row["id_number"],
                phone=row["phone"],
                email=row["email"],
                membership_type=row["membership_type"],
                date_joined=row["date_joined"],
                status=row["status"],
                created_by=actor,
                updated_by=actor,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, m)
            created_rows += 1

    elif data_type == MigrationDataType.NEXT_OF_KIN:
        for row in chunk:
            nok = NextOfKin.objects.create(
                member=row["member"],
                full_name=row["full_name"],
                relationship=row["relationship"],
                phone=row["phone"],
                id_number=row["id_number"],
                allocation_percentage=row["allocation_percentage"],
                is_primary=row["is_primary"],
                is_trustee=row["is_trustee"],
                email=row["email"],
                address=row["address"],
                recorded_by=actor,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, nok)
            created_rows += 1

    elif data_type == MigrationDataType.ENTRY_SHARES:
        for row in chunk:
            member = row["member"]
            tx_date = row["payment_date"]
            total_req = row["total_entry_share"]
            amt_paid = row["amount_paid"]
            method = row["payment_method"]
            receipt_no = row["receipt_number"] or generate_next_receipt_number(tx_date)
            imported_receipts.append(receipt_no)

            acct = EntryShareAccount.objects.filter(member=member).first()
            if acct is None:
                months = get_int_setting_as_of(
                    ConstitutionKey.FOUNDING_ENTRY_SHARE_MONTHS
                    if member.is_founding
                    else ConstitutionKey.JOINING_BALANCE_MONTHS,
                    tx_date,
                )
                acct = EntryShareAccount.objects.create(
                    member=member,
                    membership_type=member.membership_type,
                    total_required=total_req,
                    required_deposit=ZERO if member.is_founding else min(total_req, get_decimal_setting_as_of(ConstitutionKey.JOINING_CASH_DEPOSIT, tx_date)),
                    balance_required=total_req if member.is_founding else max(ZERO, total_req - get_decimal_setting_as_of(ConstitutionKey.JOINING_CASH_DEPOSIT, tx_date)),
                    start_date=member.date_joined,
                    due_date=add_months(member.date_joined, max(1, months)),
                    amount_paid=ZERO,
                    status=EntryShareStatus.PENDING,
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, acct)
                inst = EntryShareInstallment.objects.create(
                    entry_account=acct,
                    installment_number=1,
                    installment_type=InstallmentType.INSTALLMENT,
                    due_date=tx_date,
                    amount_due=total_req,
                    amount_paid=ZERO,
                    status=InstallmentStatus.PENDING,
                )
                _track(manifest, inst)
            else:
                inst = acct.installments.order_by("installment_number").first()

            acct.amount_paid = _q(acct.amount_paid + amt_paid)
            if acct.amount_paid >= acct.total_required:
                acct.status = EntryShareStatus.COMPLETED
            else:
                acct.status = EntryShareStatus.PARTIAL
            acct.save(update_fields=["amount_paid", "status", "updated_at"])
            if inst is not None:
                inst.amount_paid = _q(inst.amount_paid + amt_paid)
                inst.paid_date = tx_date
                inst.status = InstallmentStatus.PAID if inst.amount_paid >= inst.amount_due else InstallmentStatus.PARTIAL
                inst.save(update_fields=["amount_paid", "paid_date", "status"])

            receipt = ContributionReceipt.objects.create(
                receipt_number=receipt_no,
                member=member,
                receipt_date=tx_date,
                payment_method=method,
                payment_reference=row["reference"],
                total_amount=amt_paid,
                issued_by=actor,
                notes=row["notes"] or f"Imported entry share ({batch.batch_code})",
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, receipt)

            ldg = MemberLedgerEntry.objects.create(
                member=member,
                receipt=receipt,
                entry_type=LedgerEntryType.ENTRY_SHARE_INSTALLMENT,
                amount=amt_paid,
                transaction_date=tx_date,
                entry_installment=inst,
                recorded_by=actor,
                reference_code=receipt_no,
                description=f"Imported Entry Share Payment ({receipt_no})",
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, ldg)

            cash_acct = bank_account_code_for_payment_method(method)
            je = post_journal_entry(
                entry_date=tx_date,
                description=f"Imported Entry Share {receipt_no} — {member.member_number}",
                lines=[
                    (cash_acct, amt_paid, ZERO, f"Entry share received ({member.member_number})"),
                    (GLAccountCode.MEMBER_SHARE_CAPITAL, ZERO, amt_paid, f"Entry share capital ({member.member_number})"),
                ],
                source_module="data_migration",
                source_key=f"mig_entry_share:{batch.pk}:{receipt.pk}",
                reference_code=receipt_no,
                posted_by=actor,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
                allow_locked_period=True,
            )
            _track(manifest, je)
            created_rows += 1

    elif data_type == MigrationDataType.MONTHLY_CONTRIBUTIONS:
        for row in chunk:
            member = row["member"]
            y, m = row["year"], row["month"]
            tx_date = row["payment_date"]
            share_paid = row["share_paid"]
            welfare_paid = row["welfare_paid"]
            total_amt = _q(share_paid + welfare_paid)
            method = row["payment_method"]
            receipt_no = row["receipt_number"] or generate_next_receipt_number(tx_date)
            imported_receipts.append(receipt_no)
            due = month_end_date(y, m)

            # Honor historic constitutional rates via effective_from / amendment history
            hist_share_rate = _q(get_decimal_setting_as_of(ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION, due))
            hist_welfare_rate = _q(get_decimal_setting_as_of(ConstitutionKey.MONTHLY_WELFARE_CONTRIBUTION, due))

            receipt = ContributionReceipt.objects.create(
                receipt_number=receipt_no,
                member=member,
                receipt_date=tx_date,
                payment_method=method,
                payment_reference=row["reference"],
                total_amount=total_amt,
                issued_by=actor,
                notes=row["notes"] or f"Imported {y}-{m:02d} contribution ({batch.batch_code})",
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, receipt)

            je_lines = [
                (
                    bank_account_code_for_payment_method(method),
                    total_amt,
                    ZERO,
                    f"Imported contribution {receipt_no} ({member.member_number})",
                )
            ]

            if share_paid > ZERO:
                obs, obs_created = MonthlyShareContribution.objects.get_or_create(
                    member=member,
                    year=y,
                    month=m,
                    defaults={
                        "due_date": due,
                        "amount_due": hist_share_rate,
                        "amount_paid": ZERO,
                        "status": MonthlyShareStatus.PENDING,
                        "data_source": RecordSource.IMPORTED,
                        "import_batch_id": batch.pk,
                    },
                )
                if obs_created:
                    _track(manifest, obs)
                obs.amount_paid = _q(obs.amount_paid + share_paid)
                obs.paid_date = tx_date
                obs.status = (
                    MonthlyShareStatus.PAID
                    if obs.amount_paid >= obs.amount_due
                    else MonthlyShareStatus.PARTIAL
                )
                obs.save(update_fields=["amount_paid", "paid_date", "status", "updated_at"])

                s_ldg = MemberLedgerEntry.objects.create(
                    member=member,
                    receipt=receipt,
                    entry_type=LedgerEntryType.MONTHLY_SHARE,
                    amount=share_paid,
                    transaction_date=tx_date,
                    period_year=y,
                    period_month=m,
                    monthly_share=obs,
                    recorded_by=actor,
                    reference_code=receipt_no,
                    description=f"Imported Monthly Share ({obs.period_label})",
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, s_ldg)
                je_lines.append(
                    (
                        GLAccountCode.MEMBER_SHARE_CAPITAL,
                        ZERO,
                        share_paid,
                        f"Monthly shares {y}-{m:02d} ({member.member_number})",
                    )
                )

            if welfare_paid > ZERO:
                wobs, w_created = WelfareContribution.objects.get_or_create(
                    member=member,
                    year=y,
                    month=m,
                    defaults={
                        "due_date": due,
                        "amount_due": hist_welfare_rate,
                        "amount_paid": ZERO,
                        "status": WelfareStatus.PENDING,
                        "data_source": RecordSource.IMPORTED,
                        "import_batch_id": batch.pk,
                    },
                )
                if w_created:
                    _track(manifest, wobs)
                wobs.amount_paid = _q(wobs.amount_paid + welfare_paid)
                wobs.paid_date = tx_date
                wobs.status = (
                    WelfareStatus.PAID
                    if wobs.amount_paid >= wobs.amount_due
                    else WelfareStatus.PARTIAL
                )
                wobs.save(update_fields=["amount_paid", "paid_date", "status", "updated_at"])

                w_ldg = MemberLedgerEntry.objects.create(
                    member=member,
                    receipt=receipt,
                    entry_type=LedgerEntryType.WELFARE,
                    amount=welfare_paid,
                    transaction_date=tx_date,
                    period_year=y,
                    period_month=m,
                    welfare_contribution=wobs,
                    recorded_by=actor,
                    reference_code=receipt_no,
                    description=f"Imported Monthly Welfare ({wobs.period_label})",
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, w_ldg)
                je_lines.append(
                    (
                        GLAccountCode.WELFARE_FUND,
                        ZERO,
                        welfare_paid,
                        f"Monthly welfare {y}-{m:02d} ({member.member_number})",
                    )
                )

            je = post_journal_entry(
                entry_date=tx_date,
                description=f"Imported Contribution {receipt_no} — {member.member_number} ({y}-{m:02d})",
                lines=je_lines,
                source_module="data_migration",
                source_key=f"mig_contrib:{batch.pk}:{receipt.pk}",
                reference_code=receipt_no,
                posted_by=actor,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
                allow_locked_period=True,
            )
            _track(manifest, je)
            created_rows += 1

    elif data_type == MigrationDataType.OPENING_BALANCES:
        for row in chunk:
            member = row["member"]
            as_of = row["as_of_date"]
            shares_bal = row["shares_balance"]
            welfare_bal = row["welfare_balance"]
            fines_owed = row["fines_owed"]
            notes = row["notes"] or f"Opening balance brought forward as at {as_of}"
            ref = f"OB-{member.member_number}-{as_of.strftime('%Y%m%d')}"

            if shares_bal > ZERO:
                s_ldg = MemberLedgerEntry.objects.create(
                    member=member,
                    entry_type=LedgerEntryType.MONTHLY_SHARE,
                    amount=shares_bal,
                    transaction_date=as_of,
                    recorded_by=actor,
                    reference_code=ref,
                    description=f"Opening Share Balance as at {as_of} — {notes}"[:255],
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, s_ldg)
                je_s = post_journal_entry(
                    entry_date=as_of,
                    description=f"Opening Share Balance — {member.member_number} as at {as_of}",
                    lines=[
                        (GLAccountCode.OPENING_BALANCE_EQUITY, shares_bal, ZERO, f"Opening balance equity offset ({member.member_number})"),
                        (GLAccountCode.MEMBER_SHARE_CAPITAL, ZERO, shares_bal, f"Opening member shares ({member.member_number})"),
                    ],
                    source_module="data_migration_opening",
                    source_key=f"mig_ob_shares:{batch.pk}:{member.pk}:{as_of.isoformat()}",
                    reference_code=ref,
                    posted_by=actor,
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                    allow_locked_period=True,
                )
                _track(manifest, je_s)

            if welfare_bal > ZERO:
                w_ldg = MemberLedgerEntry.objects.create(
                    member=member,
                    entry_type=LedgerEntryType.WELFARE,
                    amount=welfare_bal,
                    transaction_date=as_of,
                    recorded_by=actor,
                    reference_code=ref,
                    description=f"Opening Welfare Balance as at {as_of} — {notes}"[:255],
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, w_ldg)
                je_w = post_journal_entry(
                    entry_date=as_of,
                    description=f"Opening Welfare Balance — {member.member_number} as at {as_of}",
                    lines=[
                        (GLAccountCode.OPENING_BALANCE_EQUITY, welfare_bal, ZERO, f"Opening welfare equity offset ({member.member_number})"),
                        (GLAccountCode.WELFARE_FUND, ZERO, welfare_bal, f"Opening welfare fund ({member.member_number})"),
                    ],
                    source_module="data_migration_opening",
                    source_key=f"mig_ob_welfare:{batch.pk}:{member.pk}:{as_of.isoformat()}",
                    reference_code=ref,
                    posted_by=actor,
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                    allow_locked_period=True,
                )
                _track(manifest, je_w)

            if fines_owed > ZERO:
                fine_no = _next_code_simple(Fine, "fine_number", f"G10-FN-{as_of.year}-")
                f_ldg = MemberLedgerEntry.objects.create(
                    member=member,
                    entry_type=LedgerEntryType.FINE_CHARGE,
                    amount=fines_owed,
                    transaction_date=as_of,
                    recorded_by=actor,
                    reference_code=fine_no,
                    description=f"Opening Unpaid Fines Balance as at {as_of}",
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, f_ldg)
                fine_obj = Fine.objects.create(
                    fine_number=fine_no,
                    member=member,
                    fine_type=FineType.LATENESS,
                    amount=fines_owed,
                    amount_paid=ZERO,
                    incident_date=as_of,
                    meeting_reference=f"Opening Balance ({as_of})",
                    description=notes,
                    status=FineStatus.UNPAID,
                    raised_by=actor,
                    charge_ledger_entry=f_ldg,
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, fine_obj)

            created_rows += 1

    elif data_type == MigrationDataType.LOANS:
        for row in chunk:
            member = row["member"]
            start_d = row["start_date"]
            ltype = row["loan_type"]
            amount = row["amount"]
            rate_pct = row["rate_pct"]
            term = row["term_months"]
            proc_fee = row["processing_fee"]
            is_lt = ltype in {LoanType.LONG_TERM_UNSECURED, LoanType.LONG_TERM_SECURED}
            monthly_rate = _q(rate_pct / Decimal("12")) if is_lt else rate_pct
            annual_rate = rate_pct if is_lt else ZERO
            opening_only = row["opening_balance_only"]

            loan = LoanApplication.objects.create(
                loan_number=row["loan_number"],
                member=member,
                loan_type=ltype,
                application_date=start_d,
                requested_amount=amount,
                approved_amount=amount,
                tenure_months=term,
                interest_rate_pct=monthly_rate,
                annual_interest_rate_pct=annual_rate,
                interest_method=row["interest_method"],
                processing_fee_rate_pct=_q((proc_fee * Decimal("100")) / amount) if amount > ZERO else ZERO,
                processing_fee_amount=proc_fee,
                net_disbursed_amount=_q(max(ZERO, amount - proc_fee)),
                purpose=f"Migrated historical loan ({row['loan_number']})",
                status=row["status"],
                disbursed_date=start_d,
                disbursed_by=actor,
                disbursement_method=PaymentMethod.EFT,
                disbursement_reference=f"MIG-{row['loan_number']}",
                closed_date=start_d if row["status"] == LoanStatus.CLEARED else None,
                created_by=actor,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
                is_legacy_terms=row["legacy_terms"],
                legacy_installment_amount=row["legacy_installment_amount"],
                opening_principal_balance=row["opening_principal"] if opening_only else ZERO,
                opening_interest_balance=row["opening_interest"] if opening_only else ZERO,
                opening_penalty_balance=row["opening_penalty"] if opening_only else ZERO,
                collateral_note=row["collateral_note"],
            )
            _track(manifest, loan)

            if opening_only:
                inst_objs = _build_opening_balance_loan_schedule(
                    loan=loan,
                    opening_principal=row["opening_principal"],
                    opening_interest=row["opening_interest"],
                    opening_penalty=row["opening_penalty"],
                    next_due_date=row["next_due_date"],
                    remaining_installments=row["remaining_installments"],
                )
                LoanInstallment.objects.bulk_create(inst_objs)
                for inst in loan.installments.all():
                    _track(manifest, inst)

                # Post Opening Loan Receivable balance against Opening Balance Equity
                if row["opening_principal"] > ZERO:
                    je_ob = post_journal_entry(
                        entry_date=start_d,
                        description=f"Opening Loan Balance — {loan.loan_number} ({member.member_number})",
                        lines=[
                            (GLAccountCode.LOANS_RECEIVABLE, row["opening_principal"], ZERO, f"Opening loan principal ({loan.loan_number})"),
                            (GLAccountCode.OPENING_BALANCE_EQUITY, ZERO, row["opening_principal"], f"Opening balance equity ({loan.loan_number})"),
                        ],
                        source_module="data_migration_opening",
                        source_key=f"mig_loan_ob:{batch.pk}:{loan.pk}",
                        reference_code=loan.loan_number,
                        posted_by=actor,
                        data_source=RecordSource.IMPORTED,
                        import_batch_id=batch.pk,
                        allow_locked_period=True,
                    )
                    _track(manifest, je_ob)
            else:
                sched = generate_repayment_schedule(
                    principal=amount,
                    loan_type=ltype,
                    tenure_months=term,
                    disbursement_date=start_d,
                    interest_rate_pct=monthly_rate,
                    interest_method=row["interest_method"],
                )
                is_cleared = row["status"] == LoanStatus.CLEARED
                LoanInstallment.objects.bulk_create(
                    [
                        LoanInstallment(
                            loan=loan,
                            installment_number=r.installment_number,
                            due_date=r.due_date,
                            opening_balance=r.opening_balance,
                            principal_due=r.principal_due,
                            interest_due=r.interest_due,
                            closing_balance=r.closing_balance,
                            principal_paid=r.principal_due if is_cleared else ZERO,
                            interest_paid=r.interest_due if is_cleared else ZERO,
                            status=LoanInstallmentStatus.PAID if is_cleared else LoanInstallmentStatus.PENDING,
                            paid_date=r.due_date if is_cleared else None,
                        )
                        for r in sched
                    ]
                )
                for inst in loan.installments.all():
                    _track(manifest, inst)

                disb_ldg = MemberLedgerEntry.objects.create(
                    member=member,
                    entry_type=LedgerEntryType.LOAN_DISBURSEMENT,
                    amount=loan.net_disbursed_amount,
                    transaction_date=start_d,
                    recorded_by=actor,
                    reference_code=loan.loan_number,
                    description=f"Imported Loan Disbursement — {loan.loan_number}",
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, disb_ldg)
                loan.disbursement_ledger_entry = disb_ldg
                loan.save(update_fields=["disbursement_ledger_entry"])

                je_lines = [
                    (GLAccountCode.LOANS_RECEIVABLE, amount, ZERO, f"Loan principal disbursed ({loan.loan_number})"),
                ]
                if loan.net_disbursed_amount > ZERO:
                    je_lines.append((GLAccountCode.MAIN_BANK, ZERO, loan.net_disbursed_amount, f"Net cash disbursed ({loan.loan_number})"))
                if proc_fee > ZERO:
                    je_lines.append((GLAccountCode.LOAN_PROCESSING_FEE_INCOME, ZERO, proc_fee, f"Loan processing fee ({loan.loan_number})"))
                je_disb = post_journal_entry(
                    entry_date=start_d,
                    description=f"Imported Loan Disbursement — {loan.loan_number} ({member.member_number})",
                    lines=je_lines,
                    source_module="data_migration",
                    source_key=f"mig_loan_disb:{batch.pk}:{loan.pk}",
                    reference_code=loan.loan_number,
                    posted_by=actor,
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                    allow_locked_period=True,
                )
                _track(manifest, je_disb)
                if is_cleared:
                    # Also post aggregate clearance for fully cleared historical loans with no separate repayment rows
                    tot_int = sum((r.interest_due for r in sched), ZERO)
                    tot_repaid = _q(amount + tot_int)
                    cl_lines = [
                        (GLAccountCode.MAIN_BANK, tot_repaid, ZERO, f"Cleared historical loan receipts ({loan.loan_number})"),
                        (GLAccountCode.LOANS_RECEIVABLE, ZERO, amount, f"Principal cleared ({loan.loan_number})"),
                    ]
                    if tot_int > ZERO:
                        cl_lines.append((GLAccountCode.LOAN_INTEREST_INCOME, ZERO, tot_int, f"Interest earned ({loan.loan_number})"))
                    je_cl = post_journal_entry(
                        entry_date=sched[-1].due_date if sched else start_d,
                        description=f"Imported Cleared Loan Settlement — {loan.loan_number}",
                        lines=cl_lines,
                        source_module="data_migration",
                        source_key=f"mig_loan_cleared:{batch.pk}:{loan.pk}",
                        reference_code=loan.loan_number,
                        posted_by=actor,
                        data_source=RecordSource.IMPORTED,
                        import_batch_id=batch.pk,
                        allow_locked_period=True,
                    )
                    _track(manifest, je_cl)

            created_rows += 1

    elif data_type == MigrationDataType.LOAN_REPAYMENTS:
        for row in chunk:
            loan = LoanApplication.objects.select_for_update().get(pk=row["loan"].pk)
            tx_date = row["payment_date"]
            amount = row["amount"]
            pen_in, int_in, prin_in = row["penalty"], row["interest"], row["principal"]
            method = row["payment_method"]
            receipt_no = row["receipt_number"] or _next_code_simple(
                LoanRepayment, "receipt_number", f"G10-LRCT-{tx_date.year}-"
            )
            imported_receipts.append(receipt_no)

            insts = list(loan.installments.exclude(status=LoanInstallmentStatus.PAID).order_by("installment_number"))
            if _q(pen_in + int_in + prin_in) == amount:
                rem_pen, rem_int, rem_prin = pen_in, int_in, prin_in
                tot_pen, tot_int, tot_prin = pen_in, int_in, prin_in
                for inst in insts:
                    if rem_pen > ZERO:
                        if inst.unpaid_penalty < rem_pen:
                            inst.penalty_accrued = _q(inst.penalty_accrued + (rem_pen - inst.unpaid_penalty))
                        inst.penalty_paid = _q(inst.penalty_paid + rem_pen)
                        rem_pen = ZERO
                    if rem_int > ZERO and inst.unpaid_interest > ZERO:
                        take = min(rem_int, inst.unpaid_interest)
                        inst.interest_paid = _q(inst.interest_paid + take)
                        rem_int = _q(rem_int - take)
                    if rem_prin > ZERO and inst.unpaid_principal > ZERO:
                        take = min(rem_prin, inst.unpaid_principal)
                        inst.principal_paid = _q(inst.principal_paid + take)
                        rem_prin = _q(rem_prin - take)
                    if inst.balance_remaining <= ZERO:
                        inst.status = LoanInstallmentStatus.PAID
                        inst.paid_date = tx_date
                    elif inst.total_paid > ZERO:
                        inst.status = LoanInstallmentStatus.PARTIAL
                    inst.save()
            else:
                # Waterfall allocation Penalty -> Interest -> Principal
                rem = amount
                tot_pen = tot_int = tot_prin = ZERO
                for inst in insts:
                    if rem <= ZERO:
                        break
                    if inst.unpaid_penalty > ZERO:
                        take = min(rem, inst.unpaid_penalty)
                        inst.penalty_paid = _q(inst.penalty_paid + take)
                        tot_pen = _q(tot_pen + take)
                        rem = _q(rem - take)
                    if inst.unpaid_interest > ZERO and rem > ZERO:
                        take = min(rem, inst.unpaid_interest)
                        inst.interest_paid = _q(inst.interest_paid + take)
                        tot_int = _q(tot_int + take)
                        rem = _q(rem - take)
                    if inst.unpaid_principal > ZERO and rem > ZERO:
                        take = min(rem, inst.unpaid_principal)
                        inst.principal_paid = _q(inst.principal_paid + take)
                        tot_prin = _q(tot_prin + take)
                        rem = _q(rem - take)
                    if inst.balance_remaining <= ZERO:
                        inst.status = LoanInstallmentStatus.PAID
                        inst.paid_date = tx_date
                    elif inst.total_paid > ZERO:
                        inst.status = LoanInstallmentStatus.PARTIAL
                    inst.save()

            ldg = MemberLedgerEntry.objects.create(
                member=loan.member,
                entry_type=LedgerEntryType.LOAN_REPAYMENT,
                amount=amount,
                transaction_date=tx_date,
                recorded_by=actor,
                reference_code=receipt_no,
                description=f"Imported Loan Repayment ({receipt_no}) — {loan.loan_number}",
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, ldg)

            rep = LoanRepayment.objects.create(
                receipt_number=receipt_no,
                loan=loan,
                payment_date=tx_date,
                total_amount=amount,
                principal_portion=tot_prin,
                interest_portion=tot_int,
                penalty_portion=tot_pen,
                payment_method=method,
                payment_reference=row["reference"],
                source=RepaymentSource.DIRECT_PAYMENT,
                ledger_entry=ldg,
                recorded_by=actor,
                notes=row["notes"] or f"Imported repayment ({batch.batch_code})",
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, rep)

            je_lines = [
                (bank_account_code_for_payment_method(method), amount, ZERO, f"Loan repayment {receipt_no} ({loan.loan_number})"),
            ]
            if tot_prin > ZERO:
                je_lines.append((GLAccountCode.LOANS_RECEIVABLE, ZERO, tot_prin, f"Principal repaid ({loan.loan_number})"))
            if tot_int > ZERO:
                je_lines.append((GLAccountCode.LOAN_INTEREST_INCOME, ZERO, tot_int, f"Interest collected ({loan.loan_number})"))
            if tot_pen > ZERO:
                je_lines.append((GLAccountCode.PENALTY_AND_FINE_INCOME, ZERO, tot_pen, f"Late penalty collected ({loan.loan_number})"))
            je = post_journal_entry(
                entry_date=tx_date,
                description=f"Imported Loan Repayment {receipt_no} — {loan.loan_number}",
                lines=je_lines,
                source_module="data_migration",
                source_key=f"mig_loan_repay:{batch.pk}:{rep.pk}",
                reference_code=receipt_no,
                posted_by=actor,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
                allow_locked_period=True,
            )
            _track(manifest, je)

            if loan.total_outstanding <= ZERO and loan.status != LoanStatus.CLEARED:
                loan.status = LoanStatus.CLEARED
                loan.closed_date = tx_date
                loan.save(update_fields=["status", "closed_date", "updated_at"])

            created_rows += 1

    elif data_type == MigrationDataType.FINES:
        for row in chunk:
            member = row["member"]
            inc_date = row["incident_date"]
            amt = row["amount"]
            is_paid = row["status"] == "PAID"
            fine_no = _next_code_simple(Fine, "fine_number", f"G10-FN-{inc_date.year}-")

            chg_ldg = MemberLedgerEntry.objects.create(
                member=member,
                entry_type=LedgerEntryType.FINE_CHARGE,
                amount=amt,
                transaction_date=inc_date,
                recorded_by=actor,
                reference_code=fine_no,
                description=f"Imported Fine ({row['fine_type']}) — {row['meeting_reference'] or inc_date}"[:255],
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, chg_ldg)

            fine_obj = Fine.objects.create(
                fine_number=fine_no,
                member=member,
                fine_type=row["fine_type"],
                amount=amt,
                amount_paid=amt if is_paid else ZERO,
                incident_date=inc_date,
                meeting_reference=row["meeting_reference"],
                description=row["description"],
                status=FineStatus.PAID if is_paid else FineStatus.UNPAID,
                raised_by=actor,
                charge_ledger_entry=chg_ldg,
                paid_at=timezone.now() if is_paid else None,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, fine_obj)

            if is_paid:
                p_date = row["paid_date"] or inc_date
                r_no = row["receipt_number"] or _next_code_simple(
                    FinePayment, "receipt_number", f"G10-FRCT-{p_date.year}-"
                )
                imported_receipts.append(r_no)
                pay_ldg = MemberLedgerEntry.objects.create(
                    member=member,
                    entry_type=LedgerEntryType.FINE_PAYMENT,
                    amount=amt,
                    transaction_date=p_date,
                    recorded_by=actor,
                    reference_code=r_no,
                    description=f"Imported Fine Payment ({r_no}) — {fine_no}",
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, pay_ldg)
                fp = FinePayment.objects.create(
                    receipt_number=r_no,
                    fine=fine_obj,
                    amount=amt,
                    payment_date=p_date,
                    payment_method=row["payment_method"],
                    payment_reference=r_no,
                    collected_by=actor,
                    ledger_entry=pay_ldg,
                    notes=f"Imported paid fine ({batch.batch_code})",
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, fp)
                je = post_journal_entry(
                    entry_date=p_date,
                    description=f"Imported Fine Payment {r_no} — {member.member_number}",
                    lines=[
                        (bank_account_code_for_payment_method(row["payment_method"]), amt, ZERO, f"Fine payment ({fine_no})"),
                        (GLAccountCode.PENALTY_AND_FINE_INCOME, ZERO, amt, f"Constitutional fine income ({fine_no})"),
                    ],
                    source_module="data_migration",
                    source_key=f"mig_fine_pay:{batch.pk}:{fp.pk}",
                    reference_code=r_no,
                    posted_by=actor,
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                    allow_locked_period=True,
                )
                _track(manifest, je)
            created_rows += 1

    elif data_type == MigrationDataType.WELFARE:
        for row in chunk:
            member = row["member"]
            entitled = row["entitled_amount"]
            refund_amt = row["refund_amount"]
            disb_date = row["disbursed_date"]
            method = row["payment_method"]
            if refund_amt >= entitled:
                w_status = WelfareClaimStatus.FULLY_REFUNDED
            elif refund_amt > ZERO:
                w_status = WelfareClaimStatus.REFUNDING
            else:
                w_status = WelfareClaimStatus.DISBURSED

            p_ldg = MemberLedgerEntry.objects.create(
                member=member,
                entry_type=LedgerEntryType.WELFARE_PAYOUT,
                amount=entitled,
                transaction_date=disb_date,
                recorded_by=actor,
                reference_code=row["claim_number"],
                description=f"Imported Welfare Payout — {row['claim_number']} ({row['event_type']})",
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, p_ldg)

            claim = WelfareClaim.objects.create(
                claim_number=row["claim_number"],
                member=member,
                event_type=row["event_type"],
                beneficiary_name=row["beneficiary_name"],
                event_date=row["event_date"],
                entitled_amount=entitled,
                description=row["description"],
                status=w_status,
                submitted_by=actor,
                approved_by=actor,
                approved_at=timezone.now(),
                disbursed_amount=entitled,
                disbursed_date=disb_date,
                disbursed_by=actor,
                payout_method=method,
                payout_reference=row["reference"],
                payout_ledger_entry=p_ldg,
                total_refunded=refund_amt,
                fully_refunded_at=timezone.now() if w_status == WelfareClaimStatus.FULLY_REFUNDED else None,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, claim)

            je_p = post_journal_entry(
                entry_date=disb_date,
                description=f"Imported Welfare Advance — {claim.claim_number} ({member.member_number})",
                lines=[
                    (GLAccountCode.WELFARE_ADVANCES_RECEIVABLE, entitled, ZERO, f"Refundable welfare advance ({claim.claim_number})"),
                    (bank_account_code_for_payment_method(method), ZERO, entitled, f"Welfare payout disbursed ({claim.claim_number})"),
                ],
                source_module="data_migration",
                source_key=f"mig_welfare_payout:{batch.pk}:{claim.pk}",
                reference_code=claim.claim_number,
                posted_by=actor,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
                allow_locked_period=True,
            )
            _track(manifest, je_p)

            if refund_amt > ZERO:
                r_date = row["refund_date"] or disb_date
                r_no = _next_code_simple(WelfareRefund, "receipt_number", f"G10-WRCT-{r_date.year}-")
                r_ldg = MemberLedgerEntry.objects.create(
                    member=member,
                    entry_type=LedgerEntryType.WELFARE_REFUND,
                    amount=refund_amt,
                    transaction_date=r_date,
                    recorded_by=actor,
                    reference_code=r_no,
                    description=f"Imported Welfare Refund ({r_no}) — {claim.claim_number}",
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, r_ldg)
                ref_obj = WelfareRefund.objects.create(
                    receipt_number=r_no,
                    claim=claim,
                    payer_member=member,
                    refund_date=r_date,
                    amount=refund_amt,
                    payment_method=method,
                    payment_reference=row["reference"],
                    received_by=actor,
                    ledger_entry=r_ldg,
                    notes=f"Imported welfare refund ({batch.batch_code})",
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, ref_obj)
                je_r = post_journal_entry(
                    entry_date=r_date,
                    description=f"Imported Welfare Refund {r_no} — {claim.claim_number}",
                    lines=[
                        (bank_account_code_for_payment_method(method), refund_amt, ZERO, f"Welfare refund received ({claim.claim_number})"),
                        (GLAccountCode.WELFARE_ADVANCES_RECEIVABLE, ZERO, refund_amt, f"Welfare advance cleared ({claim.claim_number})"),
                    ],
                    source_module="data_migration",
                    source_key=f"mig_welfare_refund:{batch.pk}:{ref_obj.pk}",
                    reference_code=r_no,
                    posted_by=actor,
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                    allow_locked_period=True,
                )
                _track(manifest, je_r)

            created_rows += 1

    elif data_type == MigrationDataType.INVESTMENTS:
        for row in chunk:
            p_code = row["project_code"]
            proj = InvestmentProject.objects.filter(project_code=p_code).first()
            if proj is None:
                std_contrib = get_decimal_setting_as_of(ConstitutionKey.INVESTMENT_MEMBER_CONTRIBUTION, row["contribution_date"])
                start_thresh = min(
                    row["target_capital"],
                    get_decimal_setting_as_of(ConstitutionKey.INVESTMENT_PROJECT_START_THRESHOLD, row["contribution_date"]),
                )
                max_pct = get_decimal_setting_as_of(ConstitutionKey.INVESTMENT_MAX_MEMBER_HOLDING_PCT, row["contribution_date"])
                proj = InvestmentProject.objects.create(
                    project_code=p_code,
                    name=row["project_name"],
                    category=row["category"],
                    location=row["location"],
                    scope_summary=row["notes"] or f"Migrated investment project {row['project_name']}",
                    target_capital=row["target_capital"],
                    standard_member_contribution=std_contrib,
                    start_threshold=start_thresh,
                    max_member_holding_pct=max_pct,
                    status=row["project_status"],
                    is_scope_locked=row["project_status"] in {InvestmentProjectStatus.COMMENCED, InvestmentProjectStatus.COMPLETED},
                    commenced_date=row["contribution_date"] if row["project_status"] in {InvestmentProjectStatus.COMMENCED, InvestmentProjectStatus.COMPLETED} else None,
                    created_by=actor,
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, proj)

            member = row["member"]
            amt = row["contribution_amount"]
            c_date = row["contribution_date"]
            holding, h_created = ProjectMemberHolding.objects.get_or_create(
                project=proj,
                member=member,
                defaults={"amount_contributed": ZERO},
            )
            if h_created:
                _track(manifest, holding)
            holding.amount_contributed = _q(holding.amount_contributed + amt)
            holding.save(update_fields=["amount_contributed", "updated_at"])

            r_no = _next_code_simple(ProjectMemberContribution, "receipt_number", f"G10-IRCT-{c_date.year}-")
            ldg = MemberLedgerEntry.objects.create(
                member=member,
                entry_type=LedgerEntryType.INVESTMENT_CONTRIBUTION,
                amount=amt,
                transaction_date=c_date,
                recorded_by=actor,
                reference_code=r_no,
                description=f"Imported Investment Contribution — {proj.project_code} ({r_no})",
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, ldg)
            pmc = ProjectMemberContribution.objects.create(
                receipt_number=r_no,
                holding=holding,
                project=proj,
                member=member,
                contribution_date=c_date,
                amount=amt,
                payment_method=row["payment_method"],
                payment_reference=row["reference"],
                received_by=actor,
                ledger_entry=ldg,
                notes=row["notes"] or f"Imported investment contribution ({batch.batch_code})",
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, pmc)
            je = post_journal_entry(
                entry_date=c_date,
                description=f"Imported Investment Contribution {r_no} — {proj.project_code} ({member.member_number})",
                lines=[
                    (GLAccountCode.PROJECT_BANK, amt, ZERO, f"Project contribution received ({proj.project_code})"),
                    (GLAccountCode.INVESTMENT_PROJECT_CAPITAL, ZERO, amt, f"Member project capital ({member.member_number})"),
                ],
                source_module="data_migration",
                source_key=f"mig_inv_contrib:{batch.pk}:{pmc.pk}",
                reference_code=r_no,
                posted_by=actor,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
                allow_locked_period=True,
            )
            _track(manifest, je)
            created_rows += 1

    elif data_type == MigrationDataType.MEETINGS:
        meeting_cache: dict[tuple[date, str], Meeting] = state.setdefault("meetings", {})
        for row in chunk:
            mkey = (row["meeting_date"], row["meeting_type"])
            mtg = meeting_cache.get(mkey)
            if mtg is None:
                mtg = Meeting.objects.filter(
                    scheduled_date=row["meeting_date"],
                    meeting_type=row["meeting_type"],
                ).first()
            if mtg is None:
                m_code = _next_code_simple(Meeting, "meeting_code", f"G10-MTG-{row['meeting_date'].year}-")
                mtg = Meeting.objects.create(
                    meeting_code=m_code,
                    title=row["title"],
                    meeting_type=row["meeting_type"],
                    scheduled_date=row["meeting_date"],
                    venue=row["venue"],
                    minutes_summary=row["minutes_summary"],
                    status=MeetingStatus.HELD,
                    called_by=actor,
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, mtg)
            meeting_cache[mkey] = mtg

            att, att_created = MeetingAttendance.objects.get_or_create(
                meeting=mtg,
                member=row["member"],
                defaults={
                    "status": row["attendance_status"],
                    "apology_reason": row["apology_reason"],
                    "recorded_by": actor,
                    "data_source": RecordSource.IMPORTED,
                    "import_batch_id": batch.pk,
                },
            )
            if att_created:
                _track(manifest, att)
                created_rows += 1
            else:
                updated_rows += 1

    elif data_type == MigrationDataType.OFFICE_BEARERS:
        for row in chunk:
            term_code = _next_code_simple(OfficeBearerTerm, "term_code", f"G10-TRM-{row['start_date'].year}-")
            term = OfficeBearerTerm.objects.create(
                term_code=term_code,
                office=row["office"],
                member=row["member"],
                user=row["member"].user,
                start_date=row["start_date"],
                expected_end_date=row["end_date"],
                actual_end_date=row["end_date"] if row["term_status"] != TermStatus.ACTIVE else None,
                status=row["term_status"],
                notes=row["notes"] or f"Imported officer term ({batch.batch_code})",
                recorded_by=actor,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, term)
            created_rows += 1

    elif data_type == MigrationDataType.DIVIDENDS:
        cycle_cache: dict[int, DividendCycle] = state.setdefault("dividend_cycles", {})
        for row in chunk:
            fy = row["financial_year"]
            cycle = cycle_cache.get(fy) or DividendCycle.objects.filter(financial_year=fy).first()
            if cycle is None:
                c_code = f"G10-DIV-{fy}"
                cycle = DividendCycle.objects.create(
                    cycle_code=c_code,
                    financial_year=fy,
                    period_start=date(fy, 1, 1),
                    period_end=date(fy, 12, 31),
                    as_of_date=row["paid_date"],
                    status=DividendCycleStatus.PAID,
                    generated_by=actor,
                    approved_by=actor,
                    approved_at=timezone.now(),
                    paid_by=actor,
                    paid_at=timezone.now(),
                    payout_date=row["paid_date"],
                    payout_method=row["payment_method"],
                    payout_notes=f"Imported historical FY {fy} dividends ({batch.batch_code})",
                    data_source=RecordSource.IMPORTED,
                    import_batch_id=batch.pk,
                )
                _track(manifest, cycle)
            cycle_cache[fy] = cycle

            member = row["member"]
            amt = row["amount"]
            p_date = row["paid_date"]
            r_no = row["receipt_number"] or f"DIV-{fy}-{member.member_number}"
            ldg = MemberLedgerEntry.objects.create(
                member=member,
                entry_type=LedgerEntryType.DIVIDEND_PAYOUT,
                amount=amt,
                transaction_date=p_date,
                recorded_by=actor,
                reference_code=r_no,
                description=f"Imported FY {fy} Dividend Payout ({r_no})",
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
            )
            _track(manifest, ldg)
            alloc = DividendAllocation.objects.create(
                cycle=cycle,
                member=member,
                gross_dividend=amt,
                net_payout_amount=amt,
                is_paid=True,
                paid_date=p_date,
                payout_receipt_number=r_no,
                payout_ledger_entry=ldg,
                notes=row["notes"],
            )
            _track(manifest, alloc)

            cycle.total_dividend_pool = _q(cycle.total_dividend_pool + amt)
            cycle.total_gross_dividends = _q(cycle.total_gross_dividends + amt)
            cycle.total_net_payout = _q(cycle.total_net_payout + amt)
            cycle.save(update_fields=["total_dividend_pool", "total_gross_dividends", "total_net_payout", "updated_at"])

            je = post_journal_entry(
                entry_date=p_date,
                description=f"Imported FY {fy} Dividend Payout — {member.member_number}",
                lines=[
                    (GLAccountCode.DISTRIBUTIONS_PAID, amt, ZERO, f"Historical dividend paid FY {fy} ({member.member_number})"),
                    (bank_account_code_for_payment_method(row["payment_method"]), ZERO, amt, f"Dividend payout cash/bank ({member.member_number})"),
                ],
                source_module="data_migration",
                source_key=f"mig_div:{batch.pk}:{alloc.pk}",
                reference_code=r_no,
                posted_by=actor,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
                allow_locked_period=True,
            )
            _track(manifest, je)
            created_rows += 1

    elif data_type == MigrationDataType.ACCOUNT_OPENING_BALANCES:
        acct_code_map = {
            "MAIN_BANK": GLAccountCode.MAIN_BANK,
            "PROJECT_BANK": GLAccountCode.PROJECT_BANK,
            "MPESA_CLEARING": GLAccountCode.MPESA_CLEARING,
            "PETTY_CASH": GLAccountCode.PETTY_CASH,
        }
        for row in chunk:
            gl_code = acct_code_map[row["account_type"]]
            as_of = row["as_of_date"]
            bal = row["balance"]
            ref = row["reference"] or f"OB-{row['account_type']}-{as_of.strftime('%Y%m%d')}"
            je = post_journal_entry(
                entry_date=as_of,
                description=f"Opening Account Balance — {row['account_type']} as at {as_of} ({ref})"[:255],
                lines=[
                    (gl_code, bal, ZERO, row["notes"] or f"Opening balance as at {as_of}"),
                    (GLAccountCode.OPENING_BALANCE_EQUITY, ZERO, bal, f"Opening balance equity offset ({row['account_type']})"),
                ],
                source_module="data_migration_opening",
                source_key=f"mig_acct_ob:{batch.pk}:{row['account_type']}:{as_of.isoformat()}",
                reference_code=ref,
                posted_by=actor,
                data_source=RecordSource.IMPORTED,
                import_batch_id=batch.pk,
                allow_locked_period=True,
            )
            _track(manifest, je)
            created_rows += 1

    return created_rows, updated_rows


def recalculate_post_import_snapshots() -> dict[str, int]:
    """
    Recalculate entry share statuses, loan balances/statuses, and bust all cached
    member/dashboard snapshots after a migration import or rollback.
    """
    refreshed_entry = 0
    for acct in EntryShareAccount.objects.prefetch_related("installments").all():
        prev = acct.status
        acct.refresh_status()
        if acct.status != prev:
            acct.save(update_fields=["status", "amount_paid", "deposit_paid", "updated_at"])
            refreshed_entry += 1

    refreshed_loans = 0
    for loan in LoanApplication.objects.prefetch_related("installments").filter(
        status__in=[LoanStatus.ACTIVE, LoanStatus.DEFAULTED]
    ):
        if loan.installments.exists() and loan.total_outstanding <= ZERO:
            loan.status = LoanStatus.CLEARED
            loan.closed_date = timezone.localdate()
            loan.save(update_fields=["status", "closed_date", "updated_at"])
            refreshed_loans += 1

    invalidate_dashboard_cache()
    return {
        "refreshed_entry_accounts": refreshed_entry,
        "refreshed_loans": refreshed_loans,
    }


def execute_migration_import(
    *,
    data_type: str,
    file_bytes: bytes,
    filename: str,
    actor,
    dry_run: bool = False,
    chunk_size: int = 200,
    notes: str = "",
    ip_address: str | None = None,
) -> tuple[ImportBatch, ValidationResult]:
    """
    Validate and (unless `dry_run=True` or validation errors exist) atomically import
    an Excel or CSV file in memory-safe chunks.
    """
    if not can_manage_migration(actor):
        raise PermissionDenied("Only the System Admin and Treasurer may import existing records.")
    if not dry_run and is_migration_finalized():
        raise ValidationError(
            "Data Migration has been finalized and historical cut-over periods are locked. "
            "New bulk imports are disabled."
        )

    headers, raw_rows = parse_tabular_file(file_bytes, filename)
    validation = validate_migration_rows(
        data_type=data_type,
        headers=headers,
        raw_rows=raw_rows,
    )

    batch_code = _next_batch_code()

    if not validation.is_valid:
        batch = ImportBatch.objects.create(
            batch_code=batch_code,
            data_type=data_type,
            status=ImportBatchStatus.FAILED,
            source_filename=(filename or "")[:255],
            uploaded_by=actor,
            total_rows=validation.total_rows,
            rows_created=0,
            rows_rejected=max(1, validation.rows_rejected),
            validation_errors_json=validation.errors[:500],
            preview_summary_json=validation.preview_summary,
            notes=notes,
        )
        return batch, validation

    if dry_run:
        batch = ImportBatch.objects.create(
            batch_code=batch_code,
            data_type=data_type,
            status=ImportBatchStatus.DRY_RUN,
            source_filename=(filename or "")[:255],
            uploaded_by=actor,
            total_rows=validation.total_rows,
            rows_created=0,
            rows_rejected=0,
            validation_errors_json=[],
            preview_summary_json=validation.preview_summary,
            notes=notes or "Dry-run validation preview (no records saved).",
        )
        return batch, validation

    seed_chart_of_accounts()
    manifest: dict[str, list[int]] = {}
    imported_receipts: list[str] = []
    state: dict[str, Any] = {}
    total_created = 0
    total_updated = 0

    with transaction.atomic():
        batch = ImportBatch.objects.create(
            batch_code=batch_code,
            data_type=data_type,
            status=ImportBatchStatus.IMPORTED,
            source_filename=(filename or "")[:255],
            uploaded_by=actor,
            total_rows=validation.total_rows,
            rows_created=0,
            rows_updated=0,
            rows_rejected=0,
            validation_errors_json=[],
            preview_summary_json=validation.preview_summary,
            notes=notes,
        )
        if filename and file_bytes:
            batch.uploaded_file.save(filename[:120], ContentFile(file_bytes), save=False)

        for chunk in _iter_chunks(validation.cleaned_rows, chunk_size):
            c_cnt, u_cnt = _import_chunk(
                data_type=data_type,
                chunk=chunk,
                batch=batch,
                actor=actor,
                manifest=manifest,
                imported_receipts=imported_receipts,
                state=state,
            )
            total_created += c_cnt
            total_updated += u_cnt

        batch.rows_created = total_created
        batch.rows_updated = total_updated
        batch.created_objects_manifest = manifest
        batch.save()

        if imported_receipts:
            _sync_receipt_sequence_floor(imported_receipts)

        recalculate_post_import_snapshots()

        record_audit_event(
            category=AuditCategory.BACKUP,
            action="MIGRATION_BATCH_IMPORTED",
            actor=actor,
            target=batch,
            summary=(
                f"Imported batch {batch.batch_code} ({batch.get_data_type_display()}): "
                f"{total_created} row(s) created from '{filename}'."
            ),
            metadata={
                "batch_id": batch.pk,
                "batch_code": batch.batch_code,
                "data_type": data_type,
                "rows_created": total_created,
                "rows_updated": total_updated,
                "source_filename": filename,
                "objects_created_count": batch.total_created_objects,
            },
            ip_address=ip_address,
        )

    return batch, validation


def import_bulk_contribution_grid(
    *,
    raw_rows: list[tuple[int, dict[str, Any]]],
    actor,
    dry_run: bool = False,
    notes: str = "",
    ip_address: str | None = None,
) -> tuple[ImportBatch, ValidationResult]:
    """Validate and atomically import rows typed or pasted into the spreadsheet-like Bulk-Entry Grid."""
    if not can_manage_migration(actor):
        raise PermissionDenied("Only the System Admin and Treasurer may submit bulk migration grids.")
    if not dry_run and is_migration_finalized():
        raise ValidationError("Data Migration has been finalized. Bulk historical entry is locked.")

    headers = [
        "member_number",
        "month",
        "share_paid",
        "welfare_paid",
        "payment_date",
        "payment_method",
        "receipt_number",
        "reference",
        "notes",
    ]
    validation = validate_migration_rows(
        data_type=MigrationDataType.MONTHLY_CONTRIBUTIONS,
        headers=headers,
        raw_rows=raw_rows,
    )
    batch_code = _next_batch_code()

    if not validation.is_valid:
        batch = ImportBatch.objects.create(
            batch_code=batch_code,
            data_type=MigrationDataType.MONTHLY_CONTRIBUTIONS,
            status=ImportBatchStatus.FAILED,
            source_filename="bulk_entry_grid.inline",
            uploaded_by=actor,
            total_rows=validation.total_rows,
            rows_rejected=max(1, validation.rows_rejected),
            validation_errors_json=validation.errors[:500],
            preview_summary_json=validation.preview_summary,
            notes=notes or "Bulk-Entry Grid submission",
        )
        return batch, validation

    if dry_run:
        batch = ImportBatch.objects.create(
            batch_code=batch_code,
            data_type=MigrationDataType.MONTHLY_CONTRIBUTIONS,
            status=ImportBatchStatus.DRY_RUN,
            source_filename="bulk_entry_grid.inline",
            uploaded_by=actor,
            total_rows=validation.total_rows,
            preview_summary_json=validation.preview_summary,
            notes=notes or "Bulk-Entry Grid dry run",
        )
        return batch, validation

    seed_chart_of_accounts()
    manifest: dict[str, list[int]] = {}
    imported_receipts: list[str] = []
    state: dict[str, Any] = {}

    with transaction.atomic():
        batch = ImportBatch.objects.create(
            batch_code=batch_code,
            data_type=MigrationDataType.MONTHLY_CONTRIBUTIONS,
            status=ImportBatchStatus.IMPORTED,
            source_filename="bulk_entry_grid.inline",
            uploaded_by=actor,
            total_rows=validation.total_rows,
            preview_summary_json=validation.preview_summary,
            notes=notes or "Spreadsheet Bulk-Entry Grid",
        )
        created_cnt, updated_cnt = _import_chunk(
            data_type=MigrationDataType.MONTHLY_CONTRIBUTIONS,
            chunk=validation.cleaned_rows,
            batch=batch,
            actor=actor,
            manifest=manifest,
            imported_receipts=imported_receipts,
            state=state,
        )
        batch.rows_created = created_cnt
        batch.rows_updated = updated_cnt
        batch.created_objects_manifest = manifest
        batch.save()
        if imported_receipts:
            _sync_receipt_sequence_floor(imported_receipts)
        recalculate_post_import_snapshots()

        record_audit_event(
            category=AuditCategory.BACKUP,
            action="MIGRATION_BULK_GRID_IMPORTED",
            actor=actor,
            target=batch,
            summary=f"Bulk-Entry Grid batch {batch.batch_code}: {created_cnt} monthly contribution row(s) recorded.",
            metadata={"batch_id": batch.pk, "batch_code": batch.batch_code, "rows_created": created_cnt},
            ip_address=ip_address,
        )

    return batch, validation


# Reverse dependency deletion order for guaranteed 100% clean rollback without ProtectedError
ROLLBACK_DELETE_ORDER: tuple[str, ...] = (
    "finance.journalentry",
    "finance.dividendallocation",
    "finance.dividendcycle",
    "finance.finepayment",
    "finance.fine",
    "loans.loanrepayment",
    "loans.loaninstallment",
    "loans.loanapplication",
    "welfare.welfarerefund",
    "welfare.welfareclaim",
    "investments.projectmembercontribution",
    "investments.projectmemberholding",
    "investments.investmentproject",
    "meetings.meetingattendance",
    "meetings.meeting",
    "governance.officebearerterm",
    "contributions.memberledgerentry",
    "contributions.contributionreceipt",
    "contributions.monthlysharecontribution",
    "contributions.welfarecontribution",
    "contributions.entryshareinstallment",
    "contributions.entryshareaccount",
    "members.nextofkin",
    "members.member",
)


@transaction.atomic
def rollback_import_batch(
    *,
    batch: ImportBatch,
    actor,
    reason: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """
    Atomically roll back every single record created by `batch`, reversing any
    cumulative balance updates on parent objects (e.g. MonthlyShareContribution,
    WelfareContribution, EntryShareAccount, ProjectMemberHolding, LoanInstallment).

    Strictly blocked once Data Migration has been finalized!
    """
    if not can_manage_migration(actor):
        raise PermissionDenied("Only the System Admin and Treasurer may roll back import batches.")
    if is_migration_finalized():
        raise ValidationError("Cannot roll back an import batch after migration has been finalized.")

    locked = ImportBatch.objects.select_for_update().get(pk=batch.pk)
    if locked.status != ImportBatchStatus.IMPORTED:
        raise ValidationError(
            f"Batch {locked.batch_code} cannot be rolled back (status: {locked.get_status_display()})."
        )

    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 5:
        raise ValidationError("Provide a rollback reason (at least 5 characters).")

    manifest = locked.created_objects_manifest or {}
    deleted_counts: dict[str, int] = {}

    # Reverse additive balance effects on pre-existing parent rows before deleting children
    for ldg in MemberLedgerEntry.objects.filter(
        pk__in=manifest.get("contributions.memberledgerentry", [])
    ).select_related("monthly_share", "welfare_contribution", "entry_installment__entry_account"):
        if ldg.monthly_share_id and ldg.monthly_share_id not in set(manifest.get("contributions.monthlysharecontribution", [])):
            ms = ldg.monthly_share
            ms.amount_paid = _q(max(ZERO, ms.amount_paid - ldg.amount))
            ms.status = MonthlyShareStatus.PARTIAL if ms.amount_paid > ZERO else MonthlyShareStatus.PENDING
            ms.save(update_fields=["amount_paid", "status", "updated_at"])
        if ldg.welfare_contribution_id and ldg.welfare_contribution_id not in set(manifest.get("contributions.welfarecontribution", [])):
            wc = ldg.welfare_contribution
            wc.amount_paid = _q(max(ZERO, wc.amount_paid - ldg.amount))
            wc.status = WelfareStatus.PARTIAL if wc.amount_paid > ZERO else WelfareStatus.PENDING
            wc.save(update_fields=["amount_paid", "status", "updated_at"])
        if ldg.entry_installment_id and ldg.entry_installment_id not in set(manifest.get("contributions.entryshareinstallment", [])):
            ei = ldg.entry_installment
            ei.amount_paid = _q(max(ZERO, ei.amount_paid - ldg.amount))
            ei.status = InstallmentStatus.PARTIAL if ei.amount_paid > ZERO else InstallmentStatus.PENDING
            ei.save(update_fields=["amount_paid", "status"])
            acct = ei.entry_account
            if acct.pk not in set(manifest.get("contributions.entryshareaccount", [])):
                acct.refresh_status()
                acct.save(update_fields=["amount_paid", "deposit_paid", "status", "updated_at"])

    for alloc in DividendAllocation.objects.filter(
        pk__in=manifest.get("finance.dividendallocation", [])
    ).select_related("cycle"):
        if alloc.cycle_id not in set(manifest.get("finance.dividendcycle", [])):
            cyc = alloc.cycle
            cyc.total_dividend_pool = _q(max(ZERO, cyc.total_dividend_pool - alloc.gross_dividend))
            cyc.total_gross_dividends = _q(max(ZERO, cyc.total_gross_dividends - alloc.gross_dividend))
            cyc.total_net_payout = _q(max(ZERO, cyc.total_net_payout - alloc.net_payout_amount))
            cyc.save(update_fields=["total_dividend_pool", "total_gross_dividends", "total_net_payout", "updated_at"])

    for rep in LoanRepayment.objects.filter(
        pk__in=manifest.get("loans.loanrepayment", [])
    ).select_related("loan"):
        if rep.loan_id not in set(manifest.get("loans.loanapplication", [])):
            # Roll back installment paid amounts on pre-existing loan
            rem_p, rem_i, rem_pen = rep.principal_portion, rep.interest_portion, rep.penalty_portion
            for inst in rep.loan.installments.order_by("-installment_number"):
                if rem_p > ZERO and inst.principal_paid > ZERO:
                    sub = min(rem_p, inst.principal_paid)
                    inst.principal_paid = _q(inst.principal_paid - sub)
                    rem_p = _q(rem_p - sub)
                if rem_i > ZERO and inst.interest_paid > ZERO:
                    sub = min(rem_i, inst.interest_paid)
                    inst.interest_paid = _q(inst.interest_paid - sub)
                    rem_i = _q(rem_i - sub)
                if rem_pen > ZERO and inst.penalty_paid > ZERO:
                    sub = min(rem_pen, inst.penalty_paid)
                    inst.penalty_paid = _q(inst.penalty_paid - sub)
                    rem_pen = _q(rem_pen - sub)
                inst.status = (
                    LoanInstallmentStatus.PAID
                    if inst.balance_remaining <= ZERO
                    else (LoanInstallmentStatus.PARTIAL if inst.total_paid > ZERO else LoanInstallmentStatus.PENDING)
                )
                inst.save()
            if rep.loan.status == LoanStatus.CLEARED and rep.loan.total_outstanding > ZERO:
                rep.loan.status = LoanStatus.ACTIVE
                rep.loan.closed_date = None
                rep.loan.save(update_fields=["status", "closed_date", "updated_at"])

    for pmc in ProjectMemberContribution.objects.filter(
        pk__in=manifest.get("investments.projectmembercontribution", [])
    ).select_related("holding"):
        if pmc.holding_id not in set(manifest.get("investments.projectmemberholding", [])):
            h = pmc.holding
            h.amount_contributed = _q(max(ZERO, h.amount_contributed - pmc.amount))
            h.save(update_fields=["amount_contributed", "updated_at"])

    # Delete every model created by this batch in strict reverse FK dependency order
    ordered_keys = list(ROLLBACK_DELETE_ORDER) + [
        k for k in manifest.keys() if k not in ROLLBACK_DELETE_ORDER
    ]
    for model_key in ordered_keys:
        ids = manifest.get(model_key) or []
        if not ids:
            continue
        app_label, model_name = model_key.split(".", 1)
        model_cls = apps.get_model(app_label, model_name)
        qs = model_cls.objects.filter(pk__in=ids)
        cnt = qs.count()
        if cnt > 0:
            qs.delete()
            deleted_counts[model_key] = cnt

    locked.status = ImportBatchStatus.ROLLED_BACK
    locked.rolled_back_at = timezone.now()
    locked.rolled_back_by = actor
    locked.rollback_reason = cleaned_reason[:255]
    locked.save(
        update_fields=["status", "rolled_back_at", "rolled_back_by", "rollback_reason"]
    )

    recalculate_post_import_snapshots()

    total_deleted = sum(deleted_counts.values())
    record_audit_event(
        category=AuditCategory.BACKUP,
        action="MIGRATION_BATCH_ROLLED_BACK",
        actor=actor,
        target=locked,
        summary=(
            f"Rolled back migration batch {locked.batch_code} ({locked.get_data_type_display()}): "
            f"removed {total_deleted} created object(s). Reason: {cleaned_reason}"
        ),
        metadata={
            "batch_id": locked.pk,
            "batch_code": locked.batch_code,
            "deleted_counts": deleted_counts,
            "reason": cleaned_reason,
        },
        ip_address=ip_address,
    )
    return {
        "batch_code": locked.batch_code,
        "deleted_counts": deleted_counts,
        "total_deleted": total_deleted,
    }
