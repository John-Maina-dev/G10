"""
Meetings models for G-10 Self Help Group (Constitution Chapter 9):
- Regular Monthly Meetings (First Sunday of every month, fixed 8-part constitutional agenda)
- Annual General Meetings (AGM — no later than 4th week of November, >=30 days advance notice, fixed AGM agenda)
- Special General Meetings
- Emergency Meetings (called strictly by the Chairperson at short notice)
- Structured `MeetingAgendaItem` checklist & Chief Whip `MeetingAttendance` time-keeper roll call
  linked directly to automatic constitutional fines and 3-consecutive-absence monitoring.
"""

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone

from core.constants import RecordSource
from core.validators import validate_safe_document_upload
from members.models import Member


class MeetingType(models.TextChoices):
    REGULAR = "REGULAR", "Regular Monthly Meeting (1st Sunday)"
    AGM = "AGM", "Annual General Meeting (AGM)"
    SPECIAL_GM = "SPECIAL_GM", "Special General Meeting"
    EMERGENCY = "EMERGENCY", "Emergency Meeting (Chairperson)"


class MeetingStatus(models.TextChoices):
    SCHEDULED = "SCHEDULED", "Scheduled (Notice Pending)"
    NOTICE_SENT = "NOTICE_SENT", "Official Notice Issued"
    HELD = "HELD", "Held & Minuted"
    CANCELLED = "CANCELLED", "Cancelled"


class AgendaSectionCode(models.TextChoices):
    """Exact constitutional agenda sections for Regular Meetings (8 parts) and AGM fixed agenda."""

    PRAYER = "PRAYER", "1. Opening Prayer"
    ATTENDANCE = "ATTENDANCE", "2. Attendance & Apologies"
    PREVIOUS_MINUTES = "PREVIOUS_MINUTES", "3. Confirmation of Previous Minutes"
    AGENDAS = "AGENDAS", "4. Agendas / Main Business"
    MONEY_COLLECTION = "MONEY_COLLECTION", "5. Money Collection (Shares, Loans & Welfare)"
    TREASURER_REPORT = "TREASURER_REPORT", "6. Treasurer's Financial Report"
    TIMEKEEPER_REPORT = "TIMEKEEPER_REPORT", "7. Chief Whip / Time-Keeper's Report"
    AOB = "AOB", "8. Any Other Business (AOB)"
    AGM_FIXED_ITEM = "AGM_FIXED_ITEM", "AGM Fixed Constitutional Item"
    CUSTOM = "CUSTOM", "Additional Agenda Item"


class MeetingAttendanceStatus(models.TextChoices):
    """Chief Whip roll-call / time-keeper classifications mapped to constitutional fines."""

    PRESENT_ON_TIME = "PRESENT_ON_TIME", "Present (On Time)"
    LATE = "LATE", "Late (Fine: Ksh 500)"
    ABSENT_WITH_APOLOGY = "ABSENT_WITH_APOLOGY", "Absent With Apology (Fine: Ksh 1,000)"
    ABSENT_WITHOUT_APOLOGY = "ABSENT_WITHOUT_APOLOGY", "Absent Without Apology (Fine: Ksh 2,000)"


class Meeting(models.Model):
    """Scheduled G-10 group meeting with constitutional notice tracking, agenda, minutes & confirmation."""

    meeting_code = models.CharField(max_length=30, unique=True, db_index=True)
    title = models.CharField(max_length=200)
    meeting_type = models.CharField(
        max_length=20,
        choices=MeetingType.choices,
        default=MeetingType.REGULAR,
        db_index=True,
    )
    scheduled_date = models.DateField(db_index=True)
    start_time = models.TimeField(null=True, blank=True)
    venue = models.CharField(max_length=200, default="Kitale")
    agenda = models.TextField(blank=True)
    notice_required_days = models.PositiveSmallIntegerField(
        default=0,
        help_text="Minimum advance notice days (snapshotted from AGM_NOTICE_DAYS for AGMs).",
    )
    notice_sent_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=MeetingStatus.choices,
        default=MeetingStatus.SCHEDULED,
        db_index=True,
    )
    minutes_summary = models.TextField(blank=True)
    minutes_document = models.FileField(
        upload_to="meetings/minutes/",
        blank=True,
        null=True,
        validators=[validate_safe_document_upload],
        help_text="Optional signed minutes PDF/document.",
    )
    minutes_confirmed_at_meeting = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="confirmed_previous_minutes",
        help_text="Subsequent meeting where these minutes were formally confirmed.",
    )
    minutes_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="confirmed_meeting_minutes",
    )
    minutes_confirmed_at = models.DateTimeField(null=True, blank=True)
    called_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="called_meetings",
    )
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    backdate_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["scheduled_date", "start_time", "id"]
        indexes = [
            models.Index(fields=["status", "scheduled_date"]),
            models.Index(fields=["meeting_type", "scheduled_date"]),
        ]
        verbose_name = "Group Meeting"
        verbose_name_plural = "Group Meetings"

    def get_absolute_url(self) -> str:
        return reverse("meetings:detail", kwargs={"pk": self.pk})

    @property
    def is_upcoming(self) -> bool:
        return self.status in {MeetingStatus.SCHEDULED, MeetingStatus.NOTICE_SENT} and (
            self.scheduled_date >= timezone.localdate()
        )

    @property
    def is_minutes_confirmed(self) -> bool:
        return self.minutes_confirmed_at is not None

    @property
    def status_badge_class(self) -> str:
        return {
            MeetingStatus.SCHEDULED: "warning text-dark",
            MeetingStatus.NOTICE_SENT: "primary",
            MeetingStatus.HELD: "success",
            MeetingStatus.CANCELLED: "secondary",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.meeting_code} — {self.title} ({self.scheduled_date})"


class MeetingAgendaItem(models.Model):
    """Structured constitutional agenda item auto-seeded for Regular (8-part) and AGM meetings."""

    meeting = models.ForeignKey(
        Meeting,
        on_delete=models.CASCADE,
        related_name="agenda_items",
    )
    order = models.PositiveSmallIntegerField()
    section_code = models.CharField(
        max_length=25,
        choices=AgendaSectionCode.choices,
        default=AgendaSectionCode.CUSTOM,
    )
    title = models.CharField(max_length=200)
    notes = models.TextField(blank=True)
    is_mandatory = models.BooleanField(default=True)
    is_completed = models.BooleanField(default=False)

    class Meta:
        ordering = ["order", "id"]
        unique_together = [("meeting", "order")]
        verbose_name = "Meeting Agenda Item"
        verbose_name_plural = "Meeting Agenda Items"

    def __str__(self) -> str:
        return f"{self.meeting.meeting_code} #{self.order}: {self.title}"


class MeetingAttendance(models.Model):
    """
    Chief Whip time-keeper roll-call record for a specific `Meeting`.

    Automatically generates constitutional fines (lateness, absence with/without apology,
    drunk & disorderly) and syncs with `governance.MeetingAttendanceRecord` for the
    3-consecutive-missed-regular-meetings trigger.
    """

    meeting = models.ForeignKey(
        Meeting,
        on_delete=models.CASCADE,
        related_name="attendance_records",
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="group_meeting_attendance",
    )
    status = models.CharField(
        max_length=30,
        choices=MeetingAttendanceStatus.choices,
        default=MeetingAttendanceStatus.PRESENT_ON_TIME,
    )
    arrival_time = models.TimeField(null=True, blank=True)
    drunk_and_disorderly = models.BooleanField(default=False)
    apology_reason = models.CharField(max_length=255, blank=True)
    auto_fine = models.ForeignKey(
        "finance.Fine",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="meeting_attendance_links",
    )
    disorderly_fine = models.ForeignKey(
        "finance.Fine",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="meeting_disorderly_links",
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_group_meeting_attendance",
    )
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["member__member_number"]
        unique_together = [("meeting", "member")]
        indexes = [
            models.Index(fields=["meeting", "status"]),
            models.Index(fields=["member", "status"]),
        ]
        verbose_name = "Meeting Attendance (Time-Keeper)"
        verbose_name_plural = "Meeting Attendance Records (Time-Keeper)"

    def __str__(self) -> str:
        return f"{self.meeting.meeting_code} | {self.member.member_number}: {self.get_status_display()}"
