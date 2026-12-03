"""Views for G-10 Investments, Separate Project Accounts, Signatories, Profits & Next-of-Kin Vesting."""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import DetailView, FormView, TemplateView

from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    can_manage_investments,
    can_record_money,
    can_vest_investment_shares,
)
from investments.forms import (
    AppointSignatoryForm,
    CommenceProjectForm,
    InvestmentProjectCreateForm,
    InvestmentProjectUpdateForm,
    MainToProjectTransferForm,
    ProfitDistributionForm,
    ProjectCashflowForm,
    ProjectContributionForm,
    VestDeceasedSharesForm,
)
from investments.models import (
    InvestmentCategory,
    InvestmentProject,
    InvestmentProjectStatus,
    ProjectAccountSignatory,
    ProjectMemberHolding,
)
from investments.services import (
    appoint_project_signatory,
    commence_investment_project,
    complete_investment_project,
    create_investment_project,
    distribute_project_profit,
    execute_main_to_project_transfer,
    get_group_investments_summary,
    record_project_cashflow,
    record_project_member_contribution,
    remove_project_signatory,
    update_investment_project,
    vest_deceased_member_project_shares,
)
from members.models import NextOfKin


class InvestmentDashboardView(LoginRequiredMixin, TemplateView):
    """Investments portfolio overview: KPIs, constitutional caps & projects register."""

    template_name = "investments/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        projects_qs = InvestmentProject.objects.select_related("project_account", "created_by")

        status_filter = self.request.GET.get("status", "").strip()
        category_filter = self.request.GET.get("category", "").strip()
        if status_filter in InvestmentProjectStatus.values:
            projects_qs = projects_qs.filter(status=status_filter)
        if category_filter in InvestmentCategory.values:
            projects_qs = projects_qs.filter(category=category_filter)

        context["page_title"] = "Investments & Projects"
        context["active_nav"] = "investments"
        context["summary"] = get_group_investments_summary()
        context["projects"] = list(projects_qs)
        context["status_choices"] = InvestmentProjectStatus.choices
        context["category_choices"] = InvestmentCategory.choices
        context["current_status"] = status_filter
        context["current_category"] = category_filter
        context["can_manage_investments"] = can_manage_investments(self.request.user)
        context["can_record_money"] = can_record_money(self.request.user)
        return context


class ProjectCreateView(RolePermissionRequiredMixin, FormView):
    """Create a new investment project and its dedicated separate project bank account."""

    template_name = "investments/project_form.html"
    form_class = InvestmentProjectCreateForm
    required_permission = PermissionCode.MANAGE_INVESTMENTS

    def form_valid(self, form):
        cd = form.cleaned_data
        initial_sigs = [
            (m, "Appointed Project Signatory")
            for m in (cd.get("initial_signatories") or [])
        ]
        try:
            project = create_investment_project(
                name=cd["name"],
                category=cd["category"],
                location=cd.get("location", ""),
                scope_summary=cd["scope_summary"],
                target_capital=cd["target_capital"],
                bank_name=cd["bank_name"],
                branch=cd.get("branch", "Kitale"),
                account_name=cd.get("account_name", ""),
                account_number=cd["account_number"],
                required_signatories_count=cd["required_signatories_count"],
                opened_date=cd["opened_date"],
                initial_signatories=initial_sigs,
                created_by=self.request.user,
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Investment project {project.project_code} ('{project.name}') created with "
            f"separate account {project.project_account.account_number}.",
        )
        return redirect(project.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "New Investment Project"
        context["active_nav"] = "investments"
        context["is_create"] = True
        return context


class ProjectUpdateView(RolePermissionRequiredMixin, FormView):
    """Edit pre-commencement project scope (strictly blocked once no-deviation lock is active)."""

    template_name = "investments/project_edit_form.html"
    form_class = InvestmentProjectUpdateForm
    required_permission = PermissionCode.MANAGE_INVESTMENTS

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not self.has_permission():
            raise PermissionDenied(
                "Only the Chairperson, Treasurer, or Secretary may edit investment projects."
            )
        self.project = get_object_or_404(InvestmentProject, pk=kwargs["pk"])
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self):
        return {
            "name": self.project.name,
            "category": self.project.category,
            "location": self.project.location,
            "target_capital": self.project.target_capital,
            "scope_summary": self.project.scope_summary,
        }

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            update_investment_project(
                project=self.project,
                updated_by=self.request.user,
                name=cd["name"],
                category=cd["category"],
                location=cd.get("location", ""),
                target_capital=cd["target_capital"],
                scope_summary=cd["scope_summary"],
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(self.request, f"Updated project {self.project.project_code}.")
        return redirect(self.project.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["project"] = self.project
        context["page_title"] = f"Edit Project — {self.project.project_code}"
        context["active_nav"] = "investments"
        return context


class ProjectDetailView(LoginRequiredMixin, DetailView):
    """Comprehensive investment project workspace: account, signatories, holdings, cashflows, profits & vestings."""

    model = InvestmentProject
    template_name = "investments/project_detail.html"
    context_object_name = "project"

    def get_queryset(self):
        return InvestmentProject.objects.select_related(
            "project_account", "created_by", "commenced_by"
        ).prefetch_related(
            "project_account__signatories__member",
            "project_account__transfers__authorizing_signatories__member",
            "project_account__transfers__executed_by",
            "holdings__member",
            "holdings__vestings",
            "member_contributions__member",
            "member_contributions__received_by",
            "cashflows__recorded_by",
            "profit_distributions__payouts__member",
            "profit_distributions__recorded_by",
            "share_vestings__deceased_member",
            "share_vestings__vested_by",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        project = self.object
        user = self.request.user
        context["page_title"] = f"{project.project_code} — {project.name}"
        context["active_nav"] = "investments"
        context["can_manage_investments"] = can_manage_investments(user)
        context["can_record_money"] = can_record_money(user)
        context["can_vest_investment_shares"] = can_vest_investment_shares(user)
        context["appoint_signatory_form"] = AppointSignatoryForm()
        context["commence_form"] = CommenceProjectForm()
        return context


class AppointSignatoryView(RolePermissionRequiredMixin, View):
    """POST action to appoint an active member as signatory to a project account."""

    required_permission = PermissionCode.MANAGE_INVESTMENTS

    def post(self, request, pk):
        project = get_object_or_404(
            InvestmentProject.objects.select_related("project_account"), pk=pk
        )
        form = AppointSignatoryForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please select an active member and role title.")
            return redirect(project.get_absolute_url())
        try:
            sig = appoint_project_signatory(
                project_account=project.project_account,
                member=form.cleaned_data["member"],
                role_title=form.cleaned_data["role_title"],
                appointed_by=request.user,
            )
            messages.success(
                request,
                f"Appointed {sig.member.full_name} ({sig.role_title}) as project signatory.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(project.get_absolute_url())


class RemoveSignatoryView(RolePermissionRequiredMixin, View):
    """POST action to deactivate an appointed project bank signatory."""

    required_permission = PermissionCode.MANAGE_INVESTMENTS

    def post(self, request, pk):
        signatory = get_object_or_404(
            ProjectAccountSignatory.objects.select_related("project_account__project", "member"),
            pk=pk,
        )
        project = signatory.project_account.project
        try:
            remove_project_signatory(signatory=signatory, removed_by=request.user)
            messages.success(
                request,
                f"Removed {signatory.member.full_name} from active project account signatories.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(project.get_absolute_url())


class RecordProjectContributionView(RolePermissionRequiredMixin, FormView):
    """Treasurer-only form to record a member's contribution toward an investment project."""

    template_name = "investments/contribution_form.html"
    form_class = ProjectContributionForm
    required_permission = PermissionCode.RECORD_MONEY

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not self.has_permission():
            raise PermissionDenied(
                "Only the Treasurer is permitted to record member investment contributions."
            )
        self.project = get_object_or_404(InvestmentProject, pk=kwargs["pk"])
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["project"] = self.project
        return kwargs

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            contrib = record_project_member_contribution(
                project=self.project,
                member=cd["member"],
                amount=cd["amount"],
                received_by=self.request.user,
                contribution_date=cd["contribution_date"],
                payment_method=cd["payment_method"],
                payment_reference=cd["payment_reference"],
                notes=cd["notes"],
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Recorded investment contribution {contrib.receipt_number} of "
            f"Ksh {contrib.amount:,.2f} for {contrib.member.full_name}.",
        )
        return redirect(self.project.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["project"] = self.project
        context["page_title"] = f"Record Contribution — {self.project.project_code}"
        context["active_nav"] = "investments"
        return context


class MainToProjectTransferView(RolePermissionRequiredMixin, FormView):
    """Treasurer-only form to transfer funds from Main Account to separate Project Bank Account."""

    template_name = "investments/transfer_form.html"
    form_class = MainToProjectTransferForm
    required_permission = PermissionCode.RECORD_MONEY

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not self.has_permission():
            raise PermissionDenied(
                "Only the Treasurer is permitted to execute main-to-project transfers."
            )
        self.project = get_object_or_404(
            InvestmentProject.objects.select_related("project_account"), pk=kwargs["pk"]
        )
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["project_account"] = self.project.project_account
        return kwargs

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            transfer = execute_main_to_project_transfer(
                project_account=self.project.project_account,
                amount=cd["amount"],
                authorizing_signatories=list(cd["authorizing_signatories"]),
                executed_by=self.request.user,
                transfer_date=cd["transfer_date"],
                source_account_name=cd["source_account_name"],
                bank_reference=cd["bank_reference"],
                notes=cd["notes"],
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Transfer {transfer.transfer_reference} of Ksh {transfer.amount:,.2f} executed "
            f"into {self.project.project_account.account_number}.",
        )
        return redirect(self.project.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["project"] = self.project
        context["project_account"] = self.project.project_account
        context["page_title"] = f"Main-to-Project Transfer — {self.project.project_code}"
        context["active_nav"] = "investments"
        return context


class CommenceProjectView(RolePermissionRequiredMixin, View):
    """POST action to commence an investment project once Ksh 5,000,000 gate is met & lock scope."""

    required_permission = PermissionCode.MANAGE_INVESTMENTS

    def post(self, request, pk):
        project = get_object_or_404(InvestmentProject, pk=pk)
        form = CommenceProjectForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please provide a valid commencement date.")
            return redirect(project.get_absolute_url())
        try:
            commence_investment_project(
                project=project,
                commenced_by=request.user,
                commenced_date=form.cleaned_data["commenced_date"],
                commencement_minutes_ref=form.cleaned_data.get("commencement_minutes_ref", ""),
            )
            messages.success(
                request,
                f"Project {project.project_code} has COMMENCED. No-deviation scope lock is now permanently active.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(project.get_absolute_url())


class CompleteProjectView(RolePermissionRequiredMixin, View):
    """POST action to mark a commenced project COMPLETED."""

    required_permission = PermissionCode.MANAGE_INVESTMENTS

    def post(self, request, pk):
        project = get_object_or_404(InvestmentProject, pk=pk)
        try:
            complete_investment_project(project=project, completed_by=request.user)
            messages.success(request, f"Project {project.project_code} marked as Completed.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(project.get_absolute_url())


class RecordProjectCashflowView(RolePermissionRequiredMixin, FormView):
    """Treasurer-only form to record project income or expenses."""

    template_name = "investments/cashflow_form.html"
    form_class = ProjectCashflowForm
    required_permission = PermissionCode.RECORD_MONEY

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not self.has_permission():
            raise PermissionDenied(
                "Only the Treasurer is permitted to record project income or expenses."
            )
        self.project = get_object_or_404(InvestmentProject, pk=kwargs["pk"])
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            cf = record_project_cashflow(
                project=self.project,
                entry_type=cd["entry_type"],
                category=cd["category"],
                amount=cd["amount"],
                description=cd["description"],
                recorded_by=self.request.user,
                transaction_date=cd["transaction_date"],
                payment_method=cd["payment_method"],
                payment_reference=cd["payment_reference"],
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Recorded {cf.get_entry_type_display().lower()} {cf.entry_code} "
            f"(Ksh {cf.amount:,.2f}) on {self.project.project_code}.",
        )
        return redirect(self.project.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["project"] = self.project
        context["page_title"] = f"Record Project Income / Expense — {self.project.project_code}"
        context["active_nav"] = "investments"
        return context


class DistributeProfitView(RolePermissionRequiredMixin, FormView):
    """Treasurer-only form to execute proportional project profit distribution."""

    template_name = "investments/profit_distribution_form.html"
    form_class = ProfitDistributionForm
    required_permission = PermissionCode.RECORD_MONEY

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not self.has_permission():
            raise PermissionDenied(
                "Only the Treasurer is permitted to distribute project profits."
            )
        self.project = get_object_or_404(InvestmentProject, pk=kwargs["pk"])
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["project"] = self.project
        return kwargs

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            dist = distribute_project_profit(
                project=self.project,
                total_amount=cd["total_amount"],
                period_label=cd["period_label"],
                recorded_by=self.request.user,
                distribution_date=cd["distribution_date"],
                notes=cd["notes"],
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Profit distribution {dist.distribution_code} of Ksh {dist.total_amount:,.2f} "
            f"completed across {dist.payouts.count()} recipient(s).",
        )
        return redirect(self.project.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["project"] = self.project
        context["page_title"] = f"Distribute Profits — {self.project.project_code}"
        context["active_nav"] = "investments"
        return context


class VestDeceasedSharesView(RolePermissionRequiredMixin, FormView):
    """Secretary-only form to vest a deceased member's project holding to confidential Next of Kin."""

    template_name = "investments/vest_shares_form.html"
    form_class = VestDeceasedSharesForm
    required_permission = PermissionCode.MANAGE_NEXT_OF_KIN

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not self.has_permission():
            raise PermissionDenied(
                "Confidential Next of Kin rule: ONLY the Secretary may vest deceased members' investment shares."
            )
        self.holding = get_object_or_404(
            ProjectMemberHolding.objects.select_related("project", "member"),
            pk=kwargs["pk"],
        )
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            records = vest_deceased_member_project_shares(
                holding=self.holding,
                vested_by=self.request.user,
                vested_date=cd["vested_date"],
                death_certificate_ref=cd.get("death_certificate_ref", ""),
                notes=cd.get("notes", ""),
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        names = ", ".join(r.beneficiary_name for r in records)
        messages.success(
            self.request,
            f"Vested late {self.holding.member.full_name}'s Ksh {self.holding.amount_contributed:,.2f} "
            f"holding in {self.holding.project.project_code} to Next of Kin: {names}.",
        )
        return redirect(self.holding.project.get_absolute_url())

    def get_context_data(self, **kwargs):
        from core.audit import record_audit_event
        from core.models import AuditCategory

        context = super().get_context_data(**kwargs)
        context["holding"] = self.holding
        context["project"] = self.holding.project
        nominees = list(NextOfKin.objects.filter(member=self.holding.member))
        context["nominees"] = nominees
        record_audit_event(
            category=AuditCategory.PRIVACY_NOK,
            action="NOK_VIEWED",
            summary=(
                f"Secretary accessed confidential Next of Kin records for late "
                f"{self.holding.member.member_number} during share vesting review."
            ),
            actor=self.request.user,
            target=self.holding.member,
            metadata={"nominee_count": len(nominees), "project": self.holding.project.project_code},
        )
        context["page_title"] = f"Vest Investment Shares — {self.holding.member.full_name}"
        context["active_nav"] = "investments"
        return context
