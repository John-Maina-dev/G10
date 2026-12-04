"""Root URL configuration for the G-10 Self Help Group Management System."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from accounts.views import (
    G10LoginView,
    G10PasswordResetCompleteView,
    G10PasswordResetConfirmView,
    G10PasswordResetDoneView,
    G10PasswordResetView,
    RegistrationPendingView,
    SelfRegisterView,
)
from g10_system.views import (
    DashboardPlaceholderView,
    GlobalSearchView,
    HealthCheckView,
    ServiceWorkerView,
)

# Customize Django Admin branding for G-10
admin.site.site_header = "G-10 Self Help Group Administration"
admin.site.site_title = "G-10 Admin"
admin.site.index_title = "Group System Administration"

urlpatterns = [
    path("health/", HealthCheckView.as_view(), name="health_check"),
    path("sw.js", ServiceWorkerView.as_view(), name="service_worker"),
    path("search/", GlobalSearchView.as_view(), name="global_search"),
    path("admin/", admin.site.urls),
    path("login/", G10LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("register/", SelfRegisterView.as_view(), name="register"),
    path("register/pending/", RegistrationPendingView.as_view(), name="registration_pending"),
    path("password-reset/", G10PasswordResetView.as_view(), name="password_reset"),
    path("password-reset/done/", G10PasswordResetDoneView.as_view(), name="password_reset_done"),
    path(
        "reset/<uidb64>/<token>/",
        G10PasswordResetConfirmView.as_view(),
        name="password_reset_confirm",
    ),
    path("reset/done/", G10PasswordResetCompleteView.as_view(), name="password_reset_complete"),
    path("settings/", include("core.system_settings_urls")),
    path("migration/", include("data_migration.urls")),
    path("mpesa/", include("mpesa.urls")),
    path("accounts/", include("accounts.urls")),
    path("members/", include("members.urls")),
    path("contributions/", include("contributions.urls")),
    path("loans/", include("loans.urls")),
    path("welfare/", include("welfare.urls")),
    path("investments/", include("investments.urls")),
    path("meetings/", include("meetings.urls")),
    path("fines/", include("finance.urls")),
    path("governance/", include("governance.urls")),
    path("reports/", include("reports.urls")),
    path("constitution/", include("core.urls")),
    path("", DashboardPlaceholderView.as_view(), name="dashboard"),
]

# Serve user-uploaded media files during local development only
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
