"""Template context processor exposing cached `ConstitutionSetting` values and unread notifications."""

from django.core.cache import cache
from django.db import OperationalError, ProgrammingError

from core.cache_utils import NOTIF_USER_TTL, user_notifications_cache_key
from core.models import Notification
from core.services import get_all_typed_settings


def constitution_context(request):
    """Inject cached constitutional rules and cached unread notifications for the logged-in user."""
    context = {
        "CONSTITUTION": get_all_typed_settings(),
        "unread_notifications_count": 0,
        "recent_unread_notifications": [],
    }
    user = getattr(request, "user", None)
    if user and user.is_authenticated:
        cache_key = user_notifications_cache_key(user.id)
        cached = cache.get(cache_key)
        if cached is not None:
            context["unread_notifications_count"] = cached["count"]
            context["recent_unread_notifications"] = cached["recent"]
            return context
        try:
            unread_qs = Notification.objects.filter(recipient=user, is_read=False)
            recent_rows = list(
                unread_qs.values("id", "title", "message", "link_url", "created_at")[:6]
            )
            # Only execute a separate COUNT query if there are more than 5 unread items
            if len(recent_rows) <= 5:
                unread_count = len(recent_rows)
            else:
                unread_count = unread_qs.count()
            recent_payload = [
                {
                    "pk": r["id"],
                    "id": r["id"],
                    "title": r["title"],
                    "message": r["message"],
                    "link_url": r["link_url"],
                    "created_at": r["created_at"],
                }
                for r in recent_rows[:5]
            ]
            cache.set(
                cache_key,
                {"count": unread_count, "recent": recent_payload},
                timeout=NOTIF_USER_TTL,
            )
            context["unread_notifications_count"] = unread_count
            context["recent_unread_notifications"] = recent_payload
        except (OperationalError, ProgrammingError):
            pass
    return context
