"""Forms for loan applications, collateral uploads, voting, disbursement, and repayments."""

from decimal import Decimal

from django import forms
from django.utils import timezone

from contributions.models import PaymentMethod
from core.validators import validate_safe_document_upload
from loans.models import (
    CollateralVerificationStatus,
    InterestMethod,
    LoanApplication,
    LoanCollateral,
    LoanStatus,
    LoanType,
    VoteDecision,
)
from members.models import Member, MemberStatus


class LoanApplicationForm(forms.Form):
    """Loan application form supporting Emergency, Short-Term, Long-Term, and Top-Ups."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    loan_type = forms.ChoiceField(
        choices=LoanType.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    requested_amount = forms.DecimalField(
        label="Requested Loan Amount (KES)",
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(
            attrs={"class": "form-control g10-money", "step": "0.01", "min": "0.01"}
        ),
    )
    tenure_months = forms.IntegerField(
        label="Repayment Period (Months)",
        min_value=1,
        max_value=36,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "1", "max": "36"}),
    )
    previous_loan = forms.ModelChoiceField(
        label="Top-Up Previous Active Loan (Optional)",
        queryset=LoanApplication.objects.filter(status=LoanStatus.ACTIVE).select_related("member"),
        required=False,
        empty_label="— New Loan (Not a Top-Up) —",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    reducing_balance_method = forms.ChoiceField(
        label="Long-Term Reducing Balance Schedule Mode",
        choices=[
            (
                InterestMethod.REDUCING_BALANCE_EQUAL_PRINCIPAL,
                "Reducing Balance — Equal Principal (Default)",
            ),
            (
                InterestMethod.REDUCING_BALANCE_EMI,
                "Reducing Balance — Equal Monthly Installment (EMI)",
            ),
        ],
        required=False,
        initial=InterestMethod.REDUCING_BALANCE_EQUAL_PRINCIPAL,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    application_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    purpose = forms.CharField(
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": "State the purpose of the loan application.",
            }
        ),
    )
    application_form_document = forms.FileField(
        label="Signed Loan Application Form (Optional Upload)",
        required=False,
        validators=[validate_safe_document_upload],
        widget=forms.ClearableFileInput(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, locked_member: Member | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        if locked_member is not None:
            self.fields["member"].queryset = Member.objects.filter(pk=locked_member.pk)
            self.fields["member"].initial = locked_member
            self.fields["previous_loan"].queryset = LoanApplication.objects.filter(
                member=locked_member, status=LoanStatus.ACTIVE
            )


class LoanCollateralForm(forms.ModelForm):
    """Collateral + mandatory Lawyer's Written Oath upload form for Secured Long-Term Loans."""

    class Meta:
        model = LoanCollateral
        fields = (
            "collateral_type",
            "document_number",
            "owner_name",
            "estimated_value",
            "advocate_name",
            "oath_date",
            "collateral_document",
            "lawyers_oath_document",
            "description",
        )
        widgets = {
            "collateral_type": forms.Select(attrs={"class": "form-select"}),
            "document_number": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "e.g. KDK 123A / Kitale Municipality Block 4/102",
                }
            ),
            "owner_name": forms.TextInput(attrs={"class": "form-control"}),
            "estimated_value": forms.NumberInput(
                attrs={"class": "form-control g10-money", "step": "0.01", "min": "0.01"}
            ),
            "advocate_name": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Advocate / Commissioner for Oaths"}
            ),
            "oath_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}),
            "collateral_document": forms.ClearableFileInput(attrs={"class": "form-control"}),
            "lawyers_oath_document": forms.ClearableFileInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["collateral_document"].required = True
        self.fields["lawyers_oath_document"].required = True


class CollateralVerificationForm(forms.Form):
    """Officer verification of uploaded collateral and lawyer's oath."""

    verification_status = forms.ChoiceField(
        choices=[
            (CollateralVerificationStatus.VERIFIED, "Verified — Collateral & Lawyer's Oath Valid"),
            (CollateralVerificationStatus.REJECTED, "Rejected — Incomplete or Invalid"),
        ],
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    verification_notes = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "placeholder": "Verification remarks"}
        ),
    )


class LoanVoteForm(forms.Form):
    """Unanimous member approval vote form with comment tracking."""

    decision = forms.ChoiceField(
        choices=VoteDecision.choices,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    comment = forms.CharField(
        max_length=500,
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control form-control-sm",
                "placeholder": "Comment (required if Rejecting)",
            }
        ),
    )


class LoanDisbursementForm(forms.Form):
    """Treasurer disbursement form linked to MemberLedgerEntry."""

    disbursement_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"class": "form-control form-control-sm", "type": "date"}),
    )
    payment_method = forms.ChoiceField(
        choices=PaymentMethod.choices,
        initial=PaymentMethod.EFT,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    payment_reference = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control form-control-sm",
                "placeholder": "I&M Bank EFT / Cheque / M-Pesa ref",
            }
        ),
    )
    activate_immediately = forms.BooleanField(
        label="Activate immediately after disbursement",
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )


class LoanRepaymentForm(forms.Form):
    """Treasurer repayment recording form."""

    payment_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    amount = forms.DecimalField(
        label="Repayment Amount (KES)",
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
            attrs={"class": "form-control", "placeholder": "I&M Bank slip / M-Pesa ref"}
        ),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )
    is_backdated = forms.BooleanField(
        label="Backdated entry (post repayment with original historical date)",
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
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Recording historical bank deposit slip"}),
    )

