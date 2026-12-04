"""
Comprehensive automated test suite for the G-10 Existing Records / Data Migration module:
1. All 14 Excel templates, validation errors, Excel error reports, duplicate detection & dry-run preview.
2. Chunked atomic imports across all categories, double-entry GL balance (no signal double-posting!),
   Opening Balance Equity (3095), historic effective_from rates, legacy-terms & opening-balance loans,
   receipt number sequence continuation, and 100% clean atomic rollback.
3. Backdated manual entries across Contributions, Loans, Fines, Welfare & Meetings + Bulk-Entry Grid.
4. Reconciliation control totals, variance blocking (both Finalize & System Settings switch),
   dual Treasurer+Chairperson adjustment approval, Excel/PDF exports, Member Statement Confirm/Dispute,
   and post-finalization read-only lock + explicit reversal journals.
5. Zero notifications/SMS/email/auto-penalties/reminders & blocked M-Pesa in Migration Mode,
   strict RBAC (Admin, Treasurer, Chairperson, Auditor, Member), and CLI commands.
"""

from datetime import date
from decimal import Decimal
from io import BytesIO, StringIO
import tempfile
from pathlib import Path

from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db.models import Sum
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from accounts.models import AccountStatus, User, UserRole
from contributions.models import (
    ContributionReceipt,
    EntryShareAccount,
    LedgerEntryType,
    MemberLedgerEntry,
    MonthlyShareContribution,
    PaymentMethod,
    WelfareContribution,
)
from contributions.services import (
    generate_next_receipt_number,
    get_member_total_shares,
    process_month_end_defaults,
    record_contribution_payment,
)
from core.constants import ConstitutionKey, RecordSource
from core.models import AuditLog, ConstitutionSetting, ConstitutionSettingHistory, Notification, NotificationCategory
from core.notifications import notify_users
from core.services import get_decimal_setting_as_of, seed_constitution_settings
from core.sms import dispatch_sms
from core.system_settings_forms import MaintenanceSettingsForm
from core.system_settings_models import SystemSetting
from core.system_settings_services import send_email_with_system_settings
from data_migration.importers import (
    execute_migration_import,
    import_bulk_contribution_grid,
    rollback_import_batch,
)
from data_migration.models import (
    AdjustmentCategory,
    ImportBatch,
    ImportBatchStatus,
    MemberStatementConfirmation,
    MigrationDataType,
    MigrationReconciliation,
    ReconciliationAdjustment,
    ReconciliationStatus,
    StatementConfirmationStatus,
)
from data_migration.reconciliation import (
    approve_reconciliation_adjustment,
    can_exit_migration_mode,
    create_reconciliation_adjustment,
    finalize_migration,
    resolve_member_statement_dispute,
    save_control_totals,
    submit_member_statement_response,
)
from data_migration.templates_xlsx import TEMPLATE_SPECS
from finance.accounting import (
    create_reversal_journal_entry,
    get_account_balance,
    post_journal_entry,
    seed_chart_of_accounts,
)
from finance.accounting_models import GLAccountCode, JournalEntry, JournalLine
from finance.models import DividendCycle, Fine, FinePayment, FineStatus, FineType
from finance.services import collect_fine_payment, raise_fine
from governance.leadership_models import OfficeBearerTerm
from investments.models import InvestmentProject, ProjectMemberContribution
from loans.models import LoanApplication, LoanInstallment, LoanRepayment, LoanStatus, LoanType
from loans.services import assess_late_loan_penalties, record_loan_repayment
from meetings.models import Meeting, MeetingAttendance, MeetingStatus, MeetingType
from meetings.services import schedule_meeting
from members.models import Member, MemberStatus, MembershipType, NextOfKin
from mpesa.services import start_member_stk_push
from reports.reminders import run_all_constitutional_reminders
from welfare.models import WelfareClaim, WelfareClaimStatus, WelfareEventType, WelfareRefund
from welfare.services import record_monthly_welfare_contribution, record_welfare_refund

FAST_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
ZERO = Decimal("0.00")


def _make_xlsx_bytes(headers: list[str], rows: list[list]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _assert_trial_balance_balanced(tc: TestCase) -> tuple[Decimal, Decimal]:
    agg = JournalLine.objects.aggregate(dr=Sum("debit"), cr=Sum("credit"))
    dr = agg["dr"] or ZERO
    cr = agg["cr"] or ZERO
    tc.assertEqual(dr, cr, f"General Ledger Trial Balance is OUT OF BALANCE: DR {dr} != CR {cr}")
    return dr, cr


class BaseMigrationTestMixin:
    _phone_seq = 0

    def _create_user(self, email: str, role: str, password: str = "StrongPass!2026") -> User:
        BaseMigrationTestMixin._phone_seq += 1
        user = User.objects.create_user(
            email=email,
            phone_number=f"254799{BaseMigrationTestMixin._phone_seq:06d}",
            password=password,
            role=role,
            first_name=role.title(),
            last_name="Officer",
        )
        user.account_status = AccountStatus.ACTIVE
        user.is_active = True
        if role == UserRole.SYSTEM_ADMIN:
            user.is_staff = True
            user.is_superuser = True
        user.save()
        return user

    def _enable_migration_mode(self, go_live_date: date = date(2025, 12, 31)) -> SystemSetting:
        cfg = SystemSetting.get_solo()
        cfg.data_migration_mode = True
        cfg.migration_go_live_date = go_live_date
        cfg.migration_finalized_lock = False
        cfg.migration_finalized_at = None
        cfg.migration_finalized_by = None
        cfg.save()
        return cfg

    def _setup_officers_and_members(self):
        seed_constitution_settings()
        seed_chart_of_accounts()
        self.admin = self._create_user("admin.mig@g10.test", UserRole.SYSTEM_ADMIN)
        self.treasurer = self._create_user("treasurer.mig@g10.test", UserRole.TREASURER)
        self.chair = self._create_user("chair.mig@g10.test", UserRole.CHAIRPERSON)
        self.secretary = self._create_user("secretary.mig@g10.test", UserRole.SECRETARY)
        self.whip = self._create_user("whip.mig@g10.test", UserRole.CHIEF_WHIP)
        self.auditor = self._create_user("auditor.mig@g10.test", UserRole.AUDITOR)
        self.member_user_1 = self._create_user("member1.mig@g10.test", UserRole.MEMBER)
        self.member_user_2 = self._create_user("member2.mig@g10.test", UserRole.MEMBER)

        self.m1 = Member.objects.create(
            user=self.member_user_1,
            member_number="G10-001",
            full_name="Alice Wanjiku",
            id_number="21110001",
            phone="254711000001",
            email="member1.mig@g10.test",
            membership_type=MembershipType.FOUNDING,
            date_joined=date(2019, 4, 28),
            status=MemberStatus.ACTIVE,
            created_by=self.admin,
        )
        self.m2 = Member.objects.create(
            user=self.member_user_2,
            member_number="G10-002",
            full_name="Brian Kiprop",
            id_number="21110002",
            phone="254711000002",
            email="member2.mig@g10.test",
            membership_type=MembershipType.JOINING,
            date_joined=date(2022, 3, 1),
            status=MemberStatus.ACTIVE,
            created_by=self.admin,
        )


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class MigrationTemplatesAndValidationTests(BaseMigrationTestMixin, TestCase):
    def setUp(self):
        self._setup_officers_and_members()
        self._enable_migration_mode()
        self.client = Client()
        self.client.force_login(self.treasurer)

    def test_all_14_excel_templates_downloadable_and_well_formed(self):
        self.assertEqual(len(TEMPLATE_SPECS), 14)
        for data_type, spec in TEMPLATE_SPECS.items():
            resp = self.client.get(reverse("data_migration:download_template", args=[data_type]))
            self.assertEqual(resp.status_code, 200, f"Template failed for {data_type}")
            self.assertIn("spreadsheetml.sheet", resp["Content-Type"])
            wb = load_workbook(BytesIO(resp.content))
            self.assertIn("Instructions", wb.sheetnames)
            self.assertEqual(wb.sheetnames[0], spec.sheet_name)
            ws = wb[spec.sheet_name]
            headers = [ws.cell(row=1, column=i + 1).value for i in range(len(spec.columns))]
            self.assertEqual(headers, [c.name for c in spec.columns])

    def test_validation_errors_and_excel_error_report_download(self):
        # Missing full_name, duplicate ID, bad phone, future date
        bad_xlsx = _make_xlsx_bytes(
            ["member_number", "full_name", "id_number", "phone", "email", "membership_type", "date_joined", "status"],
            [
                ["G10-099", "", "21110001", "123", "not-an-email", "UNKNOWN", "2099-01-01", "ACTIVE"],
            ],
        )
        batch, val = execute_migration_import(
            data_type=MigrationDataType.MEMBERS,
            file_bytes=bad_xlsx,
            filename="bad_members.xlsx",
            actor=self.treasurer,
        )
        self.assertFalse(val.is_valid)
        self.assertEqual(batch.status, ImportBatchStatus.FAILED)
        self.assertEqual(batch.rows_created, 0)
        self.assertGreaterEqual(len(val.errors), 5)
        self.assertFalse(Member.objects.filter(member_number="G10-099").exists())

        # Download error report workbook
        resp = self.client.get(reverse("data_migration:batch_error_report", args=[batch.pk]))
        self.assertEqual(resp.status_code, 200)
        wb = load_workbook(BytesIO(resp.content))
        self.assertGreaterEqual(wb.active.max_row, 6)

    def test_duplicate_detection_in_contributions_and_loan_repayment_split_check(self):
        # 1. Duplicate contribution rows inside the same sheet
        dup_xlsx = _make_xlsx_bytes(
            ["member_number", "month", "share_paid", "welfare_paid", "payment_date", "payment_method", "receipt_number"],
            [
                ["G10-001", "2025-10", "15000", "1500", "2025-10-20", "BANK_DEPOSIT", "DUP-RCT-001"],
                ["G10-001", "2025-10", "15000", "1500", "2025-10-20", "BANK_DEPOSIT", "DUP-RCT-002"],
            ],
        )
        batch, val = execute_migration_import(
            data_type=MigrationDataType.MONTHLY_CONTRIBUTIONS,
            file_bytes=dup_xlsx,
            filename="dup_contrib.xlsx",
            actor=self.treasurer,
        )
        self.assertFalse(val.is_valid)
        self.assertEqual(batch.status, ImportBatchStatus.FAILED)
        self.assertTrue(any("duplicate" in e["reason"].lower() for e in val.errors))

        # 2. Dry-run preview creates zero DB records
        valid_xlsx = _make_xlsx_bytes(
            ["member_number", "month", "share_paid", "welfare_paid", "payment_date", "payment_method", "receipt_number"],
            [["G10-001", "2025-10", "15000", "1500", "2025-10-20", "BANK_DEPOSIT", "DRY-RCT-001"]],
        )
        dry_batch, dry_val = execute_migration_import(
            data_type=MigrationDataType.MONTHLY_CONTRIBUTIONS,
            file_bytes=valid_xlsx,
            filename="dry_contrib.xlsx",
            actor=self.treasurer,
            dry_run=True,
        )
        self.assertTrue(dry_val.is_valid)
        self.assertEqual(dry_batch.status, ImportBatchStatus.DRY_RUN)
        self.assertFalse(ContributionReceipt.objects.filter(receipt_number="DRY-RCT-001").exists())

        # 3. Loan repayment split mismatch rejected
        loan_xlsx = _make_xlsx_bytes(
            ["loan_number", "member_number", "loan_type", "amount", "rate_pct", "term_months", "start_date", "status"],
            [["LN-SPLIT-01", "G10-001", "SHORT_TERM", "100000", "6", "6", "2025-06-01", "ACTIVE"]],
        )
        lb, lv = execute_migration_import(
            data_type=MigrationDataType.LOANS,
            file_bytes=loan_xlsx,
            filename="loans.xlsx",
            actor=self.treasurer,
        )
        self.assertTrue(lv.is_valid)

        bad_rep_xlsx = _make_xlsx_bytes(
            ["loan_number", "payment_date", "amount", "penalty", "interest", "principal", "payment_method"],
            [["LN-SPLIT-01", "2025-07-01", "20000", "0", "3000", "10000", "BANK_DEPOSIT"]],
        )
        rb, rv = execute_migration_import(
            data_type=MigrationDataType.LOAN_REPAYMENTS,
            file_bytes=bad_rep_xlsx,
            filename="bad_rep.xlsx",
            actor=self.treasurer,
        )
        self.assertFalse(rv.is_valid)
        self.assertEqual(rb.status, ImportBatchStatus.FAILED)


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class MigrationImportLedgerAndRollbackTests(BaseMigrationTestMixin, TestCase):
    def setUp(self):
        self._setup_officers_and_members()
        self._enable_migration_mode()

    def test_end_to_end_import_gl_balance_no_double_posting_and_atomic_rollback(self):
        # 1. Import new member + NOK
        mem_xlsx = _make_xlsx_bytes(
            ["member_number", "full_name", "id_number", "phone", "email", "membership_type", "date_joined", "status"],
            [["G10-003", "Charles Ochieng", "21110003", "0711000003", "charles@g10.test", "FOUNDING", "2019-04-28", "ACTIVE"]],
        )
        b_mem, v_mem = execute_migration_import(
            data_type=MigrationDataType.MEMBERS,
            file_bytes=mem_xlsx,
            filename="members.xlsx",
            actor=self.treasurer,
        )
        self.assertTrue(v_mem.is_valid)
        m3 = Member.objects.get(member_number="G10-003")
        self.assertEqual(m3.data_source, RecordSource.IMPORTED)
        self.assertEqual(m3.import_batch_id, b_mem.pk)
        self.assertEqual(m3.phone, "+254711000003")

        nok_xlsx = _make_xlsx_bytes(
            ["member_number", "full_name", "relationship", "phone", "id_number", "allocation_percentage", "is_primary", "is_trustee"],
            [["G10-003", "Grace Ochieng", "SPOUSE", "0722000003", "28880003", "100", "YES", "NO"]],
        )
        b_nok, v_nok = execute_migration_import(
            data_type=MigrationDataType.NEXT_OF_KIN,
            file_bytes=nok_xlsx,
            filename="nok.xlsx",
            actor=self.treasurer,
        )
        self.assertTrue(v_nok.is_valid)
        self.assertEqual(NextOfKin.objects.filter(member=m3, data_source=RecordSource.IMPORTED).count(), 1)

        # 2. Import Account Opening Balances (GL 3095)
        acct_ob = _make_xlsx_bytes(
            ["account_type", "as_of_date", "balance", "reference", "notes"],
            [
                ["MAIN_BANK", "2025-12-31", "1000000.00", "IM-2025-CLOSE", "I&M Kitale Closing"],
                ["MPESA_CLEARING", "2025-12-31", "50000.00", "MP-2025-CLOSE", "Paybill Closing"],
            ],
        )
        b_acct, v_acct = execute_migration_import(
            data_type=MigrationDataType.ACCOUNT_OPENING_BALANCES,
            file_bytes=acct_ob,
            filename="acct_ob.xlsx",
            actor=self.treasurer,
        )
        self.assertTrue(v_acct.is_valid)
        self.assertEqual(get_account_balance(GLAccountCode.MAIN_BANK), Decimal("1000000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.MPESA_CLEARING), Decimal("50000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.OPENING_BALANCE_EQUITY), Decimal("1050000.00"))

        # 3. Import Member Opening Balances (shares + welfare + unpaid fines)
        ob_xlsx = _make_xlsx_bytes(
            ["member_number", "as_of_date", "shares_balance", "welfare_balance", "fines_owed", "notes"],
            [
                ["G10-001", "2025-12-31", "500000.00", "30000.00", "1500.00", "Audited 2025 OB"],
                ["G10-002", "2025-12-31", "400000.00", "20000.00", "0.00", "Audited 2025 OB"],
            ],
        )
        b_ob, v_ob = execute_migration_import(
            data_type=MigrationDataType.OPENING_BALANCES,
            file_bytes=ob_xlsx,
            filename="member_ob.xlsx",
            actor=self.treasurer,
        )
        self.assertTrue(v_ob.is_valid)
        self.assertEqual(get_member_total_shares(self.m1), Decimal("500000.00"))
        # CRITICAL: Verify finance/signals.py did NOT double-post Opening Balances to MAIN_BANK!
        self.assertEqual(get_account_balance(GLAccountCode.MAIN_BANK), Decimal("1000000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.MEMBER_SHARE_CAPITAL), Decimal("900000.00"))
        self.assertEqual(get_account_balance(GLAccountCode.WELFARE_FUND), Decimal("50000.00"))
        self.assertEqual(Fine.objects.filter(member=self.m1, status=FineStatus.UNPAID).count(), 1)

        # 4. Import Monthly Contributions via CSV (also tests receipt sequence floor!)
        csv_bytes = (
            "member_number,month,share_paid,welfare_paid,payment_date,payment_method,receipt_number,reference,notes\n"
            "G10-001,2025-11,15000.00,1500.00,2025-11-25,BANK_DEPOSIT,G10-RCT-2025-0450,SLIP-450,Nov 2025\n"
            "G10-002,2025-11,15000.00,1500.00,2025-11-26,MPESA,G10-RCT-2025-0451,MPE-451,Nov 2025\n"
        ).encode("utf-8")
        b_contrib, v_contrib = execute_migration_import(
            data_type=MigrationDataType.MONTHLY_CONTRIBUTIONS,
            file_bytes=csv_bytes,
            filename="contrib_nov2025.csv",
            actor=self.treasurer,
        )
        self.assertTrue(v_contrib.is_valid)
        self.assertEqual(b_contrib.rows_created, 2)
        # Verify exact GL count — only ONE journal per receipt (no signal duplicate!)
        self.assertEqual(JournalEntry.objects.filter(reference_code="G10-RCT-2025-0450").count(), 1)
        self.assertEqual(get_account_balance(GLAccountCode.MAIN_BANK), Decimal("1016500.00"))
        self.assertEqual(get_account_balance(GLAccountCode.MPESA_CLEARING), Decimal("66500.00"))
        self.assertEqual(get_member_total_shares(self.m1), Decimal("515000.00"))
        # Receipt sequence continuation check!
        next_rno = generate_next_receipt_number(date(2026, 1, 5))
        self.assertTrue(next_rno.endswith("0452"), f"Expected sequence >= 452, got {next_rno}")

        # 5. Import Meetings & Attendance (verify LATE / ABSENT does NOT auto-create fines!)
        fines_before_mtg = Fine.objects.count()
        mtg_xlsx = _make_xlsx_bytes(
            ["meeting_date", "meeting_type", "title", "venue", "minutes_summary", "member_number", "attendance_status"],
            [
                ["2025-11-02", "REGULAR", "Nov 2025 Regular", "Kitale", "Adopted budget", "G10-001", "LATE"],
                ["2025-11-02", "REGULAR", "Nov 2025 Regular", "Kitale", "Adopted budget", "G10-002", "ABSENT_WITHOUT_APOLOGY"],
            ],
        )
        b_mtg, v_mtg = execute_migration_import(
            data_type=MigrationDataType.MEETINGS,
            file_bytes=mtg_xlsx,
            filename="meetings.xlsx",
            actor=self.treasurer,
        )
        self.assertTrue(v_mtg.is_valid)
        self.assertEqual(Meeting.objects.filter(data_source=RecordSource.IMPORTED).count(), 1)
        self.assertEqual(MeetingAttendance.objects.filter(data_source=RecordSource.IMPORTED).count(), 2)
        self.assertEqual(Fine.objects.count(), fines_before_mtg)

        # 6. Import remaining categories: Entry Shares, Fines, Welfare, Investments, Office Bearers, Dividends
        es_xlsx = _make_xlsx_bytes(
            ["member_number", "total_entry_share", "amount_paid", "payment_date", "payment_method", "receipt_number"],
            [["G10-003", "100000", "100000", "2019-06-28", "BANK_DEPOSIT", "OLD-ES-003"]],
        )
        self.assertTrue(execute_migration_import(data_type=MigrationDataType.ENTRY_SHARES, file_bytes=es_xlsx, filename="es.xlsx", actor=self.treasurer)[1].is_valid)

        fn_xlsx = _make_xlsx_bytes(
            ["member_number", "fine_type", "amount", "incident_date", "status", "paid_date", "payment_method", "receipt_number"],
            [["G10-002", "LATENESS", "500", "2025-10-05", "PAID", "2025-10-05", "CASH", "OLD-FN-101"]],
        )
        self.assertTrue(execute_migration_import(data_type=MigrationDataType.FINES, file_bytes=fn_xlsx, filename="fines.xlsx", actor=self.treasurer)[1].is_valid)

        wlf_xlsx = _make_xlsx_bytes(
            ["claim_number", "member_number", "event_type", "beneficiary_name", "event_date", "entitled_amount", "disbursed_date", "refund_amount", "refund_date", "payment_method"],
            [["WLF-OLD-01", "G10-001", "SICK_MEMBER", "Alice Wanjiku", "2025-08-01", "100000", "2025-08-02", "40000", "2025-11-01", "BANK_DEPOSIT"]],
        )
        self.assertTrue(execute_migration_import(data_type=MigrationDataType.WELFARE, file_bytes=wlf_xlsx, filename="wlf.xlsx", actor=self.treasurer)[1].is_valid)
        self.assertEqual(WelfareClaim.objects.get(claim_number="WLF-OLD-01").status, WelfareClaimStatus.REFUNDING)

        inv_xlsx = _make_xlsx_bytes(
            ["project_code", "project_name", "category", "location", "target_capital", "project_status", "member_number", "contribution_amount", "contribution_date", "payment_method"],
            [["G10-INV-2024-01", "Kitale Plots", "LAND_ACQUISITION", "Kitale", "5000000", "COMMENCED", "G10-001", "500000", "2024-10-01", "BANK_DEPOSIT"]],
        )
        self.assertTrue(execute_migration_import(data_type=MigrationDataType.INVESTMENTS, file_bytes=inv_xlsx, filename="inv.xlsx", actor=self.treasurer)[1].is_valid)
        self.assertEqual(InvestmentProject.objects.filter(project_code="G10-INV-2024-01").count(), 1)

        ob_off_xlsx = _make_xlsx_bytes(
            ["office", "member_number", "start_date", "end_date", "term_status"],
            [["CHAIRPERSON", "G10-001", "2025-01-01", "2026-12-31", "ACTIVE"]],
        )
        self.assertTrue(execute_migration_import(data_type=MigrationDataType.OFFICE_BEARERS, file_bytes=ob_off_xlsx, filename="off.xlsx", actor=self.treasurer)[1].is_valid)
        self.assertEqual(OfficeBearerTerm.objects.filter(data_source=RecordSource.IMPORTED).count(), 1)

        div_xlsx = _make_xlsx_bytes(
            ["financial_year", "member_number", "amount", "paid_date", "payment_method"],
            [["2024", "G10-001", "25000", "2024-12-15", "EFT"]],
        )
        self.assertTrue(execute_migration_import(data_type=MigrationDataType.DIVIDENDS, file_bytes=div_xlsx, filename="div.xlsx", actor=self.treasurer)[1].is_valid)
        self.assertEqual(DividendCycle.objects.filter(financial_year=2024, data_source=RecordSource.IMPORTED).count(), 1)

        # Whole General Ledger MUST be strictly balanced!
        _assert_trial_balance_balanced(self)

        # 7. Atomic Rollback of Monthly Contributions batch
        rb_res = rollback_import_batch(
            batch=b_contrib,
            actor=self.treasurer,
            reason="Uploaded wrong November worksheet",
        )
        self.assertGreater(rb_res["total_deleted"], 0)
        b_contrib.refresh_from_db()
        self.assertEqual(b_contrib.status, ImportBatchStatus.ROLLED_BACK)
        self.assertFalse(ContributionReceipt.objects.filter(receipt_number="G10-RCT-2025-0450").exists())
        self.assertEqual(JournalEntry.objects.filter(reference_code="G10-RCT-2025-0450").count(), 0)
        self.assertEqual(get_member_total_shares(self.m1), Decimal("500000.00"))
        _assert_trial_balance_balanced(self)
        self.assertTrue(AuditLog.objects.filter(action="MIGRATION_BATCH_ROLLED_BACK").exists())

    def test_historic_effective_from_rates_and_legacy_opening_balance_loan(self):
        # Amend MONTHLY_SHARE_CONTRIBUTION effective 2026-01-01 from 15,000 -> 20,000
        setting = ConstitutionSetting.objects.get(key=ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION)
        setting.amend(
            new_value="20000.00",
            meeting_reference="AGM Nov 2025",
            amendment_date=date(2026, 1, 1),
            approved_by=self.admin,
            total_eligible_members=10,
            votes_in_favor=10,
        )

        self.assertEqual(get_decimal_setting_as_of(ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION, date(2025, 11, 30)), Decimal("15000.00"))
        self.assertEqual(get_decimal_setting_as_of(ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION, date(2026, 1, 31)), Decimal("20000.00"))

        # Import a 2025-11 contribution of 15,000 -> should be marked PAID (not PARTIAL!) because historic rate was 15,000!
        c_xlsx = _make_xlsx_bytes(
            ["member_number", "month", "share_paid", "welfare_paid", "payment_date", "payment_method"],
            [["G10-001", "2025-11", "15000", "1500", "2025-11-28", "BANK_DEPOSIT"]],
        )
        b_c, v_c = execute_migration_import(
            data_type=MigrationDataType.MONTHLY_CONTRIBUTIONS,
            file_bytes=c_xlsx,
            filename="hist_rate.xlsx",
            actor=self.treasurer,
        )
        self.assertTrue(v_c.is_valid)
        obs = MonthlyShareContribution.objects.get(member=self.m1, year=2025, month=11)
        self.assertEqual(obs.amount_due, Decimal("15000.00"))
        self.assertEqual(obs.status, "PAID")

        # Import a Legacy-Terms Opening-Balance-Only running loan
        loan_ob_xlsx = _make_xlsx_bytes(
            [
                "loan_number", "member_number", "loan_type", "amount", "rate_pct", "term_months",
                "start_date", "processing_fee", "status", "collateral_note", "interest_method",
                "legacy_terms", "legacy_installment_amount", "opening_balance_only",
                "opening_principal", "opening_interest", "opening_penalty",
                "next_due_date", "remaining_installments",
            ],
            [
                [
                    "G10-LN-LEGACY-01", "G10-001", "LONG_TERM_SECURED", "500000", "12.00", "24",
                    "2024-06-01", "2500", "ACTIVE", "Title Deed Kitale/123", "REDUCING_BALANCE_EQUAL_PRINCIPAL",
                    "YES", "25000.00", "YES",
                    "180000.00", "18000.00", "2000.00",
                    "2026-01-31", "6",
                ]
            ],
        )
        b_ln, v_ln = execute_migration_import(
            data_type=MigrationDataType.LOANS,
            file_bytes=loan_ob_xlsx,
            filename="legacy_loan.xlsx",
            actor=self.treasurer,
        )
        self.assertTrue(v_ln.is_valid, v_ln.errors)
        loan = LoanApplication.objects.get(loan_number="G10-LN-LEGACY-01")
        self.assertTrue(loan.is_legacy_terms)
        self.assertEqual(loan.data_source, RecordSource.IMPORTED)
        self.assertEqual(loan.installments.count(), 6)
        self.assertEqual(loan.total_outstanding, Decimal("200000.00"))
        _assert_trial_balance_balanced(self)

        # Verify badges render on Loan Detail UI
        c = Client()
        c.force_login(self.treasurer)
        resp = c.get(reverse("loans:detail", args=[loan.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Legacy Terms")
        self.assertContains(resp, "Imported")


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class BackdatedManualEntryAndBulkGridTests(BaseMigrationTestMixin, TestCase):
    def setUp(self):
        self._setup_officers_and_members()
        self._enable_migration_mode()

    def test_backdated_entries_across_five_modules_and_bulk_grid(self):
        # 1. Backdated Contribution with unique original paper receipt number
        receipt = record_contribution_payment(
            member=self.m1,
            recorded_by=self.treasurer,
            payment_date=date(2025, 10, 15),
            payment_method=PaymentMethod.BANK_DEPOSIT,
            monthly_share_amount=Decimal("15000.00"),
            welfare_amount=Decimal("1500.00"),
            period_year=2025,
            period_month=10,
            is_backdated=True,
            custom_receipt_number="PAPER-2025-0900",
            backdate_reason="Entering verified October paper receipt book",
        )
        self.assertEqual(receipt.receipt_number, "PAPER-2025-0900")
        self.assertEqual(receipt.data_source, RecordSource.BACKDATED)
        self.assertTrue(AuditLog.objects.filter(action="BACKDATED_ENTRY_RECORDED").exists())
        # Receipt sequence continues above 900!
        self.assertTrue(generate_next_receipt_number(date(2026, 1, 10)).endswith("0901"))

        # Backdated without reason MUST fail
        with self.assertRaises(ValidationError):
            record_contribution_payment(
                member=self.m1,
                recorded_by=self.treasurer,
                payment_date=date(2025, 9, 15),
                payment_method=PaymentMethod.CASH,
                monthly_share_amount=Decimal("15000.00"),
                is_backdated=True,
                backdate_reason="",
            )

        # 2. Backdated Loan Repayment
        loan_xlsx = _make_xlsx_bytes(
            ["loan_number", "member_number", "loan_type", "amount", "rate_pct", "term_months", "start_date", "status"],
            [["LN-BD-01", "G10-001", "EMERGENCY", "50000", "2", "3", "2025-09-01", "ACTIVE"]],
        )
        execute_migration_import(data_type=MigrationDataType.LOANS, file_bytes=loan_xlsx, filename="l.xlsx", actor=self.treasurer)
        loan = LoanApplication.objects.get(loan_number="LN-BD-01")
        rep = record_loan_repayment(
            loan=loan,
            recorded_by=self.treasurer,
            amount=Decimal("17000.00"),
            payment_date=date(2025, 10, 1),
            payment_method=PaymentMethod.BANK_DEPOSIT,
            is_backdated=True,
            custom_receipt_number="PAPER-LR-001",
            backdate_reason="October cashbook loan installment",
        )
        self.assertEqual(rep.data_source, RecordSource.BACKDATED)
        self.assertEqual(rep.receipt_number, "PAPER-LR-001")

        # 3. Backdated Fine Collection
        fine = raise_fine(
            member=self.m2,
            raised_by=self.whip,
            fine_type=FineType.LATENESS,
            incident_date=date(2025, 10, 5),
            meeting_reference="Oct 2025 Meeting",
        )
        fp = collect_fine_payment(
            fine=fine,
            collected_by=self.treasurer,
            amount=fine.amount,
            payment_date=date(2025, 10, 5),
            payment_method=PaymentMethod.CASH,
            is_backdated=True,
            custom_receipt_number="PAPER-FN-001",
            backdate_reason="Collected on paper fine slip",
        )
        self.assertEqual(fp.data_source, RecordSource.BACKDATED)
        self.assertEqual(fp.receipt_number, "PAPER-FN-001")

        # 4. Backdated Welfare Monthly + Refund
        w_rct = record_monthly_welfare_contribution(
            member=self.m2,
            recorded_by=self.treasurer,
            year=2025,
            month=10,
            amount=Decimal("1500.00"),
            payment_date=date(2025, 10, 18),
            payment_method=PaymentMethod.BANK_DEPOSIT,
            is_backdated=True,
            custom_receipt_number="PAPER-WLF-001",
            backdate_reason="October welfare slip",
        )
        self.assertEqual(w_rct.data_source, RecordSource.BACKDATED)

        claim = WelfareClaim.objects.create(
            claim_number="G10-WLF-BD-01",
            member=self.m1,
            event_type=WelfareEventType.SICK_MEMBER,
            beneficiary_name="Alice Wanjiku",
            event_date=date(2025, 9, 10),
            entitled_amount=Decimal("100000.00"),
            disbursed_amount=Decimal("100000.00"),
            disbursed_date=date(2025, 9, 12),
            status=WelfareClaimStatus.DISBURSED,
            submitted_by=self.treasurer,
            approved_by=self.treasurer,
            disbursed_by=self.treasurer,
        )
        w_ref = record_welfare_refund(
            claim=claim,
            payer_member=self.m1,
            received_by=self.treasurer,
            amount=Decimal("20000.00"),
            refund_date=date(2025, 11, 10),
            payment_method=PaymentMethod.BANK_DEPOSIT,
            is_backdated=True,
            custom_receipt_number="PAPER-WR-001",
            backdate_reason="Historical welfare refund receipt",
        )
        self.assertEqual(w_ref.data_source, RecordSource.BACKDATED)

        # 5. Backdated Historical Meeting
        mtg = schedule_meeting(
            called_by=self.secretary,
            title="Past Regular Meeting — Sep 2025",
            meeting_type=MeetingType.REGULAR,
            scheduled_date=date(2025, 9, 7),
            venue="Kitale",
            is_backdated=True,
            backdate_reason="Entering paper minute book",
        )
        self.assertEqual(mtg.data_source, RecordSource.BACKDATED)
        self.assertEqual(mtg.status, MeetingStatus.HELD)
        self.assertEqual(Notification.objects.count(), 0)

        # 6. Spreadsheet-like Bulk-Entry Grid
        grid_batch, grid_val = import_bulk_contribution_grid(
            raw_rows=[
                (
                    1,
                    {
                        "member_number": "G10-001",
                        "month": "2025-12",
                        "share_paid": "15000.00",
                        "welfare_paid": "1500.00",
                        "payment_date": "2025-12-20",
                        "payment_method": "BANK_DEPOSIT",
                        "receipt_number": "GRID-2025-001",
                        "reference": "SLIP-G1",
                        "notes": "Pasted from Excel",
                    },
                ),
                (
                    2,
                    {
                        "member_number": "G10-002",
                        "month": "2025-12",
                        "share_paid": "15000.00",
                        "welfare_paid": "1500.00",
                        "payment_date": "2025-12-21",
                        "payment_method": "MPESA",
                        "receipt_number": "GRID-2025-002",
                        "reference": "MP-G2",
                        "notes": "Pasted from Excel",
                    },
                ),
            ],
            actor=self.treasurer,
        )
        self.assertTrue(grid_val.is_valid)
        self.assertEqual(grid_batch.rows_created, 2)
        self.assertTrue(ContributionReceipt.objects.filter(receipt_number="GRID-2025-001").exists())
        _assert_trial_balance_balanced(self)


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ReconciliationFinalizationAndStatementsTests(BaseMigrationTestMixin, TestCase):
    def setUp(self):
        self._setup_officers_and_members()
        self._enable_migration_mode(go_live_date=date(2025, 12, 31))

        # Import realistic opening position
        acct_ob = _make_xlsx_bytes(
            ["account_type", "as_of_date", "balance", "reference"],
            [["MAIN_BANK", "2025-12-31", "600000.00", "IM-OB-2025"]],
        )
        execute_migration_import(data_type=MigrationDataType.ACCOUNT_OPENING_BALANCES, file_bytes=acct_ob, filename="a.xlsx", actor=self.treasurer)

        mem_ob = _make_xlsx_bytes(
            ["member_number", "as_of_date", "shares_balance", "welfare_balance", "fines_owed"],
            [
                ["G10-001", "2025-12-31", "350000.00", "25000.00", "0.00"],
                ["G10-002", "2025-12-31", "250000.00", "25000.00", "0.00"],
            ],
        )
        execute_migration_import(data_type=MigrationDataType.OPENING_BALANCES, file_bytes=mem_ob, filename="m.xlsx", actor=self.treasurer)

    def test_reconciliation_blocks_finalize_and_settings_until_dual_approved_then_locks_period(self):
        # 1. Enter Control Totals with a Ksh 5,000 variance on Main Bank (605,000 vs 600,000)
        rec = save_control_totals(
            as_of_date=date(2025, 12, 31),
            control_total_shares=Decimal("600000.00"),
            control_welfare_fund=Decimal("50000.00"),
            control_loans_outstanding=ZERO,
            control_fines_owed=ZERO,
            control_main_bank_balance=Decimal("605000.00"),
            control_project_bank_balance=ZERO,
            control_mpesa_balance=ZERO,
            actor=self.treasurer,
        )
        self.assertEqual(rec.status, ReconciliationStatus.MISMATCH)

        ok, msg = can_exit_migration_mode()
        self.assertFalse(ok)
        self.assertIn("differences", msg.lower())

        # Finalize MUST be blocked!
        with self.assertRaises(ValidationError):
            finalize_migration(reconciliation=rec, actor=self.admin)

        # Turning Migration Mode OFF in System Settings MUST also be blocked!
        cfg = SystemSetting.get_solo()
        form = MaintenanceSettingsForm(
            data={
                "maintenance_mode": False,
                "maintenance_message": cfg.maintenance_message,
                "data_migration_mode": False,
                "migration_go_live_date": "2025-12-31",
            },
            instance=cfg,
        )
        self.assertFalse(form.is_valid())
        self.assertTrue(form.non_field_errors())

        # 2. Treasurer creates an adjustment of +5,000 on MAIN_BANK -> single approval NOT enough!
        adj = create_reconciliation_adjustment(
            reconciliation=rec,
            category=AdjustmentCategory.MAIN_BANK,
            amount=Decimal("5000.00"),
            explanation="Unrecorded December 2025 I&M bank interest credit confirmed on statement",
            actor=self.treasurer,
        )
        self.assertIsNotNone(adj.approved_by_treasurer_id)
        self.assertIsNone(adj.approved_by_chairperson_id)
        self.assertFalse(adj.is_fully_approved)

        # Still blocked before Chairperson co-approves!
        with self.assertRaises(ValidationError):
            finalize_migration(reconciliation=rec, actor=self.admin)

        # Chairperson cannot be bypassed by Treasurer approving twice
        with self.assertRaises(PermissionDenied):
            approve_reconciliation_adjustment(adjustment=adj, actor=self.auditor)

        # 3. Chairperson co-approves -> posts balanced GL entry & clears variance to 0.00!
        approve_reconciliation_adjustment(adjustment=adj, actor=self.chair)
        adj.refresh_from_db()
        rec.refresh_from_db()
        self.assertTrue(adj.is_fully_approved)
        self.assertIsNotNone(adj.journal_entry_id)
        self.assertEqual(rec.status, ReconciliationStatus.READY)
        self.assertEqual(get_account_balance(GLAccountCode.MAIN_BANK), Decimal("605000.00"))
        _assert_trial_balance_balanced(self)

        # 4. Excel and PDF Reconciliation Exports succeed
        client = Client()
        client.force_login(self.auditor)  # Auditor has read-only export access
        xlsx_resp = client.get(reverse("data_migration:reconciliation_export") + "?format=xlsx")
        self.assertEqual(xlsx_resp.status_code, 200)
        self.assertTrue(xlsx_resp.content.startswith(b"PK"))
        pdf_resp = client.get(reverse("data_migration:reconciliation_export") + "?format=pdf")
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertTrue(pdf_resp.content.startswith(b"%PDF-"))

        # 5. Member Statement Confirmation & Dispute flow
        client.force_login(self.member_user_1)
        self.assertEqual(
            client.get(reverse("data_migration:member_statement_preview", args=[self.m1.pk])).status_code,
            200,
        )
        # Cannot view another member's preview!
        self.assertEqual(
            client.get(reverse("data_migration:member_statement_preview", args=[self.m2.pk])).status_code,
            403,
        )
        conf = submit_member_statement_response(
            member=self.m1,
            action="DISPUTE",
            actor=self.member_user_1,
            comment="My November receipt was Ksh 15,000 please verify",
        )
        self.assertEqual(conf.status, StatementConfirmationStatus.DISPUTED)
        resolve_member_statement_dispute(
            confirmation=conf,
            actor=self.treasurer,
            resolution_note="Verified against bank statement and reconciled",
        )
        conf.refresh_from_db()
        self.assertEqual(conf.status, StatementConfirmationStatus.RESOLVED)
        submit_member_statement_response(
            member=self.m1,
            action="CONFIRM",
            actor=self.member_user_1,
            comment="All figures match my passbook",
        )
        conf.refresh_from_db()
        self.assertEqual(conf.status, StatementConfirmationStatus.CONFIRMED)

        # 6. Finalize Migration succeeds, turns OFF Migration Mode, and locks <= go_live_date!
        finalize_migration(reconciliation=rec, actor=self.admin)
        cfg = SystemSetting.get_solo()
        self.assertFalse(cfg.data_migration_mode)
        self.assertTrue(cfg.migration_finalized_lock)

        # Post-finalization: new bulk import blocked
        with self.assertRaises(ValidationError):
            execute_migration_import(
                data_type=MigrationDataType.MEMBERS,
                file_bytes=_make_xlsx_bytes(["member_number"], [["G10-099"]]),
                filename="blocked.xlsx",
                actor=self.admin,
            )

        # Post-finalization: rollback of historical batch blocked
        old_batch = ImportBatch.objects.filter(status=ImportBatchStatus.IMPORTED).first()
        with self.assertRaises(ValidationError):
            rollback_import_batch(batch=old_batch, actor=self.admin, reason="Should be blocked after finalize")

        # Post-finalization: backdated contribution on or before go_live_date is BLOCKED!
        with self.assertRaises(ValidationError):
            record_contribution_payment(
                member=self.m1,
                recorded_by=self.treasurer,
                payment_date=date(2025, 12, 15),
                payment_method=PaymentMethod.BANK_DEPOSIT,
                monthly_share_amount=Decimal("15000.00"),
                is_backdated=True,
                backdate_reason="Locked historical period attempt",
            )

        # Post-finalization: explicit GL Reversal Entry IS allowed and stays balanced!
        locked_je = JournalEntry.objects.filter(entry_date__lte=date(2025, 12, 31)).first()
        rev_je = create_reversal_journal_entry(
            original_journal=locked_je,
            reversal_date=date(2026, 1, 5),
            reason="Correcting cut-over classification via formal reversal",
            posted_by=self.treasurer,
        )
        self.assertTrue(rev_je.is_reversal)
        self.assertEqual(rev_je.reverses_journal_id, locked_je.pk)
        _assert_trial_balance_balanced(self)


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class MigrationModeGuardrailsRBACAndCLITests(BaseMigrationTestMixin, TestCase):
    def setUp(self):
        self._setup_officers_and_members()
        self._enable_migration_mode(go_live_date=date(2025, 12, 31))

    def test_zero_notifications_sms_email_auto_penalties_reminders_and_mpesa_blocked_in_migration_mode(self):
        mail.outbox.clear()

        # 1. In-app notification suppressed
        created_notifs = notify_users(
            recipients=[self.member_user_1, self.treasurer],
            title="Test Alert",
            message="Should be suppressed",
            category=NotificationCategory.CONTRIBUTION,
        )
        self.assertEqual(created_notifs, [])
        self.assertEqual(Notification.objects.count(), 0)

        # 2. Email suppressed
        sent_cnt = send_email_with_system_settings(
            subject="Test Migration Suppression",
            body="Should not send",
            recipient_list=["member1.mig@g10.test"],
        )
        self.assertEqual(sent_cnt, 0)
        self.assertEqual(len(mail.outbox), 0)

        # 3. SMS suppressed
        sms_res = dispatch_sms(phone_number="254711000001", message="Should not send")
        self.assertEqual(sms_res.status, "SKIPPED")

        # 4. Month-end auto penalties suppressed
        MonthlyShareContribution.objects.create(
            member=self.m1,
            year=2025,
            month=11,
            due_date=date(2025, 11, 30),
            amount_due=Decimal("15000.00"),
            amount_paid=ZERO,
        )
        pen_res = process_month_end_defaults(as_of_date=date(2025, 12, 15))
        self.assertEqual(pen_res["penalties_applied"], 0)

        # 5. Late loan auto penalties suppressed
        loan_xlsx = _make_xlsx_bytes(
            ["loan_number", "member_number", "loan_type", "amount", "rate_pct", "term_months", "start_date", "status"],
            [["LN-GUARD-01", "G10-001", "EMERGENCY", "30000", "2", "1", "2025-10-01", "ACTIVE"]],
        )
        execute_migration_import(data_type=MigrationDataType.LOANS, file_bytes=loan_xlsx, filename="g.xlsx", actor=self.treasurer)
        lp_res = assess_late_loan_penalties(as_of_date=date(2025, 12, 15))
        self.assertEqual(lp_res["penalties_created"], 0)

        # 6. Constitutional reminders suppressed
        rem_res = run_all_constitutional_reminders(as_of_date=date(2025, 12, 15))
        self.assertEqual(rem_res["total_sent"], 0)

        # 7. M-Pesa STK Push strictly blocked
        with self.assertRaises(ValidationError):
            start_member_stk_push(
                user=self.member_user_1,
                member=self.m1,
                phone_number="254711000001",
                amount=Decimal("1000.00"),
                purpose="MONTHLY_SHARE",
            )

        # 8. Even after Migration Mode is turned OFF, dates <= go_live_date are STILL skipped by auto-penalties!
        cfg = SystemSetting.get_solo()
        cfg.data_migration_mode = False
        cfg.save()
        pen_after = process_month_end_defaults(as_of_date=date(2026, 1, 15))
        obs = MonthlyShareContribution.objects.get(member=self.m1, year=2025, month=11)
        self.assertEqual(obs.penalty_amount, ZERO)
        self.assertEqual(pen_after["penalties_applied"], 0)

        lp_after = assess_late_loan_penalties(as_of_date=date(2026, 1, 15))
        self.assertEqual(lp_after["penalties_created"], 0)

    def test_strict_rbac_permissions_across_roles(self):
        client = Client()

        # Member: blocked from Hub, Wizard, Bulk Entry, Reconciliation
        client.force_login(self.member_user_1)
        for name in ("data_migration:hub", "data_migration:wizard", "data_migration:bulk_entry", "data_migration:reconciliation"):
            self.assertEqual(client.get(reverse(name)).status_code, 403, f"Member should get 403 on {name}")

        # Auditor: read-only on Hub & Reconciliation, blocked on Wizard & Bulk Entry
        client.force_login(self.auditor)
        self.assertEqual(client.get(reverse("data_migration:hub")).status_code, 200)
        self.assertEqual(client.get(reverse("data_migration:reconciliation")).status_code, 200)
        self.assertEqual(client.get(reverse("data_migration:wizard")).status_code, 403)
        self.assertEqual(client.get(reverse("data_migration:bulk_entry")).status_code, 403)
        self.assertEqual(client.post(reverse("data_migration:finalize")).status_code, 403)

        # Chairperson: can view Hub & Reconciliation, blocked on Wizard
        client.force_login(self.chair)
        self.assertEqual(client.get(reverse("data_migration:hub")).status_code, 200)
        self.assertEqual(client.get(reverse("data_migration:reconciliation")).status_code, 200)
        self.assertEqual(client.get(reverse("data_migration:wizard")).status_code, 403)

        # Treasurer & System Admin: full access
        for officer in (self.treasurer, self.admin):
            client.force_login(officer)
            for name in ("data_migration:hub", "data_migration:wizard", "data_migration:bulk_entry", "data_migration:reconciliation", "data_migration:guide"):
                self.assertEqual(client.get(reverse(name)).status_code, 200, f"{officer.role} failed on {name}")

    def test_cli_import_records_and_load_sample_data_commands(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "cli_members.csv"
            csv_path.write_text(
                "member_number,full_name,id_number,phone,email,membership_type,date_joined,status\n"
                "G10-050,David Njoroge,25550050,0711550050,david.cli@g10.test,FOUNDING,2019-04-28,ACTIVE\n",
                encoding="utf-8",
            )
            out_dry = StringIO()
            call_command(
                "import_records",
                "members",
                str(csv_path),
                dry_run=True,
                user_email=self.admin.email,
                stdout=out_dry,
            )
            self.assertFalse(Member.objects.filter(member_number="G10-050").exists())

            out_real = StringIO()
            call_command(
                "import_records",
                "members",
                str(csv_path),
                user_email=self.admin.email,
                stdout=out_real,
            )
            self.assertTrue(Member.objects.filter(member_number="G10-050", data_source=RecordSource.IMPORTED).exists())

        # Test load_sample_data management command
        out_sample = StringIO()
        call_command("load_sample_data", go_live_date="2025-12-31", stdout=out_sample)
        self.assertTrue(Member.objects.filter(member_number="G10-S01").exists())
        self.assertGreaterEqual(Member.objects.count(), 6)
        self.assertEqual(Notification.objects.count(), 0)
        _assert_trial_balance_balanced(self)

