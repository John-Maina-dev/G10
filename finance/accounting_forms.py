"""Forms for General Ledger, Signatories, 3-of-4 Payment Vouchers, Petty Cash, Operating Tx & Bank Recon."""

from decimal import Decimal

from django import forms
from django.utils import timezone

from accounts.models import User
from contributions.models import PaymentMethod
from core.validators import validate_safe_document_upload
from finance.accounting import seed_chart_of_accounts
from finance.accounting_models import (
    AccountType,
    BankReconciliationItemType,
    GLAccount,
    GLAccountCode,
    OperatingTransactionType,
    PettyCashType,
    SignatorySeat,
    VoucherApprovalDecision,
)
from members.models import Member


class AppointMainSignatoryForm(forms.Form):
    """Appoint one of the 4 constitutional I&M Bank Kitale main account signatories."""

    seat = forms.ChoiceField(
        choices=SignatorySeat.choices,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    user = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True).order_by("first_name", "email"),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    member = forms.ModelChoiceField(
        queryset=Member.objects.all().order_by("member_number"),
        required=False,
        empty_label="— Auto-link if user has member profile —",
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    bank_mandate_reference = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "placeholder": "I&M Bank mandate card ref"}
        ),
    )


class CreatePaymentVoucherForm(forms.Form):
    """Raise a Payment Voucher requiring 3-of-4 signatory approvals before Treasurer execution."""

    voucher_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    payee_name = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Vendor / Recipient full name"}),
    )
    amount = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    bank_account = forms.ModelChoiceField(
        queryset=GLAccount.objects.none(),
        label="Source Bank Account",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    debit_account = forms.ModelChoiceField(
        queryset=GLAccount.objects.none(),
        label="Charge Account (Expense / Asset / Liability)",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    payment_method = forms.ChoiceField(
        choices=PaymentMethod.choices,
        initial=PaymentMethod.EFT,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    payment_reference = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Invoice / cheque / EFT ref"}),
    )
    supporting_document = forms.FileField(
        required=False,
        validators=[validate_safe_document_upload],
        widget=forms.ClearableFileInput(attrs={"class": "form-control"}),
    )
    description = forms.CharField(
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        seed_chart_of_accounts()
        self.fields["voucher_date"].initial = self.initial.get("voucher_date", timezone.localdate())
        self.fields["bank_account"].queryset = GLAccount.objects.filter(
            is_bank_account=True, is_active=True
        )
        self.fields["bank_account"].initial = GLAccount.objects.filter(
            code=GLAccountCode.MAIN_BANK
        ).first()
        self.fields["debit_account"].queryset = GLAccount.objects.filter(
            is_active=True,
            account_type__in=[AccountType.EXPENSE, AccountType.ASSET, AccountType.LIABILITY],
        ).exclude(is_bank_account=True)


class SignPaymentVoucherForm(forms.Form):
    """Active signatory approval or rejection form on a Payment Voucher."""

    decision = forms.ChoiceField(
        choices=VoucherApprovalDecision.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    comment = forms.CharField(
        max_length=255,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Signatory remarks (required if rejecting)"}
        ),
    )


class ExecutePaymentVoucherForm(forms.Form):
    """Treasurer-only form to execute a 3-signatory-approved payment voucher."""

    executed_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    payment_reference = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "I&M Bank EFT / cheque clearance ref"}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["executed_date"].initial = self.initial.get("executed_date", timezone.localdate())


class PettyCashForm(forms.Form):
    """Treasurer-only form for Petty Cash replenishments, disbursements, and returns."""

    transaction_type = forms.ChoiceField(
        choices=PettyCashType.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    transaction_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    amount = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    payee_or_source = forms.CharField(
        max_length=200,
        label="Payee / Float Source",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Recipient or I&M Bank withdrawal"}),
    )
    expense_account = forms.ModelChoiceField(
        queryset=GLAccount.objects.none(),
        required=False,
        label="Expense Category (for Disbursements)",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    voucher_reference = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Petty cash voucher / receipt #"}),
    )
    description = forms.CharField(
        max_length=255,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., Meeting refreshments & printing"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        seed_chart_of_accounts()
        self.fields["transaction_date"].initial = self.initial.get("transaction_date", timezone.localdate())
        self.fields["expense_account"].queryset = GLAccount.objects.filter(
            account_type=AccountType.EXPENSE, is_active=True
        )
        self.fields["expense_account"].initial = GLAccount.objects.filter(
            code=GLAccountCode.PETTY_CASH_OFFICE_EXPENSE
        ).first()


class OperatingTransactionForm(forms.Form):
    """Treasurer-only form for general group operating income & expenses."""

    transaction_type = forms.ChoiceField(
        choices=OperatingTransactionType.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    transaction_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    amount = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    bank_account = forms.ModelChoiceField(
        queryset=GLAccount.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    category_account = forms.ModelChoiceField(
        queryset=GLAccount.objects.none(),
        label="Income (40xx) or Expense (50xx) GL Account",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    counterparty = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Supplier / Bank / Payer"}),
    )
    payment_method = forms.ChoiceField(
        choices=PaymentMethod.choices,
        initial=PaymentMethod.EFT,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    payment_reference = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    description = forms.CharField(
        max_length=255,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        seed_chart_of_accounts()
        self.fields["transaction_date"].initial = self.initial.get("transaction_date", timezone.localdate())
        self.fields["bank_account"].queryset = GLAccount.objects.filter(
            is_bank_account=True, is_active=True
        )
        self.fields["bank_account"].initial = GLAccount.objects.filter(
            code=GLAccountCode.MAIN_BANK
        ).first()
        self.fields["category_account"].queryset = GLAccount.objects.filter(
            account_type__in=[AccountType.INCOME, AccountType.EXPENSE], is_active=True
        )


class BankReconciliationCreateForm(forms.Form):
    """Treasurer-only form to open a bank statement vs. GL book reconciliation."""

    bank_account = forms.ModelChoiceField(
        queryset=GLAccount.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    statement_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    statement_reference = forms.CharField(
        max_length=120,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., I&M Bank Statement — Nov 2026"}),
    )
    statement_closing_balance = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        seed_chart_of_accounts()
        self.fields["statement_date"].initial = self.initial.get("statement_date", timezone.localdate())
        self.fields["bank_account"].queryset = GLAccount.objects.filter(
            is_bank_account=True, is_active=True
        )
        self.fields["bank_account"].initial = GLAccount.objects.filter(
            code=GLAccountCode.MAIN_BANK
        ).first()


class BankReconciliationItemForm(forms.Form):
    """Add a timing item or post an unrecorded bank charge/interest during bank reconciliation."""

    item_type = forms.ChoiceField(
        choices=BankReconciliationItemType.choices,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    item_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control form-control-sm", "type": "date"}),
    )
    amount = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm", "step": "0.01"}),
    )
    description = forms.CharField(
        max_length=255,
        widget=forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Cheque #, deposit ref, or bank charge"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["item_date"].initial = self.initial.get("item_date", timezone.localdate())

