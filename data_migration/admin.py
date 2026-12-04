"""Django Admin registrations for Existing Records & Data Migration models."""

from django.contrib import admin

from data_migration.models import (
    ImportBatch,
    MemberStatementConfirmation,
    MigrationReconciliation,
    ReconciliationAdjustment,
)


@admin.register(ImportBatch)
class ImportBatchAdmin(admin.ModelAdmin):
    list_display = (
        "batch_code",
        "data_type",
        "status",
        "source_filename",
        "rows_created",
        "rows_rejected",
        "uploaded_by",
        "uploaded_at",
    )
    list_filter = ("data_type", "status", "uploaded_at")
    search_fields = ("batch_code", "source_filename", "notes")
    readonly_fields = ("batch_code", "uploaded_at", "created_objects_manifest", "validation_errors_json")


@admin.register(MigrationReconciliation)
class MigrationReconciliationAdmin(admin.ModelAdmin):
    list_display = (
        "reconciliation_code",
        "as_of_date",
        "status",
        "control_total_shares",
        "system_total_shares",
        "finalized_at",
    )
    list_filter = ("status", "as_of_date")
    readonly_fields = ("reconciliation_code", "created_at", "updated_at", "finalized_at")


@admin.register(ReconciliationAdjustment)
class ReconciliationAdjustmentAdmin(admin.ModelAdmin):
    list_display = (
        "reconciliation",
        "category",
        "member",
        "amount",
        "approved_by_treasurer",
        "approved_by_chairperson",
        "created_at",
    )
    list_filter = ("category",)


@admin.register(MemberStatementConfirmation)
class MemberStatementConfirmationAdmin(admin.ModelAdmin):
    list_display = (
        "member",
        "as_of_date",
        "status",
        "snapshot_shares",
        "snapshot_loans_outstanding",
        "responded_at",
    )
    list_filter = ("status", "as_of_date")
    search_fields = ("member__member_number", "member__full_name", "member_comment")

