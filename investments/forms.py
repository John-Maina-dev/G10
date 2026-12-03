"""Forms for G-10 Investments & Project Accounts (projects, signatories, transfers, contributions, income, profit & vesting)."""

from decimal import Decimal

from django import forms
from django.utils import timezone

from contributions.models import PaymentMethod
from core.constants import ConstitutionKey
from core.services import (
    get_decimal_setting,
    get_int_setting,
    get_text_setting,
)
from investments.models import (
    InvestmentCategory,
    ProjectAccountSignatory,
    ProjectCashflowCategory,
    ProjectCashflowType,
)
from members.models import Member, MemberStatus


class InvestmentProjectCreateForm(forms.Form):
    """Create a new investment project with its dedicated separate project bank account."""

    name = forms.CharField(
        max_length=200,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g., Kitale Milimani Rental Apartments"}
        ),
    )
    category = forms.ChoiceField(
        choices=InvestmentCategory.choices,
        initial=InvestmentCategory.REAL_ESTATE,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    location = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g., Milimani, Kitale"}
        ),
    )
    target_capital = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    scope_summary = forms.CharField(
        label="Approved Project Scope & Plan",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": "Define the project scope clearly (permanently locked once project commences)...",
            }
        ),
    )

    # Separate Project Bank Account fields
    bank_name = forms.CharField(
        max_length=150,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    branch = forms.CharField(
        max_length=120,
        required=False,
        initial="Kitale",
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    account_name = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Auto-filled from project name if left blank"}
        ),
    )
    account_number = forms.CharField(
        max_length=50,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Dedicated project bank account number"}
        ),
    )
    required_signatories_count = forms.IntegerField(
        min_value=1,
        max_value=10,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    opened_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    initial_signatories = forms.ModelMultipleChoiceField(
        queryset=Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number"),
        required=False,
        label="Initial Appointed Project Signatories",
        widget=forms.CheckboxSelectMultiple(),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        threshold = get_decimal_setting(ConstitutionKey.INVESTMENT_PROJECT_START_THRESHOLD)
        bank = get_text_setting(ConstitutionKey.BANK_ACCOUNT_INSTITUTION)
        req_sigs = get_int_setting(ConstitutionKey.BANK_MAIN_REQUIRED_SIGNATORIES)
        self.fields["target_capital"].initial = self.initial.get("target_capital", threshold)
        self.fields["target_capital"].help_text = (
            f"Minimum constitutional start threshold: Ksh {threshold:,.2f}."
        )
        self.fields["bank_name"].initial = self.initial.get("bank_name", bank)
        self.fields["required_signatories_count"].initial = self.initial.get(
            "required_signatories_count", req_sigs
        )
        self.fields["opened_date"].initial = self.initial.get("opened_date", timezone.localdate())


class InvestmentProjectUpdateForm(forms.Form):
    """Pre-commencement project edit form (blocked once no-deviation lock is active)."""

    name = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    category = forms.ChoiceField(
        choices=InvestmentCategory.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    location = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    target_capital = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    scope_summary = forms.CharField(
        label="Approved Project Scope & Plan",
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 4}),
    )


class AppointSignatoryForm(forms.Form):
    """Appoint an active member as a signatory on a project's separate bank account."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    role_title = forms.CharField(
        max_length=100,
        initial="Appointed Project Signatory",
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "placeholder": "e.g., Treasurer / Member Signatory"}
        ),
    )


class ProjectContributionForm(forms.Form):
    """Treasurer-only form to record a member's Ksh 500,000 investment contribution (or installment)."""

    member = forms.ModelChoiceField(
        queryset=Member.objects.filter(
            status__in=[MemberStatus.ACTIVE, MemberStatus.SUSPENDED]
        ).order_by("member_number"),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    contribution_date = forms.DateField(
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
            attrs={"class": "form-control", "placeholder": "Bank deposit slip / EFT / M-Pesa ref"}
        ),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, project=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contribution_date"].initial = self.initial.get(
            "contribution_date", timezone.localdate()
        )
        std = (
            project.standard_member_contribution
            if project is not None
            else get_decimal_setting(ConstitutionKey.INVESTMENT_MEMBER_CONTRIBUTION)
        )
        self.fields["amount"].initial = self.initial.get("amount", std)
        if project is not None:
            self.fields["amount"].help_text = (
                f"Standard contribution: Ksh {std:,.2f} | "
                f"Single-member {project.max_member_holding_pct:.2f}% cap: "
                f"Ksh {project.max_single_member_holding_amount:,.2f}."
            )


class MainToProjectTransferForm(forms.Form):
    """Treasurer-only form to transfer pooled capital from Main Account to the separate Project Account."""

    transfer_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    amount = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    source_account_name = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    bank_reference = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "I&M Bank internal transfer / RTGS ref"}
        ),
    )
    authorizing_signatories = forms.ModelMultipleChoiceField(
        queryset=ProjectAccountSignatory.objects.none(),
        label="Authorizing Project Signatories",
        widget=forms.CheckboxSelectMultiple(),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, project_account=None, **kwargs):
        super().__init__(*args, **kwargs)
        default_source = f"{get_text_setting(ConstitutionKey.BANK_ACCOUNT_INSTITUTION)} — G-10 Main Account"
        self.fields["transfer_date"].initial = self.initial.get("transfer_date", timezone.localdate())
        self.fields["source_account_name"].initial = self.initial.get(
            "source_account_name", default_source
        )
        if project_account is not None:
            self.fields["authorizing_signatories"].queryset = (
                project_account.signatories.select_related("member").filter(is_active=True)
            )
            self.fields["authorizing_signatories"].help_text = (
                f"Select at least {project_account.required_signatories_count} active appointed "
                f"signatories who co-signed this bank transfer."
            )
            pending = project_account.project.pending_main_to_project_transfer
            if pending > Decimal("0.00"):
                self.fields["amount"].initial = self.initial.get("amount", pending)
                self.fields["amount"].help_text = (
                    f"Pending untransferred member contributions for this project: Ksh {pending:,.2f}."
                )


class CommenceProjectForm(forms.Form):
    """Commence a funded investment project and engage the permanent no-deviation lock."""

    commenced_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control form-control-sm", "type": "date"}),
    )
    commencement_minutes_ref = forms.CharField(
        max_length=150,
        required=False,
        label="Minutes / Resolution Reference",
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "placeholder": "e.g., Regular Meeting Minutes — May 2026"}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["commenced_date"].initial = self.initial.get("commenced_date", timezone.localdate())


class ProjectCashflowForm(forms.Form):
    """Treasurer-only form to record project income or expenses."""

    entry_type = forms.ChoiceField(
        choices=ProjectCashflowType.choices,
        initial=ProjectCashflowType.INCOME,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    category = forms.ChoiceField(
        choices=ProjectCashflowCategory.choices,
        initial=ProjectCashflowCategory.RENTAL_INCOME,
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
    payment_method = forms.ChoiceField(
        choices=PaymentMethod.choices,
        initial=PaymentMethod.EFT,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    payment_reference = forms.CharField(
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Bank ref / receipt / invoice #"}),
    )
    description = forms.CharField(
        max_length=255,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g., Q2 2026 Rental Income — Block A"}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["transaction_date"].initial = self.initial.get(
            "transaction_date", timezone.localdate()
        )


class ProfitDistributionForm(forms.Form):
    """Treasurer-only form to declare and execute a proportional project profit distribution."""

    distribution_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    period_label = forms.CharField(
        max_length=120,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g., FY 2026 Net Rental Profit Distribution"}
        ),
    )
    total_amount = forms.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, project=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["distribution_date"].initial = self.initial.get(
            "distribution_date", timezone.localdate()
        )
        if project is not None:
            avail = project.undistributed_profit
            self.fields["total_amount"].initial = self.initial.get("total_amount", avail)
            self.fields["total_amount"].help_text = (
                f"Undistributed net project profit available: Ksh {avail:,.2f} "
                f"(Project account cash: Ksh {project.project_account_cash_balance:,.2f})."
            )


class VestDeceasedSharesForm(forms.Form):
    """Secretary-only form to vest a deceased member's project holding to confidential Next of Kin."""

    vested_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    death_certificate_ref = forms.CharField(
        max_length=100,
        required=False,
        label="Death Certificate / Burial Permit Reference",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Optional official certificate number"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vested_date"].initial = self.initial.get("vested_date", timezone.localdate())

