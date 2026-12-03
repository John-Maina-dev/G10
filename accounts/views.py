"""Views for authentication, self-registration, System Admin approvals, user lifecycle & password resets."""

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
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.generic import CreateView, DetailView, FormView, ListView, TemplateView, UpdateView

from accounts.forms import (
    ActiveAccountPasswordResetForm,
    AdminResetPasswordForm,
    ApproveAssignRoleForm,
    CustomUserCreationForm,
    EmailOrPhoneAuthenticationForm,
    ForcePasswordChangeForm,
    RejectAccountForm,
    SelfRegistrationForm,
    UserRoleUpdateForm,
)
from accounts.models import AccountApprovalAction, AccountApprovalLog, AccountStatus, User, UserRole
from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    get_role_permission_descriptions,
)
from accounts.services import (
    admin_reset_user_password,
    approve_user_account,
    bulk_approve_users,
    change_user_account_status,
    register_pending_user,
    reject_user_account,
    set_force_password_change,
)
from core.audit import record_audit_event
from core.models import AuditCategory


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
        context["approval_history"] = target.approval_history.all()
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
    """System Admin view to list, search, and filter all user accounts, statuses, and roles."""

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
        if status in AccountStatus.values:
            queryset = queryset.filter(account_status=status)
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
        return context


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
