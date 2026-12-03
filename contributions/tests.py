"""Comprehensive tests for contributions models, Decimal calculations, PDF receipts, and RBAC."""

from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import User, UserRole
from contributions.models import (
    ContributionReceipt,
    EntryShareStatus,
    InstallmentStatus,
    InstallmentType,
    LedgerEntryType,
    MemberLedgerEntry,
    MembershipDefaultFlag,
    MonthlyShareContribution,
    MonthlyShareStatus,
    PaymentMethod,
    WelfareContribution,
    WelfareStatus,
)
from contributions.services import (
    add_months,
    ensure_entry_share_schedule,
    ensure_monthly_obligations,
    excuse_monthly_share_obligation,
    get_group_contributions_totals,
    get_member_contributions_summary,
    get_member_shares_backdated_three_months,
    get_member_total_shares,
    month_end_date,
    process_month_end_defaults,
    record_contribution_payment,
    split_amount_into_installments,
    subtract_months,
)
from core.constants import ConstitutionKey, GROUP_FORMATION_DATE
from core.models import ConstitutionSetting
from core.services import invalidate_constitution_cache
from members.models import Member, MemberStatus, MembershipType


class ContributionsBaseTestCase(TestCase):
    """Shared fixtures using setUpTestData for fast, isolated Decimal calculation tests."""

    @classmethod
    def setUpTestData(cls):
        cls.roles = {}
        for idx, (role_value, _) in enumerate(UserRole.choices, start=1):
            cls.roles[role_value] = User.objects.create_user(
                email=f"contrib_{role_value.lower()}@g10.or.ke",
                phone_number=f"076000000{idx}",
                password="Password123!",
                first_name=role_value.title(),
                last_name="Officer",
                role=role_value,
                account_status="ACTIVE",
            )

        cls.other_member_user = User.objects.create_user(
            email="contrib_member2@g10.or.ke",
            phone_number="0760000099",
            password="Password123!",
            first_name="Second",
            last_name="Member",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )

        cls.founding_member = Member.objects.create(
            user=cls.roles[UserRole.MEMBER],
            member_number="G10-001",
            full_name="John Wafula",
            id_number="26000001",
            phone="0761000001",
            email="john@g10.or.ke",
            date_joined=GROUP_FORMATION_DATE,
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.joining_member = Member.objects.create(
            user=cls.other_member_user,
            member_number="G10-002",
            full_name="Mercy Chepkoech",
            id_number="26000002",
            phone="0761000002",
            email="mercy@g10.or.ke",
            date_joined=date(2026, 1, 31),
            membership_type=MembershipType.JOINING,
            status=MemberStatus.ACTIVE,
        )

    def setUp(self):
        super().setUp()
        invalidate_constitution_cache()

    def tearDown(self):
        invalidate_constitution_cache()
        super().tearDown()


class EntryShareScheduleCalculationTests(ContributionsBaseTestCase):
    """Tests for Founding (100k / 3 mo) and Joining (200k deposit + 300k / 5 mo) schedules."""

    def test_calendar_math_and_penny_exact_installment_split(self):
        self.assertEqual(month_end_date(2026, 2), date(2026, 2, 28))
        self.assertEqual(month_end_date(2024, 2), date(2024, 2, 29))  # leap year
        self.assertEqual(add_months(date(2019, 4, 28), 3), date(2019, 7, 28))
        self.assertEqual(add_months(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(subtract_months(date(2026, 5, 31), 3), date(2026, 2, 28))
        self.assertEqual(subtract_months(date(2024, 5, 31), 3), date(2024, 2, 29))

        parts = split_amount_into_installments(Decimal("100000.00"), 3)
        self.assertEqual(parts, [Decimal("33333.33"), Decimal("33333.33"), Decimal("33333.34")])
        self.assertEqual(sum(parts, Decimal("0.00")), Decimal("100000.00"))

    def test_founding_member_schedule_100k_within_3_months(self):
        account = ensure_entry_share_schedule(
            self.founding_member, as_of_date=date(2019, 5, 1)
        )
        self.assertEqual(account.total_required, Decimal("100000.00"))
        self.assertEqual(account.required_deposit, Decimal("0.00"))
        self.assertEqual(account.start_date, date(2019, 4, 28))
        self.assertEqual(account.due_date, date(2019, 7, 28))

        installments = list(account.installments.all())
        self.assertEqual(len(installments), 3)
        self.assertEqual(
            sum((i.amount_due for i in installments), Decimal("0.00")),
            Decimal("100000.00"),
        )
        self.assertEqual(installments[-1].due_date, date(2019, 7, 28))

    def test_joining_member_schedule_200k_deposit_plus_300k_in_5_months(self):
        account = ensure_entry_share_schedule(
            self.joining_member, as_of_date=date(2026, 1, 31)
        )
        self.assertEqual(account.total_required, Decimal("500000.00"))
        self.assertEqual(account.required_deposit, Decimal("200000.00"))
        self.assertEqual(account.balance_required, Decimal("300000.00"))
        self.assertEqual(account.start_date, date(2026, 1, 31))
        self.assertEqual(account.due_date, date(2026, 6, 30))

        installments = list(account.installments.all())
        self.assertEqual(len(installments), 6)  # #0 deposit + #1..#5 balance
        self.assertEqual(installments[0].installment_number, 0)
        self.assertEqual(installments[0].installment_type, InstallmentType.DEPOSIT)
        self.assertEqual(installments[0].amount_due, Decimal("200000.00"))
        self.assertEqual(installments[0].due_date, date(2026, 1, 31))

        balance_installments = installments[1:]
        self.assertEqual(len(balance_installments), 5)
        for inst in balance_installments:
            self.assertEqual(inst.amount_due, Decimal("60000.00"))
        self.assertEqual(balance_installments[0].due_date, date(2026, 2, 28))
        self.assertEqual(balance_installments[-1].due_date, date(2026, 6, 30))

    def test_cascading_entry_share_payments_and_overpayment_guard(self):
        treasurer = self.roles[UserRole.TREASURER]
        # Pay exact 200k cash deposit
        record_contribution_payment(
            member=self.joining_member,
            recorded_by=treasurer,
            payment_date=date(2026, 1, 31),
            entry_share_amount=Decimal("200000.00"),
        )
        account = self.joining_member.entry_share_account
        account.refresh_from_db()
        self.assertEqual(account.status, EntryShareStatus.DEPOSIT_PAID)
        self.assertEqual(account.deposit_paid, Decimal("200000.00"))
        self.assertEqual(account.balance_outstanding, Decimal("300000.00"))

        # Pay 150k -> fills installment #1 (60k), #2 (60k), and 30k of #3
        record_contribution_payment(
            member=self.joining_member,
            recorded_by=treasurer,
            payment_date=date(2026, 3, 10),
            entry_share_amount=Decimal("150000.00"),
        )
        account.refresh_from_db()
        self.assertEqual(account.amount_paid, Decimal("350000.00"))
        self.assertEqual(account.balance_outstanding, Decimal("150000.00"))
        inst1 = account.installments.get(installment_number=1)
        inst2 = account.installments.get(installment_number=2)
        inst3 = account.installments.get(installment_number=3)
        self.assertEqual(inst1.status, InstallmentStatus.PAID)
        self.assertEqual(inst2.status, InstallmentStatus.PAID)
        self.assertEqual(inst3.amount_paid, Decimal("30000.00"))
        self.assertEqual(inst3.status, InstallmentStatus.PARTIAL)

        # Overpayment above remaining 150k raises ValidationError
        with self.assertRaises(ValidationError):
            record_contribution_payment(
                member=self.joining_member,
                recorded_by=treasurer,
                payment_date=date(2026, 4, 1),
                entry_share_amount=Decimal("160000.00"),
            )

        # Exact remaining 150k completes entry share
        record_contribution_payment(
            member=self.joining_member,
            recorded_by=treasurer,
            payment_date=date(2026, 4, 1),
            entry_share_amount=Decimal("150000.00"),
        )
        account.refresh_from_db()
        self.assertEqual(account.status, EntryShareStatus.COMPLETED)
        self.assertEqual(account.balance_outstanding, Decimal("0.00"))

    def test_entry_schedule_reads_amended_constitution_setting(self):
        setting = ConstitutionSetting.objects.get(key=ConstitutionKey.JOINING_ENTRY_SHARE)
        setting.amend(
            new_value=Decimal("600000.00"),
            meeting_reference="AGM 2026",
            amendment_date=date(2026, 11, 22),
            approved_by=self.roles[UserRole.CHAIRPERSON],
            total_eligible_members=10,
            votes_in_favor=8,
            reason="Amended joining entry share to 600,000.",
        )
        account = ensure_entry_share_schedule(
            self.joining_member, as_of_date=date(2026, 1, 31)
        )
        self.assertEqual(account.total_required, Decimal("600000.00"))
        self.assertEqual(account.balance_required, Decimal("400000.00"))
        inst1 = account.installments.get(installment_number=1)
        self.assertEqual(inst1.amount_due, Decimal("80000.00"))


class MonthlyShareWelfarePenaltyAndFlagTests(ContributionsBaseTestCase):
    """Tests for monthly 15k share, 1.5k welfare, automatic 2k penalty, and 3-month missed flag."""

    def test_on_time_payment_before_month_end_incurs_no_penalty(self):
        treasurer = self.roles[UserRole.TREASURER]
        ensure_monthly_obligations(2026, 1, member=self.founding_member)

        # Pay full 15,000 share + 1,500 welfare on Jan 31 (before month end expires)
        record_contribution_payment(
            member=self.founding_member,
            recorded_by=treasurer,
            payment_date=date(2026, 1, 31),
            period_year=2026,
            period_month=1,
            monthly_share_amount=Decimal("15000.00"),
            welfare_amount=Decimal("1500.00"),
        )
        result = process_month_end_defaults(as_of_date=date(2026, 2, 1), recorded_by=treasurer)
        self.assertEqual(result["penalties_applied"], 0)

        obs = MonthlyShareContribution.objects.get(
            member=self.founding_member, year=2026, month=1
        )
        welf = WelfareContribution.objects.get(
            member=self.founding_member, year=2026, month=1
        )
        self.assertEqual(obs.status, MonthlyShareStatus.PAID)
        self.assertEqual(obs.penalty_amount, Decimal("0.00"))
        self.assertEqual(welf.status, WelfareStatus.PAID)

    def test_automatic_2000_penalty_after_month_end_and_idempotency(self):
        treasurer = self.roles[UserRole.TREASURER]
        ensure_monthly_obligations(2026, 1, member=self.founding_member)

        # Partial payment of 10,000 before month end still defaults after Jan 31
        record_contribution_payment(
            member=self.founding_member,
            recorded_by=treasurer,
            payment_date=date(2026, 1, 20),
            period_year=2026,
            period_month=1,
            monthly_share_amount=Decimal("10000.00"),
        )

        # Still inside Jan 31 -> NO penalty yet
        res_before = process_month_end_defaults(as_of_date=date(2026, 1, 31))
        self.assertEqual(res_before["penalties_applied"], 0)

        # Feb 1 -> Past month end -> Automatic Ksh 2,000 penalty assessed
        res_after = process_month_end_defaults(as_of_date=date(2026, 2, 1))
        self.assertEqual(res_after["penalties_applied"], 1)

        obs = MonthlyShareContribution.objects.get(
            member=self.founding_member, year=2026, month=1
        )
        self.assertEqual(obs.status, MonthlyShareStatus.DEFAULTED)
        self.assertEqual(obs.penalty_amount, Decimal("2000.00"))
        self.assertEqual(obs.share_arrears, Decimal("5000.00"))
        self.assertEqual(obs.penalty_arrears, Decimal("2000.00"))
        self.assertEqual(obs.total_arrears, Decimal("7000.00"))

        # Re-running month-end check MUST be idempotent (no duplicate penalty!)
        res_repeat = process_month_end_defaults(as_of_date=date(2026, 2, 15))
        self.assertEqual(res_repeat["penalties_applied"], 0)
        self.assertEqual(
            MemberLedgerEntry.objects.filter(
                member=self.founding_member,
                entry_type=LedgerEntryType.DEFAULT_PENALTY_CHARGE,
            ).count(),
            1,
        )

        # Paying the 2,000 penalty settles penalty arrears without inflating Share Capital
        record_contribution_payment(
            member=self.founding_member,
            recorded_by=treasurer,
            payment_date=date(2026, 2, 5),
            period_year=2026,
            period_month=1,
            penalty_amount=Decimal("2000.00"),
        )
        obs.refresh_from_db()
        self.assertEqual(obs.penalty_arrears, Decimal("0.00"))
        self.assertEqual(get_member_total_shares(self.founding_member), Decimal("10000.00"))

    def test_automatic_flag_raised_when_3_months_missed_and_auto_resolved(self):
        treasurer = self.roles[UserRole.TREASURER]
        for month in (1, 2, 3):
            ensure_monthly_obligations(2026, month, member=self.founding_member)

        # After 2 months missed (evaluated Mar 1) -> NO 3-month flag yet
        process_month_end_defaults(as_of_date=date(2026, 3, 1))
        self.assertFalse(
            MembershipDefaultFlag.objects.filter(
                member=self.founding_member, is_active=True
            ).exists()
        )

        # After 3rd month missed (evaluated Apr 1 via management command) -> Flag raised!
        out = StringIO()
        call_command("assess_contribution_defaults", as_of="2026-04-01", stdout=out)
        flag = MembershipDefaultFlag.objects.get(
            member=self.founding_member, is_active=True
        )
        self.assertEqual(flag.missed_months_count, 3)
        self.assertEqual(flag.missed_periods, "2026-01, 2026-02, 2026-03")
        self.assertEqual(flag.total_share_arrears, Decimal("45000.00"))
        self.assertEqual(flag.total_penalty_arrears, Decimal("6000.00"))

        # Valid reason excuse on March drops unexcused missed count to 2 -> auto-resolves flag
        march_obs = MonthlyShareContribution.objects.get(
            member=self.founding_member, year=2026, month=3
        )
        excuse_monthly_share_obligation(
            obligation=march_obs,
            excuse_note="Hospitalization approved by Chairperson.",
            excused_by=self.roles[UserRole.SECRETARY],
            as_of_date=date(2026, 4, 2),
        )
        flag.refresh_from_db()
        self.assertFalse(flag.is_active)
        self.assertIsNotNone(flag.resolved_at)
        march_obs.refresh_from_db()
        self.assertEqual(march_obs.status, MonthlyShareStatus.EXCUSED)
        self.assertEqual(march_obs.penalty_arrears, Decimal("0.00"))

        # Verify payment-based auto-resolution too (add April missed to re-trigger 3 missed: Jan, Feb, Apr)
        ensure_monthly_obligations(2026, 4, member=self.founding_member)
        process_month_end_defaults(as_of_date=date(2026, 5, 1))
        new_flag = MembershipDefaultFlag.objects.get(
            member=self.founding_member, is_active=True
        )
        self.assertEqual(new_flag.missed_months_count, 3)

        # Paying Jan share in full reduces missed count to 2 -> auto-resolves flag
        record_contribution_payment(
            member=self.founding_member,
            recorded_by=treasurer,
            payment_date=date(2026, 5, 5),
            period_year=2026,
            period_month=1,
            monthly_share_amount=Decimal("15000.00"),
        )
        new_flag.refresh_from_db()
        self.assertFalse(new_flag.is_active)


class BackdatedSharesCalculationTests(ContributionsBaseTestCase):
    """Tests for member share totals and 'shares backdated three months' used by loans."""

    def test_backdated_three_months_boundary_and_exclusion_of_welfare_and_penalties(self):
        treasurer = self.roles[UserRole.TREASURER]

        # 1. Jan 31: 200,000 deposit + 1,500 welfare (welfare MUST NOT count as shares)
        record_contribution_payment(
            member=self.joining_member,
            recorded_by=treasurer,
            payment_date=date(2026, 1, 31),
            period_year=2026,
            period_month=1,
            entry_share_amount=Decimal("200000.00"),
            welfare_amount=Decimal("1500.00"),
        )
        # 2. Feb 20: 60,000 entry installment + 15,000 monthly share
        record_contribution_payment(
            member=self.joining_member,
            recorded_by=treasurer,
            payment_date=date(2026, 2, 20),
            period_year=2026,
            period_month=2,
            entry_share_amount=Decimal("60000.00"),
            monthly_share_amount=Decimal("15000.00"),
        )
        # 3. Mar 15 (EXACT 3-month cutoff for Jun 15 -> MUST BE INCLUDED): 15,000 monthly share
        record_contribution_payment(
            member=self.joining_member,
            recorded_by=treasurer,
            payment_date=date(2026, 3, 15),
            period_year=2026,
            period_month=3,
            monthly_share_amount=Decimal("15000.00"),
        )
        # 4. Mar 16 (1 day AFTER cutoff -> MUST BE EXCLUDED from Jun 15 backdated total): 60,000 entry
        record_contribution_payment(
            member=self.joining_member,
            recorded_by=treasurer,
            payment_date=date(2026, 3, 16),
            entry_share_amount=Decimal("60000.00"),
        )
        # 5. May 10 (within last 3 months -> EXCLUDED): 15,000 monthly share
        record_contribution_payment(
            member=self.joining_member,
            recorded_by=treasurer,
            payment_date=date(2026, 5, 10),
            period_year=2026,
            period_month=5,
            monthly_share_amount=Decimal("15000.00"),
        )

        # Total shares = 200k + 60k + 15k + 15k + 60k + 15k = 365,000.00 (excludes 1,500 welfare)
        self.assertEqual(
            get_member_total_shares(self.joining_member), Decimal("365000.00")
        )

        # Backdated 3 months from 2026-06-15 -> cutoff 2026-03-15 -> 200k + 60k + 15k + 15k = 290,000.00
        self.assertEqual(
            get_member_shares_backdated_three_months(
                self.joining_member, as_of_date=date(2026, 6, 15)
            ),
            Decimal("290000.00"),
        )

        # Month-end clamping test: 2026-05-31 minus 3 months = 2026-02-28 -> 200k + 60k + 15k = 275,000.00
        self.assertEqual(
            get_member_shares_backdated_three_months(
                self.joining_member, as_of_date=date(2026, 5, 31)
            ),
            Decimal("275000.00"),
        )

        # Signed share adjustment (e.g., AGM loan arrears deduction) before cutoff reduces balance
        MemberLedgerEntry.objects.create(
            member=self.joining_member,
            entry_type=LedgerEntryType.SHARE_ADJUSTMENT,
            amount=Decimal("-25000.00"),
            transaction_date=date(2026, 3, 1),
            recorded_by=treasurer,
            description="Test AGM loan arrears deduction",
        )
        self.assertEqual(
            get_member_shares_backdated_three_months(
                self.joining_member, as_of_date=date(2026, 6, 15)
            ),
            Decimal("265000.00"),
        )

        # Group totals keep shares and welfare strictly separated
        totals = get_group_contributions_totals(as_of_date=date(2026, 6, 15))
        self.assertEqual(totals["total_share_capital"], Decimal("340000.00"))
        self.assertEqual(totals["total_welfare_collected"], Decimal("1500.00"))


class ReceiptsPDFAndRBACViewsTests(ContributionsBaseTestCase):
    """Tests for numbered PDF receipts, Treasurer-only money recording, and ledger/arrears views."""

    def test_only_treasurer_can_record_money_in_service_and_view(self):
        record_url = reverse("contributions:record_payment")

        for role_value, user in self.roles.items():
            self.client.force_login(user)
            if role_value == UserRole.TREASURER:
                self.assertEqual(self.client.get(record_url).status_code, 200)
            else:
                self.assertEqual(
                    self.client.get(record_url).status_code,
                    403,
                    f"Role {role_value} should be forbidden from recording payments.",
                )
                with self.assertRaises(PermissionDenied):
                    record_contribution_payment(
                        member=self.founding_member,
                        recorded_by=user,
                        payment_date=date(2026, 5, 10),
                        monthly_share_amount=Decimal("15000.00"),
                    )

    def test_numbered_receipts_and_printable_pdf_generation(self):
        treasurer = self.roles[UserRole.TREASURER]
        r1 = record_contribution_payment(
            member=self.founding_member,
            recorded_by=treasurer,
            payment_date=date(2026, 5, 5),
            payment_method=PaymentMethod.MPESA,
            payment_reference="UD51XYZ999",
            period_year=2026,
            period_month=5,
            monthly_share_amount=Decimal("15000.00"),
            welfare_amount=Decimal("1500.00"),
        )
        r2 = record_contribution_payment(
            member=self.joining_member,
            recorded_by=treasurer,
            payment_date=date(2026, 5, 6),
            entry_share_amount=Decimal("200000.00"),
        )
        r_next_year = record_contribution_payment(
            member=self.founding_member,
            recorded_by=treasurer,
            payment_date=date(2027, 1, 10),
            period_year=2027,
            period_month=1,
            monthly_share_amount=Decimal("15000.00"),
        )

        self.assertEqual(r1.receipt_number, "G10-RCT-2026-0001")
        self.assertEqual(r2.receipt_number, "G10-RCT-2026-0002")
        self.assertEqual(r_next_year.receipt_number, "G10-RCT-2027-0001")
        self.assertEqual(r1.total_amount, Decimal("16500.00"))

        pdf_url = reverse("contributions:receipt_pdf", kwargs={"pk": r1.pk})
        detail_url = reverse("contributions:receipt_detail", kwargs={"pk": r1.pk})

        # Treasurer & owning member CAN open receipt detail and genuine PDF
        for user in (treasurer, self.roles[UserRole.MEMBER], self.roles[UserRole.AUDITOR]):
            self.client.force_login(user)
            self.assertEqual(self.client.get(detail_url).status_code, 200)
            pdf_resp = self.client.get(pdf_url)
            self.assertEqual(pdf_resp.status_code, 200)
            self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
            self.assertIn("G10-RCT-2026-0001.pdf", pdf_resp["Content-Disposition"])
            self.assertTrue(pdf_resp.content.startswith(b"%PDF-"))

        # Other ordinary member & Chief Whip -> 403 Forbidden
        for denied in (self.other_member_user, self.roles[UserRole.CHIEF_WHIP]):
            self.client.force_login(denied)
            self.assertEqual(self.client.get(detail_url).status_code, 403)
            self.assertEqual(self.client.get(pdf_url).status_code, 403)

    def test_treasurer_post_payment_updates_ledger_statement_and_dashboard(self):
        treasurer = self.roles[UserRole.TREASURER]
        self.client.force_login(treasurer)

        resp = self.client.post(
            reverse("contributions:record_payment"),
            {
                "member": self.founding_member.pk,
                "payment_date": "2026-02-15",
                "payment_method": PaymentMethod.BANK_DEPOSIT,
                "payment_reference": "IM-KITALE-881",
                "period_year": 2026,
                "period_month": 2,
                "entry_share_amount": "50000.00",
                "monthly_share_amount": "15000.00",
                "welfare_amount": "1500.00",
                "penalty_amount": "0.00",
                "notes": "Paid at I&M Kitale",
            },
        )
        receipt = ContributionReceipt.objects.get(payment_reference="IM-KITALE-881")
        self.assertRedirects(resp, receipt.get_absolute_url())
        self.assertEqual(receipt.total_amount, Decimal("66500.00"))

        # Member Ledger shows 65,000 shares + 1,500 welfare + receipt number
        ledger_resp = self.client.get(
            reverse("contributions:member_ledger", kwargs={"member_pk": self.founding_member.pk})
        )
        self.assertEqual(ledger_resp.status_code, 200)
        self.assertContains(ledger_resp, "65,000.00")
        self.assertContains(ledger_resp, receipt.receipt_number)

        # Member Statement shows live 65,000.00 share balance
        stmt_resp = self.client.get(
            reverse("members:statement", kwargs={"pk": self.founding_member.pk})
        )
        self.assertEqual(stmt_resp.status_code, 200)
        self.assertContains(stmt_resp, "65,000.00")

        # Main Dashboard shows live 65,000.00 share capital and 1,500.00 welfare
        dash_resp = self.client.get(reverse("dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, "65,000.00")
        self.assertContains(dash_resp, "1,500.00")

        # Arrears dashboard accessible to Treasurer & Auditor, forbidden to ordinary member
        self.assertEqual(self.client.get(reverse("contributions:arrears")).status_code, 200)
        self.client.force_login(self.roles[UserRole.MEMBER])
        self.assertEqual(self.client.get(reverse("contributions:arrears")).status_code, 403)
