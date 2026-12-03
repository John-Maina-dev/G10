"""
Comprehensive tests for the G-10 Meetings module:
- First-Sunday regular meeting calculation & AGM 30-day notice deadline calculator
- Strict constitutional RBAC (Emergency meetings strictly Chairperson-only; Regular/AGM/Minutes Chair & Secretary only)
- Multi-channel meeting notices (In-App + Email + SMS-ready)
- Strict magic-byte file upload validation on meeting minutes PDFs
- Immutable AuditLog recording of meeting lifecycle transitions
"""

from datetime import date
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from accounts.models import User, UserRole
from core.audit import verify_audit_log_chain
from core.models import AuditCategory, AuditLog, Notification, NotificationCategory, SMSLog
from finance.models import Fine, FineType
from governance.models import RegularMeetingRollCall
from meetings.models import (
    AgendaSectionCode,
    Meeting,
    MeetingAttendanceStatus,
    MeetingStatus,
    MeetingType,
)
from meetings.services import (
    confirm_meeting_minutes,
    first_sunday_of_month,
    get_agm_deadline_info,
    record_meeting_attendance,
    record_meeting_minutes,
    schedule_meeting,
    send_meeting_notice,
    update_agenda_item,
)
from members.models import Member, MemberStatus


class G10MeetingsAndSecurityTests(TestCase):
    """End-to-end verification of Meetings calendar, RBAC walls, notices, upload security & audit log."""

    @classmethod
    def setUpTestData(cls):
        cls.password = "G10MtgPass!2026"
        cls.chair = User.objects.create_user(
            email="mtg.chair@g10.co.ke",
            password=cls.password,
            first_name="Alice",
            last_name="Chair",
            phone_number="+254700002001",
            role=UserRole.CHAIRPERSON,
            account_status="ACTIVE",
        )
        cls.secretary = User.objects.create_user(
            email="mtg.sec@g10.co.ke",
            password=cls.password,
            first_name="Brian",
            last_name="Secretary",
            phone_number="+254700002002",
            role=UserRole.SECRETARY,
            account_status="ACTIVE",
        )
        cls.treasurer = User.objects.create_user(
            email="mtg.treas@g10.co.ke",
            password=cls.password,
            first_name="Clara",
            last_name="Treasurer",
            phone_number="+254700002003",
            role=UserRole.TREASURER,
            account_status="ACTIVE",
        )
        cls.chief_whip = User.objects.create_user(
            email="mtg.whip@g10.co.ke",
            password=cls.password,
            first_name="Edward",
            last_name="Whip",
            phone_number="+254700002005",
            role=UserRole.CHIEF_WHIP,
            account_status="ACTIVE",
        )
        cls.member_user = User.objects.create_user(
            email="mtg.member@g10.co.ke",
            password=cls.password,
            first_name="Daniel",
            last_name="Member",
            phone_number="+254700002004",
            role=UserRole.MEMBER,
            account_status="ACTIVE",
        )
        cls.member = Member.objects.create(
            user=cls.member_user,
            member_number="G10-MTG-01",
            full_name="Daniel Member",
            id_number="39200001",
            phone="+254700002004",
            email="mtg.member@g10.co.ke",
            date_joined=date(2024, 1, 15),
            status=MemberStatus.ACTIVE,
        )

    def test_01_constitutional_calendar_and_agm_notice_deadline(self):
        # First Sunday of Nov 2026 is Nov 1, 2026 (Sunday)
        self.assertEqual(first_sunday_of_month(2026, 11), date(2026, 11, 1))
        # First Sunday of Dec 2026 is Dec 6, 2026 (Sunday)
        self.assertEqual(first_sunday_of_month(2026, 12), date(2026, 12, 6))

        # AGM deadline (Nov 28) minus 30-day constitutional notice -> Oct 29
        info_before = get_agm_deadline_info(2026, as_of_date=date(2026, 10, 20))
        self.assertEqual(info_before["agm_latest_date"], date(2026, 11, 28))
        self.assertEqual(info_before["notice_deadline_date"], date(2026, 10, 29))
        self.assertFalse(info_before["is_notice_overdue"])

        info_overdue = get_agm_deadline_info(2026, as_of_date=date(2026, 11, 2))
        self.assertTrue(info_overdue["is_notice_overdue"])

    def test_02_meeting_rbac_walls_and_emergency_chairperson_only(self):
        schedule_url = reverse("meetings:schedule")

        # Secretary CANNOT call an Emergency Meeting (403 at view & service layer)
        with self.assertRaises(PermissionDenied):
            schedule_meeting(
                title="Unauthorized Emergency",
                meeting_type=MeetingType.EMERGENCY,
                scheduled_date=date(2026, 12, 10),
                called_by=self.secretary,
            )

        for denied_user in (self.secretary, self.treasurer, self.member_user):
            self.client.force_login(denied_user)
            resp = self.client.post(
                schedule_url,
                {
                    "title": "Emergency Attempt",
                    "meeting_type": MeetingType.EMERGENCY,
                    "scheduled_date": "2026-12-10",
                    "venue": "Kitale",
                },
            )
            self.assertEqual(resp.status_code, 403, f"{denied_user.role} must not call emergency meeting")

        # Ordinary member & Treasurer CANNOT schedule regular meetings (403 even on malformed POST!)
        for denied_user in (self.treasurer, self.member_user):
            self.client.force_login(denied_user)
            resp = self.client.post(schedule_url, {"meeting_type": MeetingType.REGULAR})
            self.assertEqual(resp.status_code, 403)

        # Chairperson CAN call an Emergency Meeting and issue notice immediately
        self.client.force_login(self.chair)
        ok_resp = self.client.post(
            schedule_url,
            {
                "title": "Urgent Welfare & Bank Mandate Emergency Meeting",
                "meeting_type": MeetingType.EMERGENCY,
                "scheduled_date": "2026-12-10",
                "venue": "Kitale Town Hall",
                "agenda": "Approve emergency welfare response",
                "issue_notice_now": "on",
            },
        )
        self.assertEqual(ok_resp.status_code, 302)
        emg = Meeting.objects.get(meeting_type=MeetingType.EMERGENCY)
        self.assertEqual(emg.status, MeetingStatus.NOTICE_SENT)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.member_user, category=NotificationCategory.MEETING
            ).exists()
        )
        self.assertTrue(SMSLog.objects.filter(recipient=self.member_user).exists())

    def test_03_minutes_upload_validation_and_audit_log_chain(self):
        mtg = schedule_meeting(
            title="December First Sunday Regular Meeting",
            meeting_type=MeetingType.REGULAR,
            scheduled_date=date(2026, 12, 6),
            venue="Kitale",
            called_by=self.secretary,
        )
        minutes_url = reverse("meetings:record_minutes", kwargs={"pk": mtg.pk})

        # Member & Treasurer get immediate 403 even with invalid/empty POST payload
        for denied_user in (self.member_user, self.treasurer):
            self.client.force_login(denied_user)
            resp = self.client.post(minutes_url, {})
            self.assertEqual(resp.status_code, 403)

        # Secretary uploading a spoofed PDF is rejected cleanly (meeting stays SCHEDULED)
        self.client.force_login(self.secretary)
        bad_resp = self.client.post(
            minutes_url,
            {
                "minutes_summary": "Resolutions adopted.",
                "minutes_document": SimpleUploadedFile("spoof.pdf", b"<html>evil</html>"),
            },
        )
        self.assertEqual(bad_resp.status_code, 302)
        mtg.refresh_from_db()
        self.assertEqual(mtg.status, MeetingStatus.SCHEDULED)

        # Secretary uploading a genuine PDF marks meeting HELD and records AuditLog
        good_resp = self.client.post(
            minutes_url,
            {
                "minutes_summary": "Confirmed quorum, reviewed shares & approved resolutions.",
                "minutes_document": SimpleUploadedFile(
                    "dec_2026_minutes.pdf",
                    b"%PDF-1.4\n%G10 Official Minutes\n",
                    content_type="application/pdf",
                ),
            },
        )
        self.assertEqual(good_resp.status_code, 302)
        mtg.refresh_from_db()
        self.assertEqual(mtg.status, MeetingStatus.HELD)
        self.assertTrue(bool(mtg.minutes_document.name))

        # AuditLog recorded meeting creation & HELD update with intact SHA-256 chain
        self.assertTrue(
            AuditLog.objects.filter(category=AuditCategory.GOVERNANCE, action="MEETING_CREATED").exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(category=AuditCategory.GOVERNANCE, action="MEETING_HELD").exists()
        )
        self.assertTrue(verify_audit_log_chain()["is_valid"])

    def test_04_constitutional_agendas_agm_guardrails_chief_whip_roll_call_and_confirmation(self):
        # 1. Regular meeting rejects non-first-Sunday date by default
        with self.assertRaises(ValidationError):
            schedule_meeting(
                title="Invalid Regular Date",
                meeting_type=MeetingType.REGULAR,
                scheduled_date=date(2026, 12, 10),  # Thursday, not 1st Sunday (Dec 6)
                called_by=self.secretary,
            )

        # 2. Valid Regular meeting auto-seeds the exact 8-part constitutional agenda
        reg = schedule_meeting(
            title="January 2027 Regular Meeting",
            meeting_type=MeetingType.REGULAR,
            scheduled_date=date(2027, 1, 3),  # 1st Sunday of Jan 2027
            called_by=self.secretary,
        )
        agenda_codes = list(reg.agenda_items.order_by("order").values_list("section_code", flat=True))
        self.assertEqual(
            agenda_codes,
            [
                AgendaSectionCode.PRAYER,
                AgendaSectionCode.ATTENDANCE,
                AgendaSectionCode.PREVIOUS_MINUTES,
                AgendaSectionCode.AGENDAS,
                AgendaSectionCode.MONEY_COLLECTION,
                AgendaSectionCode.TREASURER_REPORT,
                AgendaSectionCode.TIMEKEEPER_REPORT,
                AgendaSectionCode.AOB,
            ],
        )
        # Update an agenda item note & completion
        first_item = reg.agenda_items.get(order=1)
        update_agenda_item(item=first_item, updated_by=self.secretary, notes="Led by Chair", is_completed=True)
        first_item.refresh_from_db()
        self.assertTrue(first_item.is_completed)
        self.assertEqual(first_item.notes, "Led by Chair")

        # 3. AGM past 4th week of November (Nov 28) is rejected
        with self.assertRaises(ValidationError):
            schedule_meeting(
                title="Late December AGM",
                meeting_type=MeetingType.AGM,
                scheduled_date=date(2026, 12, 5),
                called_by=self.chair,
            )

        # 4. Valid AGM auto-seeds fixed AGM agenda and enforces >= 30 days advance notice
        agm = schedule_meeting(
            title="2026 Annual General Meeting",
            meeting_type=MeetingType.AGM,
            scheduled_date=date(2026, 11, 22),
            called_by=self.chair,
        )
        self.assertEqual(agm.agenda_items.count(), 10)
        # Fewer than 30 days notice -> rejected
        with self.assertRaises(ValidationError):
            send_meeting_notice(meeting=agm, issued_by=self.secretary, notice_date=date(2026, 11, 5))
        # >= 30 days notice -> succeeds
        send_meeting_notice(meeting=agm, issued_by=self.secretary, notice_date=date(2026, 10, 20), send_sms=False)
        agm.refresh_from_db()
        self.assertEqual(agm.status, MeetingStatus.NOTICE_SENT)

        # 5. Chief Whip-only attendance & time-keeper roll call auto-raises constitutional fines
        with self.assertRaises(PermissionDenied):
            record_meeting_attendance(
                meeting=reg,
                member=self.member,
                status=MeetingAttendanceStatus.LATE,
                recorded_by=self.secretary,
            )
        att = record_meeting_attendance(
            meeting=reg,
            member=self.member,
            status=MeetingAttendanceStatus.LATE,
            drunk_and_disorderly=True,
            apology_reason="Arrived 25 mins late",
            recorded_by=self.chief_whip,
        )
        self.assertIsNotNone(att.auto_fine)
        self.assertEqual(att.auto_fine.fine_type, FineType.LATENESS)
        self.assertEqual(att.auto_fine.amount, Decimal("500.00"))
        self.assertIsNotNone(att.disorderly_fine)
        self.assertEqual(att.disorderly_fine.fine_type, FineType.DRUNK_AND_DISORDERLY)
        self.assertEqual(att.disorderly_fine.amount, Decimal("5000.00"))
        # Synced with governance roll-call table for 3-consecutive-absence tracking
        self.assertTrue(
            RegularMeetingRollCall.objects.filter(
                member=self.member, meeting_date=date(2027, 1, 3)
            ).exists()
        )
        self.assertEqual(Fine.objects.filter(member=self.member).count(), 2)

        # 6. Formal confirmation of recorded minutes
        record_meeting_minutes(meeting=reg, minutes_summary="All 8 items completed.", recorded_by=self.secretary)
        confirm_meeting_minutes(meeting=reg, confirmed_by=self.chair)
        reg.refresh_from_db()
        self.assertTrue(reg.is_minutes_confirmed)
        self.assertEqual(reg.minutes_confirmed_by, self.chair)

