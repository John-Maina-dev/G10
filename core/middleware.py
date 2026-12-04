"""
Security & Audit Context Middleware for G-10 Self Help Group:
1. Enforces account status on every authenticated request: immediately logs out any
   session whose account is no longer ACTIVE (SUSPENDED, DEACTIVATED, REJECTED, PENDING).
2. Enforces Maintenance Mode from System Settings (HTTP 503 for non-System-Admin visitors,
   while still allowing System Admin login and management).
3. Enforces forced password change (`must_change_password`) before accessing the portal.
4. Enforces server-side idle session timeout dynamically from System Settings (while
   honoring explicit Django `G10_SESSION_IDLE_TIMEOUT_SECONDS` overrides).
5. Captures request actor, client IP (respecting `ip_logging_enabled`), and user agent
   in ContextVar for automatic immutable AuditLog attribution.
6. Logs HTTP 403 PermissionDenied events automatically into the immutable AuditLog.
7. Enforces `Cache-Control: no-store, no-cache, must-revalidate, private` on sensitive routes.
"""

import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect, render
from django.urls import reverse

from accounts.models import AccountStatus, User, UserRole
from core.audit import (
    clear_audit_request_context,
    record_audit_event,
    set_audit_request_context,
)
from core.models import AuditCategory

SENSITIVE_PATH_PREFIXES = (
    "/members/",
    "/fines/",
    "/governance/",
    "/loans/",
    "/welfare/",
    "/investments/",
    "/contributions/",
    "/reports/",
    "/accounts/",
    "/constitution/",
    "/settings/",
)

MAINTENANCE_EXEMPT_PREFIXES = (
    "/login/",
    "/logout/",
    "/health/",
    "/sw.js",
    "/static/",
    "/media/",
    "/admin/",
    "/mpesa/callback/",
    "/mpesa/c2b/",
)

FORCE_PASSWORD_EXEMPT_PREFIXES = (
    "/accounts/force-password-change/",
    "/logout/",
    "/static/",
    "/media/",
    "/health/",
    "/sw.js",
)


def _client_ip(request) -> str | None:
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def _safe_system_settings():
    try:
        from core.system_settings_services import get_system_settings

        return get_system_settings()
    except Exception:
        return None


def _is_system_admin(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    return bool(user.is_superuser or getattr(user, "role", None) == UserRole.SYSTEM_ADMIN)


class AuditAndSessionSecurityMiddleware:
    """Enforces account status, maintenance mode, forced password change, idle timeout & audit context."""

    SESSION_ACTIVITY_KEY = "_g10_last_activity_ts"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        sys_cfg = _safe_system_settings()
        ip_logging_enabled = getattr(sys_cfg, "ip_logging_enabled", True) if sys_cfg else True
        ip = _client_ip(request) if ip_logging_enabled else None
        ua = request.META.get("HTTP_USER_AGENT", "")

        user = getattr(request, "user", None)
        is_auth = bool(user is not None and user.is_authenticated)

        # 1. Account Status Enforcement: immediately log out any non-ACTIVE session
        #    Case A: `request.user` is still authenticated (e.g. custom backend / force_login)
        #    Case B: Django's `AuthenticationMiddleware` already rejected `get_user()` because
        #            `user_can_authenticate` returned False, leaving `_auth_user_id` in the session.
        kicked_user = None
        if is_auth:
            account_status = getattr(user, "account_status", AccountStatus.ACTIVE)
            if account_status != AccountStatus.ACTIVE or not user.is_active:
                kicked_user = user
        elif hasattr(request, "session"):
            session_uid = request.session.get("_auth_user_id")
            if session_uid:
                candidate = User.objects.filter(pk=session_uid).first()
                if candidate is not None and (
                    candidate.account_status != AccountStatus.ACTIVE or not candidate.is_active
                ):
                    kicked_user = candidate

        if kicked_user is not None:
            account_status = getattr(kicked_user, "account_status", "INACTIVE")
            blocked_msg = (
                kicked_user.get_login_blocked_message()
                if hasattr(kicked_user, "get_login_blocked_message")
                else "Your account is not active. Contact the admin."
            )
            record_audit_event(
                category=AuditCategory.SECURITY,
                action="SESSION_REVOKED_STATUS",
                actor=kicked_user,
                target=kicked_user,
                summary=(
                    f"Active session terminated for {kicked_user.email} "
                    f"because account status is {account_status}."
                ),
                ip_address=ip,
                user_agent=ua,
            )
            logout(request)
            messages.error(request, blocked_msg)
            return redirect(reverse("login"))

        # 2. Server-side idle session timeout check for authenticated users
        if is_auth:
            default_idle = 1800
            setting_idle = int(getattr(settings, "G10_SESSION_IDLE_TIMEOUT_SECONDS", default_idle))
            if setting_idle != default_idle:
                idle_limit = setting_idle
            elif sys_cfg and getattr(sys_cfg, "session_timeout_minutes", None):
                idle_limit = max(60, int(sys_cfg.session_timeout_minutes) * 60)
            else:
                idle_limit = default_idle

            now_ts = int(time.time())
            last_ts = request.session.get(self.SESSION_ACTIVITY_KEY)
            if last_ts is not None and (now_ts - int(last_ts)) > idle_limit:
                expired_user = user
                record_audit_event(
                    category=AuditCategory.AUTH,
                    action="SESSION_EXPIRED_IDLE",
                    actor=expired_user,
                    target=expired_user,
                    summary=f"Session expired for {expired_user.email} after {now_ts - int(last_ts)}s of inactivity.",
                    ip_address=ip,
                    user_agent=ua,
                )
                logout(request)
                messages.warning(
                    request,
                    "Your session expired due to inactivity. Please sign in again.",
                )
                return redirect(f"{reverse('login')}?next={request.get_full_path()}")
            request.session[self.SESSION_ACTIVITY_KEY] = now_ts

        # 3. Maintenance Mode enforcement (System Admin can always log in and manage the portal)
        if (
            sys_cfg is not None
            and getattr(sys_cfg, "maintenance_mode", False)
            and not _is_system_admin(user)
            and not request.path.startswith(MAINTENANCE_EXEMPT_PREFIXES)
        ):
            return render(
                request,
                "maintenance.html",
                {
                    "maintenance_message": sys_cfg.maintenance_message,
                },
                status=503,
            )

        # 4. Forced Password Change enforcement
        if (
            is_auth
            and getattr(user, "must_change_password", False)
            and not request.path.startswith(FORCE_PASSWORD_EXEMPT_PREFIXES)
        ):
            return redirect(reverse("accounts:force_password_change"))

        # 5. Bind audit context for the duration of this request
        set_audit_request_context(
            user=user,
            ip_address=ip,
            user_agent=ua,
        )
        try:
            response = self.get_response(request)
        finally:
            clear_audit_request_context()

        # 6. Record 403 PermissionDenied attempts into immutable AuditLog
        if response.status_code == 403 and user is not None:
            record_audit_event(
                category=AuditCategory.SECURITY,
                action="PERMISSION_DENIED",
                actor=user if user.is_authenticated else None,
                summary=f"HTTP 403 Forbidden on {request.method} {request.path}",
                metadata={"method": request.method, "path": request.path},
                ip_address=ip,
                user_agent=ua,
            )

        # 7. Prevent browser/proxy caching of sensitive member, NOK, financial, settings & audit pages
        if (
            user is not None
            and user.is_authenticated
            and request.path.startswith(SENSITIVE_PATH_PREFIXES)
        ):
            response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0, private"
            response["Pragma"] = "no-cache"

        return response

