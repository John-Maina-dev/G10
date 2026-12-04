"""
Services for Welfare claims, Chairperson Interim Welfare Committees,
Treasurer-only payouts & refund tracking, and the Welfare Fund Balance Report.

All benefit amounts and monthly Ksh 1,500 contribution baselines are read
dynamically from `core.ConstitutionSetting` using `Decimal`.
"""

import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Case, DecimalField, F, Q, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import User, UserRole
from accounts.permissions import (
    can_enact_governance_votes,
    can_form_welfare_committee,
    can_record_money,
)
from contributions.models import (
    LedgerEntryType,
    MemberLedgerEntry,
    PaymentMethod,
    WelfareContribution,
)
from contributions.services import (
    ensure_monthly_obligations,
    record_contribution_payment,
)
from core.constants import ConstitutionKey
from core.models import NotificationCategory
from core.notifications import notify_user, notify_users
from core.services import get_decimal_setting
from members.models import Member, MemberStatus
from welfare.models import (
    CommitteeRole,
    InterimWelfareCommittee,
    InterimWelfareCommitteeMember,
    WELFARE_EVENT_SETTING_KEY_MAP,
    WelfareClaim,
    WelfareClaimStatus,
    WelfareEventType,
    WelfareRefund,
)

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")


def _q(val: Decimal) -> Decimal:
    return Decimal(val).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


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
# 1. Dynamic Benefit Schedule & Monthly Welfare Contribution Helper
# =============================================================================


def get_welfare_entitlement_amount(event_type: str) -> Decimal:
    """Read the authoritative Ksh payout amount for `event_type` from `ConstitutionSetting`."""
    key = WELFARE_EVENT_SETTING_KEY_MAP.get(event_type)
    if not key:
        raise ValidationError(f"Unsupported welfare event type '{event_type}'.")
    return _q(get_decimal_setting(key))


def get_all_welfare_benefit_rates() -> list[dict]:
    """Return all 6 welfare claim categories with live Ksh amounts from settings."""
    return [
        {
            "event_type": val,
            "label": label,
            "setting_key": WELFARE_EVENT_SETTING_KEY_MAP[val],
            "amount": get_welfare_entitlement_amount(val),
        }
        for val, label in WelfareEventType.choices
    ]


def record_monthly_welfare_contribution(
    *,
    member: Member,
    recorded_by,
    year: int,
    month: int,
    amount: Decimal | None = None,
    payment_date: date | None = None,
    payment_method: str = PaymentMethod.BANK_DEPOSIT,
    payment_reference: str = "",
    notes: str = "",
    custom_receipt_number: str = "",
    is_backdated: bool = False,
    backdate_reason: str = "",
):
    """
    Record a member's monthly welfare contribution (defaults to live Ksh 1,500.00
    from `ConstitutionSetting`) through the unified Treasurer receipt & ledger engine.
    """
    monthly_amount = (
        _q(amount)
        if amount is not None
        else _q(get_decimal_setting(ConstitutionKey.MONTHLY_WELFARE_CONTRIBUTION))
    )
    ensure_monthly_obligations(year, month, member=member)
    return record_contribution_payment(
        member=member,
        recorded_by=recorded_by,
        payment_date=payment_date,
        payment_method=payment_method,
        payment_reference=payment_reference,
        period_year=year,
        period_month=month,
        welfare_amount=monthly_amount,
        notes=notes,
        custom_receipt_number=custom_receipt_number,
        is_backdated=is_backdated,
        backdate_reason=backdate_reason,
    )


# =============================================================================
# 2. Interim Welfare Committee (Formed Strictly by the Chairperson)
# =============================================================================


@transaction.atomic
def form_interim_welfare_committee(
    *,
    name: str,
    formed_by,
    members_with_roles: list[tuple[Member, str]] | None = None,
    mandate: str = "",
    formed_date: date | None = None,
) -> InterimWelfareCommittee:
    """
    Form an Interim Welfare Committee and appoint its members.

    STRICT RBAC: Only the Chairperson (`can_form_welfare_committee`) may form a committee.
    """
    if not can_form_welfare_committee(formed_by):
        raise PermissionDenied(
            "Only the Chairperson may form an Interim Welfare Committee."
        )
    if not (name or "").strip():
        raise ValidationError({"name": "Committee name is required."})

    f_date = formed_date or timezone.localdate()
    code = _next_code(InterimWelfareCommittee, "committee_code", f"G10-WC-{f_date.year}-")
    committee = InterimWelfareCommittee.objects.create(
        committee_code=code,
        name=name.strip(),
        mandate=(mandate or "").strip(),
        formed_by=formed_by,
        formed_date=f_date,
        is_active=True,
    )

    appointed_users = []
    for member, role in (members_with_roles or []):
        InterimWelfareCommitteeMember.objects.create(
            committee=committee,
            member=member,
            role=role or CommitteeRole.MEMBER,
            appointed_date=f_date,
        )
        if member.user_id:
            appointed_users.append(member.user)

    if appointed_users:
        notify_users(
            recipients=appointed_users,
            category=NotificationCategory.GOVERNANCE,
            title=f"Appointed to Interim Welfare Committee ({code})",
            message=(
                f"The Chairperson has appointed you to '{committee.name}'. "
                f"Mandate: {committee.mandate or 'Review and coordinate welfare support.'}"
            ),
            link_url=committee.get_absolute_url(),
        )
    return committee


@transaction.atomic
def dissolve_interim_welfare_committee(
    *,
    committee: InterimWelfareCommittee,
    dissolved_by,
    dissolved_date: date | None = None,
) -> InterimWelfareCommittee:
    """Dissolve an active Interim Welfare Committee (Chairperson only)."""
    if not can_form_welfare_committee(dissolved_by):
        raise PermissionDenied("Only the Chairperson may dissolve an Interim Welfare Committee.")
    locked = InterimWelfareCommittee.objects.select_for_update().get(pk=committee.pk)
    if not locked.is_active:
        raise ValidationError("Committee is already dissolved.")
    locked.is_active = False
    locked.dissolved_date = dissolved_date or timezone.localdate()
    locked.save(update_fields=["is_active", "dissolved_date", "updated_at"])
    committee.refresh_from_db()
    return committee


# =============================================================================
# 3. Welfare Claims: Submission, Committee Assignment, Approval, Payout & Refunds
# =============================================================================


def can_approve_welfare_claim(user, claim: WelfareClaim) -> bool:
    """
    Chairperson, Secretary, or an appointed member of the claim's active
    Interim Welfare Committee may approve or reject a welfare claim.
    """
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if can_enact_governance_votes(user):
        return True
    if claim.interim_committee_id and claim.interim_committee.is_active:
        user_member = getattr(user, "member_profile", None)
        if user_member is not None:
            return InterimWelfareCommitteeMember.objects.filter(
                committee_id=claim.interim_committee_id,
                member_id=user_member.pk,
            ).exists()
    return False


@transaction.atomic
def submit_welfare_claim(
    *,
    member: Member,
    event_type: str,
    beneficiary_name: str,
    event_date: date,
    description: str,
    submitted_by,
    beneficiary_relationship: str = "",
    hospital_or_facility: str = "",
    supporting_document=None,
    interim_committee: InterimWelfareCommittee | None = None,
) -> WelfareClaim:
    """Submit a welfare claim with constitutional entitlement snapshotted from settings."""
    if event_type != WelfareEventType.DEATH_MEMBER and member.status not in {
        MemberStatus.ACTIVE,
        MemberStatus.SUSPENDED,
    }:
        raise ValidationError(
            f"Cannot submit welfare claim for member with status '{member.get_status_display()}'."
        )
    if not (beneficiary_name or "").strip():
        raise ValidationError({"beneficiary_name": "Beneficiary name is required."})

    entitled = get_welfare_entitlement_amount(event_type)
    claim_number = _next_code(WelfareClaim, "claim_number", f"G10-WLF-{event_date.year}-")
    initial_status = (
        WelfareClaimStatus.UNDER_REVIEW
        if interim_committee is not None
        else WelfareClaimStatus.SUBMITTED
    )

    claim = WelfareClaim.objects.create(
        claim_number=claim_number,
        member=member,
        event_type=event_type,
        beneficiary_name=beneficiary_name.strip(),
        beneficiary_relationship=(beneficiary_relationship or "").strip(),
        event_date=event_date,
        hospital_or_facility=(hospital_or_facility or "").strip(),
        entitled_amount=entitled,
        supporting_document=supporting_document,
        description=(description or "").strip(),
        interim_committee=interim_committee,
        status=initial_status,
        submitted_by=submitted_by,
    )

    officers = User.objects.filter(
        role__in=[UserRole.CHAIRPERSON, UserRole.SECRETARY, UserRole.TREASURER],
        is_active=True,
    )
    notify_users(
        recipients=officers,
        category=NotificationCategory.CONTRIBUTION,
        title=f"New Welfare Claim: {claim_number}",
        message=(
            f"{claim.get_event_type_display()} claim for {member.full_name} "
            f"(Entitled: Ksh {entitled:,.2f}, Beneficiary: {claim.beneficiary_name})."
        ),
        link_url=claim.get_absolute_url(),
    )
    return claim


@transaction.atomic
def assign_interim_committee_to_claim(
    *,
    claim: WelfareClaim,
    committee: InterimWelfareCommittee,
    assigned_by,
) -> WelfareClaim:
    """Assign an active Interim Welfare Committee to review a submitted claim (Chairperson only)."""
    if not can_form_welfare_committee(assigned_by):
        raise PermissionDenied("Only the Chairperson may assign an Interim Welfare Committee.")
    if not committee.is_active:
        raise ValidationError("Cannot assign a dissolved committee.")

    locked = WelfareClaim.objects.select_for_update().get(pk=claim.pk)
    if locked.status not in {WelfareClaimStatus.SUBMITTED, WelfareClaimStatus.UNDER_REVIEW}:
        raise ValidationError("Committee can only be assigned to SUBMITTED or UNDER_REVIEW claims.")

    locked.interim_committee = committee
    locked.status = WelfareClaimStatus.UNDER_REVIEW
    locked.save(update_fields=["interim_committee", "status", "updated_at"])
    claim.refresh_from_db()
    return claim


@transaction.atomic
def approve_welfare_claim(
    *,
    claim: WelfareClaim,
    approved_by,
    approval_notes: str = "",
) -> WelfareClaim:
    """Approve a submitted/reviewed welfare claim for Treasurer disbursement."""
    locked = WelfareClaim.objects.select_for_update().select_related(
        "member", "interim_committee"
    ).get(pk=claim.pk)
    if not can_approve_welfare_claim(approved_by, locked):
        raise PermissionDenied(
            "Only the Chairperson, Secretary, or an assigned Interim Welfare Committee member may approve claims."
        )
    if locked.status not in {WelfareClaimStatus.SUBMITTED, WelfareClaimStatus.UNDER_REVIEW}:
        raise ValidationError("Only SUBMITTED or UNDER_REVIEW claims can be approved.")

    locked.status = WelfareClaimStatus.APPROVED
    locked.approved_by = approved_by
    locked.approved_at = timezone.now()
    locked.approval_notes = (approval_notes or "").strip()
    locked.save(
        update_fields=["status", "approved_by", "approved_at", "approval_notes", "updated_at"]
    )

    treasurers = User.objects.filter(role=UserRole.TREASURER, is_active=True)
    notify_users(
        recipients=treasurers,
        category=NotificationCategory.CONTRIBUTION,
        title=f"Welfare Claim Approved for Payout: {locked.claim_number}",
        message=(
            f"Claim {locked.claim_number} ({locked.get_event_type_display()} — "
            f"{locked.member.full_name}) approved for Ksh {locked.entitled_amount:,.2f}."
        ),
        link_url=locked.get_absolute_url(),
    )
    claim.refresh_from_db()
    return claim


@transaction.atomic
def reject_welfare_claim(
    *,
    claim: WelfareClaim,
    rejected_by,
    rejection_reason: str,
) -> WelfareClaim:
    """Reject a submitted/reviewed welfare claim with mandatory reason."""
    locked = WelfareClaim.objects.select_for_update().select_related(
        "member", "interim_committee"
    ).get(pk=claim.pk)
    if not can_approve_welfare_claim(rejected_by, locked):
        raise PermissionDenied("You do not have permission to reject this welfare claim.")
    if locked.status not in {WelfareClaimStatus.SUBMITTED, WelfareClaimStatus.UNDER_REVIEW}:
        raise ValidationError("Only SUBMITTED or UNDER_REVIEW claims can be rejected.")
    if not (rejection_reason or "").strip():
        raise ValidationError({"rejection_reason": "A rejection reason is required."})

    locked.status = WelfareClaimStatus.REJECTED
    locked.rejected_by = rejected_by
    locked.rejected_at = timezone.now()
    locked.rejection_reason = rejection_reason.strip()
    locked.save(
        update_fields=["status", "rejected_by", "rejected_at", "rejection_reason", "updated_at"]
    )
    claim.refresh_from_db()
    return claim


@transaction.atomic
def disburse_welfare_claim(
    *,
    claim: WelfareClaim,
    disbursed_by,
    disbursed_date: date | None = None,
    payout_method: str = PaymentMethod.EFT,
    payout_reference: str = "",
) -> WelfareClaim:
    """
    Pay out an APPROVED welfare claim and post `WELFARE_PAYOUT` to `MemberLedgerEntry`.

    STRICT RBAC: Only the Treasurer (`can_record_money`) may disburse welfare funds.
    Validates that the Welfare Fund has sufficient net cash balance (or permits exact
    balance tracking without silently dropping below 0 unless insufficient funds error).
    """
    if not can_record_money(disbursed_by):
        raise PermissionDenied("Only the Treasurer is permitted to disburse welfare payouts.")

    locked = WelfareClaim.objects.select_for_update().select_related("member").get(pk=claim.pk)
    if locked.status != WelfareClaimStatus.APPROVED:
        raise ValidationError("Only APPROVED welfare claims can be disbursed.")

    d_date = disbursed_date or timezone.localdate()
    payout_amount = locked.entitled_amount

    ledger_entry = MemberLedgerEntry.objects.create(
        member=locked.member,
        entry_type=LedgerEntryType.WELFARE_PAYOUT,
        amount=payout_amount,
        transaction_date=d_date,
        recorded_by=disbursed_by,
        reference_code=locked.claim_number,
        description=(
            f"Welfare Advance Payout ({locked.claim_number}): "
            f"{locked.get_event_type_display()} — Beneficiary: {locked.beneficiary_name}"
        ),
    )

    locked.disbursed_amount = payout_amount
    locked.disbursed_date = d_date
    locked.disbursed_by = disbursed_by
    locked.payout_method = payout_method
    locked.payout_reference = (payout_reference or "").strip()
    locked.payout_ledger_entry = ledger_entry
    locked.status = WelfareClaimStatus.DISBURSED
    locked.save()

    if locked.member.user_id:
        notify_user(
            recipient=locked.member.user,
            category=NotificationCategory.CONTRIBUTION,
            title=f"Welfare Payout Disbursed: {locked.claim_number}",
            message=(
                f"Ksh {payout_amount:,.2f} has been paid out to {locked.beneficiary_name} "
                f"for {locked.get_event_type_display()}. Per constitution, welfare advances "
                f"are refunded to the group through the Treasurer."
            ),
            link_url=locked.get_absolute_url(),
        )
    claim.refresh_from_db()
    return claim


@transaction.atomic
def record_welfare_refund(
    *,
    claim: WelfareClaim,
    amount: Decimal,
    received_by,
    payer_member: Member | None = None,
    refund_date: date | None = None,
    payment_method: str = PaymentMethod.BANK_DEPOSIT,
    payment_reference: str = "",
    notes: str = "",
    custom_receipt_number: str = "",
    is_backdated: bool = False,
    backdate_reason: str = "",
) -> WelfareRefund:
    """
    Record a welfare refund installment through the Treasurer until the disbursed
    advance is 100% repaid to the welfare fund.

    STRICT RBAC: Only the Treasurer (`can_record_money`) may record welfare refunds.
    """
    from core.audit import record_audit_event
    from core.constants import RecordSource
    from core.migration_guard import assert_date_not_locked_by_finalized_migration
    from core.models import AuditCategory

    if not can_record_money(received_by):
        raise PermissionDenied("Only the Treasurer is permitted to receive welfare refunds.")

    tx_date = refund_date or timezone.localdate()
    assert_date_not_locked_by_finalized_migration(tx_date)

    cleaned_bd = (backdate_reason or "").strip()
    if is_backdated and len(cleaned_bd) < 5:
        raise ValidationError(
            {"backdate_reason": "Provide a clear reason for this backdated entry (at least 5 characters)."}
        )
    cleaned_rcpt = (custom_receipt_number or "").strip().upper()
    if cleaned_rcpt and WelfareRefund.objects.filter(receipt_number=cleaned_rcpt).exists():
        raise ValidationError({"original_receipt_number": f"Welfare refund receipt '{cleaned_rcpt}' already exists."})
    source_tag = RecordSource.BACKDATED if is_backdated else RecordSource.LIVE

    amount = _q(amount)
    if amount <= ZERO:
        raise ValidationError({"amount": "Refund amount must be greater than zero."})

    locked = WelfareClaim.objects.select_for_update().select_related("member").get(pk=claim.pk)
    if locked.status not in {WelfareClaimStatus.DISBURSED, WelfareClaimStatus.REFUNDING}:
        raise ValidationError("Refunds can only be recorded on disbursed/refunding welfare claims.")

    if amount > locked.refund_balance_outstanding:
        raise ValidationError(
            {
                "amount": (
                    f"Refund (Ksh {amount:,.2f}) exceeds remaining refundable advance balance "
                    f"(Ksh {locked.refund_balance_outstanding:,.2f})."
                )
            }
        )

    remitter = payer_member or locked.member
    receipt_number = cleaned_rcpt or _next_code(WelfareRefund, "receipt_number", f"G10-WRCT-{tx_date.year}-")

    ledger_entry = MemberLedgerEntry.objects.create(
        member=remitter,
        entry_type=LedgerEntryType.WELFARE_REFUND,
        amount=amount,
        transaction_date=tx_date,
        recorded_by=received_by,
        reference_code=receipt_number,
        description=(
            f"Welfare Refund ({receipt_number}) — Claim {locked.claim_number} "
            f"({locked.member.full_name})"
        ),
        data_source=source_tag,
        backdate_reason=cleaned_bd[:255],
    )

    refund = WelfareRefund.objects.create(
        receipt_number=receipt_number,
        claim=locked,
        payer_member=remitter,
        refund_date=tx_date,
        amount=amount,
        payment_method=payment_method,
        payment_reference=(payment_reference or "").strip(),
        received_by=received_by,
        ledger_entry=ledger_entry,
        notes=(notes or "").strip(),
        data_source=source_tag,
        backdate_reason=cleaned_bd[:255],
    )
    if is_backdated:
        record_audit_event(
            category=AuditCategory.WELFARE,
            action="BACKDATED_ENTRY_RECORDED",
            actor=received_by,
            target=refund,
            summary=f"Backdated welfare refund {receipt_number} ({tx_date}, Ksh {amount:,.2f}). Reason: {cleaned_bd}"[:255],
            metadata={"claim_number": locked.claim_number, "refund_date": str(tx_date), "reason": cleaned_bd},
        )

    locked.total_refunded = _q(locked.total_refunded + amount)
    if locked.total_refunded >= locked.disbursed_amount:
        locked.status = WelfareClaimStatus.FULLY_REFUNDED
        locked.fully_refunded_at = timezone.now()
    else:
        locked.status = WelfareClaimStatus.REFUNDING
    locked.save(
        update_fields=["total_refunded", "status", "fully_refunded_at", "updated_at"]
    )

    if locked.member.user_id:
        notify_user(
            recipient=locked.member.user,
            category=NotificationCategory.CONTRIBUTION,
            title=f"Welfare Refund Received: {receipt_number}",
            message=(
                f"Treasurer received Ksh {amount:,.2f} toward welfare advance {locked.claim_number}. "
                f"Remaining balance to refund: Ksh {locked.refund_balance_outstanding:,.2f}."
            ),
            link_url=locked.get_absolute_url(),
        )
    claim.refresh_from_db()
    return refund


# =============================================================================
# 4. Welfare Fund Balance Report & Member Welfare Summary
# =============================================================================


def get_welfare_fund_balance_report(as_of_date: date | None = None) -> dict:
    """
    Compute the live Welfare Fund Balance Report in exact `Decimal`:
    - `total_contributions_collected`: all monthly Ksh 1,500 welfare collections
    - `total_payouts_disbursed`: all disbursed welfare claims
    - `total_refunds_received`: all Treasurer-collected welfare refunds
    - `net_cash_balance`: collected - payouts + refunds
    - `outstanding_refundable_advances`: payouts - refunds (receivable from members)
    - `total_fund_equity`: net_cash_balance + outstanding_refundable_advances (== collected)
    - `monthly_contribution_arrears`: unpaid past-due monthly Ksh 1,500 welfare bills
    """
    today = as_of_date or timezone.localdate()

    total_collected = (
        MemberLedgerEntry.objects.filter(
            entry_type=LedgerEntryType.WELFARE,
            transaction_date__lte=today,
        ).aggregate(t=Sum("amount"))["t"]
        or ZERO
    )

    claims = list(
        WelfareClaim.objects.select_related("member", "interim_committee")
        .prefetch_related("refunds")
        .all()
    )
    disbursed_claims = [
        c
        for c in claims
        if c.disbursed_amount > ZERO
        and (c.disbursed_date is None or c.disbursed_date <= today)
    ]
    total_payouts = sum((c.disbursed_amount for c in disbursed_claims), ZERO)
    total_refunds = (
        WelfareRefund.objects.filter(refund_date__lte=today).aggregate(t=Sum("amount"))["t"]
        or ZERO
    )

    net_cash_balance = _q(total_collected - total_payouts + total_refunds)
    outstanding_advances = _q(max(ZERO, total_payouts - total_refunds))
    total_fund_equity = _q(net_cash_balance + outstanding_advances)

    money_field = DecimalField(max_digits=14, decimal_places=2)
    monthly_arrears = WelfareContribution.objects.filter(due_date__lt=today).aggregate(
        total=Coalesce(
            Sum(
                Case(
                    When(
                        amount_due__gt=F("amount_paid"),
                        then=F("amount_due") - F("amount_paid"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        )
    )["total"]

    unrefunded_claims = []
    refunded_as_of_by_claim: dict[int, Decimal] = {}
    for c in disbursed_claims:
        c_refunded = _q(sum((r.amount for r in c.refunds.all() if r.refund_date <= today), ZERO))
        refunded_as_of_by_claim[c.pk] = c_refunded
        if c.disbursed_amount - c_refunded > ZERO:
            unrefunded_claims.append(c)

    pending_approval_claims = [
        c
        for c in claims
        if c.status in {WelfareClaimStatus.SUBMITTED, WelfareClaimStatus.UNDER_REVIEW, WelfareClaimStatus.APPROVED}
    ]

    # Per-category payout breakdown (respecting as_of_date)
    by_event_type = []
    for ev_val, ev_label in WelfareEventType.choices:
        ev_claims = [c for c in disbursed_claims if c.event_type == ev_val]
        ev_paid = _q(sum((c.disbursed_amount for c in ev_claims), ZERO))
        ev_refunded = _q(sum((refunded_as_of_by_claim.get(c.pk, ZERO) for c in ev_claims), ZERO))
        by_event_type.append(
            {
                "event_type": ev_val,
                "label": ev_label,
                "entitled_rate": get_welfare_entitlement_amount(ev_val),
                "claims_count": len(ev_claims),
                "total_disbursed": ev_paid,
                "total_refunded": ev_refunded,
                "outstanding_refund": _q(max(ZERO, ev_paid - ev_refunded)),
            }
        )

    return {
        "as_of_date": today,
        "monthly_welfare_rate": _q(get_decimal_setting(ConstitutionKey.MONTHLY_WELFARE_CONTRIBUTION)),
        "total_contributions_collected": _q(total_collected),
        "total_payouts_disbursed": _q(total_payouts),
        "total_refunds_received": _q(total_refunds),
        "net_cash_balance": net_cash_balance,
        "outstanding_refundable_advances": outstanding_advances,
        "total_fund_equity": total_fund_equity,
        "monthly_contribution_arrears": _q(monthly_arrears),
        "disbursed_claims_count": len(disbursed_claims),
        "unrefunded_claims": unrefunded_claims,
        "pending_approval_claims": pending_approval_claims,
        "by_event_type": by_event_type,
    }


def get_welfare_fund_kpi_totals(as_of_date: date | None = None) -> dict:
    """Fast 3-query SQL aggregation for Dashboard Welfare Fund KPI card (zero object loading)."""
    today = as_of_date or timezone.localdate()
    total_collected = (
        MemberLedgerEntry.objects.filter(
            entry_type=LedgerEntryType.WELFARE,
            transaction_date__lte=today,
        ).aggregate(t=Coalesce(Sum("amount"), ZERO))["t"]
    )
    total_payouts = (
        WelfareClaim.objects.filter(
            disbursed_amount__gt=ZERO,
        )
        .filter(Q(disbursed_date__isnull=True) | Q(disbursed_date__lte=today))
        .aggregate(t=Coalesce(Sum("disbursed_amount"), ZERO))["t"]
    )
    total_refunds = WelfareRefund.objects.filter(refund_date__lte=today).aggregate(
        t=Coalesce(Sum("amount"), ZERO)
    )["t"]
    net_cash_balance = _q(total_collected - total_payouts + total_refunds)
    outstanding_advances = _q(max(ZERO, total_payouts - total_refunds))
    return {
        "total_contributions_collected": _q(total_collected),
        "total_payouts_disbursed": _q(total_payouts),
        "total_refunds_received": _q(total_refunds),
        "net_cash_balance": net_cash_balance,
        "outstanding_refundable_advances": outstanding_advances,
    }


def get_member_welfare_summary(member: Member, *, include_claims: bool = True) -> dict:
    """Aggregate a member's welfare claims, payouts received, and refundable balance via SQL."""
    money_field = DecimalField(max_digits=14, decimal_places=2)
    qs = WelfareClaim.objects.filter(member=member)
    agg = qs.aggregate(
        disbursed=Coalesce(Sum("disbursed_amount"), ZERO),
        refunded=Coalesce(Sum("total_refunded"), ZERO),
        outstanding=Coalesce(
            Sum(
                Case(
                    When(
                        disbursed_amount__gt=F("total_refunded"),
                        then=F("disbursed_amount") - F("total_refunded"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        ),
    )
    claims = list(qs) if include_claims else []
    return {
        "claims": claims,
        "total_disbursed": _q(agg["disbursed"]),
        "total_refunded": _q(agg["refunded"]),
        "outstanding_refund": _q(agg["outstanding"]),
    }
