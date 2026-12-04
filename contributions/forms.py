"""Forms for Treasurer contribution recording, obligation generation, and excuses."""

import calendar
from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from contributions.models import PaymentMethod
from members.models import Member

MONTH_CHOICES = [(m, calendar.month_name[m]) for m in range(1, 13)]


class RecordContributionPaymentForm(forms.Form):
    """
    Treasurer form to record one or more contribution allocations on a single
    numbered receipt (Entry Share, Monthly Share, Welfare, Default Penalty).
    """

    member = forms.ModelChoiceField(
        queryset=Member.objects.all().order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    payment_date = forms.DateField(
        initial=timezone.localdate,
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
            attrs={
                "class": "form-control",
                "placeholder": "M-Pesa code, I&M Bank slip no., or cheque no.",
            }
        ),
    )
    period_year = forms.IntegerField(
        min_value=2019,
        max_value=2100,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    period_month = forms.ChoiceField(
        choices=MONTH_CHOICES,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    entry_share_amount = forms.DecimalField(
        label="Entry Share Payment (KES)",
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.00"),
        required=False,
        initial=Decimal("0.00"),
        widget=forms.NumberInput(
            attrs={"class": "form-control g10-money", "step": "0.01", "min": "0"}
        ),
    )
    monthly_share_amount = forms.DecimalField(
        label="Monthly Share Contribution (KES)",
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.00"),
        required=False,
        initial=Decimal("0.00"),
        widget=forms.NumberInput(
            attrs={"class": "form-control g10-money", "step": "0.01", "min": "0"}
        ),
    )
    welfare_amount = forms.DecimalField(
        label="Monthly Welfare Contribution (KES)",
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.00"),
        required=False,
        initial=Decimal("0.00"),
        widget=forms.NumberInput(
            attrs={"class": "form-control g10-money", "step": "0.01", "min": "0"}
        ),
    )
    penalty_amount = forms.DecimalField(
        label="Default Penalty Payment (KES)",
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.00"),
        required=False,
        initial=Decimal("0.00"),
        widget=forms.NumberInput(
            attrs={"class": "form-control g10-money", "step": "0.01", "min": "0"}
        ),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 2,
                "placeholder": "Optional receipt notes",
            }
        ),
    )
    is_backdated = forms.BooleanField(
        label="Backdated entry (enter past payment with original date & receipt)",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    original_receipt_number = forms.CharField(
        label="Original Paper Receipt Number (optional — must be unique)",
        max_length=30,
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Leave blank to auto-generate, or enter paper receipt no. e.g. G10-RCT-2025-0120",
            }
        ),
    )
    backdate_reason = forms.CharField(
        label="Reason for Backdated Entry (required if Backdated)",
        max_length=255,
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "e.g. Entering verified cashbook receipt from prior month",
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            today = timezone.localdate()
            self.fields["period_year"].initial = today.year
            self.fields["period_month"].initial = today.month

    def clean(self):
        cleaned = super().clean()
        cleaned["period_month"] = int(cleaned.get("period_month") or timezone.localdate().month)
        zero = Decimal("0.00")
        entry_amt = cleaned.get("entry_share_amount") or zero
        monthly_amt = cleaned.get("monthly_share_amount") or zero
        welfare_amt = cleaned.get("welfare_amount") or zero
        penalty_amt = cleaned.get("penalty_amount") or zero

        cleaned["entry_share_amount"] = entry_amt
        cleaned["monthly_share_amount"] = monthly_amt
        cleaned["welfare_amount"] = welfare_amt
        cleaned["penalty_amount"] = penalty_amt

        if (entry_amt + monthly_amt + welfare_amt + penalty_amt) <= zero:
            raise ValidationError(
                "Enter at least one positive payment amount (Entry Share, Monthly Share, Welfare, or Penalty)."
            )
        return cleaned


class GenerateObligationsForm(forms.Form):
    """Select year and month to generate monthly share and welfare obligations."""

    year = forms.IntegerField(
        min_value=2019,
        max_value=2100,
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm"}),
    )
    month = forms.ChoiceField(
        choices=MONTH_CHOICES,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )

    def clean_month(self):
        return int(self.cleaned_data["month"])


class ExcuseMonthlyShareForm(forms.Form):
    """Form to record an approved valid reason excusing a missed monthly share."""

    excuse_note = forms.CharField(
        label="Approved Valid Reason",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": "Document the valid reason and meeting/officer approval.",
            }
        ),
    )

