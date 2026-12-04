"""URL routes for the System Admin-only System Settings module (`/settings/`)."""

from django.urls import path

from core import system_settings_views as views

app_name = "system_settings"

urlpatterns = [
    path("", views.SystemSettingsHubView.as_view(), name="hub"),
    path("reset/<str:tab>/", views.SystemSettingsResetTabView.as_view(), name="reset_tab"),
    path("test-email/", views.SystemSettingsTestEmailView.as_view(), name="test_email"),
    path("test-sms/", views.SystemSettingsTestSMSView.as_view(), name="test_sms"),
    path("test-mpesa/", views.SystemSettingsTestMpesaView.as_view(), name="test_mpesa"),
    path("register-c2b/", views.SystemSettingsRegisterC2BView.as_view(), name="register_c2b"),
    path(
        "templates/<int:pk>/",
        views.NotificationTemplateUpdateView.as_view(),
        name="save_template",
    ),
    path("roles/", views.RolePermissionsUpdateView.as_view(), name="save_roles"),
    path("backup/", views.SystemBackupDownloadView.as_view(), name="backup_download"),
    path("export-all/", views.SystemExportAllDataView.as_view(), name="export_all"),
    path(
        "import-template/",
        views.SystemDownloadImportTemplateView.as_view(),
        name="download_import_template",
    ),
    path("import-members/", views.SystemImportMembersView.as_view(), name="import_members"),
    path("clear-cache/", views.SystemClearCacheView.as_view(), name="clear_cache"),
]

