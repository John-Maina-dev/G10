"""
Business-logic service layer for G-10 Investments & Project Accounts.

Enforces all constitutional rules strictly using `Decimal` and live `ConstitutionSetting`:
1. Investment projects with a dedicated separate project bank account & appointed signatories.
2. Standard Ksh 500,000 member contribution target (read from ConstitutionSetting).
3. Strict 20% single-member holding cap (validated on every contribution AND at commencement).
4. Main-to-project bank transfers executed strictly by the Treasurer with >= required
   appointed active signatories co-signing.
5. Start gate: project may commence ONLY when the separate project account reaches at least
   Ksh 5,000,000 (read from ConstitutionSetting) AND has required signatories.
6. No-deviation lock: once commenced, project scope/name/category/location/target capital
   are permanently locked and the project cannot be cancelled.
7. Project income, expenses, and penny-exact proportional profit distributions (Treasurer-only).
8. Deceased member share vesting strictly by the Secretary to confidential Next of Kin,
   automatically routing future project profit distributions to the vested beneficiary(ies).
"""

import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import User, UserRole
from accounts.permissions import (
    can_manage_investments,
    can_record_money,
    can_vest_investment_shares,
)
from contributions.models import (
    LedgerEntryType,
    MemberLedgerEntry,
    PaymentMethod,
)
from core.constants import ConstitutionKey
from core.models import NotificationCategory
from core.notifications import notify_user, notify_users
from core.services import (
    get_decimal_setting,
    get_int_setting,
    get_text_setting,
)
from investments.models import (
    InvestmentCategory,
    InvestmentProject,
    InvestmentProjectStatus,
    InvestmentShareVesting,
    MainToProjectTransfer,
    ProfitDistribution,
    ProfitDistributionPayout,
    ProjectAccountSignatory,
    ProjectBankAccount,
    ProjectCashflow,
    ProjectCashflowCategory,
    ProjectCashflowType,
    ProjectMemberContribution,
    ProjectMemberHolding,
    TransferStatus,
)
from members.models import Member, MemberStatus, NextOfKin

ZERO = Decimal("0.00")
TWO_PLACES = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")


def _q(val: Decimal) -> Decimal:
    return Decimal(val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _q4(val: Decimal) -> Decimal:
    return Decimal(val).quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)


def _next_code(model_cls, field_name: str, prefix: str) -> str:
    codes = model_cls.objects.select_for_update().filter(
        **{f"{field_name}__startswith": prefix}
    ).values_list(field_name, flat=True)
    max_seq = 0
    for code in codes:
        match = re.search(r"(\d+)$", code or "")
        if match:
            max_seq = max(max_seq, int(match.group(1)))
    return f"{prefix}{max_seq + 1:04d}"


# =============================================================================
# 1. Project Creation, Pre-Start Updates (No-Deviation Lock) & Signatories
# =============================================================================


@transaction.atomic
def create_investment_project(
    *,
    name: str,
    scope_summary: str,
    created_by,
    account_number: str,
    account_name: str = "",
    category: str = InvestmentCategory.REAL_ESTATE,
    location: str = "",
    target_capital: Decimal | None = None,
    bank_name: str = "",
    branch: str = "Kitale",
    required_signatories_count: int | None = None,
    opened_date: date | None = None,
    initial_signatories: list[tuple[Member, str]] | None = None,
) -> InvestmentProject:
    """
    Create an investment project together with its dedicated separate project bank account
    and optional initial appointed signatories.
    """
    if not can_manage_investments(created_by):
        raise PermissionDenied(
            "Only the Chairperson, Treasurer, or Secretary may create investment projects."
        )
    if not (name or "").strip():
        raise ValidationError({"name": "Project name is required."})
    if not (scope_summary or "").strip():
        raise ValidationError({"scope_summary": "Project scope summary is required."})
    if not (account_number or "").strip():
        raise ValidationError({"account_number": "A separate project bank account number is required."})

    std_contrib = _q(get_decimal_setting(ConstitutionKey.INVESTMENT_MEMBER_CONTRIBUTION))
    start_threshold = _q(get_decimal_setting(ConstitutionKey.INVESTMENT_PROJECT_START_THRESHOLD))
    max_holding_pct = _q(get_decimal_setting(ConstitutionKey.INVESTMENT_MAX_MEMBER_HOLDING_PCT))
    default_bank = get_text_setting(ConstitutionKey.BANK_ACCOUNT_INSTITUTION)
    default_req_sigs = get_int_setting(ConstitutionKey.BANK_MAIN_REQUIRED_SIGNATORIES)

    t_capital = _q(target_capital) if target_capital is not None else start_threshold
    if t_capital < start_threshold:
        raise ValidationError(
            {
                "target_capital": (
                    f"Target project capital (Ksh {t_capital:,.2f}) must be at least the "
                    f"constitutional start threshold (Ksh {start_threshold:,.2f})."
                )
            }
        )

    today = opened_date or timezone.localdate()
    project_code = _next_code(InvestmentProject, "project_code", f"G10-INV-{today.year}-")
    project = InvestmentProject.objects.create(
        project_code=project_code,
        name=name.strip(),
        category=category,
        location=(location or "").strip(),
        scope_summary=scope_summary.strip(),
        target_capital=t_capital,
        standard_member_contribution=std_contrib,
        start_threshold=start_threshold,
        max_member_holding_pct=max_holding_pct,
        status=InvestmentProjectStatus.FUNDRAISING,
        is_scope_locked=False,
        created_by=created_by,
    )

    acct_name = (account_name or "").strip() or f"G-10 Project Account — {project.name}"
    bank = (bank_name or "").strip() or default_bank
    req_sigs = required_signatories_count if required_signatories_count is not None else default_req_sigs
    if req_sigs < 1:
        raise ValidationError({"required_signatories_count": "At least 1 required signatory is needed."})

    project_account = ProjectBankAccount.objects.create(
        project=project,
        bank_name=bank,
        branch=(branch or "").strip() or "Kitale",
        account_name=acct_name,
        account_number=account_number.strip(),
        required_signatories_count=req_sigs,
        opened_date=today,
        is_active=True,
        created_by=created_by,
    )

    for member, role_title in (initial_signatories or []):
        appoint_project_signatory(
            project_account=project_account,
            member=member,
            role_title=role_title or "Appointed Project Signatory",
            appointed_by=created_by,
            appointed_date=today,
        )

    return project


@transaction.atomic
def update_investment_project(
    *,
    project: InvestmentProject,
    updated_by,
    name: str | None = None,
    category: str | None = None,
    location: str | None = None,
    scope_summary: str | None = None,
    target_capital: Decimal | None = None,
) -> InvestmentProject:
    """
    Update a pre-commencement project's details.

    STRICT NO-DEVIATION LOCK: Once commenced (`is_scope_locked=True`), ANY attempt
    to alter project details raises `ValidationError`.
    """
    if not can_manage_investments(updated_by):
        raise PermissionDenied(
            "Only the Chairperson, Treasurer, or Secretary may update investment projects."
        )
    locked = InvestmentProject.objects.select_for_update().get(pk=project.pk)
    if locked.is_scope_locked or locked.status in {
        InvestmentProjectStatus.COMMENCED,
        InvestmentProjectStatus.COMPLETED,
    }:
        raise ValidationError(
            "Constitutional no-deviation rule: this project has already commenced and its "
            "scope, name, category, location, and target capital are permanently locked."
        )

    if name is not None:
        locked.name = name.strip()
    if category is not None:
        locked.category = category
    if location is not None:
        locked.location = location.strip()
    if scope_summary is not None:
        locked.scope_summary = scope_summary.strip()
    if target_capital is not None:
        locked.target_capital = _q(target_capital)

    locked.full_clean()
    locked.save()
    project.refresh_from_db()
    return project


@transaction.atomic
def appoint_project_signatory(
    *,
    project_account: ProjectBankAccount,
    member: Member,
    appointed_by,
    role_title: str = "Appointed Project Signatory",
    appointed_date: date | None = None,
) -> ProjectAccountSignatory:
    """Appoint an active member as a signatory to a separate project bank account."""
    if not can_manage_investments(appointed_by):
        raise PermissionDenied(
            "Only the Chairperson, Treasurer, or Secretary may appoint project signatories."
        )
    if member.status != MemberStatus.ACTIVE:
        raise ValidationError(
            f"Only Active members can be appointed as project signatories "
            f"({member.full_name} is {member.get_status_display()})."
        )

    a_date = appointed_date or timezone.localdate()
    sig, created = ProjectAccountSignatory.objects.get_or_create(
        project_account=project_account,
        member=member,
        defaults={
            "role_title": (role_title or "").strip() or "Appointed Project Signatory",
            "appointed_date": a_date,
            "appointed_by": appointed_by,
            "is_active": True,
        },
    )
    if not created:
        if sig.is_active:
            raise ValidationError(
                f"{member.full_name} is already an active signatory on this project account."
            )
        sig.is_active = True
        sig.removed_date = None
        sig.role_title = (role_title or "").strip() or sig.role_title
        sig.appointed_date = a_date
        sig.appointed_by = appointed_by
        sig.save()

    if member.user_id:
        notify_user(
            recipient=member.user,
            category=NotificationCategory.GOVERNANCE,
            title=f"Appointed Project Signatory: {project_account.project.project_code}",
            message=(
                f"You have been appointed as {sig.role_title} on project account "
                f"{project_account.account_name} ({project_account.account_number})."
            ),
            link_url=project_account.project.get_absolute_url(),
        )
    return sig


@transaction.atomic
def remove_project_signatory(
    *,
    signatory: ProjectAccountSignatory,
    removed_by,
    removed_date: date | None = None,
) -> ProjectAccountSignatory:
    """Deactivate an appointed project bank account signatory."""
    if not can_manage_investments(removed_by):
        raise PermissionDenied(
            "Only the Chairperson, Treasurer, or Secretary may remove project signatories."
        )
    locked = ProjectAccountSignatory.objects.select_for_update().get(pk=signatory.pk)
    if not locked.is_active:
        raise ValidationError("Signatory is already inactive.")
    locked.is_active = False
    locked.removed_date = removed_date or timezone.localdate()
    locked.save(update_fields=["is_active", "removed_date"])
    signatory.refresh_from_db()
    return signatory


# =============================================================================
# 2. Member Investment Contributions (Ksh 500,000 Standard & Strict 20% Cap)
# =============================================================================


@transaction.atomic
def record_project_member_contribution(
    *,
    project: InvestmentProject,
    member: Member,
    amount: Decimal,
    received_by,
    contribution_date: date | None = None,
    payment_method: str = PaymentMethod.BANK_DEPOSIT,
    payment_reference: str = "",
    notes: str = "",
    allow_automated_mpesa: bool = False,
) -> ProjectMemberContribution:
    """
    Record a member's contribution toward an investment project (standard Ksh 500,000).

    Enforces:
    - STRICT RBAC: Only the Treasurer (`can_record_money`) may record money
      (unless `allow_automated_mpesa=True` from verified Daraja callback).
    - Active/Suspended member only; cannot contribute to Cancelled or Completed projects.
    - STRICT 20% CAP: member's resulting total holding cannot exceed
      `max_member_holding_pct` (20%) of the project sum (`max(target_capital, start_threshold, new_total)`).
    - Posts `INVESTMENT_CONTRIBUTION` to `MemberLedgerEntry` (strictly excluded from share capital).
    """
    if not allow_automated_mpesa and not can_record_money(received_by):
        raise PermissionDenied(
            "Only the Treasurer is permitted to record member investment contributions."
        )

    tx_date = contribution_date or timezone.localdate()
    amount = _q(amount)
    if amount <= ZERO:
        raise ValidationError({"amount": "Contribution amount must be greater than zero."})

    locked_project = InvestmentProject.objects.select_for_update().get(pk=project.pk)
    if locked_project.status in {
        InvestmentProjectStatus.CANCELLED,
        InvestmentProjectStatus.COMPLETED,
    }:
        raise ValidationError(
            f"Cannot record contributions for a project in '{locked_project.get_status_display()}' status."
        )
    if member.status not in {MemberStatus.ACTIVE, MemberStatus.SUSPENDED}:
        raise ValidationError(
            f"Member {member.full_name} ({member.get_status_display()}) cannot contribute to investments."
        )

    holding, _ = ProjectMemberHolding.objects.select_for_update().get_or_create(
        project=locked_project,
        member=member,
        defaults={"amount_contributed": ZERO},
    )
    if holding.is_vested_to_nok:
        raise ValidationError("Cannot add contributions to a holding already vested to Next of Kin.")

    # Constitutional 20% single-member holding cap check
    current_project_total = (
        ProjectMemberHolding.objects.filter(project=locked_project).aggregate(
            t=Sum("amount_contributed")
        )["t"]
        or ZERO
    )
    new_member_total = _q(holding.amount_contributed + amount)
    new_project_total = _q(current_project_total + amount)
    effective_project_sum = _q(
        max(locked_project.target_capital, locked_project.start_threshold, new_project_total)
    )
    max_pct = locked_project.max_member_holding_pct
    max_allowed_amount = _q(effective_project_sum * max_pct / Decimal("100"))

    if new_member_total * Decimal("100") > effective_project_sum * max_pct:
        projected_pct = _q((new_member_total * Decimal("100")) / effective_project_sum)
        raise ValidationError(
            {
                "amount": (
                    f"Constitutional {max_pct:.2f}% single-member holding cap exceeded: "
                    f"this payment would raise {member.full_name}'s holding to "
                    f"Ksh {new_member_total:,.2f} ({projected_pct:.2f}% of project sum "
                    f"Ksh {effective_project_sum:,.2f}; maximum allowed is "
                    f"Ksh {max_allowed_amount:,.2f})."
                )
            }
        )

    receipt_number = _next_code(
        ProjectMemberContribution, "receipt_number", f"G10-IRCT-{tx_date.year}-"
    )
    ledger_entry = MemberLedgerEntry.objects.create(
        member=member,
        entry_type=LedgerEntryType.INVESTMENT_CONTRIBUTION,
        amount=amount,
        transaction_date=tx_date,
        recorded_by=received_by,
        reference_code=receipt_number,
        description=(
            f"Investment Contribution ({receipt_number}) — "
            f"{locked_project.project_code}: {locked_project.name}"
        ),
    )

    contribution = ProjectMemberContribution.objects.create(
        receipt_number=receipt_number,
        holding=holding,
        project=locked_project,
        member=member,
        contribution_date=tx_date,
        amount=amount,
        payment_method=payment_method,
        payment_reference=(payment_reference or "").strip(),
        received_by=received_by,
        ledger_entry=ledger_entry,
        notes=(notes or "").strip(),
    )

    holding.amount_contributed = new_member_total
    holding.save(update_fields=["amount_contributed", "updated_at"])

    if member.user_id:
        notify_user(
            recipient=member.user,
            category=NotificationCategory.CONTRIBUTION,
            title=f"Investment Contribution Receipted: {receipt_number}",
            message=(
                f"Treasurer recorded Ksh {amount:,.2f} toward {locked_project.name} "
                f"({locked_project.project_code}). Your total project holding is now "
                f"Ksh {new_member_total:,.2f}."
            ),
            link_url=locked_project.get_absolute_url(),
        )
    return contribution


# =============================================================================
# 3. Main-to-Project Account Transfer & Ksh 5,000,000 Project Start Gate
# =============================================================================


@transaction.atomic
def execute_main_to_project_transfer(
    *,
    project_account: ProjectBankAccount,
    amount: Decimal,
    authorizing_signatories: list[ProjectAccountSignatory],
    executed_by,
    transfer_date: date | None = None,
    source_account_name: str = "",
    bank_reference: str = "",
    notes: str = "",
) -> MainToProjectTransfer:
    """
    Feed funds from the group's Main Account into the separate Project Bank Account.

    Enforces:
    - STRICT RBAC: Only the Treasurer (`can_record_money`) executes money transfers.
    - Appointed Signatories Check: requires at least `required_signatories_count`
      distinct, active signatories appointed to THIS `project_account`.
    """
    if not can_record_money(executed_by):
        raise PermissionDenied(
            "Only the Treasurer is permitted to execute main-to-project bank transfers."
        )

    tx_date = transfer_date or timezone.localdate()
    amount = _q(amount)
    if amount <= ZERO:
        raise ValidationError({"amount": "Transfer amount must be greater than zero."})

    locked_account = ProjectBankAccount.objects.select_for_update().select_related(
        "project"
    ).get(pk=project_account.pk)
    if not locked_account.is_active:
        raise ValidationError("Target project bank account is inactive.")
    if locked_account.project.status == InvestmentProjectStatus.CANCELLED:
        raise ValidationError("Cannot transfer funds into a cancelled project.")

    # Validate distinct, active signatories belonging to THIS project account
    unique_sigs: dict[int, ProjectAccountSignatory] = {}
    for sig in authorizing_signatories or []:
        if sig.project_account_id != locked_account.pk:
            raise ValidationError(
                f"{sig.member.full_name} is not appointed to project account {locked_account.account_number}."
            )
        if not sig.is_active:
            raise ValidationError(
                f"Signatory {sig.member.full_name} is inactive and cannot authorize transfers."
            )
        unique_sigs[sig.pk] = sig

    if len(unique_sigs) < locked_account.required_signatories_count:
        raise ValidationError(
            {
                "authorizing_signatories": (
                    f"At least {locked_account.required_signatories_count} active appointed "
                    f"project signatories must authorize this transfer (received {len(unique_sigs)})."
                )
            }
        )

    default_source = f"{get_text_setting(ConstitutionKey.BANK_ACCOUNT_INSTITUTION)} — G-10 Main Account"
    transfer_ref = _next_code(MainToProjectTransfer, "transfer_reference", f"G10-PTR-{tx_date.year}-")
    transfer = MainToProjectTransfer.objects.create(
        transfer_reference=transfer_ref,
        project_account=locked_account,
        transfer_date=tx_date,
        amount=amount,
        source_account_name=(source_account_name or "").strip() or default_source,
        bank_reference=(bank_reference or "").strip(),
        status=TransferStatus.EXECUTED,
        executed_by=executed_by,
        notes=(notes or "").strip(),
    )
    transfer.authorizing_signatories.set(list(unique_sigs.values()))
    return transfer


@transaction.atomic
def commence_investment_project(
    *,
    project: InvestmentProject,
    commenced_by,
    commenced_date: date | None = None,
    commencement_minutes_ref: str = "",
) -> InvestmentProject:
    """
    Formally commence an investment project and engage the permanent NO-DEVIATION LOCK.

    Constitutional Start Gate:
    1. Separate `ProjectBankAccount` must have >= `required_signatories_count` active signatories.
    2. Separate `ProjectBankAccount` funded capital must be >= `start_threshold` (Ksh 5,000,000.00).
    3. Every contributing member's actual holding must satisfy the `max_member_holding_pct` (20%) cap
       against the actual total contributions raised.
    """
    if not can_manage_investments(commenced_by):
        raise PermissionDenied(
            "Only the Chairperson, Treasurer, or Secretary may commence an investment project."
        )

    locked = InvestmentProject.objects.select_for_update().get(pk=project.pk)
    if locked.is_scope_locked or locked.status in {
        InvestmentProjectStatus.COMMENCED,
        InvestmentProjectStatus.COMPLETED,
    }:
        raise ValidationError("This investment project has already commenced.")
    if locked.status == InvestmentProjectStatus.CANCELLED:
        raise ValidationError("A cancelled project cannot be commenced.")

    try:
        account = locked.project_account
    except ProjectBankAccount.DoesNotExist as exc:
        raise ValidationError(
            "A separate project bank account must be configured before commencement."
        ) from exc

    if not account.has_required_signatories:
        raise ValidationError(
            f"Project account requires at least {account.required_signatories_count} active "
            f"appointed signatories before commencement (currently {account.active_signatories_count})."
        )

    funded_capital = locked.project_account_funded_capital
    if funded_capital < locked.start_threshold:
        shortfall = _q(locked.start_threshold - funded_capital)
        raise ValidationError(
            f"Constitutional start gate not met: project account holds Ksh {funded_capital:,.2f}, "
            f"which is Ksh {shortfall:,.2f} below the required Ksh {locked.start_threshold:,.2f} "
            f"minimum balance to start the project."
        )

    # Re-verify 20% single-member holding cap against actual total contributions
    holdings = list(locked.holdings.select_related("member").filter(amount_contributed__gt=ZERO))
    actual_total = sum((h.amount_contributed for h in holdings), ZERO)
    if actual_total > ZERO:
        for h in holdings:
            if h.amount_contributed * Decimal("100") > actual_total * locked.max_member_holding_pct:
                actual_pct = _q((h.amount_contributed * Decimal("100")) / actual_total)
                raise ValidationError(
                    f"Cannot commence: {h.member.full_name} holds {actual_pct:.2f}% of actual "
                    f"contributed funds, exceeding the {locked.max_member_holding_pct:.2f}% cap."
                )

    c_date = commenced_date or timezone.localdate()
    locked.status = InvestmentProjectStatus.COMMENCED
    locked.is_scope_locked = True
    locked.commenced_date = c_date
    locked.commenced_by = commenced_by
    locked.commencement_minutes_ref = (commencement_minutes_ref or "").strip()
    locked.save()

    # Notify all active members that the project has commenced under the no-deviation lock
    active_users = User.objects.filter(is_active=True)
    notify_users(
        recipients=active_users,
        category=NotificationCategory.GOVERNANCE,
        title=f"Investment Project Commenced: {locked.project_code}",
        message=(
            f"'{locked.name}' has commenced with Ksh {funded_capital:,.2f} in its project account. "
            f"Per constitution, the project scope is now permanently locked against deviation."
        ),
        link_url=locked.get_absolute_url(),
    )

    project.refresh_from_db()
    return project


@transaction.atomic
def complete_investment_project(
    *,
    project: InvestmentProject,
    completed_by,
    completed_date: date | None = None,
) -> InvestmentProject:
    """Mark a commenced project as COMPLETED (scope remains permanently locked)."""
    if not can_manage_investments(completed_by):
        raise PermissionDenied(
            "Only the Chairperson, Treasurer, or Secretary may mark a project completed."
        )
    locked = InvestmentProject.objects.select_for_update().get(pk=project.pk)
    if locked.status != InvestmentProjectStatus.COMMENCED:
        raise ValidationError("Only COMMENCED projects can be marked COMPLETED.")
    locked.status = InvestmentProjectStatus.COMPLETED
    locked.completed_date = completed_date or timezone.localdate()
    locked.save(update_fields=["status", "completed_date", "updated_at"])
    project.refresh_from_db()
    return project


# =============================================================================
# 4. Project Income / Expenses & Penny-Exact Proportional Profit Distribution
# =============================================================================


@transaction.atomic
def record_project_cashflow(
    *,
    project: InvestmentProject,
    entry_type: str,
    category: str,
    amount: Decimal,
    description: str,
    recorded_by,
    transaction_date: date | None = None,
    payment_method: str = PaymentMethod.EFT,
    payment_reference: str = "",
) -> ProjectCashflow:
    """
    Record project income (e.g., rent, land sale proceeds) or expenses (Treasurer-only).
    """
    if not can_record_money(recorded_by):
        raise PermissionDenied(
            "Only the Treasurer is permitted to record project income or expenses."
        )

    tx_date = transaction_date or timezone.localdate()
    amount = _q(amount)
    if amount <= ZERO:
        raise ValidationError({"amount": "Amount must be greater than zero."})
    if not (description or "").strip():
        raise ValidationError({"description": "Description is required."})

    locked = InvestmentProject.objects.select_for_update().get(pk=project.pk)
    if locked.status not in {
        InvestmentProjectStatus.COMMENCED,
        InvestmentProjectStatus.COMPLETED,
    }:
        raise ValidationError(
            "Project income and expenses can only be recorded after the project has commenced."
        )
    if entry_type == ProjectCashflowType.EXPENSE and amount > locked.project_account_cash_balance:
        raise ValidationError(
            {
                "amount": (
                    f"Expense (Ksh {amount:,.2f}) exceeds available project account cash balance "
                    f"(Ksh {locked.project_account_cash_balance:,.2f})."
                )
            }
        )

    entry_code = _next_code(ProjectCashflow, "entry_code", f"G10-PCF-{tx_date.year}-")
    return ProjectCashflow.objects.create(
        entry_code=entry_code,
        project=locked,
        entry_type=entry_type,
        category=category or ProjectCashflowCategory.RENTAL_INCOME,
        transaction_date=tx_date,
        amount=amount,
        payment_method=payment_method,
        payment_reference=(payment_reference or "").strip(),
        description=description.strip(),
        recorded_by=recorded_by,
    )


@transaction.atomic
def distribute_project_profit(
    *,
    project: InvestmentProject,
    total_amount: Decimal,
    period_label: str,
    recorded_by,
    distribution_date: date | None = None,
    notes: str = "",
) -> ProfitDistribution:
    """
    Distribute realized project profits proportionally across all project shareholders.

    - STRICT RBAC: Treasurer only (`can_record_money`).
    - Validates `0 < total_amount <= project.undistributed_profit` and `<= project_account_cash_balance`.
    - Automatically routes vested holdings of deceased members straight to their vested
      Next of Kin / Trustee beneficiary(ies) in exact proportion to vesting allocations.
    - Penny-exact reconciliation ensures `sum(payouts) == total_amount`.
    - Posts `INVESTMENT_PROFIT_PAYOUT` to `MemberLedgerEntry` (excluded from share capital).
    """
    if not can_record_money(recorded_by):
        raise PermissionDenied(
            "Only the Treasurer is permitted to execute project profit distributions."
        )

    tx_date = distribution_date or timezone.localdate()
    total_amount = _q(total_amount)
    if total_amount <= ZERO:
        raise ValidationError({"total_amount": "Distribution amount must be greater than zero."})
    if not (period_label or "").strip():
        raise ValidationError({"period_label": "Distribution period/label is required."})

    locked = InvestmentProject.objects.select_for_update().get(pk=project.pk)
    if locked.status not in {
        InvestmentProjectStatus.COMMENCED,
        InvestmentProjectStatus.COMPLETED,
    }:
        raise ValidationError("Profits can only be distributed on commenced or completed projects.")

    available_profit = locked.undistributed_profit
    if total_amount > available_profit:
        raise ValidationError(
            {
                "total_amount": (
                    f"Requested distribution (Ksh {total_amount:,.2f}) exceeds undistributed "
                    f"net project profit (Ksh {available_profit:,.2f})."
                )
            }
        )
    if total_amount > locked.project_account_cash_balance:
        raise ValidationError(
            {
                "total_amount": (
                    f"Requested distribution (Ksh {total_amount:,.2f}) exceeds liquid project "
                    f"account cash balance (Ksh {locked.project_account_cash_balance:,.2f})."
                )
            }
        )

    holdings = list(
        locked.holdings.select_related("member")
        .prefetch_related("vestings__next_of_kin")
        .filter(amount_contributed__gt=ZERO)
        .order_by("-amount_contributed", "member__member_number")
    )
    total_contributed = sum((h.amount_contributed for h in holdings), ZERO)
    if total_contributed <= ZERO:
        raise ValidationError("Project has no contributing shareholders to distribute profit to.")

    # Expand recipients: living members receive their holding's share;
    # vested deceased holdings route proportionally to their vested Next of Kin records.
    recipient_slices: list[dict] = []
    for h in holdings:
        if h.is_vested_to_nok:
            vestings = list(h.vestings.all())
            if vestings:
                total_alloc = sum((v.allocation_percentage for v in vestings), ZERO)
                for v in vestings:
                    effective_weight = h.amount_contributed * (v.allocation_percentage / total_alloc)
                    recipient_slices.append(
                        {
                            "holding": h,
                            "member": h.member,
                            "vested_next_of_kin": v.next_of_kin,
                            "recipient_name": f"{v.beneficiary_name} (Next of Kin — {h.member.full_name})",
                            "weight": effective_weight,
                        }
                    )
                continue
        recipient_slices.append(
            {
                "holding": h,
                "member": h.member,
                "vested_next_of_kin": None,
                "recipient_name": h.member.full_name,
                "weight": h.amount_contributed,
            }
        )

    dist_code = _next_code(ProfitDistribution, "distribution_code", f"G10-PDIST-{tx_date.year}-")
    distribution = ProfitDistribution.objects.create(
        distribution_code=dist_code,
        project=locked,
        distribution_date=tx_date,
        period_label=period_label.strip(),
        total_amount=total_amount,
        recorded_by=recorded_by,
        notes=(notes or "").strip(),
    )

    # Proportional split with penny-exact reconciliation on the largest slice
    computed_amounts: list[Decimal] = []
    for sl in recipient_slices:
        raw_share = (total_amount * sl["weight"]) / total_contributed
        computed_amounts.append(_q(raw_share))

    diff = _q(total_amount - sum(computed_amounts, ZERO))
    if diff != ZERO and computed_amounts:
        largest_idx = max(range(len(recipient_slices)), key=lambda i: recipient_slices[i]["weight"])
        computed_amounts[largest_idx] = _q(computed_amounts[largest_idx] + diff)

    for sl, payout_amt in zip(recipient_slices, computed_amounts):
        if payout_amt <= ZERO:
            continue
        pct = _q4((sl["weight"] * Decimal("100")) / total_contributed)
        ledger_entry = MemberLedgerEntry.objects.create(
            member=sl["member"],
            entry_type=LedgerEntryType.INVESTMENT_PROFIT_PAYOUT,
            amount=payout_amt,
            transaction_date=tx_date,
            recorded_by=recorded_by,
            reference_code=dist_code,
            description=(
                f"Project Profit Payout ({dist_code}) — {locked.project_code}: "
                f"{period_label.strip()} -> {sl['recipient_name']}"
            ),
        )
        ProfitDistributionPayout.objects.create(
            distribution=distribution,
            holding=sl["holding"],
            member=sl["member"],
            vested_next_of_kin=sl["vested_next_of_kin"],
            recipient_name=sl["recipient_name"],
            ownership_percentage=pct,
            amount=payout_amt,
            paid_date=tx_date,
            ledger_entry=ledger_entry,
        )
        if sl["member"].user_id and sl["vested_next_of_kin"] is None:
            notify_user(
                recipient=sl["member"].user,
                category=NotificationCategory.CONTRIBUTION,
                title=f"Investment Profit Distributed: {dist_code}",
                message=(
                    f"Ksh {payout_amt:,.2f} ({pct:.2f}% share) has been distributed to you from "
                    f"{locked.name} ({period_label.strip()})."
                ),
                link_url=locked.get_absolute_url(),
            )

    return distribution


# =============================================================================
# 5. Vesting of Deceased Member's Project Shares to Next of Kin (Secretary Only)
# =============================================================================


@transaction.atomic
def vest_deceased_member_project_shares(
    *,
    holding: ProjectMemberHolding,
    vested_by,
    vested_date: date | None = None,
    death_certificate_ref: str = "",
    notes: str = "",
) -> list[InvestmentShareVesting]:
    """
    Vest a deceased member's investment project holding to their confidential Next of Kin.

    Enforces:
    - STRICT RBAC: Only the Secretary (`can_vest_investment_shares` / `MANAGE_NEXT_OF_KIN`)
      may read confidential Next of Kin nominations and execute share vesting.
    - Deceased Guard: Member status MUST be `MemberStatus.DECEASED`.
    - Active Holding Guard: Holding must have `amount_contributed > 0` and not already be vested.
    - Proportional Allocation: Splits `holding.amount_contributed` across the deceased member's
      `NextOfKin` nominee(s) according to `allocation_percentage` with penny-exact reconciliation.
    """
    if not can_vest_investment_shares(vested_by):
        raise PermissionDenied(
            "Confidential Next of Kin rule: ONLY the Secretary may vest a deceased member's "
            "investment project shares to their Next of Kin."
        )

    locked_holding = (
        ProjectMemberHolding.objects.select_for_update()
        .select_related("project", "member")
        .get(pk=holding.pk)
    )
    member = locked_holding.member
    project = locked_holding.project

    if member.status != MemberStatus.DECEASED:
        raise ValidationError(
            f"Investment shares can only vest upon death. {member.full_name}'s status is "
            f"currently '{member.get_status_display()}' (must be Deceased)."
        )
    if locked_holding.is_vested_to_nok:
        raise ValidationError(
            f"{member.full_name}'s holding in {project.project_code} has already vested."
        )
    if locked_holding.amount_contributed <= ZERO:
        raise ValidationError("Cannot vest a zero-balance investment holding.")

    nominees = list(NextOfKin.objects.filter(member=member).order_by("-is_primary", "-allocation_percentage", "id"))
    if not nominees:
        raise ValidationError(
            f"No Next of Kin nomination is filed with the Secretary for {member.full_name}. "
            f"Record the Next of Kin before executing share vesting."
        )

    total_alloc = sum((n.allocation_percentage for n in nominees), ZERO)
    if total_alloc <= ZERO:
        raise ValidationError("Next of Kin allocation percentage total must be greater than zero.")

    v_date = vested_date or timezone.localdate()
    total_project_contrib = project.total_member_contributions

    # Compute penny-exact vested Ksh share for each nominee
    vested_amounts: list[Decimal] = []
    for nom in nominees:
        share_amt = _q((locked_holding.amount_contributed * nom.allocation_percentage) / total_alloc)
        vested_amounts.append(share_amt)

    diff = _q(locked_holding.amount_contributed - sum(vested_amounts, ZERO))
    if diff != ZERO and vested_amounts:
        vested_amounts[0] = _q(vested_amounts[0] + diff)

    created_records: list[InvestmentShareVesting] = []
    for nom, v_amt in zip(nominees, vested_amounts):
        v_code = _next_code(InvestmentShareVesting, "vesting_code", f"G10-VST-{v_date.year}-")
        v_project_pct = (
            _q4((v_amt * Decimal("100")) / total_project_contrib)
            if total_project_contrib > ZERO
            else ZERO
        )
        effective_alloc_pct = _q((nom.allocation_percentage * Decimal("100")) / total_alloc)
        record = InvestmentShareVesting.objects.create(
            vesting_code=v_code,
            holding=locked_holding,
            project=project,
            deceased_member=member,
            next_of_kin=nom,
            beneficiary_name=nom.full_name,
            beneficiary_relationship=nom.get_relationship_display(),
            beneficiary_id_number=nom.id_number,
            beneficiary_phone=nom.phone,
            is_trustee=nom.is_trustee,
            allocation_percentage=effective_alloc_pct,
            vested_amount=v_amt,
            vested_project_pct=v_project_pct,
            vested_date=v_date,
            death_certificate_ref=(death_certificate_ref or "").strip(),
            vested_by=vested_by,
            notes=(notes or "").strip(),
        )
        created_records.append(record)

    locked_holding.is_vested_to_nok = True
    locked_holding.vested_at = timezone.now()
    locked_holding.save(update_fields=["is_vested_to_nok", "vested_at", "updated_at"])

    # Notify Chairperson and Treasurer so future profit distributions reflect the vested estate
    officers = User.objects.filter(
        role__in=[UserRole.CHAIRPERSON, UserRole.TREASURER],
        is_active=True,
    )
    beneficiary_names = ", ".join(r.beneficiary_name for r in created_records)
    notify_users(
        recipients=officers,
        category=NotificationCategory.GOVERNANCE,
        title=f"Investment Shares Vested to Next of Kin: {project.project_code}",
        message=(
            f"The Secretary has vested late {member.full_name}'s Ksh "
            f"{locked_holding.amount_contributed:,.2f} holding in {project.name} "
            f"to Next of Kin: {beneficiary_names}."
        ),
        link_url=project.get_absolute_url(),
    )

    holding.refresh_from_db()
    return created_records


# =============================================================================
# 6. Portfolio & Member Investment Summary Helpers (Dashboard & Statements)
# =============================================================================


def get_group_investments_summary() -> dict:
    """Aggregate live investment pool metrics strictly via SQL (eliminates per-project N+1 loops)."""
    non_cancelled = ~Q(status=InvestmentProjectStatus.CANCELLED)
    proj_agg = InvestmentProject.objects.filter(non_cancelled).aggregate(
        projects_count=Count("id"),
        commenced_count=Count(
            "id",
            filter=Q(
                status__in=[
                    InvestmentProjectStatus.COMMENCED,
                    InvestmentProjectStatus.COMPLETED,
                ]
            ),
        ),
    )
    total_contributed = _q(
        ProjectMemberHolding.objects.exclude(
            project__status=InvestmentProjectStatus.CANCELLED
        ).aggregate(t=Coalesce(Sum("amount_contributed"), ZERO))["t"]
    )
    total_project_account_capital = _q(
        MainToProjectTransfer.objects.filter(
            status=TransferStatus.EXECUTED
        )
        .exclude(project_account__project__status=InvestmentProjectStatus.CANCELLED)
        .aggregate(t=Coalesce(Sum("amount"), ZERO))["t"]
    )
    cf_agg = (
        ProjectCashflow.objects.exclude(
            project__status=InvestmentProjectStatus.CANCELLED
        ).aggregate(
            income=Coalesce(
                Sum("amount", filter=Q(entry_type=ProjectCashflowType.INCOME)),
                ZERO,
            ),
            expense=Coalesce(
                Sum("amount", filter=Q(entry_type=ProjectCashflowType.EXPENSE)),
                ZERO,
            ),
        )
    )
    total_net_profit = _q(cf_agg["income"] - cf_agg["expense"])
    total_profits_distributed = _q(
        ProfitDistribution.objects.exclude(
            project__status=InvestmentProjectStatus.CANCELLED
        ).aggregate(t=Coalesce(Sum("total_amount"), ZERO))["t"]
    )
    total_project_account_cash = _q(
        total_project_account_capital + total_net_profit - total_profits_distributed
    )

    return {
        "projects_count": int(proj_agg["projects_count"] or 0),
        "commenced_projects_count": int(proj_agg["commenced_count"] or 0),
        "total_member_contributions": total_contributed,
        "total_project_account_capital": total_project_account_capital,
        "total_project_account_cash": total_project_account_cash,
        "total_net_profit": total_net_profit,
        "total_profits_distributed": total_profits_distributed,
        "standard_member_contribution": _q(
            get_decimal_setting(ConstitutionKey.INVESTMENT_MEMBER_CONTRIBUTION)
        ),
        "start_threshold": _q(
            get_decimal_setting(ConstitutionKey.INVESTMENT_PROJECT_START_THRESHOLD)
        ),
        "max_member_holding_pct": _q(
            get_decimal_setting(ConstitutionKey.INVESTMENT_MAX_MEMBER_HOLDING_PCT)
        ),
    }


def get_member_investments_summary(member: Member, *, include_holdings: bool = True) -> dict:
    """Aggregate a single member's investment holdings, profits received, and vestings via SQL."""
    qs = ProjectMemberHolding.objects.filter(member=member)
    agg = qs.aggregate(
        projects_count=Count("id"),
        total_invested=Coalesce(Sum("amount_contributed"), ZERO),
        vested_count=Count("id", filter=Q(is_vested_to_nok=True)),
    )
    total_profits = (
        ProfitDistributionPayout.objects.filter(member=member).aggregate(
            t=Coalesce(Sum("amount"), ZERO)
        )["t"]
    )
    holdings = (
        list(qs.select_related("project").prefetch_related("vestings"))
        if include_holdings and agg["projects_count"]
        else []
    )
    return {
        "holdings": holdings,
        "projects_count": int(agg["projects_count"] or 0),
        "total_invested": _q(agg["total_invested"]),
        "total_profits_received": _q(total_profits),
        "vested_holdings_count": int(agg["vested_count"] or 0),
    }

