"""Django Admin for G-10 Meetings, Constitutional Agendas & Time-Keeper Attendance."""

from django.contrib import admin

from meetings.models import Meeting, MeetingAgendaItem, MeetingAttendance


class MeetingAgendaItemInline(admin.TabularInline):
    model = MeetingAgendaItem
    extra = 0


class MeetingAttendanceInline(admin.TabularInline):
    model = MeetingAttendance
    extra = 0
    readonly_fields = ("auto_fine", "disorderly_fine", "recorded_by", "recorded_at")


@admin.register(Meeting)
class MeetingAdmin(admin.ModelAdmin):
    list_display = (
        "meeting_code",
        "title",
        "meeting_type",
        "scheduled_date",
        "venue",
        "notice_sent_at",
        "status",
    )
    list_filter = ("meeting_type", "status", "scheduled_date")
    search_fields = ("meeting_code", "title", "venue", "agenda")
    inlines = [MeetingAgendaItemInline, MeetingAttendanceInline]
