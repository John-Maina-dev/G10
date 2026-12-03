"""URL configuration for the accounts application."""

from django.urls import path

from accounts import views

app_name = "accounts"

urlpatterns = [
    path("profile/", views.ProfileView.as_view(), name="profile"),
    path("force-password-change/", views.ForcePasswordChangeView.as_view(), name="force_password_change"),
    path("approvals/", views.PendingApprovalsListView.as_view(), name="pending_approvals"),
    path("users/", views.UserListView.as_view(), name="user_list"),
    path("users/add/", views.UserCreateView.as_view(), name="user_create"),
    path("users/<int:pk>/", views.UserDetailView.as_view(), name="user_detail"),
    path("users/<int:pk>/edit/", views.UserUpdateView.as_view(), name="user_update"),
    path("users/<int:pk>/approve/", views.UserApproveView.as_view(), name="user_approve"),
    path("users/<int:pk>/reject/", views.UserRejectView.as_view(), name="user_reject"),
    path("users/<int:pk>/status/", views.UserStatusActionView.as_view(), name="user_status_action"),
    path("users/<int:pk>/reset-password/", views.UserAdminPasswordResetView.as_view(), name="user_reset_password"),
    path("users/<int:pk>/force-password/", views.UserToggleForcePasswordView.as_view(), name="user_toggle_force_password"),
]
