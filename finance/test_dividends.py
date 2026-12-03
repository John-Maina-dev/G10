"""
Comprehensive worked unit and integration tests for the G-10 Annual Dividend Engine:
- Pool calculation = realized loan interest + realized penalties (loan late penalties +
  monthly share default penalties + constitutional fines collected) for the financial year
- Member share weight strictly based on THAT year's share contributions (excluding prior years)
- Automatic deduction of >6-month loan arrears from member shares at the AGM
- Automatic pre-payout offset of remaining loan arrears and share/penalty arrears from dividend
  (including overflow when cumulative shares are smaller than >6-month loan arrears)
- Draft Schedule -> AGM Approval (Chair/Secretary) -> Treasurer-only Payout Record & RBAC
- Live Member Statement integration & privacy scoping
"""

from datetime import date
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import User, UserRole
from contributions.models import (
    LedgerEntryType,
    MemberLedgerEntry,
    MonthlyShareContribution,
    PaymentMethod,
)
from contributions.services import (
    ensure_monthly_obligations,
    get_member_total_shares,
    process_month_end_defaults,
    record_contribution_payment,
)
from core.services import invalidate_constitution_cache
from finance.dividends import (
    approve_dividend_schedule,
    cancel_dividend_cycle,
    compute_annual_dividend_pool,
    execute_dividend_payout,
    generate_annual_dividend_schedule,
)
from finance.models import (
    AGMArrearsFlag,
    AGMArrearsFlagStatus,
    DividendAllocation,
    DividendCycleStatus,
    DividendOffsetRecord,
    DividendOffsetType,
    FineType,
)
from finance.services import collect_fine_payment, raise_fine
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
from members.models import Member, MemberStatus, MembershipType


class AnnualDividendEngineTests(TestCase):
    """End-to-end worked tests for G-10 Annual Dividends, Arrears Offsets & AGM Share Deductions."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "G10DivPass2026!"

        cls.chairperson = User.objects.create_user(
            email="chair.div@g10.test",
            phone_number="+254730100001",
            password=cls.password,
            first_name="Grace",
            last_name="Chair",
            role=UserRole.CHAIRPERSON,
            account_status="ACTIVE",
        )
        cls.secretary = User.objects.create_user(
            email="sec.div@g10.test",
            phone_number="+254730100002",
            password=cls.password,
            first_name="Samuel",
            last_name="Secretary",
            role=UserRole.SECRETARY,
            account_status="ACTIVE",
        )
        cls.treasurer = User.objects.create_user(
            email="treas.div@g10.test",
            phone_number="+254730100003",
            password=cls.password,
            first_name="Beatrice",
            last_name="Treasurer",
            role=UserRole.TREASURER,
            account_status="ACTIVE",
        )
        cls.chief_whip = User.objects.create_user(
            email="whip.div@g10.test",
            phone_number="+254730100004",
            password=cls.password,
            first_name="David",
            last_name="Whip",
            role=UserRole.CHIEF_WHIP,
            account_status="ACTIVE",
        )
        cls.auditor = User.objects.create_user(
            email="aud.div@g10.test",
            phone_number="+254730100005",
            password=cls.password,
            first_name="Ruth",
            last_name="Auditor",
            role=UserRole.AUDITOR,
            account_status="ACTIVE",
        )
        cls.member1_user = User.objects.create_user(
            email="mem1.div@g10.test",
            phone_number="+254730100006",
            password=cls.password,
            first_name="Alice",
            last_name="Goodstanding",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )
        cls.member2_user = User.objects.create_user(
            email="mem2.div@g10.test",
            phone_number="+254730100007",
            password=cls.password,
            first_name="Brian",
            last_name="Arrears",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )
        cls.member3_user = User.objects.create_user(
            email="mem3.div@g10.test",
            phone_number="+254730100008",
            password=cls.password,
            first_name="Charles",
            last_name="Longdefault",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )

        cls.member1 = Member.objects.create(
            user=cls.member1_user,
            full_name="Alice Goodstanding",
            id_number="32000001",
            phone="+254730100006",
            email="mem1.div@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.member2 = Member.objects.create(
            user=cls.member2_user,
            full_name="Brian Arrears",
            id_number="32000002",
            phone="+254730100007",
            email="mem2.div@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.member3 = Member.objects.create(
            user=cls.member3_user,
            full_name="Charles Longdefault",
            id_number="32000003",
            phone="+254730100008",
            email="mem3.div@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )

    def setUp(self):
        invalidate_constitution_cache()

    def tearDown(self):
        invalidate_constitution_cache()

    def _create_loan_with_installment(
        self,
        *,
        loan_number: str,
        member: Member,
        principal: Decimal,
        interest: Decimal,
        due_date: date,
        months_overdue: int = 0,
        status: str = LoanStatus.ACTIVE,
        disbursed_date: date = date(2025, 12, 1),
    ) -> LoanApplication:
        loan = LoanApplication.objects.create(
            loan_number=loan_number,
            member=member,
            loan_type=LoanType.SHORT_TERM,
            interest_method=InterestMethod.FLAT,
            requested_amount=principal,
            approved_amount=principal,
            interest_rate_pct=Decimal("6.00"),
            tenure_months=3,
            status=status,
            disbursed_date=disbursed_date,
        )
        LoanInstallment.objects.create(
            loan=loan,
            installment_number=1,
            due_date=due_date,
            opening_balance=principal,
            principal_due=principal,
            interest_due=interest,
            closing_balance=Decimal("0.00"),
            months_overdue=months_overdue,
            status=LoanInstallmentStatus.OVERDUE if months_overdue > 0 else LoanInstallmentStatus.PENDING,
        )
        return loan

    def _seed_loan_interest_and_penalty_repayment(
        self,
        *,
        receipt_number: str,
        loan: LoanApplication,
        payment_date: date,
        interest_portion: Decimal,
        penalty_portion: Decimal = Decimal("0.00"),
        principal_portion: Decimal = Decimal("1000.00"),
    ) -> LoanRepayment:
        return LoanRepayment.objects.create(
            receipt_number=receipt_number,
            loan=loan,
            payment_date=payment_date,
            total_amount=principal_portion + interest_portion + penalty_portion,
            principal_portion=principal_portion,
            interest_portion=interest_portion,
            penalty_portion=penalty_portion,
            payment_method=PaymentMethod.BANK_DEPOSIT,
            recorded_by=self.treasurer,
        )

    def test_dividend_pool_aggregates_loan_interest_and_all_penalty_sources_for_year(self):
        # 1. Loan interest (12,000) + loan late penalties (3,000) collected in 2026
        loan = self._create_loan_with_installment(
            loan_number="G10-LN-2026-0001",
            member=self.member1,
            principal=Decimal("100000.00"),
            interest=Decimal("12000.00"),
            due_date=date(2026, 6, 30),
            status=LoanStatus.CLEARED,
        )
        self._seed_loan_interest_and_penalty_repayment(
            receipt_number="G10-LRCT-2026-0001",
            loan=loan,
            payment_date=date(2026, 6, 20),
            interest_portion=Decimal("12000.00"),
            penalty_portion=Decimal("3000.00"),
            principal_portion=Decimal("100000.00"),
        )
        # Prior-year 2025 repayment MUST be excluded from FY 2026 pool
        self._seed_loan_interest_and_penalty_repayment(
            receipt_number="G10-LRCT-2025-9999",
            loan=loan,
            payment_date=date(2025, 11, 15),
            interest_portion=Decimal("9999.00"),
            penalty_portion=Decimal("1111.00"),
        )

        # 2. Monthly share default penalty (2,000) assessed & paid in 2026
        ensure_monthly_obligations(2026, 1, member=self.member2)
        process_month_end_defaults(as_of_date=date(2026, 2, 5))
        record_contribution_payment(
            member=self.member2,
            recorded_by=self.treasurer,
            payment_date=date(2026, 2, 10),
            period_year=2026,
            period_month=1,
            penalty_amount=Decimal("2000.00"),
        )

        # 3. Constitutional fines paid in 2026: 5,000 + 500 = 5,500
        f_drunk = raise_fine(
            member=self.member2,
            fine_type=FineType.DRUNK_AND_DISORDERLY,
            raised_by=self.chief_whip,
            incident_date=date(2026, 3, 1),
        )
        collect_fine_payment(
            fine=f_drunk,
            amount=Decimal("5000.00"),
            collected_by=self.treasurer,
            payment_date=date(2026, 3, 5),
        )
        f_late = raise_fine(
            member=self.member1,
            fine_type=FineType.LATENESS,
            raised_by=self.chief_whip,
            incident_date=date(2026, 4, 5),
        )
        collect_fine_payment(
            fine=f_late,
            amount=Decimal("500.00"),
            collected_by=self.treasurer,
            payment_date=date(2026, 4, 6),
        )
        # Unpaid 2026 fine (2,000) MUST NOT enter realized cash dividend pool
        raise_fine(
            member=self.member3,
            fine_type=FineType.ABSENT_WITHOUT_APOLOGY,
            raised_by=self.chief_whip,
            incident_date=date(2026, 5, 3),
        )

        pool = compute_annual_dividend_pool(2026, as_of_date=date(2026, 11, 22))
        self.assertEqual(pool["loan_interest_pool"], Decimal("12000.00"))
        self.assertEqual(pool["loan_penalties_pool"], Decimal("3000.00"))
        self.assertEqual(pool["share_default_penalties_pool"], Decimal("2000.00"))
        self.assertEqual(pool["fines_pool"], Decimal("5500.00"))
        self.assertEqual(pool["total_penalties_pool"], Decimal("10500.00"))
        self.assertEqual(pool["total_dividend_pool"], Decimal("22500.00"))

    def test_dividend_weighted_strictly_by_that_years_share_contributions(self):
        # Member 1 paid 100,000 in 2025 (prior year -> ignored for 2026 weight!) and 30,000 in 2026 (25%)
        record_contribution_payment(
            member=self.member1,
            recorded_by=self.treasurer,
            payment_date=date(2025, 6, 10),
            entry_share_amount=Decimal("100000.00"),
        )
        record_contribution_payment(
            member=self.member1,
            recorded_by=self.treasurer,
            payment_date=date(2026, 1, 20),
            period_year=2026,
            period_month=1,
            monthly_share_amount=Decimal("15000.00"),
        )
        record_contribution_payment(
            member=self.member1,
            recorded_by=self.treasurer,
            payment_date=date(2026, 2, 20),
            period_year=2026,
            period_month=2,
            monthly_share_amount=Decimal("15000.00"),
        )

        # Member 2 paid 0 in 2025 and 90,000 in 2026 (75%)
        for m_idx in range(1, 7):
            record_contribution_payment(
                member=self.member2,
                recorded_by=self.treasurer,
                payment_date=date(2026, m_idx, 15),
                period_year=2026,
                period_month=m_idx,
                monthly_share_amount=Decimal("15000.00"),
            )

        # Seed FY 2026 pool of exactly Ksh 10,000.00 (loan interest)
        loan = self._create_loan_with_installment(
            loan_number="G10-LN-2026-WGT",
            member=self.member1,
            principal=Decimal("50000.00"),
            interest=Decimal("10000.00"),
            due_date=date(2026, 5, 1),
            status=LoanStatus.CLEARED,
        )
        self._seed_loan_interest_and_penalty_repayment(
            receipt_number="G10-LRCT-2026-WGT",
            loan=loan,
            payment_date=date(2026, 5, 1),
            interest_portion=Decimal("10000.00"),
        )

        cycle = generate_annual_dividend_schedule(
            financial_year=2026,
            generated_by=self.treasurer,
            as_of_date=date(2026, 11, 22),
        )
        self.assertEqual(cycle.total_year_share_contributions, Decimal("120000.00"))
        self.assertEqual(cycle.total_dividend_pool, Decimal("10000.00"))

        alloc1 = DividendAllocation.objects.get(cycle=cycle, member=self.member1)
        alloc2 = DividendAllocation.objects.get(cycle=cycle, member=self.member2)
        self.assertEqual(alloc1.year_share_contributions, Decimal("30000.00"))
        self.assertEqual(alloc1.contribution_weight_pct, Decimal("25.0000"))
        self.assertEqual(alloc1.gross_dividend, Decimal("2500.00"))

        self.assertEqual(alloc2.year_share_contributions, Decimal("90000.00"))
        self.assertEqual(alloc2.contribution_weight_pct, Decimal("75.0000"))
        self.assertEqual(alloc2.gross_dividend, Decimal("7500.00"))

    def test_worked_agm_over6m_share_deduction_loan_and_share_arrears_offsets_and_payout(self):
        """
        Worked AGM Scenario (FY 2026 Pool = Ksh 60,000.00; 3 equal 2026 contributors -> Ksh 20,000.00 each):
        - Member 1: clean standing -> Net Payout = Ksh 20,000.00
        - Member 2: 2m overdue loan (Ksh 8,000) + defaulted share month (15k + 2k penalty = 17k)
          -> AGM >6m ded = 0.00, Loan Offset = 8,000.00, Share Arrears Offset = 12,000.00, Net Payout = 0.00
        - Member 3: 8m overdue loan (Ksh 50,000 > 6 months) & Ksh 160,000 cumulative shares
          -> AGM >6m Share Deduction = 50,000.00 (shares 160k -> 110k), Loan Offset = 0.00, Net Payout = 20,000.00
        """
        # Seed Ksh 100,000 prior-year entry share + Ksh 60,000 (4 months x 15k) in 2026 for all 3 members
        for m in (self.member1, self.member2, self.member3):
            record_contribution_payment(
                member=m,
                recorded_by=self.treasurer,
                payment_date=date(2025, 5, 1),
                entry_share_amount=Decimal("100000.00"),
            )
            for mo in (1, 2, 3, 4):
                record_contribution_payment(
                    member=m,
                    recorded_by=self.treasurer,
                    payment_date=date(2026, mo, 15),
                    period_year=2026,
                    period_month=mo,
                    monthly_share_amount=Decimal("15000.00"),
                )

        # Seed FY 2026 dividend pool = Ksh 60,000.00 (50k loan interest + 10k loan penalties)
        pool_loan = self._create_loan_with_installment(
            loan_number="G10-LN-2026-POOL",
            member=self.member1,
            principal=Decimal("200000.00"),
            interest=Decimal("50000.00"),
            due_date=date(2026, 6, 1),
            status=LoanStatus.CLEARED,
        )
        self._seed_loan_interest_and_penalty_repayment(
            receipt_number="G10-LRCT-2026-POOL",
            loan=pool_loan,
            payment_date=date(2026, 6, 1),
            interest_portion=Decimal("50000.00"),
            penalty_portion=Decimal("10000.00"),
            principal_portion=Decimal("200000.00"),
        )

        # Member 2 arrears: 2-month overdue loan (Ksh 8,000) + defaulted May 2026 share (15k + 2k penalty = 17k)
        loan_m2 = self._create_loan_with_installment(
            loan_number="G10-LN-2026-M2",
            member=self.member2,
            principal=Decimal("7500.00"),
            interest=Decimal("500.00"),
            due_date=date(2026, 9, 15),
            months_overdue=2,
            status=LoanStatus.ACTIVE,
            disbursed_date=date(2026, 8, 15),
        )
        ensure_monthly_obligations(2026, 5, member=self.member2)
        process_month_end_defaults(as_of_date=date(2026, 6, 5))

        # Member 3 arrears: 8-month overdue loan (Ksh 50,000 -> exceeds 6 months -> AGM share deduction!)
        loan_m3 = self._create_loan_with_installment(
            loan_number="G10-LN-2025-M3",
            member=self.member3,
            principal=Decimal("45000.00"),
            interest=Decimal("5000.00"),
            due_date=date(2026, 2, 15),
            months_overdue=8,
            status=LoanStatus.DEFAULTED,
            disbursed_date=date(2025, 11, 15),
        )

        agm_date = date(2026, 11, 22)

        # 1. Generate Draft Schedule -> previews deductions/offsets WITHOUT mutating shares or loans!
        cycle = generate_annual_dividend_schedule(
            financial_year=2026,
            generated_by=self.treasurer,
            as_of_date=agm_date,
        )
        self.assertEqual(cycle.status, DividendCycleStatus.DRAFT)
        self.assertEqual(cycle.total_dividend_pool, Decimal("60000.00"))
        self.assertEqual(cycle.total_gross_dividends, Decimal("60000.00"))
        # Member 3's shares MUST still be untouched while cycle is DRAFT!
        self.assertEqual(get_member_total_shares(self.member3, as_of_date=agm_date), Decimal("160000.00"))

        draft_a3 = DividendAllocation.objects.get(cycle=cycle, member=self.member3)
        self.assertEqual(draft_a3.agm_over6m_share_deduction, Decimal("50000.00"))
        self.assertEqual(draft_a3.loan_arrears_offset, Decimal("0.00"))
        self.assertEqual(draft_a3.net_payout_amount, Decimal("20000.00"))

        # 2. Approve Schedule at AGM (Chairperson)
        approve_dividend_schedule(
            cycle=cycle,
            approved_by=self.chairperson,
            agm_meeting_reference="G-10 Annual General Meeting — 22 Nov 2026",
            approval_notes="Unanimously approved by members.",
        )
        self.assertEqual(cycle.status, DividendCycleStatus.APPROVED)

        # 3. Execute Payout & Arrears Offsets (Treasurer)
        execute_dividend_payout(
            cycle=cycle,
            paid_by=self.treasurer,
            payout_date=agm_date,
            payout_method=PaymentMethod.EFT,
            payout_reference="IM-DIV-2026-BATCH",
        )
        self.assertEqual(cycle.status, DividendCycleStatus.PAID)
        self.assertEqual(cycle.total_agm_share_deductions, Decimal("50000.00"))
        self.assertEqual(cycle.total_loan_arrears_offset, Decimal("8000.00"))
        self.assertEqual(cycle.total_share_arrears_offset, Decimal("12000.00"))
        self.assertEqual(cycle.total_net_payout, Decimal("40000.00"))

        # Verify Member 1 (clean)
        a1 = DividendAllocation.objects.get(cycle=cycle, member=self.member1)
        self.assertTrue(a1.is_paid)
        self.assertTrue(a1.payout_receipt_number.startswith("G10-DIVP-2026-"))
        self.assertEqual(a1.net_payout_amount, Decimal("20000.00"))
        self.assertEqual(a1.payout_ledger_entry.entry_type, LedgerEntryType.DIVIDEND_PAYOUT)
        self.assertEqual(get_member_total_shares(self.member1, as_of_date=agm_date), Decimal("160000.00"))

        # Verify Member 2 (2m loan offset 8k + share arrears offset 12k -> net 0)
        a2 = DividendAllocation.objects.get(cycle=cycle, member=self.member2)
        self.assertEqual(a2.agm_over6m_share_deduction, Decimal("0.00"))
        self.assertEqual(a2.loan_arrears_offset, Decimal("8000.00"))
        self.assertEqual(a2.share_arrears_offset, Decimal("12000.00"))
        self.assertEqual(a2.net_payout_amount, Decimal("0.00"))
        self.assertIsNone(a2.payout_ledger_entry)

        loan_m2.refresh_from_db()
        self.assertEqual(loan_m2.status, LoanStatus.CLEARED)
        self.assertEqual(loan_m2.total_outstanding, Decimal("0.00"))
        self.assertTrue(
            LoanRepayment.objects.filter(
                loan=loan_m2, source=RepaymentSource.DIVIDEND_OFFSET, total_amount=Decimal("8000.00")
            ).exists()
        )
        obs_m2 = MonthlyShareContribution.objects.get(member=self.member2, year=2026, month=5)
        self.assertEqual(obs_m2.penalty_arrears, Decimal("0.00"))
        self.assertEqual(obs_m2.amount_paid, Decimal("10000.00"))
        self.assertEqual(obs_m2.share_arrears, Decimal("5000.00"))

        # Verify Member 3 (8m loan 50k deducted from shares 160k -> 110k; net dividend 20k!)
        a3 = DividendAllocation.objects.get(cycle=cycle, member=self.member3)
        self.assertEqual(a3.agm_over6m_share_deduction, Decimal("50000.00"))
        self.assertEqual(a3.loan_arrears_offset, Decimal("0.00"))
        self.assertEqual(a3.net_payout_amount, Decimal("20000.00"))
        self.assertEqual(get_member_total_shares(self.member3, as_of_date=agm_date), Decimal("110000.00"))

        loan_m3.refresh_from_db()
        self.assertEqual(loan_m3.status, LoanStatus.CLEARED)
        self.assertTrue(
            AGMArrearsFlag.objects.filter(
                loan=loan_m3, status=AGMArrearsFlagStatus.DEDUCTED_AT_AGM, deducted_amount=Decimal("50000.00")
            ).exists()
        )
        self.assertTrue(
            DividendOffsetRecord.objects.filter(
                allocation=a3,
                offset_type=DividendOffsetType.AGM_OVER6M_SHARE_DEDUCTION,
                amount=Decimal("50000.00"),
            ).exists()
        )

        # Verify live Member Statement reflects Member 1's net payout & Member 2's offsets
        self.client.force_login(self.treasurer)
        stmt1 = self.client.get(reverse("members:statement", kwargs={"pk": self.member1.pk}))
        self.assertEqual(stmt1.status_code, 200)
        self.assertEqual(stmt1.context["dividends_summary"]["total_net_payout"], Decimal("20000.00"))
        self.assertContains(stmt1, "20,000.00")

        stmt2 = self.client.get(reverse("members:statement", kwargs={"pk": self.member2.pk}))
        self.assertEqual(stmt2.status_code, 200)
        self.assertEqual(stmt2.context["dividends_summary"]["total_offsets"], Decimal("20000.00"))
        self.assertEqual(stmt2.context["dividends_summary"]["total_net_payout"], Decimal("0.00"))

    def test_partial_agm_share_deduction_overflows_remaining_over6m_arrears_to_dividend_offset(self):
        """
        Member 3 has only Ksh 30,000 cumulative shares, a 9-month overdue loan of Ksh 42,000,
        and Ksh 18,000 gross dividend:
        - AGM >6m share deduction takes Ksh 30,000 (shares -> 0.00), leaving Ksh 12,000 loan arrears
        - Dividend loan offset takes Ksh 12,000 from Ksh 18,000 gross dividend -> Net payout = Ksh 6,000!
        """
        for mo in (1, 2):
            record_contribution_payment(
                member=self.member3,
                recorded_by=self.treasurer,
                payment_date=date(2026, mo, 15),
                period_year=2026,
                period_month=mo,
                monthly_share_amount=Decimal("15000.00"),
            )
        self.assertEqual(get_member_total_shares(self.member3), Decimal("30000.00"))

        pool_loan = self._create_loan_with_installment(
            loan_number="G10-LN-2026-OVF-P",
            member=self.member1,
            principal=Decimal("100000.00"),
            interest=Decimal("18000.00"),
            due_date=date(2026, 6, 1),
            status=LoanStatus.CLEARED,
        )
        self._seed_loan_interest_and_penalty_repayment(
            receipt_number="G10-LRCT-2026-OVF",
            loan=pool_loan,
            payment_date=date(2026, 6, 1),
            interest_portion=Decimal("18000.00"),
        )

        # 9-month overdue loan of Ksh 42,000 (due 2026-01-15, AGM 2026-11-22 -> 10m overdue!)
        overdue_loan = self._create_loan_with_installment(
            loan_number="G10-LN-2025-OVF",
            member=self.member3,
            principal=Decimal("38000.00"),
            interest=Decimal("4000.00"),
            due_date=date(2026, 1, 15),
            months_overdue=0,  # verify calendar-month fallback catches >6m even before penalty batch!
            status=LoanStatus.ACTIVE,
            disbursed_date=date(2025, 10, 15),
        )

        agm_date = date(2026, 11, 22)
        cycle = generate_annual_dividend_schedule(
            financial_year=2026,
            generated_by=self.treasurer,
            as_of_date=agm_date,
        )
        approve_dividend_schedule(
            cycle=cycle,
            approved_by=self.secretary,
            agm_meeting_reference="AGM Nov 2026",
        )
        execute_dividend_payout(
            cycle=cycle,
            paid_by=self.treasurer,
            payout_date=agm_date,
        )

        alloc = DividendAllocation.objects.get(cycle=cycle, member=self.member3)
        self.assertEqual(alloc.gross_dividend, Decimal("18000.00"))
        self.assertEqual(alloc.agm_over6m_share_deduction, Decimal("30000.00"))
        self.assertEqual(alloc.loan_arrears_offset, Decimal("12000.00"))
        self.assertEqual(alloc.net_payout_amount, Decimal("6000.00"))
        self.assertEqual(get_member_total_shares(self.member3, as_of_date=agm_date), Decimal("0.00"))

        overdue_loan.refresh_from_db()
        self.assertEqual(overdue_loan.status, LoanStatus.CLEARED)
        self.assertEqual(overdue_loan.total_outstanding, Decimal("0.00"))

    def test_dividend_workflow_rbac_approval_gate_and_privacy_views(self):
        # Seed minimal 2026 shares & pool
        for m in (self.member1, self.member2):
            record_contribution_payment(
                member=m,
                recorded_by=self.treasurer,
                payment_date=date(2026, 1, 15),
                period_year=2026,
                period_month=1,
                monthly_share_amount=Decimal("15000.00"),
            )
        f = raise_fine(
            member=self.member2,
            fine_type=FineType.DRUNK_AND_DISORDERLY,
            raised_by=self.chief_whip,
            incident_date=date(2026, 2, 1),
        )
        collect_fine_payment(
            fine=f, amount=Decimal("5000.00"), collected_by=self.treasurer, payment_date=date(2026, 2, 2)
        )

        # Ordinary member, Chief Whip, Auditor cannot generate schedule
        gen_url = reverse("finance:dividend_generate")
        for denied in (self.member1_user, self.chief_whip, self.auditor):
            with self.assertRaises(PermissionDenied):
                generate_annual_dividend_schedule(financial_year=2026, generated_by=denied)
            self.client.force_login(denied)
            self.assertEqual(self.client.get(gen_url).status_code, 403)

        # Treasurer generates draft via view
        self.client.force_login(self.treasurer)
        resp = self.client.post(
            gen_url,
            data={"financial_year": 2026, "as_of_date": "2026-11-22"},
        )
        self.assertEqual(resp.status_code, 302)
        cycle = DividendAllocation.objects.first().cycle

        # Duplicate active schedule for same year blocked
        with self.assertRaises(ValidationError):
            generate_annual_dividend_schedule(financial_year=2026, generated_by=self.treasurer)

        # Treasurer cannot self-approve OR execute payout before AGM approval
        approve_url = reverse("finance:dividend_approve", kwargs={"pk": cycle.pk})
        payout_url = reverse("finance:dividend_execute_payout", kwargs={"pk": cycle.pk})
        self.assertEqual(
            self.client.post(approve_url, {"agm_meeting_reference": "AGM 2026"}).status_code, 403
        )
        with self.assertRaises(ValidationError):
            execute_dividend_payout(cycle=cycle, paid_by=self.treasurer)

        # Chairperson approves schedule via view
        self.client.force_login(self.chairperson)
        self.assertEqual(
            self.client.post(
                approve_url,
                {"agm_meeting_reference": "AGM 22 Nov 2026", "approval_notes": "Passed."},
            ).status_code,
            302,
        )
        cycle.refresh_from_db()
        self.assertEqual(cycle.status, DividendCycleStatus.APPROVED)

        # Chairperson / Secretary / Auditor / Member cannot execute payout (strictly Treasurer-only!)
        for denied in (self.chairperson, self.secretary, self.auditor, self.member1_user):
            with self.assertRaises(PermissionDenied):
                execute_dividend_payout(cycle=cycle, paid_by=denied)
            self.client.force_login(denied)
            self.assertEqual(
                self.client.post(
                    payout_url, {"payout_date": "2026-11-22", "payout_method": PaymentMethod.EFT}
                ).status_code,
                403,
            )

        # Privacy check: ordinary member sees only their own row; Auditor sees all rows
        self.client.force_login(self.member1_user)
        mem_resp = self.client.get(cycle.get_absolute_url())
        self.assertEqual(mem_resp.status_code, 200)
        self.assertFalse(mem_resp.context["can_view_all_allocations"])
        self.assertEqual(len(mem_resp.context["allocations"]), 1)
        self.assertEqual(mem_resp.context["allocations"][0].member, self.member1)

        self.client.force_login(self.auditor)
        aud_resp = self.client.get(cycle.get_absolute_url())
        self.assertEqual(aud_resp.status_code, 200)
        self.assertTrue(aud_resp.context["can_view_all_allocations"])
        self.assertEqual(len(aud_resp.context["allocations"]), 2)

        # Treasurer executes payout via view -> PAID, then cancel is blocked
        self.client.force_login(self.treasurer)
        self.assertEqual(
            self.client.post(
                payout_url,
                {
                    "payout_date": "2026-11-22",
                    "payout_method": PaymentMethod.EFT,
                    "payout_reference": "IM-DIV-2026",
                },
            ).status_code,
            302,
        )
        cycle.refresh_from_db()
        self.assertEqual(cycle.status, DividendCycleStatus.PAID)
        with self.assertRaises(ValidationError):
            cancel_dividend_cycle(cycle=cycle, cancelled_by=self.chairperson)
