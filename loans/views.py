"""Views for the complete loan approval workflow, notifications, disbursement, repayments & statements."""

from decimal import Decimal
import json

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, FormView, ListView

from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    can_record_money,
    can_view_member_statement,
    has_role_permission,
)
from contributions.models import PaymentMethod
from loans.forms import (
    CollateralVerificationForm,
    LoanApplicationForm,
    LoanCollateralForm,
    LoanDisbursementForm,
    LoanRepaymentForm,
    LoanVoteForm,
)
from loans.models import (
    LoanApplication,
    LoanCollateral,
    LoanStatus,
    LoanType,
)
from loans.services import (
    activate_loan,
    assess_late_loan_penalties,
    cast_loan_approval_vote,
    create_loan_application,
    disburse_loan,
    get_approval_progress,
    get_group_loan_portfolio_totals,
    get_member_loan_summary,
    open_loan_voting,
    record_loan_repayment,
    submit_loan_application,
    verify_collateral,
)
from members.models import Member, MemberStatus


class LoanListView(LoginRequiredMixin, ListView):
    """Searchable, sortable, HTMX-enabled loan portfolio & open voting applications."""

    model = LoanApplication
    template_name = "loans/loan_list.html"
    partial_template_name = "loans/_loan_table.html"
    context_object_name = "loans"
    paginate_by = 20

    ALLOWED_SORTS = {
        "loan_number": "loan_number",
        "-loan_number": "-loan_number",
        "application_date": "application_date",
        "-application_date": "-application_date",
        "approved_amount": "approved_amount",
        "-approved_amount": "-approved_amount",
        "status": "status",
        "-status": "-status",
    }

    def get_template_names(self):
        if self.request.headers.get("HX-Request") == "true":
            return [self.partial_template_name]
        return [self.template_name]

    def get_queryset(self):
        user = self.request.user
        zero = Decimal("0.00")
        qs = (
            LoanApplication.objects.select_related("member")
            .only(
                "id",
                "loan_number",
                "loan_type",
                "is_top_up",
                "application_date",
                "approved_amount",
                "tenure_months",
                "interest_rate_pct",
                "status",
                "member__id",
                "member__full_name",
                "member__member_number",
            )
            .annotate(
                _ann_inst_count=Count("installments"),
                _ann_principal_due=Coalesce(Sum("installments__principal_due"), zero),
                _ann_interest_due=Coalesce(Sum("installments__interest_due"), zero),
                _ann_penalty_accrued=Coalesce(Sum("installments__penalty_accrued"), zero),
                _ann_principal_paid=Coalesce(Sum("installments__principal_paid"), zero),
                _ann_interest_paid=Coalesce(Sum("installments__interest_paid"), zero),
                _ann_penalty_paid=Coalesce(Sum("installments__penalty_paid"), zero),
            )
        )

        # Ordinary members see their own loans plus any VOTING loans requiring their vote
        if not has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS):
            member_profile = getattr(user, "member_profile", None)
            if member_profile is not None:
                qs = qs.filter(
                    Q(member=member_profile) | Q(status=LoanStatus.VOTING)
                )
            else:
                qs = qs.filter(status=LoanStatus.VOTING)

        loan_type = self.request.GET.get("loan_type", "").strip()
        status = self.request.GET.get("status", "").strip()
        query = self.request.GET.get("q", "").strip()
        sort = self.request.GET.get("sort", "-application_date").strip()

        if loan_type in LoanType.values:
            qs = qs.filter(loan_type=loan_type)
        if status in LoanStatus.values:
            qs = qs.filter(status=status)
        if query:
            qs = qs.filter(
                Q(loan_number__icontains=query)
                | Q(member__member_number__icontains=query)
                | Q(member__full_name__icontains=query)
                | Q(purpose__icontains=query)
            )
        order_field = self.ALLOWED_SORTS.get(sort, "-application_date")
        return qs.order_by(order_field, "-id")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        context["page_title"] = "Loans & Collateral"
        context["active_nav"] = "loans"
        context["loan_type_choices"] = LoanType.choices
        context["status_choices"] = LoanStatus.choices
        context["current_loan_type"] = self.request.GET.get("loan_type", "").strip()
        context["current_status"] = self.request.GET.get("status", "").strip()
        context["current_query"] = self.request.GET.get("q", "").strip()
        context["current_sort"] = self.request.GET.get("sort", "-application_date").strip()
        context["can_record_money"] = can_record_money(user)
        context["can_view_all"] = has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS)
        if context["can_view_all"] and self.request.headers.get("HX-Request") != "true":
            context["portfolio_totals"] = get_group_loan_portfolio_totals()
        return context


class LoanApplyView(LoginRequiredMixin, FormView):
    """Create a loan application either as DRAFT or immediately Submitted -> Voting."""

    template_name = "loans/loan_apply.html"
    form_class = LoanApplicationForm

    def _get_locked_member(self):
        user = self.request.user
        if has_role_permission(user, PermissionCode.MANAGE_LOANS):
            return None
        member_profile = getattr(user, "member_profile", None)
        if member_profile is None:
            raise PermissionDenied(
                "Your account must be linked to an Active Member profile to apply for a loan."
            )
        return member_profile

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["locked_member"] = self._get_locked_member()
        return kwargs

    def get_initial(self):
        initial = super().get_initial()
        member_id = self.request.GET.get("member")
        if member_id and member_id.isdigit() and self._get_locked_member() is None:
            initial["member"] = int(member_id)
        return initial

    def form_valid(self, form):
        data = form.cleaned_data
        loan_type = data["loan_type"]
        save_as_draft = self.request.POST.get("action") == "draft"
        chosen_method = (
            data.get("reducing_balance_method")
            if loan_type in {LoanType.LONG_TERM_UNSECURED, LoanType.LONG_TERM_SECURED}
            else None
        )
        try:
            loan = create_loan_application(
                member=data["member"],
                loan_type=loan_type,
                requested_amount=data["requested_amount"],
                tenure_months=data["tenure_months"],
                purpose=data["purpose"],
                created_by=self.request.user,
                application_date=data["application_date"],
                previous_loan=data.get("previous_loan"),
                interest_method=chosen_method,
                application_form_document=data.get("application_form_document"),
                save_as_draft=save_as_draft,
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

        if save_as_draft:
            messages.success(
                self.request,
                f"Loan {loan.loan_number} saved as DRAFT. Submit it when ready to open member voting.",
            )
        else:
            messages.success(
                self.request,
                (
                    f"Loan {loan.loan_number} submitted and opened for member VOTING "
                    f"(eligible voting members have been notified)."
                ),
            )

        if loan.requires_collateral:
            messages.info(
                self.request,
                "Please upload collateral (Vehicle Logbook or Land Title Deed) and the Lawyer's Written Oath.",
            )
            return redirect("loans:collateral_add", pk=loan.pk)
        return redirect(loan.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Apply for Loan"
        context["active_nav"] = "loans"
        locked = self._get_locked_member()
        if locked is not None:
            context["member_loan_summary"] = get_member_loan_summary(locked)
        return context


class LoanDetailView(LoginRequiredMixin, DetailView):
    """Loan dossier with full lifecycle timeline, voting, collateral, ledger-linked disbursement & repayments."""

    model = LoanApplication
    template_name = "loans/loan_detail.html"
    context_object_name = "loan"

    def get_queryset(self):
        return LoanApplication.objects.select_related(
            "member",
            "previous_loan",
            "disbursed_by",
            "disbursement_ledger_entry",
            "processing_fee_ledger_entry",
            "created_by",
        ).prefetch_related(
            "collaterals",
            "approval_votes__voter",
            "status_history__changed_by",
            "installments",
            "repayments__recorded_by",
            "repayments__ledger_entry",
            "penalty_logs",
        )

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.object = self.get_object()
        user_member = getattr(request.user, "member_profile", None)
        can_vote_view = (
            self.object.status == LoanStatus.VOTING
            and user_member is not None
            and user_member.status == MemberStatus.ACTIVE
        )
        if not (can_view_member_statement(request.user, self.object.member) or can_vote_view):
            raise PermissionDenied("You do not have permission to view this loan record.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        loan = self.object
        user = self.request.user
        user_member = getattr(user, "member_profile", None)
        is_owner = user_member is not None and user_member.pk == loan.member_id
        is_loan_officer = has_role_permission(user, PermissionCode.MANAGE_LOANS)

        context["page_title"] = f"Loan {loan.loan_number}"
        context["active_nav"] = "loans"
        context["approval_progress"] = get_approval_progress(loan)
        context["can_record_money"] = can_record_money(user)
        context["can_verify_collateral"] = is_loan_officer
        context["can_submit_draft"] = loan.status == LoanStatus.DRAFT and (is_owner or is_loan_officer)
        context["can_open_voting"] = loan.status == LoanStatus.SUBMITTED and (is_owner or is_loan_officer)
        context["can_upload_collateral"] = (
            loan.requires_collateral
            and loan.status in {LoanStatus.DRAFT, LoanStatus.SUBMITTED, LoanStatus.VOTING, LoanStatus.APPROVED}
            and (is_loan_officer or is_owner)
        )
        context["is_borrower_excluded"] = loan.excludes_borrower_from_voting and is_owner
        context["can_vote"] = (
            loan.status == LoanStatus.VOTING
            and user_member is not None
            and user_member.status == MemberStatus.ACTIVE
            and not (loan.excludes_borrower_from_voting and is_owner)
        )
        context["vote_form"] = LoanVoteForm()
        context["verify_form"] = CollateralVerificationForm()
        context["disburse_form"] = LoanDisbursementForm()
        context["installments"] = loan.installments.all().order_by("installment_number")
        context["repayments"] = loan.repayments.all()
        context["penalty_logs"] = loan.penalty_logs.all()
        context["status_history"] = loan.status_history.all()
        return context


class LoanSubmitView(LoginRequiredMixin, View):
    """Submit a DRAFT loan (`DRAFT -> SUBMITTED -> VOTING`) and notify eligible voting members."""

    def post(self, request, pk, *args, **kwargs):
        loan = get_object_or_404(LoanApplication, pk=pk)
        user_member = getattr(request.user, "member_profile", None)
        is_owner = user_member is not None and user_member.pk == loan.member_id
        if not (is_owner or has_role_permission(request.user, PermissionCode.MANAGE_LOANS)):
            raise PermissionDenied("You do not have permission to submit this draft loan.")
        try:
            submit_loan_application(loan=loan, submitted_by=request.user, open_voting=True)
            messages.success(
                request,
                f"Loan {loan.loan_number} submitted and opened for VOTING. Members have been notified.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(loan.get_absolute_url())


class LoanOpenVotingView(LoginRequiredMixin, View):
    """Move a SUBMITTED loan into VOTING and notify eligible members."""

    def post(self, request, pk, *args, **kwargs):
        loan = get_object_or_404(LoanApplication, pk=pk)
        user_member = getattr(request.user, "member_profile", None)
        is_owner = user_member is not None and user_member.pk == loan.member_id
        if not (is_owner or has_role_permission(request.user, PermissionCode.MANAGE_LOANS)):
            raise PermissionDenied("You do not have permission to open voting on this loan.")
        try:
            open_loan_voting(loan=loan, opened_by=request.user)
            messages.success(
                request,
                f"Voting opened on {loan.loan_number}. Eligible voting members have been notified.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(loan.get_absolute_url())


class LoanCollateralCreateView(LoginRequiredMixin, FormView):
    """Upload collateral (logbook / land title deed) and lawyer's written oath for a secured loan."""

    template_name = "loans/collateral_form.html"
    form_class = LoanCollateralForm

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.loan = get_object_or_404(LoanApplication.objects.select_related("member"), pk=self.kwargs["pk"])
        user_member = getattr(request.user, "member_profile", None)
        is_owner = user_member is not None and user_member.pk == self.loan.member_id
        if not (is_owner or has_role_permission(request.user, PermissionCode.MANAGE_LOANS)):
            raise PermissionDenied("You do not have permission to attach collateral to this loan.")
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        collateral = form.save(commit=False)
        collateral.loan = self.loan
        collateral.save()
        messages.success(
            self.request,
            f"Collateral ({collateral.get_collateral_type_display()} — {collateral.document_number}) "
            f"and Lawyer's Written Oath uploaded for verification.",
        )
        return redirect(self.loan.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["loan"] = self.loan
        context["page_title"] = f"Upload Collateral — {self.loan.loan_number}"
        context["active_nav"] = "loans"
        return context


class LoanCollateralVerifyView(RolePermissionRequiredMixin, View):
    """Verify or reject collateral + lawyer's oath (Chairperson, Secretary, Treasurer)."""

    required_permission = PermissionCode.MANAGE_LOANS

    def post(self, request, pk, col_pk, *args, **kwargs):
        loan = get_object_or_404(LoanApplication, pk=pk)
        collateral = get_object_or_404(LoanCollateral, pk=col_pk, loan=loan)
        form = CollateralVerificationForm(request.POST)
        if form.is_valid():
            try:
                verify_collateral(
                    collateral=collateral,
                    verified_by=request.user,
                    status=form.cleaned_data["verification_status"],
                    notes=form.cleaned_data["verification_notes"],
                )
                messages.success(
                    request,
                    f"Collateral {collateral.document_number} marked {collateral.get_verification_status_display()}.",
                )
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
        return redirect(loan.get_absolute_url())


class LoanVoteView(LoginRequiredMixin, View):
    """Cast an active member's timestamped Approve/Reject vote with optional HTMX inline update."""

    def post(self, request, pk, *args, **kwargs):
        loan = get_object_or_404(
            LoanApplication.objects.select_related("member").prefetch_related("approval_votes__voter"),
            pk=pk,
        )
        voter = getattr(request.user, "member_profile", None)
        if voter is None:
            raise PermissionDenied("Only linked Active Members may vote on loan applications.")

        form = LoanVoteForm(request.POST)
        toast_msg = "Please select a valid vote decision."
        toast_level = "warning"
        if form.is_valid():
            try:
                cast_loan_approval_vote(
                    loan=loan,
                    voter=voter,
                    decision=form.cleaned_data["decision"],
                    comment=form.cleaned_data["comment"],
                    actor=request.user,
                )
                toast_msg = "Your loan approval vote has been recorded."
                toast_level = "success"
                if request.headers.get("HX-Request") != "true":
                    messages.success(request, toast_msg)
            except ValidationError as exc:
                toast_msg = "; ".join(exc.messages)
                toast_level = "danger"
                if request.headers.get("HX-Request") != "true":
                    messages.error(request, toast_msg)

        if request.headers.get("HX-Request") == "true":
            loan.refresh_from_db()
            is_owner = voter.pk == loan.member_id
            response = render(
                request,
                "loans/_voting_panel.html",
                {
                    "loan": loan,
                    "approval_progress": get_approval_progress(loan),
                    "is_borrower_excluded": loan.excludes_borrower_from_voting and is_owner,
                    "can_vote": (
                        loan.status == LoanStatus.VOTING
                        and voter.status == MemberStatus.ACTIVE
                        and not (loan.excludes_borrower_from_voting and is_owner)
                    ),
                    "can_record_money": can_record_money(request.user),
                    "vote_form": LoanVoteForm(),
                    "disburse_form": LoanDisbursementForm(),
                },
            )
            response["HX-Trigger"] = json.dumps(
                {"g10:toast": {"message": toast_msg, "level": toast_level}}
            )
            return response
        return redirect(loan.get_absolute_url())


class LoanDisburseView(RolePermissionRequiredMixin, View):
    """Strictly Treasurer-only view to disburse an approved loan and post ledger entries."""

    required_permission = PermissionCode.RECORD_MONEY

    def post(self, request, pk, *args, **kwargs):
        loan = get_object_or_404(LoanApplication, pk=pk)
        form = LoanDisbursementForm(request.POST)
        if form.is_valid():
            disb_date = form.cleaned_data["disbursement_date"]
            method = form.cleaned_data["payment_method"]
            ref = form.cleaned_data["payment_reference"]
            activate_now = form.cleaned_data["activate_immediately"]
        else:
            disb_date = timezone.localdate()
            method = PaymentMethod.EFT
            ref = ""
            activate_now = True

        try:
            disburse_loan(
                loan=loan,
                disbursed_by=request.user,
                disbursement_date=disb_date,
                payment_method=method,
                payment_reference=ref,
                activate_immediately=activate_now,
            )
            messages.success(
                request,
                (
                    f"Disbursed {loan.loan_number} and posted to Member Ledger "
                    f"(Net cash: Ksh {loan.net_disbursed_amount:,.2f}, "
                    f"Fee: Ksh {loan.processing_fee_amount:,.2f}, Offset: Ksh {loan.offset_amount:,.2f})."
                ),
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(loan.get_absolute_url())


class LoanActivateView(RolePermissionRequiredMixin, View):
    """Strictly Treasurer-only view to activate a DISBURSED loan into ACTIVE repayment."""

    required_permission = PermissionCode.RECORD_MONEY

    def post(self, request, pk, *args, **kwargs):
        loan = get_object_or_404(LoanApplication, pk=pk)
        try:
            activate_loan(loan=loan, activated_by=request.user)
            messages.success(request, f"Loan {loan.loan_number} is now ACTIVE.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect(loan.get_absolute_url())


class LoanRepaymentCreateView(RolePermissionRequiredMixin, FormView):
    """Strictly Treasurer-only view to record loan repayments linked to ledger."""

    template_name = "loans/repayment_form.html"
    form_class = LoanRepaymentForm
    required_permission = PermissionCode.RECORD_MONEY

    def dispatch(self, request, *args, **kwargs):
        self.loan = get_object_or_404(LoanApplication.objects.select_related("member"), pk=self.kwargs["pk"])
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        data = form.cleaned_data
        try:
            repayment = record_loan_repayment(
                loan=self.loan,
                amount=data["amount"],
                recorded_by=self.request.user,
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
            (
                f"Recorded repayment {repayment.receipt_number} (Ksh {repayment.total_amount:,.2f} — "
                f"Penalty: {repayment.penalty_portion:,.2f}, Interest: {repayment.interest_portion:,.2f}, "
                f"Principal: {repayment.principal_portion:,.2f})."
            ),
        )
        return redirect(self.loan.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["loan"] = self.loan
        context["page_title"] = f"Record Repayment — {self.loan.loan_number}"
        context["active_nav"] = "loans"
        return context


class AssessLoanPenaltiesView(RolePermissionRequiredMixin, View):
    """Strictly Treasurer-only POST endpoint to compute 5% compounded monthly late penalties."""

    required_permission = PermissionCode.RECORD_MONEY

    def post(self, request, *args, **kwargs):
        loan_id = request.POST.get("loan_id")
        target_loan = get_object_or_404(LoanApplication, pk=loan_id) if loan_id else None
        result = assess_late_loan_penalties(loan=target_loan, recorded_by=request.user)
        messages.success(
            request,
            (
                f"Late penalty check complete: {result['penalties_created']} compounded penalty "
                f"entry(ies) added totaling Ksh {result['total_penalty_amount']:,.2f}; "
                f"{result['loans_marked_defaulted']} loan(s) marked DEFAULTED."
            ),
        )
        next_url = request.POST.get("next") or (
            target_loan.get_absolute_url() if target_loan else reverse("loans:list")
        )
        return redirect(next_url)


class MemberLoanStatementView(LoginRequiredMixin, DetailView):
    """Printable Loan Statement per Member."""

    model = Member
    template_name = "loans/member_loan_statement.html"
    context_object_name = "member"
    pk_url_kwarg = "member_pk"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.object = self.get_object()
        if not can_view_member_statement(request.user, self.object):
            raise PermissionDenied(
                "You do not have permission to view this member's loan statement."
            )
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        member = self.object
        summary = get_member_loan_summary(member)
        context["page_title"] = f"Loan Statement — {member.full_name}"
        context["active_nav"] = "loans"
        context["statement_date"] = timezone.localtime(timezone.now())
        context["summary"] = summary
        context["can_record_money"] = can_record_money(self.request.user)
        return context
