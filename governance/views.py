"""Views for G-10 Governance: Exits, Refund Calculator, Automatic Triggers, Dissolution & Certificates."""

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, FormView, ListView, TemplateView

from accounts.models import UserRole
from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    can_enact_governance_votes,
    can_manage_discipline,
    can_record_money,
    can_vest_investment_shares,
    can_view_member_statement,
    has_role_permission,
)
from governance.forms import (
    CreateCertificateForm,
    DeathExitForm,
    DissolutionAGMVoteForm,
    DissolutionPlanForm,
    DissolutionRegistrarForm,
    ExpulsionExitForm,
    RefundCalculatorForm,
    ResignationNoticeForm,
    RollCallForm,
    SettleExitForm,
)
from governance.models import (
    DissolutionPlan,
    ExitStatus,
    ExitType,
    MemberCertificate,
    MembershipExit,
    RegularMeetingRollCall,
)
from governance.pdf import render_member_certificate_pdf
from governance.services import (
    acknowledge_resignation_notice,
    calculate_dissolution_preview,
    calculate_member_exit_refund,
    confirm_automatic_exit,
    create_dissolution_plan,
    create_member_certificate,
    dismiss_exit_record,
    execute_dissolution_plan,
    finalize_resignation_exit,
    record_death_exit,
    record_dissolution_agm_vote,
    record_dissolution_registrar_approval,
    record_expulsion_exit,
    record_regular_meeting_roll_call,
    scan_automatic_exit_triggers,
    settle_membership_exit,
    sign_member_certificate,
    submit_resignation_notice,
    vest_death_exit_investments,
)
from investments.models import InvestmentProject, InvestmentProjectStatus


def _can_view_exit(user, exit_record: MembershipExit) -> bool:
    if has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS) or can_manage_discipline(user):
        return True
    user_member = getattr(user, "member_profile", None)
    return user_member is not None and exit_record.member_id == user_member.pk


# =============================================================================
# 1. Governance & Exits Hub + Interactive Refund Calculator + Roll Call Triggers
# =============================================================================


class GovernanceHubView(LoginRequiredMixin, TemplateView):
    """Central Governance dashboard for Exits, Automatic Triggers, Dissolution & Certificates."""

    template_name = "governance/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        can_view_all = has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS) or can_manage_discipline(user)

        exits_qs = MembershipExit.objects.select_related("member", "received_by_secretary", "settled_by")
        if not can_view_all:
            user_member = getattr(user, "member_profile", None)
            exits_qs = exits_qs.filter(member=user_member) if user_member else exits_qs.none()

        certs_qs = MemberCertificate.objects.select_related("member")
        if not can_view_all:
            user_member = getattr(user, "member_profile", None)
            certs_qs = certs_qs.filter(member=user_member) if user_member else certs_qs.none()

        context["page_title"] = "Governance, Exits & Certificates"
        context["active_nav"] = "governance"
        context["exits"] = exits_qs[:30]
        context["certificates"] = certs_qs[:20]
        context["dissolution_plans"] = (
            DissolutionPlan.objects.all()[:10] if has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS) else []
        )
        context["recent_roll_calls"] = (
            RegularMeetingRollCall.objects.select_related("member")[:15]
            if can_manage_discipline(user)
            else []
        )
        context["roll_call_form"] = RollCallForm()
        context["can_enact_governance"] = can_enact_governance_votes(user)
        context["can_manage_discipline"] = can_manage_discipline(user)
        context["can_record_money"] = can_record_money(user)
        context["can_view_all_statements"] = has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS)
        context["is_secretary"] = getattr(user, "role", None) == UserRole.SECRETARY
        context["can_submit_resignation"] = (
            getattr(user, "role", None) == UserRole.SECRETARY
            or getattr(user, "member_profile", None) is not None
        )
        return context


class RefundCalculatorView(RolePermissionRequiredMixin, TemplateView):
    """Interactive live Constitutional Exit Refund Calculator (10% deduction vs. 100% on death)."""

    template_name = "governance/refund_calculator.html"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        form = RefundCalculatorForm(self.request.GET or None)
        calculation = None
        if self.request.GET and form.is_valid():
            cd = form.cleaned_data
            calculation = calculate_member_exit_refund(
                member=cd["member"],
                exit_type=cd["exit_type"],
                as_of_date=cd["as_of_date"],
            )
        context["page_title"] = "Exit Refund Calculator"
        context["active_nav"] = "governance"
        context["form"] = form
        context["calculation"] = calculation
        return context


class RecordRollCallView(RolePermissionRequiredMixin, View):
    """Record a regular first-Sunday meeting attendance entry (powers 3-missed-meetings trigger)."""

    required_permission = PermissionCode.MANAGE_DISCIPLINE

    def post(self, request):
        form = RollCallForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please check the attendance entry fields.")
            return redirect("governance:dashboard")
        cd = form.cleaned_data
        record_regular_meeting_roll_call(
            member=cd["member"],
            meeting_date=cd["meeting_date"],
            meeting_reference=cd["meeting_reference"],
            status=cd["status"],
            recorded_by=request.user,
            notes=cd.get("notes", ""),
        )
        messages.success(
            request,
            f"Recorded attendance for {cd['member'].full_name} ({cd['meeting_date']}).",
        )
        return redirect("governance:dashboard")


class ScanAutoTriggersView(RolePermissionRequiredMixin, View):
    """Scan all active members for 3 months unpaid shares & 3 consecutive missed regular meetings."""

    required_permission = PermissionCode.MANAGE_DISCIPLINE

    def post(self, request):
        res = scan_automatic_exit_triggers(actor=request.user)
        messages.info(
            request,
            f"Automatic exit trigger scan complete: {res['triggered_share_default']} triggered for "
            f"3-month share default, {res['triggered_absences']} triggered for 3 consecutive missed meetings.",
        )
        return redirect("governance:dashboard")


# =============================================================================
# 2. Membership Exits: Resignation, Expulsion, Death, Confirm & Settle
# =============================================================================


class ResignationCreateView(LoginRequiredMixin, FormView):
    """Submit a 3-month written resignation notice via the Secretary."""

    template_name = "governance/resignation_form.html"
    form_class = ResignationNoticeForm

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        is_sec = getattr(request.user, "role", None) == UserRole.SECRETARY
        user_member = getattr(request.user, "member_profile", None)
        if not is_sec and user_member is None:
            raise PermissionDenied(
                "Only the Secretary or the resigning member themselves may submit a resignation notice."
            )
        self._locked_member = None if is_sec else user_member
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["locked_member"] = self._locked_member
        return kwargs

    def form_valid(self, form):
        cd = form.cleaned_data
        target_member = self._locked_member or cd["member"]
        try:
            rec = submit_resignation_notice(
                member=target_member,
                notice_date=cd["notice_date"],
                submitted_by=self.request.user,
                resignation_letter=cd.get("resignation_letter"),
                reason_notes=cd.get("reason_notes", ""),
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Resignation notice {rec.exit_code} filed. {rec.required_notice_months}-month notice "
            f"matures on {rec.effective_date.strftime('%d %b %Y')}.",
        )
        return redirect(rec.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Submit Resignation Notice"
        context["active_nav"] = "governance"
        return context


class ExpulsionExitCreateView(RolePermissionRequiredMixin, FormView):
    """Enact an Expulsion Exit backed by a verified 2/3 majority vote record."""

    template_name = "governance/expulsion_exit_form.html"
    form_class = ExpulsionExitForm
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            rec = record_expulsion_exit(
                member=cd["member"],
                recorded_by=self.request.user,
                expulsion_recommendation=cd.get("expulsion_recommendation"),
                meeting_reference=cd.get("meeting_reference", ""),
                vote_date=cd.get("vote_date"),
                total_eligible_members=cd.get("total_eligible_members"),
                votes_in_favor=cd.get("votes_in_favor"),
                votes_against=cd.get("votes_against") or 0,
                votes_abstained=cd.get("votes_abstained") or 0,
                reason_notes=cd.get("reason_notes", ""),
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Expulsion exit {rec.exit_code} recorded with 2/3 majority vote "
            f"({rec.votes_in_favor}/{rec.total_eligible_members}). Ready for Treasurer refund settlement.",
        )
        return redirect(rec.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Record Expulsion Exit (2/3 Vote)"
        context["active_nav"] = "governance"
        return context


class DeathExitCreateView(RolePermissionRequiredMixin, FormView):
    """Record a member's death exit (100% less obligations + Next of Kin investment vesting)."""

    template_name = "governance/death_exit_form.html"
    form_class = DeathExitForm
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            rec = record_death_exit(
                member=cd["member"],
                death_date=cd["death_date"],
                recorded_by=self.request.user,
                death_certificate_ref=cd.get("death_certificate_ref", ""),
                notes=cd.get("notes", ""),
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Death exit {rec.exit_code} recorded for late {rec.member.full_name} "
            f"(100% shares less obligations: Ksh {rec.net_refund_payable:,.2f}).",
        )
        return redirect(rec.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Record Member Death Exit"
        context["active_nav"] = "governance"
        return context


class ExitDetailView(LoginRequiredMixin, DetailView):
    """Full membership exit dossier: refund breakdown, notice/vote audit, NOK vesting & settlement."""

    model = MembershipExit
    template_name = "governance/exit_detail.html"
    context_object_name = "exit_record"

    def get_queryset(self):
        return MembershipExit.objects.select_related(
            "member",
            "received_by_secretary",
            "initiated_by",
            "confirmed_by",
            "settled_by",
            "expulsion_recommendation",
            "default_flag",
        )

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.object = self.get_object()
        if not _can_view_exit(request.user, self.object):
            raise PermissionDenied("You do not have permission to view this exit dossier.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rec = self.object
        user = self.request.user
        context["page_title"] = f"Membership Exit — {rec.exit_code}"
        context["active_nav"] = "governance"
        context["is_secretary"] = getattr(user, "role", None) == UserRole.SECRETARY
        context["can_enact_governance"] = can_enact_governance_votes(user)
        context["can_vest_investment_shares"] = can_vest_investment_shares(user)
        context["can_record_money"] = can_record_money(user)
        context["settle_form"] = SettleExitForm(exit_record=rec)
        context["live_calc"] = calculate_member_exit_refund(rec.member, rec.exit_type)
        return context


class AcknowledgeResignationView(RolePermissionRequiredMixin, View):
    """Strictly Secretary-only POST action to acknowledge a resignation letter."""

    required_permission = PermissionCode.MANAGE_NEXT_OF_KIN

    def post(self, request, pk):
        rec = get_object_or_404(MembershipExit, pk=pk)
        try:
            acknowledge_resignation_notice(exit_record=rec, secretary_user=request.user)
            messages.success(request, f"Secretary acknowledged resignation notice {rec.exit_code}.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(rec.get_absolute_url())


class FinalizeExitView(RolePermissionRequiredMixin, View):
    """Finalize a mature resignation (after 3-month notice) OR confirm an auto-triggered exit."""

    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        rec = get_object_or_404(MembershipExit, pk=pk)
        try:
            if rec.exit_type == ExitType.RESIGNATION:
                finalize_resignation_exit(exit_record=rec, finalized_by=request.user)
                messages.success(request, f"Resignation {rec.exit_code} finalized; ready for Treasurer refund.")
            else:
                confirm_automatic_exit(exit_record=rec, confirmed_by=request.user)
                messages.success(request, f"Automatic exit {rec.exit_code} confirmed; ready for Treasurer refund.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(rec.get_absolute_url())


class DismissExitView(RolePermissionRequiredMixin, View):
    """Withdraw a pending resignation or dismiss an auto-triggered exit."""

    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        rec = get_object_or_404(MembershipExit, pk=pk)
        try:
            dismiss_exit_record(
                exit_record=rec,
                dismissed_by=request.user,
                reason=request.POST.get("reason", ""),
            )
            messages.info(request, f"Exit record {rec.exit_code} marked as Withdrawn / Dismissed.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(rec.get_absolute_url())


class VestDeathExitInvestmentsView(RolePermissionRequiredMixin, View):
    """Strictly Secretary-only POST action to vest deceased member's investment shares to Next of Kin."""

    required_permission = PermissionCode.MANAGE_NEXT_OF_KIN

    def post(self, request, pk):
        rec = get_object_or_404(MembershipExit, pk=pk)
        try:
            vest_death_exit_investments(exit_record=rec, secretary_user=request.user)
            messages.success(
                request,
                f"Confirmed Next of Kin payee and vested investment shares (Ksh {rec.vested_investments_total:,.2f}).",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(rec.get_absolute_url())


class SettleExitView(RolePermissionRequiredMixin, View):
    """STRICTLY Treasurer-only POST action to settle the exit share refund."""

    required_permission = PermissionCode.RECORD_MONEY

    def post(self, request, pk):
        rec = get_object_or_404(MembershipExit, pk=pk)
        form = SettleExitForm(request.POST, exit_record=rec)
        if not form.is_valid():
            messages.error(request, "Please check settlement date and payment method.")
            return redirect(rec.get_absolute_url())
        cd = form.cleaned_data
        try:
            settle_membership_exit(
                exit_record=rec,
                settled_by=request.user,
                settled_date=cd["settled_date"],
                payee_name=cd.get("payee_name", ""),
                payout_method=cd["payout_method"],
                payout_reference=cd.get("payout_reference", ""),
            )
            messages.success(
                request,
                f"Exit refund {rec.exit_code} settled: Ksh {rec.net_refund_payable:,.2f} paid to {rec.payee_name}.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(rec.get_absolute_url())


# =============================================================================
# 3. Dissolution Calculator & AGM 2/3 + Registrar Plan Views
# =============================================================================


class DissolutionCalculatorView(RolePermissionRequiredMixin, TemplateView):
    """Interactive proportional Dissolution Calculator + save as Draft Dissolution Plan."""

    template_name = "governance/dissolution_calculator.html"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def _parse_overrides(self, data) -> tuple[Decimal | None, dict[int, Decimal]]:
        share_pool = None
        raw_share = (data.get("distributable_share_pool") or "").strip()
        if raw_share:
            try:
                share_pool = Decimal(raw_share)
            except InvalidOperation:
                share_pool = None
        proj_overrides: dict[int, Decimal] = {}
        for k, v in data.items():
            if k.startswith("project_pool_") and (v or "").strip():
                pid_str = k.replace("project_pool_", "")
                if pid_str.isdigit():
                    try:
                        proj_overrides[int(pid_str)] = Decimal(v.strip())
                    except InvalidOperation:
                        pass
        return share_pool, proj_overrides

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        share_pool, proj_overrides = self._parse_overrides(self.request.GET)
        preview = calculate_dissolution_preview(
            distributable_share_pool=share_pool,
            project_pool_overrides=proj_overrides,
        )
        context["page_title"] = "Dissolution Refund Calculator"
        context["active_nav"] = "governance"
        context["preview"] = preview
        context["plan_form"] = DissolutionPlanForm(
            initial={"distributable_share_pool": preview["distributable_share_pool"]}
        )
        context["plans"] = DissolutionPlan.objects.all()
        context["can_create_plan"] = (
            can_enact_governance_votes(self.request.user) or can_record_money(self.request.user)
        )
        return context

    def post(self, request, *args, **kwargs):
        if not (can_enact_governance_votes(request.user) or can_record_money(request.user)):
            raise PermissionDenied(
                "Only the Chairperson, Secretary, or Treasurer may save a Dissolution Plan."
            )
        form = DissolutionPlanForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please check the dissolution plan fields.")
            return redirect("governance:dissolution_calculator")
        _, proj_overrides = self._parse_overrides(request.POST)
        cd = form.cleaned_data
        try:
            plan = create_dissolution_plan(
                title=cd["title"],
                as_of_date=cd["as_of_date"],
                distributable_share_pool=cd.get("distributable_share_pool"),
                project_pool_overrides=proj_overrides,
                notes=cd.get("notes", ""),
                created_by=request.user,
            )
            messages.success(
                request,
                f"Dissolution Plan {plan.plan_code} created. Requires AGM 2/3 vote and Registrar approval.",
            )
            return redirect(plan.get_absolute_url())
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("governance:dissolution_calculator")


class DissolutionDetailView(RolePermissionRequiredMixin, DetailView):
    """Printable AGM Dissolution Plan showing proportional shares & investment refunds and legal gates."""

    model = DissolutionPlan
    template_name = "governance/dissolution_detail.html"
    context_object_name = "plan"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get_queryset(self):
        return DissolutionPlan.objects.select_related("created_by", "executed_by").prefetch_related(
            "project_pools__project", "member_payouts__member"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        from governance.leadership_forms import DissolutionCancelForm, RegistrarSubmissionForm

        context["page_title"] = f"Dissolution Plan — {self.object.plan_code}"
        context["active_nav"] = "governance"
        context["can_enact_governance"] = can_enact_governance_votes(self.request.user)
        context["can_record_money"] = can_record_money(self.request.user)
        context["agm_vote_form"] = DissolutionAGMVoteForm()
        context["registrar_submission_form"] = RegistrarSubmissionForm()
        context["registrar_form"] = DissolutionRegistrarForm()
        context["cancel_form"] = DissolutionCancelForm()
        return context


class DissolutionAGMVoteView(RolePermissionRequiredMixin, View):
    """Chairperson / Secretary POST action to record AGM 2/3 dissolution vote."""

    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        plan = get_object_or_404(DissolutionPlan, pk=pk)
        form = DissolutionAGMVoteForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please confirm AGM status and complete vote counts.")
            return redirect(plan.get_absolute_url())
        cd = form.cleaned_data
        try:
            record_dissolution_agm_vote(
                plan=plan,
                recorded_by=request.user,
                is_agm=cd["is_agm"],
                agm_meeting_reference=cd["agm_meeting_reference"],
                agm_date=cd["agm_date"],
                total_eligible_members=cd["total_eligible_members"],
                votes_in_favor=cd["votes_in_favor"],
                votes_against=cd.get("votes_against") or 0,
                votes_abstained=cd.get("votes_abstained") or 0,
            )
            messages.success(
                request,
                f"Recorded AGM 2/3 dissolution vote ({plan.votes_in_favor}/{plan.total_eligible_members}). "
                f"Awaiting Registrar of Societies approval.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(plan.get_absolute_url())


class DissolutionRegistrarApprovalView(RolePermissionRequiredMixin, View):
    """Chairperson / Secretary POST action to record Registrar of Societies approval."""

    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        plan = get_object_or_404(DissolutionPlan, pk=pk)
        form = DissolutionRegistrarForm(request.POST, request.FILES)
        if not form.is_valid():
            messages.error(request, "Provide valid Registrar of Societies reference and approval date.")
            return redirect(plan.get_absolute_url())
        cd = form.cleaned_data
        try:
            record_dissolution_registrar_approval(
                plan=plan,
                recorded_by=request.user,
                registrar_reference=cd["registrar_reference"],
                registrar_approval_date=cd["registrar_approval_date"],
                registrar_approval_document=cd.get("registrar_approval_document"),
            )
            messages.success(
                request,
                f"Recorded Registrar approval ({plan.registrar_reference}). Treasurer may execute refunds.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(plan.get_absolute_url())


class DissolutionExecuteView(RolePermissionRequiredMixin, View):
    """STRICTLY Treasurer-only POST action to execute proportional dissolution payouts."""

    required_permission = PermissionCode.RECORD_MONEY

    def post(self, request, pk):
        plan = get_object_or_404(DissolutionPlan, pk=pk)
        try:
            execute_dissolution_plan(plan=plan, executed_by=request.user)
            messages.success(
                request,
                f"Dissolution Plan {plan.plan_code} executed: Ksh {plan.total_net_payout:,.2f} settled proportionally.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(plan.get_absolute_url())


# =============================================================================
# 4. Member Certificate Generator (Dual-Signed by Chairperson & Secretary + PDF)
# =============================================================================


class CertificateListView(LoginRequiredMixin, ListView):
    """List of Member Certificates (officers see all; ordinary members see own certificates)."""

    model = MemberCertificate
    template_name = "governance/certificate_list.html"
    context_object_name = "certificates"
    paginate_by = 20

    def get_queryset(self):
        qs = MemberCertificate.objects.select_related("member", "chairperson_user", "secretary_user")
        if has_role_permission(self.request.user, PermissionCode.VIEW_ALL_STATEMENTS):
            return qs
        user_member = getattr(self.request.user, "member_profile", None)
        return qs.filter(member=user_member) if user_member else qs.none()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Member Certificates"
        context["active_nav"] = "governance"
        context["can_issue_certificate"] = getattr(self.request.user, "role", None) in {
            UserRole.CHAIRPERSON,
            UserRole.SECRETARY,
        }
        return context


class CertificateCreateView(RolePermissionRequiredMixin, FormView):
    """Initiate a Member Certificate (Chairperson or Secretary signs first slot immediately)."""

    template_name = "governance/certificate_form.html"
    form_class = CreateCertificateForm
    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def get_initial(self):
        initial = super().get_initial()
        member_id = self.request.GET.get("member")
        if member_id and member_id.isdigit():
            initial["member"] = int(member_id)
        return initial

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            cert = create_member_certificate(
                member=cd["member"],
                initiated_by=self.request.user,
                issue_date=cd["issue_date"],
                notes=cd.get("notes", ""),
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Certificate {cert.certificate_number} initiated and signed by you. "
            f"Awaiting counterpart officer co-signature before PDF issuance.",
        )
        return redirect(cert.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Issue Member Certificate"
        context["active_nav"] = "governance"
        return context


class CertificateDetailView(LoginRequiredMixin, DetailView):
    """Member Certificate dossier showing Chairperson & Secretary signature status & PDF download."""

    model = MemberCertificate
    template_name = "governance/certificate_detail.html"
    context_object_name = "certificate"

    def get_queryset(self):
        return MemberCertificate.objects.select_related(
            "member", "chairperson_user", "secretary_user"
        )

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.object = self.get_object()
        if not can_view_member_statement(request.user, self.object.member):
            raise PermissionDenied("You do not have permission to view this member certificate.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        cert = self.object
        role = getattr(self.request.user, "role", None)
        can_cosign = (
            (role == UserRole.CHAIRPERSON and not cert.is_chairperson_signed)
            or (role == UserRole.SECRETARY and not cert.is_secretary_signed)
        ) and cert.status != "REVOKED"
        context["page_title"] = f"Member Certificate — {cert.certificate_number}"
        context["active_nav"] = "governance"
        context["can_cosign"] = can_cosign
        from accounts.permissions import can_view_member_id_number

        context["can_view_id_number"] = can_view_member_id_number(self.request.user, cert.member)
        return context


class CertificateSignView(RolePermissionRequiredMixin, View):
    """Chairperson or Secretary POST action to apply co-signature and unlock PDF certificate."""

    required_permission = PermissionCode.MANAGE_GOVERNANCE

    def post(self, request, pk):
        cert = get_object_or_404(MemberCertificate, pk=pk)
        try:
            sign_member_certificate(certificate=cert, signer=request.user)
            messages.success(
                request,
                f"Signed {cert.certificate_number}. Certificate is now ISSUED and ready for PDF download.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(cert.get_absolute_url())


class CertificatePDFView(LoginRequiredMixin, View):
    """Stream printable Landscape A4 Official Membership Certificate PDF (once dual-signed)."""

    def get(self, request, pk):
        cert = get_object_or_404(
            MemberCertificate.objects.select_related(
                "member", "chairperson_user__member_profile", "secretary_user__member_profile"
            ),
            pk=pk,
        )
        if not can_view_member_statement(request.user, cert.member):
            raise PermissionDenied("You do not have permission to download this certificate.")
        try:
            pdf_bytes = render_member_certificate_pdf(cert)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect(cert.get_absolute_url())

        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="{cert.certificate_number}.pdf"'
        return response
