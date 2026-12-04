"""Django Admin for ConstitutionSetting, SystemSetting, Notification, SMSLog, and AuditLog."""

from django.contrib import admin

from core.models import (
    AuditDeletionRecord,
    AuditLog,
    ConstitutionSetting,
    ConstitutionSettingHistory,
    Notification,
    NotificationTemplate,
    ReminderDispatchLog,
    RoleModulePermission,
    SMSLog,
    SystemSetting,
    SystemSettingChangeLog,
)


class ConstitutionSettingHistoryInline(admin.TabularInline):
    model = ConstitutionSettingHistory
    extra = 0
    can_delete = False
    readonly_fields = (
        "version",
        "change_type",
        "previous_value",
        "new_value",
        "meeting_reference",
        "amendment_date",
        "votes_in_favor",
        "total_eligible_members",
        "approved_by",
        "registrar_approved",
        "recorded_at",
    )

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(ConstitutionSetting)
class ConstitutionSettingAdmin(admin.ModelAdmin):
    """
    Read-only inspection of constitutional rules in Django Admin.

    Direct edits to `raw_value` and `version` are locked so every change
    must go through the 2/3 majority amendment workflow with history tracking.
    """

    list_display = (
        "key",
        "label",
        "category",
        "formatted_value",
        "version",
        "effective_date",
        "last_amended_by",
    )
    list_filter = ("category", "value_type")
    search_fields = ("key", "label", "clause_reference", "description")
    readonly_fields = (
        "key",
        "value_type",
        "raw_value",
        "version",
        "effective_date",
        "last_amended_at",
        "last_amended_by",
        "created_at",
        "updated_at",
    )
    inlines = [ConstitutionSettingHistoryInline]

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ConstitutionSettingHistory)
class ConstitutionSettingHistoryAdmin(admin.ModelAdmin):
    """Strictly immutable audit history of constitutional adoptions and amendments."""

    list_display = (
        "setting",
        "version",
        "change_type",
        "previous_value",
        "new_value",
        "meeting_reference",
        "amendment_date",
        "votes_in_favor",
        "total_eligible_members",
        "approved_by",
        "registrar_approved",
    )
    list_filter = ("change_type", "registrar_approved", "amendment_date")
    search_fields = (
        "setting__key",
        "setting__label",
        "meeting_reference",
        "approver_names",
        "registrar_reference",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("recipient", "category", "title", "is_read", "created_at")
    list_filter = ("category", "is_read", "created_at")
    search_fields = ("recipient__email", "title", "message")
    readonly_fields = ("created_at", "read_at")


@admin.register(SMSLog)
class SMSLogAdmin(admin.ModelAdmin):
    list_display = ("phone_number", "recipient", "category", "provider", "status", "created_at")
    list_filter = ("status", "provider", "category", "created_at")
    search_fields = ("phone_number", "message", "provider_message_id")
    readonly_fields = ("created_at",)


@admin.register(ReminderDispatchLog)
class ReminderDispatchLogAdmin(admin.ModelAdmin):
    list_display = ("reminder_type", "recipient", "target_date", "sent_email", "sent_sms", "dispatched_at")
    list_filter = ("reminder_type", "sent_email", "sent_sms", "target_date")
    search_fields = ("reminder_key", "summary")
    readonly_fields = ("dispatched_at",)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    """Strictly read-only admin interface for the tamper-evident hash-chained AuditLog."""

    list_display = ("sequence_number", "timestamp", "category", "action", "actor_email", "actor_role", "ip_address", "summary")
    list_filter = ("category", "action", "actor_role", "timestamp")
    search_fields = ("actor_email", "action", "summary", "target_model", "target_repr", "entry_hash")
    readonly_fields = (
        "sequence_number", "timestamp", "actor", "actor_email", "actor_role", "ip_address",
        "user_agent", "category", "action", "target_model", "target_pk", "target_repr",
        "summary", "metadata", "previous_hash", "entry_hash",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditDeletionRecord)
class AuditDeletionRecordAdmin(admin.ModelAdmin):
    """Strictly read-only permanent ledger of System Admin audit log deletions."""

    list_display = (
        "deleted_at",
        "deleted_by_email",
        "entries_deleted_count",
        "scope_type",
        "module_filter",
        "target_user_email",
        "ip_address",
        "exported_before_delete",
    )
    list_filter = ("scope_type", "module_filter", "exported_before_delete", "deleted_at")
    search_fields = ("deleted_by_email", "target_user_email", "reason", "deleted_sequence_summary", "ip_address")
    readonly_fields = (
        "deleted_by",
        "deleted_by_email",
        "deleted_at",
        "ip_address",
        "reason",
        "entries_deleted_count",
        "scope_type",
        "date_from",
        "date_to",
        "module_filter",
        "target_user",
        "target_user_email",
        "search_filter",
        "deleted_sequence_summary",
        "exported_before_delete",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SystemSetting)
class SystemSettingAdmin(admin.ModelAdmin):
    list_display = ("group_name", "town_locality", "currency_code", "public_registration_enabled", "maintenance_mode", "updated_at")
    readonly_fields = ("updated_at", "updated_by", "last_backup_at")

    def has_add_permission(self, request):
        return not SystemSetting.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(NotificationTemplate)
class NotificationTemplateAdmin(admin.ModelAdmin):
    list_display = ("event_key", "label", "is_active", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("event_key", "label", "subject_template")


@admin.register(RoleModulePermission)
class RoleModulePermissionAdmin(admin.ModelAdmin):
    list_display = ("role", "module_key", "can_view", "can_add", "can_edit", "can_approve", "can_delete")
    list_filter = ("role", "module_key")


@admin.register(SystemSettingChangeLog)
class SystemSettingChangeLogAdmin(admin.ModelAdmin):
    list_display = ("changed_at", "tab", "field_name", "field_label", "changed_by", "ip_address")
    list_filter = ("tab", "changed_at")
    search_fields = ("field_name", "field_label", "changed_by__email", "note")
    readonly_fields = (
        "tab",
        "field_name",
        "field_label",
        "old_value",
        "new_value",
        "changed_by",
        "ip_address",
        "note",
        "changed_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
