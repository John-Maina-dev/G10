"""
Comprehensive tests for the G-10 Welfare module:
- Monthly Ksh 1,500 welfare levy collection (Treasurer-only, unified receipt & ledger, excluded from shares)
- All 6 constitutional welfare benefit categories dynamically read from ConstitutionSetting
- Interim Welfare Committee formation, assignment & dissolution (Chairperson-only)
- Claim approval RBAC (Chairperson, Secretary, or appointed active committee member)
- Treasurer-only payout & mandatory refund tracking until 100% repaid
- Worked Welfare Fund Balance & Reconciliation Report (including historical as_of_date)
- Live Dashboard KPI & Member Statement integration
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
    PaymentMethod,
    WelfareContribution,
)
from contributions.services import (
    ensure_monthly_obligations,
    get_member_total_shares,
)
from core.constants import ConstitutionKey
from core.models import ConstitutionSetting, Notification
from core.services import invalidate_constitution_cache
from members.models import Member, MemberStatus, MembershipType
from welfare.models import (
    CommitteeRole,
    InterimWelfareCommittee,
    WelfareClaim,
    WelfareClaimStatus,
    WelfareEventType,
)
from welfare.services import (
    approve_welfare_claim,
    assign_interim_committee_to_claim,
    disburse_welfare_claim,
    dissolve_interim_welfare_committee,
    form_interim_welfare_committee,
    get_welfare_entitlement_amount,
    get_welfare_fund_balance_report,
    record_monthly_welfare_contribution,
    record_welfare_refund,
    reject_welfare_claim,
    submit_welfare_claim,
)


class WelfareTestBase(TestCase):
    """Shared fixtures for all 7 G-10 constitutional roles and linked Member profiles."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "G10WelfarePass2026!"

        cls.chairperson = User.objects.create_user(
            email="chair.wlf@g10.test",
            phone_number="+254710100001",
            password=cls.password,
            first_name="Grace",
            last_name="Chair",
            role=UserRole.CHAIRPERSON,
            account_status="ACTIVE",
        )
        cls.secretary = User.objects.create_user(
            email="sec.wlf@g10.test",
            phone_number="+254710100002",
            password=cls.password,
            first_name="Samuel",
            last_name="Secretary",
            role=UserRole.SECRETARY,
            account_status="ACTIVE",
        )
        cls.treasurer = User.objects.create_user(
            email="treas.wlf@g10.test",
            phone_number="+254710100003",
            password=cls.password,
            first_name="Beatrice",
            last_name="Treasurer",
            role=UserRole.TREASURER,
            account_status="ACTIVE",
        )
        cls.chief_whip = User.objects.create_user(
            email="whip.wlf@g10.test",
            phone_number="+254710100004",
            password=cls.password,
            first_name="David",
            last_name="Whip",
            role=UserRole.CHIEF_WHIP,
            account_status="ACTIVE",
        )
        cls.auditor = User.objects.create_user(
            email="aud.wlf@g10.test",
            phone_number="+254710100005",
            password=cls.password,
            first_name="Ruth",
            last_name="Auditor",
            role=UserRole.AUDITOR,
            account_status="ACTIVE",
        )
        cls.admin_user = User.objects.create_user(
            email="admin.wlf@g10.test",
            phone_number="+254710100006",
            password=cls.password,
            first_name="Peter",
            last_name="Admin",
            role=UserRole.SYSTEM_ADMIN,
            account_status="ACTIVE",
        )
        cls.member1_user = User.objects.create_user(
            email="mem1.wlf@g10.test",
            phone_number="+254710100007",
            password=cls.password,
            first_name="Joseph",
            last_name="Wanyonyi",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )
        cls.member2_user = User.objects.create_user(
            email="mem2.wlf@g10.test",
            phone_number="+254710100008",
            password=cls.password,
            first_name="Esther",
            last_name="Nekesa",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )

        cls.member1 = Member.objects.create(
            user=cls.member1_user,
            full_name="Joseph Wanyonyi",
            id_number="30100001",
            phone="+254710100007",
            email="mem1.wlf@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.member2 = Member.objects.create(
            user=cls.member2_user,
            full_name="Esther Nekesa",
            id_number="30100002",
            phone="+254710100008",
            email="mem2.wlf@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )

    def setUp(self):
        invalidate_constitution_cache()

    def tearDown(self):
        invalidate_constitution_cache()


class MonthlyWelfareContributionTests(WelfareTestBase):
    """Tests for Ksh 1,500 monthly welfare levy collection and Treasurer-only RBAC."""

    def test_monthly_welfare_defaults_to_1500_from_settings_and_excludes_from_shares(self):
        receipt = record_monthly_welfare_contribution(
            member=self.member1,
            recorded_by=self.treasurer,
            year=2026,
            month=3,
            payment_date=date(2026, 3, 15),
            payment_method=PaymentMethod.MPESA,
            payment_reference="MPESA-WLF-001",
        )

        self.assertEqual(receipt.total_amount, Decimal("1500.00"))
        self.assertTrue(receipt.receipt_number.startswith("G10-RCT-2026-"))

        obligation = WelfareContribution.objects.get(member=self.member1, year=2026, month=3)
        self.assertEqual(obligation.amount_due, Decimal("1500.00"))
        self.assertEqual(obligation.amount_paid, Decimal("1500.00"))
        self.assertEqual(obligation.arrears_amount, Decimal("0.00"))

        # Must post a WELFARE ledger entry and strictly NOT inflate member share capital
        self.assertTrue(
            MemberLedgerEntry.objects.filter(
                member=self.member1,
                entry_type=LedgerEntryType.WELFARE,
                amount=Decimal("1500.00"),
                receipt=receipt,
            ).exists()
        )
        self.assertEqual(get_member_total_shares(self.member1), Decimal("0.00"))

    def test_only_treasurer_can_record_monthly_welfare_service_and_view(self):
        url = reverse("welfare:record_monthly")
        non_treasurers = [
            self.chairperson,
            self.secretary,
            self.chief_whip,
            self.auditor,
            self.admin_user,
            self.member1_user,
        ]
        for user in non_treasurers:
            with self.assertRaises(PermissionDenied):
                record_monthly_welfare_contribution(
                    member=self.member1,
                    recorded_by=user,
                    year=2026,
                    month=4,
                )
            self.client.force_login(user)
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 403, f"Expected 403 for {user.role}")

        # Treasurer succeeds via GET & POST
        self.client.force_login(self.treasurer)
        self.assertEqual(self.client.get(url).status_code, 200)
        post_resp = self.client.post(
            url,
            data={
                "member": self.member1.pk,
                "year": 2026,
                "month": 4,
                "amount": "1500.00",
                "payment_date": "2026-04-12",
                "payment_method": PaymentMethod.BANK_DEPOSIT,
                "payment_reference": "IM-WLF-04",
            },
        )
        self.assertEqual(post_resp.status_code, 302)
        self.assertIn("/contributions/receipts/", post_resp["Location"])

    def test_monthly_welfare_adapts_after_two_thirds_constitutional_amendment(self):
        setting = ConstitutionSetting.objects.get(key=ConstitutionKey.MONTHLY_WELFARE_CONTRIBUTION)
        setting.amend(
            new_value="2000.00",
            meeting_reference="2026 Special General Meeting",
            amendment_date=date(2026, 2, 1),
            total_eligible_members=10,
            votes_in_favor=8,
            approved_by=self.chairperson,
            reason="Raise monthly welfare levy to Ksh 2,000.",
        )

        receipt = record_monthly_welfare_contribution(
            member=self.member2,
            recorded_by=self.treasurer,
            year=2026,
            month=5,
            payment_date=date(2026, 5, 10),
        )
        self.assertEqual(receipt.total_amount, Decimal("2000.00"))


class WelfareBenefitRatesAndClaimSubmissionTests(WelfareTestBase):
    """Verify all 6 constitutional benefit tiers, dynamic amendment adaptation, and claim privacy."""

    def test_all_six_benefit_categories_read_dynamically_from_constitution(self):
        expected = {
            WelfareEventType.SICK_MEMBER: Decimal("100000.00"),
            WelfareEventType.SICK_SPOUSE: Decimal("50000.00"),
            WelfareEventType.DEATH_MEMBER: Decimal("150000.00"),
            WelfareEventType.DEATH_SPOUSE: Decimal("100000.00"),
            WelfareEventType.DEATH_PARENT: Decimal("100000.00"),
            WelfareEventType.DEATH_CHILD: Decimal("100000.00"),
        }
        for event_type, expected_amount in expected.items():
            self.assertEqual(get_welfare_entitlement_amount(event_type), expected_amount)

        # Submit a claim before amendment -> snapshots 100,000.00
        claim_before = submit_welfare_claim(
            member=self.member1,
            event_type=WelfareEventType.SICK_MEMBER,
            beneficiary_name="Joseph Wanyonyi",
            beneficiary_relationship="Self",
            event_date=date(2026, 3, 1),
            hospital_or_facility="Kitale County Referral Hospital",
            description="Admitted for surgery.",
            submitted_by=self.member1_user,
        )
        self.assertEqual(claim_before.entitled_amount, Decimal("100000.00"))

        # Amend sick member payout to 120,000.00 via 2/3 majority
        setting = ConstitutionSetting.objects.get(key=ConstitutionKey.WELFARE_SICK_MEMBER_PAYOUT)
        setting.amend(
            new_value="120000.00",
            meeting_reference="2026 AGM",
            amendment_date=date(2026, 3, 5),
            total_eligible_members=10,
            votes_in_favor=7,
            approved_by=self.chairperson,
            reason="Adjust sick member benefit for medical inflation.",
        )

        claim_after = submit_welfare_claim(
            member=self.member2,
            event_type=WelfareEventType.SICK_MEMBER,
            beneficiary_name="Esther Nekesa",
            event_date=date(2026, 3, 10),
            description="Admitted 4 days.",
            submitted_by=self.member2_user,
        )
        self.assertEqual(claim_after.entitled_amount, Decimal("120000.00"))
        # Earlier claim keeps its original snapshotted entitlement
        claim_before.refresh_from_db()
        self.assertEqual(claim_before.entitled_amount, Decimal("100000.00"))

    def test_death_of_member_claim_allowed_for_deceased_member_only(self):
        deceased_member = Member.objects.create(
            full_name="Late John Wafula",
            id_number="30100099",
            phone="+254710100099",
            email="late.john@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.DECEASED,
        )
        # Sick claim for deceased member must fail
        with self.assertRaises(ValidationError):
            submit_welfare_claim(
                member=deceased_member,
                event_type=WelfareEventType.SICK_MEMBER,
                beneficiary_name="Family",
                event_date=date(2026, 4, 1),
                description="Invalid sick claim.",
                submitted_by=self.secretary,
            )

        # Death of member claim for deceased member succeeds at Ksh 150,000.00
        claim = submit_welfare_claim(
            member=deceased_member,
            event_type=WelfareEventType.DEATH_MEMBER,
            beneficiary_name="Mary Wafula (Spouse / Next of Kin)",
            beneficiary_relationship="Spouse",
            event_date=date(2026, 4, 1),
            description="Bereavement payout to family.",
            submitted_by=self.secretary,
        )
        self.assertEqual(claim.entitled_amount, Decimal("150000.00"))
        self.assertEqual(claim.status, WelfareClaimStatus.SUBMITTED)

    def test_ordinary_member_claim_submission_and_privacy_isolation(self):
        self.client.force_login(self.member1_user)
        resp = self.client.post(
            reverse("welfare:claim_create"),
            data={
                "member": self.member1.pk,
                "event_type": WelfareEventType.SICK_SPOUSE,
                "beneficiary_name": "Jane Wanyonyi",
                "beneficiary_relationship": "Spouse",
                "event_date": "2026-04-02",
                "hospital_or_facility": "Cherangany Nursing Home",
                "description": "Admitted for treatment.",
            },
        )
        self.assertEqual(resp.status_code, 302)
        claim = WelfareClaim.objects.get(member=self.member1)
        self.assertEqual(claim.entitled_amount, Decimal("50000.00"))

        # Own member can view their claim
        self.assertEqual(self.client.get(claim.get_absolute_url()).status_code, 200)

        # Unrelated ordinary member cannot view member1's claim
        self.client.force_login(self.member2_user)
        self.assertEqual(self.client.get(claim.get_absolute_url()).status_code, 403)


class InterimWelfareCommitteeAndApprovalRBACTests(WelfareTestBase):
    """Verify Chairperson-only committee powers and committee approval workflow."""

    def test_only_chairperson_can_form_assign_and_dissolve_interim_committee(self):
        create_url = reverse("welfare:committee_create")
        non_chairs = [
            self.secretary,
            self.treasurer,
            self.chief_whip,
            self.auditor,
            self.admin_user,
            self.member1_user,
        ]
        for user in non_chairs:
            with self.assertRaises(PermissionDenied):
                form_interim_welfare_committee(
                    name="Unauthorized Committee",
                    formed_by=user,
                    members_with_roles=[(self.member1, CommitteeRole.CHAIR)],
                )
            self.client.force_login(user)
            self.assertEqual(self.client.get(create_url).status_code, 403)

        # Chairperson forms committee via view
        self.client.force_login(self.chairperson)
        self.assertEqual(self.client.get(create_url).status_code, 200)
        resp = self.client.post(
            create_url,
            data={
                "name": "2026 Bereavement & Welfare Committee",
                "mandate": "Verify hospital and bereavement claims promptly.",
                "formed_date": "2026-04-01",
                "chair_member": self.member2.pk,
                "additional_members": [self.member1.pk],
            },
        )
        self.assertEqual(resp.status_code, 302)
        committee = InterimWelfareCommittee.objects.get(name="2026 Bereavement & Welfare Committee")
        self.assertTrue(committee.is_active)
        self.assertEqual(committee.memberships.count(), 2)

        # Appointed members received in-app notifications
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.member2_user, title__icontains=committee.committee_code
            ).exists()
        )

        # Non-chairperson cannot dissolve
        dissolve_url = reverse("welfare:committee_dissolve", kwargs={"pk": committee.pk})
        self.client.force_login(self.secretary)
        self.assertEqual(self.client.post(dissolve_url).status_code, 403)
        with self.assertRaises(PermissionDenied):
            dissolve_interim_welfare_committee(committee=committee, dissolved_by=self.treasurer)

        # Chairperson dissolves cleanly
        self.client.force_login(self.chairperson)
        self.assertEqual(self.client.post(dissolve_url).status_code, 302)
        committee.refresh_from_db()
        self.assertFalse(committee.is_active)
        self.assertIsNotNone(committee.dissolved_date)

    def test_assigned_committee_member_can_approve_while_non_committee_member_cannot(self):
        claim = submit_welfare_claim(
            member=self.member1,
            event_type=WelfareEventType.DEATH_PARENT,
            beneficiary_name="Joseph Wanyonyi",
            beneficiary_relationship="Son",
            event_date=date(2026, 4, 5),
            description="Passing of member's parent.",
            submitted_by=self.member1_user,
        )
        self.assertEqual(claim.entitled_amount, Decimal("100000.00"))

        committee = form_interim_welfare_committee(
            name="April 2026 Interim Welfare Team",
            formed_by=self.chairperson,
            members_with_roles=[(self.member2, CommitteeRole.CHAIR)],
            formed_date=date(2026, 4, 5),
        )

        # Before assignment, member2 cannot approve
        with self.assertRaises(PermissionDenied):
            approve_welfare_claim(claim=claim, approved_by=self.member2_user)

        # Chairperson assigns committee -> moves claim to UNDER_REVIEW
        assign_interim_committee_to_claim(
            claim=claim,
            committee=committee,
            assigned_by=self.chairperson,
        )
        self.assertEqual(claim.status, WelfareClaimStatus.UNDER_REVIEW)

        # Non-committee ordinary member, Treasurer, and Chief Whip still cannot approve
        decision_url = reverse("welfare:claim_decision", kwargs={"pk": claim.pk})
        for denied_user in (self.member1_user, self.treasurer, self.chief_whip):
            with self.assertRaises(PermissionDenied):
                approve_welfare_claim(claim=claim, approved_by=denied_user)
            self.client.force_login(denied_user)
            self.assertEqual(
                self.client.post(decision_url, {"decision": "APPROVE", "notes": "No"}).status_code,
                403,
            )

        # Appointed committee member (member2) CAN view & approve the assigned claim!
        self.client.force_login(self.member2_user)
        self.assertEqual(self.client.get(claim.get_absolute_url()).status_code, 200)
        resp = self.client.post(
            decision_url,
            data={"decision": "APPROVE", "notes": "Burial permit verified by committee."},
        )
        self.assertEqual(resp.status_code, 302)
        claim.refresh_from_db()
        self.assertEqual(claim.status, WelfareClaimStatus.APPROVED)
        self.assertEqual(claim.approved_by, self.member2_user)

        # Treasurer notified for disbursement
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.treasurer, title__icontains=claim.claim_number
            ).exists()
        )

    def test_rejection_requires_reason_and_blocks_disbursement(self):
        claim = submit_welfare_claim(
            member=self.member1,
            event_type=WelfareEventType.SICK_SPOUSE,
            beneficiary_name="Spouse",
            event_date=date(2026, 4, 6),
            description="Outpatient visit only.",
            submitted_by=self.member1_user,
        )
        with self.assertRaises(ValidationError):
            reject_welfare_claim(claim=claim, rejected_by=self.secretary, rejection_reason="   ")

        reject_welfare_claim(
            claim=claim,
            rejected_by=self.secretary,
            rejection_reason="Constitution requires inpatient admission.",
        )
        self.assertEqual(claim.status, WelfareClaimStatus.REJECTED)

        with self.assertRaises(ValidationError):
            disburse_welfare_claim(claim=claim, disbursed_by=self.treasurer)


class WelfarePayoutRefundAndFundBalanceReportTests(WelfareTestBase):
    """Worked accounting tests for payouts, Treasurer refund tracking, fund report & live dashboard."""

    def test_only_treasurer_can_disburse_and_record_refunds(self):
        claim = submit_welfare_claim(
            member=self.member1,
            event_type=WelfareEventType.SICK_SPOUSE,
            beneficiary_name="Jane Wanyonyi",
            event_date=date(2026, 4, 1),
            description="Admitted 3 nights.",
            submitted_by=self.member1_user,
        )
        approve_welfare_claim(claim=claim, approved_by=self.chairperson)

        disburse_url = reverse("welfare:claim_disburse", kwargs={"pk": claim.pk})
        refund_url = reverse("welfare:claim_refund", kwargs={"pk": claim.pk})

        for user in (
            self.chairperson,
            self.secretary,
            self.chief_whip,
            self.auditor,
            self.admin_user,
            self.member1_user,
        ):
            with self.assertRaises(PermissionDenied):
                disburse_welfare_claim(claim=claim, disbursed_by=user)
            self.client.force_login(user)
            self.assertEqual(
                self.client.post(
                    disburse_url,
                    {"disbursed_date": "2026-04-02", "payout_method": PaymentMethod.EFT},
                ).status_code,
                403,
            )
            self.assertEqual(self.client.get(refund_url).status_code, 403)

        # Treasurer disburses, then non-Treasurer still cannot record refund
        disburse_welfare_claim(claim=claim, disbursed_by=self.treasurer, disbursed_date=date(2026, 4, 2))
        with self.assertRaises(PermissionDenied):
            record_welfare_refund(claim=claim, amount=Decimal("10000.00"), received_by=self.chairperson)

    def test_worked_end_to_end_payout_refund_lifecycle_and_fund_balance_report(self):
        """
        Worked Accounting Example:
        - Collected monthly welfare fund: Ksh 180,000.00 (10 members x 12 months x Ksh 1,500)
          plus 1 unpaid past-due monthly welfare bill of Ksh 1,500.00 (arrears)
        - Disbursed Sick & Admitted Member claim on 2026-04-10: Ksh 100,000.00
          -> Net Cash Balance = 80,000.00 | Refundable Advances = 100,000.00 | Equity = 180,000.00
        - Refund #1 on 2026-05-10: Ksh 40,000.00
          -> Status = REFUNDING (40.00%) | Net Cash = 120,000.00 | Advances = 60,000.00 | Equity = 180,000.00
        - Refund #2 on 2026-06-10 (remitted by member2): Ksh 60,000.00
          -> Status = FULLY_REFUNDED (100.00%) | Net Cash = 180,000.00 | Advances = 0.00 | Equity = 180,000.00
        """
        # Seed Ksh 180,000.00 welfare fund (2 members x Ksh 90,000.00 recorded as WELFARE collections)
        record_monthly_welfare_contribution(
            member=self.member1,
            recorded_by=self.treasurer,
            year=2026,
            month=1,
            amount=Decimal("90000.00"),
            payment_date=date(2026, 1, 20),
        )
        record_monthly_welfare_contribution(
            member=self.member2,
            recorded_by=self.treasurer,
            year=2026,
            month=1,
            amount=Decimal("90000.00"),
            payment_date=date(2026, 1, 20),
        )
        # Create one unpaid past-due February 2026 welfare bill (Ksh 1,500.00 arrears)
        ensure_monthly_obligations(2026, 2, member=self.member1)

        # Submit, approve & disburse Ksh 100,000.00 Sick Member claim on 2026-04-10
        claim = submit_welfare_claim(
            member=self.member1,
            event_type=WelfareEventType.SICK_MEMBER,
            beneficiary_name="Joseph Wanyonyi",
            beneficiary_relationship="Self",
            event_date=date(2026, 4, 8),
            hospital_or_facility="Kitale County Referral Hospital",
            description="Admitted 5 days.",
            submitted_by=self.member1_user,
        )
        approve_welfare_claim(claim=claim, approved_by=self.chairperson)
        disburse_welfare_claim(
            claim=claim,
            disbursed_by=self.treasurer,
            disbursed_date=date(2026, 4, 10),
            payout_method=PaymentMethod.EFT,
            payout_reference="IM-EFT-100K",
        )

        self.assertEqual(claim.status, WelfareClaimStatus.DISBURSED)
        self.assertEqual(claim.disbursed_amount, Decimal("100000.00"))
        self.assertEqual(claim.refund_balance_outstanding, Decimal("100000.00"))
        self.assertIsNotNone(claim.payout_ledger_entry)
        self.assertEqual(claim.payout_ledger_entry.entry_type, LedgerEntryType.WELFARE_PAYOUT)
        # Share capital must remain completely unaffected
        self.assertEqual(get_member_total_shares(self.member1), Decimal("0.00"))

        # Check Fund Balance Report as of 2026-04-15
        rep_apr = get_welfare_fund_balance_report(as_of_date=date(2026, 4, 15))
        self.assertEqual(rep_apr["total_contributions_collected"], Decimal("180000.00"))
        self.assertEqual(rep_apr["total_payouts_disbursed"], Decimal("100000.00"))
        self.assertEqual(rep_apr["total_refunds_received"], Decimal("0.00"))
        self.assertEqual(rep_apr["net_cash_balance"], Decimal("80000.00"))
        self.assertEqual(rep_apr["outstanding_refundable_advances"], Decimal("100000.00"))
        self.assertEqual(rep_apr["total_fund_equity"], Decimal("180000.00"))
        self.assertEqual(rep_apr["monthly_contribution_arrears"], Decimal("1500.00"))

        # Dashboard live KPI & Member Statement check while Ksh 100k advance is outstanding
        self.client.force_login(self.treasurer)
        dash_resp = self.client.get(reverse("dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, "80,000.00")

        stmt_resp = self.client.get(reverse("members:statement", kwargs={"pk": self.member1.pk}))
        self.assertEqual(stmt_resp.status_code, 200)
        self.assertEqual(stmt_resp.context["welfare_summary"]["outstanding_refund"], Decimal("100000.00"))
        self.assertContains(stmt_resp, "100,000.00")

        # Refund #1: Ksh 40,000.00 on 2026-05-10
        ref1 = record_welfare_refund(
            claim=claim,
            amount=Decimal("40000.00"),
            received_by=self.treasurer,
            refund_date=date(2026, 5, 10),
            payment_method=PaymentMethod.BANK_DEPOSIT,
            payment_reference="IM-DEP-40K",
        )
        self.assertTrue(ref1.receipt_number.startswith("G10-WRCT-2026-"))
        self.assertEqual(claim.status, WelfareClaimStatus.REFUNDING)
        self.assertEqual(claim.total_refunded, Decimal("40000.00"))
        self.assertEqual(claim.refund_balance_outstanding, Decimal("60000.00"))
        self.assertEqual(claim.refund_progress_pct, Decimal("40.00"))

        # Overpayment above remaining 60,000.00 rejected
        with self.assertRaises(ValidationError):
            record_welfare_refund(
                claim=claim,
                amount=Decimal("60000.01"),
                received_by=self.treasurer,
                refund_date=date(2026, 5, 11),
            )

        # Historical report as of 2026-04-15 still reflects pre-refund state
        rep_apr_recheck = get_welfare_fund_balance_report(as_of_date=date(2026, 4, 15))
        self.assertEqual(rep_apr_recheck["net_cash_balance"], Decimal("80000.00"))
        self.assertEqual(rep_apr_recheck["total_refunds_received"], Decimal("0.00"))
        sick_row_apr = next(
            r for r in rep_apr_recheck["by_event_type"] if r["event_type"] == WelfareEventType.SICK_MEMBER
        )
        self.assertEqual(sick_row_apr["total_refunded"], Decimal("0.00"))
        self.assertEqual(sick_row_apr["outstanding_refund"], Decimal("100000.00"))

        # Report as of 2026-05-15 reflects Ksh 40k refund
        rep_may = get_welfare_fund_balance_report(as_of_date=date(2026, 5, 15))
        self.assertEqual(rep_may["net_cash_balance"], Decimal("120000.00"))
        self.assertEqual(rep_may["outstanding_refundable_advances"], Decimal("60000.00"))
        self.assertEqual(rep_may["total_fund_equity"], Decimal("180000.00"))

        # Final Refund #2: Ksh 60,000.00 remitted via view by member2 on 2026-06-10
        refund_url = reverse("welfare:claim_refund", kwargs={"pk": claim.pk})
        post_ref = self.client.post(
            refund_url,
            data={
                "payer_member": self.member2.pk,
                "refund_date": "2026-06-10",
                "amount": "60000.00",
                "payment_method": PaymentMethod.MPESA,
                "payment_reference": "MPESA-60K-FINAL",
                "notes": "Final refund clearance.",
            },
        )
        self.assertEqual(post_ref.status_code, 302)
        claim.refresh_from_db()
        self.assertEqual(claim.status, WelfareClaimStatus.FULLY_REFUNDED)
        self.assertTrue(claim.is_refund_complete)
        self.assertEqual(claim.refund_balance_outstanding, Decimal("0.00"))
        self.assertIsNotNone(claim.fully_refunded_at)

        # Further refund on fully refunded claim rejected
        with self.assertRaises(ValidationError):
            record_welfare_refund(
                claim=claim,
                amount=Decimal("100.00"),
                received_by=self.treasurer,
                refund_date=date(2026, 6, 12),
            )

        # Report as of 2026-06-15 reconciles 100% back to Ksh 180,000.00 liquid cash
        rep_jun = get_welfare_fund_balance_report(as_of_date=date(2026, 6, 15))
        self.assertEqual(rep_jun["net_cash_balance"], Decimal("180000.00"))
        self.assertEqual(rep_jun["outstanding_refundable_advances"], Decimal("0.00"))
        self.assertEqual(rep_jun["total_fund_equity"], Decimal("180000.00"))
        self.assertEqual(len(rep_jun["unrefunded_claims"]), 0)

        # Share capital of both members remained 0.00 throughout all welfare payouts & refunds
        self.assertEqual(get_member_total_shares(self.member1), Decimal("0.00"))
        self.assertEqual(get_member_total_shares(self.member2), Decimal("0.00"))

    def test_welfare_fund_report_view_rbac(self):
        report_url = reverse("welfare:fund_report")
        for allowed_user in (
            self.treasurer,
            self.auditor,
            self.chairperson,
            self.secretary,
            self.admin_user,
        ):
            self.client.force_login(allowed_user)
            resp = self.client.get(report_url)
            self.assertEqual(resp.status_code, 200, f"Expected 200 for {allowed_user.role}")
            self.assertContains(resp, "Welfare Fund Balance &amp; Reconciliation Report")

        for denied_user in (self.member1_user, self.chief_whip):
            self.client.force_login(denied_user)
            resp = self.client.get(report_url)
            self.assertEqual(resp.status_code, 403, f"Expected 403 for {denied_user.role}")
