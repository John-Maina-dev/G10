"""Template context processor exposing role permission flags for UI controls & role-filtered sidebar."""

from django.core.cache import cache
from django.db import OperationalError, ProgrammingError

from accounts.permissions import (
    PermissionCode,
    can_amend_constitution,
    can_audit_books,
    can_enact_governance_votes,
    can_form_welfare_committee,
    can_manage_discipline,
    can_manage_investments,
    can_manage_members,
    can_manage_migration,
    can_manage_users,
    can_prepare_dividends,
    can_raise_fines,
    can_record_money,
    can_vest_investment_shares,
    can_view_all_id_numbers,
    can_view_audit_log,
    can_view_migration,
    has_role_permission,
)
from core.cache_utils import (
    MEMBER_PROFILE_USER_TTL,
    PENDING_APPROVALS_COUNT_KEY,
    PENDING_APPROVALS_COUNT_TTL,
    SIGNATORY_USER_TTL,
    user_member_profile_cache_key,
    user_signatory_cache_key,
)

_NO_PROFILE_SENTINEL = "__NONE__"


def _get_cached_member_profile_stub(user):
    """Return a cached lightweight member stub (`pk`, `member_number`, `full_name`) with 0 warm queries."""
    key = user_member_profile_cache_key(user.id)
    cached = cache.get(key)
    if cached is not None:
        return None if cached == _NO_PROFILE_SENTINEL else cached
    try:
        from members.models import Member

        row = (
            Member.objects.filter(user_id=user.id)
            .values("id", "member_number", "full_name")
            .first()
        )
        if row is None:
            cache.set(key, _NO_PROFILE_SENTINEL, timeout=MEMBER_PROFILE_USER_TTL)
            return None
        stub = {
            "pk": row["id"],
            "id": row["id"],
            "member_number": row["member_number"],
            "full_name": row["full_name"],
        }
        cache.set(key, stub, timeout=MEMBER_PROFILE_USER_TTL)
        return stub
    except (OperationalError, ProgrammingError):
        return None


def _get_cached_is_signatory(user) -> bool:
    key = user_signatory_cache_key(user.id)
    cached = cache.get(key)
    if cached is not None:
        return bool(cached)
    try:
        from finance.accounting_models import MainBankSignatory

        val = MainBankSignatory.objects.filter(user=user, is_active=True).exists()
        cache.set(key, val, timeout=SIGNATORY_USER_TTL)
        return val
    except (OperationalError, ProgrammingError):
        return False


def _get_cached_pending_approvals_count() -> int:
    cached = cache.get(PENDING_APPROVALS_COUNT_KEY)
    if cached is not None:
        return int(cached)
    try:
        from accounts.models import AccountStatus, User

        cnt = User.objects.filter(account_status=AccountStatus.PENDING).count()
        cache.set(PENDING_APPROVALS_COUNT_KEY, cnt, timeout=PENDING_APPROVALS_COUNT_TTL)
        return cnt
    except (OperationalError, ProgrammingError):
        return 0


def role_permissions_context(request):
    """Provide reusable constitutional role flags and linked member stub to templates."""
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {
            "can_record_money": False,
            "can_manage_members": False,
            "can_manage_users": False,
            "can_amend_constitution": False,
            "can_raise_fines": False,
            "can_manage_discipline": False,
            "can_enact_governance_votes": False,
            "can_form_welfare_committee": False,
            "can_manage_investments": False,
            "can_vest_investment_shares": False,
            "can_prepare_dividends": False,
            "can_view_audit_log": False,
            "can_view_all_id_numbers": False,
            "can_view_all_statements": False,
            "can_view_banking": False,
            "can_view_discipline": False,
            "can_audit_books": False,
            "can_manage_migration": False,
            "can_view_migration": False,
            "current_member_profile": None,
            "pending_approvals_count": 0,
        }

    view_all = has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS)
    raise_fines = can_raise_fines(user)
    manage_disc = can_manage_discipline(user)
    manage_users = can_manage_users(user)
    is_signatory = False if view_all else _get_cached_is_signatory(user)

    return {
        "can_record_money": can_record_money(user),
        "can_manage_members": can_manage_members(user),
        "can_manage_users": manage_users,
        "can_amend_constitution": can_amend_constitution(user),
        "can_raise_fines": raise_fines,
        "can_manage_discipline": manage_disc,
        "can_enact_governance_votes": can_enact_governance_votes(user),
        "can_form_welfare_committee": can_form_welfare_committee(user),
        "can_manage_investments": can_manage_investments(user),
        "can_vest_investment_shares": can_vest_investment_shares(user),
        "can_prepare_dividends": can_prepare_dividends(user),
        "can_view_audit_log": can_view_audit_log(user),
        "can_view_all_id_numbers": can_view_all_id_numbers(user),
        "can_view_all_statements": view_all,
        "can_view_banking": view_all or is_signatory,
        "can_view_discipline": view_all or raise_fines or manage_disc,
        "can_audit_books": can_audit_books(user),
        "can_manage_migration": can_manage_migration(user),
        "can_view_migration": can_view_migration(user),
        "current_member_profile": _get_cached_member_profile_stub(user),
        "pending_approvals_count": _get_cached_pending_approvals_count() if manage_users else 0,
    }
