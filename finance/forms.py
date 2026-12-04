"""Forms for Chief Whip fine raising, Treasurer fine collection, AGM deductions, suspensions & expulsions."""

from decimal import Decimal

from django import forms
from django.utils import timezone

from contributions.models import PaymentMethod
from core.constants import ConstitutionKey
from core.services import get_int_setting
from finance.models import (
    ExpulsionGrounds,
    FineType,
    MemberSuspension,
    SuspensionReason,
    SuspensionStatus,
)
from finance.services import get_fine_amount_for_type
from members.models import Member, MemberStatus


class RaiseFineForm(forms.Form):
    """Chief Whip form for raising a constitutional fine (amount read dynamically from settings)."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.all().order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    fine_type = forms.ChoiceField(
        choices=[],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    incident_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    meeting_reference = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "e.g. Regular Meeting — 1 Nov 2026",
            }
        ),
    )
    description = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": "Time-keeper / Chief Whip remarks",
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["fine_type"].choices = [
            (val, f"{label} — Ksh {get_fine_amount_for_type(val):,.2f}")
            for val, label in FineType.choices
        ]


class CollectFinePaymentForm(forms.Form):
    """Treasurer form for collecting payment toward a constitutional fine."""

    payment_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    amount = forms.DecimalField(
        label="Amount Collected (KES)",
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(
            attrs={"class": "form-control g10-money", "step": "0.01", "min": "0.01"}
        ),
    )
    payment_method = forms.ChoiceField(
        choices=PaymentMethod.choices,
        initial=PaymentMethod.BANK_DEPOSIT,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    payment_reference = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "I&M Bank slip / M-Pesa code"}
        ),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )
    is_backdated = forms.BooleanField(
        label="Backdated entry (post fine payment with original date)",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    original_receipt_number = forms.CharField(
        label="Original Paper Receipt Number (optional — must be unique)",
        max_length=30,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Optional original receipt no."}),
    )
    backdate_reason = forms.CharField(
        label="Reason for Backdated Entry (required if Backdated)",
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Recording historical fine receipt"}),
    )


class ExecuteAGMDeductionForm(forms.Form):
    """Treasurer form to execute an AGM share deduction for a >6-month arrears flag."""

    agm_reference = forms.CharField(
        label="AGM Reference",
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "class": "form-control form-control-sm",
                "placeholder": "e.g. AGM 2026 (22 Nov 2026)",
            }
        ),
    )
    agm_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"class": "form-control form-control-sm", "type": "date"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "placeholder": "Optional AGM note"}
        ),
    )


class IssueSuspensionForm(forms.Form):
    """Form to issue a formal member suspension."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    reason_category = forms.ChoiceField(
        choices=SuspensionReason.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    start_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    end_date = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    reason_details = forms.CharField(
        widget=forms.Textarea(
            attrs={"class": "form-control", "rows": 3, "placeholder": "Describe breach/grounds."}
        )
    )
    reinstatement_conditions = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 2,
                "placeholder": "Conditions required before reinstatement.",
            }
        ),
    )
    require_fines_cleared = forms.BooleanField(
        label="Require all unpaid fines to be cleared before lifting suspension",
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )


class LiftSuspensionForm(forms.Form):
    """Chairperson / Secretary form to lift an active suspension."""

    lift_notes = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "placeholder": "Reinstatement remarks"}
        ),
    )


class RecommendExpulsionForm(forms.Form):
    """Form to file a formal expulsion recommendation requiring a 2/3 general-meeting vote."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.exclude(
            status__in=[MemberStatus.EXPELLED, MemberStatus.DECEASED]
        ).order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    grounds = forms.ChoiceField(
        choices=ExpulsionGrounds.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    related_suspension = forms.ModelChoiceField(
        queryset=MemberSuspension.objects.filter(status=SuspensionStatus.ACTIVE).select_related("member"),
        required=False,
        empty_label="— None —",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    recommendation_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    summary_of_charges = forms.CharField(
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 4,
                "placeholder": "Detail constitutional grounds, dates, and evidence.",
            }
        )
    )


class RecordExpulsionVoteForm(forms.Form):
    """Chairperson / Secretary form to record the general-meeting 2/3 vote tally for expulsion."""

    meeting_reference = forms.CharField(
        label="General Meeting Reference",
        max_length=200,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g. Special GM — Nov 2026"}
        ),
    )
    vote_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    total_eligible_members = forms.IntegerField(
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "1"}),
    )
    votes_for_expulsion = forms.IntegerField(
        label="Votes FOR Expulsion (requires >= 2/3)",
        min_value=0,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
    )
    votes_against = forms.IntegerField(
        min_value=0,
        initial=0,
        required=False,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
    )
    votes_abstained = forms.IntegerField(
        min_value=0,
        initial=0,
        required=False,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
    )
    vote_notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.fields["total_eligible_members"].initial = get_int_setting(
                ConstitutionKey.MAX_MEMBER_LIMIT
            )


class GenerateDividendScheduleForm(forms.Form):
    """Form to generate an Annual Dividend Schedule for a financial year."""

    financial_year = forms.IntegerField(
        min_value=2019,
        max_value=2100,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    as_of_date = forms.DateField(
        label="Cutoff / AGM Assessment Date",
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        self.fields["financial_year"].initial = self.initial.get("financial_year", today.year)
        self.fields["as_of_date"].initial = self.initial.get("as_of_date", today)


class ApproveDividendScheduleForm(forms.Form):
    """Chairperson / Secretary form to record AGM approval of a Draft Dividend Schedule."""

    agm_meeting_reference = forms.CharField(
        label="AGM Meeting / Minutes Reference",
        max_length=200,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g., G-10 Annual General Meeting — Nov 2026"}
        ),
    )
    approval_notes = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={"class": "form-control", "rows": 2, "placeholder": "Resolution summary / AGM remarks..."}
        ),
    )


class ExecuteDividendPayoutForm(forms.Form):
    """Treasurer-only form to execute AGM >6m deductions, dividend arrears offsets & net payouts."""

    payout_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    payout_method = forms.ChoiceField(
        choices=PaymentMethod.choices,
        initial=PaymentMethod.EFT,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    payout_reference = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "I&M Bank batch EFT / voucher reference"}
        ),
    )
    payout_notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["payout_date"].initial = self.initial.get("payout_date", timezone.localdate())

