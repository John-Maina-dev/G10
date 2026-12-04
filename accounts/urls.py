"""URL configuration for the accounts application."""

from django.urls import path

from accounts import views

app_name = "accounts"

urlpatterns = [
    path("profile/", views.ProfileView.as_view(), name="profile"),
    path("force-password-change/", views.ForcePasswordChangeView.as_view(), name="force_password_change"),
    path("approvals/", views.PendingApprovalsListView.as_view(), name="pending_approvals"),
    path("approval-logs/", views.AccountApprovalLogListView.as_view(), name="approval_log_list"),
    path("approval-logs/export/", views.AccountApprovalLogExportView.as_view(), name="approval_log_export"),
    path("approval-logs/delete/", views.AccountApprovalLogDeleteView.as_view(), name="approval_log_delete"),
    path("users/", views.UserListView.as_view(), name="user_list"),
    path("users/bulk-delete/", views.UserBulkDeleteView.as_view(), name="user_bulk_delete"),
    path("users/add/", views.UserCreateView.as_view(), name="user_create"),
    path("users/<int:pk>/", views.UserDetailView.as_view(), name="user_detail"),
    path("users/<int:pk>/edit/", views.UserUpdateView.as_view(), name="user_update"),
    path("users/<int:pk>/approve/", views.UserApproveView.as_view(), name="user_approve"),
    path("users/<int:pk>/reject/", views.UserRejectView.as_view(), name="user_reject"),
    path("users/<int:pk>/status/", views.UserStatusActionView.as_view(), name="user_status_action"),
    path("users/<int:pk>/delete/", views.UserDeleteView.as_view(), name="user_delete"),
    path(
        "users/<int:pk>/approval-logs/delete/",
        views.UserApprovalLogDeleteView.as_view(),
        name="user_delete_approval_logs",
    ),
    path("users/<int:pk>/archive/", views.UserArchiveView.as_view(), name="user_archive"),
    path("users/<int:pk>/restore/", views.UserRestoreView.as_view(), name="user_restore"),
    path("users/<int:pk>/reset-password/", views.UserAdminPasswordResetView.as_view(), name="user_reset_password"),
    path("users/<int:pk>/send-reset-link/", views.UserSendResetLinkView.as_view(), name="user_send_reset_link"),
    path(
        "users/<int:pk>/invalidate-reset-links/",
        views.UserInvalidateResetLinksView.as_view(),
        name="user_invalidate_reset_links",
    ),
    path("users/<int:pk>/force-password/", views.UserToggleForcePasswordView.as_view(), name="user_toggle_force_password"),
    path(
        "reset-link/<str:token>/",
        views.AdminResetLinkConfirmView.as_view(),
        name="admin_reset_link_confirm",
    ),
]
