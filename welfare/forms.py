"""Forms for the G-10 Welfare module (monthly welfare, claims, committees, payouts & refunds)."""

import calendar
from decimal import Decimal

from django import forms
from django.utils import timezone

from contributions.models import PaymentMethod
from core.constants import ConstitutionKey
from core.services import get_decimal_setting
from core.validators import validate_safe_document_upload
from members.models import Member, MemberStatus
from welfare.models import (
    CommitteeRole,
    InterimWelfareCommittee,
    WelfareEventType,
)
from welfare.services import get_welfare_entitlement_amount

MONTH_CHOICES = [(i, calendar.month_name[i]) for i in range(1, 13)]


class MonthlyWelfarePaymentForm(forms.Form):
    """Treasurer-only form for recording a member's monthly Ksh 1,500 welfare contribution."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.filter(
            status__in=[MemberStatus.ACTIVE, MemberStatus.SUSPENDED]
        ).order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    year = forms.IntegerField(
        min_value=2019,
        max_value=2100,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    month = forms.TypedChoiceField(
        choices=MONTH_CHOICES,
        coerce=int,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    amount = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    payment_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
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
            attrs={"class": "form-control", "placeholder": "Bank slip / M-Pesa / EFT reference"}
        ),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )
    is_backdated = forms.BooleanField(
        label="Backdated entry (post with original historical date)",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    original_receipt_number = forms.CharField(
        label="Original Paper Receipt Number (optional)",
        max_length=30,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Optional unique original receipt no."}),
    )
    backdate_reason = forms.CharField(
        label="Reason for Backdated Entry (required if Backdated)",
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Entering verified historical welfare slip"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        rate = get_decimal_setting(ConstitutionKey.MONTHLY_WELFARE_CONTRIBUTION)
        self.fields["year"].initial = self.initial.get("year", today.year)
        self.fields["month"].initial = self.initial.get("month", today.month)
        self.fields["payment_date"].initial = self.initial.get("payment_date", today)
        self.fields["amount"].initial = self.initial.get("amount", rate)
        self.fields["amount"].help_text = (
            f"Constitutional monthly welfare levy: Ksh {rate:,.2f} / member."
        )


class WelfareClaimForm(forms.Form):
    """Submit a constitutional welfare claim with live benefit rates from ConstitutionSetting."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.all().order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    event_type = forms.ChoiceField(
        choices=WelfareEventType.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    beneficiary_name = forms.CharField(
        max_length=200,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Full name of recipient / family representative"}
        ),
    )
    beneficiary_relationship = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g., Self, Spouse, Parent, Child, Next of Kin"}
        ),
    )
    event_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    hospital_or_facility = forms.CharField(
        max_length=200,
        required=False,
        label="Hospital / Facility (if applicable)",
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Hospital name (for admission) or burial location"}
        ),
    )
    supporting_document = forms.FileField(
        required=False,
        validators=[validate_safe_document_upload],
        help_text="Optional upload: hospital admission letter, medical report, burial permit, or death certificate.",
        widget=forms.ClearableFileInput(attrs={"class": "form-control"}),
    )
    interim_committee = forms.ModelChoiceField(
        queryset=InterimWelfareCommittee.objects.filter(is_active=True),
        required=False,
        empty_label="— None (assign later if needed) —",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    description = forms.CharField(
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": "Provide details of the admission or bereavement event...",
            }
        ),
    )

    def __init__(self, *args, locked_member=None, allow_committee_assignment=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["event_date"].initial = self.initial.get("event_date", timezone.localdate())
        self.fields["event_type"].choices = [
            (val, f"{label} — Ksh {get_welfare_entitlement_amount(val):,.2f}")
            for val, label in WelfareEventType.choices
        ]
        if locked_member is not None:
            self.fields["member"].queryset = Member.objects.filter(pk=locked_member.pk)
            self.fields["member"].initial = locked_member
        if not allow_committee_assignment:
            self.fields.pop("interim_committee", None)


class InterimCommitteeForm(forms.Form):
    """Chairperson-only form to constitute an Interim Welfare Committee and appoint members."""

    name = forms.CharField(
        max_length=200,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g., 2026 Bereavement & Hospitalization Welfare Committee"}
        ),
    )
    mandate = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": "Scope, review mandate, and coordination duties...",
            }
        ),
    )
    formed_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    chair_member = forms.ModelChoiceField(
        queryset=Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number"),
        required=False,
        label="Committee Chair",
        empty_label="— Select Committee Chair —",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    secretary_member = forms.ModelChoiceField(
        queryset=Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number"),
        required=False,
        label="Committee Secretary",
        empty_label="— Select Committee Secretary —",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    additional_members = forms.ModelMultipleChoiceField(
        queryset=Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number"),
        required=False,
        label="Additional Committee Members",
        widget=forms.CheckboxSelectMultiple(),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["formed_date"].initial = self.initial.get("formed_date", timezone.localdate())

    def clean(self):
        cleaned = super().clean()
        chair = cleaned.get("chair_member")
        sec = cleaned.get("secretary_member")
        others = list(cleaned.get("additional_members") or [])

        if chair and sec and chair.pk == sec.pk:
            raise forms.ValidationError(
                "Committee Chair and Committee Secretary must be two different members."
            )
        if not chair and not sec and not others:
            raise forms.ValidationError(
                "Please appoint at least one active member to the Interim Welfare Committee."
            )
        return cleaned

    def get_members_with_roles(self) -> list[tuple[Member, str]]:
        """Return deduplicated `(Member, CommitteeRole)` appointment tuples."""
        appointments: list[tuple[Member, str]] = []
        seen_ids: set[int] = set()

        chair = self.cleaned_data.get("chair_member")
        if chair:
            appointments.append((chair, CommitteeRole.CHAIR))
            seen_ids.add(chair.pk)

        sec = self.cleaned_data.get("secretary_member")
        if sec and sec.pk not in seen_ids:
            appointments.append((sec, CommitteeRole.SECRETARY))
            seen_ids.add(sec.pk)

        for member in self.cleaned_data.get("additional_members") or []:
            if member.pk not in seen_ids:
                appointments.append((member, CommitteeRole.MEMBER))
                seen_ids.add(member.pk)

        return appointments


class AssignCommitteeForm(forms.Form):
    """Chairperson-only form to assign an active Interim Welfare Committee to a claim."""

    interim_committee = forms.ModelChoiceField(
        queryset=InterimWelfareCommittee.objects.filter(is_active=True),
        empty_label="— Choose an active Interim Committee —",
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )


class ClaimDecisionForm(forms.Form):
    """Approve or Reject a submitted / under-review welfare claim."""

    decision = forms.ChoiceField(
        choices=[
            ("APPROVE", "Approve Claim for Treasurer Payout"),
            ("REJECT", "Reject Claim"),
        ],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    notes = forms.CharField(
        required=False,
        label="Approval Notes / Rejection Reason",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 2,
                "placeholder": "Verification notes (mandatory if rejecting)...",
            }
        ),
    )


class DisburseWelfareClaimForm(forms.Form):
    """Treasurer-only form to disburse an approved welfare benefit claim."""

    disbursed_date = forms.DateField(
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
            attrs={"class": "form-control", "placeholder": "I&M Bank cheque / EFT / M-Pesa reference"}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["disbursed_date"].initial = self.initial.get(
            "disbursed_date", timezone.localdate()
        )


class RecordWelfareRefundForm(forms.Form):
    """Treasurer-only form to record a refund installment against a disbursed welfare advance."""

    payer_member = forms.ModelChoiceField(
        queryset=Member.objects.all().order_by("member_number"),
        label="Remitting Member",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    refund_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    amount = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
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
            attrs={"class": "form-control", "placeholder": "Bank deposit / M-Pesa / EFT reference"}
        ),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )
    is_backdated = forms.BooleanField(
        label="Backdated entry (post with original historical date)",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    original_receipt_number = forms.CharField(
        label="Original Paper Receipt Number (optional)",
        max_length=30,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Optional unique original receipt no."}),
    )
    backdate_reason = forms.CharField(
        label="Reason for Backdated Entry (required if Backdated)",
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Entering verified historical welfare slip"}),
    )

    def __init__(self, *args, claim=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["refund_date"].initial = self.initial.get("refund_date", timezone.localdate())
        if claim is not None:
            self.fields["payer_member"].initial = self.initial.get("payer_member", claim.member)
            self.fields["amount"].initial = self.initial.get(
                "amount", claim.refund_balance_outstanding
            )
            self.fields["amount"].help_text = (
                f"Remaining refundable balance on {claim.claim_number}: "
                f"Ksh {claim.refund_balance_outstanding:,.2f}."
            )

