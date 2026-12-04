"""Views for Welfare Dashboard, Monthly Welfare Collection, Claims, Committees, Refunds & Fund Report."""

from datetime import date

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import DetailView, FormView, ListView, TemplateView

from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    can_form_welfare_committee,
    can_record_money,
    has_role_permission,
)
from contributions.models import WelfareContribution
from welfare.forms import (
    AssignCommitteeForm,
    ClaimDecisionForm,
    DisburseWelfareClaimForm,
    InterimCommitteeForm,
    MonthlyWelfarePaymentForm,
    RecordWelfareRefundForm,
    WelfareClaimForm,
)
from welfare.models import (
    InterimWelfareCommittee,
    InterimWelfareCommitteeMember,
    WelfareClaim,
    WelfareClaimStatus,
    WelfareEventType,
)
from welfare.services import (
    approve_welfare_claim,
    assign_interim_committee_to_claim,
    can_approve_welfare_claim,
    disburse_welfare_claim,
    dissolve_interim_welfare_committee,
    form_interim_welfare_committee,
    get_all_welfare_benefit_rates,
    get_welfare_fund_balance_report,
    record_monthly_welfare_contribution,
    record_welfare_refund,
    reject_welfare_claim,
    submit_welfare_claim,
)


def _can_view_all_welfare_claims(user) -> bool:
    return has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS) or has_role_permission(
        user, PermissionCode.MANAGE_WELFARE
    )


def _can_view_claim(user, claim: WelfareClaim) -> bool:
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if _can_view_all_welfare_claims(user):
        return True
    user_member = getattr(user, "member_profile", None)
    if user_member is None:
        return False
    if claim.member_id == user_member.pk:
        return True
    if claim.interim_committee_id:
        return InterimWelfareCommitteeMember.objects.filter(
            committee_id=claim.interim_committee_id,
            member_id=user_member.pk,
        ).exists()
    return False


# =============================================================================
# 1. Welfare Dashboard & Monthly Ksh 1,500 Collection
# =============================================================================


class WelfareDashboardView(LoginRequiredMixin, TemplateView):
    """Main Welfare hub: benefit schedule, live fund summary, claims register & committees."""

    template_name = "welfare/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        can_view_all = _can_view_all_welfare_claims(user)

        claims_qs = WelfareClaim.objects.select_related(
            "member", "interim_committee", "approved_by", "disbursed_by"
        )
        if not can_view_all:
            user_member = getattr(user, "member_profile", None)
            if user_member is not None:
                committee_ids = InterimWelfareCommitteeMember.objects.filter(
                    member=user_member
                ).values_list("committee_id", flat=True)
                claims_qs = claims_qs.filter(
                    Q(member=user_member) | Q(interim_committee_id__in=committee_ids)
                )
            else:
                claims_qs = claims_qs.none()

        status_filter = self.request.GET.get("status", "").strip()
        event_filter = self.request.GET.get("event_type", "").strip()
        if status_filter in WelfareClaimStatus.values:
            claims_qs = claims_qs.filter(status=status_filter)
        if event_filter in WelfareEventType.values:
            claims_qs = claims_qs.filter(event_type=event_filter)

        report = get_welfare_fund_balance_report()
        active_committees = InterimWelfareCommittee.objects.filter(
            is_active=True
        ).prefetch_related("memberships__member")

        context["page_title"] = "Welfare Management"
        context["active_nav"] = "welfare"
        context["report"] = report
        context["benefit_rates"] = get_all_welfare_benefit_rates()
        context["claims"] = claims_qs[:50]
        context["active_committees"] = active_committees
        context["status_choices"] = WelfareClaimStatus.choices
        context["event_choices"] = WelfareEventType.choices
        context["current_status"] = status_filter
        context["current_event"] = event_filter
        context["can_view_report"] = has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS)
        context["can_record_money"] = can_record_money(user)
        context["can_form_welfare_committee"] = can_form_welfare_committee(user)
        context["can_submit_claim"] = (
            has_role_permission(user, PermissionCode.MANAGE_WELFARE)
            or getattr(user, "member_profile", None) is not None
        )
        return context


class RecordMonthlyWelfareView(RolePermissionRequiredMixin, FormView):
    """Treasurer-only quick recording of a member's monthly Ksh 1,500 welfare levy."""

    template_name = "welfare/monthly_welfare_form.html"
    form_class = MonthlyWelfarePaymentForm
    required_permission = PermissionCode.RECORD_MONEY

    def get_initial(self):
        initial = super().get_initial()
        member_id = self.request.GET.get("member")
        if member_id and member_id.isdigit():
            initial["member"] = int(member_id)
        return initial

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            receipt = record_monthly_welfare_contribution(
                member=cd["member"],
                recorded_by=self.request.user,
                year=cd["year"],
                month=cd["month"],
                amount=cd["amount"],
                payment_date=cd["payment_date"],
                payment_method=cd["payment_method"],
                payment_reference=cd["payment_reference"],
                notes=cd["notes"],
                custom_receipt_number=cd.get("original_receipt_number", ""),
                is_backdated=bool(cd.get("is_backdated")),
                backdate_reason=cd.get("backdate_reason", ""),
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Monthly welfare contribution of Ksh {receipt.total_amount:,.2f} recorded "
            f"for {cd['member'].full_name} (Receipt {receipt.receipt_number}).",
        )
        return redirect("contributions:receipt_detail", pk=receipt.pk)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Record Monthly Welfare Contribution"
        context["active_nav"] = "welfare"
        return context


# =============================================================================
# 2. Welfare Claims: Submit, Inspect, Assign Committee, Approve/Reject, Disburse, Refund
# =============================================================================


class WelfareClaimCreateView(LoginRequiredMixin, FormView):
    """Submit a new welfare claim (member for self, or Chairperson/Treasurer/Secretary for any member)."""

    template_name = "welfare/claim_form.html"
    form_class = WelfareClaimForm

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        is_officer = has_role_permission(request.user, PermissionCode.MANAGE_WELFARE)
        user_member = getattr(request.user, "member_profile", None)
        if not is_officer and user_member is None:
            raise PermissionDenied(
                "You must be a linked group member or a welfare officer to submit a welfare claim."
            )
        self._locked_member = None if is_officer else user_member
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["locked_member"] = self._locked_member
        kwargs["allow_committee_assignment"] = can_form_welfare_committee(self.request.user)
        return kwargs

    def form_valid(self, form):
        cd = form.cleaned_data
        target_member = self._locked_member or cd["member"]
        try:
            claim = submit_welfare_claim(
                member=target_member,
                event_type=cd["event_type"],
                beneficiary_name=cd["beneficiary_name"],
                beneficiary_relationship=cd.get("beneficiary_relationship", ""),
                event_date=cd["event_date"],
                hospital_or_facility=cd.get("hospital_or_facility", ""),
                supporting_document=cd.get("supporting_document"),
                description=cd["description"],
                interim_committee=cd.get("interim_committee"),
                submitted_by=self.request.user,
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Welfare claim {claim.claim_number} submitted for {claim.member.full_name} "
            f"(Entitled: Ksh {claim.entitled_amount:,.2f}).",
        )
        return redirect(claim.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Submit Welfare Claim"
        context["active_nav"] = "welfare"
        context["benefit_rates"] = get_all_welfare_benefit_rates()
        return context


class WelfareClaimDetailView(LoginRequiredMixin, DetailView):
    """Full dossier for a welfare claim: committee assignment, approval, payout & refund history."""

    model = WelfareClaim
    template_name = "welfare/claim_detail.html"
    context_object_name = "claim"

    def get_queryset(self):
        return WelfareClaim.objects.select_related(
            "member",
            "interim_committee",
            "submitted_by",
            "approved_by",
            "rejected_by",
            "disbursed_by",
            "payout_ledger_entry",
        ).prefetch_related(
            "refunds__payer_member",
            "refunds__received_by",
            "interim_committee__memberships__member",
        )

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.object = self.get_object()
        if not _can_view_claim(request.user, self.object):
            raise PermissionDenied("You do not have permission to view this welfare claim.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        claim = self.object
        user = self.request.user
        context["page_title"] = f"Welfare Claim — {claim.claim_number}"
        context["active_nav"] = "welfare"
        context["can_assign_committee"] = can_form_welfare_committee(user)
        context["can_approve_claim"] = can_approve_welfare_claim(user, claim)
        context["can_record_money"] = can_record_money(user)
        context["assign_committee_form"] = AssignCommitteeForm(
            initial={"interim_committee": claim.interim_committee_id}
        )
        context["decision_form"] = ClaimDecisionForm()
        context["disburse_form"] = DisburseWelfareClaimForm()
        return context


class AssignCommitteeView(RolePermissionRequiredMixin, View):
    """Chairperson-only POST action to assign an active Interim Welfare Committee to a claim."""

    required_permission = PermissionCode.FORM_WELFARE_COMMITTEE

    def post(self, request, pk):
        claim = get_object_or_404(WelfareClaim, pk=pk)
        form = AssignCommitteeForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please choose a valid active Interim Welfare Committee.")
            return redirect(claim.get_absolute_url())
        try:
            assign_interim_committee_to_claim(
                claim=claim,
                committee=form.cleaned_data["interim_committee"],
                assigned_by=request.user,
            )
            messages.success(
                request,
                f"Assigned '{form.cleaned_data['interim_committee'].name}' to review {claim.claim_number}.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(claim.get_absolute_url())


class WelfareClaimDecisionView(LoginRequiredMixin, View):
    """Approve or reject a submitted/under-review welfare claim (Chair, Secretary, or assigned committee)."""

    def post(self, request, pk):
        claim = get_object_or_404(WelfareClaim, pk=pk)
        if not can_approve_welfare_claim(request.user, claim):
            raise PermissionDenied(
                "Only the Chairperson, Secretary, or an assigned Interim Welfare Committee member may decide claims."
            )
        form = ClaimDecisionForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Invalid decision submission.")
            return redirect(claim.get_absolute_url())

        decision = form.cleaned_data["decision"]
        notes = form.cleaned_data.get("notes", "")
        try:
            if decision == "APPROVE":
                approve_welfare_claim(
                    claim=claim,
                    approved_by=request.user,
                    approval_notes=notes,
                )
                messages.success(
                    request,
                    f"Claim {claim.claim_number} approved for Treasurer payout "
                    f"(Ksh {claim.entitled_amount:,.2f}).",
                )
            else:
                reject_welfare_claim(
                    claim=claim,
                    rejected_by=request.user,
                    rejection_reason=notes,
                )
                messages.warning(request, f"Claim {claim.claim_number} has been rejected.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(claim.get_absolute_url())


class DisburseWelfareClaimView(RolePermissionRequiredMixin, View):
    """Treasurer-only POST action to disburse an approved welfare claim and post to ledger."""

    required_permission = PermissionCode.RECORD_MONEY

    def post(self, request, pk):
        claim = get_object_or_404(WelfareClaim, pk=pk)
        form = DisburseWelfareClaimForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Please check the payout date and payment method.")
            return redirect(claim.get_absolute_url())

        cd = form.cleaned_data
        try:
            disburse_welfare_claim(
                claim=claim,
                disbursed_by=request.user,
                disbursed_date=cd["disbursed_date"],
                payout_method=cd["payout_method"],
                payout_reference=cd["payout_reference"],
            )
            messages.success(
                request,
                f"Welfare payout of Ksh {claim.disbursed_amount:,.2f} disbursed for "
                f"{claim.claim_number}. Refund tracking is now active.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(claim.get_absolute_url())


class RecordWelfareRefundView(RolePermissionRequiredMixin, FormView):
    """Treasurer-only form view to record a welfare advance refund installment."""

    template_name = "welfare/refund_form.html"
    form_class = RecordWelfareRefundForm
    required_permission = PermissionCode.RECORD_MONEY

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not self.has_permission():
            raise PermissionDenied(
                "Only the Treasurer is permitted to receive welfare refunds."
            )
        self.claim = get_object_or_404(
            WelfareClaim.objects.select_related("member"), pk=kwargs["pk"]
        )
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["claim"] = self.claim
        return kwargs

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            refund = record_welfare_refund(
                claim=self.claim,
                amount=cd["amount"],
                received_by=self.request.user,
                payer_member=cd["payer_member"],
                refund_date=cd["refund_date"],
                payment_method=cd["payment_method"],
                payment_reference=cd["payment_reference"],
                notes=cd["notes"],
                custom_receipt_number=cd.get("original_receipt_number", ""),
                is_backdated=bool(cd.get("is_backdated")),
                backdate_reason=cd.get("backdate_reason", ""),
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Welfare refund {refund.receipt_number} of Ksh {refund.amount:,.2f} recorded. "
            f"Remaining advance balance: Ksh {self.claim.refund_balance_outstanding:,.2f}.",
        )
        return redirect(self.claim.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["claim"] = self.claim
        context["page_title"] = f"Record Welfare Refund — {self.claim.claim_number}"
        context["active_nav"] = "welfare"
        return context


# =============================================================================
# 3. Interim Welfare Committees (Constituted & Dissolved Strictly by Chairperson)
# =============================================================================


class CommitteeListView(LoginRequiredMixin, ListView):
    """List all active and historical Interim Welfare Committees."""

    model = InterimWelfareCommittee
    template_name = "welfare/committee_list.html"
    context_object_name = "committees"
    paginate_by = 20

    def get_queryset(self):
        return InterimWelfareCommittee.objects.select_related("formed_by").prefetch_related(
            "memberships__member", "claims"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Interim Welfare Committees"
        context["active_nav"] = "welfare"
        context["can_form_welfare_committee"] = can_form_welfare_committee(self.request.user)
        return context


class CommitteeCreateView(RolePermissionRequiredMixin, FormView):
    """Chairperson-only form to constitute a new Interim Welfare Committee."""

    template_name = "welfare/committee_form.html"
    form_class = InterimCommitteeForm
    required_permission = PermissionCode.FORM_WELFARE_COMMITTEE

    def form_valid(self, form):
        cd = form.cleaned_data
        try:
            committee = form_interim_welfare_committee(
                name=cd["name"],
                mandate=cd.get("mandate", ""),
                formed_date=cd["formed_date"],
                formed_by=self.request.user,
                members_with_roles=form.get_members_with_roles(),
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
            return self.form_invalid(form)

        messages.success(
            self.request,
            f"Interim Welfare Committee '{committee.name}' ({committee.committee_code}) formed.",
        )
        return redirect(committee.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Form Interim Welfare Committee"
        context["active_nav"] = "welfare"
        return context


class CommitteeDetailView(LoginRequiredMixin, DetailView):
    """View an Interim Welfare Committee, its appointed members, and assigned claims."""

    model = InterimWelfareCommittee
    template_name = "welfare/committee_detail.html"
    context_object_name = "committee"

    def get_queryset(self):
        return InterimWelfareCommittee.objects.select_related("formed_by").prefetch_related(
            "memberships__member", "claims__member"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Interim Committee — {self.object.committee_code}"
        context["active_nav"] = "welfare"
        context["can_form_welfare_committee"] = can_form_welfare_committee(self.request.user)
        return context


class CommitteeDissolveView(RolePermissionRequiredMixin, View):
    """Chairperson-only POST action to dissolve an active Interim Welfare Committee."""

    required_permission = PermissionCode.FORM_WELFARE_COMMITTEE

    def post(self, request, pk):
        committee = get_object_or_404(InterimWelfareCommittee, pk=pk)
        try:
            dissolve_interim_welfare_committee(
                committee=committee,
                dissolved_by=request.user,
            )
            messages.success(
                request,
                f"Interim Welfare Committee '{committee.name}' ({committee.committee_code}) dissolved.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(committee.get_absolute_url())


# =============================================================================
# 4. Printable Welfare Fund Balance Report
# =============================================================================


class WelfareFundReportView(RolePermissionRequiredMixin, TemplateView):
    """Printable Welfare Fund Balance & Reconciliation Report (Officers & Auditors)."""

    template_name = "welfare/fund_report.html"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        as_of_str = self.request.GET.get("as_of", "").strip()
        as_of_date = None
        if as_of_str:
            try:
                as_of_date = date.fromisoformat(as_of_str)
            except ValueError:
                as_of_date = None

        report = get_welfare_fund_balance_report(as_of_date=as_of_date)
        past_due_welfare_rows = [
            w
            for w in WelfareContribution.objects.select_related("member")
            .filter(due_date__lt=report["as_of_date"])
            .order_by("member__member_number", "-year", "-month")
            if w.arrears_amount > 0
        ]

        context["page_title"] = "Welfare Fund Balance Report"
        context["active_nav"] = "welfare"
        context["report"] = report
        context["as_of_input"] = report["as_of_date"].isoformat()
        context["past_due_welfare_rows"] = past_due_welfare_rows
        context["can_record_money"] = can_record_money(self.request.user)
        return context
