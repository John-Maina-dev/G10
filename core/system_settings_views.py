"""
System Admin-only 12-tab System Settings Hub and maintenance action views.

Every endpoint enforces `PermissionCode.MANAGE_USERS_AND_ROLES` (System Admin only);
all other roles receive HTTP 403 Forbidden.
"""

from io import StringIO
from pathlib import Path
import platform
import tempfile

import django
from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from accounts.models import User, UserRole
from accounts.permissions import PermissionCode, RolePermissionRequiredMixin
from core.constants import ConstitutionKey
from core.models import ConstitutionSetting, ConstitutionSettingHistory
from core.system_settings_forms import (
    BrandingSettingsForm,
    DocumentSettingsForm,
    FinancialSettingsForm,
    GeneralSettingsForm,
    LoanSettingsForm,
    MaintenanceSettingsForm,
    MeetingSettingsForm,
    MpesaSettingsForm,
    NotificationSettingsForm,
    NotificationTemplateForm,
    SecuritySettingsForm,
)
from core.system_settings_models import (
    ModuleKey,
    NotificationTemplate,
    RoleModulePermission,
    SystemSetting,
    SystemSettingChangeLog,
)
from core.system_settings_services import (
    export_all_data_zip,
    log_setting_changes,
    reset_settings_tab_to_defaults,
    seed_all_system_settings,
    send_test_email,
    send_test_sms,
    sync_role_module_permissions_to_groups,
)
from members.models import Member

TAB_FORM_MAP = {
    "general": GeneralSettingsForm,
    "branding": BrandingSettingsForm,
    "financial": FinancialSettingsForm,
    "mpesa": MpesaSettingsForm,
    "loans": LoanSettingsForm,
    "meetings": MeetingSettingsForm,
    "notifications": NotificationSettingsForm,
    "security": SecuritySettingsForm,
    "documents": DocumentSettingsForm,
    "maintenance": MaintenanceSettingsForm,
}

ALL_TABS = (
    ("general", "General / Org", "bi-building"),
    ("branding", "Branding", "bi-palette"),
    ("financial", "Financial", "bi-bank"),
    ("mpesa", "M-Pesa (Daraja)", "bi-phone"),
    ("constitution", "Constitution Rules", "bi-book"),
    ("loans", "Loans", "bi-cash-coin"),
    ("meetings", "Meetings", "bi-calendar-event"),
    ("notifications", "Notifications", "bi-bell"),
    ("security", "Security", "bi-shield-lock"),
    ("documents", "Documents & Print", "bi-printer"),
    ("roles", "Roles & Permissions", "bi-person-gear"),
    ("maintenance", "Data & Maintenance", "bi-database-gear"),
    ("audit", "Settings Audit Log", "bi-clock-history"),
)
VALID_TAB_KEYS = {t[0] for t in ALL_TABS}


def _client_ip(request) -> str | None:
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


class SystemSettingsHubView(RolePermissionRequiredMixin, TemplateView):
    """Unified 12-tab System Settings administration workspace (System Admin only)."""

    template_name = "settings/system_settings.html"
    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def _active_tab(self) -> str:
        tab = (self.request.POST.get("active_tab") or self.request.GET.get("tab") or "general").strip().lower()
        return tab if tab in VALID_TAB_KEYS else "general"

    def _sync_linked_constitution_fields(self, tab: str, instance: SystemSetting) -> None:
        """Keep mirrored Loan/Meeting toggle fields synchronized with live ConstitutionSetting."""
        sync_pairs: list[tuple[str, str]] = []
        if tab == "loans":
            sync_pairs = [
                (ConstitutionKey.LONG_TERM_50PCT_INTERPRETATION, instance.unsecured_50pct_interpretation),
                (ConstitutionKey.LONG_TERM_LOAN_MAX_MONTHS, str(instance.long_term_max_months)),
                (ConstitutionKey.TOP_UP_MAX_TOTAL_MONTHS, str(instance.top_up_max_total_months)),
            ]
        elif tab == "meetings":
            sync_pairs = [
                (ConstitutionKey.REGULAR_MEETING_DAY, instance.regular_meeting_day),
                (ConstitutionKey.AGM_NOTICE_DAYS, str(instance.agm_notice_days)),
            ]
        elif tab == "financial":
            sync_pairs = [
                (ConstitutionKey.BANK_ACCOUNT_INSTITUTION, instance.main_bank_display),
            ]
        for key, new_raw in sync_pairs:
            ConstitutionSetting.objects.filter(key=key).update(raw_value=new_raw)
        if sync_pairs:
            from core.services import invalidate_constitution_cache

            invalidate_constitution_cache()

    def post(self, request, *args, **kwargs):
        tab = self._active_tab()
        form_cls = TAB_FORM_MAP.get(tab)
        if not form_cls:
            return redirect(f"{reverse('system_settings:hub')}?tab={tab}")

        instance = SystemSetting.get_solo()
        before_snapshot = {fname: getattr(instance, fname) for fname in form_cls.Meta.fields}
        form = form_cls(request.POST, request.FILES, instance=instance)
        if form.is_valid():
            updated = form.save(commit=False)
            updated.updated_by = request.user
            updated.save()
            self._sync_linked_constitution_fields(tab, updated)
            changed_count = log_setting_changes(
                tab=tab,
                before_snapshot=before_snapshot,
                instance=updated,
                changed_by=request.user,
                ip_address=_client_ip(request),
            )
            messages.success(
                request,
                f"Saved successfully ({changed_count} setting(s) updated)."
                if changed_count
                else "Saved successfully (no values changed).",
            )
            return redirect(f"{reverse('system_settings:hub')}?tab={tab}")

        messages.error(request, "Please correct the highlighted validation errors below.")
        return self.render_to_response(self.get_context_data(bound_tab=tab, bound_form=form))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        instance = SystemSetting.get_solo()
        active_tab = kwargs.get("bound_tab") or self._active_tab()
        bound_form = kwargs.get("bound_form")

        # Ensure notification templates & role-module rows exist on first open
        if not NotificationTemplate.objects.exists() or not RoleModulePermission.objects.exists():
            seed_all_system_settings()

        forms_by_tab = {}
        for tab_key, f_cls in TAB_FORM_MAP.items():
            if bound_form is not None and tab_key == active_tab:
                forms_by_tab[tab_key] = bound_form
            else:
                forms_by_tab[tab_key] = f_cls(instance=instance)

        context["page_title"] = "System Settings"
        context["active_nav"] = "system_settings"
        context["all_tabs"] = ALL_TABS
        context["active_tab"] = active_tab
        context["sys_obj"] = instance
        context["forms_by_tab"] = forms_by_tab
        context["has_reset"] = active_tab in TAB_FORM_MAP

        # Tab 4: M-Pesa (Daraja) Callback URLs preview
        if active_tab == "mpesa":
            from mpesa.services import build_callback_urls

            context["mpesa_callback_urls"] = build_callback_urls(self.request)

        # Tab 4: Constitution Rules & Amendment History
        if active_tab == "constitution":
            context["constitution_rules"] = ConstitutionSetting.objects.select_related(
                "last_amended_by"
            ).all()
            context["recent_amendments"] = ConstitutionSettingHistory.objects.select_related(
                "setting", "approved_by"
            ).order_by("-recorded_at")[:15]

        # Tab 7: Notification Templates
        if active_tab == "notifications":
            context["notification_templates"] = NotificationTemplate.objects.all()

        # Tab 10: Roles & Permissions Matrix
        if active_tab == "roles":
            selected_role = (self.request.GET.get("role") or UserRole.TREASURER).strip()
            if selected_role not in UserRole.values:
                selected_role = UserRole.TREASURER
            context["role_choices"] = UserRole.choices
            context["selected_role"] = selected_role
            context["role_matrix_rows"] = RoleModulePermission.objects.filter(
                role=selected_role
            ).order_by("module_key")

        # Tab 11: System Information
        if active_tab == "maintenance":
            context["system_info"] = {
                "django_version": django.get_version(),
                "python_version": platform.python_version(),
                "db_engine": settings.DATABASES["default"]["ENGINE"].rsplit(".", 1)[-1],
                "cache_backend": settings.CACHES["default"]["BACKEND"].rsplit(".", 1)[-1],
                "total_users": User.objects.count(),
                "total_members": Member.objects.count(),
                "last_backup_at": instance.last_backup_at,
                "debug_mode": settings.DEBUG,
            }

        # Tab 12: Filterable Settings Audit Log
        if active_tab == "audit":
            log_qs = SystemSettingChangeLog.objects.select_related("changed_by").all()
            log_tab = self.request.GET.get("log_tab", "").strip()
            log_q = self.request.GET.get("log_q", "").strip()
            if log_tab:
                log_qs = log_qs.filter(tab=log_tab)
            if log_q:
                log_qs = log_qs.filter(
                    Q(field_label__icontains=log_q)
                    | Q(old_value__icontains=log_q)
                    | Q(new_value__icontains=log_q)
                    | Q(note__icontains=log_q)
                    | Q(changed_by__email__icontains=log_q)
                )
            paginator = Paginator(log_qs, 25)
            context["audit_page"] = paginator.get_page(self.request.GET.get("page"))
            context["log_tab"] = log_tab
            context["log_q"] = log_q

        return context


class SystemSettingsResetTabView(RolePermissionRequiredMixin, View):
    """Reset a specific System Settings tab back to constitutional defaults."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, tab):
        if tab not in TAB_FORM_MAP:
            messages.error(request, "Invalid settings tab.")
            return redirect("system_settings:hub")
        count = reset_settings_tab_to_defaults(
            tab=tab,
            actor=request.user,
            ip_address=_client_ip(request),
        )
        messages.success(request, f"Reset '{tab}' settings to defaults ({count} field(s) restored).")
        return redirect(f"{reverse('system_settings:hub')}?tab={tab}")


class SystemSettingsTestEmailView(RolePermissionRequiredMixin, View):
    """Dispatch a test email using live SMTP settings."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request):
        to_email = (request.POST.get("test_email") or request.user.email or "").strip()
        if not to_email:
            messages.error(request, "Please enter a recipient email address for the test.")
        else:
            ok, msg = send_test_email(to_email)
            if ok:
                messages.success(request, msg)
            else:
                messages.error(request, msg)
        return redirect(f"{reverse('system_settings:hub')}?tab=notifications")


class SystemSettingsTestSMSView(RolePermissionRequiredMixin, View):
    """Dispatch a test SMS using live SMS gateway settings."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request):
        to_phone = (request.POST.get("test_phone") or request.user.phone_number or "").strip()
        if not to_phone:
            messages.error(request, "Please enter a Kenyan phone number for the test SMS.")
        else:
            ok, msg = send_test_sms(to_phone)
            if ok:
                messages.success(request, msg)
            else:
                messages.error(request, msg)
        return redirect(f"{reverse('system_settings:hub')}?tab=notifications")


class NotificationTemplateUpdateView(RolePermissionRequiredMixin, View):
    """Save edits to an individual editable NotificationTemplate."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, pk):
        tpl = get_object_or_404(NotificationTemplate, pk=pk)
        old_subject = tpl.subject_template
        form = NotificationTemplateForm(request.POST, instance=tpl)
        if form.is_valid():
            form.save()
            SystemSettingChangeLog.objects.create(
                tab="notifications",
                field_name=f"template:{tpl.event_key}",
                field_label=f"Template — {tpl.label}",
                old_value=old_subject,
                new_value=tpl.subject_template,
                changed_by=request.user,
                ip_address=_client_ip(request),
                note="Updated notification template.",
            )
            messages.success(request, f"Saved notification template '{tpl.label}'.")
        else:
            messages.error(request, "Please check the notification template fields.")
        return redirect(f"{reverse('system_settings:hub')}?tab=notifications")


class RolePermissionsUpdateView(RolePermissionRequiredMixin, View):
    """Save editable Role × Module permission matrix and mirror into Django Groups."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request):
        role = (request.POST.get("role") or "").strip()
        if role not in UserRole.values:
            messages.error(request, "Invalid role selected.")
            return redirect(f"{reverse('system_settings:hub')}?tab=roles")

        rows = RoleModulePermission.objects.filter(role=role)
        updated_modules = []
        for row in rows:
            mk = row.module_key
            new_vals = (
                request.POST.get(f"perm_{mk}_view") == "on",
                request.POST.get(f"perm_{mk}_add") == "on",
                request.POST.get(f"perm_{mk}_edit") == "on",
                request.POST.get(f"perm_{mk}_approve") == "on",
                request.POST.get(f"perm_{mk}_delete") == "on",
            )
            old_vals = (row.can_view, row.can_add, row.can_edit, row.can_approve, row.can_delete)
            if new_vals != old_vals:
                row.can_view, row.can_add, row.can_edit, row.can_approve, row.can_delete = new_vals
                row.save()
                updated_modules.append(mk)

        sync_role_module_permissions_to_groups()
        if updated_modules:
            SystemSettingChangeLog.objects.create(
                tab="roles",
                field_name=f"role_matrix:{role}",
                field_label=f"Role Permissions ({role})",
                old_value="previous matrix",
                new_value=f"Updated modules: {', '.join(updated_modules)}",
                changed_by=request.user,
                ip_address=_client_ip(request),
                note="Synced with Django Groups.",
            )
        messages.success(request, f"Saved successfully — updated Django Group permissions for {role}.")
        return redirect(f"{reverse('system_settings:hub')}?tab=roles&role={role}")


class SystemBackupDownloadView(RolePermissionRequiredMixin, View):
    """Run verified `backup_g10` command, record `last_backup_at`, and download ZIP."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request):
        with tempfile.TemporaryDirectory(prefix="g10_web_backup_") as tmp_dir:
            call_command("backup_g10", output_dir=tmp_dir, keep=1, verbosity=0)
            zips = sorted(Path(tmp_dir).glob("*.zip"))
            if not zips:
                messages.error(request, "Backup archive could not be generated.")
                return redirect(f"{reverse('system_settings:hub')}?tab=maintenance")
            zip_path = zips[-1]
            data = zip_path.read_bytes()
            filename = zip_path.name

        sys_obj = SystemSetting.get_solo()
        sys_obj.last_backup_at = timezone.now()
        sys_obj.save(update_fields=["last_backup_at", "updated_at"])

        resp = HttpResponse(data, content_type="application/zip")
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        resp["Content-Length"] = str(len(data))
        resp["Cache-Control"] = "private, no-store"
        return resp


class SystemExportAllDataView(RolePermissionRequiredMixin, View):
    """Export all G-10 records as a downloadable JSON ZIP archive."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request):
        data = export_all_data_zip()
        stamp = timezone.localtime(timezone.now()).strftime("%Y%m%d_%H%M%S")
        resp = HttpResponse(data, content_type="application/zip")
        resp["Content-Disposition"] = f'attachment; filename="g10_data_export_{stamp}.zip"'
        resp["Content-Length"] = str(len(data))
        resp["Cache-Control"] = "private, no-store"
        return resp


class SystemDownloadImportTemplateView(RolePermissionRequiredMixin, View):
    """Download blank CSV member import template."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def get(self, request):
        with tempfile.TemporaryDirectory(prefix="g10_tpl_") as tmp_dir:
            out_path = Path(tmp_dir) / "g10_members_import_template.csv"
            call_command("import_g10_members", generate_template=str(out_path), verbosity=0)
            data = out_path.read_bytes()
        resp = HttpResponse(data, content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = 'attachment; filename="g10_members_import_template.csv"'
        return resp


class SystemImportMembersView(RolePermissionRequiredMixin, View):
    """Import members from uploaded CSV or Excel (.xlsx) file via `import_g10_members`."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request):
        upload = request.FILES.get("import_file")
        dry_run = request.POST.get("dry_run") == "1"
        update_existing = request.POST.get("update_existing") == "1"
        if not upload:
            messages.error(request, "Please select a .csv or .xlsx file to import.")
            return redirect(f"{reverse('system_settings:hub')}?tab=maintenance")

        ext = Path(upload.name).suffix.lower()
        if ext not in {".csv", ".xlsx"}:
            messages.error(request, "Only .csv and .xlsx files are supported for member import.")
            return redirect(f"{reverse('system_settings:hub')}?tab=maintenance")

        with tempfile.TemporaryDirectory(prefix="g10_web_import_") as tmp_dir:
            tmp_file = Path(tmp_dir) / f"upload{ext}"
            with tmp_file.open("wb") as fh:
                for chunk in upload.chunks():
                    fh.write(chunk)
            out = StringIO()
            try:
                call_command(
                    "import_g10_members",
                    str(tmp_file),
                    dry_run=dry_run,
                    update_existing=update_existing,
                    stdout=out,
                )
                messages.success(request, out.getvalue().strip() or "Member import completed.")
            except CommandError as exc:
                messages.error(request, f"Import failed: {exc}")
        return redirect(f"{reverse('system_settings:hub')}?tab=maintenance")


class SystemSettingsTestMpesaView(RolePermissionRequiredMixin, View):
    """Test Safaricom Daraja OAuth connection using live encrypted System Settings."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request):
        from mpesa.daraja import DarajaAPIError, test_daraja_connection

        try:
            res = test_daraja_connection()
            messages.success(request, res["message"])
        except DarajaAPIError as exc:
            messages.error(request, f"Daraja connection test failed: {exc}")
        return redirect(f"{reverse('system_settings:hub')}?tab=mpesa")


class SystemSettingsRegisterC2BView(RolePermissionRequiredMixin, View):
    """Register C2B Validation & Confirmation URLs with Safaricom Daraja."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request):
        from mpesa.daraja import DarajaAPIError, register_c2b_urls
        from mpesa.services import build_callback_urls

        urls = build_callback_urls(request)
        if not urls["c2b_validation"] or not urls["c2b_confirmation"]:
            messages.error(request, "Configure the public HTTPS Callback Base URL first.")
            return redirect(f"{reverse('system_settings:hub')}?tab=mpesa")
        try:
            res = register_c2b_urls(
                validation_url=urls["c2b_validation"],
                confirmation_url=urls["c2b_confirmation"],
            )
            desc = res.get("ResponseDescription") or "C2B URLs registered successfully."
            messages.success(request, f"Daraja C2B Registration: {desc}")
        except DarajaAPIError as exc:
            messages.error(request, f"Daraja C2B URL registration failed: {exc}")
        return redirect(f"{reverse('system_settings:hub')}?tab=mpesa")


class SystemClearCacheView(RolePermissionRequiredMixin, View):
    """Flush Django's cache backend immediately."""

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request):
        cache.clear()
        messages.success(request, "Application cache cleared successfully.")
        return redirect(f"{reverse('system_settings:hub')}?tab=maintenance")

