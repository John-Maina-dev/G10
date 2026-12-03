"""
Comprehensive unit and integration tests for G-10 Governance:
- Resignation with 3-month notice via Secretary & 10% exit deduction refund settlement
- Expulsion requiring a verified 2/3 majority vote record & 10% exit deduction
- Automatic loss-of-membership triggers (3 months unpaid monthly shares & 3 consecutive missed regular meetings)
- Death exit: 100% shares less obligations paid to Next of Kin/Trustee + automatic investment share vesting
- Dissolution calculator & plan: proportional shares + proportional investments, AGM-only 2/3 vote & Registrar approval
- Official Member Certificate dual-signed by Chairperson & Secretary with ReportLab Landscape A4 PDF output
"""

from datetime import date
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import User, UserRole
from contributions.models import LedgerEntryType, MemberLedgerEntry
from contributions.services import (
    ensure_monthly_obligations,
    get_member_total_shares,
    record_contribution_payment,
)
from core.services import invalidate_constitution_cache
from finance.models import FineType
from finance.services import raise_fine
from governance.models import (
    AttendanceStatus,
    CertificateStatus,
    DissolutionStatus,
    ExitStatus,
    ExitType,
    MemberCertificate,
    MembershipExit,
)
from governance.pdf import render_member_certificate_pdf
from governance.services import (
    acknowledge_resignation_notice,
    calculate_dissolution_preview,
    calculate_member_exit_refund,
    confirm_automatic_exit,
    create_dissolution_plan,
    create_member_certificate,
    dismiss_exit_record,
    execute_dissolution_plan,
    finalize_resignation_exit,
    record_death_exit,
    record_dissolution_agm_vote,
    record_dissolution_registrar_approval,
    record_expulsion_exit,
    record_regular_meeting_roll_call,
    scan_automatic_exit_triggers,
    settle_membership_exit,
    sign_member_certificate,
    submit_resignation_notice,
)
from investments.models import InvestmentShareVesting, ProjectMemberHolding
from investments.services import (
    create_investment_project,
    record_project_member_contribution,
)
from members.models import Member, MemberStatus, MembershipType, NextOfKin, RelationshipChoices
from welfare.models import WelfareEventType
from welfare.services import (
    approve_welfare_claim,
    disburse_welfare_claim,
    submit_welfare_claim,
)


class GovernanceExitsDissolutionCertificateTests(TestCase):
    """End-to-end constitutional verification of Exits, Refund & Dissolution Calculators, and Certificates."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "G10GovPass2026!"

        cls.chairperson = User.objects.create_user(
            email="chair.gov@g10.test",
            phone_number="+254740100001",
            password=cls.password,
            first_name="Grace",
            last_name="Chair",
            role=UserRole.CHAIRPERSON,
            account_status="ACTIVE",
        )
        cls.secretary = User.objects.create_user(
            email="sec.gov@g10.test",
            phone_number="+254740100002",
            password=cls.password,
            first_name="Samuel",
            last_name="Secretary",
            role=UserRole.SECRETARY,
            account_status="ACTIVE",
        )
        cls.treasurer = User.objects.create_user(
            email="treas.gov@g10.test",
            phone_number="+254740100003",
            password=cls.password,
            first_name="Beatrice",
            last_name="Treasurer",
            role=UserRole.TREASURER,
            account_status="ACTIVE",
        )
        cls.chief_whip = User.objects.create_user(
            email="whip.gov@g10.test",
            phone_number="+254740100004",
            password=cls.password,
            first_name="David",
            last_name="Whip",
            role=UserRole.CHIEF_WHIP,
            account_status="ACTIVE",
        )
        cls.auditor = User.objects.create_user(
            email="aud.gov@g10.test",
            phone_number="+254740100005",
            password=cls.password,
            first_name="Ruth",
            last_name="Auditor",
            role=UserRole.AUDITOR,
            account_status="ACTIVE",
        )
        cls.member1_user = User.objects.create_user(
            email="mem1.gov@g10.test",
            phone_number="+254740100006",
            password=cls.password,
            first_name="Alice",
            last_name="Wanjiku",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )
        cls.member2_user = User.objects.create_user(
            email="mem2.gov@g10.test",
            phone_number="+254740100007",
            password=cls.password,
            first_name="Brian",
            last_name="Barasa",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )

        cls.member1 = Member.objects.create(
            user=cls.member1_user,
            full_name="Alice Wanjiku",
            id_number="33000001",
            phone="+254740100006",
            email="mem1.gov@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.member2 = Member.objects.create(
            user=cls.member2_user,
            full_name="Brian Barasa",
            id_number="33000002",
            phone="+254740100007",
            email="mem2.gov@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.member3 = Member.objects.create(
            full_name="Charles Simiyu",
            id_number="33000003",
            phone="+254740100008",
            email="mem3.gov@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )

    def setUp(self):
        invalidate_constitution_cache()

    def tearDown(self):
        invalidate_constitution_cache()

    def test_resignation_three_month_notice_via_secretary_and_10_percent_refund_settlement(self):
        # Member 1 has Ksh 100,000 shares + Ksh 5,000 unpaid fine
        record_contribution_payment(
            member=self.member1,
            recorded_by=self.treasurer,
            payment_date=date(2026, 1, 15),
            entry_share_amount=Decimal("100000.00"),
        )
        raise_fine(
            member=self.member1,
            fine_type=FineType.DRUNK_AND_DISORDERLY,
            raised_by=self.chief_whip,
            incident_date=date(2026, 2, 1),
        )

        # Issue an active certificate to verify auto-revocation upon exit
        cert = create_member_certificate(member=self.member1, initiated_by=self.chairperson)
        sign_member_certificate(certificate=cert, signer=self.secretary)
        self.assertEqual(cert.status, CertificateStatus.ISSUED)

        # Member submits resignation notice dated 2026-03-01 -> 3-month effective date 2026-06-01
        exit_rec = submit_resignation_notice(
            member=self.member1,
            notice_date=date(2026, 3, 1),
            submitted_by=self.member1_user,
            reason_notes="Relocating abroad.",
        )
        self.assertEqual(exit_rec.status, ExitStatus.NOTICE_PENDING)
        self.assertEqual(exit_rec.required_notice_months, 3)
        self.assertEqual(exit_rec.effective_date, date(2026, 6, 1))
        self.assertIsNone(exit_rec.received_by_secretary)

        # Only Secretary may acknowledge resignation letter
        with self.assertRaises(PermissionDenied):
            acknowledge_resignation_notice(exit_record=exit_rec, secretary_user=self.chairperson)

        # Cannot finalize before Secretary acknowledgement
        with self.assertRaises(ValidationError):
            finalize_resignation_exit(
                exit_record=exit_rec, finalized_by=self.chairperson, as_of_date=date(2026, 6, 5)
            )

        # Secretary acknowledges letter
        acknowledge_resignation_notice(exit_record=exit_rec, secretary_user=self.secretary)
        self.assertEqual(exit_rec.received_by_secretary, self.secretary)

        # Cannot finalize BEFORE 3-month notice elapses (2026-05-31 -> 1 day short!)
        with self.assertRaises(ValidationError):
            finalize_resignation_exit(
                exit_record=exit_rec, finalized_by=self.secretary, as_of_date=date(2026, 5, 31)
            )

        # Finalize on 2026-06-01 -> RESIGNED, 10% deduction (10k), 5k fine -> Net 85,000.00!
        finalize_resignation_exit(
            exit_record=exit_rec, finalized_by=self.secretary, as_of_date=date(2026, 6, 1)
        )
        self.member1.refresh_from_db()
        cert.refresh_from_db()
        self.assertEqual(self.member1.status, MemberStatus.RESIGNED)
        self.assertEqual(cert.status, CertificateStatus.REVOKED)
        self.assertEqual(exit_rec.status, ExitStatus.APPROVED_FOR_SETTLEMENT)
        self.assertEqual(exit_rec.gross_shares, Decimal("100000.00"))
        self.assertEqual(exit_rec.exit_deduction_pct, Decimal("10.00"))
        self.assertEqual(exit_rec.exit_deduction_amount, Decimal("10000.00"))
        self.assertEqual(exit_rec.total_obligations, Decimal("5000.00"))
        self.assertEqual(exit_rec.net_refund_payable, Decimal("85000.00"))

        # Only Treasurer can settle refund
        with self.assertRaises(PermissionDenied):
            settle_membership_exit(exit_record=exit_rec, settled_by=self.chairperson)

        settle_membership_exit(
            exit_record=exit_rec,
            settled_by=self.treasurer,
            settled_date=date(2026, 6, 5),
            payout_reference="IM-EXT-85K",
        )
        self.assertEqual(exit_rec.status, ExitStatus.SETTLED)
        self.assertEqual(get_member_total_shares(self.member1, as_of_date=date(2026, 6, 5)), Decimal("0.00"))
        self.assertTrue(
            MemberLedgerEntry.objects.filter(
                member=self.member1,
                entry_type=LedgerEntryType.EXIT_SHARE_REFUND,
                amount=Decimal("85000.00"),
            ).exists()
        )

    def test_expulsion_exit_enforces_two_thirds_vote_and_10_percent_deduction(self):
        record_contribution_payment(
            member=self.member2,
            recorded_by=self.treasurer,
            payment_date=date(2026, 1, 15),
            entry_share_amount=Decimal("100000.00"),
        )

        # 6/10 votes (< 2/3) MUST fail!
        with self.assertRaises(ValidationError):
            record_expulsion_exit(
                member=self.member2,
                recorded_by=self.chairperson,
                meeting_reference="Special GM 2026",
                vote_date=date(2026, 4, 10),
                total_eligible_members=10,
                votes_in_favor=6,
                votes_against=4,
            )

        # 7/10 votes (>= 2/3) succeeds with 10% exit share deduction
        rec = record_expulsion_exit(
            member=self.member2,
            recorded_by=self.chairperson,
            meeting_reference="Special GM 2026",
            vote_date=date(2026, 4, 10),
            total_eligible_members=10,
            votes_in_favor=7,
            votes_against=3,
        )
        self.member2.refresh_from_db()
        self.assertEqual(self.member2.status, MemberStatus.EXPELLED)
        self.assertTrue(rec.meets_two_thirds_rule)
        self.assertEqual(rec.exit_deduction_pct, Decimal("10.00"))
        self.assertEqual(rec.exit_deduction_amount, Decimal("10000.00"))
        self.assertEqual(rec.net_refund_payable, Decimal("90000.00"))

    def test_automatic_triggers_three_months_unpaid_shares_and_three_missed_meetings(self):
        # Trigger A: Member 1 misses Jan, Feb, Mar 2026 monthly share obligations without valid reason
        for mo in (1, 2, 3):
            ensure_monthly_obligations(2026, mo, member=self.member1)

        # Trigger B: Member 2 has broken streak (Absent, Absent, Present, Absent -> streak 1 -> NO trigger)
        record_regular_meeting_roll_call(
            member=self.member2,
            meeting_date=date(2026, 1, 4),
            meeting_reference="Jan 2026",
            status=AttendanceStatus.ABSENT_WITHOUT_APOLOGY,
            recorded_by=self.chief_whip,
        )
        record_regular_meeting_roll_call(
            member=self.member2,
            meeting_date=date(2026, 2, 1),
            meeting_reference="Feb 2026",
            status=AttendanceStatus.ABSENT_WITHOUT_APOLOGY,
            recorded_by=self.chief_whip,
        )
        record_regular_meeting_roll_call(
            member=self.member2,
            meeting_date=date(2026, 3, 1),
            meeting_reference="Mar 2026",
            status=AttendanceStatus.PRESENT,
            recorded_by=self.chief_whip,
        )
        record_regular_meeting_roll_call(
            member=self.member2,
            meeting_date=date(2026, 4, 5),
            meeting_reference="Apr 2026",
            status=AttendanceStatus.ABSENT_WITH_APOLOGY,
            recorded_by=self.chief_whip,
        )

        # Member 3 misses 3 CONSECUTIVE regular meetings (Feb, Mar, Apr -> streak 3 -> TRIGGER!)
        for d, ref in (
            (date(2026, 2, 1), "Feb 2026"),
            (date(2026, 3, 1), "Mar 2026"),
            (date(2026, 4, 5), "Apr 2026"),
        ):
            record_regular_meeting_roll_call(
                member=self.member3,
                meeting_date=d,
                meeting_reference=ref,
                status=AttendanceStatus.ABSENT_WITHOUT_APOLOGY,
                recorded_by=self.chief_whip,
            )

        res = scan_automatic_exit_triggers(as_of_date=date(2026, 4, 6), actor=self.chief_whip)
        self.assertEqual(res["triggered_share_default"], 1)
        self.assertEqual(res["triggered_absences"], 1)

        m1_exit = MembershipExit.objects.get(
            member=self.member1, exit_type=ExitType.AUTO_SHARE_DEFAULT
        )
        self.assertEqual(m1_exit.status, ExitStatus.TRIGGERED_REVIEW)
        self.assertFalse(
            MembershipExit.objects.filter(
                member=self.member2, exit_type=ExitType.AUTO_MEETING_ABSENCE
            ).exists()
        )
        m3_exit = MembershipExit.objects.get(
            member=self.member3, exit_type=ExitType.AUTO_MEETING_ABSENCE
        )
        self.assertEqual(m3_exit.status, ExitStatus.TRIGGERED_REVIEW)

        # Confirm Member 3 exit -> EXPELLED; Dismiss Member 1 exit with valid reason -> WITHDRAWN
        confirm_automatic_exit(exit_record=m3_exit, confirmed_by=self.chairperson, as_of_date=date(2026, 4, 10))
        self.member3.refresh_from_db()
        self.assertEqual(self.member3.status, MemberStatus.EXPELLED)
        self.assertEqual(m3_exit.status, ExitStatus.APPROVED_FOR_SETTLEMENT)

        dismiss_exit_record(exit_record=m1_exit, dismissed_by=self.secretary, reason="Hospitalized.")
        self.assertEqual(m1_exit.status, ExitStatus.WITHDRAWN)

    def test_death_exit_100_percent_less_obligations_and_investment_shares_vest_to_next_of_kin(self):
        # Member 3 holds Ksh 150,000 shares, Ksh 50,000 unrefunded welfare advance (spouse sick),
        # and Ksh 500,000 holding in a Real Estate project
        record_contribution_payment(
            member=self.member3,
            recorded_by=self.treasurer,
            payment_date=date(2026, 1, 10),
            entry_share_amount=Decimal("100000.00"),
        )
        for mo in (1, 2, 3):
            record_contribution_payment(
                member=self.member3,
                recorded_by=self.treasurer,
                payment_date=date(2026, mo, 20),
                period_year=2026,
                period_month=mo,
                monthly_share_amount=Decimal("15000.00"),
            )
        record_contribution_payment(
            member=self.member3,
            recorded_by=self.treasurer,
            payment_date=date(2026, 4, 10),
            period_year=2026,
            period_month=4,
            monthly_share_amount=Decimal("5000.00"),
        )
        # Total shares = 150,000.00
        self.assertEqual(get_member_total_shares(self.member3), Decimal("150000.00"))

        # Disbursed Ksh 50,000 welfare advance (unrefunded obligation!)
        claim = submit_welfare_claim(
            member=self.member3,
            event_type=WelfareEventType.SICK_SPOUSE,
            beneficiary_name="Grace Simiyu",
            event_date=date(2026, 3, 10),
            description="Admitted.",
            submitted_by=self.secretary,
        )
        approve_welfare_claim(claim=claim, approved_by=self.chairperson)
        disburse_welfare_claim(claim=claim, disbursed_by=self.treasurer, disbursed_date=date(2026, 3, 12))

        # Ksh 500,000 investment holding
        project = create_investment_project(
            name="Kitale Land Project",
            scope_summary="Acquire 5 acres.",
            account_number="IM-GOV-DEATH-1",
            created_by=self.chairperson,
        )
        record_project_member_contribution(
            project=project,
            member=self.member3,
            amount=Decimal("500000.00"),
            received_by=self.treasurer,
        )

        # Confidential Next of Kin / Trustee filed with Secretary
        nok = NextOfKin.objects.create(
            member=self.member3,
            full_name="Grace Simiyu",
            relationship=RelationshipChoices.SPOUSE,
            id_number="24001122",
            phone="+254744111222",
            allocation_percentage=Decimal("100.00"),
            is_primary=True,
            is_trustee=True,
            recorded_by=self.secretary,
        )

        # Secretary records death exit -> 100% shares (0% deduction!) less 50k welfare obligation = 100,000.00,
        # AND automatically vests Ksh 500,000 investment shares to Next of Kin!
        exit_rec = record_death_exit(
            member=self.member3,
            death_date=date(2026, 5, 1),
            recorded_by=self.secretary,
            death_certificate_ref="DC-2026-771",
        )
        self.member3.refresh_from_db()
        self.assertEqual(self.member3.status, MemberStatus.DECEASED)
        self.assertEqual(exit_rec.exit_deduction_pct, Decimal("0.00"))
        self.assertEqual(exit_rec.exit_deduction_amount, Decimal("0.00"))
        self.assertEqual(exit_rec.gross_shares, Decimal("150000.00"))
        self.assertEqual(exit_rec.welfare_advances_outstanding, Decimal("50000.00"))
        self.assertEqual(exit_rec.net_refund_payable, Decimal("100000.00"))
        self.assertIn("Grace Simiyu", exit_rec.payee_name)
        self.assertTrue(exit_rec.investment_shares_vested)
        self.assertEqual(exit_rec.vested_investments_total, Decimal("500000.00"))

        holding = ProjectMemberHolding.objects.get(project=project, member=self.member3)
        self.assertTrue(holding.is_vested_to_nok)
        self.assertTrue(
            InvestmentShareVesting.objects.filter(
                holding=holding, next_of_kin=nok, vested_amount=Decimal("500000.00")
            ).exists()
        )

        # Treasurer settles Ksh 100,000 death refund to Next of Kin / Trustee
        settle_membership_exit(
            exit_record=exit_rec,
            settled_by=self.treasurer,
            settled_date=date(2026, 5, 10),
            payout_reference="IM-DEATH-100K",
        )
        self.assertEqual(exit_rec.status, ExitStatus.SETTLED)
        self.assertEqual(get_member_total_shares(self.member3, as_of_date=date(2026, 5, 10)), Decimal("0.00"))

    def test_dissolution_calculator_proportional_shares_and_investments_and_legal_gates(self):
        # Shares: Member 1 = 200k (50%), Member 2 = 120k (30%), Member 3 = 80k (20%) -> Total = 400k
        record_contribution_payment(
            member=self.member1,
            recorded_by=self.treasurer,
            payment_date=date(2026, 1, 10),
            entry_share_amount=Decimal("100000.00"),
            period_year=2026,
            period_month=1,
            monthly_share_amount=Decimal("100000.00"),
        )
        record_contribution_payment(
            member=self.member2,
            recorded_by=self.treasurer,
            payment_date=date(2026, 1, 10),
            entry_share_amount=Decimal("100000.00"),
            period_year=2026,
            period_month=1,
            monthly_share_amount=Decimal("20000.00"),
        )
        record_contribution_payment(
            member=self.member3,
            recorded_by=self.treasurer,
            payment_date=date(2026, 1, 10),
            entry_share_amount=Decimal("80000.00"),
        )
        # Member 2 has Ksh 5,000 unpaid fine
        raise_fine(
            member=self.member2,
            fine_type=FineType.DRUNK_AND_DISORDERLY,
            raised_by=self.chief_whip,
            incident_date=date(2026, 2, 1),
        )

        # Investment project: Member 1 = 1,000,000 (50%) & Member 2 = 1,000,000 (50%) = 2,000,000 basis
        project = create_investment_project(
            name="Kitale Dissolution Property",
            scope_summary="Commercial plot.",
            account_number="IM-DISS-001",
            created_by=self.chairperson,
        )
        record_project_member_contribution(
            project=project, member=self.member1, amount=Decimal("1000000.00"), received_by=self.treasurer
        )
        record_project_member_contribution(
            project=project, member=self.member2, amount=Decimal("1000000.00"), received_by=self.treasurer
        )

        # Distributable share pool = 500,000.00; liquidated project proceeds = 2,600,000.00
        preview = calculate_dissolution_preview(
            as_of_date=date(2026, 11, 22),
            distributable_share_pool=Decimal("500000.00"),
            project_pool_overrides={project.pk: Decimal("2600000.00")},
        )
        rows_by_id = {r["member"].pk: r for r in preview["member_rows"]}
        # Member 1: 50% of 500k (250k) + 50% of 2.6M (1.3M) = 1,550,000.00
        self.assertEqual(rows_by_id[self.member1.pk]["proportional_share_refund"], Decimal("250000.00"))
        self.assertEqual(rows_by_id[self.member1.pk]["proportional_investment_refund"], Decimal("1300000.00"))
        self.assertEqual(rows_by_id[self.member1.pk]["net_dissolution_payout"], Decimal("1550000.00"))
        # Member 2: 30% of 500k (150k) + 50% of 2.6M (1.3M) - 5k fine = 1,445,000.00
        self.assertEqual(rows_by_id[self.member2.pk]["proportional_share_refund"], Decimal("150000.00"))
        self.assertEqual(rows_by_id[self.member2.pk]["proportional_investment_refund"], Decimal("1300000.00"))
        self.assertEqual(rows_by_id[self.member2.pk]["obligations_deducted"], Decimal("5000.00"))
        self.assertEqual(rows_by_id[self.member2.pk]["net_dissolution_payout"], Decimal("1445000.00"))
        # Member 3: 20% of 500k (100k) + 0 investments = 100,000.00
        self.assertEqual(rows_by_id[self.member3.pk]["proportional_share_refund"], Decimal("100000.00"))
        self.assertEqual(rows_by_id[self.member3.pk]["proportional_investment_refund"], Decimal("0.00"))
        self.assertEqual(rows_by_id[self.member3.pk]["net_dissolution_payout"], Decimal("100000.00"))

        # Save Dissolution Plan and enforce AGM-only + 2/3 majority + Registrar approval gates
        plan = create_dissolution_plan(
            title="2026 AGM Group Dissolution",
            created_by=self.chairperson,
            as_of_date=date(2026, 11, 22),
            distributable_share_pool=Decimal("500000.00"),
            project_pool_overrides={project.pk: Decimal("2600000.00")},
        )

        # Non-AGM meeting rejected
        with self.assertRaises(ValidationError):
            record_dissolution_agm_vote(
                plan=plan,
                recorded_by=self.chairperson,
                is_agm=False,
                agm_meeting_reference="Regular Meeting",
                agm_date=date(2026, 11, 22),
                total_eligible_members=10,
                votes_in_favor=9,
            )
        # < 2/3 majority rejected
        with self.assertRaises(ValidationError):
            record_dissolution_agm_vote(
                plan=plan,
                recorded_by=self.chairperson,
                is_agm=True,
                agm_meeting_reference="AGM 2026",
                agm_date=date(2026, 11, 22),
                total_eligible_members=10,
                votes_in_favor=6,
                votes_against=4,
            )

        # Pass AGM 2/3 vote (7/10) -> still CANNOT execute without Registrar approval
        record_dissolution_agm_vote(
            plan=plan,
            recorded_by=self.chairperson,
            is_agm=True,
            agm_meeting_reference="G-10 AGM — 22 Nov 2026",
            agm_date=date(2026, 11, 22),
            total_eligible_members=10,
            votes_in_favor=7,
            votes_against=3,
        )
        self.assertEqual(plan.status, DissolutionStatus.AGM_APPROVED)
        with self.assertRaises(ValidationError):
            execute_dissolution_plan(plan=plan, executed_by=self.treasurer)

        # Record Registrar approval -> Non-Treasurer still blocked; Treasurer executes cleanly!
        record_dissolution_registrar_approval(
            plan=plan,
            recorded_by=self.secretary,
            registrar_reference="ROS/TNZ/DISS/2026/019",
            registrar_approval_date=date(2026, 12, 1),
        )
        self.assertEqual(plan.status, DissolutionStatus.REGISTRAR_APPROVED)
        with self.assertRaises(PermissionDenied):
            execute_dissolution_plan(plan=plan, executed_by=self.chairperson)

        execute_dissolution_plan(plan=plan, executed_by=self.treasurer, payout_date=date(2026, 12, 5))
        self.assertEqual(plan.status, DissolutionStatus.EXECUTED)
        self.assertEqual(get_member_total_shares(self.member1, as_of_date=date(2026, 12, 5)), Decimal("0.00"))
        self.assertEqual(get_member_total_shares(self.member2, as_of_date=date(2026, 12, 5)), Decimal("0.00"))
        self.assertEqual(get_member_total_shares(self.member3, as_of_date=date(2026, 12, 5)), Decimal("0.00"))

    def test_member_certificate_dual_signed_by_chairperson_and_secretary_and_pdf_generation(self):
        record_contribution_payment(
            member=self.member1,
            recorded_by=self.treasurer,
            payment_date=date(2026, 1, 15),
            entry_share_amount=Decimal("100000.00"),
        )

        # Non-Chair/Secretary cannot initiate certificate
        create_url = reverse("governance:certificate_create")
        for denied in (self.treasurer, self.chief_whip, self.auditor, self.member1_user):
            with self.assertRaises(PermissionDenied):
                create_member_certificate(member=self.member1, initiated_by=denied)
            self.client.force_login(denied)
            self.assertEqual(self.client.get(create_url).status_code, 403)

        # Chairperson initiates -> PARTIALLY_SIGNED (Chair signed, Secretary pending)
        cert = create_member_certificate(
            member=self.member1,
            initiated_by=self.chairperson,
            issue_date=date(2026, 6, 1),
        )
        self.assertEqual(cert.status, CertificateStatus.PARTIALLY_SIGNED)
        self.assertTrue(cert.is_chairperson_signed)
        self.assertFalse(cert.is_secretary_signed)
        self.assertEqual(cert.shares_snapshot, Decimal("100000.00"))

        # PDF strictly blocked until BOTH Chairperson and Secretary have signed
        with self.assertRaises(ValidationError):
            render_member_certificate_pdf(cert)

        # Chairperson cannot double-sign to bypass Secretary
        with self.assertRaises(ValidationError):
            sign_member_certificate(certificate=cert, signer=self.chairperson)

        # Secretary co-signs via view POST -> status becomes ISSUED!
        self.client.force_login(self.secretary)
        sign_resp = self.client.post(reverse("governance:certificate_sign", kwargs={"pk": cert.pk}))
        self.assertEqual(sign_resp.status_code, 302)
        cert.refresh_from_db()
        self.assertEqual(cert.status, CertificateStatus.ISSUED)
        self.assertTrue(cert.is_fully_signed)

        # Member 1 can view detail & download official Landscape A4 PDF
        self.client.force_login(self.member1_user)
        self.assertEqual(self.client.get(cert.get_absolute_url()).status_code, 200)
        pdf_resp = self.client.get(reverse("governance:certificate_pdf", kwargs={"pk": cert.pk}))
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
        self.assertTrue(pdf_resp.content.startswith(b"%PDF-"))
        self.assertGreater(len(pdf_resp.content), 1500)

        # Unrelated ordinary member cannot download Member 1's certificate (403)
        self.client.force_login(self.member2_user)
        self.assertEqual(
            self.client.get(reverse("governance:certificate_pdf", kwargs={"pk": cert.pk})).status_code,
            403,
        )
