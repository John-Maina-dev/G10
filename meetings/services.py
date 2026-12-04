"""
Services for G-10 Meetings & Constitutional Calendar Enforcement (Chapter 9):
- First Sunday regular monthly meeting date computation + exact 8-part constitutional agenda
- AGM 4th-week-of-November deadline (<= Nov 28), >=30 days advance notice validation, and fixed AGM agenda
- Role-enforced meeting scheduling (Emergency meetings strictly Chairperson-only!)
- Multi-channel meeting notice dispatch (In-App + Email + SMS-ready)
- Chief Whip Time-Keeper attendance recording with automatic constitutional fine generation
  and 3-consecutive-regular-meeting absence sync
- Formal confirmation of meeting minutes
"""

from datetime import date, time, timedelta
import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.permissions import PermissionCode, has_role_permission
from core.constants import ConstitutionKey
from core.models import NotificationCategory
from core.notifications import notify_users
from core.services import get_int_setting, get_text_setting
from meetings.models import (
    AgendaSectionCode,
    Meeting,
    MeetingAgendaItem,
    MeetingAttendance,
    MeetingAttendanceStatus,
    MeetingStatus,
    MeetingType,
)
from members.models import Member, MemberStatus

# Exact 8-part Regular Monthly Meeting constitutional agenda
REGULAR_MEETING_CONSTITUTIONAL_AGENDA: tuple[tuple[int, str, str], ...] = (
    (1, AgendaSectionCode.PRAYER, "Prayer"),
    (2, AgendaSectionCode.ATTENDANCE, "Attendance"),
    (3, AgendaSectionCode.PREVIOUS_MINUTES, "Previous Minutes"),
    (4, AgendaSectionCode.AGENDAS, "Agendas"),
    (5, AgendaSectionCode.MONEY_COLLECTION, "Money Collection"),
    (6, AgendaSectionCode.TREASURER_REPORT, "Treasurer Report"),
    (7, AgendaSectionCode.TIMEKEEPER_REPORT, "Time-Keeper Report"),
    (8, AgendaSectionCode.AOB, "AOB (Any Other Business)"),
)

# Fixed Constitutional AGM Agenda
AGM_FIXED_CONSTITUTIONAL_AGENDA: tuple[tuple[int, str, str], ...] = (
    (1, AgendaSectionCode.PRAYER, "Opening Prayer"),
    (2, AgendaSectionCode.ATTENDANCE, "Attendance & Apologies"),
    (3, AgendaSectionCode.PREVIOUS_MINUTES, "Confirmation of Previous AGM Minutes"),
    (4, AgendaSectionCode.AGM_FIXED_ITEM, "Chairperson's Annual Report"),
    (5, AgendaSectionCode.TREASURER_REPORT, "Treasurer's Annual Financial Report & Dividend Schedule"),
    (6, AgendaSectionCode.AGM_FIXED_ITEM, "Audit Committee Report & Findings"),
    (7, AgendaSectionCode.AGM_FIXED_ITEM, "AGM Loan Arrears (>6 Months) Share Deductions"),
    (8, AgendaSectionCode.AGM_FIXED_ITEM, "Office Bearer Elections (2-Year Tenure) & Handover"),
    (9, AgendaSectionCode.AGM_FIXED_ITEM, "Constitutional Amendments / Dissolution Proposals (if any)"),
    (10, AgendaSectionCode.AOB, "Any Other Business (AOB) & Closing Prayer"),
)


def _next_code(prefix: str) -> str:
    codes = Meeting.objects.select_for_update().filter(
        meeting_code__startswith=prefix
    ).values_list("meeting_code", flat=True)
    max_seq = 0
    for code in codes:
        match = re.search(r"(\d+)$", code or "")
        if match:
            max_seq = max(max_seq, int(match.group(1)))
    return f"{prefix}{max_seq + 1:04d}"


def first_sunday_of_month(year: int, month: int) -> date:
    """Return the exact date of the First Sunday of `(year, month)`."""
    first_day = date(year, month, 1)
    # Python weekday(): Mon=0 ... Sun=6
    days_until_sunday = (6 - first_day.weekday()) % 7
    return first_day + timedelta(days=days_until_sunday)


def next_first_sunday(as_of_date: date | None = None) -> date:
    """Return the next constitutional First Sunday regular meeting date on or after `as_of_date`."""
    today = as_of_date or timezone.localdate()
    candidate = first_sunday_of_month(today.year, today.month)
    if candidate >= today:
        return candidate
    if today.month == 12:
        return first_sunday_of_month(today.year + 1, 1)
    return first_sunday_of_month(today.year, today.month + 1)


def get_agm_deadline_info(year: int, as_of_date: date | None = None) -> dict:
    """
    Calculate constitutional AGM deadline & mandatory advance notice deadline for `year`:
    - AGM must be held no later than the 4th week of November (`Nov 28` of `year`).
    - Mandatory AGM Notice Deadline = `agm_deadline - AGM_NOTICE_DAYS` (default 30 days -> Oct 29).
    """
    today = as_of_date or timezone.localdate()
    agm_notice_days = get_int_setting(ConstitutionKey.AGM_NOTICE_DAYS)
    agm_deadline_rule = get_text_setting(ConstitutionKey.AGM_DEADLINE_RULE)

    # 4th week of November ends on Nov 28 (days 22..28)
    agm_latest_date = date(year, 11, 28)
    notice_deadline_date = agm_latest_date - timedelta(days=agm_notice_days)

    scheduled_agm = (
        Meeting.objects.filter(
            meeting_type=MeetingType.AGM,
            scheduled_date__year=year,
        )
        .exclude(status=MeetingStatus.CANCELLED)
        .order_by("scheduled_date")
        .first()
    )
    if scheduled_agm is not None:
        effective_notice_deadline = scheduled_agm.scheduled_date - timedelta(days=agm_notice_days)
    else:
        effective_notice_deadline = notice_deadline_date

    notice_issued = bool(scheduled_agm and scheduled_agm.notice_sent_at is not None)
    agm_held = bool(scheduled_agm and scheduled_agm.status == MeetingStatus.HELD)
    days_until_notice_deadline = (effective_notice_deadline - today).days

    return {
        "year": year,
        "as_of_date": today,
        "agm_deadline_rule": agm_deadline_rule,
        "agm_notice_days": agm_notice_days,
        "agm_latest_date": agm_latest_date,
        "notice_deadline_date": effective_notice_deadline,
        "scheduled_agm": scheduled_agm,
        "notice_issued": notice_issued,
        "agm_held": agm_held,
        "days_until_notice_deadline": days_until_notice_deadline,
        "is_notice_overdue": (not notice_issued and not agm_held and today > effective_notice_deadline),
    }


def _seed_constitutional_agenda(meeting: Meeting) -> None:
    """Auto-populate mandatory 8-part Regular Meeting agenda or fixed AGM agenda."""
    if meeting.agenda_items.exists():
        return
    if meeting.meeting_type == MeetingType.REGULAR:
        template = REGULAR_MEETING_CONSTITUTIONAL_AGENDA
    elif meeting.meeting_type == MeetingType.AGM:
        template = AGM_FIXED_CONSTITUTIONAL_AGENDA
    else:
        return

    MeetingAgendaItem.objects.bulk_create(
        [
            MeetingAgendaItem(
                meeting=meeting,
                order=order,
                section_code=code,
                title=label,
                is_mandatory=True,
            )
            for order, code, label in template
        ]
    )


@transaction.atomic
def schedule_meeting(
    *,
    title: str,
    meeting_type: str,
    scheduled_date: date,
    called_by,
    start_time: time | None = None,
    venue: str = "Kitale",
    agenda: str = "",
    issue_notice_now: bool = False,
    notice_date: date | None = None,
    allow_rescheduled_date: bool = False,
    send_sms: bool = False,
    is_backdated: bool = False,
    backdate_reason: str = "",
) -> Meeting:
    """
    Schedule a G-10 group meeting enforcing constitutional RBAC & calendar rules:
    - Emergency Meetings: STRICTLY Chairperson ONLY (`CALL_EMERGENCY_MEETING`).
    - Regular / AGM / Special GM: Chairperson or Secretary (`MANAGE_MEETINGS_AND_MINUTES`),
      or Treasurer when recording a historical backdated meeting (`is_backdated=True`).
    - AGM: MUST be held no later than the 4th week of November (`Nov 28`) and auto-seeds fixed AGM agenda.
    - Regular Meeting: MUST be on the First Sunday of the month (unless `allow_rescheduled_date=True` or `is_backdated=True`)
      and auto-seeds the exact 8-part constitutional agenda.
    """
    from accounts.permissions import can_record_money
    from core.audit import record_audit_event
    from core.constants import RecordSource
    from core.models import AuditCategory

    if is_backdated:
        if not (
            can_record_money(called_by)
            or has_role_permission(called_by, PermissionCode.MANAGE_MEETINGS_AND_MINUTES)
        ):
            raise PermissionDenied("Backdated historical meetings require Treasurer, Chairperson, or Secretary permission.")
        cleaned_bd_reason = (backdate_reason or "").strip()
        if len(cleaned_bd_reason) < 5:
            raise ValidationError(
                {"backdate_reason": "Provide a clear reason for this backdated meeting (at least 5 characters)."}
            )
    else:
        cleaned_bd_reason = ""
        if meeting_type == MeetingType.EMERGENCY:
            if not has_role_permission(called_by, PermissionCode.CALL_EMERGENCY_MEETING):
                raise PermissionDenied("Constitutional rule: ONLY the Chairperson may call an Emergency Meeting.")
        else:
            if not has_role_permission(called_by, PermissionCode.MANAGE_MEETINGS_AND_MINUTES):
                raise PermissionDenied("Only the Chairperson or Secretary may schedule group meetings.")

    if not (title or "").strip():
        raise ValidationError({"title": "Meeting title is required."})

    # Constitutional date guardrails (relaxed for historic backdated meetings held on legacy dates)
    if not is_backdated:
        if meeting_type == MeetingType.AGM:
            agm_deadline = date(scheduled_date.year, 11, 28)
            if scheduled_date > agm_deadline:
                raise ValidationError(
                    {
                        "scheduled_date": (
                            f"Constitutional rule: Annual General Meeting (AGM) must be held no later than "
                            f"the 4th week of November ({agm_deadline.strftime('%d %b %Y')})."
                        )
                    }
                )
        elif meeting_type == MeetingType.REGULAR and not allow_rescheduled_date:
            expected_sunday = first_sunday_of_month(scheduled_date.year, scheduled_date.month)
            if scheduled_date != expected_sunday:
                raise ValidationError(
                    {
                        "scheduled_date": (
                            f"Constitutional rule: Regular Monthly Meetings are held on the First Sunday of "
                            f"each month ({expected_sunday.strftime('%d %b %Y')} for {scheduled_date.strftime('%B %Y')})."
                        )
                    }
                )

    notice_req = get_int_setting(ConstitutionKey.AGM_NOTICE_DAYS) if meeting_type == MeetingType.AGM else 0
    code = _next_code(f"G10-MTG-{scheduled_date.year}-")
    meeting = Meeting.objects.create(
        meeting_code=code,
        title=title.strip(),
        meeting_type=meeting_type,
        scheduled_date=scheduled_date,
        start_time=start_time,
        venue=(venue or "Kitale").strip(),
        agenda=(agenda or "").strip(),
        notice_required_days=notice_req,
        status=MeetingStatus.HELD if is_backdated else MeetingStatus.SCHEDULED,
        called_by=called_by,
        data_source=RecordSource.BACKDATED if is_backdated else RecordSource.LIVE,
        backdate_reason=cleaned_bd_reason[:255],
    )
    if is_backdated:
        issue_notice_now = False
        record_audit_event(
            category=AuditCategory.GOVERNANCE,
            action="BACKDATED_ENTRY_RECORDED",
            actor=called_by,
            target=meeting,
            summary=f"Backdated historical meeting {code} ({scheduled_date}): {meeting.title}. Reason: {cleaned_bd_reason}"[:255],
            metadata={"meeting_code": code, "scheduled_date": str(scheduled_date), "reason": cleaned_bd_reason},
        )
    _seed_constitutional_agenda(meeting)

    if issue_notice_now:
        send_meeting_notice(
            meeting=meeting,
            issued_by=called_by,
            notice_date=notice_date,
            send_sms=send_sms,
        )
    return meeting


@transaction.atomic
def send_meeting_notice(
    *,
    meeting: Meeting,
    issued_by,
    notice_date: date | None = None,
    enforce_notice_window: bool = True,
    send_sms: bool = True,
) -> int:
    """
    Issue official meeting notice to all active members via In-App, Email, and SMS-ready gateway.

    For AGMs, enforces at least `AGM_NOTICE_DAYS` (30 days) advance notice before `scheduled_date`.
    """
    if meeting.meeting_type == MeetingType.EMERGENCY:
        if not has_role_permission(issued_by, PermissionCode.CALL_EMERGENCY_MEETING):
            raise PermissionDenied("Only the Chairperson may issue Emergency Meeting notices.")
    elif not has_role_permission(issued_by, PermissionCode.MANAGE_MEETINGS_AND_MINUTES):
        raise PermissionDenied("Only the Chairperson or Secretary may issue meeting notices.")

    locked = Meeting.objects.select_for_update().get(pk=meeting.pk)
    if locked.status in {MeetingStatus.HELD, MeetingStatus.CANCELLED}:
        raise ValidationError(f"Cannot issue notice for a {locked.get_status_display()} meeting.")

    effective_notice_date = notice_date or timezone.localdate()
    if (
        enforce_notice_window
        and locked.meeting_type == MeetingType.AGM
        and locked.notice_required_days > 0
    ):
        days_advance = (locked.scheduled_date - effective_notice_date).days
        if days_advance < locked.notice_required_days:
            raise ValidationError(
                f"Constitutional AGM notice rule: AGM requires at least {locked.notice_required_days} days "
                f"advance notice (only {days_advance} day(s) between {effective_notice_date.strftime('%d %b %Y')} "
                f"and {locked.scheduled_date.strftime('%d %b %Y')})."
            )

    locked.status = MeetingStatus.NOTICE_SENT
    locked.notice_sent_at = timezone.now()
    locked.save(update_fields=["status", "notice_sent_at", "updated_at"])
    meeting.refresh_from_db()

    recipients = [
        m.user
        for m in Member.objects.filter(status=MemberStatus.ACTIVE, user__isnull=False).select_related("user")
    ]
    time_str = f" at {locked.start_time.strftime('%H:%M')}" if locked.start_time else ""
    created = notify_users(
        recipients=recipients,
        category=NotificationCategory.MEETING,
        title=f"{locked.get_meeting_type_display()}: {locked.title}",
        message=(
            f"Official notice for {locked.title} ({locked.meeting_code}) on "
            f"{locked.scheduled_date.strftime('%d %b %Y')}{time_str} at {locked.venue}. "
            + (f"Agenda: {locked.agenda[:180]}" if locked.agenda else "")
        ),
        link_url=locked.get_absolute_url(),
        send_email=True,
        send_sms=send_sms,
    )
    return len(created)


@transaction.atomic
def record_meeting_minutes(
    *,
    meeting: Meeting,
    minutes_summary: str,
    recorded_by,
    minutes_document=None,
) -> Meeting:
    """Mark a meeting HELD and store its minutes summary and optional PDF upload."""
    if not has_role_permission(recorded_by, PermissionCode.MANAGE_MEETINGS_AND_MINUTES):
        raise PermissionDenied("Only the Chairperson or Secretary may record meeting minutes.")
    locked = Meeting.objects.select_for_update().get(pk=meeting.pk)
    locked.minutes_summary = (minutes_summary or "").strip()
    if minutes_document is not None:
        locked.minutes_document = minutes_document
    locked.status = MeetingStatus.HELD
    locked.save()
    meeting.refresh_from_db()
    return meeting


@transaction.atomic
def confirm_meeting_minutes(
    *,
    meeting: Meeting,
    confirmed_by,
    confirmed_at_meeting: Meeting | None = None,
) -> Meeting:
    """Formally confirm recorded minutes of a HELD meeting (Chairperson or Secretary)."""
    if not has_role_permission(confirmed_by, PermissionCode.MANAGE_MEETINGS_AND_MINUTES):
        raise PermissionDenied("Only the Chairperson or Secretary may confirm meeting minutes.")
    locked = Meeting.objects.select_for_update().get(pk=meeting.pk)
    if locked.status != MeetingStatus.HELD or not locked.minutes_summary:
        raise ValidationError("Meeting must be HELD with recorded minutes before confirmation.")
    locked.minutes_confirmed_by = confirmed_by
    locked.minutes_confirmed_at = timezone.now()
    if confirmed_at_meeting is not None and confirmed_at_meeting.pk != locked.pk:
        locked.minutes_confirmed_at_meeting = confirmed_at_meeting
    locked.save(
        update_fields=[
            "minutes_confirmed_by",
            "minutes_confirmed_at",
            "minutes_confirmed_at_meeting",
            "updated_at",
        ]
    )
    meeting.refresh_from_db()
    return meeting


@transaction.atomic
def update_agenda_item(
    *,
    item: MeetingAgendaItem,
    updated_by,
    notes: str = "",
    is_completed: bool | None = None,
) -> MeetingAgendaItem:
    """Update agenda item notes/completion status (Chairperson or Secretary)."""
    if not has_role_permission(updated_by, PermissionCode.MANAGE_MEETINGS_AND_MINUTES):
        raise PermissionDenied("Only the Chairperson or Secretary may update meeting agenda items.")
    locked = MeetingAgendaItem.objects.select_for_update().get(pk=item.pk)
    locked.notes = (notes or "").strip()
    if is_completed is not None:
        locked.is_completed = bool(is_completed)
    locked.save(update_fields=["notes", "is_completed"])
    item.refresh_from_db()
    return item


@transaction.atomic
def record_meeting_attendance(
    *,
    meeting: Meeting,
    member: Member,
    status: str,
    recorded_by,
    arrival_time: time | None = None,
    drunk_and_disorderly: bool = False,
    apology_reason: str = "",
    auto_issue_fines: bool = True,
) -> MeetingAttendance:
    """
    Chief Whip-only time-keeper attendance & conduct entry for a specific `Meeting`:
    - Automatically raises constitutional fines via `finance.services.raise_fine`:
      * LATE -> Ksh 500
      * ABSENT_WITH_APOLOGY -> Ksh 1,000
      * ABSENT_WITHOUT_APOLOGY -> Ksh 2,000
      * drunk_and_disorderly=True -> Ksh 5,000
    - For Regular Monthly Meetings, automatically mirrors to `governance.services.record_meeting_attendance`
      so 3 consecutive missed regular meetings trigger loss-of-membership review.
    """
    if not has_role_permission(recorded_by, PermissionCode.RECORD_ATTENDANCE_AND_FINES):
        raise PermissionDenied(
            "Constitutional rule: ONLY the Chief Whip may record meeting attendance / time-keeper reports."
        )
    if status not in MeetingAttendanceStatus.values:
        raise ValidationError({"status": f"Invalid attendance status '{status}'."})

    from finance.models import FineType
    from finance.services import raise_fine

    attendance, _ = MeetingAttendance.objects.get_or_create(
        meeting=meeting,
        member=member,
        defaults={
            "status": status,
            "arrival_time": arrival_time,
            "drunk_and_disorderly": bool(drunk_and_disorderly),
            "apology_reason": (apology_reason or "").strip(),
            "recorded_by": recorded_by,
        },
    )
    attendance.status = status
    attendance.arrival_time = arrival_time
    attendance.drunk_and_disorderly = bool(drunk_and_disorderly)
    attendance.apology_reason = (apology_reason or "").strip()
    attendance.recorded_by = recorded_by

    if auto_issue_fines:
        status_to_fine = {
            MeetingAttendanceStatus.LATE: FineType.LATENESS,
            MeetingAttendanceStatus.ABSENT_WITH_APOLOGY: FineType.ABSENT_WITH_APOLOGY,
            MeetingAttendanceStatus.ABSENT_WITHOUT_APOLOGY: FineType.ABSENT_WITHOUT_APOLOGY,
        }
        fine_type = status_to_fine.get(status)
        if fine_type and attendance.auto_fine_id is None:
            attendance.auto_fine = raise_fine(
                member=member,
                fine_type=fine_type,
                raised_by=recorded_by,
                incident_date=meeting.scheduled_date,
                meeting_reference=f"{meeting.meeting_code} — {meeting.title}",
                description=apology_reason or f"Auto-raised from time-keeper roll call ({meeting.meeting_code}).",
            )
        if drunk_and_disorderly and attendance.disorderly_fine_id is None:
            attendance.disorderly_fine = raise_fine(
                member=member,
                fine_type=FineType.DRUNK_AND_DISORDERLY,
                raised_by=recorded_by,
                incident_date=meeting.scheduled_date,
                meeting_reference=f"{meeting.meeting_code} — {meeting.title}",
                description=f"Drunk and disorderly conduct recorded during {meeting.meeting_code}.",
            )

    attendance.save()

    # Sync regular monthly meeting attendance with governance 3-missed-meetings exit trigger
    if meeting.meeting_type == MeetingType.REGULAR:
        from governance.models import AttendanceStatus as GovAttendanceStatus
        from governance.services import record_regular_meeting_roll_call

        gov_status_map = {
            MeetingAttendanceStatus.PRESENT_ON_TIME: GovAttendanceStatus.PRESENT,
            MeetingAttendanceStatus.LATE: GovAttendanceStatus.PRESENT,
            MeetingAttendanceStatus.ABSENT_WITH_APOLOGY: GovAttendanceStatus.ABSENT_WITH_APOLOGY,
            MeetingAttendanceStatus.ABSENT_WITHOUT_APOLOGY: GovAttendanceStatus.ABSENT_WITHOUT_APOLOGY,
        }
        record_regular_meeting_roll_call(
            member=member,
            meeting_date=meeting.scheduled_date,
            meeting_reference=f"{meeting.meeting_code} — {meeting.title}",
            status=gov_status_map[status],
            recorded_by=recorded_by,
            notes=apology_reason,
        )

    return attendance
