"""Views for viewing, amending (2/3 vote), and auditing G-10 constitutional rules."""

import csv
from datetime import datetime
import json

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views import View
from django.views.generic import FormView, ListView

from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    can_amend_constitution,
    can_manage_users,
)
from core.audit import delete_audit_log_entries, verify_audit_log_chain
from core.forms import ConstitutionAmendmentForm
from core.models import (
    AuditCategory,
    AuditDeletionRecord,
    AuditLog,
    ChangeType,
    ConstitutionSetting,
    ConstitutionSettingHistory,
    Notification,
    SettingCategory,
)


class ConstitutionSettingListView(LoginRequiredMixin, ListView):
    """Read-only directory of all active versioned constitutional rules (visible to all members)."""

    model = ConstitutionSetting
    template_name = "core/constitution_list.html"
    context_object_name = "settings_list"
    paginate_by = 60

    def get_queryset(self):
        qs = ConstitutionSetting.objects.select_related("last_amended_by").all()
        category = self.request.GET.get("category", "").strip()
        query = self.request.GET.get("q", "").strip()

        if category in SettingCategory.values:
            qs = qs.filter(category=category)
        if query:
            qs = qs.filter(
                Q(key__icontains=query)
                | Q(label__icontains=query)
                | Q(description__icontains=query)
                | Q(clause_reference__icontains=query)
            )
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Constitution Rules & Settings"
        context["active_nav"] = "constitution"
        context["category_choices"] = SettingCategory.choices
        context["current_category"] = self.request.GET.get("category", "").strip()
        context["current_query"] = self.request.GET.get("q", "").strip()
        context["can_amend"] = can_amend_constitution(self.request.user)
        context["amendment_count"] = ConstitutionSettingHistory.objects.filter(
            change_type=ChangeType.AMENDMENT
        ).count()
        return context


class ConstitutionSettingAmendView(RolePermissionRequiredMixin, FormView):
    """Record a 2/3-majority constitutional amendment for a specific rule."""

    template_name = "core/constitution_amend_form.html"
    form_class = ConstitutionAmendmentForm
    required_permission = PermissionCode.AMEND_CONSTITUTION

    def dispatch(self, request, *args, **kwargs):
        self.setting = get_object_or_404(
            ConstitutionSetting, key=self.kwargs["key"].strip().upper()
        )
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["setting"] = self.setting
        return kwargs

    def form_valid(self, form):
        data = form.cleaned_data
        history = self.setting.amend(
            new_value=data["new_value"],
            meeting_reference=data["meeting_reference"],
            amendment_date=data["amendment_date"],
            approved_by=self.request.user,
            total_eligible_members=data["total_eligible_members"],
            votes_in_favor=data["votes_in_favor"],
            votes_against=data["votes_against"],
            votes_abstained=data["votes_abstained"],
            approver_names=data["approver_names"],
            registrar_approved=data["registrar_approved"],
            registrar_reference=data["registrar_reference"],
            registrar_approval_date=data["registrar_approval_date"],
            reason=data["reason"],
        )
        messages.success(
            self.request,
            (
                f"Amended '{self.setting.label}' to {self.setting.formatted_value} "
                f"(v{history.version} — {history.votes_in_favor}/{history.total_eligible_members} votes)."
            ),
        )
        return redirect(self.get_success_url())

    def get_success_url(self):
        return reverse("core:constitution_history", kwargs={"key": self.setting.key})

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["setting"] = self.setting
        context["page_title"] = f"Amend Rule — {self.setting.label}"
        context["active_nav"] = "constitution"
        return context


class ConstitutionSettingHistoryView(LoginRequiredMixin, ListView):
    """Full version history of a single constitutional setting."""

    model = ConstitutionSettingHistory
    template_name = "core/constitution_setting_history.html"
    context_object_name = "history_entries"
    paginate_by = 25

    def dispatch(self, request, *args, **kwargs):
        self.setting = get_object_or_404(
            ConstitutionSetting, key=self.kwargs["key"].strip().upper()
        )
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        return (
            ConstitutionSettingHistory.objects.filter(setting=self.setting)
            .select_related("setting", "approved_by")
            .order_by("-version")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["setting"] = self.setting
        context["page_title"] = f"History — {self.setting.label}"
        context["active_nav"] = "constitution"
        context["can_amend"] = can_amend_constitution(self.request.user)
        return context


class AmendmentLogListView(LoginRequiredMixin, ListView):
    """System-wide audit log of constitutional adoptions and 2/3 amendments."""

    model = ConstitutionSettingHistory
    template_name = "core/amendment_log.html"
    context_object_name = "history_entries"
    paginate_by = 25

    def get_queryset(self):
        qs = ConstitutionSettingHistory.objects.select_related(
            "setting", "approved_by"
        ).all()
        scope = self.request.GET.get("scope", "amendments").strip().lower()
        if scope != "all":
            qs = qs.filter(change_type=ChangeType.AMENDMENT)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Constitutional Amendment Log"
        context["active_nav"] = "constitution"
        context["current_scope"] = self.request.GET.get("scope", "amendments").strip().lower()
        return context


class NotificationListView(LoginRequiredMixin, ListView):
    """Inbox of in-app notifications for the logged-in user (loan votes, status updates, etc.)."""

    model = Notification
    template_name = "core/notification_list.html"
    context_object_name = "notifications"
    paginate_by = 25

    def get_queryset(self):
        return Notification.objects.filter(recipient=self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Notifications"
        context["active_nav"] = "notifications"
        return context


class NotificationsDropdownView(LoginRequiredMixin, View):
    """HTMX partial rendering the top-bar unread notifications dropdown without page reload."""

    def get(self, request, *args, **kwargs):
        unread_qs = Notification.objects.filter(recipient=request.user, is_read=False)
        return render(
            request,
            "partials/notifications_dropdown.html",
            {
                "unread_notifications_count": unread_qs.count(),
                "recent_unread_notifications": list(unread_qs[:6]),
            },
        )


class NotificationMarkReadView(LoginRequiredMixin, View):
    """Mark a single notification as read and safely follow internal links only."""

    def post(self, request, pk, *args, **kwargs):
        from django.utils.http import url_has_allowed_host_and_scheme

        notification = get_object_or_404(Notification, pk=pk, recipient=request.user)
        notification.mark_read()
        if (
            request.POST.get("follow") == "1"
            and notification.link_url
            and url_has_allowed_host_and_scheme(
                notification.link_url,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            )
        ):
            return redirect(notification.link_url)
        if request.headers.get("HX-Request") == "true":
            unread_qs = Notification.objects.filter(recipient=request.user, is_read=False)
            response = render(
                request,
                "partials/notifications_dropdown.html",
                {
                    "unread_notifications_count": unread_qs.count(),
                    "recent_unread_notifications": list(unread_qs[:6]),
                },
            )
            response["HX-Trigger"] = json.dumps(
                {"g10:toast": {"message": "Notification marked as read.", "level": "info"}}
            )
            return response
        return redirect("core:notification_list")


class NotificationMarkAllReadView(LoginRequiredMixin, View):
    """Mark all unread notifications for the logged-in user as read."""

    def post(self, request, *args, **kwargs):
        from django.utils import timezone
        from core.cache_utils import invalidate_user_notifications_cache

        Notification.objects.filter(recipient=request.user, is_read=False).update(
            is_read=True, read_at=timezone.now()
        )
        invalidate_user_notifications_cache(request.user.id)
        if request.headers.get("HX-Request") == "true":
            response = render(
                request,
                "partials/notifications_dropdown.html",
                {
                    "unread_notifications_count": 0,
                    "recent_unread_notifications": [],
                },
            )
            response["HX-Trigger"] = json.dumps(
                {"g10:toast": {"message": "All notifications marked as read.", "level": "success"}}
            )
            return response
        messages.success(request, "All notifications marked as read.")
        return redirect("core:notification_list")


def _client_ip(request) -> str | None:
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def _filter_audit_log_queryset(params):
    """Apply shared category/module, date range, and search filters to AuditLog queryset."""
    qs = (
        AuditLog.objects.select_related("actor")
        .defer("metadata", "user_agent")
        .all()
    )
    category = (params.get("category") or "").strip()
    q = (params.get("q") or "").strip()
    date_from_str = (params.get("date_from") or "").strip()
    date_to_str = (params.get("date_to") or "").strip()
    date_from = parse_date(date_from_str) if date_from_str else None
    date_to = parse_date(date_to_str) if date_to_str else None

    if category in AuditCategory.values:
        qs = qs.filter(category=category)
    if date_from:
        start_dt = timezone.make_aware(datetime.combine(date_from, datetime.min.time()))
        qs = qs.filter(timestamp__gte=start_dt)
    if date_to:
        end_dt = timezone.make_aware(datetime.combine(date_to, datetime.max.time()))
        qs = qs.filter(timestamp__lte=end_dt)
    if q:
        qs = qs.filter(
            Q(actor_email__icontains=q)
            | Q(action__icontains=q)
            | Q(summary__icontains=q)
            | Q(target_repr__icontains=q)
        )
    return qs, {
        "category": category,
        "q": q,
        "date_from": date_from,
        "date_to": date_to,
        "date_from_str": date_from_str,
        "date_to_str": date_to_str,
    }


class AuditLogListView(RolePermissionRequiredMixin, ListView):
    """Audit Log Explorer with SHA-256 verification, CSV/Excel export, controlled System Admin deletion & Deletion History tab."""

    model = AuditLog
    template_name = "core/audit_log.html"
    context_object_name = "entries"
    paginate_by = 40
    required_permission = PermissionCode.VIEW_AUDIT_LOG

    def get_queryset(self):
        qs, self._filters = _filter_audit_log_queryset(self.request.GET)
        return qs

    def get_context_data(self, **kwargs):
        from core.system_settings_services import get_system_settings

        context = super().get_context_data(**kwargs)
        filters = getattr(self, "_filters", {})
        sys_cfg = get_system_settings()
        active_tab = (self.request.GET.get("tab") or "entries").strip().lower()
        if active_tab not in {"entries", "deletions"}:
            active_tab = "entries"

        is_admin = can_manage_users(self.request.user)
        allow_deletion = bool(getattr(sys_cfg, "allow_audit_log_deletion", True))

        context["page_title"] = "Security Audit Log"
        context["active_nav"] = "audit_log"
        context["active_tab"] = active_tab
        context["category_choices"] = AuditCategory.choices
        context["current_category"] = filters.get("category", "")
        context["current_query"] = filters.get("q", "")
        context["current_date_from"] = filters.get("date_from_str", "")
        context["current_date_to"] = filters.get("date_to_str", "")
        context["filtered_count"] = context["paginator"].count if context.get("paginator") else self.get_queryset().count()
        context["has_active_filter"] = bool(
            filters.get("category") or filters.get("q") or filters.get("date_from") or filters.get("date_to")
        )
        context["chain_status"] = verify_audit_log_chain()
        context["is_system_admin"] = is_admin
        context["allow_audit_log_deletion"] = allow_deletion
        context["can_delete_audit_logs"] = is_admin and allow_deletion
        context["deletion_records"] = AuditDeletionRecord.objects.select_related(
            "deleted_by", "target_user"
        ).all()[:100]
        context["deletion_records_count"] = AuditDeletionRecord.objects.count()
        return context


class AuditLogExportView(RolePermissionRequiredMixin, View):
    """Export filtered or selected Audit Log entries to CSV or Excel (.xlsx) prior to deletion or archiving."""

    required_permission = PermissionCode.VIEW_AUDIT_LOG

    def get(self, request, *args, **kwargs):
        fmt = (request.GET.get("format") or "csv").strip().lower()
        qs, filters = _filter_audit_log_queryset(request.GET)
        raw_ids = request.GET.getlist("entry_ids")
        selected_ids = [int(x) for x in raw_ids if str(x).isdigit()]
        if selected_ids:
            qs = qs.filter(pk__in=selected_ids)

        rows = list(qs.order_by("-sequence_number")[:10000])
        ts_label = timezone.localtime(timezone.now()).strftime("%Y%m%d_%H%M%S")
        headers = [
            "Sequence",
            "Timestamp",
            "Category",
            "Action",
            "Actor Email",
            "Actor Role",
            "IP Address",
            "Target",
            "Summary",
            "SHA-256 Hash",
        ]

        if fmt == "xlsx":
            from reports.exporters import render_report_excel

            data_rows = [
                [
                    e.sequence_number,
                    timezone.localtime(e.timestamp),
                    e.get_category_display(),
                    e.action,
                    e.actor_email,
                    e.actor_role,
                    e.ip_address or "",
                    e.target_repr or e.target_model or "",
                    e.summary,
                    e.entry_hash,
                ]
                for e in rows
            ]
            xlsx_bytes = render_report_excel(
                title="Security Audit Log Export",
                subtitle=f"{len(rows)} entries exported on {ts_label}",
                sheets=[{"name": "Audit Log", "headers": headers, "rows": data_rows}],
            )
            resp = HttpResponse(
                xlsx_bytes,
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            resp["Content-Disposition"] = f'attachment; filename="g10_audit_log_{ts_label}.xlsx"'
            return resp

        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="g10_audit_log_{ts_label}.csv"'
        writer = csv.writer(resp)
        writer.writerow(headers)
        for e in rows:
            writer.writerow(
                [
                    e.sequence_number,
                    timezone.localtime(e.timestamp).strftime("%Y-%m-%d %H:%M:%S"),
                    e.get_category_display(),
                    e.action,
                    e.actor_email,
                    e.actor_role,
                    e.ip_address or "",
                    e.target_repr or e.target_model or "",
                    e.summary,
                    e.entry_hash,
                ]
            )
        return resp


class AuditLogDeleteView(RolePermissionRequiredMixin, View):
    """
    System Admin-only endpoint for deleting single, selected (bulk), or filtered audit log entries.

    Strictly returns HTTP 403 for all other roles (including Auditor, Chairperson, Secretary).
    Requires password re-entry + typed reason and creates a permanent `AuditDeletionRecord`.
    """

    required_permission = PermissionCode.MANAGE_USERS_AND_ROLES

    def post(self, request, *args, **kwargs):
        scope = (request.POST.get("scope") or "bulk").strip().lower()
        password = request.POST.get("admin_password") or ""
        reason = request.POST.get("reason") or ""
        exported = request.POST.get("exported_before_delete") in {"1", "true", "on", "yes"}

        date_from = None
        date_to = None
        module_filter = ""
        search_filter = ""

        if scope == "single":
            entry_id = request.POST.get("entry_id")
            if not entry_id or not str(entry_id).isdigit():
                messages.error(request, "Invalid audit log entry selected.")
                return redirect("core:audit_log")
            target_qs = AuditLog.objects.filter(pk=int(entry_id))
            scope_type = "SINGLE"
        elif scope == "filtered":
            target_qs, filters = _filter_audit_log_queryset(request.POST)
            date_from = filters.get("date_from")
            date_to = filters.get("date_to")
            module_filter = filters.get("category", "")
            search_filter = filters.get("q", "")
            scope_type = "FILTERED"
        else:
            raw_ids = request.POST.getlist("entry_ids")
            selected_ids = [int(x) for x in raw_ids if str(x).isdigit()]
            if not selected_ids:
                messages.warning(request, "Select at least one audit log entry to delete.")
                return redirect("core:audit_log")
            target_qs = AuditLog.objects.filter(pk__in=selected_ids)
            scope_type = "BULK"

        try:
            rec = delete_audit_log_entries(
                actor=request.user,
                password=password,
                reason=reason,
                target_queryset=target_qs,
                scope_type=scope_type,
                date_from=date_from,
                date_to=date_to,
                module_filter=module_filter,
                search_filter=search_filter,
                ip_address=_client_ip(request),
                exported_before_delete=exported,
            )
            messages.success(
                request,
                f"Permanently deleted {rec.entries_deleted_count} audit log entry/entries. "
                f"Permanent Deletion Record #{rec.pk} has been logged in Deletion History.",
            )
        except PermissionDenied as exc:
            return HttpResponse(str(exc), status=403)
        except ValidationError as exc:
            err_msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
            messages.error(request, err_msg)

        return redirect("core:audit_log")
