"""Django Admin registration for contributions models."""

from django.contrib import admin

from contributions.models import (
    ContributionReceipt,
    EntryShareAccount,
    EntryShareInstallment,
    MemberLedgerEntry,
    MembershipDefaultFlag,
    MonthlyShareContribution,
    WelfareContribution,
)


class EntryShareInstallmentInline(admin.TabularInline):
    model = EntryShareInstallment
    extra = 0
    readonly_fields = (
        "installment_number",
        "installment_type",
        "due_date",
        "amount_due",
        "amount_paid",
        "paid_date",
        "status",
    )
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(EntryShareAccount)
class EntryShareAccountAdmin(admin.ModelAdmin):
    list_display = (
        "member",
        "membership_type",
        "total_required",
        "required_deposit",
        "amount_paid",
        "due_date",
        "status",
    )
    list_filter = ("membership_type", "status")
    search_fields = ("member__member_number", "member__full_name")
    inlines = [EntryShareInstallmentInline]


@admin.register(MonthlyShareContribution)
class MonthlyShareContributionAdmin(admin.ModelAdmin):
    list_display = (
        "member",
        "year",
        "month",
        "due_date",
        "amount_due",
        "amount_paid",
        "penalty_amount",
        "penalty_paid",
        "status",
        "valid_reason_excuse",
    )
    list_filter = ("year", "month", "status", "valid_reason_excuse")
    search_fields = ("member__member_number", "member__full_name")


@admin.register(WelfareContribution)
class WelfareContributionAdmin(admin.ModelAdmin):
    list_display = (
        "member",
        "year",
        "month",
        "due_date",
        "amount_due",
        "amount_paid",
        "status",
    )
    list_filter = ("year", "month", "status")
    search_fields = ("member__member_number", "member__full_name")


@admin.register(ContributionReceipt)
class ContributionReceiptAdmin(admin.ModelAdmin):
    list_display = (
        "receipt_number",
        "member",
        "receipt_date",
        "payment_method",
        "payment_reference",
        "total_amount",
        "issued_by",
    )
    list_filter = ("payment_method", "receipt_date")
    search_fields = ("receipt_number", "member__member_number", "member__full_name", "payment_reference")
    readonly_fields = ("receipt_number", "total_amount", "issued_by", "created_at")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(MemberLedgerEntry)
class MemberLedgerEntryAdmin(admin.ModelAdmin):
    """Immutable financial ledger in Admin."""

    list_display = (
        "transaction_date",
        "member",
        "entry_type",
        "amount",
        "receipt",
        "recorded_by",
    )
    list_filter = ("entry_type", "transaction_date")
    search_fields = ("member__member_number", "member__full_name", "description", "receipt__receipt_number")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(MembershipDefaultFlag)
class MembershipDefaultFlagAdmin(admin.ModelAdmin):
    list_display = (
        "member",
        "missed_months_count",
        "missed_periods",
        "total_share_arrears",
        "total_penalty_arrears",
        "is_active",
        "flagged_at",
    )
    list_filter = ("is_active",)
    search_fields = ("member__member_number", "member__full_name", "missed_periods")
