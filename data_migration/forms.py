"""Forms for the G-10 Existing Records / Data Migration wizard, reconciliation, and adjustments."""

from decimal import Decimal

from django import forms
from django.utils import timezone

from data_migration.models import AdjustmentCategory, MigrationDataType
from members.models import Member


class MigrationUploadForm(forms.Form):
    """Step-by-step Excel/CSV import form supporting Dry Run preview and Commit."""

    data_type = forms.ChoiceField(
        choices=MigrationDataType.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    upload_file = forms.FileField(
        label="Excel (.xlsx) or CSV (.csv) File",
        widget=forms.ClearableFileInput(attrs={"class": "form-control", "accept": ".xlsx,.csv"}),
    )
    chunk_size = forms.IntegerField(
        min_value=25,
        max_value=1000,
        initial=200,
        required=False,
        label="Chunk Size (rows per batch for cPanel memory safety)",
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Optional batch note (e.g., 2025 Audited Books)"}
        ),
    )


class ReconciliationControlTotalsForm(forms.Form):
    """Treasurer Control Totals form entered from paper/Excel books prior to Go-Live finalization."""

    as_of_date = forms.DateField(
        initial=timezone.localdate,
        label="Cut-Over / Reconciliation Date",
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    control_total_shares = forms.DecimalField(
        label="Total Member Shares (Group Books — KES)",
        max_digits=14,
        decimal_places=2,
        initial=Decimal("0.00"),
        widget=forms.NumberInput(attrs={"class": "form-control g10-money", "step": "0.01"}),
    )
    control_welfare_fund = forms.DecimalField(
        label="Total Welfare Fund (Group Books — KES)",
        max_digits=14,
        decimal_places=2,
        initial=Decimal("0.00"),
        widget=forms.NumberInput(attrs={"class": "form-control g10-money", "step": "0.01"}),
    )
    control_loans_outstanding = forms.DecimalField(
        label="Total Loans Outstanding (Group Books — KES)",
        max_digits=14,
        decimal_places=2,
        initial=Decimal("0.00"),
        widget=forms.NumberInput(attrs={"class": "form-control g10-money", "step": "0.01"}),
    )
    control_fines_owed = forms.DecimalField(
        label="Total Unpaid Fines Owed (Group Books — KES)",
        max_digits=14,
        decimal_places=2,
        initial=Decimal("0.00"),
        widget=forms.NumberInput(attrs={"class": "form-control g10-money", "step": "0.01"}),
    )
    control_main_bank_balance = forms.DecimalField(
        label="Main Bank Balance — I&M Kitale (KES)",
        max_digits=14,
        decimal_places=2,
        initial=Decimal("0.00"),
        widget=forms.NumberInput(attrs={"class": "form-control g10-money", "step": "0.01"}),
    )
    control_project_bank_balance = forms.DecimalField(
        label="Project Bank Account Balance (KES)",
        max_digits=14,
        decimal_places=2,
        initial=Decimal("0.00"),
        widget=forms.NumberInput(attrs={"class": "form-control g10-money", "step": "0.01"}),
    )
    control_mpesa_balance = forms.DecimalField(
        label="M-Pesa Paybill / Clearing Balance (KES)",
        max_digits=14,
        decimal_places=2,
        initial=Decimal("0.00"),
        widget=forms.NumberInput(attrs={"class": "form-control g10-money", "step": "0.01"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={"class": "form-control", "rows": 2, "placeholder": "Reference to audited trial balance / cashbook page..."}
        ),
    )


class ReconciliationAdjustmentForm(forms.Form):
    """Explained variance adjustment proposal (requires dual Treasurer + Chairperson approval)."""

    category = forms.ChoiceField(
        choices=AdjustmentCategory.choices,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    member = forms.ModelChoiceField(
        queryset=Member.objects.all().order_by("member_number"),
        required=False,
        empty_label="— Group-Level Adjustment (No Single Member) —",
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    amount = forms.DecimalField(
        label="Adjustment Amount (KES — signed +/-)",
        max_digits=14,
        decimal_places=2,
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm g10-money", "step": "0.01"}),
    )
    explanation = forms.CharField(
        min_length=5,
        widget=forms.Textarea(
            attrs={
                "class": "form-control form-control-sm",
                "rows": 2,
                "placeholder": "Explain exact cause of variance (e.g. unpresented bank interest / rounding).",
            }
        ),
    )

