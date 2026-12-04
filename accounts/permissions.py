"""
Centralized constitutional Role-Based Access Control (RBAC) for G-10.

Key constitutional invariants enforced here:
- ONLY the Treasurer may record money (collections, repayments, refunds, etc.).
- ONLY the Secretary and the member themselves may view or manage Next of Kin.
- ONLY the Chief Whip records meeting attendance/time-keeping and issues fines.
- ONLY the Auditor submits formal Audit Reports and conducts independent audits.
- ONLY System Admin manages system user accounts and role assignments.
"""

from functools import wraps

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied

from accounts.models import UserRole


class PermissionCode:
    """Canonical permission codes mapped to G-10 constitutional roles."""

    # Strict single-role constitutional authorities
    RECORD_MONEY = "record_money"
    VIEW_NEXT_OF_KIN = "view_next_of_kin"
    MANAGE_NEXT_OF_KIN = "manage_next_of_kin"
    RECORD_ATTENDANCE_AND_FINES = "record_attendance_and_fines"
    CALL_EMERGENCY_MEETING = "call_emergency_meeting"
    AUDIT_BOOKS = "audit_books"
    MANAGE_USERS_AND_ROLES = "manage_users_and_roles"

    # Shared officer/member authorities
    VIEW_MEMBERS = "view_members"
    MANAGE_MEMBERS = "manage_members"
    VIEW_ALL_STATEMENTS = "view_all_statements"
    MANAGE_MEETINGS_AND_MINUTES = "manage_meetings_and_minutes"
    SIGN_MAIN_BANK_VOUCHER = "sign_main_bank_voucher"
    MANAGE_GOVERNANCE = "manage_governance"
    AMEND_CONSTITUTION = "amend_constitution"
    MANAGE_DISCIPLINE = "manage_discipline"
    FORM_WELFARE_COMMITTEE = "form_welfare_committee"
    MANAGE_LOANS = "manage_loans"
    MANAGE_WELFARE = "manage_welfare"
    MANAGE_INVESTMENTS = "manage_investments"
    VIEW_SENSITIVE_ID_NUMBERS = "view_sensitive_id_numbers"
    VIEW_AUDIT_LOG = "view_audit_log"


# Role -> allowed permission codes matrix (explicit, no accidental superuser leaks
# for strict constitutional walls like `RECORD_MONEY` and `VIEW_NEXT_OF_KIN`).
ROLE_PERMISSION_MATRIX: dict[str, set[str]] = {
    PermissionCode.RECORD_MONEY: {
        UserRole.TREASURER,
    },
    PermissionCode.VIEW_NEXT_OF_KIN: {
        UserRole.SECRETARY,
    },
    PermissionCode.MANAGE_NEXT_OF_KIN: {
        UserRole.SECRETARY,
    },
    PermissionCode.RECORD_ATTENDANCE_AND_FINES: {
        UserRole.CHIEF_WHIP,
    },
    PermissionCode.CALL_EMERGENCY_MEETING: {
        UserRole.CHAIRPERSON,
    },
    PermissionCode.AUDIT_BOOKS: {
        UserRole.AUDITOR,
    },
    PermissionCode.MANAGE_USERS_AND_ROLES: {
        UserRole.SYSTEM_ADMIN,
    },
    PermissionCode.VIEW_MEMBERS: {
        UserRole.CHAIRPERSON,
        UserRole.SECRETARY,
        UserRole.TREASURER,
        UserRole.CHIEF_WHIP,
        UserRole.AUDITOR,
        UserRole.MEMBER,
        UserRole.SYSTEM_ADMIN,
    },
    PermissionCode.MANAGE_MEMBERS: {
        UserRole.CHAIRPERSON,
        UserRole.SECRETARY,
        UserRole.SYSTEM_ADMIN,
    },
    PermissionCode.VIEW_ALL_STATEMENTS: {
        UserRole.TREASURER,
        UserRole.AUDITOR,
        UserRole.CHAIRPERSON,
        UserRole.SECRETARY,
        UserRole.SYSTEM_ADMIN,
    },
    PermissionCode.MANAGE_MEETINGS_AND_MINUTES: {
        UserRole.CHAIRPERSON,
        UserRole.SECRETARY,
    },
    PermissionCode.SIGN_MAIN_BANK_VOUCHER: {
        UserRole.CHAIRPERSON,
        UserRole.TREASURER,
        UserRole.SECRETARY,
    },
    PermissionCode.MANAGE_GOVERNANCE: {
        UserRole.CHAIRPERSON,
        UserRole.SECRETARY,
    },
    PermissionCode.AMEND_CONSTITUTION: {
        UserRole.CHAIRPERSON,
        UserRole.SECRETARY,
        UserRole.SYSTEM_ADMIN,
    },
    PermissionCode.MANAGE_DISCIPLINE: {
        UserRole.CHIEF_WHIP,
        UserRole.CHAIRPERSON,
        UserRole.SECRETARY,
    },
    PermissionCode.FORM_WELFARE_COMMITTEE: {
        UserRole.CHAIRPERSON,
    },
    PermissionCode.MANAGE_LOANS: {
        UserRole.CHAIRPERSON,
        UserRole.TREASURER,
        UserRole.SECRETARY,
    },
    PermissionCode.MANAGE_WELFARE: {
        UserRole.CHAIRPERSON,
        UserRole.TREASURER,
        UserRole.SECRETARY,
    },
    PermissionCode.MANAGE_INVESTMENTS: {
        UserRole.CHAIRPERSON,
        UserRole.TREASURER,
        UserRole.SECRETARY,
    },
    PermissionCode.VIEW_SENSITIVE_ID_NUMBERS: {
        UserRole.SECRETARY,
        UserRole.CHAIRPERSON,
        UserRole.AUDITOR,
        UserRole.SYSTEM_ADMIN,
    },
    PermissionCode.VIEW_AUDIT_LOG: {
        UserRole.AUDITOR,
        UserRole.CHAIRPERSON,
        UserRole.SECRETARY,
        UserRole.SYSTEM_ADMIN,
    },
}

PERMISSION_LABELS: dict[str, str] = {
    PermissionCode.RECORD_MONEY: "Record financial collections, disbursements & refunds (Treasurer only)",
    PermissionCode.VIEW_NEXT_OF_KIN: "View confidential Next of Kin records (Secretary & own member)",
    PermissionCode.MANAGE_NEXT_OF_KIN: "Update confidential Next of Kin records (Secretary & own member)",
    PermissionCode.RECORD_ATTENDANCE_AND_FINES: "Record meeting attendance, time-keeping & fines (Chief Whip only)",
    PermissionCode.CALL_EMERGENCY_MEETING: "Call Emergency Meetings at short notice (Chairperson only)",
    PermissionCode.AUDIT_BOOKS: "Audit financial books & submit Audit Reports (Auditor only)",
    PermissionCode.MANAGE_USERS_AND_ROLES: "Manage user accounts & system roles (System Admin only)",
    PermissionCode.VIEW_MEMBERS: "View member directory & profiles",
    PermissionCode.MANAGE_MEMBERS: "Add & edit member profiles and membership status",
    PermissionCode.VIEW_ALL_STATEMENTS: "View financial statements for all members",
    PermissionCode.MANAGE_MEETINGS_AND_MINUTES: "Schedule meetings, issue notices & record minutes",
    PermissionCode.SIGN_MAIN_BANK_VOUCHER: "Co-sign I&M Bank Kitale main account payment vouchers",
    PermissionCode.MANAGE_GOVERNANCE: "Manage officer elections, handovers & constitutional amendments",
    PermissionCode.AMEND_CONSTITUTION: "Record approved 2/3 constitutional setting amendments (Chairperson, Secretary, System Admin)",
    PermissionCode.MANAGE_DISCIPLINE: "Issue suspensions and recommend member expulsions (Chief Whip, Chairperson, Secretary)",
    PermissionCode.FORM_WELFARE_COMMITTEE: "Form and dissolve Interim Welfare Committees (Chairperson only)",
    PermissionCode.MANAGE_LOANS: "Administer loan applications & collateral verification",
    PermissionCode.MANAGE_WELFARE: "Administer welfare claims & Interim Welfare Committees",
    PermissionCode.MANAGE_INVESTMENTS: "Administer investment projects & project accounts",
    PermissionCode.VIEW_SENSITIVE_ID_NUMBERS: "View unmasked member National ID / Passport numbers",
    PermissionCode.VIEW_AUDIT_LOG: "Inspect the immutable system Audit Log & verify hash-chain integrity",
}


def has_role_permission(user, permission_code: str) -> bool:
    """Return True if an authenticated, ACTIVE user holds `permission_code` by role."""
    from accounts.models import AccountStatus

    if (
        not user
        or not user.is_authenticated
        or not user.is_active
        or getattr(user, "account_status", None) != AccountStatus.ACTIVE
    ):
        return False
    allowed_roles = ROLE_PERMISSION_MATRIX.get(permission_code, set())
    return getattr(user, "role", None) in allowed_roles


def get_role_permission_descriptions(user) -> list[str]:
    """Return human-readable descriptions of every permission granted to `user`."""
    if not user or not user.is_authenticated or not user.is_active:
        return []
    return [
        label
        for code, label in PERMISSION_LABELS.items()
        if has_role_permission(user, code)
    ]


# =============================================================================
# Domain-Specific Constitutional Permission Helpers
# =============================================================================


def can_record_money(user) -> bool:
    """Strictly ONLY the Treasurer is permitted to record money."""
    return has_role_permission(user, PermissionCode.RECORD_MONEY)


def can_view_next_of_kin(user, member) -> bool:
    """
    Confidentiality rule: ONLY the Secretary and the member themselves
    may view a member's Next of Kin nominations.
    """
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if has_role_permission(user, PermissionCode.VIEW_NEXT_OF_KIN):
        return True
    if member is not None and member.user_id is not None and member.user_id == user.id:
        return True
    return False


def can_manage_next_of_kin(user, member) -> bool:
    """
    Confidentiality rule: ONLY the Secretary and the member themselves
    may add, edit, or delete a member's Next of Kin nominations.
    """
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if has_role_permission(user, PermissionCode.MANAGE_NEXT_OF_KIN):
        return True
    if member is not None and member.user_id is not None and member.user_id == user.id:
        return True
    return False


def can_manage_members(user) -> bool:
    """Secretary, Chairperson, and System Admin may add or edit member profiles."""
    return has_role_permission(user, PermissionCode.MANAGE_MEMBERS)


def can_delete_members(user) -> bool:
    """Strictly ONLY the Super Admin / System Admin may delete, archive, or restore member records."""
    from accounts.models import AccountStatus

    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and getattr(user, "account_status", None) == AccountStatus.ACTIVE
        and (user.is_superuser or getattr(user, "role", None) == UserRole.SYSTEM_ADMIN)
    )


def can_view_member_statement(user, member) -> bool:
    """
    Members may always view their own statement.
    Treasurer, Auditor, Chairperson, Secretary, and System Admin may view any member's statement.
    """
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if member is not None and member.user_id is not None and member.user_id == user.id:
        return True
    return has_role_permission(user, PermissionCode.VIEW_ALL_STATEMENTS)


def can_manage_users(user) -> bool:
    """Only System Admin manages user accounts and role assignments."""
    return has_role_permission(user, PermissionCode.MANAGE_USERS_AND_ROLES)


def can_amend_constitution(user) -> bool:
    """Chairperson, Secretary, and System Admin may record approved 2/3 amendments."""
    return has_role_permission(user, PermissionCode.AMEND_CONSTITUTION)


def can_raise_fines(user) -> bool:
    """Strictly ONLY the Chief Whip raises constitutional fines."""
    return has_role_permission(user, PermissionCode.RECORD_ATTENDANCE_AND_FINES)


def can_manage_discipline(user) -> bool:
    """Chief Whip, Chairperson, and Secretary manage suspensions & expulsion recommendations."""
    return has_role_permission(user, PermissionCode.MANAGE_DISCIPLINE)


def can_enact_governance_votes(user) -> bool:
    """Chairperson and Secretary record & enact general-meeting 2/3 votes (e.g. expulsion)."""
    return has_role_permission(user, PermissionCode.MANAGE_GOVERNANCE)


def can_form_welfare_committee(user) -> bool:
    """Strictly ONLY the Chairperson may form or dissolve an Interim Welfare Committee."""
    return has_role_permission(user, PermissionCode.FORM_WELFARE_COMMITTEE)


def can_form_audit_committee(user) -> bool:
    """Strictly ONLY the Chairperson may form or dissolve an Audit Committee (subject to member approval)."""
    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and getattr(user, "role", None) == UserRole.CHAIRPERSON
    )


def can_audit_books(user) -> bool:
    """Return True if the user holds the constitutional Auditor role (`AUDIT_BOOKS`)."""
    return has_role_permission(user, PermissionCode.AUDIT_BOOKS)


def can_view_all_id_numbers(user) -> bool:
    """Secretary, Chairperson, Auditor & System Admin may view/search unmasked member National IDs."""
    return has_role_permission(user, PermissionCode.VIEW_SENSITIVE_ID_NUMBERS)


def can_view_member_id_number(user, member) -> bool:
    """
    Privacy rule: Unmasked National ID / Passport numbers may ONLY be viewed by
    the member themselves, Secretary, Chairperson, Auditor, or System Admin.
    """
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if can_view_all_id_numbers(user):
        return True
    if member is not None and member.user_id is not None and member.user_id == user.id:
        return True
    return False


def can_view_audit_log(user) -> bool:
    """Auditor, Chairperson, Secretary & System Admin may inspect the immutable Audit Log."""
    return has_role_permission(user, PermissionCode.VIEW_AUDIT_LOG)


def can_manage_investments(user) -> bool:
    """Chairperson, Treasurer, and Secretary administer investment projects & signatories."""
    return has_role_permission(user, PermissionCode.MANAGE_INVESTMENTS)


def can_vest_investment_shares(user) -> bool:
    """Strictly ONLY the Secretary vests deceased members' investment shares to confidential Next of Kin."""
    return has_role_permission(user, PermissionCode.MANAGE_NEXT_OF_KIN)


def can_prepare_dividends(user) -> bool:
    """Treasurer, Chairperson, and Secretary may prepare annual dividend schedules for AGM approval."""
    return can_record_money(user) or can_enact_governance_votes(user)


def can_manage_migration(user) -> bool:
    """Strictly ONLY System Admin and Treasurer may run data imports, rollbacks, and bulk migration entries."""
    from accounts.models import AccountStatus

    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and getattr(user, "account_status", None) == AccountStatus.ACTIVE
        and (
            user.is_superuser
            or getattr(user, "role", None) in {UserRole.SYSTEM_ADMIN, UserRole.TREASURER}
        )
    )


def can_view_migration(user) -> bool:
    """System Admin, Treasurer, Chairperson (for co-approval), and Auditor may view migration batches & reconciliation."""
    from accounts.models import AccountStatus

    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and getattr(user, "account_status", None) == AccountStatus.ACTIVE
        and (
            user.is_superuser
            or getattr(user, "role", None)
            in {UserRole.SYSTEM_ADMIN, UserRole.TREASURER, UserRole.AUDITOR, UserRole.CHAIRPERSON}
        )
    )


# =============================================================================
# View Mixins & Decorators
# =============================================================================


class RolePermissionRequiredMixin(LoginRequiredMixin):
    """
    Class-based view mixin enforcing a constitutional `PermissionCode`.

    - Unauthenticated users are redirected to `LOGIN_URL`.
    - Authenticated users without the required role receive HTTP 403 Forbidden.
    """

    required_permission: str | None = None

    def has_permission(self) -> bool:
        if not self.required_permission:
            return True
        return has_role_permission(self.request.user, self.required_permission)

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not self.has_permission():
            raise PermissionDenied(
                "You do not have the required constitutional role permission to perform this action."
            )
        return super().dispatch(request, *args, **kwargs)


def role_permission_required(permission_code: str):
    """Function-based view decorator enforcing a constitutional `PermissionCode`."""

    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not has_role_permission(request.user, permission_code):
                raise PermissionDenied(
                    "You do not have the required constitutional role permission to perform this action."
                )
            return view_func(request, *args, **kwargs)

        return _wrapped_view

    return decorator

