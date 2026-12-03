"""Tests for versioned ConstitutionSetting rules, 2/3 amendment enforcement, and dynamic propagation."""

from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import User, UserRole
from core.constants import CONSTITUTION_DEFAULTS, ConstitutionKey, GROUP_FORMATION_DATE
from core.models import (
    ChangeType,
    ConstitutionSetting,
    ConstitutionSettingHistory,
    check_two_thirds_majority,
    minimum_two_thirds_votes,
)
from core.services import (
    get_decimal_setting,
    get_int_setting,
    get_rate_fraction,
    get_text_setting,
    invalidate_constitution_cache,
    seed_constitution_settings,
)
from members.models import Member, MembershipType


class ConstitutionTestCase(TestCase):
    """Base TestCase clearing the constitution cache around rolled-back test transactions."""

    def setUp(self):
        super().setUp()
        invalidate_constitution_cache()

    def tearDown(self):
        invalidate_constitution_cache()
        super().tearDown()


class ConstitutionSeedAndReadersTests(ConstitutionTestCase):
    """Verify every constitutional default is seeded accurately and read with typed precision."""

    def test_all_constitutional_defaults_are_seeded_with_initial_history(self):
        self.assertEqual(ConstitutionSetting.objects.count(), len(CONSTITUTION_DEFAULTS))

        # Spot-check every required constitutional category & rule
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.FOUNDING_ENTRY_SHARE), Decimal("100000.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.JOINING_ENTRY_SHARE), Decimal("500000.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.JOINING_CASH_DEPOSIT), Decimal("200000.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.JOINING_SHARE_BALANCE), Decimal("300000.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION), Decimal("15000.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.MONTHLY_WELFARE_CONTRIBUTION), Decimal("1500.00")
        )

        # Fines
        self.assertEqual(get_decimal_setting(ConstitutionKey.FINE_LATENESS), Decimal("500.00"))
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.FINE_ABSENT_WITH_APOLOGY), Decimal("1000.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.FINE_ABSENT_WITHOUT_APOLOGY), Decimal("2000.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.FINE_DRUNK_AND_DISORDERLY), Decimal("5000.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.FINE_MONTHLY_SHARE_DEFAULT), Decimal("2000.00")
        )

        # Loan rates, penalty, processing fee, caps
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.EMERGENCY_LOAN_INTEREST_PCT), Decimal("2.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.SHORT_TERM_LOAN_INTEREST_PCT), Decimal("6.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.LONG_TERM_LOAN_ANNUAL_INTEREST_PCT),
            Decimal("15.00"),
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.LONG_TERM_LOAN_MONTHLY_INTEREST_PCT),
            Decimal("1.25"),
        )
        self.assertEqual(
            get_rate_fraction(ConstitutionKey.LOAN_LATE_PENALTY_MONTHLY_PCT), Decimal("0.05")
        )
        self.assertEqual(
            get_rate_fraction(ConstitutionKey.LOAN_PROCESSING_FEE_PCT), Decimal("0.005")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.LONG_TERM_UNSECURED_CAP_PCT), Decimal("50.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.TOP_UP_MIN_REPAID_PCT), Decimal("50.00")
        )
        self.assertEqual(get_int_setting(ConstitutionKey.LONG_TERM_LOAN_MAX_MONTHS), 36)

        # Limits, notices, investment 20% cap & 5,000,000 project threshold
        self.assertEqual(get_int_setting(ConstitutionKey.MAX_MEMBER_LIMIT), 10)
        self.assertEqual(get_int_setting(ConstitutionKey.AGM_NOTICE_DAYS), 30)
        self.assertEqual(get_int_setting(ConstitutionKey.RESIGNATION_NOTICE_MONTHS), 3)
        self.assertEqual(
            get_rate_fraction(ConstitutionKey.INVESTMENT_MAX_MEMBER_HOLDING_PCT),
            Decimal("0.20"),
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.INVESTMENT_PROJECT_START_THRESHOLD),
            Decimal("5000000.00"),
        )

        # Welfare payouts
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.WELFARE_SICK_MEMBER_PAYOUT), Decimal("100000.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.WELFARE_SICK_SPOUSE_PAYOUT), Decimal("50000.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.WELFARE_DEATH_MEMBER_PAYOUT), Decimal("150000.00")
        )
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.WELFARE_DEATH_DEPENDENT_PAYOUT),
            Decimal("100000.00"),
        )

        # Meeting schedule & AGM deadline
        self.assertEqual(
            get_text_setting(ConstitutionKey.REGULAR_MEETING_DAY),
            "First Sunday of every month",
        )
        self.assertEqual(
            get_text_setting(ConstitutionKey.AGM_DEADLINE_RULE),
            "No later than 4th week of November",
        )

        # Every seeded rule has a v1 INITIAL_ADOPTION history row dated 28 Apr 2019
        monthly_setting = ConstitutionSetting.objects.get(
            key=ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION
        )
        v1 = monthly_setting.history.get(version=1)
        self.assertEqual(v1.change_type, ChangeType.INITIAL_ADOPTION)
        self.assertEqual(v1.amendment_date, GROUP_FORMATION_DATE)

    def test_seed_command_is_idempotent_and_preserves_amendments(self):
        chair = User.objects.create_user(
            email="chair_seed@g10.or.ke",
            phone_number="0715000001",
            password="Password123!",
            role=UserRole.CHAIRPERSON,
            account_status="ACTIVE",
        )
        setting = ConstitutionSetting.objects.get(
            key=ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION
        )
        setting.amend(
            new_value=Decimal("20000.00"),
            meeting_reference="AGM 2026",
            amendment_date=date(2026, 11, 15),
            approved_by=chair,
            total_eligible_members=10,
            votes_in_favor=8,
            reason="Increased monthly share contribution.",
        )

        out = StringIO()
        call_command("seed_constitution", stdout=out)
        created, _ = seed_constitution_settings()
        self.assertEqual(created, 0)
        # Amended value must NOT be overwritten back to 15,000
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION),
            Decimal("20000.00"),
        )


class TwoThirdsAmendmentLogicTests(ConstitutionTestCase):
    """Verify exact 2/3 majority math, version increment, and immutable history."""

    @classmethod
    def setUpTestData(cls):
        cls.chair = User.objects.create_user(
            email="chair_logic@g10.or.ke",
            phone_number="0715000010",
            password="Password123!",
            first_name="Samuel",
            last_name="Wanyonyi",
            role=UserRole.CHAIRPERSON,
            account_status="ACTIVE",
        )

    def test_exact_two_thirds_integer_math(self):
        # 10 members -> need >= 7
        self.assertEqual(minimum_two_thirds_votes(10), 7)
        self.assertFalse(check_two_thirds_majority(6, 10))
        self.assertTrue(check_two_thirds_majority(7, 10))

        # 9 members -> exact 6
        self.assertEqual(minimum_two_thirds_votes(9), 6)
        self.assertFalse(check_two_thirds_majority(5, 9))
        self.assertTrue(check_two_thirds_majority(6, 9))

        # 12 members -> exact 8
        self.assertEqual(minimum_two_thirds_votes(12), 8)
        self.assertFalse(check_two_thirds_majority(7, 12))
        self.assertTrue(check_two_thirds_majority(8, 12))

    def test_amendment_rejected_below_two_thirds_majority(self):
        setting = ConstitutionSetting.objects.get(key=ConstitutionKey.MAX_MEMBER_LIMIT)
        with self.assertRaises(ValidationError):
            setting.amend(
                new_value=15,
                meeting_reference="Special General Meeting",
                amendment_date=date(2026, 8, 2),
                approved_by=self.chair,
                total_eligible_members=10,
                votes_in_favor=6,
                votes_against=4,
                reason="Proposal to expand membership to 15.",
            )

        setting.refresh_from_db()
        self.assertEqual(setting.raw_value, "10")
        self.assertEqual(setting.version, 1)
        self.assertEqual(setting.history.count(), 1)

    def test_amendment_succeeds_at_two_thirds_and_records_history(self):
        setting = ConstitutionSetting.objects.get(key=ConstitutionKey.MAX_MEMBER_LIMIT)
        history = setting.amend(
            new_value=12,
            meeting_reference="AGM 2026 (Kitale)",
            amendment_date=date(2026, 11, 22),
            approved_by=self.chair,
            approver_names="Chairperson & Secretary — Res #AGM-2026-01",
            total_eligible_members=10,
            votes_in_favor=7,
            votes_against=2,
            votes_abstained=1,
            registrar_approved=True,
            registrar_reference="ROS/G10/2026/09",
            registrar_approval_date=date(2026, 12, 1),
            reason="Approved expansion from 10 to 12 members.",
        )

        self.assertEqual(setting.version, 2)
        self.assertEqual(get_int_setting(ConstitutionKey.MAX_MEMBER_LIMIT), 12)
        self.assertEqual(history.version, 2)
        self.assertEqual(history.previous_value, "10")
        self.assertEqual(history.new_value, "12")
        self.assertEqual(history.meeting_reference, "AGM 2026 (Kitale)")
        self.assertEqual(history.amendment_date, date(2026, 11, 22))
        self.assertEqual(history.approved_by, self.chair)
        self.assertEqual(history.vote_percentage, Decimal("70.00"))
        self.assertTrue(history.meets_two_thirds_rule)

    def test_amendment_rejects_identical_value_or_excess_votes_cast(self):
        setting = ConstitutionSetting.objects.get(key=ConstitutionKey.FINE_LATENESS)

        # Identical value
        with self.assertRaises(ValidationError):
            setting.amend(
                new_value=Decimal("500.00"),
                meeting_reference="AGM 2026",
                amendment_date=date(2026, 11, 22),
                approved_by=self.chair,
                total_eligible_members=10,
                votes_in_favor=8,
            )

        # Total votes cast > eligible members
        with self.assertRaises(ValidationError):
            setting.amend(
                new_value=Decimal("750.00"),
                meeting_reference="AGM 2026",
                amendment_date=date(2026, 11, 22),
                approved_by=self.chair,
                total_eligible_members=10,
                votes_in_favor=8,
                votes_against=3,
            )


class DynamicPropagationAndViewsTests(ConstitutionTestCase):
    """Verify dynamic propagation (no hard-coded amounts) and RBAC on Constitution UI."""

    @classmethod
    def setUpTestData(cls):
        cls.roles = {}
        for idx, (role_value, _) in enumerate(UserRole.choices, start=1):
            cls.roles[role_value] = User.objects.create_user(
                email=f"const_{role_value.lower()}@g10.or.ke",
                phone_number=f"075000000{idx}",
                password="Password123!",
                first_name=role_value.title(),
                last_name="Officer",
                role=role_value,
                account_status="ACTIVE",
            )
        cls.member = Member.objects.create(
            user=cls.roles[UserRole.MEMBER],
            full_name="Beatrice Nekesa",
            id_number="25000001",
            phone="0751000001",
            email="beatrice@g10.or.ke",
            membership_type=MembershipType.JOINING,
        )

    def test_amending_share_amount_propagates_to_member_model_and_pages(self):
        setting = ConstitutionSetting.objects.get(
            key=ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION
        )
        setting.amend(
            new_value=Decimal("18500.00"),
            meeting_reference="AGM 2026",
            amendment_date=date(2026, 11, 22),
            approved_by=self.roles[UserRole.SECRETARY],
            total_eligible_members=10,
            votes_in_favor=9,
            reason="Revised monthly share to Ksh 18,500.",
        )

        # Member model property reads dynamically (not hard-coded 15,000)
        self.assertEqual(self.member.monthly_share_required, Decimal("18500.00"))

        self.client.force_login(self.roles[UserRole.SECRETARY])
        # Dashboard reflects amended monthly share
        dash_resp = self.client.get(reverse("dashboard"))
        self.assertContains(dash_resp, "18,500.00")

        # Member detail reflects amended monthly share
        detail_resp = self.client.get(
            reverse("members:detail", kwargs={"pk": self.member.pk})
        )
        self.assertContains(detail_resp, "18,500.00")

        # Member statement reflects amended monthly share
        stmt_resp = self.client.get(
            reverse("members:statement", kwargs={"pk": self.member.pk})
        )
        self.assertContains(stmt_resp, "18,500.00")

    def test_constitution_view_and_amend_rbac_permissions(self):
        list_url = reverse("core:constitution_list")
        log_url = reverse("core:amendment_log")
        amend_url = reverse(
            "core:constitution_amend",
            kwargs={"key": ConstitutionKey.FINE_LATENESS},
        )
        history_url = reverse(
            "core:constitution_history",
            kwargs={"key": ConstitutionKey.FINE_LATENESS},
        )

        # All 7 roles can view constitution rules and amendment history
        for role_value, user in self.roles.items():
            self.client.force_login(user)
            self.assertEqual(self.client.get(list_url).status_code, 200)
            self.assertEqual(self.client.get(log_url).status_code, 200)
            self.assertEqual(self.client.get(history_url).status_code, 200)

            expected_amend = (
                200
                if role_value
                in {UserRole.CHAIRPERSON, UserRole.SECRETARY, UserRole.SYSTEM_ADMIN}
                else 403
            )
            self.assertEqual(
                self.client.get(amend_url).status_code,
                expected_amend,
                f"Unexpected amend view access for {role_value}",
            )

    def test_amend_form_enforces_two_thirds_and_persists_valid_amendment(self):
        amend_url = reverse(
            "core:constitution_amend",
            kwargs={"key": ConstitutionKey.WELFARE_SICK_MEMBER_PAYOUT},
        )
        self.client.force_login(self.roles[UserRole.CHAIRPERSON])

        # 1. Submit < 2/3 majority -> blocked with form error
        bad_resp = self.client.post(
            amend_url,
            {
                "new_value": "120000.00",
                "meeting_reference": "Special GM 2026",
                "amendment_date": "2026-10-04",
                "total_eligible_members": 10,
                "votes_in_favor": 6,
                "votes_against": 4,
                "votes_abstained": 0,
                "reason": "Increase sick member payout.",
            },
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertContains(bad_resp, "2/3 majority")
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.WELFARE_SICK_MEMBER_PAYOUT),
            Decimal("100000.00"),
        )

        # 2. Submit >= 2/3 majority -> redirects to history and updates active rule
        good_resp = self.client.post(
            amend_url,
            {
                "new_value": "125000.00",
                "meeting_reference": "AGM Nov 2026",
                "amendment_date": "2026-11-22",
                "total_eligible_members": 10,
                "votes_in_favor": 8,
                "votes_against": 2,
                "votes_abstained": 0,
                "approver_names": "Chairperson & Secretary",
                "registrar_approved": "on",
                "registrar_reference": "ROS-2026-11",
                "registrar_approval_date": "2026-12-01",
                "reason": "Adjusted hospital admission benefit for inflation.",
            },
        )
        history_url = reverse(
            "core:constitution_history",
            kwargs={"key": ConstitutionKey.WELFARE_SICK_MEMBER_PAYOUT},
        )
        self.assertRedirects(good_resp, history_url)
        self.assertEqual(
            get_decimal_setting(ConstitutionKey.WELFARE_SICK_MEMBER_PAYOUT),
            Decimal("125000.00"),
        )

        hist_resp = self.client.get(history_url)
        self.assertContains(hist_resp, "AGM Nov 2026")
        self.assertContains(hist_resp, "125,000.00")
        self.assertContains(hist_resp, "8/10")
        self.assertContains(hist_resp, "ROS-2026-11")
