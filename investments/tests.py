"""
Comprehensive unit and integration tests for the G-10 Investments & Project Accounts module:
- Investment projects (e.g., real estate) & dedicated separate project bank accounts
- Appointed project signatories & Treasurer-only Main-to-Project transfers
- Standard Ksh 500,000 member contributions & strict 20% single-member holding cap
- Constitutional Ksh 5,000,000 project account start gate
- Permanent post-commencement no-deviation scope lock (service, view & ORM levels)
- Project income, expenses & penny-exact proportional profit distributions
- Secretary-only vesting of deceased member's project shares to confidential Next of Kin
  (including multi-nominee split & automatic routing of future profit payouts to Next of Kin)
- Live Dashboard KPI & Member Statement integration
"""

from datetime import date
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import User, UserRole
from contributions.models import LedgerEntryType, MemberLedgerEntry, PaymentMethod
from contributions.services import get_member_total_shares
from core.constants import ConstitutionKey
from core.models import ConstitutionSetting, Notification
from core.services import invalidate_constitution_cache
from investments.models import (
    InvestmentCategory,
    InvestmentProject,
    InvestmentProjectStatus,
    InvestmentShareVesting,
    ProjectCashflowCategory,
    ProjectCashflowType,
    ProjectMemberHolding,
)
from investments.services import (
    appoint_project_signatory,
    commence_investment_project,
    complete_investment_project,
    create_investment_project,
    distribute_project_profit,
    execute_main_to_project_transfer,
    record_project_cashflow,
    record_project_member_contribution,
    remove_project_signatory,
    update_investment_project,
    vest_deceased_member_project_shares,
)
from members.models import Member, MemberStatus, MembershipType, NextOfKin, RelationshipChoices


class InvestmentsModuleTests(TestCase):
    """End-to-end constitutional verification of G-10 Investments & Project Accounts."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "G10InvestPass2026!"

        cls.chairperson = User.objects.create_user(
            email="chair.inv@g10.test",
            phone_number="+254720100001",
            password=cls.password,
            first_name="Grace",
            last_name="Chair",
            role=UserRole.CHAIRPERSON,
            account_status="ACTIVE",
        )
        cls.secretary = User.objects.create_user(
            email="sec.inv@g10.test",
            phone_number="+254720100002",
            password=cls.password,
            first_name="Samuel",
            last_name="Secretary",
            role=UserRole.SECRETARY,
            account_status="ACTIVE",
        )
        cls.treasurer = User.objects.create_user(
            email="treas.inv@g10.test",
            phone_number="+254720100003",
            password=cls.password,
            first_name="Beatrice",
            last_name="Treasurer",
            role=UserRole.TREASURER,
            account_status="ACTIVE",
        )
        cls.chief_whip = User.objects.create_user(
            email="whip.inv@g10.test",
            phone_number="+254720100004",
            password=cls.password,
            first_name="David",
            last_name="Whip",
            role=UserRole.CHIEF_WHIP,
            account_status="ACTIVE",
        )
        cls.auditor = User.objects.create_user(
            email="aud.inv@g10.test",
            phone_number="+254720100005",
            password=cls.password,
            first_name="Ruth",
            last_name="Auditor",
            role=UserRole.AUDITOR,
            account_status="ACTIVE",
        )
        cls.admin_user = User.objects.create_user(
            email="admin.inv@g10.test",
            phone_number="+254720100006",
            password=cls.password,
            first_name="Peter",
            last_name="Admin",
            role=UserRole.SYSTEM_ADMIN,
            account_status="ACTIVE",
        )
        cls.member_user = User.objects.create_user(
            email="mem1.inv@g10.test",
            phone_number="+254720100007",
            password=cls.password,
            first_name="Joseph",
            last_name="Wanyonyi",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )

        # Create 10 founding members (typical G-10 cohort)
        cls.members: list[Member] = []
        for idx in range(1, 11):
            linked_user = cls.member_user if idx == 1 else None
            m = Member.objects.create(
                user=linked_user,
                full_name=f"Member {idx:02d} Kitale",
                id_number=f"310000{idx:02d}",
                phone=f"+2547202000{idx:02d}",
                email=f"m{idx:02d}.inv@g10.test",
                date_joined=date(2019, 4, 28),
                membership_type=MembershipType.FOUNDING,
                status=MemberStatus.ACTIVE,
            )
            cls.members.append(m)

    def setUp(self):
        invalidate_constitution_cache()

    def tearDown(self):
        invalidate_constitution_cache()

    def _create_funded_ready_project(self, acct_no: str = "IM-PRJ-001", commence: bool = False):
        """Helper: create project with 3 signatories, 10 x 500k contributions, and 5M transfer."""
        project = create_investment_project(
            name="Kitale Milimani Apartments",
            category=InvestmentCategory.REAL_ESTATE,
            location="Milimani, Kitale",
            scope_summary="Acquire 1-acre plot and construct 12 residential apartments.",
            account_number=acct_no,
            created_by=self.chairperson,
            initial_signatories=[
                (self.members[0], "Chairperson Signatory"),
                (self.members[1], "Treasurer Signatory"),
                (self.members[2], "Secretary Signatory"),
                (self.members[3], "Appointed Member Signatory"),
            ],
        )
        for m in self.members:
            record_project_member_contribution(
                project=project,
                member=m,
                amount=Decimal("500000.00"),
                received_by=self.treasurer,
                contribution_date=date(2026, 2, 10),
            )
        sigs = list(project.project_account.signatories.filter(is_active=True)[:3])
        execute_main_to_project_transfer(
            project_account=project.project_account,
            amount=Decimal("5000000.00"),
            authorizing_signatories=sigs,
            executed_by=self.treasurer,
            transfer_date=date(2026, 2, 20),
            bank_reference="IM-RTGS-5M",
        )
        if commence:
            commence_investment_project(
                project=project,
                commenced_by=self.chairperson,
                commenced_date=date(2026, 3, 1),
                commencement_minutes_ref="Regular Meeting Minutes — 01 Mar 2026",
            )
        return project

    def test_project_creation_reads_constitutional_rules_and_enforces_rbac(self):
        # Non-investment-manager roles blocked
        create_url = reverse("investments:project_create")
        for user in (self.chief_whip, self.auditor, self.admin_user, self.member_user):
            with self.assertRaises(PermissionDenied):
                create_investment_project(
                    name="Unauthorized Project",
                    scope_summary="Blocked.",
                    account_number="IM-UNAUTH-1",
                    created_by=user,
                )
            self.client.force_login(user)
            self.assertEqual(self.client.get(create_url).status_code, 403)

        # Target capital below constitutional Ksh 5,000,000 start threshold rejected
        with self.assertRaises(ValidationError):
            create_investment_project(
                name="Too Small Project",
                scope_summary="Under threshold.",
                target_capital=Decimal("4999999.99"),
                account_number="IM-SMALL-1",
                created_by=self.chairperson,
            )

        # Valid project snapshots constitutional defaults
        project = create_investment_project(
            name="Trans-Nzoia Commercial Plaza",
            category=InvestmentCategory.COMMERCIAL_PROPERTY,
            location="Kitale CBD",
            scope_summary="Purchase commercial plot and build retail stalls.",
            account_number="IM-PLAZA-001",
            created_by=self.chairperson,
        )
        self.assertEqual(project.standard_member_contribution, Decimal("500000.00"))
        self.assertEqual(project.start_threshold, Decimal("5000000.00"))
        self.assertEqual(project.max_member_holding_pct, Decimal("20.00"))
        self.assertEqual(project.project_account.bank_name, "I&M Bank, Kitale")
        self.assertEqual(project.project_account.required_signatories_count, 3)

        # Verify 2/3 constitutional amendment dynamically applies to newly created projects
        setting = ConstitutionSetting.objects.get(
            key=ConstitutionKey.INVESTMENT_PROJECT_START_THRESHOLD
        )
        setting.amend(
            new_value="6000000.00",
            meeting_reference="2026 SGM",
            amendment_date=date(2026, 2, 1),
            approved_by=self.chairperson,
            total_eligible_members=10,
            votes_in_favor=8,
            reason="Increase start threshold to Ksh 6M.",
        )
        project2 = create_investment_project(
            name="Kitale Land Subdivision",
            scope_summary="Subdivide 10 acres.",
            account_number="IM-LAND-002",
            created_by=self.secretary,
        )
        self.assertEqual(project2.start_threshold, Decimal("6000000.00"))
        self.assertEqual(project2.target_capital, Decimal("6000000.00"))

    def test_appointed_signatories_and_main_to_project_transfer_controls(self):
        project = create_investment_project(
            name="Kitale Estates Phase 1",
            scope_summary="Residential development.",
            account_number="IM-EST-001",
            created_by=self.chairperson,
        )
        account = project.project_account

        # Appoint 3 signatories
        s1 = appoint_project_signatory(
            project_account=account, member=self.members[0], appointed_by=self.chairperson
        )
        s2 = appoint_project_signatory(
            project_account=account, member=self.members[1], appointed_by=self.secretary
        )
        s3 = appoint_project_signatory(
            project_account=account, member=self.members[2], appointed_by=self.treasurer
        )
        self.assertTrue(account.has_required_signatories)

        # Non-Treasurer cannot execute transfer (service + view)
        transfer_url = reverse("investments:execute_transfer", kwargs={"pk": project.pk})
        for user in (self.chairperson, self.secretary, self.chief_whip, self.auditor, self.member_user):
            with self.assertRaises(PermissionDenied):
                execute_main_to_project_transfer(
                    project_account=account,
                    amount=Decimal("1000000.00"),
                    authorizing_signatories=[s1, s2, s3],
                    executed_by=user,
                )
            self.client.force_login(user)
            self.assertEqual(self.client.get(transfer_url).status_code, 403)

        # Fewer than required signatories (2 of 3) rejected
        with self.assertRaises(ValidationError):
            execute_main_to_project_transfer(
                project_account=account,
                amount=Decimal("1000000.00"),
                authorizing_signatories=[s1, s2],
                executed_by=self.treasurer,
            )

        # Signatory from another project rejected
        other_project = create_investment_project(
            name="Other Project",
            scope_summary="Other scope.",
            account_number="IM-OTH-001",
            created_by=self.chairperson,
            initial_signatories=[(self.members[4], "Other Sig")],
        )
        foreign_sig = other_project.project_account.signatories.first()
        with self.assertRaises(ValidationError):
            execute_main_to_project_transfer(
                project_account=account,
                amount=Decimal("1000000.00"),
                authorizing_signatories=[s1, s2, foreign_sig],
                executed_by=self.treasurer,
            )

        # Inactive signatory rejected
        remove_project_signatory(signatory=s3, removed_by=self.chairperson)
        with self.assertRaises(ValidationError):
            execute_main_to_project_transfer(
                project_account=account,
                amount=Decimal("1000000.00"),
                authorizing_signatories=[s1, s2, s3],
                executed_by=self.treasurer,
            )

        # Appoint replacement signatory and execute valid transfer
        s4 = appoint_project_signatory(
            project_account=account, member=self.members[3], appointed_by=self.chairperson
        )
        tr = execute_main_to_project_transfer(
            project_account=account,
            amount=Decimal("2500000.00"),
            authorizing_signatories=[s1, s2, s4],
            executed_by=self.treasurer,
            bank_reference="IM-TRF-2500K",
        )
        self.assertTrue(tr.transfer_reference.startswith("G10-PTR-"))
        self.assertEqual(tr.authorizing_signatories.count(), 3)
        self.assertEqual(project.project_account_funded_capital, Decimal("2500000.00"))

    def test_member_contributions_500k_and_strict_20_percent_cap(self):
        project = create_investment_project(
            name="Milimani Plots",
            scope_summary="Buy and subdivide residential plots.",
            account_number="IM-CAP-001",
            target_capital=Decimal("5000000.00"),
            created_by=self.chairperson,
        )

        # Only Treasurer can record member investment contributions
        contrib_url = reverse("investments:record_contribution", kwargs={"pk": project.pk})
        for user in (self.chairperson, self.secretary, self.chief_whip, self.auditor, self.member_user):
            with self.assertRaises(PermissionDenied):
                record_project_member_contribution(
                    project=project,
                    member=self.members[0],
                    amount=Decimal("500000.00"),
                    received_by=user,
                )
            self.client.force_login(user)
            self.assertEqual(self.client.get(contrib_url).status_code, 403)

        # Member 1 contributes standard Ksh 500,000.00 (10% of 5,000,000) -> OK
        c1 = record_project_member_contribution(
            project=project,
            member=self.members[0],
            amount=Decimal("500000.00"),
            received_by=self.treasurer,
            contribution_date=date(2026, 2, 1),
        )
        self.assertTrue(c1.receipt_number.startswith("G10-IRCT-2026-"))
        self.assertEqual(c1.ledger_entry.entry_type, LedgerEntryType.INVESTMENT_CONTRIBUTION)
        # Strictly excluded from regular share capital
        self.assertEqual(get_member_total_shares(self.members[0]), Decimal("0.00"))

        # Member 1 adds another Ksh 500,000.00 -> total 1,000,000.00 (exact 20.00% cap) -> OK
        record_project_member_contribution(
            project=project,
            member=self.members[0],
            amount=Decimal("500000.00"),
            received_by=self.treasurer,
            contribution_date=date(2026, 2, 5),
        )
        holding1 = ProjectMemberHolding.objects.get(project=project, member=self.members[0])
        self.assertEqual(holding1.amount_contributed, Decimal("1000000.00"))
        self.assertEqual(holding1.cap_usage_percentage, Decimal("20.00"))

        # Member 1 tries to contribute Ksh 1.00 above 20% cap -> BLOCKED!
        with self.assertRaises(ValidationError):
            record_project_member_contribution(
                project=project,
                member=self.members[0],
                amount=Decimal("1.00"),
                received_by=self.treasurer,
                contribution_date=date(2026, 2, 6),
            )

    def test_five_million_start_gate_and_commencement_checks(self):
        project = create_investment_project(
            name="Start Gate Test Project",
            scope_summary="Verify 5M gate before start.",
            account_number="IM-GATE-001",
            target_capital=Decimal("5000000.00"),
            created_by=self.chairperson,
            initial_signatories=[
                (self.members[0], "Sig 1"),
                (self.members[1], "Sig 2"),
                (self.members[2], "Sig 3"),
            ],
        )

        # Even if members paid 5,000,000 into Main Account, project account is still 0 -> BLOCKED
        for m in self.members:
            record_project_member_contribution(
                project=project,
                member=m,
                amount=Decimal("500000.00"),
                received_by=self.treasurer,
            )
        self.assertEqual(project.total_member_contributions, Decimal("5000000.00"))
        self.assertEqual(project.project_account_funded_capital, Decimal("0.00"))
        with self.assertRaises(ValidationError):
            commence_investment_project(project=project, commenced_by=self.chairperson)

        # Transfer 4,999,999.99 -> STILL blocked (shortfall Ksh 0.01)
        sigs = list(project.project_account.signatories.filter(is_active=True))
        execute_main_to_project_transfer(
            project_account=project.project_account,
            amount=Decimal("4999999.99"),
            authorizing_signatories=sigs,
            executed_by=self.treasurer,
        )
        self.assertFalse(project.is_start_threshold_met)
        with self.assertRaises(ValidationError):
            commence_investment_project(project=project, commenced_by=self.chairperson)

        # Transfer final 0.01 -> hits exact 5,000,000.00 -> COMMENCE SUCCEEDS!
        execute_main_to_project_transfer(
            project_account=project.project_account,
            amount=Decimal("0.01"),
            authorizing_signatories=sigs,
            executed_by=self.treasurer,
        )
        self.assertTrue(project.is_start_threshold_met)
        commence_investment_project(
            project=project,
            commenced_by=self.chairperson,
            commenced_date=date(2026, 3, 1),
            commencement_minutes_ref="Min 04/2026",
        )
        self.assertEqual(project.status, InvestmentProjectStatus.COMMENCED)
        self.assertTrue(project.is_scope_locked)

        # Commencement also blocks projects where actual raised sum violates 20% cap
        # (e.g. target_capital=10M allowed 1 member to put 2M, then tried to start at 5M = 40%)
        skewed_proj = create_investment_project(
            name="Skewed Cap Project",
            scope_summary="Test actual-sum cap check at start.",
            account_number="IM-SKEW-001",
            target_capital=Decimal("10000000.00"),
            created_by=self.chairperson,
            initial_signatories=[
                (self.members[0], "S1"),
                (self.members[1], "S2"),
                (self.members[2], "S3"),
            ],
        )
        # Member 0 puts 2,000,000 (20% of 10M target), members 1..3 put 1,000,000 each -> total 5M
        record_project_member_contribution(
            project=skewed_proj, member=self.members[0], amount=Decimal("2000000.00"), received_by=self.treasurer
        )
        for m in self.members[1:4]:
            record_project_member_contribution(
                project=skewed_proj, member=m, amount=Decimal("1000000.00"), received_by=self.treasurer
            )
        execute_main_to_project_transfer(
            project_account=skewed_proj.project_account,
            amount=Decimal("5000000.00"),
            authorizing_signatories=list(skewed_proj.project_account.signatories.filter(is_active=True)),
            executed_by=self.treasurer,
        )
        # 2M / 5M = 40% > 20% -> MUST block commencement!
        with self.assertRaises(ValidationError):
            commence_investment_project(project=skewed_proj, commenced_by=self.chairperson)

    def test_no_deviation_lock_enforced_after_commencement(self):
        project = self._create_funded_ready_project(acct_no="IM-LOCK-001", commence=False)

        # Pre-commencement edit is permitted
        update_investment_project(
            project=project,
            updated_by=self.chairperson,
            location="Milimani East, Kitale",
        )
        self.assertEqual(project.location, "Milimani East, Kitale")

        # Commence -> permanently locks scope
        commence_investment_project(
            project=project,
            commenced_by=self.chairperson,
            commenced_date=date(2026, 3, 1),
        )
        self.assertTrue(project.is_scope_locked)

        # Service update blocked
        with self.assertRaises(ValidationError):
            update_investment_project(
                project=project,
                updated_by=self.chairperson,
                scope_summary="Deviate to build a petrol station instead.",
            )

        # Direct ORM deviation blocked on name / scope / target_capital / category / location
        project.name = "Changed Project Name"
        with self.assertRaises(ValidationError):
            project.save()
        project.refresh_from_db()

        # Direct ORM attempt to unlock or cancel blocked
        project.is_scope_locked = False
        with self.assertRaises(ValidationError):
            project.save()
        project.refresh_from_db()

        project.status = InvestmentProjectStatus.CANCELLED
        with self.assertRaises(ValidationError):
            project.save()
        project.refresh_from_db()

        # Marking COMMENCED -> COMPLETED is allowed and keeps no-deviation lock active
        complete_investment_project(project=project, completed_by=self.chairperson)
        self.assertEqual(project.status, InvestmentProjectStatus.COMPLETED)
        self.assertTrue(project.is_scope_locked)

    def test_project_income_expenses_and_penny_exact_profit_distribution(self):
        project = create_investment_project(
            name="Rental Villas Kitale",
            scope_summary="Build and rent villas.",
            account_number="IM-PROF-001",
            target_capital=Decimal("5000000.00"),
            created_by=self.chairperson,
            initial_signatories=[
                (self.members[0], "S1"),
                (self.members[1], "S2"),
                (self.members[2], "S3"),
            ],
        )
        # 3 members at 1,000,000 (20% each) + 4 members at 500,000 (10% each) = 5,000,000
        for m in self.members[:3]:
            record_project_member_contribution(
                project=project, member=m, amount=Decimal("1000000.00"), received_by=self.treasurer
            )
        for m in self.members[3:7]:
            record_project_member_contribution(
                project=project, member=m, amount=Decimal("500000.00"), received_by=self.treasurer
            )
        execute_main_to_project_transfer(
            project_account=project.project_account,
            amount=Decimal("5000000.00"),
            authorizing_signatories=list(project.project_account.signatories.filter(is_active=True)),
            executed_by=self.treasurer,
        )

        # Cannot record income before commencement
        with self.assertRaises(ValidationError):
            record_project_cashflow(
                project=project,
                entry_type=ProjectCashflowType.INCOME,
                category=ProjectCashflowCategory.RENTAL_INCOME,
                amount=Decimal("100000.00"),
                description="Premature rent.",
                recorded_by=self.treasurer,
            )

        commence_investment_project(project=project, commenced_by=self.chairperson)

        # Non-Treasurer blocked from recording income/expense or distributing profits
        with self.assertRaises(PermissionDenied):
            record_project_cashflow(
                project=project,
                entry_type=ProjectCashflowType.INCOME,
                category=ProjectCashflowCategory.RENTAL_INCOME,
                amount=Decimal("1500000.00"),
                description="Rent.",
                recorded_by=self.chairperson,
            )

        # Record Ksh 1,500,000 income & Ksh 300,000 expense -> net profit 1,200,000
        record_project_cashflow(
            project=project,
            entry_type=ProjectCashflowType.INCOME,
            category=ProjectCashflowCategory.RENTAL_INCOME,
            amount=Decimal("1500000.00"),
            description="FY 2026 Villa Rental Collections",
            recorded_by=self.treasurer,
            transaction_date=date(2026, 9, 30),
        )
        record_project_cashflow(
            project=project,
            entry_type=ProjectCashflowType.EXPENSE,
            category=ProjectCashflowCategory.MAINTENANCE_RATES,
            amount=Decimal("300000.00"),
            description="County land rates and maintenance",
            recorded_by=self.treasurer,
            transaction_date=date(2026, 10, 15),
        )
        self.assertEqual(project.total_income, Decimal("1500000.00"))
        self.assertEqual(project.total_expenses, Decimal("300000.00"))
        self.assertEqual(project.net_profit, Decimal("1200000.00"))
        self.assertEqual(project.project_account_cash_balance, Decimal("6200000.00"))

        # Cannot distribute more than undistributed net profit
        with self.assertRaises(ValidationError):
            distribute_project_profit(
                project=project,
                total_amount=Decimal("1200000.01"),
                period_label="Over-distribution",
                recorded_by=self.treasurer,
            )

        # Non-Treasurer blocked from distributing profit
        with self.assertRaises(PermissionDenied):
            distribute_project_profit(
                project=project,
                total_amount=Decimal("1000000.00"),
                period_label="Unauthorized",
                recorded_by=self.secretary,
            )

        # Distribute Ksh 1,000,000.00 -> 200k x 3 + 100k x 4 = 1,000,000.00 exact
        dist = distribute_project_profit(
            project=project,
            total_amount=Decimal("1000000.00"),
            period_label="FY 2026 Rental Profit Split",
            recorded_by=self.treasurer,
            distribution_date=date(2026, 11, 1),
        )
        payouts_by_member = {p.member_id: p.amount for p in dist.payouts.all()}
        self.assertEqual(len(payouts_by_member), 7)
        for m in self.members[:3]:
            self.assertEqual(payouts_by_member[m.pk], Decimal("200000.00"))
        for m in self.members[3:7]:
            self.assertEqual(payouts_by_member[m.pk], Decimal("100000.00"))
        self.assertEqual(sum(payouts_by_member.values()), Decimal("1000000.00"))
        self.assertEqual(project.undistributed_profit, Decimal("200000.00"))
        self.assertEqual(project.project_account_cash_balance, Decimal("5200000.00"))

        # Check indivisible distribution (Ksh 100.01 across 7 shareholders) reconciles to the exact cent
        dist2 = distribute_project_profit(
            project=project,
            total_amount=Decimal("100.01"),
            period_label="Penny Reconciliation Check",
            recorded_by=self.treasurer,
            distribution_date=date(2026, 11, 2),
        )
        self.assertEqual(
            sum((p.amount for p in dist2.payouts.all()), Decimal("0.00")),
            Decimal("100.01"),
        )
        # Share capital remains completely unaffected by investment profit payouts
        self.assertEqual(get_member_total_shares(self.members[0]), Decimal("0.00"))

    def test_deceased_member_share_vesting_to_next_of_kin_and_profit_routing(self):
        project = self._create_funded_ready_project(acct_no="IM-VST-001", commence=True)
        target_member = self.members[9]  # holds 500,000.00 = 10% of 5,000,000.00
        holding = ProjectMemberHolding.objects.get(project=project, member=target_member)

        # Strictly Secretary-only RBAC on service & view
        vest_url = reverse("investments:vest_shares", kwargs={"pk": holding.pk})
        for user in (
            self.chairperson,
            self.treasurer,
            self.chief_whip,
            self.auditor,
            self.admin_user,
            self.member_user,
        ):
            with self.assertRaises(PermissionDenied):
                vest_deceased_member_project_shares(holding=holding, vested_by=user)
            self.client.force_login(user)
            self.assertEqual(self.client.get(vest_url).status_code, 403)

        # Living member cannot have shares vested
        with self.assertRaises(ValidationError):
            vest_deceased_member_project_shares(holding=holding, vested_by=self.secretary)

        # Mark member DECEASED without Next of Kin -> rejected until Next of Kin is on file
        target_member.status = MemberStatus.DECEASED
        target_member.save()
        with self.assertRaises(ValidationError):
            vest_deceased_member_project_shares(holding=holding, vested_by=self.secretary)

        # Secretary records confidential Next of Kin (Spouse 60%, Child/Trustee 40%)
        nok_spouse = NextOfKin.objects.create(
            member=target_member,
            full_name="Mary Kitale",
            relationship=RelationshipChoices.SPOUSE,
            id_number="22001122",
            phone="+254722111222",
            allocation_percentage=Decimal("60.00"),
            is_primary=True,
            recorded_by=self.secretary,
        )
        nok_child = NextOfKin.objects.create(
            member=target_member,
            full_name="Daniel Kitale",
            relationship=RelationshipChoices.CHILD,
            id_number="33002233",
            phone="+254722333444",
            allocation_percentage=Decimal("40.00"),
            is_primary=False,
            is_trustee=True,
            recorded_by=self.secretary,
        )

        # Secretary vests shares via view POST
        self.client.force_login(self.secretary)
        self.assertEqual(self.client.get(vest_url).status_code, 200)
        resp = self.client.post(
            vest_url,
            data={
                "vested_date": "2026-06-15",
                "death_certificate_ref": "DC-TNZ-2026-884",
                "notes": "Vested per confidential Secretary register.",
            },
        )
        self.assertEqual(resp.status_code, 302)

        holding.refresh_from_db()
        self.assertTrue(holding.is_vested_to_nok)
        self.assertIsNotNone(holding.vested_at)

        vestings = list(InvestmentShareVesting.objects.filter(holding=holding).order_by("-vested_amount"))
        self.assertEqual(len(vestings), 2)
        self.assertEqual(vestings[0].next_of_kin, nok_spouse)
        self.assertEqual(vestings[0].vested_amount, Decimal("300000.00"))
        self.assertEqual(vestings[0].vested_project_pct, Decimal("6.0000"))
        self.assertEqual(vestings[1].next_of_kin, nok_child)
        self.assertEqual(vestings[1].vested_amount, Decimal("200000.00"))
        self.assertEqual(vestings[1].vested_project_pct, Decimal("4.0000"))

        # Chairperson & Treasurer notified of vesting
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.treasurer, title__icontains=project.project_code
            ).exists()
        )

        # Double-vesting rejected
        with self.assertRaises(ValidationError):
            vest_deceased_member_project_shares(holding=holding, vested_by=self.secretary)

        # Future profit distribution automatically routes deceased member's 10% (Ksh 100,000)
        # directly to Spouse (Ksh 60,000) and Child (Ksh 40,000)!
        record_project_cashflow(
            project=project,
            entry_type=ProjectCashflowType.INCOME,
            category=ProjectCashflowCategory.PROPERTY_SALE,
            amount=Decimal("1000000.00"),
            description="Plot sale net profit",
            recorded_by=self.treasurer,
            transaction_date=date(2026, 7, 1),
        )
        dist = distribute_project_profit(
            project=project,
            total_amount=Decimal("1000000.00"),
            period_label="2026 Post-Vesting Distribution",
            recorded_by=self.treasurer,
            distribution_date=date(2026, 7, 15),
        )
        nok_payouts = list(
            dist.payouts.filter(member=target_member).order_by("-amount")
        )
        self.assertEqual(len(nok_payouts), 2)
        self.assertEqual(nok_payouts[0].vested_next_of_kin, nok_spouse)
        self.assertEqual(nok_payouts[0].amount, Decimal("60000.00"))
        self.assertIn("Mary Kitale", nok_payouts[0].recipient_name)
        self.assertEqual(nok_payouts[1].vested_next_of_kin, nok_child)
        self.assertEqual(nok_payouts[1].amount, Decimal("40000.00"))
        self.assertIn("Daniel Kitale", nok_payouts[1].recipient_name)

        # Total distribution across all 11 payout lines (9 living + 2 vested NOK) == 1,000,000.00
        self.assertEqual(dist.payouts.count(), 11)
        self.assertEqual(
            sum((p.amount for p in dist.payouts.all()), Decimal("0.00")),
            Decimal("1000000.00"),
        )

    def test_views_dashboard_and_member_statement_live_integration(self):
        project = self._create_funded_ready_project(acct_no="IM-VIEW-001", commence=True)

        # Investments dashboard & project detail load cleanly for all members
        self.client.force_login(self.member_user)
        inv_dash = self.client.get(reverse("investments:dashboard"))
        self.assertEqual(inv_dash.status_code, 200)
        self.assertContains(inv_dash, "Kitale Milimani Apartments")
        self.assertContains(inv_dash, "5,000,000.00")

        detail_resp = self.client.get(project.get_absolute_url())
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "No-Deviation Lock Active")

        # Main Dashboard shows live Investment Project Pool balance (Ksh 5,000,000.00)
        main_dash = self.client.get(reverse("dashboard"))
        self.assertEqual(main_dash.status_code, 200)
        self.assertContains(main_dash, "5,000,000.00")

        # Member Statement shows live Ksh 500,000.00 investment shareholding
        stmt = self.client.get(reverse("members:statement", kwargs={"pk": self.members[0].pk}))
        self.assertEqual(stmt.status_code, 200)
        self.assertEqual(stmt.context["investments_summary"]["total_invested"], Decimal("500000.00"))
        self.assertContains(stmt, "500,000.00")
