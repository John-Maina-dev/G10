"""
Comprehensive tests for the Fines & Discipline module (`finance`):
- All 5 constitutional fine rates read dynamically from `ConstitutionSetting`
- Chief Whip raises fines; Treasurer collects fines (strict RBAC separation)
- >6-month loan arrears flagged & deducted from member shares at AGM
- Member suspension rules (loan/vote lock & unpaid-fines clearance gate)
- Expulsion recommendation requiring a verified 2/3 vote record + 10% exit share deduction
"""

from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import User, UserRole
from contributions.models import LedgerEntryType
from contributions.services import get_member_total_shares, record_contribution_payment
from core.constants import ConstitutionKey
from core.models import ConstitutionSetting
from core.services import invalidate_constitution_cache
from finance.models import (
    AGMArrearsFlag,
    AGMArrearsFlagStatus,
    ExpulsionGrounds,
    ExpulsionStatus,
    FineStatus,
    FineType,
    SuspensionReason,
    SuspensionStatus,
)
from finance.services import (
    collect_fine_payment,
    enact_expulsion,
    execute_agm_share_deduction,
    get_fine_amount_for_type,
    get_member_unpaid_fines_total,
    lift_member_suspension,
    raise_fine,
    recommend_expulsion,
    record_expulsion_vote,
    scan_and_flag_agm_loan_arrears,
    suspend_member,
)
from loans.models import LoanStatus, LoanType, VoteDecision
from loans.services import (
    assess_late_loan_penalties,
    cast_loan_approval_vote,
    create_loan_application,
    disburse_loan,
    evaluate_loan_eligibility,
)
from members.models import Member, MemberStatus, MembershipType


class FinanceBaseTestCase(TestCase):
    """Shared fixtures for all 7 roles and 3 active members."""

    @classmethod
    def setUpTestData(cls):
        cls.roles = {}
        for idx, (role_value, _) in enumerate(UserRole.choices, start=1):
            cls.roles[role_value] = User.objects.create_user(
                email=f"fin_{role_value.lower()}@g10.or.ke",
                phone_number=f"078000000{idx}",
                password="Password123!",
                first_name=role_value.title(),
                last_name="Officer",
                role=role_value,
                account_status="ACTIVE",
            )

        cls.member_one = Member.objects.create(
            user=cls.roles[UserRole.MEMBER],
            member_number="G10-001",
            full_name="Kennedy Barasa",
            id_number="28000001",
            phone="0781000001",
            email="kennedy@g10.or.ke",
            date_joined=date(2025, 1, 1),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.member_two = Member.objects.create(
            user=cls.roles[UserRole.TREASURER],
            member_number="G10-002",
            full_name="Lydia Nafula",
            id_number="28000002",
            phone="0781000002",
            email="lydia@g10.or.ke",
            date_joined=date(2025, 1, 1),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.member_three = Member.objects.create(
            user=cls.roles[UserRole.CHIEF_WHIP],
            member_number="G10-003",
            full_name="Martin Kiprop",
            id_number="28000003",
            phone="0781000003",
            email="martin@g10.or.ke",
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


class FinesCalculationAndRBACTests(FinanceBaseTestCase):
    """Tests for all 5 dynamic fine rates, Chief Whip raising, and Treasurer collection."""

    def test_all_five_fine_rates_come_from_constitution_settings_and_adapt_to_amendments(self):
        self.assertEqual(get_fine_amount_for_type(FineType.LATENESS), Decimal("500.00"))
        self.assertEqual(get_fine_amount_for_type(FineType.ABSENT_WITH_APOLOGY), Decimal("1000.00"))
        self.assertEqual(get_fine_amount_for_type(FineType.ABSENT_WITHOUT_APOLOGY), Decimal("2000.00"))
        self.assertEqual(get_fine_amount_for_type(FineType.DRUNK_AND_DISORDERLY), Decimal("5000.00"))
        self.assertEqual(get_fine_amount_for_type(FineType.MONTHLY_SHARE_DEFAULT), Decimal("2000.00"))

        whip = self.roles[UserRole.CHIEF_WHIP]
        fine_before = raise_fine(
            member=self.member_one,
            fine_type=FineType.DRUNK_AND_DISORDERLY,
            raised_by=whip,
            incident_date=date(2026, 6, 7),
            meeting_reference="Regular Meeting — June 2026",
        )
        self.assertEqual(fine_before.amount, Decimal("5000.00"))

        # Amend Drunk & Disorderly fine to Ksh 7,500 via 2/3 vote -> new fine picks up 7,500; old stays 5,000
        setting = ConstitutionSetting.objects.get(key=ConstitutionKey.FINE_DRUNK_AND_DISORDERLY)
        setting.amend(
            new_value=Decimal("7500.00"),
            meeting_reference="AGM 2026",
            amendment_date=date(2026, 11, 22),
            approved_by=self.roles[UserRole.CHAIRPERSON],
            total_eligible_members=10,
            votes_in_favor=8,
            reason="Stricter conduct fine.",
        )
        fine_after = raise_fine(
            member=self.member_one,
            fine_type=FineType.DRUNK_AND_DISORDERLY,
            raised_by=whip,
            incident_date=date(2026, 12, 6),
        )
        self.assertEqual(fine_after.amount, Decimal("7500.00"))
        fine_before.refresh_from_db()
        self.assertEqual(fine_before.amount, Decimal("5000.00"))

    def test_strict_separation_only_chief_whip_raises_and_only_treasurer_collects(self):
        whip = self.roles[UserRole.CHIEF_WHIP]
        treasurer = self.roles[UserRole.TREASURER]

        # 1. Only Chief Whip can raise fines (service & HTTP)
        raise_url = reverse("finance:fine_raise")
        for role_value, user in self.roles.items():
            self.client.force_login(user)
            if role_value == UserRole.CHIEF_WHIP:
                self.assertEqual(self.client.get(raise_url).status_code, 200)
            else:
                self.assertEqual(
                    self.client.get(raise_url).status_code,
                    403,
                    f"Role {role_value} must NOT be allowed to raise fines.",
                )
                with self.assertRaises(PermissionDenied):
                    raise_fine(
                        member=self.member_one,
                        fine_type=FineType.LATENESS,
                        raised_by=user,
                    )

        fine = raise_fine(
            member=self.member_one,
            fine_type=FineType.ABSENT_WITHOUT_APOLOGY,
            raised_by=whip,
            incident_date=date(2026, 5, 3),
            meeting_reference="Regular Meeting — May 2026",
        )
        self.assertEqual(fine.amount, Decimal("2000.00"))
        self.assertEqual(fine.charge_ledger_entry.entry_type, LedgerEntryType.FINE_CHARGE)
        # Charging a fine must NOT alter share capital
        self.assertEqual(get_member_total_shares(self.member_one), Decimal("0.00"))

        # 2. Only Treasurer can collect fine payments (service & HTTP)
        collect_url = reverse("finance:fine_collect", kwargs={"pk": fine.pk})
        for role_value, user in self.roles.items():
            self.client.force_login(user)
            if role_value == UserRole.TREASURER:
                self.assertEqual(self.client.get(collect_url).status_code, 200)
            else:
                self.assertEqual(
                    self.client.get(collect_url).status_code,
                    403,
                    f"Role {role_value} must NOT be allowed to collect fines.",
                )
                with self.assertRaises(PermissionDenied):
                    collect_fine_payment(
                        fine=fine, amount=Decimal("2000.00"), collected_by=user
                    )

        # Partial payment -> PARTIAL; overpayment -> ValidationError; remainder -> PAID
        p1 = collect_fine_payment(
            fine=fine,
            amount=Decimal("500.00"),
            collected_by=treasurer,
            payment_date=date(2026, 5, 10),
        )
        self.assertEqual(p1.ledger_entry.entry_type, LedgerEntryType.FINE_PAYMENT)
        self.assertEqual(fine.status, FineStatus.PARTIAL)
        self.assertEqual(fine.balance_outstanding, Decimal("1500.00"))

        with self.assertRaises(ValidationError):
            collect_fine_payment(
                fine=fine, amount=Decimal("1600.00"), collected_by=treasurer
            )

        collect_fine_payment(
            fine=fine,
            amount=Decimal("1500.00"),
            collected_by=treasurer,
            payment_date=date(2026, 5, 12),
        )
        self.assertEqual(fine.status, FineStatus.PAID)
        self.assertEqual(fine.balance_outstanding, Decimal("0.00"))
        # Collecting fines must NOT alter share capital
        self.assertEqual(get_member_total_shares(self.member_one), Decimal("0.00"))


class AGMArrearsOver6MonthsTests(FinanceBaseTestCase):
    """Tests for flagging >6-month loan arrears and deducting from shares at AGM."""

    def test_loan_arrears_over_6_months_flagged_and_deducted_from_shares_at_agm(self):
        treasurer = self.roles[UserRole.TREASURER]
        # Give member_one Ksh 100,000 founding shares on 2025-01-10
        record_contribution_payment(
            member=self.member_one,
            recorded_by=treasurer,
            payment_date=date(2025, 1, 10),
            entry_share_amount=Decimal("100000.00"),
        )
        # Disburse 20,000 Emergency loan on 2025-05-01 (due 2025-06-01; payoff 20,400.00)
        loan = create_loan_application(
            member=self.member_one,
            loan_type=LoanType.EMERGENCY,
            requested_amount=Decimal("20000.00"),
            tenure_months=1,
            purpose="Short-term need",
            created_by=self.roles[UserRole.MEMBER],
            application_date=date(2025, 5, 1),
        )
        for voter in (self.member_one, self.member_two, self.member_three):
            cast_loan_approval_vote(
                loan=loan, voter=voter, decision=VoteDecision.APPROVED, comment="OK"
            )
        disburse_loan(loan=loan, disbursed_by=treasurer, disbursement_date=date(2025, 5, 1))

        # At 6 months overdue (2025-11-15: 6th overdue month) -> NOT > 6 months yet
        assess_late_loan_penalties(as_of_date=date(2025, 11, 15), loan=loan)
        res_6m = scan_and_flag_agm_loan_arrears(as_of_date=date(2025, 11, 15))
        self.assertEqual(res_6m["flagged_new"], 0)

        # At 7 months overdue (2025-12-15: > 6 months) -> Flagged via CLI command!
        assess_late_loan_penalties(as_of_date=date(2025, 12, 15), loan=loan)
        out = StringIO()
        call_command("flag_agm_loan_arrears", as_of="2025-12-15", stdout=out)

        flag = AGMArrearsFlag.objects.get(loan=loan, status=AGMArrearsFlagStatus.FLAGGED)
        self.assertEqual(flag.months_overdue, 7)
        expected_arrears = loan.total_outstanding
        self.assertEqual(flag.arrears_amount, expected_arrears)
        self.assertEqual(flag.member_shares_snapshot, Decimal("100000.00"))

        # Non-Treasurer cannot execute AGM share deduction
        with self.assertRaises(PermissionDenied):
            execute_agm_share_deduction(
                flag=flag,
                agm_reference="AGM Nov 2025",
                agm_date=date(2025, 12, 20),
                executed_by=self.roles[UserRole.CHAIRPERSON],
            )

        # Treasurer executes AGM share deduction -> shares reduced & loan cleared!
        execute_agm_share_deduction(
            flag=flag,
            agm_reference="AGM Nov 2025",
            agm_date=date(2025, 12, 20),
            executed_by=treasurer,
        )
        loan.refresh_from_db()
        self.assertEqual(flag.status, AGMArrearsFlagStatus.DEDUCTED_AT_AGM)
        self.assertEqual(flag.deducted_amount, expected_arrears)
        self.assertEqual(loan.status, LoanStatus.CLEARED)
        self.assertEqual(loan.total_outstanding, Decimal("0.00"))
        self.assertEqual(
            get_member_total_shares(self.member_one),
            Decimal("100000.00") - expected_arrears,
        )


class SuspensionAndTwoThirdsExpulsionTests(FinanceBaseTestCase):
    """Tests for suspension rules (loan/vote blocks + fine clearance) and 2/3 expulsion workflow."""

    def test_suspension_blocks_loans_and_voting_and_enforces_fines_cleared_rule(self):
        whip = self.roles[UserRole.CHIEF_WHIP]
        chair = self.roles[UserRole.CHAIRPERSON]
        treasurer = self.roles[UserRole.TREASURER]

        # Seed shares + raise an unpaid 500 lateness fine on member_one
        record_contribution_payment(
            member=self.member_one,
            recorded_by=treasurer,
            payment_date=date(2025, 1, 10),
            entry_share_amount=Decimal("100000.00"),
        )
        fine = raise_fine(
            member=self.member_one,
            fine_type=FineType.LATENESS,
            raised_by=whip,
            incident_date=date(2026, 6, 1),
        )

        # Chief Whip suspends member_one with require_fines_cleared=True
        suspension = suspend_member(
            member=self.member_one,
            reason_category=SuspensionReason.UNPAID_FINES,
            reason_details="Repeated lateness and unpaid fines.",
            issued_by=whip,
            start_date=date(2026, 6, 5),
            require_fines_cleared=True,
        )
        self.assertEqual(self.member_one.status, MemberStatus.SUSPENDED)
        self.assertEqual(suspension.status, SuspensionStatus.ACTIVE)

        # Suspended member CANNOT apply for a loan
        with self.assertRaises(ValidationError):
            evaluate_loan_eligibility(
                member=self.member_one,
                loan_type=LoanType.EMERGENCY,
                requested_amount=Decimal("20000.00"),
                tenure_months=1,
                as_of_date=date(2026, 6, 10),
            )

        # Chairperson CANNOT lift suspension while Ksh 500 fine remains unpaid
        self.assertEqual(get_member_unpaid_fines_total(self.member_one), Decimal("500.00"))
        with self.assertRaises(ValidationError):
            lift_member_suspension(suspension=suspension, lifted_by=chair)

        # Treasurer collects the Ksh 500 fine -> Chairperson can now lift suspension!
        collect_fine_payment(
            fine=fine,
            amount=Decimal("500.00"),
            collected_by=treasurer,
            payment_date=date(2026, 6, 12),
        )
        lift_member_suspension(
            suspension=suspension,
            lifted_by=chair,
            lift_notes="Fine settled; member reinstated.",
        )
        self.member_one.refresh_from_db()
        self.assertEqual(suspension.status, SuspensionStatus.LIFTED)
        self.assertEqual(self.member_one.status, MemberStatus.ACTIVE)

    def test_expulsion_recommendation_strictly_requires_two_thirds_vote_and_calculates_10pct_deduction(self):
        whip = self.roles[UserRole.CHIEF_WHIP]
        secretary = self.roles[UserRole.SECRETARY]
        chair = self.roles[UserRole.CHAIRPERSON]
        treasurer = self.roles[UserRole.TREASURER]

        # Seed 100,000 shares and 5,000 unpaid drunk & disorderly fine
        record_contribution_payment(
            member=self.member_one,
            recorded_by=treasurer,
            payment_date=date(2025, 1, 10),
            entry_share_amount=Decimal("100000.00"),
        )
        raise_fine(
            member=self.member_one,
            fine_type=FineType.DRUNK_AND_DISORDERLY,
            raised_by=whip,
            incident_date=date(2026, 6, 7),
        )
        susp = suspend_member(
            member=self.member_one,
            reason_category=SuspensionReason.MISCONDUCT,
            reason_details="Disorderly conduct at June regular meeting.",
            issued_by=whip,
            start_date=date(2026, 6, 8),
        )

        # Case 1: 6/10 votes (< 2/3) -> FAILS and CANNOT be enacted
        rec_fail = recommend_expulsion(
            member=self.member_one,
            grounds=ExpulsionGrounds.MISCONDUCT,
            summary_of_charges="First disciplinary motion.",
            recommended_by=whip,
            related_suspension=susp,
        )
        # Cannot enact before voting
        with self.assertRaises(ValidationError):
            enact_expulsion(recommendation=rec_fail, enacted_by=chair)

        record_expulsion_vote(
            recommendation=rec_fail,
            meeting_reference="Special GM — July 2026",
            vote_date=date(2026, 7, 5),
            total_eligible_members=10,
            votes_for_expulsion=6,
            votes_against=4,
            recorded_by=secretary,
        )
        self.assertEqual(rec_fail.status, ExpulsionStatus.FAILED)
        self.assertFalse(rec_fail.meets_two_thirds_rule)
        with self.assertRaises(ValidationError):
            enact_expulsion(recommendation=rec_fail, enacted_by=chair)

        # Case 2: 7/10 votes (>= 2/3) -> PASSES and enacts with exact 10% share deduction!
        rec_pass = recommend_expulsion(
            member=self.member_one,
            grounds=ExpulsionGrounds.MISCONDUCT,
            summary_of_charges="Repeat misconduct — expulsion motion.",
            recommended_by=whip,
            related_suspension=susp,
        )
        # Chief Whip cannot record or enact governance 2/3 vote
        with self.assertRaises(PermissionDenied):
            record_expulsion_vote(
                recommendation=rec_pass,
                meeting_reference="Special GM — Aug 2026",
                vote_date=date(2026, 8, 2),
                total_eligible_members=10,
                votes_for_expulsion=7,
                recorded_by=whip,
            )

        record_expulsion_vote(
            recommendation=rec_pass,
            meeting_reference="Special GM — Aug 2026",
            vote_date=date(2026, 8, 2),
            total_eligible_members=10,
            votes_for_expulsion=7,
            votes_against=2,
            votes_abstained=1,
            recorded_by=secretary,
        )
        self.assertEqual(rec_pass.status, ExpulsionStatus.PASSED)
        self.assertTrue(rec_pass.meets_two_thirds_rule)
        self.assertEqual(rec_pass.vote_percentage, Decimal("70.00"))

        enact_expulsion(recommendation=rec_pass, enacted_by=chair)
        self.member_one.refresh_from_db()
        susp.refresh_from_db()

        self.assertEqual(rec_pass.status, ExpulsionStatus.ENACTED)
        self.assertEqual(self.member_one.status, MemberStatus.EXPELLED)
        self.assertEqual(susp.status, SuspensionStatus.ESCALATED)
        # 100,000 shares - 10% (10,000) - 5,000 unpaid fine = 85,000.00 estimated net refund
        self.assertEqual(rec_pass.gross_shares_snapshot, Decimal("100000.00"))
        self.assertEqual(rec_pass.exit_deduction_pct_snapshot, Decimal("10.00"))
        self.assertEqual(rec_pass.exit_deduction_amount, Decimal("10000.00"))
        self.assertEqual(rec_pass.outstanding_obligations_snapshot, Decimal("5000.00"))
        self.assertEqual(rec_pass.estimated_net_refund, Decimal("85000.00"))

        # Discipline dashboard access check
        self.client.force_login(chair)
        self.assertEqual(self.client.get(reverse("finance:discipline_dashboard")).status_code, 200)
        self.client.force_login(self.roles[UserRole.MEMBER])
        self.assertEqual(self.client.get(reverse("finance:discipline_dashboard")).status_code, 403)
