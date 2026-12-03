"""
Comprehensive tests for G-10 Corporate Governance:
- Office bearer records with dynamic 2-year tenure (`ConstitutionKey.OFFICER_TERM_YEARS`) & alerts
- AGM Elections (notice validation, nominations, active-member ballots, tie prevention,
  results declaration, 2-year induction, re-election counter, and auto handover generation)
- Formal Officer Handover dossiers, office-specific checklists & 3-stage sign-off
- Audit Committee strictly formed by Chairperson and approved by members (>50% majority)
- Audit Report uploads (Auditor / approved committee only) & Audit Findings lifecycle
- Constitution Amendment Tracking (2/3 vote -> Registrar submission -> Registrar approval
  automatically enacting linked live `ConstitutionSetting`)
- Enhanced Dissolution Workflow (Registrar submission, approval, office term closure, cancellation)
- View HTTP rendering & strict RBAC enforcement
"""

import tempfile
from datetime import date
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User, UserRole
from contributions.services import record_contribution_payment
from core.constants import ConstitutionKey
from core.models import ConstitutionSetting
from core.services import get_int_setting, invalidate_constitution_cache
from governance.leadership_models import (
    AGMElectionStatus,
    AmendmentProposalStatus,
    AuditCommitteeRole,
    AuditCommitteeStatus,
    AuditCommitteeVoteDecision,
    AuditOpinion,
    AuditReportStatus,
    FindingSeverity,
    FindingStatus,
    HandoverStatus,
    OfficeBearerTerm,
    OfficeTitle,
    TermStatus,
)
from governance.leadership_services import (
    accept_handover_incoming,
    add_audit_finding,
    cast_audit_committee_vote,
    cast_election_ballot,
    create_agm_election,
    create_amendment_proposal,
    create_office_bearer_term,
    declare_election_results,
    dissolve_audit_committee,
    form_audit_committee,
    get_officer_tenure_alerts,
    induct_election_winners,
    nominate_election_candidate,
    open_election_voting,
    present_audit_report_at_agm,
    record_amendment_registrar_decision,
    record_amendment_vote,
    record_audit_committee_meeting_approval,
    sign_handover_outgoing,
    submit_amendment_to_registrar,
    submit_audit_report,
    update_audit_finding,
    verify_handover_item,
    witness_and_complete_handover,
)
from governance.models import DissolutionStatus
from governance.services import (
    cancel_dissolution_plan,
    create_dissolution_plan,
    execute_dissolution_plan,
    record_dissolution_agm_vote,
    record_dissolution_registrar_approval,
    submit_dissolution_to_registrar,
)
from members.models import Member, MemberStatus, MembershipType


def _pdf(name: str = "doc.pdf") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, b"%PDF-1.4\n%G10 Test PDF\n%%EOF\n", content_type="application/pdf")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix="g10_gov_test_"))
class CorporateGovernanceTests(TestCase):
    """End-to-end constitutional verification of G-10 Office Bearers, Elections, Handovers, Audits, Amendments & Dissolution."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "G10CorpGov2026!"

        cls.chairperson = User.objects.create_user(
            email="chair.cg@g10.test",
            phone_number="+254760100001",
            password=cls.password,
            first_name="Grace",
            last_name="Chair",
            role=UserRole.CHAIRPERSON,
            account_status="ACTIVE",
        )
        cls.secretary = User.objects.create_user(
            email="sec.cg@g10.test",
            phone_number="+254760100002",
            password=cls.password,
            first_name="Samuel",
            last_name="Secretary",
            role=UserRole.SECRETARY,
            account_status="ACTIVE",
        )
        cls.treasurer = User.objects.create_user(
            email="treas.cg@g10.test",
            phone_number="+254760100003",
            password=cls.password,
            first_name="Beatrice",
            last_name="Treasurer",
            role=UserRole.TREASURER,
            account_status="ACTIVE",
        )
        cls.auditor = User.objects.create_user(
            email="aud.cg@g10.test",
            phone_number="+254760100004",
            password=cls.password,
            first_name="Ruth",
            last_name="Auditor",
            role=UserRole.AUDITOR,
            account_status="ACTIVE",
        )
        cls.member1_user = User.objects.create_user(
            email="m1.cg@g10.test",
            phone_number="+254760100005",
            password=cls.password,
            first_name="Alice",
            last_name="Wanjiku",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )
        cls.member2_user = User.objects.create_user(
            email="m2.cg@g10.test",
            phone_number="+254760100006",
            password=cls.password,
            first_name="Brian",
            last_name="Barasa",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )

        # 5 active linked members for elections & majority approval voting
        cls.m_chair = Member.objects.create(
            user=cls.chairperson,
            full_name="Grace Chair",
            id_number="36000001",
            phone="+254760100001",
            email="chair.cg@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.m_sec = Member.objects.create(
            user=cls.secretary,
            full_name="Samuel Secretary",
            id_number="36000002",
            phone="+254760100002",
            email="sec.cg@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.m_treas = Member.objects.create(
            user=cls.treasurer,
            full_name="Beatrice Treasurer",
            id_number="36000003",
            phone="+254760100003",
            email="treas.cg@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.m1 = Member.objects.create(
            user=cls.member1_user,
            full_name="Alice Wanjiku",
            id_number="36000004",
            phone="+254760100005",
            email="m1.cg@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.m2 = Member.objects.create(
            user=cls.member2_user,
            full_name="Brian Barasa",
            id_number="36000005",
            phone="+254760100006",
            email="m2.cg@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )

    def setUp(self):
        invalidate_constitution_cache()

    def tearDown(self):
        invalidate_constitution_cache()

    # ------------------------------------------------------------------
    # 1. Office Bearers (2-Year Tenure), AGM Elections & Handovers
    # ------------------------------------------------------------------

    def test_office_bearers_two_year_tenure_agm_elections_and_handover_workflow(self):
        # Non-Chair/Sec cannot create terms
        with self.assertRaises(PermissionDenied):
            create_office_bearer_term(
                office=OfficeTitle.CHAIRPERSON,
                member=self.m_chair,
                start_date=date(2024, 11, 20),
                recorded_by=self.treasurer,
            )

        # Seed incumbent 2-year terms starting 2024-11-20 -> expected_end_date = 2026-11-20
        chair_t1 = create_office_bearer_term(
            office=OfficeTitle.CHAIRPERSON,
            member=self.m_chair,
            start_date=date(2024, 11, 20),
            recorded_by=self.secretary,
        )
        treas_t1 = create_office_bearer_term(
            office=OfficeTitle.TREASURER,
            member=self.m_treas,
            start_date=date(2024, 11, 20),
            recorded_by=self.chairperson,
        )
        self.assertEqual(chair_t1.term_years, 2)
        self.assertEqual(chair_t1.expected_end_date, date(2026, 11, 20))
        self.assertFalse(chair_t1.is_reelected)

        # Tenure alert triggers within 60 days of expiry and after expiry
        alerts_before = get_officer_tenure_alerts(as_of_date=date(2026, 10, 15))
        self.assertEqual(len(alerts_before), 2)
        self.assertEqual(alerts_before[0]["severity"], "warning")
        alerts_expired = get_officer_tenure_alerts(as_of_date=date(2026, 11, 25))
        self.assertEqual(alerts_expired[0]["severity"], "danger")

        # AGM notice period rule (< 30 days rejected!)
        with self.assertRaises(ValidationError):
            create_agm_election(
                title="2026 AGM Elections",
                financial_year=2026,
                agm_date=date(2026, 11, 22),
                agm_meeting_reference="7th AGM Kitale",
                notice_sent_date=date(2026, 11, 10),  # only 12 days (< 30)
                created_by=self.secretary,
            )

        # Valid AGM election (>= 30 days notice)
        election = create_agm_election(
            title="2026 AGM Office Bearer Elections",
            financial_year=2026,
            agm_date=date(2026, 11, 22),
            agm_meeting_reference="7th AGM Kitale — Nov 2026",
            notice_sent_date=date(2026, 10, 15),
            created_by=self.secretary,
        )
        self.assertEqual(election.term_years, 2)

        # Nominate candidates: Chairperson (incumbent m_chair vs m2), Treasurer (incumbent m_treas vs m1)
        c_chair1 = nominate_election_candidate(
            election=election, office=OfficeTitle.CHAIRPERSON, member=self.m_chair, recorded_by=self.secretary
        )
        c_chair2 = nominate_election_candidate(
            election=election, office=OfficeTitle.CHAIRPERSON, member=self.m2, recorded_by=self.secretary
        )
        c_treas1 = nominate_election_candidate(
            election=election, office=OfficeTitle.TREASURER, member=self.m_treas, recorded_by=self.secretary
        )
        c_treas2 = nominate_election_candidate(
            election=election, office=OfficeTitle.TREASURER, member=self.m1, recorded_by=self.secretary
        )

        open_election_voting(election=election, opened_by=self.chairperson)

        # Cast votes: Chairperson 2-2 tie first -> verify tie blocks declaration!
        cast_election_ballot(election=election, candidate=c_chair1, voter_member=self.m_chair, cast_by=self.chairperson)
        cast_election_ballot(election=election, candidate=c_chair1, voter_member=self.m_sec, cast_by=self.secretary)
        cast_election_ballot(election=election, candidate=c_chair2, voter_member=self.m1, cast_by=self.member1_user)
        cast_election_ballot(election=election, candidate=c_chair2, voter_member=self.m2, cast_by=self.member2_user)
        # Duplicate vote by m1 for same office blocked
        with self.assertRaises(ValidationError):
            cast_election_ballot(election=election, candidate=c_chair1, voter_member=self.m1, cast_by=self.member1_user)

        # Treasurer: m1 wins 3-1
        cast_election_ballot(election=election, candidate=c_treas2, voter_member=self.m_chair, cast_by=self.chairperson)
        cast_election_ballot(election=election, candidate=c_treas2, voter_member=self.m_sec, cast_by=self.secretary)
        cast_election_ballot(election=election, candidate=c_treas2, voter_member=self.m1, cast_by=self.member1_user)
        cast_election_ballot(election=election, candidate=c_treas1, voter_member=self.m_treas, cast_by=self.treasurer)

        # Declaring while Chairperson is tied 2-2 raises ValidationError
        with self.assertRaises(ValidationError):
            declare_election_results(election=election, declared_by=self.secretary)

        # 5th member breaks Chairperson tie -> m_chair wins 3-2 (RE-ELECTED!)
        cast_election_ballot(election=election, candidate=c_chair1, voter_member=self.m_treas, cast_by=self.treasurer)
        declare_election_results(election=election, declared_by=self.secretary)
        self.assertEqual(election.status, AGMElectionStatus.RESULTS_DECLARED)

        # Induct winners -> closes outgoing terms, creates new 2-year terms & auto-generates handover for Treasurer!
        result = induct_election_winners(election=election, inducted_by=self.secretary)
        self.assertEqual(election.status, AGMElectionStatus.INDUCTED)
        self.assertEqual(len(result["terms"]), 2)
        # Only Treasurer changed hands (m_treas -> m1); Chairperson was re-elected -> 1 handover generated
        self.assertEqual(len(result["handovers"]), 1)

        chair_t1.refresh_from_db()
        treas_t1.refresh_from_db()
        self.assertEqual(chair_t1.status, TermStatus.COMPLETED)
        self.assertEqual(treas_t1.status, TermStatus.COMPLETED)

        chair_t2 = OfficeBearerTerm.objects.get(office=OfficeTitle.CHAIRPERSON, status=TermStatus.ACTIVE)
        self.assertEqual(chair_t2.member, self.m_chair)
        self.assertEqual(chair_t2.term_number, 2)
        self.assertTrue(chair_t2.is_reelected)
        self.assertEqual(chair_t2.expected_end_date, date(2028, 11, 22))

        treas_t2 = OfficeBearerTerm.objects.get(office=OfficeTitle.TREASURER, status=TermStatus.ACTIVE)
        self.assertEqual(treas_t2.member, self.m1)
        self.assertEqual(treas_t2.term_number, 1)
        self.assertFalse(treas_t2.is_reelected)

        # Complete Handover Workflow (Treasurer checklist + 3-party sign-off)
        handover = result["handovers"][0]
        self.assertEqual(handover.checklist_items.count(), 4)  # 4 Treasurer checklist items
        sign_handover_outgoing(handover=handover, signed_by=self.treasurer)
        self.assertEqual(handover.status, HandoverStatus.OUTGOING_SIGNED)
        accept_handover_incoming(handover=handover, accepted_by=self.member1_user)
        self.assertEqual(handover.status, HandoverStatus.INCOMING_ACCEPTED)

        # Witnessing blocked until all checklist items are verified!
        with self.assertRaises(ValidationError):
            witness_and_complete_handover(handover=handover, witnessed_by=self.chairperson)

        for item in handover.checklist_items.all():
            verify_handover_item(item=item, verified_by=self.member1_user, condition_notes="Verified intact.")

        witness_and_complete_handover(handover=handover, witnessed_by=self.chairperson)
        self.assertEqual(handover.status, HandoverStatus.COMPLETED)

    # ------------------------------------------------------------------
    # 2. Audit Committee (Chairperson Formed, Member Approved) & Audit Reports/Findings
    # ------------------------------------------------------------------

    def test_audit_committee_chairperson_formed_member_approved_and_audit_reports(self):
        # Strictly Chairperson ONLY may form an Audit Committee
        for non_chair in (self.secretary, self.treasurer, self.auditor, self.member1_user):
            with self.assertRaises(PermissionDenied):
                form_audit_committee(
                    name="Unauthorized Audit Committee",
                    financial_year=2026,
                    mandate="Audit 2026",
                    member_appointments=[(self.m1, AuditCommitteeRole.CHAIR)],
                    formed_by=non_chair,
                )

        # Chairperson forms Audit Committee appointing m1 (Chair) & m2 (Member)
        comm = form_audit_committee(
            name="FY 2026 Internal Audit Committee",
            financial_year=2026,
            mandate="Audit General Ledger, I&M Bank reconciliations, loans & welfare compliance.",
            member_appointments=[
                (self.m1, AuditCommitteeRole.CHAIR),
                (self.m2, AuditCommitteeRole.MEMBER),
            ],
            formed_by=self.chairperson,
            formed_date=date(2026, 10, 1),
        )
        self.assertEqual(comm.status, AuditCommitteeStatus.PROPOSED)
        self.assertEqual(comm.required_majority_votes, 3)  # >50% of 5 active members

        # Uploading an audit report linked to an UNAPPROVED committee MUST fail!
        with self.assertRaises(ValidationError):
            submit_audit_report(
                committee=comm,
                title="Premature Audit Report",
                financial_year=2026,
                period_start=date(2026, 1, 1),
                period_end=date(2026, 9, 30),
                opinion=AuditOpinion.UNQUALIFIED,
                executive_summary="Clean.",
                report_file=_pdf("premature.pdf"),
                submitted_by=self.auditor,
            )

        # Member approval voting: 2 approvals (40%) stays PROPOSED; 3rd approval (60% > 50%) activates!
        cast_audit_committee_vote(
            committee=comm, voter_member=self.m_chair, decision=AuditCommitteeVoteDecision.APPROVE, voted_by=self.chairperson
        )
        cast_audit_committee_vote(
            committee=comm, voter_member=self.m_sec, decision=AuditCommitteeVoteDecision.APPROVE, voted_by=self.secretary
        )
        self.assertEqual(comm.status, AuditCommitteeStatus.PROPOSED)

        # Duplicate vote blocked
        with self.assertRaises(ValidationError):
            cast_audit_committee_vote(
                committee=comm, voter_member=self.m_sec, decision=AuditCommitteeVoteDecision.APPROVE, voted_by=self.secretary
            )

        # 3rd active member votes Approve -> APPROVED_ACTIVE!
        cast_audit_committee_vote(
            committee=comm, voter_member=self.m_treas, decision=AuditCommitteeVoteDecision.APPROVE, voted_by=self.treasurer
        )
        self.assertEqual(comm.status, AuditCommitteeStatus.APPROVED_ACTIVE)

        # Non-Auditor / non-committee user (Treasurer) CANNOT upload Audit Report
        with self.assertRaises(PermissionDenied):
            submit_audit_report(
                committee=comm,
                title="Unauthorized Report",
                financial_year=2026,
                period_start=date(2026, 1, 1),
                period_end=date(2026, 12, 31),
                opinion=AuditOpinion.UNQUALIFIED,
                executive_summary="Blocked.",
                report_file=_pdf("blocked.pdf"),
                submitted_by=self.treasurer,
            )

        # Appointed member of APPROVED_ACTIVE committee (m1) CAN upload Audit Report!
        report = submit_audit_report(
            committee=comm,
            title="FY 2026 Annual Financial & Compliance Audit Report",
            financial_year=2026,
            period_start=date(2026, 1, 1),
            period_end=date(2026, 12, 31),
            opinion=AuditOpinion.QUALIFIED,
            executive_summary="Books balance cleanly; 1 minor reconciliation timing delay noted.",
            report_file=_pdf("audit_2026.pdf"),
            submitted_by=self.member1_user,
        )
        self.assertEqual(report.status, AuditReportStatus.SUBMITTED)

        # Auditor logs HIGH Audit Finding assigned to Treasurer
        finding = add_audit_finding(
            report=report,
            area="Banking & Signatories",
            title="March Bank Reconciliation Delayed 5 Days",
            severity=FindingSeverity.HIGH,
            description="Statement received Apr 1, reconciled Apr 6.",
            recommendation="Complete bank reconciliation within 3 working days of month end.",
            responsible_officer=self.treasurer,
            due_date=date(2026, 12, 15),
            created_by=self.auditor,
        )
        self.assertEqual(finding.status, FindingStatus.OPEN)

        # Treasurer can submit management response & mark RESOLVED, CANNOT VERIFY_CLOSED!
        update_audit_finding(
            finding=finding,
            status=FindingStatus.RESOLVED,
            management_response="Monthly automated reminder configured for 2nd of every month.",
            updated_by=self.treasurer,
        )
        self.assertEqual(finding.status, FindingStatus.RESOLVED)
        with self.assertRaises(PermissionDenied):
            update_audit_finding(finding=finding, status=FindingStatus.VERIFIED_CLOSED, updated_by=self.treasurer)

        # Present report at AGM, then Auditor verifies & closes finding -> Report auto-CLOSES!
        present_audit_report_at_agm(
            report=report,
            agm_meeting_reference="7th AGM Nov 2026",
            agm_presented_date=date(2026, 11, 22),
            recorded_by=self.secretary,
        )
        self.assertEqual(report.status, AuditReportStatus.PRESENTED_TO_AGM)

        update_audit_finding(
            finding=finding,
            status=FindingStatus.VERIFIED_CLOSED,
            management_response="Verified May–Oct reconciliations completed on time.",
            updated_by=self.auditor,
        )
        report.refresh_from_db()
        self.assertEqual(finding.status, FindingStatus.VERIFIED_CLOSED)
        self.assertEqual(report.status, AuditReportStatus.CLOSED)

        # Dissolve committee (Chairperson only)
        with self.assertRaises(PermissionDenied):
            dissolve_audit_committee(committee=comm, dissolved_by=self.secretary)
        dissolve_audit_committee(committee=comm, dissolved_by=self.chairperson)
        self.assertEqual(comm.status, AuditCommitteeStatus.DISSOLVED)

        # Also verify General Meeting approval vote flow on a 2nd committee
        comm2 = form_audit_committee(
            name="Special Project Audit Committee",
            financial_year=2026,
            mandate="Audit real estate project expenditure.",
            member_appointments=[(self.m2, AuditCommitteeRole.CHAIR)],
            formed_by=self.chairperson,
        )
        record_audit_committee_meeting_approval(
            committee=comm2,
            meeting_reference="Regular Meeting Nov 2026",
            total_eligible_members=10,
            votes_in_favor=6,
            votes_against=4,
            recorded_by=self.secretary,
        )
        self.assertEqual(comm2.status, AuditCommitteeStatus.APPROVED_ACTIVE)

    # ------------------------------------------------------------------
    # 3. Constitution Amendment Tracking (2/3 Vote -> Registrar -> Auto-Enact)
    # ------------------------------------------------------------------

    def test_constitution_amendment_two_thirds_vote_and_registrar_approval_auto_enacts(self):
        max_members_setting = ConstitutionSetting.objects.get(key=ConstitutionKey.MAX_MEMBER_LIMIT)
        self.assertEqual(get_int_setting(ConstitutionKey.MAX_MEMBER_LIMIT), 10)

        # A. Proposal failing 2/3 majority (6/10 < 2/3) -> VOTED_REJECTED & blocked from Registrar submission
        p_fail = create_amendment_proposal(
            title="Expand Membership to 12 (Failed)",
            clause_reference="Constitution — Membership Clause 4",
            target_setting=max_members_setting,
            proposed_text_or_value="12",
            rationale="Add two new members.",
            proposed_by=self.secretary,
        )
        record_amendment_vote(
            proposal=p_fail,
            meeting_reference="Special GM Aug 2026",
            vote_date=date(2026, 8, 2),
            total_eligible_members=10,
            votes_in_favor=6,
            votes_against=4,
            recorded_by=self.chairperson,
        )
        self.assertEqual(p_fail.status, AmendmentProposalStatus.VOTED_REJECTED)
        with self.assertRaises(ValidationError):
            submit_amendment_to_registrar(
                proposal=p_fail,
                registrar_submission_reference="ROS/INVALID/01",
                submitted_by=self.secretary,
            )

        # B. Proposal passing 2/3 majority (7/10 >= 2/3) -> Registrar Submission -> Registrar Approval -> LIVE UPDATE!
        p_pass = create_amendment_proposal(
            title="Expand Maximum Membership Limit to 15",
            clause_reference="Constitution — Membership Clause 4",
            target_setting=max_members_setting,
            proposed_text_or_value="15",
            rationale="Grow capital pool for Kitale real estate development.",
            proposed_by=self.chairperson,
        )
        record_amendment_vote(
            proposal=p_pass,
            meeting_reference="7th AGM — Kitale (Nov 2026)",
            vote_date=date(2026, 11, 22),
            total_eligible_members=10,
            votes_in_favor=7,
            votes_against=2,
            votes_abstained=1,
            recorded_by=self.secretary,
        )
        self.assertEqual(p_pass.status, AmendmentProposalStatus.VOTED_PASSED)

        # Cannot record Registrar approval before formal submission
        with self.assertRaises(ValidationError):
            record_amendment_registrar_decision(
                proposal=p_pass,
                approved=True,
                registrar_approval_reference="ROS/PREMATURE",
                recorded_by=self.secretary,
            )

        # Submit to Registrar of Societies
        submit_amendment_to_registrar(
            proposal=p_pass,
            registrar_submission_reference="ROS/SOC/KIT/2026/0911",
            registrar_submitted_date=date(2026, 11, 25),
            registrar_submission_document=_pdf("ros_filing.pdf"),
            submitted_by=self.secretary,
        )
        self.assertEqual(p_pass.status, AmendmentProposalStatus.SUBMITTED_TO_REGISTRAR)
        # Live setting STILL 10 until Registrar approves!
        self.assertEqual(get_int_setting(ConstitutionKey.MAX_MEMBER_LIMIT), 10)

        # Record Registrar Approval -> AUTOMATICALLY enacts live ConstitutionSetting!
        record_amendment_registrar_decision(
            proposal=p_pass,
            approved=True,
            registrar_approval_reference="ROS/APP/2026/4421",
            registrar_approval_date=date(2026, 12, 1),
            registrar_approval_document=_pdf("ros_approved.pdf"),
            registrar_remarks="Approved and registered under Societies Act Cap 108.",
            recorded_by=self.secretary,
        )
        self.assertEqual(p_pass.status, AmendmentProposalStatus.REGISTRAR_APPROVED)
        self.assertIsNotNone(p_pass.applied_history_entry)
        self.assertTrue(p_pass.applied_history_entry.registrar_approved)
        # Live ConstitutionSetting is now 15!
        self.assertEqual(get_int_setting(ConstitutionKey.MAX_MEMBER_LIMIT), 15)

        # C. Registrar Rejection leaves live setting untouched
        p_declined = create_amendment_proposal(
            title="Reduce Officer Term to 1 Year",
            clause_reference="Constitution — Officers",
            target_setting=ConstitutionSetting.objects.get(key=ConstitutionKey.OFFICER_TERM_YEARS),
            proposed_text_or_value="1",
            rationale="Annual rotation.",
            proposed_by=self.secretary,
        )
        record_amendment_vote(
            proposal=p_declined,
            meeting_reference="Special GM Dec 2026",
            vote_date=date(2026, 12, 1),
            total_eligible_members=10,
            votes_in_favor=8,
            recorded_by=self.secretary,
        )
        submit_amendment_to_registrar(
            proposal=p_declined,
            registrar_submission_reference="ROS/SOC/KIT/2026/0999",
            submitted_by=self.secretary,
        )
        record_amendment_registrar_decision(
            proposal=p_declined,
            approved=False,
            registrar_remarks="Incomplete AGM attendance register attached.",
            recorded_by=self.secretary,
        )
        self.assertEqual(p_declined.status, AmendmentProposalStatus.REGISTRAR_REJECTED)
        self.assertEqual(get_int_setting(ConstitutionKey.OFFICER_TERM_YEARS), 2)

    # ------------------------------------------------------------------
    # 4. Enhanced Dissolution Workflow (Submission, Approval, Term Closure & Cancellation)
    # ------------------------------------------------------------------

    def test_dissolution_full_registrar_submission_execution_closes_officer_terms_and_cancel(self):
        record_contribution_payment(
            member=self.m1,
            recorded_by=self.treasurer,
            payment_date=date(2026, 1, 15),
            entry_share_amount=Decimal("100000.00"),
        )
        active_term = create_office_bearer_term(
            office=OfficeTitle.SECRETARY,
            member=self.m_sec,
            start_date=date(2025, 11, 20),
            recorded_by=self.chairperson,
        )

        # Cancel path on draft plan
        draft_plan = create_dissolution_plan(title="Aborted Draft Dissolution", created_by=self.chairperson)
        cancel_dissolution_plan(plan=draft_plan, cancelled_by=self.chairperson, reason="Members voted to continue.")
        self.assertEqual(draft_plan.status, DissolutionStatus.CANCELLED)

        # Full workflow: DRAFT -> AGM_APPROVED -> SUBMITTED_TO_REGISTRAR -> REGISTRAR_APPROVED -> EXECUTED
        plan = create_dissolution_plan(title="Final Group Dissolution 2026", created_by=self.chairperson)
        record_dissolution_agm_vote(
            plan=plan,
            recorded_by=self.secretary,
            is_agm=True,
            agm_meeting_reference="AGM Nov 2026",
            agm_date=date(2026, 11, 22),
            total_eligible_members=10,
            votes_in_favor=8,
        )
        submit_dissolution_to_registrar(
            plan=plan,
            submitted_by=self.secretary,
            registrar_submission_reference="ROS/DISS/FIL/2026-01",
            registrar_submitted_date=date(2026, 11, 24),
            registrar_submission_document=_pdf("diss_filing.pdf"),
        )
        self.assertEqual(plan.status, DissolutionStatus.SUBMITTED_TO_REGISTRAR)

        record_dissolution_registrar_approval(
            plan=plan,
            recorded_by=self.secretary,
            registrar_reference="ROS/DISS/APP/2026-09",
            registrar_approval_date=date(2026, 11, 30),
            registrar_approval_document=_pdf("diss_approved.pdf"),
        )
        self.assertEqual(plan.status, DissolutionStatus.REGISTRAR_APPROVED)

        execute_dissolution_plan(plan=plan, executed_by=self.treasurer, payout_date=date(2026, 12, 1))
        self.assertEqual(plan.status, DissolutionStatus.EXECUTED)

        # Active OfficeBearerTerm automatically closed as DISSOLVED!
        active_term.refresh_from_db()
        self.assertEqual(active_term.status, TermStatus.DISSOLVED)

        # Cannot cancel an already executed dissolution plan!
        with self.assertRaises(ValidationError):
            cancel_dissolution_plan(plan=plan, cancelled_by=self.chairperson, reason="Too late.")

    # ------------------------------------------------------------------
    # 5. View Rendering & Strict RBAC Checks
    # ------------------------------------------------------------------

    def test_corporate_governance_views_and_rbac(self):
        self.client.force_login(self.chairperson)
        for url_name in (
            "governance:dashboard",
            "governance:officers_dashboard",
            "governance:election_list",
            "governance:audit_dashboard",
            "governance:amendment_list",
        ):
            self.assertEqual(self.client.get(reverse(url_name)).status_code, 200)

        # Strictly Chairperson ONLY may POST to form an Audit Committee
        for non_chair in (self.secretary, self.treasurer, self.auditor, self.member1_user):
            self.client.force_login(non_chair)
            resp = self.client.post(
                reverse("governance:audit_committee_create"),
                data={
                    "name": "Blocked Committee",
                    "financial_year": 2026,
                    "formed_date": "2026-10-01",
                    "mandate": "Audit",
                    "committee_chair": self.m1.pk,
                },
            )
            self.assertEqual(resp.status_code, 403)

        self.client.force_login(self.chairperson)
        resp = self.client.post(
            reverse("governance:audit_committee_create"),
            data={
                "name": "Approved Via View Committee",
                "financial_year": 2026,
                "formed_date": "2026-10-01",
                "mandate": "Annual financial & compliance audit",
                "committee_chair": self.m1.pk,
            },
        )
        self.assertEqual(resp.status_code, 302)

