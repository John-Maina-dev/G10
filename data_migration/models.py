"""
Models for the G-10 Existing Records / Data Migration module:
- `ImportBatch`: tracks every Excel/CSV/grid/CLI import with full object manifest for 100% atomic rollback
- `MigrationReconciliation`: compares Treasurer control totals from paper/Excel books against imported totals
- `ReconciliationAdjustment`: explained variance adjustment requiring dual Treasurer + Chairperson approval
- `MemberStatementConfirmation`: pre-go-live member statement review, Confirm, and Dispute tracking
"""

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils import timezone

from finance.accounting_models import JournalEntry
from members.models import Member

ZERO = Decimal("0.00")


class MigrationDataType(models.TextChoices):
    """All supported Existing Records import types (matching the 13 migration templates + loan repayments)."""

    MEMBERS = "members", "1. Members Registry"
    NEXT_OF_KIN = "next_of_kin", "2. Confidential Next of Kin"
    ENTRY_SHARES = "entry_shares", "3. Entry Shares & Instalments"
    MONTHLY_CONTRIBUTIONS = "monthly_contributions", "4. Monthly Contributions History"
    OPENING_BALANCES = "opening_balances", "5. Opening Balances per Member"
    LOANS = "loans", "6a. Loans (Full History or Opening Balance)"
    LOAN_REPAYMENTS = "loan_repayments", "6b. Loan Repayments History"
    FINES = "fines", "7. Fines & Penalties"
    WELFARE = "welfare", "8. Welfare Claims & Refunds"
    INVESTMENTS = "investments", "9. Investment Projects & Member Contributions"
    MEETINGS = "meetings", "10. Meetings, Attendance & Minutes"
    OFFICE_BEARERS = "office_bearers", "11. Office Bearers & Terms"
    DIVIDENDS = "dividends", "12. Past Years Dividends Paid"
    ACCOUNT_OPENING_BALANCES = "account_opening_balances", "13. Bank, Project & M-Pesa Opening Balances"


class ImportBatchStatus(models.TextChoices):
    DRY_RUN = "DRY_RUN", "Dry Run Preview"
    IMPORTED = "IMPORTED", "Imported"
    FAILED = "FAILED", "Validation Failed"
    ROLLED_BACK = "ROLLED_BACK", "Rolled Back"


class ImportBatch(models.Model):
    """Audit & rollback ledger for every Excel, CSV, Bulk Grid, or CLI data migration import."""

    batch_code = models.CharField(max_length=32, unique=True, db_index=True)
    data_type = models.CharField(
        max_length=35,
        choices=MigrationDataType.choices,
        db_index=True,
    )
    status = models.CharField(
        max_length=20,
        choices=ImportBatchStatus.choices,
        default=ImportBatchStatus.DRY_RUN,
        db_index=True,
    )
    source_filename = models.CharField(max_length=255, blank=True)
    uploaded_file = models.FileField(
        upload_to="data_migration/uploads/",
        blank=True,
        null=True,
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="migration_import_batches",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True, db_index=True)
    total_rows = models.PositiveIntegerField(default=0)
    rows_created = models.PositiveIntegerField(default=0)
    rows_updated = models.PositiveIntegerField(default=0)
    rows_rejected = models.PositiveIntegerField(default=0)
    validation_errors_json = models.JSONField(default=list, blank=True)
    preview_summary_json = models.JSONField(default=dict, blank=True)
    created_objects_manifest = models.JSONField(
        default=dict,
        blank=True,
        help_text="Map of 'app_label.model' -> list of PKs created by this batch for atomic rollback.",
    )
    notes = models.TextField(blank=True)

    # Rollback audit metadata
    rolled_back_at = models.DateTimeField(null=True, blank=True)
    rolled_back_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="rolled_back_migration_batches",
    )
    rollback_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-uploaded_at", "-id"]
        indexes = [
            models.Index(fields=["data_type", "status"]),
            models.Index(fields=["-uploaded_at"]),
        ]
        verbose_name = "Import Batch"
        verbose_name_plural = "Import Batches"

    def get_absolute_url(self) -> str:
        return reverse("data_migration:batch_detail", kwargs={"pk": self.pk})

    @property
    def can_rollback(self) -> bool:
        from core.migration_guard import is_migration_finalized

        return (
            self.status == ImportBatchStatus.IMPORTED
            and not is_migration_finalized()
            and bool(self.created_objects_manifest)
        )

    @property
    def status_badge_class(self) -> str:
        return {
            ImportBatchStatus.DRY_RUN: "info text-dark",
            ImportBatchStatus.IMPORTED: "success",
            ImportBatchStatus.FAILED: "danger",
            ImportBatchStatus.ROLLED_BACK: "secondary",
        }.get(self.status, "secondary")

    @property
    def total_created_objects(self) -> int:
        return sum(len(ids) for ids in (self.created_objects_manifest or {}).values())

    def __str__(self) -> str:
        return f"{self.batch_code} — {self.get_data_type_display()} ({self.get_status_display()})"


class ReconciliationStatus(models.TextChoices):
    MISMATCH = "MISMATCH", "Differences Found (Blocked)"
    READY = "READY", "Balanced & Ready to Finalize"
    FINALIZED = "FINALIZED", "Finalized & Locked"


class MigrationReconciliation(models.Model):
    """
    Control Totals entered by the Treasurer from paper/Excel books compared against
    live imported system totals prior to exiting Data Migration Mode.
    """

    reconciliation_code = models.CharField(max_length=32, unique=True, db_index=True)
    as_of_date = models.DateField(default=timezone.localdate, db_index=True)

    # Control Totals from Group's Paper / Excel Books
    control_total_shares = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    control_welfare_fund = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    control_loans_outstanding = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    control_fines_owed = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    control_main_bank_balance = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    control_project_bank_balance = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    control_mpesa_balance = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)

    # Snapshotted System Totals at evaluation / finalization time
    system_total_shares = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    system_welfare_fund = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    system_loans_outstanding = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    system_fines_owed = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    system_main_bank_balance = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    system_project_bank_balance = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    system_mpesa_balance = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)

    status = models.CharField(
        max_length=20,
        choices=ReconciliationStatus.choices,
        default=ReconciliationStatus.MISMATCH,
        db_index=True,
    )
    notes = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_migration_reconciliations",
    )
    finalized_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="finalized_migration_reconciliations",
    )
    finalized_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Migration Reconciliation"
        verbose_name_plural = "Migration Reconciliations"

    @property
    def status_badge_class(self) -> str:
        return {
            ReconciliationStatus.MISMATCH: "danger",
            ReconciliationStatus.READY: "info text-dark",
            ReconciliationStatus.FINALIZED: "success",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.reconciliation_code} (as at {self.as_of_date}) — {self.get_status_display()}"


class AdjustmentCategory(models.TextChoices):
    SHARES = "SHARES", "Total Member Shares"
    WELFARE = "WELFARE", "Welfare Fund Balance"
    LOANS = "LOANS", "Loans Outstanding"
    FINES = "FINES", "Unpaid Fines Owed"
    MAIN_BANK = "MAIN_BANK", "Main Bank Balance (I&M Kitale)"
    PROJECT_BANK = "PROJECT_BANK", "Project Bank Account Balance"
    MPESA = "MPESA", "M-Pesa Clearing Balance"


class ReconciliationAdjustment(models.Model):
    """
    Explained migration variance adjustment requiring dual approval by BOTH
    the Treasurer AND the Chairperson before neutralizing a reconciliation difference.
    """

    reconciliation = models.ForeignKey(
        MigrationReconciliation,
        on_delete=models.CASCADE,
        related_name="adjustments",
    )
    category = models.CharField(
        max_length=20,
        choices=AdjustmentCategory.choices,
        db_index=True,
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="migration_reconciliation_adjustments",
    )
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        help_text="Signed variance adjustment (positive increases system total to match control total; negative decreases).",
    )
    explanation = models.TextField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_reconciliation_adjustments",
    )
    approved_by_treasurer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="treasurer_approved_migration_adjustments",
    )
    treasurer_approved_at = models.DateTimeField(null=True, blank=True)
    approved_by_chairperson = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="chairperson_approved_migration_adjustments",
    )
    chairperson_approved_at = models.DateTimeField(null=True, blank=True)
    journal_entry = models.ForeignKey(
        JournalEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="migration_adjustments",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Reconciliation Adjustment"
        verbose_name_plural = "Reconciliation Adjustments"

    @property
    def is_fully_approved(self) -> bool:
        return bool(self.approved_by_treasurer_id and self.approved_by_chairperson_id)

    def __str__(self) -> str:
        state = "Approved" if self.is_fully_approved else "Pending Dual Approval"
        return f"{self.get_category_display()}: Ksh {self.amount:,.2f} ({state})"


class StatementConfirmationStatus(models.TextChoices):
    PENDING = "PENDING", "Pending Member Review"
    CONFIRMED = "CONFIRMED", "Confirmed by Member"
    DISPUTED = "DISPUTED", "Disputed (Awaiting Treasurer)"
    RESOLVED = "RESOLVED", "Dispute Resolved by Treasurer"


class MemberStatementConfirmation(models.Model):
    """Pre-go-live member statement confirmation & dispute tracking to the Treasurer."""

    member = models.OneToOneField(
        Member,
        on_delete=models.CASCADE,
        related_name="migration_statement_confirmation",
    )
    reconciliation = models.ForeignKey(
        MigrationReconciliation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="member_confirmations",
    )
    as_of_date = models.DateField(default=timezone.localdate)
    snapshot_shares = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    snapshot_backdated_shares = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    snapshot_welfare = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    snapshot_loans_outstanding = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    snapshot_fines_owed = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)

    status = models.CharField(
        max_length=20,
        choices=StatementConfirmationStatus.choices,
        default=StatementConfirmationStatus.PENDING,
        db_index=True,
    )
    member_comment = models.TextField(blank=True)
    responded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="member_statement_responses",
    )
    responded_at = models.DateTimeField(null=True, blank=True)

    treasurer_resolution_note = models.TextField(blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resolved_member_statement_disputes",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["member__member_number"]
        verbose_name = "Member Statement Confirmation"
        verbose_name_plural = "Member Statement Confirmations"

    @property
    def status_badge_class(self) -> str:
        return {
            StatementConfirmationStatus.PENDING: "secondary",
            StatementConfirmationStatus.CONFIRMED: "success",
            StatementConfirmationStatus.DISPUTED: "danger",
            StatementConfirmationStatus.RESOLVED: "info text-dark",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.member.member_number} — {self.get_status_display()}"

