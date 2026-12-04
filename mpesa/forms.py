"""Forms for Member 'Pay with M-Pesa', C2B Unallocated Allocation, and Bank Reconciliation."""

from decimal import Decimal

from django import forms
from django.utils import timezone

from finance.models import Fine, FineStatus
from investments.models import InvestmentProject, InvestmentProjectStatus
from loans.models import LoanApplication, LoanStatus
from members.models import Member, MemberStatus
from mpesa.daraja import normalize_mpesa_phone
from mpesa.models import MpesaPurpose
from mpesa.services import MAX_SINGLE_MPESA_AMOUNT


MEMBER_PAYABLE_PURPOSES = [
    (MpesaPurpose.MONTHLY_SHARE, MpesaPurpose.MONTHLY_SHARE.label),
    (MpesaPurpose.WELFARE, MpesaPurpose.WELFARE.label),
    (MpesaPurpose.ENTRY_SHARE, MpesaPurpose.ENTRY_SHARE.label),
    (MpesaPurpose.LOAN_REPAYMENT, MpesaPurpose.LOAN_REPAYMENT.label),
    (MpesaPurpose.FINE, MpesaPurpose.FINE.label),
    (MpesaPurpose.PROJECT, MpesaPurpose.PROJECT.label),
]


class MemberMpesaPayForm(forms.Form):
    """Member self-service STK Push initiation form."""

    purpose = forms.ChoiceField(
        choices=MEMBER_PAYABLE_PURPOSES,
        widget=forms.Select(attrs={"class": "form-select", "id": "id_mpesa_purpose"}),
    )
    loan = forms.ModelChoiceField(
        queryset=LoanApplication.objects.none(),
        required=False,
        label="Select Loan to Repay",
        widget=forms.Select(attrs={"class": "form-select", "id": "id_mpesa_loan"}),
    )
    fine = forms.ModelChoiceField(
        queryset=Fine.objects.none(),
        required=False,
        label="Select Unpaid Fine",
        widget=forms.Select(attrs={"class": "form-select", "id": "id_mpesa_fine"}),
    )
    project = forms.ModelChoiceField(
        queryset=InvestmentProject.objects.none(),
        required=False,
        label="Select Investment Project",
        widget=forms.Select(attrs={"class": "form-select", "id": "id_mpesa_project"}),
    )
    amount = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("1.00"),
        max_value=MAX_SINGLE_MPESA_AMOUNT,
        label="Amount (KES)",
        widget=forms.NumberInput(
            attrs={
                "class": "form-control",
                "id": "id_mpesa_amount",
                "step": "0.01",
                "min": "1",
                "max": str(int(MAX_SINGLE_MPESA_AMOUNT)),
            }
        ),
    )
    phone_number = forms.CharField(
        max_length=20,
        label="M-Pesa Phone Number",
        help_text="Normalized automatically to 2547XXXXXXXX before sending the STK Push prompt.",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "id": "id_mpesa_phone",
                "placeholder": "e.g. 0712345678 or 254712345678",
            }
        ),
    )

    def __init__(self, *args, member: Member, default_amount: Decimal | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.member = member
        self.fields["loan"].queryset = LoanApplication.objects.filter(
            member=member,
            status__in=[LoanStatus.ACTIVE, LoanStatus.DEFAULTED],
        ).order_by("loan_number")
        self.fields["fine"].queryset = Fine.objects.filter(
            member=member,
            status__in=[FineStatus.UNPAID, FineStatus.PARTIAL],
        ).order_by("-incident_date")
        self.fields["project"].queryset = InvestmentProject.objects.filter(
            status__in=[InvestmentProjectStatus.FUNDRAISING, InvestmentProjectStatus.COMMENCED]
        ).order_by("project_code")

        if not self.is_bound:
            try:
                self.fields["phone_number"].initial = normalize_mpesa_phone(member.phone)
            except Exception:
                self.fields["phone_number"].initial = member.phone
            if default_amount is not None and default_amount > 0:
                self.fields["amount"].initial = default_amount

    def clean_phone_number(self):
        return normalize_mpesa_phone(self.cleaned_data.get("phone_number", ""))

    def clean(self):
        cleaned = super().clean()
        purpose = cleaned.get("purpose")
        if purpose == MpesaPurpose.LOAN_REPAYMENT and not cleaned.get("loan"):
            self.add_error("loan", "Please select the loan you are repaying.")
        elif purpose == MpesaPurpose.FINE and not cleaned.get("fine"):
            self.add_error("fine", "Please select the fine you are paying.")
        elif purpose == MpesaPurpose.PROJECT and not cleaned.get("project"):
            self.add_error("project", "Please select the investment project.")
        return cleaned


class AllocateC2BPaymentForm(forms.Form):
    """Treasurer / System Admin form to assign an unmatched C2B Paybill payment to a member."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.filter(
            status__in=[MemberStatus.ACTIVE, MemberStatus.SUSPENDED]
        ).order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    purpose = forms.ChoiceField(
        choices=MEMBER_PAYABLE_PURPOSES,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    loan = forms.ModelChoiceField(
        queryset=LoanApplication.objects.filter(
            status__in=[LoanStatus.ACTIVE, LoanStatus.DEFAULTED]
        ).select_related("member"),
        required=False,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    fine = forms.ModelChoiceField(
        queryset=Fine.objects.filter(
            status__in=[FineStatus.UNPAID, FineStatus.PARTIAL]
        ).select_related("member"),
        required=False,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    project = forms.ModelChoiceField(
        queryset=InvestmentProject.objects.filter(
            status__in=[InvestmentProjectStatus.FUNDRAISING, InvestmentProjectStatus.COMMENCED]
        ),
        required=False,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )


class MpesaReconcileForm(forms.Form):
    """Form to sweep & reconcile M-Pesa Clearing transactions into Main I&M Bank Kitale."""

    bank_transfer_reference = forms.CharField(
        max_length=80,
        label="I&M Bank Deposit / Settlement Reference",
        widget=forms.TextInput(
            attrs={
                "class": "form-control form-control-sm",
                "placeholder": "e.g. IM-MPESA-SWEEP-2026-04-01",
            }
        ),
    )
    reconciliation_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control form-control-sm"}),
    )
    notes = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "placeholder": "Optional bank transfer memo"}
        ),
    )

