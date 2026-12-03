"""Forms for G-10 Governance: Exits, Refund Calculator, Roll Call, Dissolution & Certificates."""

from decimal import Decimal

from django import forms
from django.utils import timezone

from contributions.models import PaymentMethod
from core.constants import ConstitutionKey
from core.services import get_int_setting
from core.validators import validate_safe_document_upload
from finance.models import ExpulsionRecommendation, ExpulsionStatus
from governance.models import AttendanceStatus, ExitType
from members.models import Member, MemberStatus


class RefundCalculatorForm(forms.Form):
    """Interactive live constitutional refund calculator (no database mutations)."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.all().order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    exit_type = forms.ChoiceField(
        choices=ExitType.choices,
        initial=ExitType.RESIGNATION,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    as_of_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["as_of_date"].initial = self.initial.get("as_of_date", timezone.localdate())


class ResignationNoticeForm(forms.Form):
    """File a written resignation letter with 3-month notice via the Secretary."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.filter(
            status__in=[MemberStatus.ACTIVE, MemberStatus.SUSPENDED]
        ).order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    notice_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    resignation_letter = forms.FileField(
        required=False,
        validators=[validate_safe_document_upload],
        help_text="Optional scan/PDF of the signed resignation letter addressed to the Secretary.",
        widget=forms.ClearableFileInput(attrs={"class": "form-control"}),
    )
    reason_notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3}),
    )

    def __init__(self, *args, locked_member=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["notice_date"].initial = self.initial.get("notice_date", timezone.localdate())
        if locked_member is not None:
            self.fields["member"].queryset = Member.objects.filter(pk=locked_member.pk)
            self.fields["member"].initial = locked_member


class ExpulsionExitForm(forms.Form):
    """Enact an expulsion exit backed by a verified 2/3 general-meeting vote record."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.exclude(
            status__in=[MemberStatus.EXPELLED, MemberStatus.DECEASED]
        ).order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    expulsion_recommendation = forms.ModelChoiceField(
        queryset=ExpulsionRecommendation.objects.filter(
            status__in=[ExpulsionStatus.PASSED, ExpulsionStatus.ENACTED]
        ).select_related("member"),
        required=False,
        empty_label="— Or enter general-meeting 2/3 vote below —",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    meeting_reference = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g., Special GM Minutes — Nov 2026"}
        ),
    )
    vote_date = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    total_eligible_members = forms.IntegerField(
        required=False,
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    votes_in_favor = forms.IntegerField(
        required=False,
        min_value=0,
        label="Votes FOR Expulsion (>= 2/3 required)",
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    votes_against = forms.IntegerField(
        required=False,
        min_value=0,
        initial=0,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    votes_abstained = forms.IntegerField(
        required=False,
        min_value=0,
        initial=0,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    reason_notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vote_date"].initial = self.initial.get("vote_date", timezone.localdate())
        self.fields["total_eligible_members"].initial = self.initial.get(
            "total_eligible_members", get_int_setting(ConstitutionKey.MAX_MEMBER_LIMIT)
        )


class DeathExitForm(forms.Form):
    """Record a member's passing (100% share refund less obligations + Next of Kin vesting)."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.all().order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    death_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    death_certificate_ref = forms.CharField(
        max_length=120,
        required=False,
        label="Death Certificate / Burial Permit Ref",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Optional official reference"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["death_date"].initial = self.initial.get("death_date", timezone.localdate())


class RollCallForm(forms.Form):
    """Record a member's regular first-Sunday meeting attendance (powers 3-missed-meetings trigger)."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.filter(
            status__in=[MemberStatus.ACTIVE, MemberStatus.SUSPENDED]
        ).order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    meeting_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control form-control-sm", "type": "date"}),
    )
    meeting_reference = forms.CharField(
        max_length=150,
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "placeholder": "e.g., First Sunday Nov 2026"}
        ),
    )
    status = forms.ChoiceField(
        choices=AttendanceStatus.choices,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    notes = forms.CharField(
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Optional note"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["meeting_date"].initial = self.initial.get("meeting_date", timezone.localdate())


class SettleExitForm(forms.Form):
    """Treasurer-only form to settle an approved exit refund."""

    settled_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    payee_name = forms.CharField(
        max_length=200,
        required=False,
        label="Payee (Member, or Next of Kin / Trustee on Death)",
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    payout_method = forms.ChoiceField(
        choices=PaymentMethod.choices,
        initial=PaymentMethod.EFT,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    payout_reference = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "I&M Bank EFT / cheque ref"}),
    )

    def __init__(self, *args, exit_record=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["settled_date"].initial = self.initial.get("settled_date", timezone.localdate())
        if exit_record is not None:
            self.fields["payee_name"].initial = self.initial.get("payee_name", exit_record.payee_name)


class DissolutionPlanForm(forms.Form):
    """Prepare a proportional Group Dissolution Schedule (shares + investments)."""

    title = forms.CharField(
        max_length=200,
        initial="G-10 Group Dissolution Proportional Refund Schedule",
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    as_of_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    distributable_share_pool = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.00"),
        required=False,
        help_text="Leave blank to default to exact total member share capital; or enter net realized cash pool.",
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["as_of_date"].initial = self.initial.get("as_of_date", timezone.localdate())


class DissolutionAGMVoteForm(forms.Form):
    """Record the AGM-only 2/3 majority dissolution vote."""

    is_agm = forms.BooleanField(
        initial=True,
        label="Confirm this vote took place at an official Annual General Meeting (AGM)",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    agm_meeting_reference = forms.CharField(
        max_length=200,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g., G-10 AGM — November 2026"}
        ),
    )
    agm_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    total_eligible_members = forms.IntegerField(
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    votes_in_favor = forms.IntegerField(
        min_value=0,
        label="Votes FOR Dissolution (>= 2/3 required)",
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    votes_against = forms.IntegerField(
        min_value=0,
        initial=0,
        required=False,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    votes_abstained = forms.IntegerField(
        min_value=0,
        initial=0,
        required=False,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["agm_date"].initial = self.initial.get("agm_date", timezone.localdate())
        self.fields["total_eligible_members"].initial = self.initial.get(
            "total_eligible_members", get_int_setting(ConstitutionKey.MAX_MEMBER_LIMIT)
        )


class DissolutionRegistrarForm(forms.Form):
    """Record Registrar of Societies approval for group dissolution."""

    registrar_reference = forms.CharField(
        max_length=150,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Registrar of Societies approval ref #"}
        ),
    )
    registrar_approval_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    registrar_approval_document = forms.FileField(
        required=False,
        validators=[validate_safe_document_upload],
        label="Stamped Approval Letter (optional)",
        widget=forms.ClearableFileInput(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["registrar_approval_date"].initial = self.initial.get(
            "registrar_approval_date", timezone.localdate()
        )


class CreateCertificateForm(forms.Form):
    """Initiate a Member Certificate (automatically applies Chairperson or Secretary first signature)."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    issue_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["issue_date"].initial = self.initial.get("issue_date", timezone.localdate())

