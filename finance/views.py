"""Views for Constitutional Fines (Chief Whip raises, Treasurer collects) & Discipline Tracking."""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, FormView, ListView, TemplateView

from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    can_enact_governance_votes,
    can_manage_discipline,
    can_prepare_dividends,
    can_raise_fines,
    can_record_money,
    can_view_member_statement,
    has_role_permission,
)
from finance.dividends import (
    approve_dividend_schedule,
    cancel_dividend_cycle,
    compute_annual_dividend_pool,
    execute_dividend_payout,
    generate_annual_dividend_schedule,
)
from finance.forms import (
    ApproveDividendScheduleForm,
    CollectFinePaymentForm,
    ExecuteAGMDeductionForm,
    ExecuteDividendPayoutForm,
    GenerateDividendScheduleForm,
    IssueSuspensionForm,
    LiftSuspensionForm,
    RaiseFineForm,
    RecommendExpulsionForm,
    RecordExpulsionVoteForm,
)
from finance.models import (
    AGMArrearsFlag,
    DividendCycle,
    DividendCycleStatus,
    ExpulsionRecommendation,
    Fine,
    FineStatus,
    FineType,
    MemberSuspension,
)
from finance.services import (
    collect_fine_payment,
    enact_expulsion,
    execute_agm_share_deduction,
    get_all_fine_rates,
    get_group_fines_totals,
    lift_member_suspension,
    raise_fine,
    recommend_expulsion,
    record_expulsion_vote,
    scan_and_flag_agm_loan_arrears,
    suspend_member,
)


def _can_view_all_fines_and_discipline(user) -> bool:
    return (
        has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS)
        or can_raise_fines(user)
        or can_manage_discipline(user)
    )


class FineListView(LoginRequiredMixin, ListView):
    """Fines register (officers/Chief Whip/Auditor see all; ordinary members see own fines)."""

    model = Fine
    template_name = "finance/fine_list.html"
    context_object_name = "fines"
    paginate_by = 20

    def get_queryset(self):
        user = self.request.user
        qs = Fine.objects.select_related("member", "raised_by").all()

        if not _can_view_all_fines_and_discipline(user):
            member_profile = getattr(user, "member_profile", None)
            if member_profile is None:
                return qs.none()
            qs = qs.filter(member=member_profile)

        fine_type = self.request.GET.get("fine_type", "").strip()
        status = self.request.GET.get("status", "").strip()
        query = self.request.GET.get("q", "").strip()

        if fine_type in FineType.values:
            qs = qs.filter(fine_type=fine_type)
        if status in FineStatus.values:
            qs = qs.filter(status=status)
        if query:
            qs = qs.filter(
                Q(fine_number__icontains=query)
                | Q(member__member_number__icontains=query)
                | Q(member__full_name__icontains=query)
                | Q(meeting_reference__icontains=query)
            )
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        context["page_title"] = "Constitutional Fines"
        context["active_nav"] = "fines"
        context["fine_type_choices"] = FineType.choices
        context["status_choices"] = FineStatus.choices
        context["current_fine_type"] = self.request.GET.get("fine_type", "").strip()
        context["current_status"] = self.request.GET.get("status", "").strip()
        context["current_query"] = self.request.GET.get("q", "").strip()
        context["fine_rates"] = get_all_fine_rates()
        context["can_raise_fines"] = can_raise_fines(user)
        context["can_record_money"] = can_record_money(user)
        context["can_view_all"] = _can_view_all_fines_and_discipline(user)
        if context["can_view_all"]:
            context["group_fines"] = get_group_fines_totals()
        return context


class FineRaiseView(RolePermissionRequiredMixin, FormView):
    """STRICTLY Chief Whip-only view to raise constitutional fines from ConstitutionSetting."""

    template_name = "finance/fine_raise_form.html"
    form_class = RaiseFineForm
    required_permission = PermissionCode.RECORD_ATTENDANCE_AND_FINES

    def form_valid(self, form):
        data = form.cleaned_data
        fine = raise_fine(
            member=data["member"],
            fine_type=data["fine_type"],
            raised_by=self.request.user,
            incident_date=data["incident_date"],
            meeting_reference=data["meeting_reference"],
            description=data["description"],
        )
        messages.success(
            self.request,
            (
                f"Fine {fine.fine_number} raised for {fine.member.full_name} "
                f"({fine.get_fine_type_display()}: Ksh {fine.amount:,.2f})."
            ),
        )
        return redirect(fine.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Raise Constitutional Fine (Chief Whip)"
        context["active_nav"] = "fines"
        context["fine_rates"] = get_all_fine_rates()
        return context


class FineDetailView(LoginRequiredMixin, DetailView):
    """Fine detail page showing fine info, ledger charge, and Treasurer payment receipts."""

    model = Fine
    template_name = "finance/fine_detail.html"
    context_object_name = "fine"

    def get_queryset(self):
        return Fine.objects.select_related(
            "member", "raised_by", "charge_ledger_entry"
        ).prefetch_related("payments__collected_by", "payments__ledger_entry")

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.object = self.get_object()
        if not (
            _can_view_all_fines_and_discipline(request.user)
            or can_view_member_statement(request.user, self.object.member)
        ):
            raise PermissionDenied("You do not have permission to view this fine.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Fine {self.object.fine_number}"
        context["active_nav"] = "fines"
        context["can_record_money"] = can_record_money(self.request.user)
        return context


class FineCollectView(RolePermissionRequiredMixin, FormView):
    """STRICTLY Treasurer-only view to collect fine payment and post to ledger."""

    template_name = "finance/fine_collect_form.html"
    form_class = CollectFinePaymentForm
    required_permission = PermissionCode.RECORD_MONEY

    def dispatch(self, request, *args, **kwargs):
        self.fine = get_object_or_404(Fine.objects.select_related("member"), pk=self.kwargs["pk"])
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self):
        initial = super().get_initial()
        initial["amount"] = self.fine.balance_outstanding
        return initial

    def form_valid(self, form):
        data = form.cleaned_data
        try:
            payment = collect_fine_payment(
                fine=self.fine,
                amount=data["amount"],
                collected_by=self.request.user,
                payment_date=data["payment_date"],
                payment_method=data["payment_method"],
                payment_reference=data["payment_reference"],
                notes=data["notes"],
                custom_receipt_number=data.get("original_receipt_number", ""),
                is_backdated=bool(data.get("is_backdated")),
                backdate_reason=data.get("backdate_reason", ""),
            )
        except ValidationError as exc:
            if hasattr(exc, "message_dict"):
                for field, errs in exc.message_dict.items():
                    target = field if field in form.fields else None
                    for err in errs:
                        form.add_error(target, err)
            else:
                form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Collected Ksh {payment.amount:,.2f} toward {self.fine.fine_number} (Receipt {payment.receipt_number}).",
        )
        return redirect(self.fine.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["fine"] = self.fine
        context["page_title"] = f"Collect Fine — {self.fine.fine_number}"
        context["active_nav"] = "fines"
        return context


# =============================================================================
# Discipline Dashboard: AGM >6-Mo Arrears, Suspensions & 2/3 Expulsions
# =============================================================================


class DisciplineDashboardView(LoginRequiredMixin, TemplateView):
    """Unified discipline dashboard for officers, Chief Whip, and Auditor."""

    template_name = "finance/discipline_dashboard.html"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not _can_view_all_fines_and_discipline(request.user):
            raise PermissionDenied("You do not have permission to view the group discipline board.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        context["page_title"] = "Discipline & AGM Share Deductions"
        context["active_nav"] = "discipline"
        context["agm_flags"] = AGMArrearsFlag.objects.select_related(
            "member", "loan", "executed_by"
        ).all()
        context["suspensions"] = MemberSuspension.objects.select_related(
            "member", "issued_by", "lifted_by"
        ).all()
        context["expulsions"] = ExpulsionRecommendation.objects.select_related(
            "member", "recommended_by", "vote_recorded_by", "enacted_by"
        ).all()
        context["deduction_form"] = ExecuteAGMDeductionForm()
        context["lift_form"] = LiftSuspensionForm()
        context["can_record_money"] = can_record_money(user)
        context["can_manage_discipline"] = can_manage_discipline(user)
        context["can_enact_governance"] = can_enact_governance_votes(user)
        return context


class ScanAGMArrearsView(LoginRequiredMixin, View):
    """Scan active/defaulted loans exceeding 6 months overdue and flag for AGM share deduction."""

    def post(self, request, *args, **kwargs):
        if not _can_view_all_fines_and_discipline(request.user):
            raise PermissionDenied("Not authorized to run AGM arrears scan.")
        res = scan_and_flag_agm_loan_arrears(actor=request.user)
        messages.success(
            request,
            (
                f"AGM >6-month arrears scan complete: {res['flagged_new']} new flag(s), "
                f"{res['flagged_updated']} updated, {res['resolved_count']} resolved."
            ),
        )
        return redirect("finance:discipline_dashboard")


class ExecuteAGMDeductionView(RolePermissionRequiredMixin, View):
    """STRICTLY Treasurer-only endpoint to deduct >6-month loan arrears from member shares at AGM."""

    required_permission = PermissionCode.RECORD_MONEY

    def post(self, request, pk, *args, **kwargs):
        flag = get_object_or_404(AGMArrearsFlag, pk=pk)
        form = ExecuteAGMDeductionForm(request.POST)
        if form.is_valid():
            try:
                execute_agm_share_deduction(
                    flag=flag,
                    agm_reference=form.cleaned_data["agm_reference"],
                    agm_date=form.cleaned_data["agm_date"],
                    executed_by=request.user,
                    notes=form.cleaned_data["notes"],
                )
                messages.success(
                    request,
                    (
                        f"Executed AGM share deduction of Ksh {flag.deducted_amount:,.2f} "
                        f"for {flag.member.full_name} (Loan {flag.loan.loan_number})."
                    ),
                )
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
        else:
            messages.error(request, "Provide a valid AGM reference and date.")
        return redirect("finance:discipline_dashboard")


class IssueSuspensionView(RolePermissionRequiredMixin, FormView):
    """Chief Whip, Chairperson, or Secretary view to suspend an active member."""

    template_name = "finance/suspension_form.html"
    form_class = IssueSuspensionForm
    required_permission = PermissionCode.MANAGE_DISCIPLINE

    def form_valid(self, form):
        data = form.cleaned_data
        try:
            suspension = suspend_member(
                member=data["member"],
                reason_category=data["reason_category"],
                reason_details=data["reason_details"],
                issued_by=self.request.user,
                start_date=data["start_date"],
                end_date=data["end_date"],
                reinstatement_conditions=data["reinstatement_conditions"],
                require_fines_cleared=data["require_fines_cleared"],
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Suspended {suspension.member.full_name} ({suspension.member.member_number}).",
        )
        return redirect("finance:discipline_dashboard")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Suspend Member"
        context["active_nav"] = "discipline"
        return context


class LiftSuspensionView(RolePermissionRequiredMixin, View):
    """Chairperson / Secretary endpoint to lift an active suspension."""

    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk, *args, **kwargs):
        suspension = get_object_or_404(MemberSuspension, pk=pk)
        form = LiftSuspensionForm(request.POST)
        notes = form.cleaned_data["lift_notes"] if form.is_valid() else ""
        try:
            lift_member_suspension(
                suspension=suspension,
                lifted_by=request.user,
                lift_notes=notes,
            )
            messages.success(
                request,
                f"Suspension lifted — {suspension.member.full_name} reinstated to Active.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("finance:discipline_dashboard")


class RecommendExpulsionView(RolePermissionRequiredMixin, FormView):
    """Chief Whip, Chairperson, or Secretary view to file an expulsion recommendation."""

    template_name = "finance/expulsion_form.html"
    form_class = RecommendExpulsionForm
    required_permission = PermissionCode.MANAGE_DISCIPLINE

    def form_valid(self, form):
        data = form.cleaned_data
        try:
            rec = recommend_expulsion(
                member=data["member"],
                grounds=data["grounds"],
                summary_of_charges=data["summary_of_charges"],
                recommended_by=self.request.user,
                related_suspension=data.get("related_suspension"),
                recommendation_date=data["recommendation_date"],
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Expulsion recommendation {rec.case_number} filed (requires 2/3 general-meeting vote).",
        )
        return redirect(rec.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Recommend Member Expulsion"
        context["active_nav"] = "discipline"
        return context


class ExpulsionDetailView(LoginRequiredMixin, DetailView):
    """Expulsion case dossier showing grounds, 2/3 vote record, and enactment preview."""

    model = ExpulsionRecommendation
    template_name = "finance/expulsion_detail.html"
    context_object_name = "case"

    def get_queryset(self):
        return ExpulsionRecommendation.objects.select_related(
            "member", "recommended_by", "vote_recorded_by", "enacted_by", "related_suspension"
        )

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.object = self.get_object()
        if not (
            _can_view_all_fines_and_discipline(request.user)
            or can_view_member_statement(request.user, self.object.member)
        ):
            raise PermissionDenied("You do not have permission to view this expulsion case.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Expulsion Case {self.object.case_number}"
        context["active_nav"] = "discipline"
        context["vote_form"] = RecordExpulsionVoteForm()
        context["can_enact_governance"] = can_enact_governance_votes(self.request.user)
        return context


class RecordExpulsionVoteView(RolePermissionRequiredMixin, View):
    """Chairperson / Secretary POST endpoint to record the 2/3 expulsion vote tally."""

    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk, *args, **kwargs):
        case = get_object_or_404(ExpulsionRecommendation, pk=pk)
        form = RecordExpulsionVoteForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            try:
                record_expulsion_vote(
                    recommendation=case,
                    meeting_reference=data["meeting_reference"],
                    vote_date=data["vote_date"],
                    total_eligible_members=data["total_eligible_members"],
                    votes_for_expulsion=data["votes_for_expulsion"],
                    votes_against=data["votes_against"] or 0,
                    votes_abstained=data["votes_abstained"] or 0,
                    recorded_by=request.user,
                    vote_notes=data["vote_notes"],
                )
                messages.success(
                    request,
                    f"Recorded vote tally ({case.votes_for_expulsion}/{case.total_eligible_members}) — "
                    f"Status: {case.get_status_display()}.",
                )
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
        else:
            messages.error(request, "Please correct the vote tally fields.")
        return redirect(case.get_absolute_url())


class EnactExpulsionView(RolePermissionRequiredMixin, View):
    """Chairperson / Secretary POST endpoint to enact a PASSED 2/3 expulsion vote."""

    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk, *args, **kwargs):
        case = get_object_or_404(ExpulsionRecommendation, pk=pk)
        try:
            enact_expulsion(recommendation=case, enacted_by=request.user)
            messages.success(
                request,
                f"Expulsion {case.case_number} enacted — {case.member.full_name} status set to Expelled.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(case.get_absolute_url())


# =============================================================================
# 5. Annual Dividend Engine Views (Schedule Generation, AGM Approval & Payout)
# =============================================================================


class DividendCycleListView(LoginRequiredMixin, ListView):
    """Annual Dividend hub showing live YTD pool breakdown and all dividend schedules/payouts."""

    model = DividendCycle
    template_name = "finance/dividend_list.html"
    context_object_name = "cycles"
    paginate_by = 20

    def get_queryset(self):
        return DividendCycle.objects.select_related(
            "generated_by", "approved_by", "paid_by"
        ).all()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = timezone.localdate()
        context["page_title"] = "Annual Dividends"
        context["active_nav"] = "dividends"
        context["current_year"] = today.year
        context["ytd_pool"] = compute_annual_dividend_pool(today.year, as_of_date=today)
        context["can_prepare_dividends"] = can_prepare_dividends(self.request.user)
        context["can_record_money"] = can_record_money(self.request.user)
        return context


class GenerateDividendScheduleView(LoginRequiredMixin, FormView):
    """Generate a DRAFT Annual Dividend Schedule for AGM approval (Treasurer, Chair, Secretary)."""

    template_name = "finance/dividend_generate_form.html"
    form_class = GenerateDividendScheduleForm

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not can_prepare_dividends(request.user):
            raise PermissionDenied(
                "Only the Treasurer, Chairperson, or Secretary may prepare annual dividend schedules."
            )
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            cycle = generate_annual_dividend_schedule(
                financial_year=cd["financial_year"],
                as_of_date=cd["as_of_date"],
                generated_by=self.request.user,
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Generated Draft Annual Dividend Schedule {cycle.cycle_code} for FY {cycle.financial_year} "
            f"(Pool: Ksh {cycle.total_dividend_pool:,.2f}). Submit to the AGM for approval.",
        )
        return redirect(cycle.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = timezone.localdate()
        context["page_title"] = "Generate Annual Dividend Schedule"
        context["active_nav"] = "dividends"
        context["ytd_pool"] = compute_annual_dividend_pool(today.year, as_of_date=today)
        return context


class DividendCycleDetailView(LoginRequiredMixin, DetailView):
    """Printable AGM Dividend Schedule (Draft/Approved) and Payout Record (Paid)."""

    model = DividendCycle
    template_name = "finance/dividend_detail.html"
    context_object_name = "cycle"

    def get_queryset(self):
        return DividendCycle.objects.select_related(
            "generated_by", "approved_by", "paid_by"
        ).prefetch_related(
            "allocations__member",
            "allocations__offset_records__loan",
            "allocations__offset_records__loan_repayment",
            "allocations__offset_records__contribution_receipt",
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        cycle = self.object
        user = self.request.user
        can_view_all = has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS)

        if can_view_all:
            allocations = list(cycle.allocations.all())
        else:
            user_member = getattr(user, "member_profile", None)
            allocations = [
                a for a in cycle.allocations.all() if user_member and a.member_id == user_member.pk
            ]

        context["page_title"] = f"Dividend Schedule — FY {cycle.financial_year}"
        context["active_nav"] = "dividends"
        context["allocations"] = allocations
        context["can_view_all_allocations"] = can_view_all
        context["can_prepare_dividends"] = can_prepare_dividends(user)
        context["can_approve_dividends"] = can_enact_governance_votes(user)
        context["can_record_money"] = can_record_money(user)
        context["approve_form"] = ApproveDividendScheduleForm()
        context["payout_form"] = ExecuteDividendPayoutForm()
        return context


class ApproveDividendScheduleView(RolePermissionRequiredMixin, View):
    """Chairperson / Secretary POST endpoint to record AGM approval of a Draft Dividend Schedule."""

    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        cycle = get_object_or_404(DividendCycle, pk=pk)
        form = ApproveDividendScheduleForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please provide a valid AGM meeting reference.")
            return redirect(cycle.get_absolute_url())
        try:
            approve_dividend_schedule(
                cycle=cycle,
                approved_by=request.user,
                agm_meeting_reference=form.cleaned_data["agm_meeting_reference"],
                approval_notes=form.cleaned_data.get("approval_notes", ""),
            )
            messages.success(
                request,
                f"Dividend Schedule {cycle.cycle_code} approved at {cycle.agm_meeting_reference}. "
                f"Treasurer may now execute AGM deductions, arrears offsets & net payouts.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(cycle.get_absolute_url())


class ExecuteDividendPayoutView(RolePermissionRequiredMixin, View):
    """STRICTLY Treasurer-only POST endpoint to execute AGM >6m deductions, offsets & dividend payouts."""

    required_permission = PermissionCode.RECORD_MONEY

    def post(self, request, pk):
        cycle = get_object_or_404(DividendCycle, pk=pk)
        form = ExecuteDividendPayoutForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please check the payout date and payment method.")
            return redirect(cycle.get_absolute_url())
        cd = form.cleaned_data
        try:
            execute_dividend_payout(
                cycle=cycle,
                paid_by=request.user,
                payout_date=cd["payout_date"],
                payout_method=cd["payout_method"],
                payout_reference=cd.get("payout_reference", ""),
                payout_notes=cd.get("payout_notes", ""),
            )
            messages.success(
                request,
                f"Dividend Payout {cycle.cycle_code} completed: "
                f"AGM >6m share deductions Ksh {cycle.total_agm_share_deductions:,.2f}, "
                f"Loan & share offsets Ksh {cycle.total_offsets_applied:,.2f}, "
                f"Net cash payout Ksh {cycle.total_net_payout:,.2f}.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(cycle.get_absolute_url())


class CancelDividendCycleView(LoginRequiredMixin, View):
    """Cancel an unpaid DRAFT or APPROVED dividend cycle."""

    def post(self, request, pk):
        if not can_prepare_dividends(request.user):
            raise PermissionDenied("You do not have permission to cancel dividend schedules.")
        cycle = get_object_or_404(DividendCycle, pk=pk)
        try:
            cancel_dividend_cycle(cycle=cycle, cancelled_by=request.user)
            messages.warning(request, f"Dividend cycle {cycle.cycle_code} has been cancelled.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(cycle.get_absolute_url())
