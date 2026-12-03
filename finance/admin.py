"""Django Admin for Fines, Fine Payments, AGM Arrears Flags, Suspensions & Expulsions."""

from django.contrib import admin

from finance.models import (
    AGMArrearsFlag,
    BankReconciliation,
    BankReconciliationItem,
    DividendAllocation,
    DividendCycle,
    DividendOffsetRecord,
    ExpulsionRecommendation,
    Fine,
    FinePayment,
    GLAccount,
    JournalEntry,
    JournalLine,
    MainBankSignatory,
    MemberSuspension,
    OperatingTransaction,
    PaymentVoucher,
    PaymentVoucherApproval,
    PettyCashTransaction,
)


class FinePaymentInline(admin.TabularInline):
    model = FinePayment
    extra = 0
    can_delete = False
    readonly_fields = (
        "receipt_number",
        "amount",
        "payment_date",
        "payment_method",
        "payment_reference",
        "collected_by",
        "ledger_entry",
    )

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Fine)
class FineAdmin(admin.ModelAdmin):
    list_display = (
        "fine_number",
        "member",
        "fine_type",
        "amount",
        "amount_paid",
        "incident_date",
        "status",
        "raised_by",
    )
    list_filter = ("fine_type", "status", "incident_date")
    search_fields = ("fine_number", "member__member_number", "member__full_name", "meeting_reference")
    readonly_fields = ("fine_number", "amount_paid", "charge_ledger_entry", "paid_at", "created_at")
    inlines = [FinePaymentInline]


@admin.register(FinePayment)
class FinePaymentAdmin(admin.ModelAdmin):
    list_display = (
        "receipt_number",
        "fine",
        "amount",
        "payment_date",
        "payment_method",
        "collected_by",
        "ledger_entry",
    )
    list_filter = ("payment_method", "payment_date")
    search_fields = ("receipt_number", "fine__fine_number", "payment_reference")
    readonly_fields = ("receipt_number", "ledger_entry", "created_at")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AGMArrearsFlag)
class AGMArrearsFlagAdmin(admin.ModelAdmin):
    list_display = (
        "member",
        "loan",
        "months_overdue",
        "arrears_amount",
        "member_shares_snapshot",
        "deducted_amount",
        "status",
        "agm_reference",
    )
    list_filter = ("status", "agm_date")
    search_fields = ("member__member_number", "member__full_name", "loan__loan_number", "agm_reference")


@admin.register(MemberSuspension)
class MemberSuspensionAdmin(admin.ModelAdmin):
    list_display = (
        "member",
        "reason_category",
        "start_date",
        "end_date",
        "require_fines_cleared",
        "status",
        "issued_by",
    )
    list_filter = ("reason_category", "status", "start_date")
    search_fields = ("member__member_number", "member__full_name", "reason_details")


@admin.register(ExpulsionRecommendation)
class ExpulsionRecommendationAdmin(admin.ModelAdmin):
    list_display = (
        "case_number",
        "member",
        "grounds",
        "status",
        "votes_for_expulsion",
        "total_eligible_members",
        "recommendation_date",
    )
    list_filter = ("grounds", "status", "recommendation_date")
    search_fields = ("case_number", "member__member_number", "member__full_name", "meeting_reference")
    readonly_fields = (
        "case_number",
        "vote_recorded_by",
        "vote_recorded_at",
        "enacted_by",
        "enacted_at",
        "gross_shares_snapshot",
        "exit_deduction_pct_snapshot",
        "exit_deduction_amount",
        "outstanding_obligations_snapshot",
        "estimated_net_refund",
    )


class DividendAllocationInline(admin.TabularInline):
    model = DividendAllocation
    extra = 0
    readonly_fields = (
        "member",
        "year_share_contributions",
        "contribution_weight_pct",
        "gross_dividend",
        "agm_over6m_share_deduction",
        "loan_arrears_offset",
        "share_arrears_offset",
        "net_payout_amount",
        "payout_receipt_number",
        "is_paid",
    )


@admin.register(DividendCycle)
class DividendCycleAdmin(admin.ModelAdmin):
    list_display = (
        "cycle_code",
        "financial_year",
        "total_dividend_pool",
        "total_agm_share_deductions",
        "total_loan_arrears_offset",
        "total_share_arrears_offset",
        "total_net_payout",
        "status",
    )
    list_filter = ("status", "financial_year")
    search_fields = ("cycle_code", "agm_meeting_reference", "payout_reference")
    readonly_fields = (
        "cycle_code",
        "approved_by",
        "approved_at",
        "paid_by",
        "paid_at",
        "created_at",
    )
    inlines = [DividendAllocationInline]


@admin.register(DividendOffsetRecord)
class DividendOffsetRecordAdmin(admin.ModelAdmin):
    list_display = ("allocation", "offset_type", "amount", "loan", "contribution_receipt", "created_at")
    list_filter = ("offset_type",)
    search_fields = ("description", "allocation__member__full_name")


@admin.register(GLAccount)
class GLAccountAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "account_type", "normal_balance", "is_bank_account", "is_active")
    list_filter = ("account_type", "is_bank_account", "is_active")
    search_fields = ("code", "name")


class JournalLineInline(admin.TabularInline):
    model = JournalLine
    extra = 0
    readonly_fields = ("account", "debit", "credit", "memo")


@admin.register(JournalEntry)
class JournalEntryAdmin(admin.ModelAdmin):
    list_display = ("entry_number", "entry_date", "source_module", "reference_code", "description", "posted_by")
    list_filter = ("source_module", "entry_date")
    search_fields = ("entry_number", "reference_code", "description")
    readonly_fields = ("entry_number", "source_key", "created_at")
    inlines = [JournalLineInline]


@admin.register(MainBankSignatory)
class MainBankSignatoryAdmin(admin.ModelAdmin):
    list_display = ("seat", "user", "member", "appointed_date", "is_active")
    list_filter = ("seat", "is_active")


class PaymentVoucherApprovalInline(admin.TabularInline):
    model = PaymentVoucherApproval
    extra = 0
    readonly_fields = ("signatory", "decision", "signed_by", "signed_at", "comment")


@admin.register(PaymentVoucher)
class PaymentVoucherAdmin(admin.ModelAdmin):
    list_display = ("voucher_number", "voucher_date", "payee_name", "amount", "status", "executed_by")
    list_filter = ("status", "voucher_date")
    search_fields = ("voucher_number", "payee_name", "payment_reference")
    inlines = [PaymentVoucherApprovalInline]


@admin.register(PettyCashTransaction)
class PettyCashTransactionAdmin(admin.ModelAdmin):
    list_display = ("transaction_code", "transaction_date", "transaction_type", "payee_or_source", "amount", "recorded_by")
    list_filter = ("transaction_type", "transaction_date")


@admin.register(OperatingTransaction)
class OperatingTransactionAdmin(admin.ModelAdmin):
    list_display = ("transaction_code", "transaction_date", "transaction_type", "category_account", "counterparty", "amount")
    list_filter = ("transaction_type", "category_account")


class BankReconciliationItemInline(admin.TabularInline):
    model = BankReconciliationItem
    extra = 0


@admin.register(BankReconciliation)
class BankReconciliationAdmin(admin.ModelAdmin):
    list_display = ("reconciliation_code", "bank_account", "statement_date", "statement_closing_balance", "book_balance", "variance", "status")
    list_filter = ("status", "bank_account")
    inlines = [BankReconciliationItemInline]
