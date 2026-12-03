"""
Heavy unit & integration test suite for `loans` with hand-verified worked examples.

Covers:
- Eligibility against 3-month backdated shares
- Configurable 50% rule setting (`SHARES_PLUS_50_PCT` vs `PCT_OF_SHARES`)
- Emergency (2%, 1m, 0% fee), Short-Term (6%, 3m, 0.5% fee), Long-Term (15% p.a. / 1.25%/mo, 6–36m, reducing balance Equal Principal & EMI, 0.5% fee)
- Collateral (Vehicle Logbook / Land Title Deed) + mandatory Lawyer's Written Oath
- Unanimous member approval (borrower excluded)
- Top-Up rule (>=50% repaid, offsets previous loan, <=36 months total cap)
- 5% compounded monthly late penalty calculation (exact 1.05^n compounding, catch-up & partial-payment base)
- Waterfall repayment recording (Penalties -> Interest -> Principal) & Treasurer-only RBAC
- Member Loan Statement & live Dashboard integration
"""

import tempfile
from datetime import date
from decimal import Decimal
from io import StringIO

from django.core import mail
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User, UserRole
from contributions.models import LedgerEntryType, MemberLedgerEntry
from contributions.services import get_member_total_shares, record_contribution_payment
from core.constants import ConstitutionKey
from core.models import ConstitutionSetting, Notification, NotificationCategory
from core.services import invalidate_constitution_cache
from loans.models import (
    CollateralType,
    CollateralVerificationStatus,
    InterestMethod,
    LoanApplication,
    LoanCollateral,
    LoanInstallmentStatus,
    LoanStatus,
    LoanType,
    RepaymentSource,
    VoteDecision,
)
from loans.services import (
    INTERPRETATION_PCT_OF_SHARES,
    INTERPRETATION_SHARES_PLUS_50_PCT,
    activate_loan,
    assess_late_loan_penalties,
    calculate_processing_fee,
    cast_loan_approval_vote,
    compute_unsecured_long_term_limit,
    create_loan_application,
    disburse_loan,
    evaluate_loan_eligibility,
    generate_repayment_schedule,
    get_member_loan_summary,
    open_loan_voting,
    record_loan_repayment,
    submit_loan_application,
    verify_collateral,
)
from members.models import Member, MemberStatus, MembershipType


def _dummy_pdf(name: str = "doc.pdf") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, b"%PDF-1.4\n%Test Document\n%%EOF\n", content_type="application/pdf")


class LoansBaseTestCase(TestCase):
    """Shared fixtures with 3 active members (borrower + 2 unanimous voters) and role users."""

    @classmethod
    def setUpTestData(cls):
        cls.roles = {}
        for idx, (role_value, _) in enumerate(UserRole.choices, start=1):
            cls.roles[role_value] = User.objects.create_user(
                email=f"loan_{role_value.lower()}@g10.or.ke",
                phone_number=f"077000000{idx}",
                password="Password123!",
                first_name=role_value.title(),
                last_name="Officer",
                role=role_value,
                account_status="ACTIVE",
            )

        cls.other_member_user = User.objects.create_user(
            email="loan_member2@g10.or.ke",
            phone_number="0770000099",
            password="Password123!",
            first_name="Second",
            last_name="Voter",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )

        # Borrower (Member 1)
        cls.borrower = Member.objects.create(
            user=cls.roles[UserRole.MEMBER],
            member_number="G10-001",
            full_name="Daniel Wamalwa",
            id_number="27000001",
            phone="0771000001",
            email="daniel@g10.or.ke",
            date_joined=date(2025, 1, 1),
            membership_type=MembershipType.JOINING,
            status=MemberStatus.ACTIVE,
        )
        # Voter 1 (Treasurer)
        cls.voter_one = Member.objects.create(
            user=cls.roles[UserRole.TREASURER],
            member_number="G10-002",
            full_name="Grace Mutua",
            id_number="27000002",
            phone="0771000002",
            email="grace@g10.or.ke",
            date_joined=date(2025, 1, 1),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        # Voter 2 (Second Member)
        cls.voter_two = Member.objects.create(
            user=cls.other_member_user,
            member_number="G10-003",
            full_name="Isaac Korir",
            id_number="27000003",
            phone="0771000003",
            email="isaac@g10.or.ke",
            date_joined=date(2025, 1, 1),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )

    def setUp(self):
        super().setUp()
        invalidate_constitution_cache()

    def tearDown(self):
        invalidate_constitution_cache()
        super().tearDown()

    def _seed_borrower_shares(self, amount: Decimal, payment_date: date):
        """Helper to deposit entry shares for borrower on a specific historical date."""
        record_contribution_payment(
            member=self.borrower,
            recorded_by=self.roles[UserRole.TREASURER],
            payment_date=payment_date,
            entry_share_amount=amount,
        )

    def _approve_unanimously(self, loan: LoanApplication):
        """Cast unanimous approval votes respecting unsecured borrower-exclusion rule."""
        voters = (
            [self.voter_one, self.voter_two]
            if loan.excludes_borrower_from_voting
            else [self.borrower, self.voter_one, self.voter_two]
        )
        for voter in voters:
            cast_loan_approval_vote(
                loan=loan,
                voter=voter,
                decision=VoteDecision.APPROVED,
                comment="Approved",
            )
        loan.refresh_from_db()


class LoanEligibilityAnd50PctSettingWorkedTests(LoansBaseTestCase):
    """Worked examples for 3-month backdated share checks, processing fee, and 50% rule setting."""

    def test_worked_example_backdated_shares_and_emergency_short_term_limits(self):
        # Paid Ksh 100,000 on Jan 15 (>=3 months before Jun 15) and Ksh 50,000 on May 1 (too recent)
        self._seed_borrower_shares(Decimal("100000.00"), date(2026, 1, 15))
        self._seed_borrower_shares(Decimal("50000.00"), date(2026, 5, 1))

        # On 2026-06-15, backdated 3-month shares = Ksh 100,000.00 (NOT 150,000.00)
        info = evaluate_loan_eligibility(
            member=self.borrower,
            loan_type=LoanType.EMERGENCY,
            requested_amount=Decimal("100000.00"),
            tenure_months=1,
            as_of_date=date(2026, 6, 15),
        )
        self.assertEqual(info["backdated_shares"], Decimal("100000.00"))
        self.assertEqual(info["processing_fee_amount"], Decimal("0.00"))
        self.assertEqual(info["net_disbursed_amount"], Decimal("100000.00"))

        # Exceeding 100,000 backdated shares fails even though current total is 150,000
        with self.assertRaises(ValidationError):
            evaluate_loan_eligibility(
                member=self.borrower,
                loan_type=LoanType.EMERGENCY,
                requested_amount=Decimal("100001.00"),
                tenure_months=1,
                as_of_date=date(2026, 6, 15),
            )

        # Short-Term: 100,000 for 3 months -> 0.5% fee = Ksh 500.00
        st_info = evaluate_loan_eligibility(
            member=self.borrower,
            loan_type=LoanType.SHORT_TERM,
            requested_amount=Decimal("100000.00"),
            tenure_months=3,
            as_of_date=date(2026, 6, 15),
        )
        self.assertEqual(st_info["processing_fee_rate_pct"], Decimal("0.50"))
        self.assertEqual(st_info["processing_fee_amount"], Decimal("500.00"))
        self.assertEqual(st_info["net_disbursed_amount"], Decimal("99500.00"))

        # Short-Term tenure > 3 months rejected
        with self.assertRaises(ValidationError):
            evaluate_loan_eligibility(
                member=self.borrower,
                loan_type=LoanType.SHORT_TERM,
                requested_amount=Decimal("50000.00"),
                tenure_months=4,
                as_of_date=date(2026, 6, 15),
            )

    def test_worked_example_configurable_50_percent_rule_both_interpretations(self):
        # Backdated shares = Ksh 200,000.00
        self._seed_borrower_shares(Decimal("200000.00"), date(2026, 1, 10))
        app_date = date(2026, 6, 15)

        # MODE A (default): SHARES_PLUS_50_PCT -> Unsecured limit = 200k + 50% = Ksh 300,000.00
        limit_a, mode_a = compute_unsecured_long_term_limit(Decimal("200000.00"))
        self.assertEqual(mode_a, INTERPRETATION_SHARES_PLUS_50_PCT)
        self.assertEqual(limit_a, Decimal("300000.00"))

        ok_a = evaluate_loan_eligibility(
            member=self.borrower,
            loan_type=LoanType.LONG_TERM_UNSECURED,
            requested_amount=Decimal("300000.00"),
            tenure_months=12,
            as_of_date=app_date,
        )
        self.assertEqual(ok_a["processing_fee_amount"], Decimal("1500.00"))  # 0.5% of 300k

        # 300,001 Unsecured rejected under SHARES_PLUS_50_PCT
        with self.assertRaises(ValidationError):
            evaluate_loan_eligibility(
                member=self.borrower,
                loan_type=LoanType.LONG_TERM_UNSECURED,
                requested_amount=Decimal("300001.00"),
                tenure_months=12,
                as_of_date=app_date,
            )

        # Secured Long-Term 450,000 allowed (will require collateral + lawyer's oath)
        sec_ok = evaluate_loan_eligibility(
            member=self.borrower,
            loan_type=LoanType.LONG_TERM_SECURED,
            requested_amount=Decimal("450000.00"),
            tenure_months=24,
            as_of_date=app_date,
        )
        self.assertEqual(sec_ok["processing_fee_amount"], Decimal("2250.00"))  # 0.5% of 450k

        # MODE B: Amend ConstitutionSetting to PCT_OF_SHARES -> Unsecured limit = 50% of 200k = Ksh 100,000.00
        setting = ConstitutionSetting.objects.get(
            key=ConstitutionKey.LONG_TERM_50PCT_INTERPRETATION
        )
        setting.amend(
            new_value=INTERPRETATION_PCT_OF_SHARES,
            meeting_reference="AGM 2026",
            amendment_date=date(2026, 6, 1),
            approved_by=self.roles[UserRole.CHAIRPERSON],
            total_eligible_members=10,
            votes_in_favor=8,
            reason="Switch 50% rule interpretation to strict 50% of backdated shares.",
        )

        limit_b, mode_b = compute_unsecured_long_term_limit(Decimal("200000.00"))
        self.assertEqual(mode_b, INTERPRETATION_PCT_OF_SHARES)
        self.assertEqual(limit_b, Decimal("100000.00"))

        # 100,000 Unsecured passes; 120,000 Unsecured is NOW rejected under PCT_OF_SHARES
        evaluate_loan_eligibility(
            member=self.borrower,
            loan_type=LoanType.LONG_TERM_UNSECURED,
            requested_amount=Decimal("100000.00"),
            tenure_months=6,
            as_of_date=app_date,
        )
        with self.assertRaises(ValidationError):
            evaluate_loan_eligibility(
                member=self.borrower,
                loan_type=LoanType.LONG_TERM_UNSECURED,
                requested_amount=Decimal("120000.00"),
                tenure_months=12,
                as_of_date=app_date,
            )

        # Long-Term tenure boundaries: < 6 months and > 36 months rejected
        for invalid_months in (5, 37):
            with self.assertRaises(ValidationError):
                evaluate_loan_eligibility(
                    member=self.borrower,
                    loan_type=LoanType.LONG_TERM_UNSECURED,
                    requested_amount=Decimal("50000.00"),
                    tenure_months=invalid_months,
                    as_of_date=app_date,
                )


class RepaymentScheduleWorkedExamplesTests(LoansBaseTestCase):
    """Exact penny-verified worked schedule examples for every loan type."""

    def test_worked_example_emergency_loan_50000_at_2_pct_1_month(self):
        fee_rate, fee_amt = calculate_processing_fee(LoanType.EMERGENCY, Decimal("50000.00"))
        self.assertEqual(fee_rate, Decimal("0.00"))
        self.assertEqual(fee_amt, Decimal("0.00"))

        rows = generate_repayment_schedule(
            principal=Decimal("50000.00"),
            loan_type=LoanType.EMERGENCY,
            tenure_months=1,
            disbursement_date=date(2026, 6, 1),
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.due_date, date(2026, 7, 1))
        self.assertEqual(row.opening_balance, Decimal("50000.00"))
        self.assertEqual(row.principal_due, Decimal("50000.00"))
        self.assertEqual(row.interest_due, Decimal("1000.00"))
        self.assertEqual(row.total_due, Decimal("51000.00"))
        self.assertEqual(row.closing_balance, Decimal("0.00"))

    def test_worked_example_short_term_loan_60000_at_6_pct_3_months(self):
        fee_rate, fee_amt = calculate_processing_fee(LoanType.SHORT_TERM, Decimal("60000.00"))
        self.assertEqual(fee_rate, Decimal("0.50"))
        self.assertEqual(fee_amt, Decimal("300.00"))

        rows = generate_repayment_schedule(
            principal=Decimal("60000.00"),
            loan_type=LoanType.SHORT_TERM,
            tenure_months=3,
            disbursement_date=date(2026, 6, 1),
        )
        self.assertEqual(len(rows), 3)
        expected = [
            (1, date(2026, 7, 1), Decimal("60000.00"), Decimal("20000.00"), Decimal("1200.00"), Decimal("40000.00")),
            (2, date(2026, 8, 1), Decimal("40000.00"), Decimal("20000.00"), Decimal("1200.00"), Decimal("20000.00")),
            (3, date(2026, 9, 1), Decimal("20000.00"), Decimal("20000.00"), Decimal("1200.00"), Decimal("0.00")),
        ]
        for row, (num, due, op, prin, intr, cl) in zip(rows, expected):
            self.assertEqual((row.installment_number, row.due_date, row.opening_balance, row.principal_due, row.interest_due, row.closing_balance), (num, due, op, prin, intr, cl))
            self.assertEqual(row.total_due, Decimal("21200.00"))

        self.assertEqual(sum((r.principal_due for r in rows), Decimal("0.00")), Decimal("60000.00"))
        self.assertEqual(sum((r.interest_due for r in rows), Decimal("0.00")), Decimal("3600.00"))

    def test_worked_example_long_term_reducing_balance_equal_principal_120000_12m(self):
        # P = 120,000, r = 1.25%/mo (15% p.a.), N = 12 months
        # Equal principal = 10,000/mo; interest declines by 125/mo: 1500, 1375, ..., 125
        # Exact total interest = 12 * (1500 + 125) / 2 = Ksh 9,750.00
        rows = generate_repayment_schedule(
            principal=Decimal("120000.00"),
            loan_type=LoanType.LONG_TERM_UNSECURED,
            tenure_months=12,
            disbursement_date=date(2026, 1, 15),
            interest_method=InterestMethod.REDUCING_BALANCE_EQUAL_PRINCIPAL,
        )
        self.assertEqual(len(rows), 12)
        self.assertEqual(rows[0].opening_balance, Decimal("120000.00"))
        self.assertEqual(rows[0].principal_due, Decimal("10000.00"))
        self.assertEqual(rows[0].interest_due, Decimal("1500.00"))
        self.assertEqual(rows[0].total_due, Decimal("11500.00"))
        self.assertEqual(rows[0].closing_balance, Decimal("110000.00"))

        self.assertEqual(rows[1].interest_due, Decimal("1375.00"))
        self.assertEqual(rows[5].opening_balance, Decimal("70000.00"))
        self.assertEqual(rows[5].interest_due, Decimal("875.00"))

        self.assertEqual(rows[11].opening_balance, Decimal("10000.00"))
        self.assertEqual(rows[11].principal_due, Decimal("10000.00"))
        self.assertEqual(rows[11].interest_due, Decimal("125.00"))
        self.assertEqual(rows[11].total_due, Decimal("10125.00"))
        self.assertEqual(rows[11].closing_balance, Decimal("0.00"))

        self.assertEqual(sum((r.principal_due for r in rows), Decimal("0.00")), Decimal("120000.00"))
        self.assertEqual(sum((r.interest_due for r in rows), Decimal("0.00")), Decimal("9750.00"))

    def test_worked_example_long_term_reducing_balance_emi_120000_12m(self):
        rows = generate_repayment_schedule(
            principal=Decimal("120000.00"),
            loan_type=LoanType.LONG_TERM_UNSECURED,
            tenure_months=12,
            disbursement_date=date(2026, 1, 15),
            interest_method=InterestMethod.REDUCING_BALANCE_EMI,
        )
        self.assertEqual(len(rows), 12)
        # Month 1 interest is exact 120,000 * 1.25% = 1,500.00; exact EMI = 10,830.99766... -> 10,831.00
        self.assertEqual(rows[0].interest_due, Decimal("1500.00"))
        self.assertEqual(rows[0].total_due, Decimal("10831.00"))
        self.assertEqual(rows[0].principal_due, Decimal("9331.00"))
        # Interest strictly decreases every month as balance reduces
        for prev_r, next_r in zip(rows, rows[1:]):
            self.assertLess(next_r.interest_due, prev_r.interest_due)
        # Final closing balance is exact 0.00 and sum of principals equals 120,000.00
        self.assertEqual(rows[-1].closing_balance, Decimal("0.00"))
        self.assertEqual(sum((r.principal_due for r in rows), Decimal("0.00")), Decimal("120000.00"))


class CompoundedLatePenaltyWorkedExamplesTests(LoansBaseTestCase):
    """Worked examples proving exact 5% monthly compounded penalties: 10,000 -> 10,500 -> 11,025 -> 11,576.25."""

    def _create_active_short_term_30k(self) -> LoanApplication:
        # Backdated shares 100k on Jan 10 -> Short-Term 30,000 (3m @ 6% = 1,800 interest -> 10,600/mo)
        self._seed_borrower_shares(Decimal("100000.00"), date(2026, 1, 10))
        loan = create_loan_application(
            member=self.borrower,
            loan_type=LoanType.SHORT_TERM,
            requested_amount=Decimal("30000.00"),
            tenure_months=3,
            purpose="Stock restocking",
            created_by=self.roles[UserRole.MEMBER],
            application_date=date(2026, 6, 1),
        )
        self._approve_unanimously(loan)
        disburse_loan(
            loan=loan,
            disbursed_by=self.roles[UserRole.TREASURER],
            disbursement_date=date(2026, 6, 1),
        )
        return loan

    def test_worked_example_5_pct_compounded_3_months_exact(self):
        loan = self._create_active_short_term_30k()
        treasurer = self.roles[UserRole.TREASURER]

        # Pay Ksh 600.00 on Inst #1 (clears 600 interest -> leaves EXACT Ksh 10,000.00 overdue base!)
        record_loan_repayment(
            loan=loan,
            amount=Decimal("600.00"),
            recorded_by=treasurer,
            payment_date=date(2026, 6, 25),
        )
        inst1 = loan.installments.get(installment_number=1)
        self.assertEqual(inst1.due_date, date(2026, 7, 1))
        self.assertEqual(inst1.balance_remaining, Decimal("10000.00"))

        # On due date itself (2026-07-01): 0 penalties
        res0 = assess_late_loan_penalties(as_of_date=date(2026, 7, 1), loan=loan)
        self.assertEqual(res0["penalties_created"], 0)

        # Month 1 overdue (2026-07-05): 10,000.00 * 5% = 500.00 -> Balance 10,500.00
        res1 = assess_late_loan_penalties(as_of_date=date(2026, 7, 5), loan=loan)
        self.assertEqual(res1["penalties_created"], 1)
        self.assertEqual(res1["total_penalty_amount"], Decimal("500.00"))
        inst1.refresh_from_db()
        self.assertEqual(inst1.penalty_accrued, Decimal("500.00"))
        self.assertEqual(inst1.balance_remaining, Decimal("10500.00"))
        self.assertEqual(inst1.months_overdue, 1)

        # Re-run inside Month 1 (2026-07-25): strictly idempotent (0 new penalties)
        res1_dup = assess_late_loan_penalties(as_of_date=date(2026, 7, 25), loan=loan)
        self.assertEqual(res1_dup["penalties_created"], 0)

        # Month 2 overdue (2026-08-05): compounds on 10,500.00 * 5% = 525.00 -> Total penalty 1,025.00 -> Balance 11,025.00
        # (Note Inst #2 due 2026-08-01 also enters Month 1 overdue: 10,600 * 5% = 530.00)
        assess_late_loan_penalties(as_of_date=date(2026, 8, 5), loan=loan)
        inst1.refresh_from_db()
        self.assertEqual(inst1.penalty_accrued, Decimal("1025.00"))
        self.assertEqual(inst1.balance_remaining, Decimal("11025.00"))
        self.assertEqual(inst1.months_overdue, 2)

        # Month 3 overdue (2026-09-05): compounds on 11,025.00 * 5% = 551.25 -> Total penalty 1,576.25 -> Balance 11,576.25
        out = StringIO()
        call_command("assess_loan_penalties", as_of="2026-09-05", stdout=out)
        inst1.refresh_from_db()
        self.assertEqual(inst1.penalty_accrued, Decimal("1576.25"))
        self.assertEqual(inst1.balance_remaining, Decimal("11576.25"))
        self.assertEqual(inst1.months_overdue, 3)

    def test_catch_up_compounding_and_partial_payment_reduces_next_month_base(self):
        loan = self._create_active_short_term_30k()
        treasurer = self.roles[UserRole.TREASURER]
        record_loan_repayment(
            loan=loan, amount=Decimal("600.00"), recorded_by=treasurer, payment_date=date(2026, 6, 25)
        )
        # Month 1 overdue -> 500.00 penalty (balance 10,500.00)
        assess_late_loan_penalties(as_of_date=date(2026, 7, 10), loan=loan)

        # Pay 5,500.00 during Month 1: waterfall clears 500.00 penalty + 5,000.00 principal -> 5,000.00 remains
        rep = record_loan_repayment(
            loan=loan, amount=Decimal("5500.00"), recorded_by=treasurer, payment_date=date(2026, 7, 15)
        )
        self.assertEqual(rep.penalty_portion, Decimal("500.00"))
        self.assertEqual(rep.interest_portion, Decimal("0.00"))
        self.assertEqual(rep.principal_portion, Decimal("5000.00"))

        # Month 2 overdue compounds strictly on remaining 5,000.00 -> 5,000 * 5% = 250.00!
        assess_late_loan_penalties(as_of_date=date(2026, 8, 5), loan=loan)
        inst1 = loan.installments.get(installment_number=1)
        self.assertEqual(inst1.penalty_accrued, Decimal("750.00"))  # 500 paid + 250 new
        self.assertEqual(inst1.unpaid_penalty, Decimal("250.00"))
        self.assertEqual(inst1.balance_remaining, Decimal("5250.00"))


class TopUpLoanWorkedExamplesTests(LoansBaseTestCase):
    """Worked example verifying >=50% repaid rule, 36-month total cap, and automatic old-loan offset."""

    def test_worked_example_top_up_half_repaid_36_month_cap_and_offset(self):
        treasurer = self.roles[UserRole.TREASURER]
        # Backdated shares = Ksh 200,000 -> Unsecured cap = Ksh 300,000
        self._seed_borrower_shares(Decimal("200000.00"), date(2025, 1, 10))

        # Original Loan: 120,000 over 24 months (5,000 principal / month) disbursed 2025-06-01
        old_loan = create_loan_application(
            member=self.borrower,
            loan_type=LoanType.LONG_TERM_UNSECURED,
            requested_amount=Decimal("120000.00"),
            tenure_months=24,
            purpose="Agribusiness expansion",
            created_by=self.roles[UserRole.MEMBER],
            application_date=date(2025, 6, 1),
        )
        self._approve_unanimously(old_loan)
        disburse_loan(loan=old_loan, disbursed_by=treasurer, disbursement_date=date(2025, 6, 1))

        # Repay 11 installments (55,000 / 120,000 = 45.83% < 50%) -> Top-Up MUST FAIL
        for idx in range(1, 12):
            inst = old_loan.installments.get(installment_number=idx)
            record_loan_repayment(
                loan=old_loan,
                amount=inst.total_due,
                recorded_by=treasurer,
                payment_date=inst.due_date,
            )
        self.assertEqual(old_loan.principal_repaid, Decimal("55000.00"))
        self.assertEqual(old_loan.principal_repaid_percentage, Decimal("45.83"))
        with self.assertRaises(ValidationError):
            create_loan_application(
                member=self.borrower,
                loan_type=LoanType.LONG_TERM_UNSECURED,
                requested_amount=Decimal("180000.00"),
                tenure_months=24,
                purpose="Too early top-up",
                created_by=self.roles[UserRole.MEMBER],
                application_date=date(2026, 6, 1),
                previous_loan=old_loan,
            )

        # Repay 12th installment (60,000 / 120,000 = EXACT 50.00%, 12 months already paid!)
        inst12 = old_loan.installments.get(installment_number=12)
        record_loan_repayment(
            loan=old_loan,
            amount=inst12.total_due,
            recorded_by=treasurer,
            payment_date=inst12.due_date,
        )
        self.assertEqual(old_loan.principal_repaid_percentage, Decimal("50.00"))
        self.assertEqual(old_loan.paid_installments_count, 12)

        # Requesting 25 new months (12 + 25 = 37 > 36) MUST FAIL 36-month cap
        with self.assertRaises(ValidationError):
            create_loan_application(
                member=self.borrower,
                loan_type=LoanType.LONG_TERM_UNSECURED,
                requested_amount=Decimal("180000.00"),
                tenure_months=25,
                purpose="Exceeds 36-month cap",
                created_by=self.roles[UserRole.MEMBER],
                application_date=date(2026, 6, 2),
                previous_loan=old_loan,
            )

        # Requesting 24 new months (12 + 24 = 36 <= 36) of Ksh 180,000 SUCCEEDS!
        expected_offset = old_loan.total_outstanding
        top_up = create_loan_application(
            member=self.borrower,
            loan_type=LoanType.LONG_TERM_UNSECURED,
            requested_amount=Decimal("180000.00"),
            tenure_months=24,
            purpose="Approved Top-Up Loan",
            created_by=self.roles[UserRole.MEMBER],
            application_date=date(2026, 6, 2),
            previous_loan=old_loan,
        )
        self.assertTrue(top_up.is_top_up)
        self.assertEqual(top_up.prior_paid_months, 12)
        self.assertEqual(top_up.combined_tenure_months, 36)
        self.assertEqual(top_up.processing_fee_amount, Decimal("900.00"))  # 0.5% of 180k

        # Unanimous approval + Treasurer disbursement offsets old_loan cleanly
        self._approve_unanimously(top_up)
        disburse_loan(loan=top_up, disbursed_by=treasurer, disbursement_date=date(2026, 6, 5))

        old_loan.refresh_from_db()
        top_up.refresh_from_db()
        self.assertEqual(old_loan.status, LoanStatus.TOPPED_UP)
        self.assertEqual(old_loan.total_outstanding, Decimal("0.00"))
        self.assertTrue(
            old_loan.repayments.filter(source=RepaymentSource.TOP_UP_OFFSET).exists()
        )
        self.assertEqual(top_up.offset_amount, expected_offset)
        self.assertEqual(
            top_up.net_disbursed_amount,
            Decimal("180000.00") - Decimal("900.00") - expected_offset,
        )
        self.assertEqual(top_up.installments.count(), 24)


class CollateralVotingAndViewsRBACTests(LoansBaseTestCase):
    """Tests for secured collateral + lawyer's oath, unanimous voting, Treasurer RBAC & Loan Statement."""

    def test_secured_loan_requires_verified_collateral_and_treasurer_disbursement(self):
        self._seed_borrower_shares(Decimal("100000.00"), date(2026, 1, 10))

        # Apply for Secured Long-Term Loan of Ksh 250,000 (> 150k unsecured cap)
        loan = create_loan_application(
            member=self.borrower,
            loan_type=LoanType.LONG_TERM_SECURED,
            requested_amount=Decimal("250000.00"),
            tenure_months=20,
            purpose="Purchase dairy farm plot",
            created_by=self.roles[UserRole.MEMBER],
            application_date=date(2026, 6, 1),
        )
        self.assertEqual(loan.status, LoanStatus.VOTING)

        # Unanimous votes WITHOUT verified collateral yet -> remains VOTING (cannot be approved/disbursed)
        self._approve_unanimously(loan)
        self.assertEqual(loan.status, LoanStatus.VOTING)
        with self.assertRaises(ValidationError):
            disburse_loan(loan=loan, disbursed_by=self.roles[UserRole.TREASURER])

        # Upload Land Title Deed + Lawyer's Written Oath
        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                collateral = LoanCollateral.objects.create(
                    loan=loan,
                    collateral_type=CollateralType.LAND_TITLE_DEED,
                    document_number="TRANS-NZOIA/KITALE/441",
                    owner_name="Daniel Wamalwa",
                    estimated_value=Decimal("600000.00"),
                    advocate_name="Adv. Mary Chemutai",
                    oath_date=date(2026, 6, 2),
                    collateral_document=_dummy_pdf("title_deed.pdf"),
                    lawyers_oath_document=_dummy_pdf("lawyers_oath.pdf"),
                )
                # Secretary verifies collateral -> promotes loan to APPROVED since unanimous votes exist
                verify_collateral(
                    collateral=collateral,
                    verified_by=self.roles[UserRole.SECRETARY],
                    status=CollateralVerificationStatus.VERIFIED,
                    notes="Title deed & advocate affidavit verified.",
                )
                loan.refresh_from_db()
                self.assertEqual(loan.status, LoanStatus.APPROVED)

                # Non-Treasurer cannot disburse
                with self.assertRaises(PermissionDenied):
                    disburse_loan(loan=loan, disbursed_by=self.roles[UserRole.CHAIRPERSON])

                # Treasurer disburses cleanly
                disburse_loan(
                    loan=loan,
                    disbursed_by=self.roles[UserRole.TREASURER],
                    disbursement_date=date(2026, 6, 5),
                )
                loan.refresh_from_db()
                self.assertEqual(loan.status, LoanStatus.ACTIVE)
                self.assertEqual(loan.processing_fee_amount, Decimal("1250.00"))
                self.assertEqual(loan.net_disbursed_amount, Decimal("248750.00"))
                self.assertEqual(loan.installments.count(), 20)

    def test_full_repayment_closes_loan_and_member_statement_permissions(self):
        self._seed_borrower_shares(Decimal("100000.00"), date(2026, 1, 10))
        loan = create_loan_application(
            member=self.borrower,
            loan_type=LoanType.EMERGENCY,
            requested_amount=Decimal("50000.00"),
            tenure_months=1,
            purpose="Emergency medical bill",
            created_by=self.roles[UserRole.MEMBER],
            application_date=date(2026, 6, 1),
        )
        self._approve_unanimously(loan)
        disburse_loan(
            loan=loan,
            disbursed_by=self.roles[UserRole.TREASURER],
            disbursement_date=date(2026, 6, 1),
        )

        # Verify Member Loan Statement permissions & live balance (51,000.00)
        stmt_url = reverse("loans:member_statement", kwargs={"member_pk": self.borrower.pk})
        for allowed in (
            self.roles[UserRole.MEMBER],
            self.roles[UserRole.TREASURER],
            self.roles[UserRole.AUDITOR],
            self.roles[UserRole.CHAIRPERSON],
            self.roles[UserRole.SECRETARY],
            self.roles[UserRole.SYSTEM_ADMIN],
        ):
            self.client.force_login(allowed)
            resp = self.client.get(stmt_url)
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "51,000.00")
            self.assertContains(resp, loan.loan_number)

        # Other ordinary member & Chief Whip -> 403 Forbidden
        for denied in (self.other_member_user, self.roles[UserRole.CHIEF_WHIP]):
            self.client.force_login(denied)
            self.assertEqual(self.client.get(stmt_url).status_code, 403)

        # Dashboard & Member Statement show live 51,000.00 loan balance
        self.client.force_login(self.roles[UserRole.TREASURER])
        self.assertContains(self.client.get(reverse("dashboard")), "51,000.00")
        self.assertContains(
            self.client.get(reverse("members:statement", kwargs={"pk": self.borrower.pk})),
            "51,000.00",
        )

        # Repay exact 51,000.00 via HTTP POST -> closes loan cleanly
        repay_url = reverse("loans:repay", kwargs={"pk": loan.pk})
        self.client.force_login(self.roles[UserRole.CHAIRPERSON])
        self.assertEqual(self.client.get(repay_url).status_code, 403)

        self.client.force_login(self.roles[UserRole.TREASURER])
        post_resp = self.client.post(
            repay_url,
            {
                "payment_date": "2026-06-28",
                "amount": "51000.00",
                "payment_method": "MPESA",
                "payment_reference": "UD99LOAN1",
                "notes": "Full repayment",
            },
        )
        self.assertRedirects(post_resp, loan.get_absolute_url())
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.CLEARED)
        self.assertEqual(loan.total_outstanding, Decimal("0.00"))
        summary = get_member_loan_summary(self.borrower)
        self.assertEqual(summary["active_loans_count"], 0)
        self.assertEqual(summary["total_repaid"], Decimal("51000.00"))


class ApprovalWorkflowNotificationsAndLedgerTests(LoansBaseTestCase):
    """End-to-end tests for Draft->Submitted->Voting->Approved/Rejected->Disbursed->Active->Cleared/Defaulted, notifications & ledger."""

    def test_full_lifecycle_unsecured_borrower_exclusion_notifications_and_ledger_link(self):
        treasurer = self.roles[UserRole.TREASURER]
        self._seed_borrower_shares(Decimal("200000.00"), date(2026, 1, 10))
        shares_before = get_member_total_shares(self.borrower)
        self.assertEqual(shares_before, Decimal("200000.00"))

        mail.outbox.clear()
        Notification.objects.all().delete()

        # 1. Save as DRAFT (no vote notifications sent yet)
        loan = create_loan_application(
            member=self.borrower,
            loan_type=LoanType.LONG_TERM_UNSECURED,
            requested_amount=Decimal("240000.00"),
            tenure_months=12,
            purpose="Farm irrigation pump",
            created_by=self.roles[UserRole.MEMBER],
            application_date=date(2026, 6, 1),
            save_as_draft=True,
        )
        self.assertEqual(loan.status, LoanStatus.DRAFT)
        self.assertEqual(Notification.objects.count(), 0)

        # 2. Submit without opening voting -> SUBMITTED
        submit_loan_application(
            loan=loan, submitted_by=self.roles[UserRole.MEMBER], open_voting=False
        )
        self.assertEqual(loan.status, LoanStatus.SUBMITTED)
        self.assertIsNotNone(loan.submitted_at)
        self.assertEqual(Notification.objects.count(), 0)

        # 3. Open VOTING -> notifies eligible voters ONLY (borrower excluded for unsecured!)
        open_loan_voting(loan=loan, opened_by=self.roles[UserRole.SECRETARY])
        self.assertEqual(loan.status, LoanStatus.VOTING)
        self.assertIsNotNone(loan.voting_opened_at)

        vote_notifs = Notification.objects.filter(category=NotificationCategory.LOAN_VOTE)
        notified_user_ids = set(vote_notifs.values_list("recipient_id", flat=True))
        self.assertEqual(
            notified_user_ids,
            {self.voter_one.user_id, self.voter_two.user_id},
        )
        self.assertNotIn(self.borrower.user_id, notified_user_ids)
        self.assertEqual(len(mail.outbox), 2)

        # 4. Borrower CANNOT vote on unsecured loan
        with self.assertRaises(PermissionDenied):
            cast_loan_approval_vote(
                loan=loan,
                voter=self.borrower,
                decision=VoteDecision.APPROVED,
                comment="Trying to self-approve",
            )

        # 5. All eligible non-borrower voters approve with comments & timestamps -> APPROVED
        v1 = cast_loan_approval_vote(
            loan=loan,
            voter=self.voter_one,
            decision=VoteDecision.APPROVED,
            comment="Shares verified.",
        )
        self.assertIsNotNone(v1.voted_at)
        self.assertEqual(v1.comment, "Shares verified.")
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.VOTING)  # 1/2 still voting

        cast_loan_approval_vote(
            loan=loan,
            voter=self.voter_two,
            decision=VoteDecision.APPROVED,
            comment="Concur with application.",
        )
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.APPROVED)
        self.assertIsNotNone(loan.approved_at)

        # Borrower & Treasurer notified on approval
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.borrower.user,
                category=NotificationCategory.LOAN_STATUS,
                title__icontains="Approved",
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=treasurer,
                category=NotificationCategory.LOAN_STATUS,
                title__icontains="Ready for Disbursement",
            ).exists()
        )

        # 6. Treasurer disburses -> DISBURSED (paused before activation) & linked to MemberLedgerEntry
        disburse_loan(
            loan=loan,
            disbursed_by=treasurer,
            disbursement_date=date(2026, 6, 5),
            payment_reference="IM-EFT-9001",
            activate_immediately=False,
        )
        self.assertEqual(loan.status, LoanStatus.DISBURSED)
        self.assertIsNotNone(loan.disbursement_ledger_entry)
        self.assertEqual(
            loan.disbursement_ledger_entry.entry_type, LedgerEntryType.LOAN_DISBURSEMENT
        )
        self.assertEqual(loan.disbursement_ledger_entry.amount, Decimal("238800.00"))  # 240k - 1,200 fee
        self.assertIsNotNone(loan.processing_fee_ledger_entry)
        self.assertEqual(
            loan.processing_fee_ledger_entry.entry_type, LedgerEntryType.LOAN_PROCESSING_FEE
        )
        self.assertEqual(loan.processing_fee_ledger_entry.amount, Decimal("1200.00"))
        # CRITICAL: Loan disbursement & fee MUST NOT inflate member share capital!
        self.assertEqual(get_member_total_shares(self.borrower), shares_before)

        # 7. Activate -> ACTIVE
        activate_loan(loan=loan, activated_by=treasurer)
        self.assertEqual(loan.status, LoanStatus.ACTIVE)
        self.assertIsNotNone(loan.activated_at)

        # 8. Repay in full -> linked repayment ledger entry & status CLEARED
        payoff = loan.total_outstanding
        repayment = record_loan_repayment(
            loan=loan,
            amount=payoff,
            recorded_by=treasurer,
            payment_date=date(2026, 7, 1),
        )
        self.assertIsNotNone(repayment.ledger_entry)
        self.assertEqual(repayment.ledger_entry.entry_type, LedgerEntryType.LOAN_REPAYMENT)
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.CLEARED)
        self.assertEqual(get_member_total_shares(self.borrower), shares_before)

        # 9. Verify exact ordered status transition audit trail
        transitions = list(loan.status_history.values_list("to_status", flat=True))
        self.assertEqual(
            transitions,
            [
                LoanStatus.DRAFT,
                LoanStatus.SUBMITTED,
                LoanStatus.VOTING,
                LoanStatus.APPROVED,
                LoanStatus.DISBURSED,
                LoanStatus.ACTIVE,
                LoanStatus.CLEARED,
            ],
        )

    def test_non_unsecured_loan_requires_all_members_and_rejection_requires_comment(self):
        self._seed_borrower_shares(Decimal("100000.00"), date(2026, 1, 10))
        Notification.objects.all().delete()

        # Short-Term loan: ALL 3 active members (including borrower) must vote
        loan = create_loan_application(
            member=self.borrower,
            loan_type=LoanType.SHORT_TERM,
            requested_amount=Decimal("60000.00"),
            tenure_months=3,
            purpose="Fertilizer purchase",
            created_by=self.roles[UserRole.MEMBER],
            application_date=date(2026, 6, 1),
        )
        self.assertEqual(loan.status, LoanStatus.VOTING)
        notified_ids = set(
            Notification.objects.filter(category=NotificationCategory.LOAN_VOTE).values_list(
                "recipient_id", flat=True
            )
        )
        self.assertEqual(
            notified_ids,
            {self.borrower.user_id, self.voter_one.user_id, self.voter_two.user_id},
        )

        # 2 of 3 approve -> still VOTING
        cast_loan_approval_vote(
            loan=loan, voter=self.voter_one, decision=VoteDecision.APPROVED, comment="OK"
        )
        cast_loan_approval_vote(
            loan=loan, voter=self.voter_two, decision=VoteDecision.APPROVED, comment="OK"
        )
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.VOTING)

        # 3rd member (borrower) approves -> 3/3 APPROVED
        cast_loan_approval_vote(
            loan=loan, voter=self.borrower, decision=VoteDecision.APPROVED, comment="Confirmed"
        )
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.APPROVED)

        # Test Rejection: empty comment rejected, valid comment transitions VOTING -> REJECTED
        loan2 = create_loan_application(
            member=self.borrower,
            loan_type=LoanType.EMERGENCY,
            requested_amount=Decimal("30000.00"),
            tenure_months=1,
            purpose="Urgent travel",
            created_by=self.roles[UserRole.MEMBER],
            application_date=date(2026, 6, 2),
        )
        with self.assertRaises(ValidationError):
            cast_loan_approval_vote(
                loan=loan2, voter=self.voter_one, decision=VoteDecision.REJECTED, comment=""
            )

        cast_loan_approval_vote(
            loan=loan2,
            voter=self.voter_one,
            decision=VoteDecision.REJECTED,
            comment="Borrower already has pending short-term loan.",
        )
        loan2.refresh_from_db()
        self.assertEqual(loan2.status, LoanStatus.REJECTED)
        self.assertIsNotNone(loan2.rejected_at)

    def test_overdue_past_6_months_automatically_transitions_to_defaulted_and_recovers(self):
        treasurer = self.roles[UserRole.TREASURER]
        self._seed_borrower_shares(Decimal("100000.00"), date(2025, 1, 10))

        loan = create_loan_application(
            member=self.borrower,
            loan_type=LoanType.EMERGENCY,
            requested_amount=Decimal("20000.00"),
            tenure_months=1,
            purpose="Short-term bridge",
            created_by=self.roles[UserRole.MEMBER],
            application_date=date(2025, 6, 1),
        )
        self._approve_unanimously(loan)
        disburse_loan(loan=loan, disbursed_by=treasurer, disbursement_date=date(2025, 6, 1))
        self.assertEqual(loan.status, LoanStatus.ACTIVE)

        # Due 2025-07-01 -> On 2026-01-15 (>6 months overdue: 7th overdue month) -> DEFAULTED
        res = assess_late_loan_penalties(as_of_date=date(2026, 1, 15), loan=loan)
        self.assertEqual(res["loans_marked_defaulted"], 1)
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.DEFAULTED)
        self.assertIsNotNone(loan.defaulted_at)

        # Paying off the defaulted loan moves DEFAULTED -> CLEARED cleanly
        record_loan_repayment(
            loan=loan,
            amount=loan.total_outstanding,
            recorded_by=treasurer,
            payment_date=date(2026, 1, 20),
        )
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.CLEARED)

    def test_http_draft_submit_and_notification_inbox_workflow(self):
        self._seed_borrower_shares(Decimal("150000.00"), date(2026, 1, 10))
        self.client.force_login(self.roles[UserRole.MEMBER])

        # Save draft via HTTP POST
        resp = self.client.post(
            reverse("loans:apply"),
            {
                "member": self.borrower.pk,
                "loan_type": LoanType.LONG_TERM_UNSECURED,
                "requested_amount": "120000.00",
                "tenure_months": 12,
                "application_date": "2026-06-10",
                "purpose": "Greenhouse drip kit",
                "action": "draft",
            },
        )
        loan = LoanApplication.objects.get(purpose="Greenhouse drip kit")
        self.assertRedirects(resp, loan.get_absolute_url())
        self.assertEqual(loan.status, LoanStatus.DRAFT)

        # Submit draft -> opens VOTING & notifies voter_one
        sub_resp = self.client.post(reverse("loans:submit", kwargs={"pk": loan.pk}))
        self.assertRedirects(sub_resp, loan.get_absolute_url())
        loan.refresh_from_db()
        self.assertEqual(loan.status, LoanStatus.VOTING)

        # Voter checks notification inbox and marks read
        self.client.force_login(self.voter_one.user)
        inbox_resp = self.client.get(reverse("core:notification_list"))
        self.assertEqual(inbox_resp.status_code, 200)
        self.assertContains(inbox_resp, loan.loan_number)

        notif = Notification.objects.get(
            recipient=self.voter_one.user, category=NotificationCategory.LOAN_VOTE
        )
        read_resp = self.client.post(
            reverse("core:notification_mark_read", kwargs={"pk": notif.pk}),
            {"follow": "1"},
        )
        self.assertRedirects(read_resp, loan.get_absolute_url())
        notif.refresh_from_db()
        self.assertTrue(notif.is_read)
