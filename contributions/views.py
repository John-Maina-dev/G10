"""Views for contributions overview, Treasurer receipts & PDF, member ledgers, and arrears."""

import calendar
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Case, DecimalField, F, Q, Sum, Value, When
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, FormView, ListView, TemplateView

from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    can_manage_members,
    can_record_money,
    can_view_member_statement,
    has_role_permission,
)
from contributions.forms import (
    ExcuseMonthlyShareForm,
    GenerateObligationsForm,
    MONTH_CHOICES,
    RecordContributionPaymentForm,
)
from contributions.models import (
    ContributionReceipt,
    MemberLedgerEntry,
    MembershipDefaultFlag,
    MonthlyShareContribution,
    SHARE_CAPITAL_ENTRY_TYPES,
    WelfareContribution,
)
from contributions.pdf import render_receipt_pdf
from contributions.services import (
    ensure_entry_share_schedule,
    ensure_monthly_obligations,
    excuse_monthly_share_obligation,
    get_group_contributions_totals,
    get_member_contributions_summary,
    process_month_end_defaults,
    record_contribution_payment,
    subtract_months,
)
from core.constants import ConstitutionKey
from core.services import get_int_setting
from members.models import Member, MemberStatus


class ContributionsOverviewView(LoginRequiredMixin, TemplateView):
    """
    Contributions dashboard.

    - Financial officers & Auditors see group totals and the monthly obligations table.
    - Ordinary members / Chief Whip see a personal summary linking to their own ledger.
    """

    template_name = "contributions/overview.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        today = timezone.localdate()

        try:
            year = int(self.request.GET.get("year") or today.year)
        except ValueError:
            year = today.year
        try:
            month = int(self.request.GET.get("month") or today.month)
            if not (1 <= month <= 12):
                month = today.month
        except ValueError:
            month = today.month

        can_view_all = has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS)
        context["page_title"] = "Shares & Contributions"
        context["active_nav"] = "contributions"
        context["can_view_all"] = can_view_all
        context["can_record_money"] = can_record_money(user)
        context["selected_year"] = year
        context["selected_month"] = month
        context["selected_period_label"] = f"{calendar.month_name[month]} {year}"
        context["month_choices"] = MONTH_CHOICES

        if can_view_all:
            zero = Decimal("0.00")
            money_field = DecimalField(max_digits=14, decimal_places=2)
            context["group_totals"] = get_group_contributions_totals(as_of_date=today)
            shares_by_member = {
                s.member_id: s
                for s in MonthlyShareContribution.objects.filter(year=year, month=month)
            }
            welfare_by_member = {
                w.member_id: w
                for w in WelfareContribution.objects.filter(year=year, month=month)
            }
            active_flags_by_member = {
                f.member_id: f for f in MembershipDefaultFlag.objects.filter(is_active=True)
            }
            backdate_months = get_int_setting(ConstitutionKey.LOAN_BACKDATE_MONTHS)
            cutoff_date = subtract_months(today, backdate_months)

            ledger_by_member = {
                row["member_id"]: row
                for row in MemberLedgerEntry.objects.filter(
                    entry_type__in=SHARE_CAPITAL_ENTRY_TYPES,
                    transaction_date__lte=today,
                )
                .values("member_id")
                .annotate(
                    total_shares=Coalesce(Sum("amount"), zero),
                    backdated_shares=Coalesce(
                        Sum("amount", filter=Q(transaction_date__lte=cutoff_date)),
                        zero,
                    ),
                )
            }
            share_arrears_by_member = {
                row["member_id"]: row["arrears"]
                for row in MonthlyShareContribution.objects.filter(due_date__lt=today)
                .values("member_id")
                .annotate(
                    arrears=Coalesce(
                        Sum(
                            Case(
                                When(
                                    valid_reason_excuse=False,
                                    amount_due__gt=F("amount_paid"),
                                    then=F("amount_due") - F("amount_paid"),
                                ),
                                default=Value(zero),
                                output_field=money_field,
                            )
                        ),
                        zero,
                    )
                    + Coalesce(
                        Sum(
                            Case(
                                When(
                                    penalty_amount__gt=F("penalty_paid"),
                                    then=F("penalty_amount") - F("penalty_paid"),
                                ),
                                default=Value(zero),
                                output_field=money_field,
                            )
                        ),
                        zero,
                    )
                )
            }
            welfare_arrears_by_member = {
                row["member_id"]: row["arrears"]
                for row in WelfareContribution.objects.filter(due_date__lt=today)
                .values("member_id")
                .annotate(
                    arrears=Coalesce(
                        Sum(
                            Case(
                                When(
                                    amount_due__gt=F("amount_paid"),
                                    then=F("amount_due") - F("amount_paid"),
                                ),
                                default=Value(zero),
                                output_field=money_field,
                            )
                        ),
                        zero,
                    )
                )
            }

            member_rows = []
            for m in (
                Member.objects.filter(status=MemberStatus.ACTIVE)
                .only("id", "member_number", "full_name", "status")
                .order_by("member_number")
            ):
                ldg = ledger_by_member.get(m.pk) or {}
                total_arr = share_arrears_by_member.get(m.pk, zero) + welfare_arrears_by_member.get(m.pk, zero)
                member_rows.append(
                    {
                        "member": m,
                        "monthly_share": shares_by_member.get(m.pk),
                        "welfare": welfare_by_member.get(m.pk),
                        "total_shares": ldg.get("total_shares", zero),
                        "backdated_shares": ldg.get("backdated_shares", zero),
                        "total_arrears": total_arr,
                        "active_flag": active_flags_by_member.get(m.pk),
                    }
                )
            context["member_rows"] = member_rows
            context["recent_receipts"] = ContributionReceipt.objects.select_related(
                "member", "issued_by"
            ).only(
                "id",
                "receipt_number",
                "receipt_date",
                "payment_method",
                "total_amount",
                "member__id",
                "member__full_name",
                "member__member_number",
                "issued_by__id",
                "issued_by__first_name",
                "issued_by__last_name",
                "issued_by__email",
            )[:8]
        else:
            member_profile = getattr(user, "member_profile", None)
            context["member_profile"] = member_profile
            if member_profile is not None:
                context["member_summary"] = get_member_contributions_summary(
                    member_profile, as_of_date=today
                )
                context["recent_receipts"] = ContributionReceipt.objects.filter(
                    member=member_profile
                ).select_related("issued_by")[:8]

        return context


class RecordContributionPaymentView(RolePermissionRequiredMixin, FormView):
    """Strictly Treasurer-only view to record payments and issue numbered PDF receipts."""

    template_name = "contributions/record_payment.html"
    form_class = RecordContributionPaymentForm
    required_permission = PermissionCode.RECORD_MONEY

    def get_initial(self):
        initial = super().get_initial()
        member_id = self.request.GET.get("member")
        if member_id and member_id.isdigit():
            initial["member"] = int(member_id)
        return initial

    def form_valid(self, form):
        data = form.cleaned_data
        try:
            receipt = record_contribution_payment(
                member=data["member"],
                recorded_by=self.request.user,
                payment_date=data["payment_date"],
                payment_method=data["payment_method"],
                payment_reference=data["payment_reference"],
                period_year=data["period_year"],
                period_month=data["period_month"],
                entry_share_amount=data["entry_share_amount"],
                monthly_share_amount=data["monthly_share_amount"],
                welfare_amount=data["welfare_amount"],
                penalty_amount=data["penalty_amount"],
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
                f"Receipt {receipt.receipt_number} issued for {receipt.member.full_name} "
                f"(Ksh {receipt.total_amount:,.2f})."
            ),
        )
        return redirect(receipt.get_absolute_url())

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Record Contribution Payment"
        context["active_nav"] = "contributions"
        return context


class GenerateMonthlyObligationsView(RolePermissionRequiredMixin, View):
    """Treasurer-only POST endpoint to generate monthly share & welfare obligations."""

    required_permission = PermissionCode.RECORD_MONEY

    def post(self, request, *args, **kwargs):
        form = GenerateObligationsForm(request.POST)
        if form.is_valid():
            year = form.cleaned_data["year"]
            month = form.cleaned_data["month"]
            s_created, w_created = ensure_monthly_obligations(year, month)
            messages.success(
                request,
                (
                    f"Generated {calendar.month_name[month]} {year} obligations: "
                    f"{s_created} share and {w_created} welfare record(s) created."
                ),
            )
            return redirect(f"{reverse('contributions:overview')}?year={year}&month={month}")
        messages.error(request, "Invalid year or month specified.")
        return redirect("contributions:overview")


class AssessDefaultsView(RolePermissionRequiredMixin, View):
    """Treasurer-only POST endpoint to apply after-month-end penalties & 3-month flags."""

    required_permission = PermissionCode.RECORD_MONEY

    def post(self, request, *args, **kwargs):
        summary = process_month_end_defaults(recorded_by=request.user)
        messages.success(
            request,
            (
                f"Month-end default check complete: {summary['penalties_applied']} default "
                f"penalty(ies) applied, {summary['active_default_flags']} active 3-month flag(s)."
            ),
        )
        next_url = request.POST.get("next") or reverse("contributions:arrears")
        return redirect(next_url)


class ReceiptListView(LoginRequiredMixin, ListView):
    """Searchable list of numbered Treasurer receipts (scoped to own receipts for Members)."""

    model = ContributionReceipt
    template_name = "contributions/receipt_list.html"
    context_object_name = "receipts"
    paginate_by = 20

    def get_queryset(self):
        user = self.request.user
        qs = ContributionReceipt.objects.select_related("member", "issued_by").all()

        if not has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS):
            member_profile = getattr(user, "member_profile", None)
            if member_profile is None:
                return qs.none()
            qs = qs.filter(member=member_profile)

        query = self.request.GET.get("q", "").strip()
        if query:
            qs = qs.filter(
                Q(receipt_number__icontains=query)
                | Q(member__member_number__icontains=query)
                | Q(member__full_name__icontains=query)
                | Q(payment_reference__icontains=query)
            )
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Treasurer Receipts"
        context["active_nav"] = "contributions"
        context["current_query"] = self.request.GET.get("q", "").strip()
        context["can_record_money"] = can_record_money(self.request.user)
        return context


class ReceiptDetailView(LoginRequiredMixin, DetailView):
    """Printable receipt summary page with direct link to download/print PDF."""

    model = ContributionReceipt
    template_name = "contributions/receipt_detail.html"
    context_object_name = "receipt"

    def get_queryset(self):
        return ContributionReceipt.objects.select_related("member", "issued_by").prefetch_related(
            "ledger_entries"
        )

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.object = self.get_object()
        if not can_view_member_statement(request.user, self.object.member):
            raise PermissionDenied("You do not have permission to view this receipt.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Receipt {self.object.receipt_number}"
        context["active_nav"] = "contributions"
        context["entries"] = self.object.ledger_entries.all().order_by("id")
        return context


class ReceiptPDFView(LoginRequiredMixin, View):
    """Stream a genuine numbered printable PDF Treasurer receipt."""

    def get(self, request, pk, *args, **kwargs):
        receipt = get_object_or_404(
            ContributionReceipt.objects.select_related("member", "issued_by").prefetch_related(
                "ledger_entries"
            ),
            pk=pk,
        )
        if not can_view_member_statement(request.user, receipt.member):
            raise PermissionDenied("You do not have permission to download this receipt.")

        pdf_bytes = render_receipt_pdf(receipt)
        disposition = "attachment" if request.GET.get("download") == "1" else "inline"
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = (
            f'{disposition}; filename="{receipt.receipt_number}.pdf"'
        )
        return response


class MemberLedgerView(LoginRequiredMixin, DetailView):
    """
    Per-member contribution ledger showing entry share installment schedule,
    monthly share/welfare obligations, arrears, 3-month backdated shares,
    active 3-month default flags, and chronological ledger entries.
    """

    model = Member
    template_name = "contributions/member_ledger.html"
    context_object_name = "member"
    pk_url_kwarg = "member_pk"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.object = self.get_object()
        if not can_view_member_statement(request.user, self.object):
            raise PermissionDenied(
                "You do not have permission to view this member's contribution ledger."
            )
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        member = self.object
        entry_account = ensure_entry_share_schedule(member)
        summary = get_member_contributions_summary(member)

        context["page_title"] = f"Contribution Ledger — {member.full_name}"
        context["active_nav"] = "contributions"
        context["summary"] = summary
        context["entry_account"] = entry_account
        context["entry_installments"] = entry_account.installments.all().order_by(
            "installment_number"
        )
        context["monthly_shares"] = MonthlyShareContribution.objects.filter(
            member=member
        ).order_by("-year", "-month")
        context["welfare_records"] = WelfareContribution.objects.filter(
            member=member
        ).order_by("-year", "-month")
        context["ledger_entries"] = MemberLedgerEntry.objects.filter(
            member=member
        ).select_related("receipt", "recorded_by")
        context["can_record_money"] = can_record_money(self.request.user)
        context["can_excuse"] = can_manage_members(self.request.user)
        return context


class ArrearsDashboardView(RolePermissionRequiredMixin, TemplateView):
    """Group-wide arrears tracker & automatic 3-month missed membership flags."""

    template_name = "contributions/arrears_dashboard.html"
    required_permission = PermissionCode.VIEW_ALL_STATEMENTS

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        today = timezone.localdate()

        context["page_title"] = "Arrears & 3-Month Default Flags"
        context["active_nav"] = "contributions"
        context["can_record_money"] = can_record_money(self.request.user)
        context["group_totals"] = get_group_contributions_totals(as_of_date=today)
        context["active_flags"] = MembershipDefaultFlag.objects.filter(
            is_active=True
        ).select_related("member")

        arrears_rows = []
        for member in Member.objects.all().order_by("member_number"):
            summary = get_member_contributions_summary(member, as_of_date=today)
            if (
                summary["total_arrears"] > Decimal("0.00")
                or summary["entry_share_balance"] > Decimal("0.00")
                or summary["active_default_flag"] is not None
            ):
                arrears_rows.append({"member": member, "summary": summary})

        context["arrears_rows"] = arrears_rows
        return context


class ExcuseMonthlyShareView(RolePermissionRequiredMixin, FormView):
    """Record an approved valid reason excusing a member's missed monthly share."""

    template_name = "contributions/excuse_form.html"
    form_class = ExcuseMonthlyShareForm
    required_permission = PermissionCode.MANAGE_MEMBERS

    def dispatch(self, request, *args, **kwargs):
        self.obligation = get_object_or_404(
            MonthlyShareContribution.objects.select_related("member"),
            pk=self.kwargs["pk"],
        )
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        excuse_monthly_share_obligation(
            obligation=self.obligation,
            excuse_note=form.cleaned_data["excuse_note"],
            excused_by=self.request.user,
        )
        messages.success(
            self.request,
            (
                f"Marked {self.obligation.period_label} share obligation for "
                f"{self.obligation.member.full_name} as excused (valid reason)."
            ),
        )
        return redirect("contributions:member_ledger", member_pk=self.obligation.member_id)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["obligation"] = self.obligation
        context["page_title"] = f"Excuse Monthly Share — {self.obligation.member.full_name}"
        context["active_nav"] = "contributions"
        return context
