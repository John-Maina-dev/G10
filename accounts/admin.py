"""Django Admin configuration for the custom G-10 User model."""

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from accounts.forms import CustomUserChangeForm, CustomUserCreationForm
from accounts.models import AccountApprovalLog, AdminPasswordResetLink, User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    """Custom admin interface using email and phone number instead of username."""

    form = CustomUserChangeForm
    add_form = CustomUserCreationForm

    list_display = (
        "email",
        "phone_number",
        "first_name",
        "last_name",
        "role",
        "account_status",
        "is_active",
        "is_staff",
    )
    list_filter = ("account_status", "role", "is_active", "is_staff", "is_superuser")
    search_fields = ("email", "phone_number", "id_number", "first_name", "last_name")
    ordering = ("email",)

    fieldsets = (
        (None, {"fields": ("email", "phone_number", "id_number", "password")}),
        ("Personal Info", {"fields": ("first_name", "last_name")}),
        (
            "Account Approval & Role",
            {
                "fields": (
                    "role",
                    "account_status",
                    "must_change_password",
                    "approved_by",
                    "approved_at",
                    "rejection_reason",
                    "status_reason",
                    "status_change_ip",
                )
            },
        ),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
        ("Important Dates", {"fields": ("last_login", "date_joined")}),
    )

    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "email",
                    "phone_number",
                    "id_number",
                    "first_name",
                    "last_name",
                    "role",
                    "password1",
                    "password2",
                ),
            },
        ),
    )


@admin.register(AccountApprovalLog)
class AccountApprovalLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "user", "action", "from_status", "to_status", "performed_by", "ip_address")
    list_filter = ("action", "to_status", "created_at")
    search_fields = ("user__email", "performed_by__email", "reason", "ip_address")
    readonly_fields = (
        "user",
        "performed_by",
        "action",
        "from_status",
        "to_status",
        "assigned_role",
        "linked_member_ref",
        "reason",
        "ip_address",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return bool(
            request.user
            and request.user.is_authenticated
            and (request.user.is_superuser or getattr(request.user, "role", None) == "SYSTEM_ADMIN")
        )


@admin.register(AdminPasswordResetLink)
class AdminPasswordResetLinkAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "user",
        "status",
        "expires_at",
        "sent_via_email",
        "sent_via_sms",
        "created_by",
    )
    list_filter = ("status", "sent_via_email", "sent_via_sms", "created_at")
    search_fields = ("user__email", "created_by__email", "created_ip", "used_ip")
    readonly_fields = (
        "user",
        "created_by",
        "token_hash",
        "status",
        "expires_at",
        "sent_via_email",
        "sent_via_sms",
        "opened_at",
        "used_at",
        "invalidated_at",
        "created_ip",
        "used_ip",
        "created_at",
    )

    def has_add_permission(self, request):
        return False
