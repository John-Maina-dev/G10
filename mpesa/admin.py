"""Django Admin registration for M-Pesa Transactions."""

from django.contrib import admin

from mpesa.models import MpesaTransaction


@admin.register(MpesaTransaction)
class MpesaTransactionAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "mpesa_receipt_number",
        "channel",
        "member",
        "purpose",
        "amount",
        "amount_received",
        "status",
        "is_recorded",
        "is_unallocated",
        "is_reconciled",
        "is_sandbox",
    )
    list_filter = (
        "status",
        "channel",
        "purpose",
        "is_recorded",
        "is_unallocated",
        "is_reconciled",
        "amount_mismatch",
        "is_sandbox",
        "created_at",
    )
    search_fields = (
        "mpesa_receipt_number",
        "checkout_request_id",
        "merchant_request_id",
        "phone_number",
        "account_reference",
        "member__full_name",
        "member__member_number",
    )
    readonly_fields = (
        "merchant_request_id",
        "checkout_request_id",
        "mpesa_receipt_number",
        "raw_callback_json",
        "created_at",
        "updated_at",
    )

