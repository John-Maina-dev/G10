"""Views for Member directory, CRUD, confidential Next of Kin, and Statement placeholder."""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    ListView,
    UpdateView,
)

from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    can_delete_members,
    can_manage_members,
    can_manage_next_of_kin,
    can_record_money,
    can_view_all_id_numbers,
    can_view_member_id_number,
    can_view_member_statement,
    can_view_next_of_kin,
)
from core.audit import record_audit_event
from core.models import AuditCategory
from contributions.services import get_member_contributions_summary
from core.constants import ConstitutionKey
from core.services import get_all_typed_settings
from finance.dividends import get_member_dividends_summary
from finance.services import get_member_fines_summary
from investments.services import get_member_investments_summary
from loans.services import get_member_loan_summary
from members.forms import MemberForm, NextOfKinForm
from members.models import (
    Member,
    MemberDeletionOption,
    MemberDeletionRecord,
    MemberStatus,
    MembershipType,
    NextOfKin,
)
from members.services import (
    archive_member_record,
    bulk_delete_members,
    delete_member_record,
    get_member_deletion_blockers,
    get_statement_export_status,
    inspect_member_history,
    purge_member_personal_data,
    restore_archived_member,
)
from welfare.services import get_member_welfare_summary


def _get_client_ip(request) -> str | None:
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


class MemberListView(RolePermissionRequiredMixin, ListView):
    """Searchable, sortable, HTMX-enabled directory of all G-10 Self Help Group members."""

    model = Member
    template_name = "members/member_list.html"
    partial_template_name = "members/_member_table.html"
    context_object_name = "members"
    paginate_by = 15
    required_permission = PermissionCode.VIEW_MEMBERS

    ALLOWED_SORTS = {
        "member_number": "member_number",
        "-member_number": "-member_number",
        "full_name": "full_name",
        "-full_name": "-full_name",
        "date_joined": "date_joined",
        "-date_joined": "-date_joined",
        "status": "status",
        "-status": "-status",
    }

    def get_template_names(self):
        if self.request.headers.get("HX-Request") == "true":
            return [self.partial_template_name]
        return [self.template_name]

    def get_queryset(self):
        queryset = (
            Member.objects.select_related("user")
            .only(
                "id",
                "member_number",
                "full_name",
                "id_number",
                "phone",
                "email",
                "photo",
                "photo_thumbnail",
                "date_joined",
                "membership_type",
                "status",
                "data_source",
                "is_personal_data_purged",
                "user_id",
                "user__id",
                "user__email",
            )
            .all()
        )
        query = self.request.GET.get("q", "").strip()
        status = self.request.GET.get("status", "").strip()
        membership_type = self.request.GET.get("membership_type", "").strip()
        sort = self.request.GET.get("sort", "member_number").strip()

        if query:
            q_filter = (
                Q(member_number__icontains=query)
                | Q(full_name__icontains=query)
                | Q(phone__icontains=query)
                | Q(email__icontains=query)
            )
            # Prevent National ID brute-force enumeration by non-authorized roles
            if can_view_all_id_numbers(self.request.user):
                q_filter |= Q(id_number__icontains=query)
            queryset = queryset.filter(q_filter)
        if status in MemberStatus.values:
            queryset = queryset.filter(status=status)
        else:
            # Hide ARCHIVED members from active directory by default (viewable via Archived filter)
            queryset = queryset.exclude(status=MemberStatus.ARCHIVED)
        if membership_type in MembershipType.values:
            queryset = queryset.filter(membership_type=membership_type)
        order_field = self.ALLOWED_SORTS.get(sort, "member_number")
        return queryset.order_by(order_field)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Members"
        context["active_nav"] = "members"
        context["status_choices"] = MemberStatus.choices
        context["membership_type_choices"] = MembershipType.choices
        context["current_query"] = self.request.GET.get("q", "").strip()
        context["current_status"] = self.request.GET.get("status", "").strip()
        context["current_membership_type"] = self.request.GET.get("membership_type", "").strip()
        context["current_sort"] = self.request.GET.get("sort", "member_number").strip()
        if self.request.headers.get("HX-Request") != "true":
            counts = Member.objects.aggregate(
                total=Count("id", filter=~Q(status=MemberStatus.ARCHIVED)),
                active=Count("id", filter=Q(status=MemberStatus.ACTIVE)),
                founding=Count(
                    "id",
                    filter=Q(membership_type=MembershipType.FOUNDING)
                    & ~Q(status=MemberStatus.ARCHIVED),
                ),
                joining=Count(
                    "id",
                    filter=Q(membership_type=MembershipType.JOINING)
                    & ~Q(status=MemberStatus.ARCHIVED),
                ),
                archived=Count("id", filter=Q(status=MemberStatus.ARCHIVED)),
            )
            context["total_members_count"] = counts["total"]
            context["active_members_count"] = counts["active"]
            context["founding_members_count"] = counts["founding"]
            context["joining_members_count"] = counts["joining"]
            context["archived_members_count"] = counts["archived"]
        context["can_manage_members"] = can_manage_members(self.request.user)
        context["can_delete_members"] = can_delete_members(self.request.user)
        context["can_view_all_id_numbers"] = can_view_all_id_numbers(self.request.user)
        return context


class MemberDetailView(RolePermissionRequiredMixin, DetailView):
    """
    Member profile detail page.

    Confidential Next of Kin records are queried and exposed ONLY when the
    requesting user is the Secretary or the member themselves.
    """

    model = Member
    template_name = "members/member_detail.html"
    context_object_name = "member"
    required_permission = PermissionCode.VIEW_MEMBERS

    def get_queryset(self):
        return Member.objects.select_related("user", "created_by", "updated_by")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        member = self.object
        user = self.request.user

        can_view_nok = can_view_next_of_kin(user, member)
        can_manage_nok = can_manage_next_of_kin(user, member)
        can_view_id = can_view_member_id_number(user, member)

        context["page_title"] = f"Member Profile — {member.full_name}"
        context["active_nav"] = "members"
        context["can_manage_members"] = can_manage_members(user)
        can_del = can_delete_members(user)
        context["can_delete_members"] = can_del
        if can_del:
            context["member_history"] = inspect_member_history(member)
            context["member_blockers"] = get_member_deletion_blockers(member, user)
            context["statement_export"] = get_statement_export_status(member)
            context["is_own_member_record"] = bool(member.user_id and member.user_id == user.pk)
        context["can_view_statement"] = can_view_member_statement(user, member)
        context["can_view_id_number"] = can_view_id
        if can_view_id:
            context["displayed_id_number"] = member.id_number or "—"
        else:
            context["displayed_id_number"] = member.masked_id_number
        context["can_view_next_of_kin"] = can_view_nok
        context["can_manage_next_of_kin"] = can_manage_nok

        if can_view_nok:
            nok_qs = member.next_of_kin.select_related("recorded_by").all()
            context["next_of_kin_list"] = nok_qs
            context["total_nok_allocation"] = (
                nok_qs.aggregate(total=Sum("allocation_percentage"))["total"]
                or Decimal("0.00")
            )
            if nok_qs.exists():
                record_audit_event(
                    category=AuditCategory.PRIVACY_NOK,
                    action="NOK_VIEWED",
                    actor=user,
                    target=member,
                    summary=f"Accessed confidential Next of Kin records for {member.member_number}.",
                )
        else:
            context["next_of_kin_list"] = None
            context["total_nok_allocation"] = None

        return context


class MemberCreateView(RolePermissionRequiredMixin, CreateView):
    """Add a new G-10 member profile (Secretary, Chairperson, System Admin)."""

    model = Member
    form_class = MemberForm
    template_name = "members/member_form.html"
    required_permission = PermissionCode.MANAGE_MEMBERS

    def form_valid(self, form):
        form.instance.created_by = self.request.user
        form.instance.updated_by = self.request.user
        response = super().form_valid(form)
        messages.success(
            self.request,
            f"Member {self.object.member_number} ({self.object.full_name}) added successfully.",
        )
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Add Member"
        context["active_nav"] = "members"
        context["is_create"] = True
        return context


class MemberUpdateView(RolePermissionRequiredMixin, UpdateView):
    """Edit an existing G-10 member profile (Secretary, Chairperson, System Admin)."""

    model = Member
    form_class = MemberForm
    template_name = "members/member_form.html"
    required_permission = PermissionCode.MANAGE_MEMBERS

    def _purged_guard(self, request):
        member = self.get_object()
        if member.is_personal_data_purged:
            messages.error(
                request,
                f"{member.full_name}: personal data was purged, so this profile can no longer be edited.",
            )
            return redirect("members:detail", pk=member.pk)
        return None

    def get(self, request, *args, **kwargs):
        blocked = self._purged_guard(request)
        return blocked if blocked is not None else super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        blocked = self._purged_guard(request)
        return blocked if blocked is not None else super().post(request, *args, **kwargs)

    def form_valid(self, form):
        form.instance.updated_by = self.request.user
        response = super().form_valid(form)
        messages.success(
            self.request,
            f"Updated profile for {self.object.member_number} ({self.object.full_name}).",
        )
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Edit Member — {self.object.full_name}"
        context["active_nav"] = "members"
        context["is_create"] = False
        return context


# =============================================================================
# Super Admin / System Admin Member Deletion, Archiving & Restoration Views
# =============================================================================


class SuperAdminMemberDeleteMixin(LoginRequiredMixin):
    """Enforces that strictly ONLY a Super Admin / System Admin may delete/archive/restore members."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not can_delete_members(request.user):
            raise PermissionDenied(
                "Only an active Super Admin / System Admin may delete, archive, or restore member records."
            )
        return super().dispatch(request, *args, **kwargs)


class MemberDeleteView(SuperAdminMemberDeleteMixin, View):
    """Super Admin POST endpoint to permanently delete a member with no financial/protected history."""

    def post(self, request, pk):
        member = get_object_or_404(Member.objects.select_related("user"), pk=pk)
        password = request.POST.get("admin_password") or ""
        reason = request.POST.get("reason") or ""
        if "also_delete_user" in request.POST:
            also_delete_user = request.POST.get("also_delete_user") in {"1", "true", "on", "yes"}
        elif request.POST.get("also_delete_user_submitted") == "1":
            also_delete_user = False
        else:
            also_delete_user = True
        try:
            snap = delete_member_record(
                member=member,
                actor=request.user,
                password=password,
                reason=reason,
                also_delete_user=also_delete_user,
                ip_address=_get_client_ip(request),
            )
            msg = f"Permanently deleted member {snap['member_number']} ({snap['full_name']})."
            if snap.get("linked_user_deleted"):
                msg += f" Linked user account ({snap['linked_user_email']}) was also deleted."
            messages.success(request, msg)
            if snap.get("linked_user_preserved_reason"):
                messages.warning(
                    request,
                    f"Member deleted, but linked user account ({snap['linked_user_email']}) was preserved: "
                    f"{snap['linked_user_preserved_reason']}",
                )
            return redirect("members:list")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("members:detail", pk=member.pk)


class MemberArchiveView(SuperAdminMemberDeleteMixin, View):
    """Super Admin POST endpoint to archive a member while preserving financial & statutory records."""

    def post(self, request, pk):
        member = get_object_or_404(Member.objects.select_related("user"), pk=pk)
        password = request.POST.get("admin_password") or ""
        reason = request.POST.get("reason") or ""
        archive_linked_user = request.POST.get("archive_linked_user", "1") in {"1", "true", "on", "yes"}
        try:
            archive_member_record(
                member=member,
                actor=request.user,
                password=password,
                reason=reason,
                archive_linked_user=archive_linked_user,
                ip_address=_get_client_ip(request),
            )
            messages.success(
                request,
                f"Archived member {member.member_number} ({member.full_name}). "
                f"Hidden from active lists while all financial & constitutional records remain preserved.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("members:detail", pk=member.pk)


class MemberPurgeView(SuperAdminMemberDeleteMixin, View):
    """
    Super Admin POST endpoint (Rule B-b): purge a member's personal data while every ledger line,
    receipt, loan and contribution is kept. Requires fresh PDF + Excel statement exports, the typed
    member number, password re-entry and a reason.
    """

    def post(self, request, pk):
        member = get_object_or_404(Member.objects.select_related("user"), pk=pk)
        try:
            res = purge_member_personal_data(
                member=member,
                actor=request.user,
                password=request.POST.get("admin_password") or "",
                reason=request.POST.get("reason") or "",
                confirm_member_number=request.POST.get("confirm_member_number") or "",
                ip_address=_get_client_ip(request),
            )
            messages.success(
                request,
                f"Purged personal data of member {res['member_number']} — now shown as "
                f"'Deleted member {res['member_number']}'. {res['total_records_kept']} financial/group "
                f"record(s) were kept so group totals still add up "
                f"(Permanent Member Deletion Record #{res['deletion_record_id']}).",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("members:detail", pk=member.pk)


class MemberDeletionHistoryView(RolePermissionRequiredMixin, ListView):
    """
    Read-only, permanent ledger of every member deletion, archive and personal-data purge.
    Visible to System Admin and Audit-Log viewers; there is deliberately NO delete endpoint.
    """

    model = MemberDeletionRecord
    template_name = "members/deletion_history.html"
    context_object_name = "records"
    paginate_by = 50
    required_permission = PermissionCode.VIEW_AUDIT_LOG

    def get_queryset(self):
        qs = MemberDeletionRecord.objects.select_related("deleted_by").all()
        option = (self.request.GET.get("option") or "").strip().upper()
        if option in MemberDeletionOption.values:
            qs = qs.filter(option_used=option)
        q = (self.request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(member_number__icontains=q)
                | Q(deleted_by_email__icontains=q)
                | Q(reason__icontains=q)
            )
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Member Deletion History"
        context["active_nav"] = "members"
        context["option_choices"] = MemberDeletionOption.choices
        context["current_option"] = (self.request.GET.get("option") or "").strip().upper()
        context["current_query"] = (self.request.GET.get("q") or "").strip()
        context["total_records"] = MemberDeletionRecord.objects.count()
        return context


class MemberRestoreView(SuperAdminMemberDeleteMixin, View):
    """Super Admin POST endpoint to restore an archived member back to ACTIVE status."""

    def post(self, request, pk):
        member = get_object_or_404(Member.objects.select_related("user"), pk=pk)
        reason = (request.POST.get("reason") or "").strip()
        restore_linked_user = request.POST.get("restore_linked_user") in {"1", "true", "on", "yes"}
        try:
            restore_archived_member(
                member=member,
                actor=request.user,
                reason=reason,
                restore_linked_user=restore_linked_user,
                ip_address=_get_client_ip(request),
            )
            messages.success(
                request,
                f"Restored archived member {member.member_number} ({member.full_name}) to ACTIVE status.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("members:detail", pk=member.pk)


class MemberBulkDeleteView(SuperAdminMemberDeleteMixin, View):
    """Super Admin POST endpoint for bulk deleting (or archiving on protected history) selected members."""

    def post(self, request):
        raw_ids = request.POST.getlist("member_ids")
        member_ids = [int(i) for i in raw_ids if str(i).isdigit()]
        if not member_ids:
            messages.warning(request, "Select at least one member first.")
            return redirect("members:list")

        password = request.POST.get("admin_password") or ""
        reason = request.POST.get("reason") or ""
        archive_if_history = request.POST.get("archive_if_history") in {"1", "true", "on", "yes"}
        try:
            res = bulk_delete_members(
                member_ids=member_ids,
                actor=request.user,
                password=password,
                reason=reason,
                archive_if_history=archive_if_history,
                ip_address=_get_client_ip(request),
            )
            if res["deleted"]:
                messages.success(
                    request,
                    f"Permanently deleted {len(res['deleted'])} member(s): {', '.join(res['deleted'])}.",
                )
            if res["archived"]:
                messages.info(
                    request,
                    f"Archived {len(res['archived'])} member(s) with protected history: {', '.join(res['archived'])}.",
                )
            if res["needs_archive"]:
                names = ", ".join(item["label"] for item in res["needs_archive"])
                messages.warning(
                    request,
                    f"Could not permanently delete {len(res['needs_archive'])} member(s) with financial or "
                    f"statutory history ({names}). Enable 'Archive instead' to preserve accounting records.",
                )
            if res["blocked"]:
                messages.error(request, " | ".join(res["blocked"]))
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("members:list")


# =============================================================================
# Confidential Next of Kin Views (Strictly Secretary & Own Member Only)
# =============================================================================


class NextOfKinConfidentialMixin(LoginRequiredMixin):
    """
    Enforces strict confidentiality: ONLY the Secretary or the member themselves
    may access or modify a member's Next of Kin nominations.
    """

    member: Member

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.member = get_object_or_404(Member, pk=self.kwargs["member_pk"])
        if self.member.is_personal_data_purged:
            raise PermissionDenied("This member's personal data was purged; Next of Kin can no longer be recorded.")
        if not can_manage_next_of_kin(request.user, self.member):
            raise PermissionDenied(
                "Confidential: Next of Kin records may only be accessed by the Secretary or the member."
            )
        return super().dispatch(request, *args, **kwargs)

    def get_success_url(self):
        return reverse("members:detail", kwargs={"pk": self.member.pk})


class NextOfKinCreateView(NextOfKinConfidentialMixin, CreateView):
    """Add a confidential Next of Kin nomination for a member."""

    model = NextOfKin
    form_class = NextOfKinForm
    template_name = "members/next_of_kin_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["member"] = self.member
        return kwargs

    def form_valid(self, form):
        form.instance.member = self.member
        form.instance.recorded_by = self.request.user
        response = super().form_valid(form)
        messages.success(
            self.request,
            f"Next of Kin nomination ({self.object.full_name}) recorded confidentially.",
        )
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["member"] = self.member
        context["page_title"] = f"Add Next of Kin — {self.member.full_name}"
        context["active_nav"] = "members"
        context["is_create"] = True
        return context


class NextOfKinUpdateView(NextOfKinConfidentialMixin, UpdateView):
    """Edit a confidential Next of Kin nomination for a member."""

    model = NextOfKin
    form_class = NextOfKinForm
    template_name = "members/next_of_kin_form.html"

    def get_queryset(self):
        return NextOfKin.objects.filter(member=self.member)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["member"] = self.member
        return kwargs

    def form_valid(self, form):
        form.instance.recorded_by = self.request.user
        response = super().form_valid(form)
        messages.success(
            self.request,
            f"Updated Next of Kin nomination ({self.object.full_name}).",
        )
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["member"] = self.member
        context["page_title"] = f"Edit Next of Kin — {self.member.full_name}"
        context["active_nav"] = "members"
        context["is_create"] = False
        return context


class NextOfKinDeleteView(NextOfKinConfidentialMixin, DeleteView):
    """Remove a confidential Next of Kin nomination for a member."""

    model = NextOfKin
    template_name = "members/next_of_kin_confirm_delete.html"
    context_object_name = "nominee"

    def get_queryset(self):
        return NextOfKin.objects.filter(member=self.member)

    def form_valid(self, form):
        nominee_name = self.object.full_name
        response = super().form_valid(form)
        messages.success(
            self.request,
            f"Removed Next of Kin nomination ({nominee_name}).",
        )
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["member"] = self.member
        context["page_title"] = f"Remove Next of Kin — {self.member.full_name}"
        context["active_nav"] = "members"
        return context


# =============================================================================
# Member Financial Statement Placeholder View
# =============================================================================


class MemberStatementPlaceholderView(LoginRequiredMixin, DetailView):
    """
    Placeholder financial statement for a member.

    Accessible only to the member themselves, Treasurer, Auditor, Chairperson,
    Secretary, and System Admin. Populated with real ledger data in Phases 3–8.
    """

    model = Member
    template_name = "members/member_statement.html"
    context_object_name = "member"

    def get_object(self, queryset=None):
        if hasattr(self, "_cached_member_object") and self._cached_member_object is not None:
            return self._cached_member_object
        self._cached_member_object = super().get_object(queryset=queryset)
        return self._cached_member_object

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.object = self.get_object()
        if not can_view_member_statement(request.user, self.object):
            raise PermissionDenied(
                "You do not have permission to view this member's financial statement."
            )
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        member = self.object
        zero = Decimal("0.00")
        rules = get_all_typed_settings()
        contrib = get_member_contributions_summary(member)
        loan_summary = get_member_loan_summary(
            member,
            share_details={
                "total_shares": contrib["total_shares"],
                "backdated_shares": contrib["backdated_shares"],
                "cutoff_date": contrib["backdate_cutoff_date"],
                "backdate_months": contrib["backdate_months"],
            },
        )
        fines_summary = get_member_fines_summary(member)
        welfare_summary = get_member_welfare_summary(member, include_claims=False)
        investments_summary = get_member_investments_summary(member, include_holdings=False)
        dividends_summary = get_member_dividends_summary(member, include_allocations=False)
        total_fines_and_penalties_due = contrib["penalty_arrears"] + fines_summary["total_unpaid"]

        context["page_title"] = f"Member Statement — {member.full_name}"
        context["active_nav"] = "members"
        context["statement_date"] = timezone.localtime(timezone.now())
        context["can_record_money"] = can_record_money(self.request.user)
        context["contrib_summary"] = contrib
        context["loan_summary"] = loan_summary
        context["fines_summary"] = fines_summary
        context["welfare_summary"] = welfare_summary
        context["investments_summary"] = investments_summary
        context["dividends_summary"] = dividends_summary
        backdate_months = rules[ConstitutionKey.LOAN_BACKDATE_MONTHS]
        late_penalty_pct = rules[ConstitutionKey.LOAN_LATE_PENALTY_MONTHLY_PCT]
        context["summary_cards"] = [
            {
                "label": "Total Shares Held",
                "amount": contrib["total_shares"],
                "note": (
                    f"Entry paid: Ksh {contrib['entry_share_paid']:,.2f} / "
                    f"{contrib['entry_share_required']:,.2f}"
                ),
                "icon": "bi-piggy-bank",
                "accent": "success",
            },
            {
                "label": f"{backdate_months}-Month Backdated Shares",
                "amount": contrib["backdated_shares"],
                "note": f"Loan base as of {contrib['backdate_cutoff_date'].strftime('%d %b %Y')}",
                "icon": "bi-clock-history",
                "accent": "info",
            },
            {
                "label": "Outstanding Loan Balance",
                "amount": loan_summary["total_outstanding"],
                "note": (
                    f"{loan_summary['active_loans_count']} active | "
                    f"Penalty: Ksh {loan_summary['outstanding_penalties']:,.2f} ({late_penalty_pct:.2f}%/mo)"
                ),
                "icon": "bi-cash-coin",
                "accent": "primary",
            },
            {
                "label": "Unpaid Fines & Share Arrears",
                "amount": contrib["total_arrears"] + fines_summary["total_unpaid"],
                "note": (
                    f"Fines due: Ksh {fines_summary['total_unpaid']:,.2f} | "
                    f"Share penalties: Ksh {contrib['penalty_arrears']:,.2f}"
                ),
                "icon": "bi-exclamation-circle",
                "accent": "danger",
            },
        ]
        context["statement_sections"] = [
            (
                "Share Contributions Ledger",
                "Live (contributions)",
                f"Entry share ({member.get_membership_type_display()}: Ksh {member.entry_share_required:,.2f}) "
                f"and monthly Ksh {member.monthly_share_required:,.2f} contributions.",
                contrib["total_shares"],
            ),
            (
                "Loans & Repayment Schedule",
                "Live (loans)",
                (
                    f"Emergency ({rules[ConstitutionKey.EMERGENCY_LOAN_INTEREST_PCT]:.2f}%, "
                    f"{rules[ConstitutionKey.EMERGENCY_LOAN_MAX_MONTHS]} mo), "
                    f"Short-Term ({rules[ConstitutionKey.SHORT_TERM_LOAN_INTEREST_PCT]:.2f}%, "
                    f"{rules[ConstitutionKey.SHORT_TERM_LOAN_MAX_MONTHS]} mo), "
                    f"Long-Term ({rules[ConstitutionKey.LONG_TERM_LOAN_ANNUAL_INTEREST_PCT]:.2f}% p.a. "
                    f"reducing balance, {rules[ConstitutionKey.LONG_TERM_LOAN_MIN_MONTHS]}-"
                    f"{rules[ConstitutionKey.LONG_TERM_LOAN_MAX_MONTHS]} mo), and Top-Up loans."
                ),
                loan_summary["total_outstanding"],
            ),
            (
                "Welfare Contributions & Refundable Advances",
                "Live (welfare / contributions)",
                (
                    f"Monthly Ksh {member.monthly_welfare_required:,.2f} welfare levy "
                    f"(Arrears: Ksh {contrib['welfare_arrears']:,.2f}; "
                    f"Welfare Advances Received: Ksh {welfare_summary['total_disbursed']:,.2f}; "
                    f"Refund Balance Due: Ksh {welfare_summary['outstanding_refund']:,.2f})."
                ),
                contrib["welfare_paid"],
            ),
            (
                "Fines & Penalties Ledger",
                "Live (finance / contributions)",
                (
                    f"Lateness (Ksh {rules[ConstitutionKey.FINE_LATENESS]:,.2f}), "
                    f"absent w/ apology (Ksh {rules[ConstitutionKey.FINE_ABSENT_WITH_APOLOGY]:,.2f}), "
                    f"absent w/o apology (Ksh {rules[ConstitutionKey.FINE_ABSENT_WITHOUT_APOLOGY]:,.2f}), "
                    f"disorderly (Ksh {rules[ConstitutionKey.FINE_DRUNK_AND_DISORDERLY]:,.2f}), "
                    f"share default (Ksh {rules[ConstitutionKey.FINE_MONTHLY_SHARE_DEFAULT]:,.2f})."
                ),
                total_fines_and_penalties_due,
            ),
            (
                "Investment Project Shareholdings",
                "Live (investments)",
                (
                    f"{investments_summary['projects_count']} project(s) | "
                    f"Profits distributed: Ksh {investments_summary['total_profits_received']:,.2f} | "
                    f"Standard Ksh {rules[ConstitutionKey.INVESTMENT_MEMBER_CONTRIBUTION]:,.2f}, "
                    f"{rules[ConstitutionKey.INVESTMENT_MAX_MEMBER_HOLDING_PCT]:.2f}% cap, "
                    f"Ksh {rules[ConstitutionKey.INVESTMENT_PROJECT_START_THRESHOLD]:,.2f} start gate."
                ),
                investments_summary["total_invested"],
            ),
            (
                "Annual Dividends & Arrears Offsets",
                "Live (finance)",
                (
                    f"Gross earned: Ksh {dividends_summary['total_gross_dividends']:,.2f} | "
                    f"Offsets applied: Ksh {dividends_summary['total_offsets']:,.2f} "
                    f"(Loan: Ksh {dividends_summary['total_loan_offsets']:,.2f}, "
                    f"Shares: Ksh {dividends_summary['total_share_offsets']:,.2f}) | "
                    f"AGM >6m share ded.: Ksh {dividends_summary['total_agm_share_deductions']:,.2f}."
                ),
                dividends_summary["total_net_payout"],
            ),
        ]
        return context
