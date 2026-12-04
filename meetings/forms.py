"""Forms for scheduling G-10 meetings and recording minutes."""

from django import forms
from django.utils import timezone

from core.validators import validate_safe_document_upload
from meetings.models import MeetingAttendanceStatus, MeetingType
from meetings.services import next_first_sunday
from members.models import Member, MemberStatus


class MeetingScheduleForm(forms.Form):
    title = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., Regular Monthly Meeting — Dec 2026"}),
    )
    meeting_type = forms.ChoiceField(
        choices=MeetingType.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    scheduled_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    start_time = forms.TimeField(
        required=False,
        widget=forms.TimeInput(attrs={"class": "form-control", "type": "time"}),
    )
    venue = forms.CharField(
        max_length=200,
        initial="Kitale",
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    agenda = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )
    issue_notice_now = forms.BooleanField(
        required=False,
        initial=True,
        label="Issue official notice immediately (In-App + Email + SMS-ready)",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    is_backdated = forms.BooleanField(
        required=False,
        label="Backdated historical meeting (marks HELD, skips notices)",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    backdate_reason = forms.CharField(
        required=False,
        max_length=255,
        label="Reason for Backdated Meeting",
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g. Recording past meeting minutes from paper minute book"}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["scheduled_date"].initial = self.initial.get("scheduled_date", next_first_sunday())


class MeetingMinutesForm(forms.Form):
    minutes_summary = forms.CharField(
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 4, "placeholder": "Key resolutions & attendance summary"}),
    )
    minutes_document = forms.FileField(
        required=False,
        validators=[validate_safe_document_upload],
        widget=forms.ClearableFileInput(attrs={"class": "form-control"}),
    )


class MeetingAttendanceForm(forms.Form):
    """Chief Whip-only form to record time-keeper attendance & trigger automatic constitutional fines."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.none(),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    status = forms.ChoiceField(
        choices=MeetingAttendanceStatus.choices,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    arrival_time = forms.TimeField(
        required=False,
        widget=forms.TimeInput(attrs={"class": "form-control form-control-sm", "type": "time"}),
    )
    drunk_and_disorderly = forms.BooleanField(
        required=False,
        label="Drunk & Disorderly (Fine: Ksh 5,000)",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    apology_reason = forms.CharField(
        max_length=255,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "placeholder": "Optional apology / time-keeper remarks"}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["member"].queryset = Member.objects.filter(
            status__in=[MemberStatus.ACTIVE, MemberStatus.SUSPENDED]
        ).order_by("member_number")

