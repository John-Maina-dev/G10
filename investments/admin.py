"""Django Admin registrations for the G-10 Investments & Project Accounts module."""

from django.contrib import admin

from accounts.models import UserRole
from investments.models import (
    InvestmentProject,
    InvestmentShareVesting,
    MainToProjectTransfer,
    ProfitDistribution,
    ProfitDistributionPayout,
    ProjectAccountSignatory,
    ProjectBankAccount,
    ProjectCashflow,
    ProjectMemberContribution,
    ProjectMemberHolding,
)


class ProjectAccountSignatoryInline(admin.TabularInline):
    model = ProjectAccountSignatory
    extra = 0
    readonly_fields = ("appointed_date", "appointed_by", "removed_date")


@admin.register(InvestmentProject)
class InvestmentProjectAdmin(admin.ModelAdmin):
    list_display = (
        "project_code",
        "name",
        "category",
        "target_capital",
        "start_threshold",
        "max_member_holding_pct",
        "status",
        "is_scope_locked",
        "commenced_date",
    )
    list_filter = ("status", "category", "is_scope_locked")
    search_fields = ("project_code", "name", "location")
    readonly_fields = ("project_code", "is_scope_locked", "commenced_date", "commenced_by", "created_at", "updated_at")

    def get_readonly_fields(self, request, obj=None):
        base = list(super().get_readonly_fields(request, obj))
        if obj and obj.is_scope_locked:
            base.extend(InvestmentProject.LOCKED_SCOPE_FIELDS)
        return tuple(dict.fromkeys(base))


@admin.register(ProjectBankAccount)
class ProjectBankAccountAdmin(admin.ModelAdmin):
    list_display = (
        "account_number",
        "account_name",
        "project",
        "bank_name",
        "required_signatories_count",
        "is_active",
    )
    list_filter = ("is_active", "bank_name")
    search_fields = ("account_number", "account_name", "project__project_code", "project__name")
    inlines = [ProjectAccountSignatoryInline]


@admin.register(MainToProjectTransfer)
class MainToProjectTransferAdmin(admin.ModelAdmin):
    list_display = (
        "transfer_reference",
        "project_account",
        "transfer_date",
        "amount",
        "status",
        "executed_by",
    )
    list_filter = ("status", "transfer_date")
    search_fields = ("transfer_reference", "bank_reference", "project_account__account_number")
    filter_horizontal = ("authorizing_signatories",)


@admin.register(ProjectMemberHolding)
class ProjectMemberHoldingAdmin(admin.ModelAdmin):
    list_display = (
        "project",
        "member",
        "amount_contributed",
        "is_vested_to_nok",
        "vested_at",
    )
    list_filter = ("is_vested_to_nok", "project")
    search_fields = ("member__full_name", "member__member_number", "project__project_code")


@admin.register(ProjectMemberContribution)
class ProjectMemberContributionAdmin(admin.ModelAdmin):
    list_display = (
        "receipt_number",
        "project",
        "member",
        "contribution_date",
        "amount",
        "payment_method",
        "received_by",
    )
    list_filter = ("payment_method", "contribution_date", "project")
    search_fields = ("receipt_number", "payment_reference", "member__full_name")


@admin.register(ProjectCashflow)
class ProjectCashflowAdmin(admin.ModelAdmin):
    list_display = (
        "entry_code",
        "project",
        "entry_type",
        "category",
        "transaction_date",
        "amount",
        "recorded_by",
    )
    list_filter = ("entry_type", "category", "project")
    search_fields = ("entry_code", "description", "payment_reference")


class ProfitDistributionPayoutInline(admin.TabularInline):
    model = ProfitDistributionPayout
    extra = 0
    readonly_fields = (
        "member",
        "recipient_name",
        "ownership_percentage",
        "amount",
        "paid_date",
    )


@admin.register(ProfitDistribution)
class ProfitDistributionAdmin(admin.ModelAdmin):
    list_display = (
        "distribution_code",
        "project",
        "period_label",
        "distribution_date",
        "total_amount",
        "recorded_by",
    )
    list_filter = ("project", "distribution_date")
    search_fields = ("distribution_code", "period_label")
    inlines = [ProfitDistributionPayoutInline]


@admin.register(InvestmentShareVesting)
class InvestmentShareVestingAdmin(admin.ModelAdmin):
    """Restricted strictly to Secretary — contains encrypted confidential Next of Kin ID data."""

    list_display = (
        "vesting_code",
        "project",
        "deceased_member",
        "beneficiary_name",
        "beneficiary_relationship",
        "allocation_percentage",
        "vested_amount",
        "vested_date",
        "vested_by",
    )
    list_filter = ("project", "is_trustee", "vested_date")
    search_fields = ("vesting_code", "deceased_member__full_name", "beneficiary_name")

    @staticmethod
    def _is_secretary(request) -> bool:
        return bool(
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
