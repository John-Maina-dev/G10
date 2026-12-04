"""URL configuration for the Existing Records / Data Migration module."""

from django.urls import path

from data_migration import views

app_name = "data_migration"

urlpatterns = [
    path("", views.MigrationHubView.as_view(), name="hub"),
    path("wizard/", views.ImportWizardView.as_view(), name="wizard"),
    path("templates/<str:data_type>/", views.DownloadTemplateView.as_view(), name="download_template"),
    path("batches/<int:pk>/", views.ImportBatchDetailView.as_view(), name="batch_detail"),
    path("batches/<int:pk>/errors.xlsx", views.DownloadBatchErrorReportView.as_view(), name="batch_error_report"),
    path("batches/<int:pk>/rollback/", views.ImportBatchRollbackView.as_view(), name="batch_rollback"),
    path("bulk-entry/", views.BulkEntryGridView.as_view(), name="bulk_entry"),
    path("reconciliation/", views.ReconciliationView.as_view(), name="reconciliation"),
    path("reconciliation/adjustment/", views.ReconciliationAdjustmentCreateView.as_view(), name="adjustment_create"),
    path(
        "reconciliation/adjustment/<int:pk>/approve/",
        views.ReconciliationAdjustmentApproveView.as_view(),
        name="adjustment_approve",
    ),
    path("reconciliation/finalize/", views.FinalizeMigrationView.as_view(), name="finalize"),
    path("reconciliation/export/", views.ReconciliationExportView.as_view(), name="reconciliation_export"),
    path("statements/", views.MemberStatementConfirmationsListView.as_view(), name="member_statements"),
    path(
        "statements/<int:member_pk>/",
        views.MemberStatementPreviewView.as_view(),
        name="member_statement_preview",
    ),
    path(
        "statements/<int:member_pk>/respond/",
        views.MemberStatementRespondView.as_view(),
        name="member_statement_respond",
    ),
    path(
        "statements/<int:pk>/resolve/",
        views.ResolveStatementDisputeView.as_view(),
        name="resolve_dispute",
    ),
    path("guide/", views.MigrationGuideView.as_view(), name="guide"),
]

