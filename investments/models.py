"""
Models for the G-10 Investments & Project Accounts module:
- Investment Projects (e.g., Real Estate, Land Acquisition) with strict post-commencement
  no-deviation scope lock
- Separate Project Bank Account with Appointed Signatories
- Main-to-Project Account Transfers (signed by required appointed signatories)
- Member Project Contributions (Ksh 500,000 standard target, 20% single-member holding cap)
- Project Income / Expenses and Proportional Profit Distributions
- Deceased Member Investment Share Vesting to Confidential Next of Kin

All monetary amounts use `DecimalField(max_digits=14, decimal_places=2)` and all
constitutional rules are read dynamically from `core.ConstitutionSetting`.
"""

from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone

from contributions.models import MemberLedgerEntry, PaymentMethod
from core.constants import RecordSource
from core.crypto import EncryptedTextField
from members.models import Member, NextOfKin

ZERO = Decimal("0.00")
TWO_PLACES = Decimal("0.01")


def _q(val: Decimal) -> Decimal:
    return Decimal(val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


class InvestmentCategory(models.TextChoices):
    REAL_ESTATE = "REAL_ESTATE", "Real Estate Development"
    LAND_ACQUISITION = "LAND_ACQUISITION", "Land Acquisition & Subdivision"
    COMMERCIAL_PROPERTY = "COMMERCIAL_PROPERTY", "Commercial / Rental Property"
    AGRICULTURE = "AGRICULTURE", "Agribusiness / Commercial Farming"
    TREASURY_SECURITIES = "TREASURY_SECURITIES", "Treasury Bills / Bonds"
    OTHER = "OTHER", "Other Approved Investment"


class InvestmentProjectStatus(models.TextChoices):
    PROPOSED = "PROPOSED", "Proposed"
    FUNDRAISING = "FUNDRAISING", "Fundraising (Pre-Start)"
    COMMENCED = "COMMENCED", "Commenced (Scope Locked)"
    COMPLETED = "COMPLETED", "Completed (Scope Locked)"
    CANCELLED = "CANCELLED", "Cancelled (Before Start)"


class TransferStatus(models.TextChoices):
    EXECUTED = "EXECUTED", "Executed"
    REVERSED = "REVERSED", "Reversed"


class ProjectCashflowType(models.TextChoices):
    INCOME = "INCOME", "Project Income"
    EXPENSE = "EXPENSE", "Project Expense"


class ProjectCashflowCategory(models.TextChoices):
    RENTAL_INCOME = "RENTAL_INCOME", "Rental / Lease Income"
    PROPERTY_SALE = "PROPERTY_SALE", "Plot / Property Sale Proceeds"
    INTEREST_INCOME = "INTEREST_INCOME", "Bank / Investment Interest"
    OTHER_INCOME = "OTHER_INCOME", "Other Project Income"
    ACQUISITION_COST = "ACQUISITION_COST", "Land / Asset Acquisition Cost"
    DEVELOPMENT_COST = "DEVELOPMENT_COST", "Construction / Development Cost"
    LEGAL_SURVEY = "LEGAL_SURVEY", "Legal, Stamp Duty & Survey Fees"
    MAINTENANCE_RATES = "MAINTENANCE_RATES", "Maintenance, Rates & Utilities"
    OTHER_EXPENSE = "OTHER_EXPENSE", "Other Project Expense"


class InvestmentProject(models.Model):
    """
    Group investment venture financed via a separate project bank account.

    Constitutional invariants enforced at model and service layers:
    - Project may commence ONLY once the separate project account holds at least
      `start_threshold` (default Ksh 5,000,000.00 from ConstitutionSetting).
    - Once commenced (`is_scope_locked=True`), NO deviation is permitted: name,
      category, location, scope_summary, and target_capital are permanently locked,
      and the project cannot be cancelled or reverted to pre-start status.
    - Single-member holding is capped at `max_member_holding_pct` (default 20.00%).
    """

    LOCKED_SCOPE_FIELDS: tuple[str, ...] = (
        "name",
        "category",
        "location",
        "scope_summary",
        "target_capital",
    )

    project_code = models.CharField(max_length=30, unique=True, db_index=True)
    name = models.CharField(max_length=200)
    category = models.CharField(
        max_length=25,
        choices=InvestmentCategory.choices,
        default=InvestmentCategory.REAL_ESTATE,
        db_index=True,
    )
    location = models.CharField(
        max_length=200,
        blank=True,
        help_text="Physical location (e.g., Kitale Town, Trans-Nzoia County).",
    )
    scope_summary = models.TextField(
        help_text="Approved project scope & execution plan (permanently locked after commencement).",
    )
    target_capital = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Target total project sum (must be at least the constitutional start threshold).",
    )

    # Constitutional parameters snapshotted on creation from ConstitutionSetting
    standard_member_contribution = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Standard contribution per member (from ConstitutionSetting, default Ksh 500,000).",
    )
    start_threshold = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Minimum separate project account balance required before starting (default Ksh 5,000,000).",
    )
    max_member_holding_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(Decimal("100.00"))],
        help_text="Single-member ownership cap percentage (from ConstitutionSetting, default 20.00%).",
    )

    status = models.CharField(
        max_length=20,
        choices=InvestmentProjectStatus.choices,
        default=InvestmentProjectStatus.FUNDRAISING,
        db_index=True,
    )

    # Strict constitutional no-deviation lock after project commencement
    is_scope_locked = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Automatically locked upon commencement; prevents any scope deviation.",
    )
    commenced_date = models.DateField(null=True, blank=True)
    commenced_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="commenced_investment_projects",
    )
    commencement_minutes_ref = models.CharField(
        max_length=150,
        blank=True,
        help_text="Meeting / AGM resolution reference authorizing commencement.",
    )
    completed_date = models.DateField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_investment_projects",
    )
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Investment Project"
        verbose_name_plural = "Investment Projects"

    def _validate_no_deviation_lock(self) -> None:
        """Enforce the constitutional no-deviation rule on commenced/completed projects."""
        if not self.pk:
            return
        persisted = (
            InvestmentProject.objects.filter(pk=self.pk)
            .values("is_scope_locked", "status", *self.LOCKED_SCOPE_FIELDS)
            .first()
        )
        if not persisted or not persisted["is_scope_locked"]:
            return

        if not self.is_scope_locked:
            raise ValidationError(
                "No-deviation lock cannot be removed once an investment project has commenced."
            )

        changed_fields = []
        for field in self.LOCKED_SCOPE_FIELDS:
            if getattr(self, field) != persisted[field]:
                changed_fields.append(field)
        if changed_fields:
            raise ValidationError(
                f"Constitutional no-deviation lock active: cannot modify "
                f"{', '.join(changed_fields)} after project commencement."
            )

        if self.status not in {
            InvestmentProjectStatus.COMMENCED,
            InvestmentProjectStatus.COMPLETED,
        }:
            raise ValidationError(
                "Constitutional no-deviation lock active: a commenced project cannot be "
                "cancelled or reverted to fundraising/proposed status."
            )

    def clean(self):
        super().clean()
        if (
            self.target_capital is not None
            and self.start_threshold is not None
            and self.target_capital < self.start_threshold
        ):
            raise ValidationError(
                {
                    "target_capital": (
                        f"Target capital (Ksh {self.target_capital:,.2f}) cannot be less than "
                        f"the constitutional project start threshold (Ksh {self.start_threshold:,.2f})."
                    )
                }
            )
        self._validate_no_deviation_lock()

    def save(self, *args, **kwargs):
        self._validate_no_deviation_lock()
        super().save(*args, **kwargs)

    def get_absolute_url(self) -> str:
        return reverse("investments:project_detail", kwargs={"pk": self.pk})

    # --- Computed Financial Aggregates (exact Decimal) ---

    @property
    def total_member_contributions(self) -> Decimal:
        total = self.holdings.aggregate(t=Sum("amount_contributed"))["t"]
        return _q(total or ZERO)

    @property
    def effective_project_sum(self) -> Decimal:
        """Authoritative denominator for 20% single-member cap validation."""
        return _q(max(self.target_capital, self.start_threshold, self.total_member_contributions))

    @property
    def max_single_member_holding_amount(self) -> Decimal:
        return _q(self.effective_project_sum * self.max_member_holding_pct / Decimal("100"))

    @property
    def project_account_funded_capital(self) -> Decimal:
        """Total capital transferred from the Main Account into this project's separate bank account."""
        try:
            account = self.project_account
        except ProjectBankAccount.DoesNotExist:
            return ZERO
        total = account.transfers.filter(status=TransferStatus.EXECUTED).aggregate(
            t=Sum("amount")
        )["t"]
        return _q(total or ZERO)

    @property
    def pending_main_to_project_transfer(self) -> Decimal:
        rem = self.total_member_contributions - self.project_account_funded_capital
        return _q(rem) if rem > ZERO else ZERO

    @property
    def total_income(self) -> Decimal:
        total = self.cashflows.filter(entry_type=ProjectCashflowType.INCOME).aggregate(
            t=Sum("amount")
        )["t"]
        return _q(total or ZERO)

    @property
    def total_expenses(self) -> Decimal:
        total = self.cashflows.filter(entry_type=ProjectCashflowType.EXPENSE).aggregate(
            t=Sum("amount")
        )["t"]
        return _q(total or ZERO)

    @property
    def net_profit(self) -> Decimal:
        return _q(self.total_income - self.total_expenses)

    @property
    def total_profits_distributed(self) -> Decimal:
        total = self.profit_distributions.aggregate(t=Sum("total_amount"))["t"]
        return _q(total or ZERO)

    @property
    def undistributed_profit(self) -> Decimal:
        rem = self.net_profit - self.total_profits_distributed
        return _q(rem) if rem > ZERO else ZERO

    @property
    def project_account_cash_balance(self) -> Decimal:
        """Liquid balance held in the separate project bank account."""
        return _q(
            self.project_account_funded_capital
            + self.total_income
            - self.total_expenses
            - self.total_profits_distributed
        )

    @property
    def is_start_threshold_met(self) -> bool:
        return self.project_account_funded_capital >= self.start_threshold

    @property
    def start_threshold_progress_pct(self) -> Decimal:
        if self.start_threshold <= ZERO:
            return Decimal("100.00")
        pct = (self.project_account_funded_capital * Decimal("100")) / self.start_threshold
        return min(Decimal("100.00"), _q(pct))

    @property
    def status_badge_class(self) -> str:
        return {
            InvestmentProjectStatus.PROPOSED: "secondary",
            InvestmentProjectStatus.FUNDRAISING: "info text-dark",
            InvestmentProjectStatus.COMMENCED: "success",
            InvestmentProjectStatus.COMPLETED: "primary",
            InvestmentProjectStatus.CANCELLED: "danger",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.project_code} — {self.name}"


class ProjectBankAccount(models.Model):
    """Separate dedicated project bank account fed from the G-10 main bank account."""

    project = models.OneToOneField(
        InvestmentProject,
        on_delete=models.CASCADE,
        related_name="project_account",
    )
    bank_name = models.CharField(max_length=150)
    branch = models.CharField(max_length=120, blank=True, default="Kitale")
    account_name = models.CharField(max_length=200)
    account_number = models.CharField(max_length=50, unique=True, db_index=True)
    required_signatories_count = models.PositiveSmallIntegerField(
        default=3,
        validators=[MinValueValidator(1), MaxValueValidator(10)],
        help_text="Minimum number of appointed signatories required to authorize transfers.",
    )
    opened_date = models.DateField(default=timezone.localdate)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_project_accounts",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Project Bank Account"
        verbose_name_plural = "Project Bank Accounts"

    @property
    def active_signatories_count(self) -> int:
        return self.signatories.filter(is_active=True).count()

    @property
    def has_required_signatories(self) -> bool:
        return self.active_signatories_count >= self.required_signatories_count

    def __str__(self) -> str:
        return f"{self.account_name} ({self.account_number}) — {self.bank_name}"


class ProjectAccountSignatory(models.Model):
    """Member appointed as a signatory to a project's separate bank account."""

    project_account = models.ForeignKey(
        ProjectBankAccount,
        on_delete=models.CASCADE,
        related_name="signatories",
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="project_signatory_appointments",
    )
    role_title = models.CharField(
        max_length=100,
        default="Appointed Project Signatory",
        help_text="e.g., Chairperson, Treasurer, Secretary, or Appointed Member Signatory.",
    )
    appointed_date = models.DateField(default=timezone.localdate)
    appointed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="appointed_project_signatories",
    )
    is_active = models.BooleanField(default=True, db_index=True)
    removed_date = models.DateField(null=True, blank=True)

    class Meta:
        unique_together = [("project_account", "member")]
        ordering = ["-is_active", "appointed_date", "member__member_number"]
        verbose_name = "Project Account Signatory"
        verbose_name_plural = "Project Account Signatories"

    def __str__(self) -> str:
        state = "Active" if self.is_active else "Inactive"
        return f"{self.member.full_name} ({self.role_title} — {state})"


class MainToProjectTransfer(models.Model):
    """
    Transfer feeding funds from the group's Main Account (I&M Bank Kitale)
    into the separate Project Bank Account, authorized by appointed signatories.
    """

    transfer_reference = models.CharField(max_length=30, unique=True, db_index=True)
    project_account = models.ForeignKey(
        ProjectBankAccount,
        on_delete=models.PROTECT,
        related_name="transfers",
    )
    transfer_date = models.DateField(default=timezone.localdate, db_index=True)
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    source_account_name = models.CharField(
        max_length=200,
        default="I&M Bank, Kitale — G-10 Main Account",
    )
    bank_reference = models.CharField(
        max_length=100,
        blank=True,
        help_text="Bank EFT / RTGS / internal transfer slip number.",
    )
    authorizing_signatories = models.ManyToManyField(
        ProjectAccountSignatory,
        related_name="authorized_transfers",
        help_text="Appointed active signatories who co-signed this transfer instruction.",
    )
    status = models.CharField(
        max_length=15,
        choices=TransferStatus.choices,
        default=TransferStatus.EXECUTED,
        db_index=True,
    )
    executed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="executed_project_transfers",
        help_text="Treasurer who executed the main-to-project bank transfer.",
    )
    notes = models.TextField(blank=True)
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-transfer_date", "-id"]
        verbose_name = "Main-to-Project Transfer"
        verbose_name_plural = "Main-to-Project Transfers"

    def __str__(self) -> str:
        return (
            f"{self.transfer_reference} — {self.project_account.project.project_code} "
            f"(Ksh {self.amount:,.2f})"
        )


class ProjectMemberHolding(models.Model):
    """
    Aggregated investment equity holding of a single member in an InvestmentProject.

    Capped at `project.max_member_holding_pct` (20.00%). Upon a member's death,
    vests confidentially via the Secretary to their nominated Next of Kin.
    """

    project = models.ForeignKey(
        InvestmentProject,
        on_delete=models.PROTECT,
        related_name="holdings",
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="investment_holdings",
    )
    amount_contributed = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO)],
    )
    is_vested_to_nok = models.BooleanField(
        default=False,
        db_index=True,
        help_text="True once a deceased member's project shares have vested in their Next of Kin.",
    )
    vested_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("project", "member")]
        ordering = ["-amount_contributed", "member__member_number"]
        verbose_name = "Project Member Holding"
        verbose_name_plural = "Project Member Holdings"

    @property
    def ownership_percentage(self) -> Decimal:
        """Member's proportional equity share of total actual contributions to this project."""
        total = self.project.total_member_contributions
        if total <= ZERO:
            return ZERO
        return ((self.amount_contributed * Decimal("100")) / total).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    @property
    def cap_usage_percentage(self) -> Decimal:
        """Member's share against the project sum used for the 20% cap."""
        denom = self.project.effective_project_sum
        if denom <= ZERO:
            return ZERO
        return ((self.amount_contributed * Decimal("100")) / denom).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    @property
    def remaining_to_standard_contribution(self) -> Decimal:
        rem = self.project.standard_member_contribution - self.amount_contributed
        return _q(rem) if rem > ZERO else ZERO

    def __str__(self) -> str:
        vest = " [VESTED TO NOK]" if self.is_vested_to_nok else ""
        return (
            f"{self.project.project_code} — {self.member.member_number}: "
            f"Ksh {self.amount_contributed:,.2f}{vest}"
        )


class ProjectMemberContribution(models.Model):
    """Individual Treasurer-receipted investment contribution payment toward a project."""

    receipt_number = models.CharField(max_length=30, unique=True, db_index=True)
    holding = models.ForeignKey(
        ProjectMemberHolding,
        on_delete=models.PROTECT,
        related_name="contributions",
    )
    project = models.ForeignKey(
        InvestmentProject,
        on_delete=models.PROTECT,
        related_name="member_contributions",
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="project_contributions",
    )
    contribution_date = models.DateField(default=timezone.localdate, db_index=True)
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.BANK_DEPOSIT,
    )
    payment_reference = models.CharField(max_length=100, blank=True)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="received_investment_contributions",
    )
    ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="investment_contribution_record",
    )
    notes = models.TextField(blank=True)
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-contribution_date", "-id"]
        verbose_name = "Project Member Contribution"
        verbose_name_plural = "Project Member Contributions"

    def __str__(self) -> str:
        return (
            f"{self.receipt_number} — {self.member.member_number} "
            f"({self.project.project_code}: Ksh {self.amount:,.2f})"
        )


class ProjectCashflow(models.Model):
    """Project income (rent, land sales, interest) and operating/development expenses."""

    entry_code = models.CharField(max_length=30, unique=True, db_index=True)
    project = models.ForeignKey(
        InvestmentProject,
        on_delete=models.PROTECT,
        related_name="cashflows",
    )
    entry_type = models.CharField(
        max_length=10,
        choices=ProjectCashflowType.choices,
        db_index=True,
    )
    category = models.CharField(
        max_length=25,
        choices=ProjectCashflowCategory.choices,
        default=ProjectCashflowCategory.RENTAL_INCOME,
    )
    transaction_date = models.DateField(default=timezone.localdate, db_index=True)
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.EFT,
    )
    payment_reference = models.CharField(max_length=100, blank=True)
    description = models.CharField(max_length=255)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="recorded_project_cashflows",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-transaction_date", "-id"]
        verbose_name = "Project Income / Expense"
        verbose_name_plural = "Project Income & Expenses"

    def __str__(self) -> str:
        return (
            f"{self.entry_code} — {self.project.project_code} "
            f"({self.get_entry_type_display()}: Ksh {self.amount:,.2f})"
        )


class ProfitDistribution(models.Model):
    """Proportional profit distribution batch declared from realized net project profits."""

    distribution_code = models.CharField(max_length=30, unique=True, db_index=True)
    project = models.ForeignKey(
        InvestmentProject,
        on_delete=models.PROTECT,
        related_name="profit_distributions",
    )
    distribution_date = models.DateField(default=timezone.localdate, db_index=True)
    period_label = models.CharField(
        max_length=120,
        help_text="e.g., FY 2026 Rental Profit Distribution or Plot Sale Profit Split.",
    )
    total_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="recorded_profit_distributions",
    )
    notes = models.TextField(blank=True)
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-distribution_date", "-id"]
        verbose_name = "Project Profit Distribution"
        verbose_name_plural = "Project Profit Distributions"

    def __str__(self) -> str:
        return (
            f"{self.distribution_code} — {self.project.project_code} "
            f"(Ksh {self.total_amount:,.2f})"
        )


class ProfitDistributionPayout(models.Model):
    """
    Individual shareholder payout line inside a `ProfitDistribution`.

    When a holding has vested on a member's death, `vested_next_of_kin` and
    `recipient_name` route the profit directly to the vested Next of Kin / Trustee.
    """

    distribution = models.ForeignKey(
        ProfitDistribution,
        on_delete=models.CASCADE,
        related_name="payouts",
    )
    holding = models.ForeignKey(
        ProjectMemberHolding,
        on_delete=models.PROTECT,
        related_name="profit_payouts",
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="investment_profit_payouts",
    )
    vested_next_of_kin = models.ForeignKey(
        NextOfKin,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="vested_profit_payouts",
    )
    recipient_name = models.CharField(max_length=200)
    ownership_percentage = models.DecimalField(max_digits=7, decimal_places=4)
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    paid_date = models.DateField(default=timezone.localdate)
    ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="investment_profit_payout_record",
    )

    class Meta:
        ordering = ["-amount", "member__member_number"]
        verbose_name = "Profit Distribution Payout"
        verbose_name_plural = "Profit Distribution Payouts"

    def __str__(self) -> str:
        return (
            f"{self.distribution.distribution_code} — {self.recipient_name}: "
            f"Ksh {self.amount:,.2f} ({self.ownership_percentage:.2f}%)"
        )


class InvestmentShareVesting(models.Model):
    """
    Formal constitutional vesting record transferring a deceased member's
    investment project shares to their nominated Next of Kin / Trustee.

    Processed strictly by the Secretary (custodian of confidential Next of Kin records).
    """

    vesting_code = models.CharField(max_length=30, unique=True, db_index=True)
    holding = models.ForeignKey(
        ProjectMemberHolding,
        on_delete=models.PROTECT,
        related_name="vestings",
    )
    project = models.ForeignKey(
        InvestmentProject,
        on_delete=models.PROTECT,
        related_name="share_vestings",
    )
    deceased_member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="investment_share_vestings",
    )
    next_of_kin = models.ForeignKey(
        NextOfKin,
        on_delete=models.PROTECT,
        related_name="investment_share_vestings",
    )
    beneficiary_name = models.CharField(max_length=200)
    beneficiary_relationship = models.CharField(max_length=50)
    beneficiary_id_number = EncryptedTextField(blank=True)
    beneficiary_phone = models.CharField(max_length=30, blank=True)
    is_trustee = models.BooleanField(default=False)
    allocation_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(Decimal("100.00"))],
    )
    vested_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    vested_project_pct = models.DecimalField(
        max_digits=7,
        decimal_places=4,
        default=ZERO,
    )
    vested_date = models.DateField(default=timezone.localdate, db_index=True)
    death_certificate_ref = models.CharField(max_length=100, blank=True)
    vested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="processed_investment_vestings",
        help_text="Secretary who executed the vesting from confidential Next of Kin records.",
    )
    notes = models.TextField(blank=True)
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-vested_date", "-id"]
        verbose_name = "Deceased Investment Share Vesting"
        verbose_name_plural = "Deceased Investment Share Vestings"

    def __str__(self) -> str:
        return (
            f"{self.vesting_code} — {self.deceased_member.full_name} -> "
            f"{self.beneficiary_name} (Ksh {self.vested_amount:,.2f})"
        )
