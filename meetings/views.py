"""Views for G-10 Meetings, Notices, Minutes & AGM Deadline Monitor."""

import json

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, TemplateView

from accounts.permissions import PermissionCode, has_role_permission
from meetings.forms import MeetingAttendanceForm, MeetingMinutesForm, MeetingScheduleForm
from meetings.models import Meeting, MeetingAgendaItem, MeetingStatus, MeetingType
from members.models import Member, MemberStatus
from meetings.services import (
    confirm_meeting_minutes,
    get_agm_deadline_info,
    next_first_sunday,
    record_meeting_attendance,
    record_meeting_minutes,
    schedule_meeting,
    send_meeting_notice,
    update_agenda_item,
)


class MeetingListView(LoginRequiredMixin, TemplateView):
    template_name = "meetings/meeting_list.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = timezone.localdate()
        context["page_title"] = "Meetings & AGM Schedule"
        context["active_nav"] = "meetings"
        context["next_regular_sunday"] = next_first_sunday(today)
        context["agm_info"] = get_agm_deadline_info(today.year, as_of_date=today)
        context["upcoming_meetings"] = Meeting.objects.filter(
            status__in=[MeetingStatus.SCHEDULED, MeetingStatus.NOTICE_SENT],
            scheduled_date__gte=today,
        ).select_related("called_by")
        context["past_meetings"] = Meeting.objects.exclude(
            status__in=[MeetingStatus.SCHEDULED, MeetingStatus.NOTICE_SENT],
            scheduled_date__gte=today,
        ).order_by("-scheduled_date")[:20]
        context["can_manage_meetings"] = has_role_permission(
            self.request.user, PermissionCode.MANAGE_MEETINGS_AND_MINUTES
        )
        context["can_call_emergency"] = has_role_permission(
            self.request.user, PermissionCode.CALL_EMERGENCY_MEETING
        )
        context["schedule_form"] = MeetingScheduleForm()
        return context


class MeetingScheduleView(LoginRequiredMixin, View):
    def post(self, request):
        from accounts.permissions import can_record_money

        requested_type = (request.POST.get("meeting_type") or "").strip()
        is_backdated_req = request.POST.get("is_backdated") in {"1", "true", "on", "yes"}
        if is_backdated_req:
            if not (
                can_record_money(request.user)
                or has_role_permission(request.user, PermissionCode.MANAGE_MEETINGS_AND_MINUTES)
            ):
                raise PermissionDenied("Backdated historical meetings require Treasurer, Chairperson, or Secretary permission.")
        elif requested_type == MeetingType.EMERGENCY:
            if not has_role_permission(request.user, PermissionCode.CALL_EMERGENCY_MEETING):
                raise PermissionDenied("Constitutional rule: ONLY the Chairperson may call an Emergency Meeting.")
        elif not has_role_permission(request.user, PermissionCode.MANAGE_MEETINGS_AND_MINUTES):
            raise PermissionDenied("Only the Chairperson or Secretary may schedule group meetings.")

        form = MeetingScheduleForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please check the meeting schedule fields.")
            return redirect("meetings:list")
        cd = form.cleaned_data
        try:
            mtg = schedule_meeting(
                title=cd["title"],
                meeting_type=cd["meeting_type"],
                scheduled_date=cd["scheduled_date"],
                start_time=cd.get("start_time"),
                venue=cd["venue"],
                agenda=cd.get("agenda", ""),
                issue_notice_now=bool(cd.get("issue_notice_now")),
                send_sms=True,
                called_by=request.user,
                is_backdated=bool(cd.get("is_backdated")),
                backdate_reason=cd.get("backdate_reason", ""),
            )
            messages.success(request, f"Scheduled meeting {mtg.meeting_code}: {mtg.title}.")
            return redirect(mtg.get_absolute_url())
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("meetings:list")


class MeetingDetailView(LoginRequiredMixin, DetailView):
    model = Meeting
    template_name = "meetings/meeting_detail.html"
    context_object_name = "meeting"

    def get_queryset(self):
        return Meeting.objects.select_related(
            "called_by", "minutes_confirmed_by", "minutes_confirmed_at_meeting"
        ).prefetch_related(
            "agenda_items",
            "attendance_records__member",
            "attendance_records__auto_fine",
            "attendance_records__disorderly_fine",
            "attendance_records__recorded_by",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Meeting — {self.object.meeting_code}"
        context["active_nav"] = "meetings"
        context["can_manage_meetings"] = has_role_permission(
            self.request.user, PermissionCode.MANAGE_MEETINGS_AND_MINUTES
        )
        context["can_record_attendance"] = has_role_permission(
            self.request.user, PermissionCode.RECORD_ATTENDANCE_AND_FINES
        )
        context["minutes_form"] = MeetingMinutesForm(
            initial={"minutes_summary": self.object.minutes_summary}
        )
        context["attendance_form"] = MeetingAttendanceForm()
        if context["can_record_attendance"]:
            att_map = {rec.member_id: rec for rec in self.object.attendance_records.all()}
            context["roll_call_rows"] = [
                {"member": m, "record": att_map.get(m.pk)}
                for m in Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number")
            ]
        return context


class MeetingSendNoticeView(LoginRequiredMixin, View):
    def post(self, request, pk):
        mtg = get_object_or_404(Meeting, pk=pk)
        if mtg.meeting_type == MeetingType.EMERGENCY:
            if not has_role_permission(request.user, PermissionCode.CALL_EMERGENCY_MEETING):
                raise PermissionDenied("Only the Chairperson may issue Emergency Meeting notices.")
        elif not has_role_permission(request.user, PermissionCode.MANAGE_MEETINGS_AND_MINUTES):
            raise PermissionDenied("Only the Chairperson or Secretary may issue meeting notices.")
        try:
            count = send_meeting_notice(meeting=mtg, issued_by=request.user, send_sms=True)
            messages.success(
                request,
                f"Issued official meeting notice for {mtg.meeting_code} to {count} active member(s) (In-App + Email + SMS-ready).",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(mtg.get_absolute_url())


class MeetingRecordMinutesView(LoginRequiredMixin, View):
    def post(self, request, pk):
        if not has_role_permission(request.user, PermissionCode.MANAGE_MEETINGS_AND_MINUTES):
            raise PermissionDenied("Only the Chairperson or Secretary may record meeting minutes.")
        mtg = get_object_or_404(Meeting, pk=pk)
        form = MeetingMinutesForm(request.POST, request.FILES)
        if not form.is_valid():
            err_text = "; ".join(
                f"{field}: {', '.join(errs)}" for field, errs in form.errors.items()
            )
            messages.error(request, err_text or "Please check the meeting minutes submission.")
            return redirect(mtg.get_absolute_url())
        cd = form.cleaned_data
        try:
            record_meeting_minutes(
                meeting=mtg,
                minutes_summary=cd["minutes_summary"],
                minutes_document=cd.get("minutes_document"),
                recorded_by=request.user,
            )
            messages.success(request, f"Minutes saved and {mtg.meeting_code} marked as HELD.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(mtg.get_absolute_url())


class MeetingConfirmMinutesView(LoginRequiredMixin, View):
    """Chairperson / Secretary POST action to formally confirm recorded meeting minutes."""

    def post(self, request, pk):
        if not has_role_permission(request.user, PermissionCode.MANAGE_MEETINGS_AND_MINUTES):
            raise PermissionDenied("Only the Chairperson or Secretary may confirm meeting minutes.")
        mtg = get_object_or_404(Meeting, pk=pk)
        try:
            confirm_meeting_minutes(meeting=mtg, confirmed_by=request.user)
            messages.success(request, f"Minutes for {mtg.meeting_code} formally confirmed.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(mtg.get_absolute_url())


class MeetingAgendaItemUpdateView(LoginRequiredMixin, View):
    """Chairperson / Secretary POST action to update constitutional agenda item notes/status."""

    def post(self, request, pk, item_pk):
        if not has_role_permission(request.user, PermissionCode.MANAGE_MEETINGS_AND_MINUTES):
            raise PermissionDenied("Only the Chairperson or Secretary may update agenda items.")
        item = get_object_or_404(MeetingAgendaItem, pk=item_pk, meeting_id=pk)
        update_agenda_item(
            item=item,
            updated_by=request.user,
            notes=request.POST.get("notes", ""),
            is_completed=(request.POST.get("is_completed") == "1"),
        )
        messages.success(request, f"Updated agenda item #{item.order}: {item.title}.")
        return redirect("meetings:detail", pk=pk)


class MeetingAttendanceRecordView(LoginRequiredMixin, View):
    """STRICTLY Chief Whip-only POST action to record time-keeper attendance (supports HTMX inline toggles)."""

    def post(self, request, pk):
        if not has_role_permission(request.user, PermissionCode.RECORD_ATTENDANCE_AND_FINES):
            raise PermissionDenied("Constitutional rule: ONLY the Chief Whip may record time-keeper attendance.")
        mtg = get_object_or_404(Meeting, pk=pk)
        form = MeetingAttendanceForm(request.POST)
        toast_msg = "Please check the attendance entry fields."
        toast_level = "warning"
        if form.is_valid():
            cd = form.cleaned_data
            try:
                rec = record_meeting_attendance(
                    meeting=mtg,
                    member=cd["member"],
                    status=cd["status"],
                    recorded_by=request.user,
                    arrival_time=cd.get("arrival_time"),
                    drunk_and_disorderly=bool(cd.get("drunk_and_disorderly")),
                    apology_reason=cd.get("apology_reason", ""),
                    auto_issue_fines=True,
                )
                toast_msg = f"Recorded {rec.member.full_name} as {rec.get_status_display()} for {mtg.meeting_code}."
                toast_level = "success"
                if request.headers.get("HX-Request") != "true":
                    messages.success(request, toast_msg)
            except ValidationError as exc:
                toast_msg = "; ".join(exc.messages)
                toast_level = "danger"
                if request.headers.get("HX-Request") != "true":
                    messages.error(request, toast_msg)
        elif request.headers.get("HX-Request") != "true":
            messages.error(request, toast_msg)

        if request.headers.get("HX-Request") == "true":
            mtg = Meeting.objects.prefetch_related(
                "attendance_records__member",
                "attendance_records__auto_fine",
                "attendance_records__disorderly_fine",
                "attendance_records__recorded_by",
            ).get(pk=mtg.pk)
            att_map = {r.member_id: r for r in mtg.attendance_records.all()}
            roll_call_rows = [
                {"member": m, "record": att_map.get(m.pk)}
                for m in Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number")
            ]
            response = render(
                request,
                "meetings/_attendance_panel.html",
                {
                    "meeting": mtg,
                    "can_record_attendance": True,
                    "attendance_form": MeetingAttendanceForm(),
                    "roll_call_rows": roll_call_rows,
                },
            )
            response["HX-Trigger"] = json.dumps(
                {"g10:toast": {"message": toast_msg, "level": toast_level}}
            )
            return response
        return redirect(mtg.get_absolute_url())
