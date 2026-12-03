"""Django Admin configuration for loans, status history, collateral, votes, schedules, and repayments."""

from django.contrib import admin

from loans.models import (
    LoanApplication,
    LoanApprovalVote,
    LoanCollateral,
    LoanInstallment,
    LoanPenaltyLog,
    LoanRepayment,
    LoanStatusHistory,
)


class LoanStatusHistoryInline(admin.TabularInline):
    model = LoanStatusHistory
    extra = 0
    can_delete = False
    readonly_fields = ("from_status", "to_status", "changed_by", "note", "changed_at")

    def has_add_permission(self, request, obj=None):
        return False


class LoanCollateralInline(admin.TabularInline):
    model = LoanCollateral
    extra = 0
    readonly_fields = ("verified_by", "verified_at", "created_at")


class LoanApprovalVoteInline(admin.TabularInline):
    model = LoanApprovalVote
    extra = 0
    readonly_fields = ("voter", "decision", "comment", "voted_at", "updated_at")


class LoanInstallmentInline(admin.TabularInline):
    model = LoanInstallment
    extra = 0
    can_delete = False
    readonly_fields = (
        "installment_number",
        "due_date",
        "opening_balance",
        "principal_due",
        "interest_due",
        "closing_balance",
        "penalty_accrued",
        "principal_paid",
        "interest_paid",
        "penalty_paid",
        "months_overdue",
        "status",
    )

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(LoanApplication)
class LoanApplicationAdmin(admin.ModelAdmin):
    list_display = (
        "loan_number",
        "member",
        "loan_type",
        "approved_amount",
        "tenure_months",
        "processing_fee_amount",
        "is_top_up",
        "status",
        "application_date",
    )
    list_filter = ("loan_type", "status", "is_top_up", "application_date")
    search_fields = ("loan_number", "member__member_number", "member__full_name", "purpose")
    readonly_fields = (
        "loan_number",
        "backdated_shares_snapshot",
        "unsecured_limit_snapshot",
        "interpretation_snapshot",
        "processing_fee_amount",
        "offset_amount",
        "net_disbursed_amount",
        "submitted_at",
        "voting_opened_at",
        "approved_at",
        "rejected_at",
        "disbursed_date",
        "disbursed_by",
        "disbursement_ledger_entry",
        "processing_fee_ledger_entry",
        "activated_at",
        "defaulted_at",
        "closed_date",
        "created_at",
        "updated_at",
    )
    inlines = [
        LoanStatusHistoryInline,
        LoanCollateralInline,
        LoanApprovalVoteInline,
        LoanInstallmentInline,
    ]


@admin.register(LoanCollateral)
class LoanCollateralAdmin(admin.ModelAdmin):
    list_display = (
        "loan",
        "collateral_type",
        "document_number",
        "owner_name",
        "estimated_value",
        "advocate_name",
        "verification_status",
    )
    list_filter = ("collateral_type", "verification_status")
    search_fields = ("loan__loan_number", "document_number", "owner_name", "advocate_name")


@admin.register(LoanRepayment)
class LoanRepaymentAdmin(admin.ModelAdmin):
    list_display = (
        "receipt_number",
        "loan",
        "payment_date",
        "total_amount",
        "principal_portion",
        "interest_portion",
        "penalty_portion",
        "source",
        "ledger_entry",
        "recorded_by",
    )
    list_filter = ("source", "payment_method", "payment_date")
    search_fields = ("receipt_number", "loan__loan_number", "payment_reference")
    readonly_fields = (
        "receipt_number",
        "principal_portion",
        "interest_portion",
        "penalty_portion",
        "ledger_entry",
        "recorded_by",
        "created_at",
    )

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LoanPenaltyLog)
class LoanPenaltyLogAdmin(admin.ModelAdmin):
    list_display = (
        "loan",
        "installment",
        "penalty_month_index",
        "assessment_date",
        "compounding_base",
        "rate_pct",
        "penalty_amount",
        "resulting_overdue_balance",
    )
    list_filter = ("assessment_date",)
    search_fields = ("loan__loan_number",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
