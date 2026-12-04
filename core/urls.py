"""URL configuration for the core constitution settings application."""

from django.urls import path

from core import views

app_name = "core"

urlpatterns = [
    path("", views.ConstitutionSettingListView.as_view(), name="constitution_list"),
    path("history/", views.AmendmentLogListView.as_view(), name="amendment_log"),
    path("audit-log/", views.AuditLogListView.as_view(), name="audit_log"),
    path("audit-log/export/", views.AuditLogExportView.as_view(), name="audit_log_export"),
    path("audit-log/delete/", views.AuditLogDeleteView.as_view(), name="audit_log_delete"),
    path("notifications/", views.NotificationListView.as_view(), name="notification_list"),
    path(
        "notifications/dropdown/",
        views.NotificationsDropdownView.as_view(),
        name="notifications_dropdown",
    ),
    path(
        "notifications/mark-all-read/",
        views.NotificationMarkAllReadView.as_view(),
        name="notification_mark_all_read",
    ),
    path(
        "notifications/<int:pk>/read/",
        views.NotificationMarkReadView.as_view(),
        name="notification_mark_read",
    ),
    path(
        "<str:key>/amend/",
        views.ConstitutionSettingAmendView.as_view(),
        name="constitution_amend",
    ),
    path(
        "<str:key>/history/",
        views.ConstitutionSettingHistoryView.as_view(),
        name="constitution_history",
    ),
]

