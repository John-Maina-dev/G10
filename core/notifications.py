"""
Multi-channel notification dispatch helpers for G-10 Self Help Group:
- In-app `Notification` records
- Email via Django's configured mailer
- SMS-ready pluggable integration (`core.sms`) with `SMSLog` audit persistence
"""

from collections.abc import Iterable

from django.conf import settings
from django.core.mail import send_mail
from django.db import OperationalError, ProgrammingError

from core.models import Notification, NotificationCategory, SMSLog
from core.sms import dispatch_sms


def notify_users(
    *,
    recipients: Iterable,
    title: str,
    message: str,
    category: str = NotificationCategory.GENERAL,
    link_url: str = "",
    send_email: bool = True,
    send_sms: bool = False,
) -> list[Notification]:
    """
    Create in-app `Notification` records for every active, distinct recipient User,
    optionally dispatch email notifications, and optionally dispatch SMS via the
    pluggable SMS-ready gateway (`core.sms`).

    Strictly suppressed (returns `[]`, sends zero email/SMS/in-app alerts) whenever
    Data Migration Mode is enabled in System Settings.
    """
    from core.migration_guard import is_migration_mode_active

    if is_migration_mode_active():
        return []

    seen_ids: set[int] = set()
    unique_users = []
    for user in recipients:
        if user is None or not getattr(user, "is_active", False):
            continue
        if user.pk in seen_ids:
            continue
        seen_ids.add(user.pk)
        unique_users.append(user)

    if not unique_users:
        return []

    created = Notification.objects.bulk_create(
        [
            Notification(
                recipient=user,
                category=category,
                title=title[:200],
                message=message,
                link_url=link_url[:255],
            )
            for user in unique_users
        ]
    )

    try:
        from core.system_settings_services import get_system_settings, send_email_with_system_settings

        sys_cfg = get_system_settings()
        group_name = sys_cfg.group_name or settings.GROUP_NAME
        group_location = sys_cfg.location_display or settings.GROUP_LOCATION
    except Exception:
        sys_cfg = None
        send_email_with_system_settings = None
        group_name = settings.GROUP_NAME
        group_location = settings.GROUP_LOCATION

    if send_email:
        from_email = getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@g10-kitale.or.ke")
        subject = f"[{group_name}] {title}"
        for user in unique_users:
            if user.email:
                body = f"Hello {user.display_name},\n\n{message}\n"
                if link_url:
                    body += f"\nOpen in portal: {link_url}\n"
                body += f"\n— {group_name}, {group_location}"
                if send_email_with_system_settings is not None:
                    send_email_with_system_settings(
                        subject=subject,
                        body=body,
                        recipient_list=[user.email],
                        fail_silently=True,
                    )
                else:
                    send_mail(
                        subject=subject,
                        message=body,
                        from_email=from_email,
                        recipient_list=[user.email],
                        fail_silently=True,
                    )

    if send_sms:
        sms_text = f"[{group_name}] {title}: {message}"
        for user in unique_users:
            phone = getattr(user, "phone_number", "") or ""
            res = dispatch_sms(phone_number=phone, message=sms_text)
            try:
                SMSLog.objects.create(
                    recipient=user,
                    phone_number=res.recipient_phone or phone[:30],
                    category=category,
                    message=sms_text[:480],
                    provider=res.provider,
                    status=res.status,
                    provider_message_id=res.provider_message_id,
                    error_message=res.error[:255],
                )
            except (OperationalError, ProgrammingError):
                pass

    return created


def notify_user(
    *,
    recipient,
    title: str,
    message: str,
    category: str = NotificationCategory.GENERAL,
    link_url: str = "",
    send_email: bool = True,
    send_sms: bool = False,
) -> Notification | None:
    """Convenience helper to notify a single user across in-app, email, and optional SMS."""
    results = notify_users(
        recipients=[recipient],
        title=title,
        message=message,
        category=category,
        link_url=link_url,
        send_email=send_email,
        send_sms=send_sms,
    )
    return results[0] if results else None
