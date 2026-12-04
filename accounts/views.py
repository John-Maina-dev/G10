"""Views for authentication, self-registration, System Admin approvals, user lifecycle & password resets."""

import csv
from datetime import datetime
import hashlib

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import (
    LoginView,
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
)
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views import View
from django.views.generic import CreateView, DetailView, FormView, ListView, TemplateView, UpdateView

from accounts.forms import (
    ActiveAccountPasswordResetForm,
    AdminResetLinkSetPasswordForm,
    AdminResetPasswordForm,
    ApproveAssignRoleForm,
    CustomUserCreationForm,
    EmailOrPhoneAuthenticationForm,
    ForcePasswordChangeForm,
    RejectAccountForm,
    SelfRegistrationForm,
    UserRoleUpdateForm,
)
from accounts.models import (
    AccountApprovalAction,
    AccountApprovalLog,
    AccountStatus,
    AdminPasswordResetLink,
    ResetLinkStatus,
    User,
    UserRole,
)
from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    get_role_permission_descriptions,
)
from accounts.services import (
    admin_reset_user_password,
    approve_user_account,
    archive_user_account,
    bulk_approve_users,
    bulk_delete_users,
    change_user_account_status,
    complete_admin_reset_link,
    create_admin_password_reset_link,
    delete_account_approval_logs,
    delete_user_account,
    inspect_user_financial_history,
    invalidate_user_reset_links,
    register_pending_user,
    reject_user_account,
    resolve_admin_reset_link,
    restore_archived_user,
    set_force_password_change,
)
from core.audit import record_audit_event
from core.models import AuditCategory
from core.system_settings_services import get_system_settings


def _get_client_ip(request) -> str | None:
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def _get_rate_limit_config() -> tuple[int, int]:
    """Read `(max_attempts, lockout_seconds)` dynamically from SystemSetting (respecting explicit overrides)."""
    default_max = 5
    default_lockout = 900
    setting_max = int(getattr(settings, "G10_LOGIN_MAX_ATTEMPTS", default_max))
    setting_lockout = int(getattr(settings, "G10_LOGIN_LOCKOUT_SECONDS", default_lockout))
    max_attempts = setting_max
    lockout_seconds = setting_lockout
    try:
        from core.system_settings_services import get_system_settings

        sys_cfg = get_system_settings()
        if setting_max == default_max:
            max_attempts = max(1, int(sys_cfg.login_max_attempts or default_max))
        if setting_lockout == default_lockout:
            lockout_seconds = max(60, int(sys_cfg.login_lockout_minutes or 15) * 60)
    except Exception:
        pass
    return max_attempts, lockout_seconds


class G10LoginView(LoginView):
    """
    Hardened Login view powered by EmailOrPhoneAuthenticationForm.

    Enforces configurable rate limiting from System Settings, blocks non-ACTIVE
    accounts with clear friendly messages, and redirects forced-password-change users.
    """

    template_name = "registration/login.html"
    authentication_form = EmailOrPhoneAuthenticationForm
    redirect_authenticated_user = True

    def _throttle_key(self, identifier: str) -> str:
        ip = _get_client_ip(self.request) or "unknown"
        raw = f"{ip}:{(identifier or '').strip().lower()}"
        return "g10:login_fail:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    def post(self, request, *args, **kwargs):
        identifier = request.POST.get("username", "").strip()
        key = self._throttle_key(identifier)
        max_attempts, lockout_seconds = _get_rate_limit_config()
        failures = cache.get(key, 0)
        if failures >= max_attempts:
            lock_mins = max(1, lockout_seconds // 60)
            record_audit_event(
                category=AuditCategory.SECURITY,
                action="LOGIN_LOCKED_OUT",
                actor=None,
                actor_email=identifier[:254],
                actor_role="ANONYMOUS",
                summary=f"Blocked login attempt due to brute-force lockout ({failures} failures).",
                ip_address=_get_client_ip(request),
            )
            form = self.get_form()
            form.add_error(
                None,
                f"Too many failed login attempts. Your login has been temporarily locked for {lock_mins} minutes.",
            )
            return self.render_to_response(self.get_context_data(form=form), status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        identifier = self.request.POST.get("username", "").strip()
        key = self._throttle_key(identifier)
        _, lockout_seconds = _get_rate_limit_config()
        cache.set(key, cache.get(key, 0) + 1, timeout=lockout_seconds)
        return super().form_invalid(form)

    def form_valid(self, form):
        identifier = self.request.POST.get("username", "").strip()
        cache.delete(self._throttle_key(identifier))
        response = super().form_valid(form)
        if getattr(self.request.user, "must_change_password", False):
            messages.info(
                self.request,
                "For your security, please set a new password before continuing.",
            )
            return redirect("accounts:force_password_change")
        return response


class SelfRegisterView(FormView):
    """Public self-registration creating a PENDING account (toggleable via System Settings)."""

    template_name = "registration/register.html"
    form_class = SelfRegistrationForm
    success_url = reverse_lazy("registration_pending")

    def _is_registration_open(self) -> bool:
        try:
            from core.system_settings_services import get_system_settings

            return bool(get_system_settings().public_registration_enabled)
        except Exception:
            return True

    def _reg_throttle_key(self) -> str:
        ip = _get_client_ip(self.request) or "unknown"
        return "g10:reg_attempts:" + hashlib.sha256(ip.encode("utf-8")).hexdigest()[:32]

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect("dashboard")
        if not self._is_registration_open():
            return render(
                request,
                "registration/register.html",
                {"registration_closed": True},
                status=403 if request.method == "POST" else 200,
            )
        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        key = self._reg_throttle_key()
        max_attempts, lockout_seconds = _get_rate_limit_config()
        attempts = cache.get(key, 0)
        if attempts >= max_attempts:
            lock_mins = max(1, lockout_seconds // 60)
            form = self.get_form()
            form.add_error(
                None,
                f"Too many registration attempts from your IP. Please try again in {lock_mins} minutes.",
            )
            return self.render_to_response(self.get_context_data(form=form), status=429)
        cache.set(key, attempts + 1, timeout=lockout_seconds)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        cd = form.cleaned_data
        register_pending_user(
            full_name=cd["full_name"],
            id_number=cd["id_number"],
            phone_number=cd["phone_number"],
            email=cd["email"],
            password=cd["password1"],
            ip_address=_get_client_ip(self.request),
        )
        return super().form_valid(form)


class RegistrationPendingView(TemplateView):
    """Confirmation page shown immediately after self-registration."""

    template_name = "registration/registration_pending.html"


class G10PasswordResetView(PasswordResetView):
    """Branded password reset request view strictly honoring AccountStatus.ACTIVE."""

    template_name = "registration/password_reset_form.html"
    email_template_name = "registration/password_reset_email.txt"
    subject_template_name = "registration/password_reset_subject.txt"
    form_class = ActiveAccountPasswordResetForm
    success_url = reverse_lazy("password_reset_done")


class G10PasswordResetDoneView(PasswordResetDoneView):
    template_name = "registration/password_reset_done.html"


class G10PasswordResetConfirmView(PasswordResetConfirmView):
    """Password reset confirm view that also rejects non-ACTIVE accounts."""

    template_name = "registration/password_reset_confirm.html"
    form_class = ForcePasswordChangeForm
    success_url = reverse_lazy("password_reset_complete")

    def get_user(self, uidb64):
        user = super().get_user(uidb64)
        if user is not None and getattr(user, "account_status", None) != AccountStatus.ACTIVE:
            return None
        return user


class G10PasswordResetCompleteView(PasswordResetCompleteView):
    template_name = "registration/password_reset_complete.html"


class ForcePasswordChangeView(LoginRequiredMixin, FormView):
    """Allows (and requires) users flagged `must_change_password=True` to choose a new password."""

    template_name = "accounts/force_password_change.html"
    form_class = ForcePasswordChangeForm
    success_url = reverse_lazy("dashboard")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        user = form.save()
        user.must_change_password = False
        user.save(update_fields=["must_change_password"])
        update_session_auth_hash(self.request, user)
        record_audit_event(
            category=AuditCategory.AUTH,
            action="USER_CHANGED_FORCED_PASSWORD",
            actor=user,
            target=user,
            summary=f"{user.email} completed mandatory password change.",
            ip_address=_get_client_ip(self.request),
        )
        messages.success(self.request, "Your password has been updated successfully.")
        return super().form_valid(form)


class ProfileView(LoginRequiredMixin, TemplateView):
    """Shows the logged-in user's identity, active role, and constitutional permissions."""

    template_name = "accounts/profile.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        context["page_title"] = "My Account & Role"
        context["active_nav"] = "profile"
        context["role_permissions"] = get_role_permission_descriptions(user)
        context["member_profile"] = getattr(user, "member_profile", None)
        return context


class PendingApprovalsListView(RolePermissionRequiredMixin, ListView):
    """System Admin approval queue with search, status filter, counts & bulk approve."""

    model = User
    template_name = "accounts/pending_approvals.html"
    context_object_name = "applicants"
    paginate_by = 20
    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def get_queryset(self):
        qs = User.objects.select_related("member_profile", "approved_by", "rejected_by").order_by(
            "-date_joined"
        )
        status_filter = self.request.GET.get("status", AccountStatus.PENDING).strip().upper()
        query = self.request.GET.get("q", "").strip()
        if status_filter and status_filter != "ALL" and status_filter in AccountStatus.values:
            qs = qs.filter(account_status=status_filter)
        if query:
            qs = qs.filter(
                Q(email__icontains=query)
                | Q(phone_number__icontains=query)
                | Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
                | Q(id_number__icontains=query)
            )
        return qs

    def post(self, request, *args, **kwargs):
        """Handle bulk approval of selected PENDING user accounts."""
        raw_ids = request.POST.getlist("user_ids")
        user_ids = [int(i) for i in raw_ids if str(i).isdigit()]
        if not user_ids:
            messages.warning(request, "Please select at least one pending account to bulk approve.")
            return redirect("accounts:pending_approvals")
        count = bulk_approve_users(
            user_ids=user_ids,
            approved_by=request.user,
            ip_address=_get_client_ip(request),
        )
        messages.success(request, f"Approved {count} pending account(s) successfully.")
        return redirect("accounts:pending_approvals")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        counts = User.objects.aggregate(
            pending=Count("id", filter=Q(account_status=AccountStatus.PENDING)),
            active=Count("id", filter=Q(account_status=AccountStatus.ACTIVE)),
            rejected=Count("id", filter=Q(account_status=AccountStatus.REJECTED)),
            suspended=Count("id", filter=Q(account_status=AccountStatus.SUSPENDED)),
            deactivated=Count("id", filter=Q(account_status=AccountStatus.DEACTIVATED)),
        )
        context["page_title"] = "Pending Account Approvals"
        context["active_nav"] = "pending_approvals"
        context["status_choices"] = AccountStatus.choices
        context["current_status"] = self.request.GET.get("status", AccountStatus.PENDING).strip().upper()
        context["current_query"] = self.request.GET.get("q", "").strip()
        context["status_counts"] = counts
        return context


class UserDetailView(RolePermissionRequiredMixin, DetailView):
    """System Admin user/applicant review screen with lifecycle actions and full audit history."""

    model = User
    template_name = "accounts/user_detail.html"
    context_object_name = "target_user"
    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def get_queryset(self):
        return User.objects.select_related(
            "member_profile", "approved_by", "rejected_by", "status_changed_by"
        ).prefetch_related("approval_history__performed_by")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        target = self.object
        context["page_title"] = f"Account Review — {target.display_name}"
        context["active_nav"] = (
            "pending_approvals" if target.account_status == AccountStatus.PENDING else "users"
        )
        context["approve_form"] = ApproveAssignRoleForm(target_user=target)
        context["reject_form"] = RejectAccountForm()
        context["reset_password_form"] = AdminResetPasswordForm()
        trail_qs, trail_filters = _filter_approval_log_queryset(
            {
                "date_from": self.request.GET.get("date_from", ""),
                "date_to": self.request.GET.get("date_to", ""),
                "action": self.request.GET.get("action", ""),
            },
            fixed_user=target,
        )
        context["approval_history"] = list(trail_qs)
        context["trail_date_from"] = trail_filters["date_from_str"]
        context["trail_date_to"] = trail_filters["date_to_str"]
        context["trail_total_count"] = AccountApprovalLog.objects.filter(user=target).count()
        context["financial_history"] = inspect_user_financial_history(target)
        sys_cfg = get_system_settings()
        allow_audit_del = bool(getattr(sys_cfg, "allow_audit_log_deletion", True))
        allow_approval_del = bool(getattr(sys_cfg, "allow_approval_log_deletion", True))
        context["allow_audit_log_deletion"] = allow_audit_del
        context["allow_approval_log_deletion"] = allow_approval_del
        context["can_delete_approval_trail"] = bool(
            (self.request.user.is_superuser or self.request.user.role == UserRole.SYSTEM_ADMIN)
            and allow_audit_del
            and allow_approval_del
        )
        reset_links = list(target.admin_reset_links.select_related("created_by")[:20])
        context["reset_links"] = reset_links
        context["has_active_reset_link"] = any(rl.is_usable for rl in reset_links)
        # Pop one-time copy / WhatsApp share banner for freshly issued reset link
        session_key = f"_g10_fresh_reset_link_{target.pk}"
        context["fresh_reset_link"] = self.request.session.pop(session_key, None)
        return context


class UserApproveView(RolePermissionRequiredMixin, View):
    """System Admin POST endpoint for quick Approve or Approve-and-assign-role + link Member."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        if request.POST.get("quick_approve") == "1":
            try:
                approve_user_account(
                    user=target,
                    approved_by=request.user,
                    ip_address=_get_client_ip(request),
                )
                messages.success(request, f"Approved account for {target.display_name}.")
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
            return redirect(request.POST.get("next") or reverse("accounts:user_detail", args=[target.pk]))

        form = ApproveAssignRoleForm(request.POST, target_user=target)
        if form.is_valid():
            cd = form.cleaned_data
            try:
                approve_user_account(
                    user=target,
                    approved_by=request.user,
                    role=cd["role"],
                    member=cd.get("member"),
                    reason=cd.get("reason", ""),
                    ip_address=_get_client_ip(request),
                )
                messages.success(
                    request,
                    f"Approved {target.display_name} as {target.get_role_display()}.",
                )
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
        else:
            messages.error(request, "Please check the approval and role assignment fields.")
        return redirect("accounts:user_detail", pk=target.pk)


class UserRejectView(RolePermissionRequiredMixin, View):
    """System Admin POST endpoint to reject a user account with required reason."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        form = RejectAccountForm(request.POST)
        if form.is_valid():
            try:
                reject_user_account(
                    user=target,
                    rejected_by=request.user,
                    reason=form.cleaned_data["reason"],
                    ip_address=_get_client_ip(request),
                )
                messages.warning(request, f"Rejected account for {target.display_name}.")
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
        else:
            messages.error(request, "A rejection reason is required.")
        return redirect("accounts:user_detail", pk=target.pk)


class UserStatusActionView(RolePermissionRequiredMixin, View):
    """System Admin POST endpoint to suspend, reactivate, or deactivate a user."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        action = (request.POST.get("action") or "").strip().upper()
        reason = (request.POST.get("reason") or "").strip()
        status_map = {
            "SUSPEND": AccountStatus.SUSPENDED,
            "REACTIVATE": AccountStatus.ACTIVE,
            "DEACTIVATE": AccountStatus.DEACTIVATED,
        }
        new_status = status_map.get(action)
        if not new_status:
            messages.error(request, "Unknown account status action.")
            return redirect("accounts:user_detail", pk=target.pk)
        try:
            change_user_account_status(
                user=target,
                new_status=new_status,
                actor=request.user,
                reason=reason,
                ip_address=_get_client_ip(request),
            )
            messages.success(
                request,
                f"Updated {target.display_name} status to {target.get_account_status_display()}.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("accounts:user_detail", pk=target.pk)


class UserAdminPasswordResetView(RolePermissionRequiredMixin, View):
    """System Admin POST endpoint to reset a user's password and force change at next login."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        form = AdminResetPasswordForm(request.POST)
        if form.is_valid():
            admin_reset_user_password(
                user=target,
                new_password=form.cleaned_data["new_password1"],
                actor=request.user,
                force_change=bool(form.cleaned_data.get("force_change")),
                ip_address=_get_client_ip(request),
            )
            messages.success(request, f"Password reset for {target.display_name}.")
        else:
            errs = "; ".join(
                "; ".join(str(e) for e in elist) for elist in form.errors.values()
            )
            messages.error(request, errs or "Please check the password fields.")
        return redirect("accounts:user_detail", pk=target.pk)


class UserToggleForcePasswordView(RolePermissionRequiredMixin, View):
    """System Admin POST endpoint to toggle force-password-change on next login."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        new_val = not target.must_change_password
        set_force_password_change(
            user=target,
            actor=request.user,
            force=new_val,
            ip_address=_get_client_ip(request),
        )
        messages.info(
            request,
            f"Force password change at next login {'enabled' if new_val else 'cleared'} for {target.display_name}.",
        )
        return redirect("accounts:user_detail", pk=target.pk)


class UserListView(RolePermissionRequiredMixin, ListView):
    """System Admin view to list, search, filter, and bulk-delete/archive user accounts."""

    model = User
    template_name = "accounts/user_list.html"
    context_object_name = "users"
    paginate_by = 20
    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def get_queryset(self):
        queryset = User.objects.select_related("member_profile").all()
        query = self.request.GET.get("q", "").strip()
        role = self.request.GET.get("role", "").strip()
        status = self.request.GET.get("status", "").strip().upper()
        show_archived = self.request.GET.get("show_archived", "").strip() == "1"

        if status in AccountStatus.values:
            queryset = queryset.filter(account_status=status)
        elif not show_archived:
            # Hide ARCHIVED users from active lists by default (restorable via Archived filter)
            queryset = queryset.exclude(account_status=AccountStatus.ARCHIVED)

        if query:
            queryset = queryset.filter(
                Q(email__icontains=query)
                | Q(phone_number__icontains=query)
                | Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
                | Q(id_number__icontains=query)
            )
        if role:
            queryset = queryset.filter(role=role)
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Users & Roles"
        context["active_nav"] = "users"
        context["role_choices"] = UserRole.choices
        context["status_choices"] = AccountStatus.choices
        context["current_query"] = self.request.GET.get("q", "").strip()
        context["current_role"] = self.request.GET.get("role", "").strip()
        context["current_status"] = self.request.GET.get("status", "").strip().upper()
        context["show_archived"] = self.request.GET.get("show_archived", "").strip() == "1"
        context["archived_count"] = User.objects.filter(account_status=AccountStatus.ARCHIVED).count()
        return context


def _filter_approval_log_queryset(params, *, fixed_user: User | None = None):
    """Filter AccountApprovalLog by user, date range, action, and search query."""
    qs = AccountApprovalLog.objects.select_related("user", "performed_by").all()
    target_user_obj = fixed_user
    user_id_str = (params.get("user") or "").strip() if fixed_user is None else str(fixed_user.pk)
    if fixed_user is not None:
        qs = qs.filter(user=fixed_user)
    elif user_id_str.isdigit():
        target_user_obj = User.objects.filter(pk=int(user_id_str)).first()
        if target_user_obj is not None:
            qs = qs.filter(user=target_user_obj)

    action = (params.get("action") or "").strip().upper()
    q = (params.get("q") or "").strip()
    date_from_str = (params.get("date_from") or "").strip()
    date_to_str = (params.get("date_to") or "").strip()
    date_from = parse_date(date_from_str) if date_from_str else None
    date_to = parse_date(date_to_str) if date_to_str else None

    if action in AccountApprovalAction.values:
        qs = qs.filter(action=action)
    if date_from:
        start_dt = timezone.make_aware(datetime.combine(date_from, datetime.min.time()))
        qs = qs.filter(created_at__gte=start_dt)
    if date_to:
        end_dt = timezone.make_aware(datetime.combine(date_to, datetime.max.time()))
        qs = qs.filter(created_at__lte=end_dt)
    if q:
        qs = qs.filter(
            Q(user__email__icontains=q)
            | Q(user__first_name__icontains=q)
            | Q(user__last_name__icontains=q)
            | Q(performed_by__email__icontains=q)
            | Q(reason__icontains=q)
            | Q(action__icontains=q)
        )
    return qs, {
        "target_user": target_user_obj,
        "user_id_str": user_id_str,
        "action": action,
        "q": q,
        "date_from": date_from,
        "date_to": date_to,
        "date_from_str": date_from_str,
        "date_to_str": date_to_str,
    }


class AccountApprovalLogListView(RolePermissionRequiredMixin, ListView):
    """
    Global Account Approval & Status Audit Trail screen with:
    - System Admin: view, filter (by user, date range, action, search), export CSV/Excel,
      and delete single, bulk-selected, date-range, or per-user entries.
    - Auditor (and VIEW_AUDIT_LOG officers): strictly read-only view + CSV/Excel export;
      cannot delete entries (HTTP 403 on all delete endpoints).
    - Permanent non-deletable Deletion History tab displaying AuditDeletionRecord entries.
    """

    model = AccountApprovalLog
    template_name = "accounts/approval_log_list.html"
    context_object_name = "logs"
    paginate_by = 40
    required_permission = PermissionCode.VIEW_AUDIT_LOG

    def get_queryset(self):
        qs, self._filters = _filter_approval_log_queryset(self.request.GET)
        return qs

    def get_context_data(self, **kwargs):
        from core.models import AuditDeletionRecord

        context = super().get_context_data(**kwargs)
        filters = getattr(self, "_filters", {})
        sys_cfg = get_system_settings()
        active_tab = (self.request.GET.get("tab") or "entries").strip().lower()
        if active_tab not in {"entries", "deletions"}:
            active_tab = "entries"

        is_admin = bool(self.request.user.is_superuser or self.request.user.role == UserRole.SYSTEM_ADMIN)
        allow_audit_del = bool(getattr(sys_cfg, "allow_audit_log_deletion", True))
        allow_approval_del = bool(getattr(sys_cfg, "allow_approval_log_deletion", True))

        deletion_qs = AuditDeletionRecord.objects.select_related("deleted_by", "target_user").filter(
            module_filter="ACCOUNT_APPROVAL_LOG"
        )

        context["page_title"] = "Account Approval & Status Log"
        context["active_nav"] = "approval_logs"
        context["active_tab"] = active_tab
        context["action_choices"] = AccountApprovalAction.choices
        context["users_for_filter"] = User.objects.order_by("first_name", "last_name", "email").only(
            "id", "first_name", "last_name", "email", "role"
        )
        context["current_user_id"] = filters.get("user_id_str", "")
        context["selected_filter_user"] = filters.get("target_user")
        context["current_action"] = filters.get("action", "")
        context["current_query"] = filters.get("q", "")
        context["current_date_from"] = filters.get("date_from_str", "")
        context["current_date_to"] = filters.get("date_to_str", "")
        context["filtered_count"] = (
            context["paginator"].count if context.get("paginator") else self.get_queryset().count()
        )
        context["has_active_filter"] = bool(
            filters.get("target_user")
            or filters.get("action")
            or filters.get("q")
            or filters.get("date_from")
            or filters.get("date_to")
        )
        context["is_system_admin"] = is_admin
        context["allow_audit_log_deletion"] = allow_audit_del
        context["allow_approval_log_deletion"] = allow_approval_del
        context["can_delete_approval_trail"] = bool(is_admin and allow_audit_del and allow_approval_del)
        context["deletion_records"] = deletion_qs[:100]
        context["deletion_records_count"] = deletion_qs.count()
        return context


class AccountApprovalLogExportView(RolePermissionRequiredMixin, View):
    """Export Account Approval & Status Audit Trail entries to CSV or Excel (.xlsx)."""

    required_permission = PermissionCode.VIEW_AUDIT_LOG

    def get(self, request, *args, **kwargs):
        fmt = (request.GET.get("format") or "csv").strip().lower()
        qs, filters = _filter_approval_log_queryset(request.GET)
        raw_ids = request.GET.getlist("log_ids")
        selected_ids = [int(x) for x in raw_ids if str(x).isdigit()]
        if selected_ids:
            qs = qs.filter(pk__in=selected_ids)

        rows = list(qs.order_by("-created_at", "-id")[:10000])
        ts_label = timezone.localtime(timezone.now()).strftime("%Y%m%d_%H%M%S")
        headers = [
            "Log ID",
            "When",
            "User Concerned",
            "User Email",
            "Action",
            "From Status",
            "To Status",
            "Performed By",
            "IP Address",
            "Assigned Role",
            "Linked Member",
            "Reason",
        ]

        if fmt == "xlsx":
            from reports.exporters import render_report_excel

            data_rows = [
                [
                    log.pk,
                    timezone.localtime(log.created_at),
                    log.user.display_name if log.user else "",
                    log.user.email if log.user else "",
                    log.get_action_display(),
                    log.from_status,
                    log.to_status,
                    log.performed_by.display_name if log.performed_by else "Self / System",
                    log.ip_address or "",
                    log.assigned_role,
                    log.linked_member_ref,
                    log.reason,
                ]
                for log in rows
            ]
            xlsx_bytes = render_report_excel(
                title="Account Approval & Status Audit Trail Export",
                subtitle=f"{len(rows)} entries exported on {ts_label}",
                sheets=[{"name": "Approval Status Log", "headers": headers, "rows": data_rows}],
            )
            resp = HttpResponse(
                xlsx_bytes,
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            resp["Content-Disposition"] = f'attachment; filename="g10_approval_logs_{ts_label}.xlsx"'
            return resp

        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="g10_approval_logs_{ts_label}.csv"'
        writer = csv.writer(resp)
        writer.writerow(headers)
        for log in rows:
            writer.writerow(
                [
                    log.pk,
                    timezone.localtime(log.created_at).strftime("%Y-%m-%d %H:%M:%S"),
                    log.user.display_name if log.user else "",
                    log.user.email if log.user else "",
                    log.get_action_display(),
                    log.from_status,
                    log.to_status,
                    log.performed_by.display_name if log.performed_by else "Self / System",
                    log.ip_address or "",
                    log.assigned_role,
                    log.linked_member_ref,
                    log.reason,
                ]
            )
        return resp


class AccountApprovalLogDeleteView(RolePermissionRequiredMixin, View):
    """
    System Admin-only POST endpoint for deleting single, selected (bulk), date-range,
    or per-user entries from the global Account Approval Log screen.
    Strictly returns HTTP 403 for Auditor and all non-System-Admin roles.
    """

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, *args, **kwargs):
        scope = (request.POST.get("scope") or "bulk").strip().lower()
        raw_log_id = (request.POST.get("log_id") or "").strip()
        log_id = int(raw_log_id) if raw_log_id.isdigit() else None
        raw_log_ids = request.POST.getlist("log_ids")
        log_ids = [int(i) for i in raw_log_ids if str(i).isdigit()]
        raw_user_id = (request.POST.get("user") or "").strip()
        target_user = User.objects.filter(pk=int(raw_user_id)).first() if raw_user_id.isdigit() else None
        date_from = parse_date((request.POST.get("date_from") or "").strip())
        date_to = parse_date((request.POST.get("date_to") or "").strip())
        action_filter = (request.POST.get("action") or "").strip().upper()
        search_query = (request.POST.get("q") or "").strip()
        password = request.POST.get("admin_password") or ""
        reason = request.POST.get("reason") or ""
        exported = request.POST.get("exported_before_delete") in {"1", "true", "on", "yes"}

        try:
            result = delete_account_approval_logs(
                target_user=target_user,
                actor=request.user,
                password=password,
                reason=reason,
                scope=scope,
                log_id=log_id,
                log_ids=log_ids,
                date_from=date_from,
                date_to=date_to,
                action_filter=action_filter,
                search_query=search_query,
                exported_before_delete=exported,
                ip_address=_get_client_ip(request),
            )
            messages.success(
                request,
                f"Deleted {result['deleted_count']} Account Approval & Status log entry/entries "
                f"(Permanent Deletion Record #{result['deletion_record_id']} logged in Deletion History).",
            )
        except PermissionDenied as exc:
            return HttpResponse(str(exc), status=403)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("accounts:approval_log_list")


class UserApprovalLogDeleteView(RolePermissionRequiredMixin, View):
    """System Admin / Super Admin POST endpoint to delete Account Approval & Status Audit Trail entries on User Detail."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        scope = (request.POST.get("scope") or "bulk").strip().lower()
        raw_log_id = (request.POST.get("log_id") or "").strip()
        log_id = int(raw_log_id) if raw_log_id.isdigit() else None
        raw_log_ids = request.POST.getlist("log_ids")
        log_ids = [int(i) for i in raw_log_ids if str(i).isdigit()]
        date_from = parse_date((request.POST.get("date_from") or "").strip())
        date_to = parse_date((request.POST.get("date_to") or "").strip())
        password = request.POST.get("admin_password") or ""
        reason = request.POST.get("reason") or ""
        exported = request.POST.get("exported_before_delete") in {"1", "true", "on", "yes"}

        try:
            result = delete_account_approval_logs(
                target_user=target,
                actor=request.user,
                password=password,
                reason=reason,
                scope=scope,
                log_id=log_id,
                log_ids=log_ids,
                date_from=date_from,
                date_to=date_to,
                exported_before_delete=exported,
                ip_address=_get_client_ip(request),
            )
            messages.success(
                request,
                f"Deleted {result['deleted_count']} entry/entries from {target.display_name}'s "
                f"Account Approval & Status Audit Trail (Deletion Record #{result['deletion_record_id']}).",
            )
        except PermissionDenied as exc:
            return HttpResponse(str(exc), status=403)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("accounts:user_detail", pk=target.pk)


class UserDeleteView(RolePermissionRequiredMixin, View):
    """System Admin POST endpoint to permanently delete a user with no financial history."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        password = request.POST.get("admin_password") or ""
        reason = request.POST.get("reason") or ""
        try:
            snap = delete_user_account(
                user=target,
                actor=request.user,
                password=password,
                reason=reason,
                ip_address=_get_client_ip(request),
            )
            messages.success(
                request,
                f"Permanently deleted user account {snap['full_name']} ({snap['email']}).",
            )
            return redirect("accounts:user_list")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect("accounts:user_detail", pk=target.pk)


class UserArchiveView(RolePermissionRequiredMixin, View):
    """System Admin POST endpoint to archive a user (preserving all financial & audit history)."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        password = request.POST.get("admin_password") or ""
        reason = request.POST.get("reason") or ""
        try:
            archive_user_account(
                user=target,
                actor=request.user,
                password=password,
                reason=reason,
                ip_address=_get_client_ip(request),
            )
            messages.success(
                request,
                f"Archived {target.display_name} ({target.email}). Login is disabled and all financial records remain preserved.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("accounts:user_detail", pk=target.pk)


class UserRestoreView(RolePermissionRequiredMixin, View):
    """System Admin POST endpoint to restore an archived user account back to ACTIVE."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        reason = (request.POST.get("reason") or "").strip()
        try:
            restore_archived_user(
                user=target,
                actor=request.user,
                reason=reason,
                ip_address=_get_client_ip(request),
            )
            messages.success(request, f"Restored {target.display_name} from archive to ACTIVE status.")
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("accounts:user_detail", pk=target.pk)


class UserBulkDeleteView(RolePermissionRequiredMixin, View):
    """System Admin POST endpoint for bulk deleting (or archiving on financial history) selected users."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request):
        raw_ids = request.POST.getlist("user_ids")
        user_ids = [int(i) for i in raw_ids if str(i).isdigit()]
        if not user_ids:
            messages.warning(request, "Select at least one user account first.")
            return redirect("accounts:user_list")

        password = request.POST.get("admin_password") or ""
        reason = request.POST.get("reason") or ""
        archive_if_history = request.POST.get("archive_if_history") in {"1", "true", "on", "yes"}
        try:
            res = bulk_delete_users(
                user_ids=user_ids,
                actor=request.user,
                password=password,
                reason=reason,
                archive_if_history=archive_if_history,
                ip_address=_get_client_ip(request),
            )
            if res["deleted"]:
                messages.success(
                    request,
                    f"Permanently deleted {len(res['deleted'])} user(s): {', '.join(res['deleted'])}.",
                )
            if res["archived"]:
                messages.info(
                    request,
                    f"Archived {len(res['archived'])} user(s) with financial history: {', '.join(res['archived'])}.",
                )
            if res["needs_archive"]:
                names = ", ".join(item["email"] for item in res["needs_archive"])
                messages.warning(
                    request,
                    f"Could not permanently delete {len(res['needs_archive'])} user(s) with financial history "
                    f"({names}). Use 'Archive instead' to preserve accounting records.",
                )
            if res["blocked"]:
                messages.error(request, " | ".join(res["blocked"]))
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("accounts:user_list")


class UserSendResetLinkView(RolePermissionRequiredMixin, View):
    """System Admin POST endpoint to send or resend a single-use time-limited password reset link."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        send_email = request.POST.get("send_email", "1") != "0"
        send_sms = request.POST.get("send_sms", "1") != "0"
        base_url = request.build_absolute_uri("/").rstrip("/")
        try:
            result = create_admin_password_reset_link(
                user=target,
                actor=request.user,
                base_url=base_url,
                ip_address=_get_client_ip(request),
                send_email=send_email,
                send_sms=send_sms,
            )
            request.session[f"_g10_fresh_reset_link_{target.pk}"] = {
                "reset_url": result["reset_url"],
                "wa_url": result["wa_url"],
                "expiry_hours": result["expiry_hours"],
                "link_id": result["link"].pk,
                "sent_via_email": result["link"].sent_via_email,
                "sent_via_sms": result["link"].sent_via_sms,
            }
            messages.success(
                request,
                f"Single-use password reset link generated for {target.display_name} "
                f"(valid {result['expiry_hours']}h). You can copy it or share via WhatsApp below.",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
        return redirect("accounts:user_detail", pk=target.pk)


class UserInvalidateResetLinksView(RolePermissionRequiredMixin, View):
    """System Admin POST endpoint to revoke all previous active password reset links for a user."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, pk):
        target = get_object_or_404(User, pk=pk)
        count = invalidate_user_reset_links(
            user=target,
            actor=request.user,
            ip_address=_get_client_ip(request),
        )
        if count:
            messages.warning(
                request,
                f"Invalidated {count} previous password reset link(s) for {target.display_name}.",
            )
        else:
            messages.info(request, "No active password reset links to invalidate.")
        return redirect("accounts:user_detail", pk=target.pk)


class AdminResetLinkConfirmView(View):
    """Public single-use password reset endpoint opened by the user from an admin-sent link."""

    template_name = "accounts/admin_reset_link_confirm.html"
    invalid_template_name = "accounts/admin_reset_link_invalid.html"

    def get(self, request, token):
        link, err = resolve_admin_reset_link(
            token,
            ip_address=_get_client_ip(request),
            mark_opened=True,
        )
        if link is None:
            return render(request, self.invalid_template_name, {"error_message": err}, status=400)
        form = AdminResetLinkSetPasswordForm(target_user=link.user)
        return render(
            request,
            self.template_name,
            {"form": form, "target_user": link.user, "link": link},
        )

    def post(self, request, token):
        link, err = resolve_admin_reset_link(
            token,
            ip_address=_get_client_ip(request),
            mark_opened=False,
        )
        if link is None:
            return render(request, self.invalid_template_name, {"error_message": err}, status=400)

        form = AdminResetLinkSetPasswordForm(request.POST, target_user=link.user)
        if form.is_valid():
            try:
                complete_admin_reset_link(
                    raw_token=token,
                    new_password=form.cleaned_data["new_password1"],
                    ip_address=_get_client_ip(request),
                )
                messages.success(
                    request,
                    "Your new password has been set successfully. You may now sign in.",
                )
                return redirect("login")
            except ValidationError as exc:
                form.add_error(None, "; ".join(exc.messages))
        return render(
            request,
            self.template_name,
            {"form": form, "target_user": link.user, "link": link},
        )


class UserCreateView(RolePermissionRequiredMixin, CreateView):
    """System Admin view to create a user account (starts PENDING until approved)."""

    model = User
    form_class = CustomUserCreationForm
    template_name = "accounts/user_form.html"
    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def form_valid(self, form):
        response = super().form_valid(form)
        AccountApprovalLog.objects.create(
            user=self.object,
            action=AccountApprovalAction.CREATED,
            from_status="",
            to_status=AccountStatus.PENDING,
            performed_by=self.request.user,
            ip_address=_get_client_ip(self.request),
            reason="Account created by System Admin (pending approval).",
            assigned_role=self.object.role,
        )
        messages.success(
            self.request,
            f"User account for {self.object.display_name} created as PENDING. Review and approve to enable login.",
        )
        return response

    def get_success_url(self):
        return reverse("accounts:user_detail", kwargs={"pk": self.object.pk})

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Create User Account"
        context["active_nav"] = "users"
        context["is_create"] = True
        return context


class UserUpdateView(RolePermissionRequiredMixin, UpdateView):
    """System Admin view to update a user's details or role."""

    model = User
    form_class = UserRoleUpdateForm
    template_name = "accounts/user_form.html"
    success_url = reverse_lazy("accounts:user_list")
    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(
            self.request,
            f"Updated {self.object.display_name} — Role: {self.object.get_role_display()}.",
        )
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = f"Edit User — {self.object.display_name}"
        context["active_nav"] = "users"
        context["is_create"] = False
        return context
