"""Views for viewing, amending (2/3 vote), and auditing G-10 constitutional rules."""

import json

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View
from django.views.generic import FormView, ListView

from accounts.permissions import (
    PermissionCode,
    RolePermissionRequiredMixin,
    can_amend_constitution,
)
from core.audit import verify_audit_log_chain
from core.forms import ConstitutionAmendmentForm
from core.models import (
    AuditCategory,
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


class AuditLogListView(RolePermissionRequiredMixin, ListView):
    """Read-only Immutable Audit Log Explorer with live SHA-256 hash-chain integrity verification."""

    model = AuditLog
    template_name = "core/audit_log.html"
    context_object_name = "entries"
    paginate_by = 40
    required_permission = PermissionCode.VIEW_AUDIT_LOG

    def get_queryset(self):
        qs = (
            AuditLog.objects.select_related("actor")
            .defer("metadata", "user_agent")
            .all()
        )
        category = self.request.GET.get("category", "").strip()
        q = self.request.GET.get("q", "").strip()
        if category in AuditCategory.values:
            qs = qs.filter(category=category)
        if q:
            qs = qs.filter(
                Q(actor_email__icontains=q)
                | Q(action__icontains=q)
                | Q(summary__icontains=q)
                | Q(target_repr__icontains=q)
            )
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["page_title"] = "Immutable Security Audit Log"
        context["active_nav"] = "audit_log"
        context["category_choices"] = AuditCategory.choices
        context["current_category"] = self.request.GET.get("category", "").strip()
        context["current_query"] = self.request.GET.get("q", "").strip()
        context["chain_status"] = verify_audit_log_chain()
        return context
