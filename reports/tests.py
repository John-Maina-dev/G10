"""
Comprehensive tests for G-10 Role-Based Dashboards, Reports (HTML + PDF + Excel),
Meetings & AGM Notice Deadlines, SMS-Ready Integration, and Automated Constitutional Reminders.
"""

from datetime import date
from decimal import Decimal
from io import BytesIO, StringIO
import tempfile

from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from openpyxl import load_workbook

from accounts.models import User, UserRole
from contributions.services import (
    ensure_monthly_obligations,
    record_contribution_payment,
)
from core.models import Notification, ReminderDispatchLog, SMSLog
from core.services import invalidate_constitution_cache
from core.sms import normalize_kenya_phone, sms_outbox
from finance.dividends import generate_annual_dividend_schedule
from finance.models import FineType
from finance.services import raise_fine
from governance.leadership_models import AuditOpinion, FindingSeverity
from governance.leadership_services import add_audit_finding, submit_audit_report
from loans.models import LoanType, VoteDecision
from loans.services import (
    cast_loan_approval_vote,
    create_loan_application,
    disburse_loan,
)
from meetings.models import MeetingType
from meetings.services import (
    first_sunday_of_month,
    get_agm_deadline_info,
    next_first_sunday,
    schedule_meeting,
    send_meeting_notice,
)
from members.models import Member, MemberStatus, MembershipType
from reports.reminders import (
    dispatch_agm_notice_deadline_reminders,
    dispatch_loan_installment_reminders,
    dispatch_meeting_reminders,
    dispatch_monthly_contribution_reminders,
)
from welfare.models import WelfareEventType
from welfare.services import approve_welfare_claim, disburse_welfare_claim, submit_welfare_claim


def _pdf_upload(name: str = "audit.pdf") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, b"%PDF-1.4\n%Test Audit\n%%EOF\n", content_type="application/pdf")


@override_settings(
    MEDIA_ROOT=tempfile.mkdtemp(prefix="g10_rep_test_"),
    G10_SMS_ENABLED=True,
    G10_SMS_BACKEND="memory",
)
class DashboardsReportsAndRemindersTests(TestCase):
    """End-to-end verification of role dashboards, all 7 PDF/Excel reports, SMS & automated reminders."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "G10RepPass2026!"

        cls.chairperson = User.objects.create_user(
            email="chair.rep@g10.test",
            phone_number="0780100001",
            password=cls.password,
            first_name="Grace",
            last_name="Chair",
            role=UserRole.CHAIRPERSON,
            account_status="ACTIVE",
        )
        cls.secretary = User.objects.create_user(
            email="sec.rep@g10.test",
            phone_number="0780100002",
            password=cls.password,
            first_name="Samuel",
            last_name="Secretary",
            role=UserRole.SECRETARY,
            account_status="ACTIVE",
        )
        cls.treasurer = User.objects.create_user(
            email="treas.rep@g10.test",
            phone_number="0780100003",
            password=cls.password,
            first_name="Beatrice",
            last_name="Treasurer",
            role=UserRole.TREASURER,
            account_status="ACTIVE",
        )
        cls.chief_whip = User.objects.create_user(
            email="whip.rep@g10.test",
            phone_number="0780100004",
            password=cls.password,
            first_name="David",
            last_name="Whip",
            role=UserRole.CHIEF_WHIP,
            account_status="ACTIVE",
        )
        cls.auditor = User.objects.create_user(
            email="aud.rep@g10.test",
            phone_number="0780100005",
            password=cls.password,
            first_name="Ruth",
            last_name="Auditor",
            role=UserRole.AUDITOR,
            account_status="ACTIVE",
        )
        cls.admin_user = User.objects.create_user(
            email="admin.rep@g10.test",
            phone_number="0780100006",
            password=cls.password,
            first_name="Peter",
            last_name="Admin",
            role=UserRole.SYSTEM_ADMIN,
            account_status="ACTIVE",
        )
        cls.member1_user = User.objects.create_user(
            email="m1.rep@g10.test",
            phone_number="0780100007",
            password=cls.password,
            first_name="Alice",
            last_name="Wanjiku",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )
        cls.member2_user = User.objects.create_user(
            email="m2.rep@g10.test",
            phone_number="0780100008",
            password=cls.password,
            first_name="Brian",
            last_name="Barasa",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )

        cls.member1 = Member.objects.create(
            user=cls.member1_user,
            full_name="Alice Wanjiku",
            id_number="38000001",
            phone="+254780100007",
            email="m1.rep@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )
        cls.member2 = Member.objects.create(
            user=cls.member2_user,
            full_name="Brian Barasa",
            id_number="38000002",
            phone="+254780100008",
            email="m2.rep@g10.test",
            date_joined=date(2019, 4, 28),
            membership_type=MembershipType.FOUNDING,
            status=MemberStatus.ACTIVE,
        )

    def setUp(self):
        invalidate_constitution_cache()
        sms_outbox.clear()
        mail.outbox.clear()

    def tearDown(self):
        invalidate_constitution_cache()

    def _seed_group_activity(self):
        """Seed realistic shares, loan, welfare claim, fine, meeting, dividend cycle & audit report."""
        record_contribution_payment(
            member=self.member1,
            recorded_by=self.treasurer,
            payment_date=date(2026, 1, 10),
            entry_share_amount=Decimal("100000.00"),
            monthly_share_amount=Decimal("15000.00"),
            welfare_amount=Decimal("1500.00"),
            period_year=2026,
            period_month=1,
        )
        ensure_monthly_obligations(2026, 10, member=self.member2)

        # Short-term loan for member1 (disbursed 2026-06-01 -> Inst #1 due 2026-07-01)
        loan = create_loan_application(
            member=self.member1,
            loan_type=LoanType.SHORT_TERM,
            requested_amount=Decimal("30000.00"),
            tenure_months=3,
            purpose="Agribusiness",
            created_by=self.member1_user,
            application_date=date(2026, 6, 1),
        )
        for voter in (self.member1, self.member2):
            cast_loan_approval_vote(loan=loan, voter=voter, decision=VoteDecision.APPROVED, comment="OK")
        disburse_loan(loan=loan, disbursed_by=self.treasurer, disbursement_date=date(2026, 6, 1))

        # Welfare claim & payout
        claim = submit_welfare_claim(
            member=self.member1,
            event_type=WelfareEventType.SICK_SPOUSE,
            event_date=date(2026, 5, 10),
            beneficiary_name="Spouse Wanjiku",
            description="Hospital admission.",
            submitted_by=self.member1_user,
        )
        approve_welfare_claim(claim=claim, approved_by=self.chairperson)
        disburse_welfare_claim(claim=claim, disbursed_by=self.treasurer, disbursed_date=date(2026, 5, 12))

        # Unpaid Chief Whip fine on member2
        raise_fine(
            member=self.member2,
            fine_type=FineType.LATENESS,
            raised_by=self.chief_whip,
            incident_date=date(2026, 5, 5),
            description="Arrived 30 mins late",
        )

        # Scheduled meeting & Audit Report + Finding
        schedule_meeting(
            title="October Regular Meeting",
            meeting_type=MeetingType.REGULAR,
            scheduled_date=date(2026, 11, 1),
            venue="Kitale Club",
            agenda="Loans & AGM prep",
            called_by=self.secretary,
        )
        report = submit_audit_report(
            title="FY 2026 Mid-Year Audit",
            financial_year=2026,
            period_start=date(2026, 1, 1),
            period_end=date(2026, 6, 30),
            opinion=AuditOpinion.UNQUALIFIED,
            executive_summary="All ledgers reconciled cleanly.",
            report_file=_pdf_upload("midyear_2026.pdf"),
            submitted_by=self.auditor,
        )
        add_audit_finding(
            report=report,
            area="Contributions",
            title="Send Earlier Month-End Reminders",
            severity=FindingSeverity.LOW,
            description="Members benefit from 5-day reminders.",
            recommendation="Enable automated send_g10_reminders cron.",
            responsible_officer=self.treasurer,
            created_by=self.auditor,
        )
        return loan

    # ------------------------------------------------------------------
    # 1. Role-Based Dashboards for ALL 7 Constitutional Roles
    # ------------------------------------------------------------------

    def test_role_based_dashboards_render_distinct_desks_for_all_seven_roles(self):
        expected_desks = [
            (self.member1_user, "My Member Financial Portal"),
            (self.treasurer, "Treasurer Financial Operations Desk"),
            (self.chairperson, "Chairperson Executive Governance Desk"),
            (self.secretary, "Secretary Statutory, Minutes & Next of Kin Desk"),
            (self.chief_whip, "Chief Whip Attendance, Fines & Discipline Desk"),
            (self.auditor, "Independent Auditor Assurance Desk"),
            (self.admin_user, "System Administration & Platform Oversight"),
        ]
        from django.utils.html import escape

        url = reverse("dashboard")
        for user, desk_title in expected_desks:
            self.client.force_login(user)
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Dashboard failed for role {user.role}")
            self.assertContains(resp, escape(desk_title))
            self.assertContains(resp, "All 11 Modules Live")

    # ------------------------------------------------------------------
    # 2. All 7 Reports — HTML, Valid PDF & Valid Excel (.xlsx) + RBAC
    # ------------------------------------------------------------------

    def test_all_seven_reports_html_pdf_excel_and_rbac(self):
        self._seed_group_activity()

        # Treasurer can access Reports Hub & ALL 7 reports in HTML, PDF, and Excel (.xlsx)
        self.client.force_login(self.treasurer)
        self.assertEqual(self.client.get(reverse("reports:hub")).status_code, 200)

        report_urls = [
            (reverse("reports:member_statement", args=[self.member1.pk]), False),
            (reverse("reports:group_summary") + "?year=2026", True),
            (reverse("reports:arrears"), True),
            (reverse("reports:loan_portfolio"), True),
            (reverse("reports:upcoming_meetings"), True),
            (reverse("reports:dividends") + "?year=2026", True),
            (reverse("reports:audits"), True),
        ]

        for base_url, has_html_view in report_urls:
            sep = "&" if "?" in base_url else "?"
            if has_html_view:
                html_resp = self.client.get(base_url)
                self.assertEqual(html_resp.status_code, 200, f"HTML failed for {base_url}")

            # Verify valid ReportLab PDF bytes
            pdf_resp = self.client.get(f"{base_url}{sep}export=pdf")
            self.assertEqual(pdf_resp.status_code, 200, f"PDF failed for {base_url}")
            self.assertEqual(pdf_resp["Content-Type"], "application/pdf")
            self.assertTrue(pdf_resp.content.startswith(b"%PDF-"), f"Invalid PDF header for {base_url}")
            self.assertGreater(len(pdf_resp.content), 800)

            # Verify valid OpenPyXL Excel (.xlsx) workbook parseable back into sheets
            xlsx_resp = self.client.get(f"{base_url}{sep}export=xlsx")
            self.assertEqual(xlsx_resp.status_code, 200, f"Excel failed for {base_url}")
            self.assertIn("spreadsheetml", xlsx_resp["Content-Type"])
            wb = load_workbook(BytesIO(xlsx_resp.content))
            self.assertGreaterEqual(len(wb.sheetnames), 1)
            ws = wb[wb.sheetnames[0]]
            self.assertIn("G-10 Self Help Group", str(ws["A1"].value))

        # RBAC: Member 1 can export OWN statement PDF/Excel, CANNOT export Member 2's statement or Group Summary
        self.client.force_login(self.member1_user)
        self.assertEqual(
            self.client.get(reverse("reports:member_statement", args=[self.member1.pk]) + "?export=pdf").status_code,
            200,
        )
        self.assertEqual(
            self.client.get(reverse("reports:member_statement", args=[self.member2.pk]) + "?export=pdf").status_code,
            403,
        )
        self.assertEqual(self.client.get(reverse("reports:group_summary")).status_code, 403)
        self.assertEqual(self.client.get(reverse("reports:arrears")).status_code, 403)
        # Members CAN view Upcoming Meetings & Audit Reports
        self.assertEqual(self.client.get(reverse("reports:upcoming_meetings")).status_code, 200)
        self.assertEqual(self.client.get(reverse("reports:audits")).status_code, 200)

        # Chief Whip CAN access Consolidated Arrears Report
        self.client.force_login(self.chief_whip)
        self.assertEqual(self.client.get(reverse("reports:arrears")).status_code, 200)

    # ------------------------------------------------------------------
    # 3. Meetings RBAC, Constitutional Calendar & Multi-Channel Notices
    # ------------------------------------------------------------------

    def test_meetings_rbac_calendar_math_and_sms_email_notice_dispatch(self):
        # First Sunday calculation check (Nov 2026 starts on Sunday Nov 1!)
        self.assertEqual(first_sunday_of_month(2026, 11), date(2026, 11, 1))
        self.assertEqual(next_first_sunday(date(2026, 10, 29)), date(2026, 11, 1))

        # AGM Deadline info: Nov 28 - 30 days = Oct 29
        agm_info = get_agm_deadline_info(2026, as_of_date=date(2026, 10, 25))
        self.assertEqual(agm_info["agm_latest_date"], date(2026, 11, 28))
        self.assertEqual(agm_info["notice_deadline_date"], date(2026, 10, 29))
        self.assertEqual(agm_info["days_until_notice_deadline"], 4)
        self.assertFalse(agm_info["is_notice_overdue"])

        # Emergency Meeting strictly Chairperson ONLY
        with self.assertRaises(PermissionDenied):
            schedule_meeting(
                title="Unauthorized Emergency",
                meeting_type=MeetingType.EMERGENCY,
                scheduled_date=date(2026, 10, 20),
                called_by=self.secretary,
            )

        # Chairperson schedules Emergency Meeting & issues notice -> In-App + Email + SMS!
        em = schedule_meeting(
            title="Emergency Land Acquisition Review",
            meeting_type=MeetingType.EMERGENCY,
            scheduled_date=date(2026, 10, 20),
            venue="Kitale CBD",
            agenda="Approve urgent land search",
            called_by=self.chairperson,
        )
        sent = send_meeting_notice(meeting=em, issued_by=self.chairperson, send_sms=True)
        self.assertEqual(sent, 2)  # member1 + member2
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(len(sms_outbox), 2)
        self.assertEqual(sms_outbox[0]["to"], "+254780100007")
        self.assertEqual(SMSLog.objects.count(), 2)

    # ------------------------------------------------------------------
    # 4. SMS Normalization & All 4 Automated Constitutional Reminders
    # ------------------------------------------------------------------

    def test_sms_normalization_and_all_four_idempotent_constitutional_reminders(self):
        self.assertEqual(normalize_kenya_phone("0712 345 678"), "+254712345678")
        self.assertEqual(normalize_kenya_phone("254712345678"), "+254712345678")
        self.assertEqual(normalize_kenya_phone("+254712345678"), "+254712345678")

        self._seed_group_activity()
        # Clear notifications/outboxes generated during fixture setup
        Notification.objects.all().delete()
        ReminderDispatchLog.objects.all().delete()
        SMSLog.objects.all().delete()
        mail.outbox.clear()
        sms_outbox.clear()

        # 1. Monthly Contribution Reminder (2026-10-28: 3 days before Oct 31; member1 & member2 both owe Oct)
        # First pay member1's Oct contribution so ONLY member2 should be reminded!
        record_contribution_payment(
            member=self.member1,
            recorded_by=self.treasurer,
            payment_date=date(2026, 10, 15),
            monthly_share_amount=Decimal("15000.00"),
            welfare_amount=Decimal("1500.00"),
            period_year=2026,
            period_month=10,
        )
        c1 = dispatch_monthly_contribution_reminders(as_of_date=date(2026, 10, 28), send_sms=True)
        self.assertEqual(c1, 1)  # ONLY member2!
        self.assertEqual(dispatch_monthly_contribution_reminders(as_of_date=date(2026, 10, 28), send_sms=True), 0)

        # 2. Loan Installment Reminder (2026-06-26: 5 days before Inst #1 due 2026-07-01 for member1)
        l1 = dispatch_loan_installment_reminders(as_of_date=date(2026, 6, 26), send_sms=True)
        self.assertEqual(l1, 1)
        self.assertEqual(dispatch_loan_installment_reminders(as_of_date=date(2026, 6, 26), send_sms=True), 0)

        # 3. Upcoming Meeting Reminder (2026-10-28: 4 days before Nov 1 scheduled regular meeting)
        m1 = dispatch_meeting_reminders(as_of_date=date(2026, 10, 28), send_sms=True)
        self.assertEqual(m1, 2)  # Both active members reminded
        self.assertEqual(dispatch_meeting_reminders(as_of_date=date(2026, 10, 28), send_sms=True), 0)

        # 4. AGM 30-Day Notice Deadline Reminder (2026-10-25: 4 days before Oct 29 deadline -> Chair & Secretary!)
        a1 = dispatch_agm_notice_deadline_reminders(as_of_date=date(2026, 10, 25), send_sms=True)
        self.assertEqual(a1, 2)  # Chairperson + Secretary
        self.assertEqual(dispatch_agm_notice_deadline_reminders(as_of_date=date(2026, 10, 25), send_sms=True), 0)

        # Verify In-App + Email + SMS all received all 6 dispatched reminders!
        self.assertEqual(ReminderDispatchLog.objects.count(), 6)
        self.assertEqual(Notification.objects.count(), 6)
        self.assertEqual(len(mail.outbox), 6)
        self.assertEqual(len(sms_outbox), 6)
        self.assertEqual(SMSLog.objects.count(), 6)

        # Once AGM notice IS issued (>=30 days ahead), AGM deadline reminder sends 0 even on 2026-11-02
        schedule_meeting(
            title="2026 Annual General Meeting",
            meeting_type=MeetingType.AGM,
            scheduled_date=date(2026, 11, 25),
            venue="Kitale",
            called_by=self.secretary,
            issue_notice_now=True,
            notice_date=date(2026, 10, 20),
            send_sms=False,
        )
        self.assertEqual(dispatch_agm_notice_deadline_reminders(as_of_date=date(2026, 11, 2), send_sms=True), 0)

        # Management command runs cleanly
        out = StringIO()
        call_command("send_g10_reminders", "--date=2026-10-28", stdout=out)
        self.assertIn("Dispatched", out.getvalue())
