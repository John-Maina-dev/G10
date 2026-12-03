"""Views for General Ledger, Chart of Accounts, 3-of-4 Signatory Vouchers, Petty Cash, Recon & Annual Report."""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, FormView, TemplateView

from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    can_enact_governance_votes,
    can_record_money,
    has_role_permission,
)
from finance.accounting import (
    add_bank_reconciliation_item,
    appoint_main_bank_signatory,
    create_bank_reconciliation,
    create_payment_voucher,
    execute_payment_voucher,
    get_account_balance,
    get_annual_financial_report,
    get_petty_cash_balance,
    get_trial_balance,
    record_operating_transaction,
    record_petty_cash_transaction,
    remove_main_bank_signatory,
    seed_chart_of_accounts,
    sign_payment_voucher,
)
from finance.accounting_forms import (
    AppointMainSignatoryForm,
    BankReconciliationCreateForm,
    BankReconciliationItemForm,
    CreatePaymentVoucherForm,
    ExecutePaymentVoucherForm,
    OperatingTransactionForm,
    PettyCashForm,
    SignPaymentVoucherForm,
)
from finance.accounting_models import (
    BankReconciliation,
    GLAccount,
    GLAccountCode,
    JournalEntry,
    MainBankSignatory,
    OperatingTransaction,
    PaymentVoucher,
    PaymentVoucherStatus,
    PettyCashTransaction,
)


def _is_active_main_signatory(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    return MainBankSignatory.objects.filter(user=user, is_active=True).exists()


# =============================================================================
# 1. Banking & General Ledger Hub + Chart of Accounts / Trial Balance
# =============================================================================


class BankingAndGLDashboardView(RolePermissionRequiredMixin, TemplateView):
    """Main Banking, General Ledger, Signatory Mandate & Financial Controls dashboard."""

    template_name = "finance/banking_dashboard.html"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        seed_chart_of_accounts()
        accounts = list(GLAccount.objects.filter(is_active=True).order_by("code"))
        account_rows = [
            {"account": acct, "balance": get_account_balance(acct)}
            for acct in accounts
        ]

        context["page_title"] = "Banking & General Ledger"
        context["active_nav"] = "banking"
        context["main_bank_balance"] = get_account_balance(GLAccountCode.MAIN_BANK)
        context["project_bank_balance"] = get_account_balance(GLAccountCode.PROJECT_BANK)
        context["petty_cash_balance"] = get_petty_cash_balance()
        context["loans_receivable_balance"] = get_account_balance(GLAccountCode.LOANS_RECEIVABLE)
        context["trial_balance"] = get_trial_balance()
        context["account_rows"] = account_rows
        context["recent_journals"] = JournalEntry.objects.prefetch_related("lines__account")[:25]
        context["signatories"] = MainBankSignatory.objects.select_related("user", "member").all()
        context["signatory_form"] = AppointMainSignatoryForm()
        context["pending_vouchers"] = PaymentVoucher.objects.filter(
            status__in=[PaymentVoucherStatus.PENDING_APPROVAL, PaymentVoucherStatus.APPROVED]
        ).prefetch_related("approvals__signatory")[:15]
        context["can_enact_governance"] = can_enact_governance_votes(self.request.user)
        context["can_record_money"] = can_record_money(self.request.user)
        return context


class AppointMainSignatoryView(RolePermissionRequiredMixin, View):
    """Chairperson / Secretary POST action to appoint one of the 4 Main Bank signatories."""

    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request):
        form = AppointMainSignatoryForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please select a valid seat and user.")
            return redirect("finance:banking_dashboard")
        cd = form.cleaned_data
        try:
            sig = appoint_main_bank_signatory(
                seat=cd["seat"],
                user=cd["user"],
                member=cd.get("member"),
                bank_mandate_reference=cd.get("bank_mandate_reference", ""),
                appointed_by=request.user,
            )
            messages.success(
                request,
                f"Appointed {sig.display_name} to the {sig.get_seat_display()} signatory seat.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("finance:banking_dashboard")


class RemoveMainSignatoryView(RolePermissionRequiredMixin, View):
    """Chairperson / Secretary POST action to deactivate a Main Bank signatory."""

    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        sig = get_object_or_404(MainBankSignatory, pk=pk)
        try:
            remove_main_bank_signatory(signatory=sig, removed_by=request.user)
            messages.info(request, f"Deactivated signatory {sig.display_name}.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("finance:banking_dashboard")


# =============================================================================
# 2. 3-of-4 Signatory Payment Vouchers
# =============================================================================


class PaymentVoucherListView(LoginRequiredMixin, TemplateView):
    """List of Payment Vouchers (accessible to officers, Auditors & appointed 4th member signatory)."""

    template_name = "finance/voucher_list.html"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not (
            has_role_permission(request.user, PermissionCode.VIEW_ALL_STATEMENTS)
            or _is_active_main_signatory(request.user)
        ):
            raise PermissionDenied("Only bank signatories, officers, and auditors may access payment vouchers.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Payment Vouchers (3-of-4 Signatories)"
        context["active_nav"] = "banking"
        context["vouchers"] = PaymentVoucher.objects.select_related(
            "bank_account", "debit_account", "initiated_by", "executed_by"
        ).prefetch_related("approvals__signatory")[:50]
        context["can_create_voucher"] = (
            can_record_money(self.request.user)
            or can_enact_governance_votes(self.request.user)
            or _is_active_main_signatory(self.request.user)
        )
        return context


class PaymentVoucherCreateView(LoginRequiredMixin, FormView):
    """Raise a new bank Payment Voucher requiring 3 signatory approvals."""

    template_name = "finance/voucher_form.html"
    form_class = CreatePaymentVoucherForm

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not (
            can_record_money(request.user)
            or can_enact_governance_votes(request.user)
            or _is_active_main_signatory(request.user)
        ):
            raise PermissionDenied("Only officers or active bank signatories may raise payment vouchers.")
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            voucher = create_payment_voucher(
                payee_name=cd["payee_name"],
                amount=cd["amount"],
                bank_account=cd["bank_account"],
                debit_account=cd["debit_account"],
                voucher_date=cd["voucher_date"],
                payment_method=cd["payment_method"],
                payment_reference=cd.get("payment_reference", ""),
                supporting_document=cd.get("supporting_document"),
                description=cd["description"],
                initiated_by=self.request.user,
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Payment Voucher {voucher.voucher_number} raised for Ksh {voucher.amount:,.2f} "
            f"(requires {voucher.required_approvals} active signatory approvals).",
        )
        return redirect(voucher.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Raise Payment Voucher"
        context["active_nav"] = "banking"
        return context


class PaymentVoucherDetailView(LoginRequiredMixin, DetailView):
    """Payment Voucher dossier showing 3-of-4 signatory approvals, signing panel, and Treasurer execution."""

    model = PaymentVoucher
    template_name = "finance/voucher_detail.html"
    context_object_name = "voucher"

    def get_queryset(self):
        return PaymentVoucher.objects.select_related(
            "bank_account", "debit_account", "initiated_by", "executed_by", "journal_entry"
        ).prefetch_related("approvals__signatory__user")

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not (
            has_role_permission(request.user, PermissionCode.VIEW_ALL_STATEMENTS)
            or _is_active_main_signatory(request.user)
        ):
            raise PermissionDenied("Only bank signatories, officers, and auditors may inspect payment vouchers.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        voucher = self.object
        user_sig = MainBankSignatory.objects.filter(user=self.request.user, is_active=True).first()
        already_signed = (
            voucher.approvals.filter(signatory=user_sig).exists() if user_sig else False
        )
        context["page_title"] = f"Payment Voucher — {voucher.voucher_number}"
        context["active_nav"] = "banking"
        context["user_signatory"] = user_sig
        context["can_sign_now"] = (
            user_sig is not None
            and not already_signed
            and voucher.status == PaymentVoucherStatus.PENDING_APPROVAL
        )
        context["can_record_money"] = can_record_money(self.request.user)
        context["sign_form"] = SignPaymentVoucherForm()
        context["execute_form"] = ExecutePaymentVoucherForm()
        return context


class PaymentVoucherSignView(LoginRequiredMixin, View):
    """Active Main Bank Signatory POST action to approve or reject a Payment Voucher."""

    def post(self, request, pk):
        if not _is_active_main_signatory(request.user):
            raise PermissionDenied("Only appointed active Main Bank Signatories may sign payment vouchers.")
        voucher = get_object_or_404(PaymentVoucher, pk=pk)
        form = SignPaymentVoucherForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Invalid signatory submission.")
            return redirect(voucher.get_absolute_url())
        try:
            sign_payment_voucher(
                voucher=voucher,
                signer=request.user,
                decision=form.cleaned_data["decision"],
                comment=form.cleaned_data.get("comment", ""),
            )
            messages.success(
                request,
                f"Recorded signatory decision on {voucher.voucher_number} "
                f"({voucher.approvals_count}/{voucher.required_approvals} approvals).",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(voucher.get_absolute_url())


class PaymentVoucherExecuteView(RolePermissionRequiredMixin, View):
    """STRICTLY Treasurer-only POST action to execute a 3-signatory-approved voucher & post to GL."""

    required_permission = PermissionCode.RECORD_MONEY

    def post(self, request, pk):
        voucher = get_object_or_404(PaymentVoucher, pk=pk)
        form = ExecutePaymentVoucherForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please check the execution date.")
            return redirect(voucher.get_absolute_url())
        try:
            execute_payment_voucher(
                voucher=voucher,
                executed_by=request.user,
                executed_date=form.cleaned_data["executed_date"],
                payment_reference=form.cleaned_data.get("payment_reference", ""),
            )
            messages.success(
                request,
                f"Payment Voucher {voucher.voucher_number} executed and posted to General Ledger "
                f"({voucher.journal_entry.entry_number}).",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(voucher.get_absolute_url())


# =============================================================================
# 3. Petty Cash, Operating Income & Expenses, and Bank Reconciliation
# =============================================================================


class PettyCashView(RolePermissionRequiredMixin, TemplateView):
    """Petty Cash Imprest register + Treasurer replenishment/disbursement form."""

    template_name = "finance/petty_cash.html"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Petty Cash Imprest"
        context["active_nav"] = "banking"
        context["petty_cash_balance"] = get_petty_cash_balance()
        context["transactions"] = PettyCashTransaction.objects.select_related(
            "expense_account", "recorded_by", "journal_entry"
        )[:50]
        context["form"] = PettyCashForm()
        context["can_record_money"] = can_record_money(self.request.user)
        return context

    def post(self, request, *args, **kwargs):
        if not can_record_money(request.user):
            raise PermissionDenied("Only the Treasurer is permitted to record petty cash transactions.")
        form = PettyCashForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please correct the petty cash form fields.")
            return redirect("finance:petty_cash")
        cd = form.cleaned_data
        try:
            tx = record_petty_cash_transaction(
                transaction_type=cd["transaction_type"],
                transaction_date=cd["transaction_date"],
                amount=cd["amount"],
                payee_or_source=cd["payee_or_source"],
                expense_account=cd.get("expense_account"),
                voucher_reference=cd.get("voucher_reference", ""),
                description=cd["description"],
                recorded_by=request.user,
            )
            messages.success(
                request,
                f"Recorded petty cash {tx.transaction_code} (GL {tx.journal_entry.entry_number}).",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("finance:petty_cash")


class OperatingTransactionsView(RolePermissionRequiredMixin, TemplateView):
    """General Operating Income & Expenses register + Treasurer entry form."""

    template_name = "finance/operating_transactions.html"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Operating Income & Expenses"
        context["active_nav"] = "banking"
        context["transactions"] = OperatingTransaction.objects.select_related(
            "bank_account", "category_account", "recorded_by", "journal_entry"
        )[:50]
        context["form"] = OperatingTransactionForm()
        context["can_record_money"] = can_record_money(self.request.user)
        return context

    def post(self, request, *args, **kwargs):
        if not can_record_money(request.user):
            raise PermissionDenied("Only the Treasurer is permitted to record operating income or expenses.")
        form = OperatingTransactionForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please correct the operating transaction fields.")
            return redirect("finance:operating_list")
        cd = form.cleaned_data
        try:
            op = record_operating_transaction(
                transaction_type=cd["transaction_type"],
                transaction_date=cd["transaction_date"],
                amount=cd["amount"],
                bank_account=cd["bank_account"],
                category_account=cd["category_account"],
                counterparty=cd["counterparty"],
                payment_method=cd["payment_method"],
                payment_reference=cd.get("payment_reference", ""),
                description=cd["description"],
                recorded_by=request.user,
            )
            messages.success(
                request,
                f"Recorded {op.transaction_code} (Ksh {op.amount:,.2f} -> GL {op.journal_entry.entry_number}).",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("finance:operating_list")


class BankReconciliationListView(RolePermissionRequiredMixin, TemplateView):
    """Bank Reconciliations register + Treasurer new statement reconciliation form."""

    template_name = "finance/reconciliation_list.html"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Bank Reconciliation"
        context["active_nav"] = "banking"
        context["reconciliations"] = BankReconciliation.objects.select_related(
            "bank_account", "reconciled_by"
        )[:30]
        context["form"] = BankReconciliationCreateForm()
        context["can_record_money"] = can_record_money(self.request.user)
        return context

    def post(self, request, *args, **kwargs):
        if not can_record_money(request.user):
            raise PermissionDenied("Only the Treasurer is permitted to perform bank reconciliations.")
        form = BankReconciliationCreateForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please check the bank statement fields.")
            return redirect("finance:reconciliation_list")
        cd = form.cleaned_data
        try:
            recon = create_bank_reconciliation(
                bank_account=cd["bank_account"],
                statement_date=cd["statement_date"],
                statement_reference=cd.get("statement_reference", ""),
                statement_closing_balance=cd["statement_closing_balance"],
                notes=cd.get("notes", ""),
                reconciled_by=request.user,
            )
            messages.success(request, f"Created bank reconciliation {recon.reconciliation_code}.")
            return redirect(recon.get_absolute_url())
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("finance:reconciliation_list")


class BankReconciliationDetailView(RolePermissionRequiredMixin, DetailView):
    """Detailed bank reconciliation workspace allowing Treasurer to add timing/bank adjustment items."""

    model = BankReconciliation
    template_name = "finance/reconciliation_detail.html"
    context_object_name = "recon"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get_queryset(self):
        return BankReconciliation.objects.select_related("bank_account", "reconciled_by").prefetch_related(
            "items__posted_journal_entry"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Bank Reconciliation — {self.object.reconciliation_code}"
        context["active_nav"] = "banking"
        context["item_form"] = BankReconciliationItemForm(
            initial={"item_date": self.object.statement_date}
        )
        context["can_record_money"] = can_record_money(self.request.user)
        return context


class BankReconciliationAddItemView(RolePermissionRequiredMixin, View):
    """Treasurer-only POST action to add a reconciling item (or post bank charges/interest to GL)."""

    required_permission = PermissionCode.RECORD_MONEY

    def post(self, request, pk):
        recon = get_object_or_404(BankReconciliation, pk=pk)
        form = BankReconciliationItemForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please check the reconciling item fields.")
            return redirect(recon.get_absolute_url())
        cd = form.cleaned_data
        try:
            add_bank_reconciliation_item(
                reconciliation=recon,
                item_type=cd["item_type"],
                item_date=cd["item_date"],
                amount=cd["amount"],
                description=cd["description"],
                recorded_by=request.user,
            )
            messages.success(
                request,
                f"Updated {recon.reconciliation_code} — Current variance: Ksh {recon.variance:,.2f}.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(recon.get_absolute_url())


# =============================================================================
# 4. Printable Annual Financial Report (Income Statement + Balance Sheet + Trial Balance)
# =============================================================================


class AnnualFinancialReportView(RolePermissionRequiredMixin, TemplateView):
    """Printable AGM Annual Financial Report: Income Statement, Balance Sheet & Trial Balance."""

    template_name = "finance/annual_report.html"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = timezone.localdate()
        raw_year = self.request.GET.get("year", "").strip()
        year = int(raw_year) if raw_year.isdigit() and 2019 <= int(raw_year) <= 2100 else today.year

        context["page_title"] = f"Annual Financial Report — FY {year}"
        context["active_nav"] = "banking"
        context["selected_year"] = year
        context["report"] = get_annual_financial_report(year)
        return context

