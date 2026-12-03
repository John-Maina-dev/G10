"""Django Admin configuration for Welfare Committees, Claims, and Refunds."""

from django.contrib import admin

from welfare.models import (
    InterimWelfareCommittee,
    InterimWelfareCommitteeMember,
    WelfareClaim,
    WelfareRefund,
)


class InterimCommitteeMemberInline(admin.TabularInline):
    model = InterimWelfareCommitteeMember
    extra = 1


@admin.register(InterimWelfareCommittee)
class InterimWelfareCommitteeAdmin(admin.ModelAdmin):
    list_display = ("committee_code", "name", "formed_by", "formed_date", "dissolved_date", "is_active")
    list_filter = ("is_active", "formed_date")
    search_fields = ("committee_code", "name", "mandate")
    inlines = [InterimCommitteeMemberInline]


class WelfareRefundInline(admin.TabularInline):
    model = WelfareRefund
    extra = 0
    can_delete = False
    readonly_fields = (
        "receipt_number",
        "payer_member",
        "refund_date",
        "amount",
        "payment_method",
        "payment_reference",
        "received_by",
        "ledger_entry",
    )

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(WelfareClaim)
class WelfareClaimAdmin(admin.ModelAdmin):
    list_display = (
        "claim_number",
        "member",
        "event_type",
        "beneficiary_name",
        "entitled_amount",
        "disbursed_amount",
        "total_refunded",
        "status",
        "event_date",
    )
    list_filter = ("event_type", "status", "event_date")
    search_fields = ("claim_number", "member__member_number", "member__full_name", "beneficiary_name")
    readonly_fields = (
        "claim_number",
        "disbursed_amount",
        "total_refunded",
        "payout_ledger_entry",
        "approved_at",
        "fully_refunded_at",
    )
    inlines = [WelfareRefundInline]


@admin.register(WelfareRefund)
class WelfareRefundAdmin(admin.ModelAdmin):
    list_display = (
        "receipt_number",
        "claim",
        "payer_member",
        "refund_date",
        "amount",
        "payment_method",
        "received_by",
    )
    list_filter = ("payment_method", "refund_date")
    search_fields = ("receipt_number", "claim__claim_number", "payment_reference")
    readonly_fields = ("receipt_number", "ledger_entry", "created_at")

    def has_delete_permission(self, request, obj=None):
        return False
