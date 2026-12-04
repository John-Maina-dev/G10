"""Django Admin configuration for Member and confidential NextOfKin models."""

from django.contrib import admin

from accounts.models import UserRole
from members.models import Member, MemberDeletionRecord, NextOfKin


@admin.register(Member)
class MemberAdmin(admin.ModelAdmin):
    list_display = (
        "member_number",
        "full_name",
        "masked_id_display",
        "phone",
        "email",
        "membership_type",
        "status",
        "date_joined",
    )
    list_filter = ("status", "membership_type", "date_joined")
    search_fields = ("member_number", "full_name", "phone", "email")
    readonly_fields = ("created_at", "updated_at", "created_by", "updated_by")
    ordering = ("member_number",)

    @admin.display(description="ID Number (Protected)")
    def masked_id_display(self, obj):
        return obj.masked_id_number

    def has_delete_permission(self, request, obj=None):
        return bool(
            request.user
            and request.user.is_authenticated
            and (request.user.is_superuser or getattr(request.user, "role", None) == UserRole.SYSTEM_ADMIN)
        )


@admin.register(NextOfKin)
class NextOfKinAdmin(admin.ModelAdmin):
    """
    Admin interface for Next of Kin strictly enforcing Secretary confidentiality.

    Only users holding the Secretary role may browse or modify Next of Kin
    records via Django Admin.
    """

    list_display = (
        "member",
        "full_name",
        "relationship",
        "phone",
        "allocation_percentage",
        "is_primary",
        "is_trustee",
    )
    list_filter = ("relationship", "is_primary", "is_trustee")
    search_fields = ("member__member_number", "member__full_name", "full_name", "phone")
    readonly_fields = ("created_at", "updated_at", "recorded_by")

    def _is_secretary(self, request) -> bool:
        return (
            request.user.is_authenticated
            and getattr(request.user, "role", None) == UserRole.SECRETARY
        )

    def has_module_permission(self, request):
        return self._is_secretary(request)

    def has_view_permission(self, request, obj=None):
        return self._is_secretary(request)

    def has_add_permission(self, request):
        return self._is_secretary(request)

    def has_change_permission(self, request, obj=None):
        return self._is_secretary(request)

    def has_delete_permission(self, request, obj=None):
        return self._is_secretary(request)


@admin.register(MemberDeletionRecord)
class MemberDeletionRecordAdmin(admin.ModelAdmin):
    """Permanent, non-deletable record of member deletions, archives, and personal-data purges."""

    list_display = (
        "deleted_at",
        "member_number",
        "option_used",
        "deleted_by_email",
        "total_records_kept",
        "ip_address",
    )
    list_filter = ("option_used", "deleted_at")
    search_fields = ("member_number", "deleted_by_email", "reason")
    readonly_fields = (
        "deleted_by",
        "deleted_by_email",
        "deleted_at",
        "ip_address",
        "reason",
        "member_number",
        "option_used",
        "records_kept_counts",
        "total_records_kept",
        "linked_user_action",
        "statement_exported_pdf",
        "statement_exported_xlsx",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
