"""
Business logic & atomic auto-recording services for G-10 M-Pesa STK Push & C2B payments.

Key guarantees:
1. Per-member rate limiting (1 active pending STK request at a time + configurable cooldown).
2. Strict idempotency on callbacks & queries (`select_for_update()`, unique `mpesa_receipt_number`, `is_recorded`).
3. Single `transaction.atomic()` automatic recording into contributions, loans (Penalty -> Interest -> Principal),
   fines, or investment projects — applying any overpayment above due as a flagged Advance Credit.
4. Double-entry GL postings routed to `1015 M-Pesa Clearing Account`, with reconciliation sweep
   (`DR 1010 Main I&M Bank Kitale / CR 1015 M-Pesa Clearing`).
5. Multi-channel notifications (in-app + email + SMS if configured) for System Admins & Members,
   plus alerts on failures, amount mismatches, and unmatched C2B payments.
"""

from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone

from accounts.models import AccountStatus, User, UserRole
from accounts.permissions import can_manage_users, can_record_money
from contributions.models import (
    LedgerEntryType,
    MemberLedgerEntry,
    MonthlyShareContribution,
    PaymentMethod,
    WelfareContribution,
)
from contributions.services import (
    ensure_entry_share_schedule,
    ensure_monthly_obligations,
    record_contribution_payment,
)
from core.audit import record_audit_event
from core.constants import ConstitutionKey
from core.models import AuditCategory, NotificationCategory
from core.notifications import notify_user, notify_users
from core.services import get_decimal_setting
from finance.accounting import get_account_balance, post_journal_entry, seed_chart_of_accounts
from finance.accounting_models import GLAccountCode, JournalEntry
from finance.models import Fine, FineStatus
from finance.services import collect_fine_payment
from investments.models import InvestmentProject, InvestmentProjectStatus
from investments.services import record_project_member_contribution
from loans.models import LoanApplication, LoanStatus
from loans.services import record_loan_repayment
from members.models import Member, MemberStatus
from mpesa.daraja import (
    DarajaAPIError,
    get_mpesa_config,
    initiate_stk_push,
    normalize_mpesa_phone,
    parse_daraja_timestamp,
    query_stk_push_status,
)
from mpesa.models import (
    MpesaChannel,
    MpesaPurpose,
    MpesaStatus,
    MpesaTransaction,
)

ZERO = Decimal("0.00")
TWO_PLACES = Decimal("0.01")
MAX_SINGLE_MPESA_AMOUNT = Decimal("500000.00")


def _q(val) -> Decimal:
    return Decimal(str(val)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _system_admins_qs():
    return User.objects.filter(
        account_status=AccountStatus.ACTIVE,
        role=UserRole.SYSTEM_ADMIN,
    )


def _treasurers_and_admins_qs():
    return User.objects.filter(
        account_status=AccountStatus.ACTIVE,
        role__in=[UserRole.SYSTEM_ADMIN, UserRole.TREASURER],
    )


def _resolve_automated_recorder(preferred_actor=None) -> User | None:
    """Resolve an active Treasurer (or System Admin) user to stamp automated M-Pesa ledger records."""
    if preferred_actor is not None and getattr(preferred_actor, "pk", None):
        return preferred_actor
    treasurer = User.objects.filter(
        account_status=AccountStatus.ACTIVE, role=UserRole.TREASURER
    ).first()
    if treasurer:
        return treasurer
    admin = _system_admins_qs().first()
    if admin:
        return admin
    return User.objects.filter(is_superuser=True).first()


# =============================================================================
# 1. Suggested Amounts Due per Purpose (for Member "Pay with M-Pesa" UI)
# =============================================================================


def get_member_payment_suggestions(member: Member, *, as_of_date: date | None = None) -> dict[str, Any]:
    """Compute live suggested amount due & selectable obligations for a member."""
    today = as_of_date or timezone.localdate()
    year, month = today.year, today.month
    ensure_monthly_obligations(year, month, member=member)

    monthly_share = MonthlyShareContribution.objects.filter(
        member=member, year=year, month=month
    ).first()
    monthly_share_due = (
        monthly_share.share_arrears
        if monthly_share and monthly_share.share_arrears > ZERO
        else _q(get_decimal_setting(ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION))
    )

    welfare = WelfareContribution.objects.filter(
        member=member, year=year, month=month
    ).first()
    welfare_due = (
        welfare.arrears_amount
        if welfare and welfare.arrears_amount > ZERO
        else _q(get_decimal_setting(ConstitutionKey.MONTHLY_WELFARE_CONTRIBUTION))
    )

    entry_acc = ensure_entry_share_schedule(member, as_of_date=today)
    entry_due = entry_acc.balance_outstanding

    active_loans = list(
        LoanApplication.objects.filter(
            member=member,
            status__in=[LoanStatus.ACTIVE, LoanStatus.DEFAULTED],
        ).order_by("loan_number")
    )
    unpaid_fines = list(
        Fine.objects.filter(
            member=member,
            status__in=[FineStatus.UNPAID, FineStatus.PARTIAL],
        ).order_by("-incident_date")
    )
    active_projects = list(
        InvestmentProject.objects.filter(
            status__in=[InvestmentProjectStatus.FUNDRAISING, InvestmentProjectStatus.COMMENCED]
        ).order_by("project_code")
    )

    return {
        "period_year": year,
        "period_month": month,
        "monthly_share_due": _q(monthly_share_due),
        "welfare_due": _q(welfare_due),
        "entry_share_due": _q(entry_due),
        "active_loans": [
            {
                "id": ln.pk,
                "label": f"{ln.loan_number} ({ln.get_loan_type_display()}) — Balance Ksh {ln.total_outstanding:,.2f}",
                "outstanding": _q(ln.total_outstanding),
            }
            for ln in active_loans
            if ln.total_outstanding > ZERO
        ],
        "unpaid_fines": [
            {
                "id": f.pk,
                "label": f"{f.fine_number} ({f.get_fine_type_display()}) — Balance Ksh {f.balance_outstanding:,.2f}",
                "outstanding": _q(f.balance_outstanding),
            }
            for f in unpaid_fines
            if f.balance_outstanding > ZERO
        ],
        "active_projects": [
            {
                "id": p.pk,
                "label": f"{p.project_code} — {p.name}",
                "suggested": _q(p.standard_member_contribution),
            }
            for p in active_projects
        ],
        "max_single_amount": MAX_SINGLE_MPESA_AMOUNT,
    }


# =============================================================================
# 2. Initiate Member STK Push (Strict Active Member Ownership & Rate Limits)
# =============================================================================


def build_callback_urls(request=None) -> dict[str, str]:
    """Build exact Daraja STK Callback, C2B Validation & C2B Confirmation URLs with secret token."""
    cfg = get_mpesa_config()
    secret = cfg["callback_secret"]
    base = cfg["callback_base_url"]
    if not base and request is not None:
        base = request.build_absolute_uri("/").rstrip("/")
    if not base or not secret:
        return {"stk_callback": "", "c2b_validation": "", "c2b_confirmation": ""}
    return {
        "stk_callback": f"{base}{reverse('mpesa:stk_callback', args=[secret])}",
        "c2b_validation": f"{base}{reverse('mpesa:c2b_validation', args=[secret])}",
        "c2b_confirmation": f"{base}{reverse('mpesa:c2b_confirmation', args=[secret])}",
    }


def start_member_stk_push(
    *,
    user: User,
    member: Member,
    purpose: str,
    amount: Decimal,
    phone_number: str,
    loan: LoanApplication | None = None,
    fine: Fine | None = None,
    project: InvestmentProject | None = None,
    period_year: int | None = None,
    period_month: int | None = None,
    request=None,
    ip_address: str | None = None,
) -> MpesaTransaction:
    """
    Validate member eligibility, enforce per-member rate limits (1 pending at a time + cooldown),
    create `MpesaTransaction`, and initiate Safaricom Daraja STK Push.
    """
    from core.migration_guard import assert_mpesa_allowed

    assert_mpesa_allowed()
    cfg = get_mpesa_config()
    if not cfg["enabled"]:
        raise ValidationError("M-Pesa payments are currently disabled in System Settings.")

    if user.account_status != AccountStatus.ACTIVE or not user.is_active:
        raise PermissionDenied("Only active approved accounts can initiate M-Pesa payments.")
    if member.user_id != user.pk:
        raise PermissionDenied("You may only initiate M-Pesa payments for your own member account.")
    if member.status not in {MemberStatus.ACTIVE, MemberStatus.SUSPENDED}:
        raise ValidationError("Only active or suspended members may make M-Pesa payments.")

    amt = _q(amount)
    if amt < Decimal("1.00") or amt > MAX_SINGLE_MPESA_AMOUNT:
        raise ValidationError(
            f"Amount must be between Ksh 1.00 and Ksh {MAX_SINGLE_MPESA_AMOUNT:,.2f}."
        )

    normalized_phone = normalize_mpesa_phone(phone_number)

    # Validate target object matches member & purpose
    if purpose == MpesaPurpose.LOAN_REPAYMENT:
        if loan is None or loan.member_id != member.pk:
            raise ValidationError("Please select one of your active loans to repay.")
        if loan.status not in {LoanStatus.ACTIVE, LoanStatus.DEFAULTED}:
            raise ValidationError("Selected loan is not active for repayment.")
    elif purpose == MpesaPurpose.FINE:
        if fine is None or fine.member_id != member.pk:
            raise ValidationError("Please select one of your unpaid fines.")
        if fine.status not in {FineStatus.UNPAID, FineStatus.PARTIAL}:
            raise ValidationError("Selected fine is already paid or waived.")
    elif purpose == MpesaPurpose.PROJECT:
        if project is None:
            raise ValidationError("Please select an active investment project.")
        if project.status not in {InvestmentProjectStatus.FUNDRAISING, InvestmentProjectStatus.COMMENCED}:
            raise ValidationError("Selected investment project is not open for contributions.")

    # Auto-expire stale pending requests first so an abandoned request doesn't block forever
    timeout_cutoff = timezone.now() - timedelta(minutes=cfg["pending_timeout_minutes"])
    MpesaTransaction.objects.filter(
        member=member,
        status__in=[MpesaStatus.INITIATED, MpesaStatus.PENDING],
        created_at__lt=timeout_cutoff,
    ).update(
        status=MpesaStatus.TIMEOUT,
        result_description="Automatically timed out before new payment attempt.",
    )

    # Rate limit 1: strictly 1 live pending STK Push per member at a time
    if MpesaTransaction.objects.filter(
        member=member,
        status__in=[MpesaStatus.INITIATED, MpesaStatus.PENDING],
    ).exists():
        raise ValidationError(
            "You already have a pending M-Pesa payment prompt on your phone. "
            "Please complete or wait for it to finish before starting another."
        )

    # Rate limit 2: per-member cooldown between STK attempts
    cooldown_key = f"g10:mpesa:cooldown:{member.pk}"
    if cache.get(cooldown_key):
        raise ValidationError(
            f"Please wait {cfg['cooldown_seconds']} seconds between M-Pesa payment attempts."
        )

    today = timezone.localdate()
    p_year = period_year or today.year
    p_month = period_month or today.month
    urls = build_callback_urls(request)
    if not urls["stk_callback"]:
        raise ValidationError(
            "M-Pesa Callback Base URL is not configured yet. Please contact the System Admin."
        )

    tx = MpesaTransaction.objects.create(
        channel=MpesaChannel.STK_PUSH,
        member=member,
        initiated_by=user,
        purpose=purpose,
        loan=loan if purpose == MpesaPurpose.LOAN_REPAYMENT else None,
        fine=fine if purpose == MpesaPurpose.FINE else None,
        project=project if purpose == MpesaPurpose.PROJECT else None,
        period_year=p_year,
        period_month=p_month,
        phone_number=normalized_phone,
        account_reference=member.member_number[:20],
        amount=amt,
        status=MpesaStatus.INITIATED,
        is_sandbox=cfg["is_sandbox"],
    )

    cache.set(cooldown_key, 1, timeout=cfg["cooldown_seconds"])

    try:
        resp = initiate_stk_push(
            phone_number=normalized_phone,
            amount=amt,
            account_reference=member.member_number,
            transaction_desc=MpesaPurpose(purpose).label[:13],
            callback_url=urls["stk_callback"],
        )
        tx.merchant_request_id = str(resp.get("MerchantRequestID") or "")[:100]
        tx.checkout_request_id = str(resp.get("CheckoutRequestID") or "")[:120] or None
        tx.result_code = str(resp.get("ResponseCode") or "")[:30]
        tx.result_description = str(
            resp.get("CustomerMessage") or resp.get("ResponseDescription") or "STK Push sent"
        )
        if str(resp.get("ResponseCode")) == "0":
            tx.status = MpesaStatus.PENDING
        else:
            tx.status = MpesaStatus.FAILED
        tx.save(
            update_fields=[
                "merchant_request_id",
                "checkout_request_id",
                "result_code",
                "result_description",
                "status",
                "updated_at",
            ]
        )
    except DarajaAPIError as exc:
        tx.status = MpesaStatus.FAILED
        tx.result_description = str(exc)[:500]
        tx.save(update_fields=["status", "result_description", "updated_at"])
        _notify_admin_mpesa_issue(
            title=f"M-Pesa STK Initiation Failed — {member.full_name}",
            message=f"STK Push of Ksh {amt:,.2f} for {member.member_number} failed: {exc}",
            link_url=reverse("mpesa:admin_list"),
        )
        raise ValidationError(f"Could not send M-Pesa prompt: {exc}") from exc

    record_audit_event(
        category=AuditCategory.FINANCIAL,
        action="MPESA_STK_INITIATED",
        actor=user,
        target=tx,
        summary=(
            f"{member.full_name} ({member.member_number}) initiated M-Pesa STK Push "
            f"of Ksh {amt:,.2f} for {tx.get_purpose_display()} (CheckoutID: {tx.checkout_request_id})."
        ),
        metadata={
            "purpose": purpose,
            "amount": str(amt),
            "checkout_request_id": tx.checkout_request_id,
            "is_sandbox": tx.is_sandbox,
        },
        ip_address=ip_address,
    )
    return tx


# =============================================================================
# 3. Automatic Accounting Recording Engine (Atomic & Idempotent)
# =============================================================================


def _post_advance_credit(
    *,
    tx: MpesaTransaction,
    member: Member,
    surplus: Decimal,
    tx_date: date,
    recorder: User | None,
) -> MemberLedgerEntry:
    """Record overpayment surplus above due amount as a flagged Advance Credit ledger entry."""
    surplus = _q(surplus)
    entry = MemberLedgerEntry.objects.create(
        member=member,
        entry_type=LedgerEntryType.ADVANCE_CREDIT,
        amount=surplus,
        transaction_date=tx_date,
        period_year=tx.period_year or tx_date.year,
        period_month=tx.period_month or tx_date.month,
        recorded_by=recorder,
        reference_code=f"MPESA-{tx.mpesa_receipt_number or tx.pk}",
        description=(
            f"M-Pesa Overpayment Advance Credit ({tx.mpesa_receipt_number or tx.pk}) — "
            f"Surplus above {tx.get_purpose_display()}"
        ),
    )
    tx.advance_amount = surplus
    tx.is_advance_applied = True
    tx.advance_ledger_entry = entry
    return entry


def _notify_admin_mpesa_issue(*, title: str, message: str, link_url: str = "") -> None:
    admins = list(_system_admins_qs())
    if admins:
        notify_users(
            recipients=admins,
            category=NotificationCategory.CONTRIBUTION,
            title=title,
            message=message,
            link_url=link_url or reverse("mpesa:admin_list"),
            send_email=True,
            send_sms=False,
        )


def _notify_mpesa_success(tx: MpesaTransaction) -> None:
    """Notify System Admin (in-app + email + SMS if configured) AND Member (confirmation + receipt link)."""
    member_label = (
        f"{tx.member.full_name} ({tx.member.member_number})"
        if tx.member_id
        else (tx.payer_name or tx.phone_number)
    )
    amt = tx.effective_amount
    ts_str = (
        timezone.localtime(tx.transaction_date).strftime("%d %b %Y %H:%M")
        if tx.transaction_date
        else timezone.localtime(timezone.now()).strftime("%d %b %Y %H:%M")
    )
    sandbox_prefix = "[SANDBOX] " if tx.is_sandbox else ""

    # 1. Notify System Admins (in-app badge + email + SMS if enabled)
    admins = list(_system_admins_qs())
    if admins:
        extra_flags = []
        if tx.amount_mismatch:
            extra_flags.append(
                f"AMOUNT MISMATCH (requested Ksh {tx.amount:,.2f}, received Ksh {amt:,.2f})"
            )
        if tx.is_advance_applied:
            extra_flags.append(f"OVERPAYMENT ADVANCE: Ksh {tx.advance_amount:,.2f} flagged")
        flag_suffix = f" | ALERT: {'; '.join(extra_flags)}" if extra_flags else ""

        notify_users(
            recipients=admins,
            category=NotificationCategory.CONTRIBUTION,
            title=f"{sandbox_prefix}M-Pesa Received: Ksh {amt:,.2f} ({tx.mpesa_receipt_number})",
            message=(
                f"Member: {member_label} | Amount: Ksh {amt:,.2f} | "
                f"Purpose: {tx.get_purpose_display()} | "
                f"M-Pesa Receipt: {tx.mpesa_receipt_number} | Time: {ts_str}{flag_suffix}"
            ),
            link_url=reverse("mpesa:admin_list"),
            send_email=True,
            send_sms=True,
        )

    # 2. Notify Member with confirmation & direct PDF receipt link
    if tx.member_id and tx.member.user_id:
        adv_note = (
            f" Overpayment of Ksh {tx.advance_amount:,.2f} has been credited as an advance."
            if tx.is_advance_applied
            else ""
        )
        notify_user(
            recipient=tx.member.user,
            category=NotificationCategory.CONTRIBUTION,
            title=f"{sandbox_prefix}M-Pesa Payment Confirmed ({tx.mpesa_receipt_number})",
            message=(
                f"We received your M-Pesa payment of Ksh {amt:,.2f} for {tx.get_purpose_display()} "
                f"(Receipt: {tx.official_receipt_code}, M-Pesa Ref: {tx.mpesa_receipt_number}) at {ts_str}.{adv_note}"
            ),
            link_url=tx.get_receipt_pdf_url(),
            send_email=True,
            send_sms=False,
        )


def _record_successful_mpesa_transaction(tx: MpesaTransaction, *, actor: User | None = None) -> MpesaTransaction:
    """
    Atomically record a confirmed SUCCESS `MpesaTransaction` into the appropriate G-10 module,
    handling overpayment advances, amount mismatch alerts, double-entry GL (`1015 M-Pesa Clearing`),
    official receipt linkage, audit logging, and notifications.

    MUST be called inside `transaction.atomic()` with `tx` locked via `select_for_update()`.
    """
    if tx.is_recorded:
        return tx
    if not tx.member_id:
        tx.is_unallocated = True
        tx.save(update_fields=["is_unallocated", "updated_at"])
        return tx

    seed_chart_of_accounts()
    recorder = _resolve_automated_recorder(actor or tx.initiated_by)
    member = tx.member
    amt = _q(tx.effective_amount)
    tx_date = (
        timezone.localtime(tx.transaction_date).date()
        if tx.transaction_date
        else timezone.localdate()
    )
    year = tx.period_year or tx_date.year
    month = tx.period_month or tx_date.month
    mpesa_ref = tx.mpesa_receipt_number or f"MPESA-{tx.pk}"
    notes = f"Auto-recorded M-Pesa ({tx.get_channel_display()}) Ref: {mpesa_ref}" + (
        " [SANDBOX]" if tx.is_sandbox else ""
    )

    # Check requested vs received amount mismatch (for STK Push)
    if (
        tx.channel == MpesaChannel.STK_PUSH
        and tx.amount_received is not None
        and _q(tx.amount_received) != _q(tx.amount)
    ):
        tx.amount_mismatch = True

    try:
        if tx.purpose == MpesaPurpose.MONTHLY_SHARE:
            ensure_monthly_obligations(year, month, member=member)
            obs = MonthlyShareContribution.objects.select_for_update().get(
                member=member, year=year, month=month
            )
            due_now = obs.share_arrears if obs.share_arrears > ZERO else obs.amount_due
            apply_amt = min(amt, due_now) if due_now > ZERO else ZERO
            surplus = _q(amt - apply_amt)
            if apply_amt > ZERO:
                receipt = record_contribution_payment(
                    member=member,
                    recorded_by=recorder,
                    payment_date=tx_date,
                    payment_method=PaymentMethod.MPESA,
                    payment_reference=mpesa_ref,
                    period_year=year,
                    period_month=month,
                    monthly_share_amount=apply_amt,
                    notes=notes,
                    allow_automated_mpesa=True,
                )
                tx.contribution_receipt = receipt
            if surplus > ZERO:
                _post_advance_credit(tx=tx, member=member, surplus=surplus, tx_date=tx_date, recorder=recorder)

        elif tx.purpose == MpesaPurpose.WELFARE:
            ensure_monthly_obligations(year, month, member=member)
            obs = WelfareContribution.objects.select_for_update().get(
                member=member, year=year, month=month
            )
            due_now = obs.arrears_amount if obs.arrears_amount > ZERO else obs.amount_due
            apply_amt = min(amt, due_now) if due_now > ZERO else ZERO
            surplus = _q(amt - apply_amt)
            if apply_amt > ZERO:
                receipt = record_contribution_payment(
                    member=member,
                    recorded_by=recorder,
                    payment_date=tx_date,
                    payment_method=PaymentMethod.MPESA,
                    payment_reference=mpesa_ref,
                    period_year=year,
                    period_month=month,
                    welfare_amount=apply_amt,
                    notes=notes,
                    allow_automated_mpesa=True,
                )
                tx.contribution_receipt = receipt
            if surplus > ZERO:
                _post_advance_credit(tx=tx, member=member, surplus=surplus, tx_date=tx_date, recorder=recorder)

        elif tx.purpose == MpesaPurpose.ENTRY_SHARE:
            entry_acc = ensure_entry_share_schedule(member, as_of_date=tx_date)
            due_now = entry_acc.balance_outstanding
            apply_amt = min(amt, due_now) if due_now > ZERO else ZERO
            surplus = _q(amt - apply_amt)
            if apply_amt > ZERO:
                receipt = record_contribution_payment(
                    member=member,
                    recorded_by=recorder,
                    payment_date=tx_date,
                    payment_method=PaymentMethod.MPESA,
                    payment_reference=mpesa_ref,
                    entry_share_amount=apply_amt,
                    notes=notes,
                    allow_automated_mpesa=True,
                )
                tx.contribution_receipt = receipt
            if surplus > ZERO:
                _post_advance_credit(tx=tx, member=member, surplus=surplus, tx_date=tx_date, recorder=recorder)

        elif tx.purpose == MpesaPurpose.LOAN_REPAYMENT and tx.loan_id:
            loan = LoanApplication.objects.select_for_update().get(pk=tx.loan_id)
            due_now = _q(loan.total_outstanding)
            apply_amt = min(amt, due_now) if due_now > ZERO else ZERO
            surplus = _q(amt - apply_amt)
            if apply_amt > ZERO:
                repayment = record_loan_repayment(
                    loan=loan,
                    amount=apply_amt,
                    recorded_by=recorder,
                    payment_date=tx_date,
                    payment_method=PaymentMethod.MPESA,
                    payment_reference=mpesa_ref,
                    notes=notes,
                    allow_automated_mpesa=True,
                )
                tx.loan_repayment = repayment
            if surplus > ZERO:
                _post_advance_credit(tx=tx, member=member, surplus=surplus, tx_date=tx_date, recorder=recorder)

        elif tx.purpose == MpesaPurpose.FINE and tx.fine_id:
            fine = Fine.objects.select_for_update().get(pk=tx.fine_id)
            due_now = _q(fine.balance_outstanding)
            apply_amt = min(amt, due_now) if due_now > ZERO else ZERO
            surplus = _q(amt - apply_amt)
            if apply_amt > ZERO:
                fine_pay = collect_fine_payment(
                    fine=fine,
                    amount=apply_amt,
                    collected_by=recorder,
                    payment_date=tx_date,
                    payment_method=PaymentMethod.MPESA,
                    payment_reference=mpesa_ref,
                    notes=notes,
                    allow_automated_mpesa=True,
                )
                tx.fine_payment = fine_pay
            if surplus > ZERO:
                _post_advance_credit(tx=tx, member=member, surplus=surplus, tx_date=tx_date, recorder=recorder)

        elif tx.purpose == MpesaPurpose.PROJECT and tx.project_id:
            project = InvestmentProject.objects.select_for_update().get(pk=tx.project_id)
            try:
                proj_contrib = record_project_member_contribution(
                    project=project,
                    member=member,
                    amount=amt,
                    received_by=recorder,
                    contribution_date=tx_date,
                    payment_method=PaymentMethod.MPESA,
                    payment_reference=mpesa_ref,
                    notes=notes,
                    allow_automated_mpesa=True,
                )
                tx.project_contribution = proj_contrib
            except ValidationError:
                # E.g. 20% cap exceeded -> hold as flagged advance credit rather than dropping member's cash!
                _post_advance_credit(tx=tx, member=member, surplus=amt, tx_date=tx_date, recorder=recorder)

        else:
            _post_advance_credit(tx=tx, member=member, surplus=amt, tx_date=tx_date, recorder=recorder)

        tx.is_recorded = True
        tx.recorded_at = timezone.now()
        tx.is_unallocated = False
        tx.recording_error = ""
        tx.save()

    except Exception as exc:
        tx.recording_error = str(exc)[:1000]
        tx.save(update_fields=["recording_error", "amount_mismatch", "updated_at"])
        _notify_admin_mpesa_issue(
            title=f"M-Pesa Auto-Recording Attention Needed ({mpesa_ref})",
            message=(
                f"M-Pesa payment {mpesa_ref} of Ksh {amt:,.2f} from {member.full_name} succeeded "
                f"but could not be auto-recorded: {exc}"
            ),
            link_url=reverse("mpesa:admin_list"),
        )
        raise

    record_audit_event(
        category=AuditCategory.FINANCIAL,
        action="MPESA_PAYMENT_RECORDED",
        actor=recorder,
        target=tx,
        summary=(
            f"Auto-recorded M-Pesa {mpesa_ref} (Ksh {amt:,.2f}) for {member.member_number} "
            f"[{tx.get_purpose_display()}] — Receipt: {tx.official_receipt_code}."
        ),
        metadata={
            "mpesa_receipt_number": mpesa_ref,
            "amount_received": str(amt),
            "advance_amount": str(tx.advance_amount),
            "amount_mismatch": tx.amount_mismatch,
            "is_sandbox": tx.is_sandbox,
        },
    )

    try:
        _notify_mpesa_success(tx)
    except Exception:
        pass
    return tx


# =============================================================================
# 4. STK Callback Handler (Idempotent, Locked, Secret-Protected)
# =============================================================================


def _extract_callback_metadata(items: list[dict]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in items or []:
        name = item.get("Name")
        if name:
            out[name] = item.get("Value")
    return out


def _status_from_result_code(code_str: str) -> str:
    code = str(code_str).strip()
    if code == "0":
        return MpesaStatus.SUCCESS
    if code == "1032":
        return MpesaStatus.CANCELLED
    if code in {"1037", "1025", "1019"}:
        return MpesaStatus.TIMEOUT
    return MpesaStatus.FAILED


@transaction.atomic
def process_stk_callback(payload: dict, *, ip_address: str | None = None) -> MpesaTransaction | None:
    """
    Process a Safaricom Daraja STK Push callback payload atomically & idempotently.

    - Locks the `MpesaTransaction` row with `select_for_update()`.
    - Duplicate callbacks (same `CheckoutRequestID` already recorded, or duplicate `MpesaReceiptNumber`)
      return immediately without double-recording!
    """
    body = payload.get("Body") if isinstance(payload, dict) else None
    stk = body.get("stkCallback") if isinstance(body, dict) else None
    if not isinstance(stk, dict):
        raise ValidationError("Invalid Daraja STK callback JSON structure.")

    checkout_id = str(stk.get("CheckoutRequestID") or "").strip()
    merchant_id = str(stk.get("MerchantRequestID") or "").strip()
    if not checkout_id:
        raise ValidationError("Missing CheckoutRequestID in Daraja STK callback.")

    tx = (
        MpesaTransaction.objects.select_for_update()
        .select_related("member", "member__user", "loan", "fine", "project", "initiated_by")
        .filter(checkout_request_id=checkout_id)
        .first()
    )
    if tx is None:
        _notify_admin_mpesa_issue(
            title="Unknown M-Pesa STK Callback Received",
            message=f"Received STK callback for unknown CheckoutRequestID {checkout_id}.",
            link_url=reverse("mpesa:admin_list"),
        )
        return None

    # Idempotency guard 1: already recorded successfully
    if tx.is_recorded or tx.status == MpesaStatus.SUCCESS:
        return tx

    result_code = str(stk.get("ResultCode", "")).strip()
    result_desc = str(stk.get("ResultDesc") or "").strip()
    tx.raw_callback_json = payload
    tx.result_code = result_code[:30]
    tx.result_description = result_desc
    if merchant_id and not tx.merchant_request_id:
        tx.merchant_request_id = merchant_id[:100]

    new_status = _status_from_result_code(result_code)
    if new_status != MpesaStatus.SUCCESS:
        tx.status = new_status
        tx.save(
            update_fields=[
                "status",
                "result_code",
                "result_description",
                "merchant_request_id",
                "raw_callback_json",
                "updated_at",
            ]
        )
        if tx.member_id and tx.member.user_id:
            notify_user(
                recipient=tx.member.user,
                category=NotificationCategory.CONTRIBUTION,
                title=f"M-Pesa Payment {tx.get_status_display()}",
                message=(
                    f"Your M-Pesa payment of Ksh {tx.amount:,.2f} ({tx.get_purpose_display()}) "
                    f"did not complete: {result_desc or tx.get_status_display()}."
                ),
                link_url=tx.get_absolute_url(),
                send_email=False,
            )
        if new_status == MpesaStatus.FAILED:
            _notify_admin_mpesa_issue(
                title=f"M-Pesa Payment Failed ({tx.member.member_number if tx.member_id else tx.phone_number})",
                message=f"Amount Ksh {tx.amount:,.2f} failed with code {result_code}: {result_desc}",
                link_url=reverse("mpesa:admin_list"),
            )
        return tx

    meta_items = (stk.get("CallbackMetadata") or {}).get("Item") or []
    meta = _extract_callback_metadata(meta_items)
    receipt_no = str(meta.get("MpesaReceiptNumber") or "").strip().upper()
    amt_raw = meta.get("Amount")
    tx_date = parse_daraja_timestamp(meta.get("TransactionDate")) or timezone.now()
    callback_phone = str(meta.get("PhoneNumber") or "").strip()

    # Idempotency guard 2: unique MpesaReceiptNumber already exists on another transaction
    if receipt_no and MpesaTransaction.objects.exclude(pk=tx.pk).filter(
        mpesa_receipt_number=receipt_no
    ).exists():
        return MpesaTransaction.objects.get(mpesa_receipt_number=receipt_no)

    tx.status = MpesaStatus.SUCCESS
    tx.mpesa_receipt_number = receipt_no or None
    tx.amount_received = _q(amt_raw) if amt_raw is not None else tx.amount
    tx.transaction_date = tx_date
    if callback_phone:
        tx.phone_number = callback_phone[:20]
    tx.save(
        update_fields=[
            "status",
            "mpesa_receipt_number",
            "amount_received",
            "transaction_date",
            "phone_number",
            "result_code",
            "result_description",
            "merchant_request_id",
            "raw_callback_json",
            "updated_at",
        ]
    )

    return _record_successful_mpesa_transaction(tx)


# =============================================================================
# 5. STK Push Query API Fallback (Button + `check_pending_mpesa` Cron Command)
# =============================================================================


@transaction.atomic
def check_pending_stk_transaction(tx_id: int) -> MpesaTransaction:
    """
    Query Safaricom Daraja STK Push Query API for a single `INITIATED`/`PENDING` transaction.

    - If Daraja confirms ResultCode 0 -> records payment atomically!
    - If Daraja returns cancelled/failed -> updates status!
    - If still pending AND older than `mpesa_pending_timeout_minutes` -> marks `TIMEOUT`.
    """
    from core.migration_guard import assert_mpesa_allowed

    assert_mpesa_allowed()
    cfg = get_mpesa_config()
    tx = (
        MpesaTransaction.objects.select_for_update()
        .select_related("member", "member__user", "loan", "fine", "project", "initiated_by")
        .get(pk=tx_id)
    )
    if tx.is_terminal:
        return tx

    timeout_cutoff = timezone.now() - timedelta(minutes=cfg["pending_timeout_minutes"])
    if not tx.checkout_request_id:
        if tx.created_at < timeout_cutoff:
            tx.status = MpesaStatus.TIMEOUT
            tx.result_description = "No CheckoutRequestID received before timeout."
            tx.save(update_fields=["status", "result_description", "updated_at"])
        return tx

    try:
        resp = query_stk_push_status(tx.checkout_request_id)
    except DarajaAPIError as exc:
        if tx.created_at < timeout_cutoff:
            tx.status = MpesaStatus.TIMEOUT
            tx.result_description = f"Timed out after query error: {exc}"[:500]
            tx.save(update_fields=["status", "result_description", "updated_at"])
        return tx

    result_code = resp.get("ResultCode")
    result_desc = str(resp.get("ResultDesc") or resp.get("ResponseDescription") or "").strip()

    if result_code is None or str(result_code).strip() == "":
        if tx.created_at < timeout_cutoff:
            tx.status = MpesaStatus.TIMEOUT
            tx.result_description = result_desc or "Timed out waiting for M-Pesa confirmation."
            tx.save(update_fields=["status", "result_description", "updated_at"])
        return tx

    tx.raw_callback_json = resp
    tx.result_code = str(result_code).strip()[:30]
    tx.result_description = result_desc
    new_status = _status_from_result_code(str(result_code))

    if new_status == MpesaStatus.SUCCESS:
        tx.status = MpesaStatus.SUCCESS
        # STK Query doesn't always return MpesaReceiptNumber — preserve existing or synthesize fallback ref
        if not tx.mpesa_receipt_number:
            fallback_ref = str(resp.get("MpesaReceiptNumber") or "").strip().upper()
            tx.mpesa_receipt_number = fallback_ref or f"STKQ-{tx.pk}-{timezone.now().strftime('%H%M%S')}"
        if tx.amount_received is None:
            tx.amount_received = tx.amount
        if tx.transaction_date is None:
            tx.transaction_date = timezone.now()
        tx.save(
            update_fields=[
                "status",
                "mpesa_receipt_number",
                "amount_received",
                "transaction_date",
                "result_code",
                "result_description",
                "raw_callback_json",
                "updated_at",
            ]
        )
        return _record_successful_mpesa_transaction(tx)

    tx.status = new_status
    tx.save(
        update_fields=[
            "status",
            "result_code",
            "result_description",
            "raw_callback_json",
            "updated_at",
        ]
    )
    return tx


def check_all_pending_mpesa_transactions() -> dict[str, int]:
    """Batch runner invoked by `python manage.py check_pending_mpesa` (cPanel cron)."""
    from core.migration_guard import is_migration_mode_active

    if is_migration_mode_active():
        return {
            "checked": 0,
            "succeeded": 0,
            "failed_or_cancelled": 0,
            "timed_out": 0,
            "still_pending": 0,
            "skipped_migration_mode": True,
        }
    pending_ids = list(
        MpesaTransaction.objects.filter(
            channel=MpesaChannel.STK_PUSH,
            status__in=[MpesaStatus.INITIATED, MpesaStatus.PENDING],
        ).values_list("pk", flat=True)
    )
    stats = {"checked": 0, "succeeded": 0, "failed_or_cancelled": 0, "timed_out": 0, "still_pending": 0}
    for pk in pending_ids:
        tx = check_pending_stk_transaction(pk)
        stats["checked"] += 1
        if tx.status == MpesaStatus.SUCCESS:
            stats["succeeded"] += 1
        elif tx.status == MpesaStatus.TIMEOUT:
            stats["timed_out"] += 1
        elif tx.status in {MpesaStatus.FAILED, MpesaStatus.CANCELLED}:
            stats["failed_or_cancelled"] += 1
        else:
            stats["still_pending"] += 1
    return stats


# =============================================================================
# 6. Direct Paybill (C2B) Confirmation & Unallocated Payments Queue
# =============================================================================


@transaction.atomic
def process_c2b_confirmation(payload: dict, *, ip_address: str | None = None) -> MpesaTransaction:
    """
    Process a Safaricom Daraja C2B Confirmation callback idempotently.

    - Treats `BillRefNumber` as the member number (case-insensitive trimmed).
    - Matched member -> automatically records payment as Monthly Share Contribution (or advance).
    - Unmatched `BillRefNumber` -> saves in the **Unallocated Payments** queue (`is_unallocated=True`)
      and alerts System Admin & Treasurer to assign it manually.
    """
    if not isinstance(payload, dict):
        raise ValidationError("Invalid C2B JSON payload.")

    trans_id = str(payload.get("TransID") or "").strip().upper()
    if not trans_id:
        raise ValidationError("Missing TransID in C2B payload.")

    # Strict idempotency on unique MpesaReceiptNumber (`TransID`)
    existing = MpesaTransaction.objects.select_for_update().filter(
        mpesa_receipt_number=trans_id
    ).first()
    if existing is not None:
        return existing

    cfg = get_mpesa_config()
    amt = _q(payload.get("TransAmount") or "0.00")
    if amt <= ZERO:
        raise ValidationError("C2B TransAmount must be positive.")

    bill_ref = str(payload.get("BillRefNumber") or "").strip()
    msisdn = str(payload.get("MSISDN") or "").strip()
    payer_name = " ".join(
        part.strip()
        for part in (
            str(payload.get("FirstName") or ""),
            str(payload.get("MiddleName") or ""),
            str(payload.get("LastName") or ""),
        )
        if part.strip()
    )
    tx_date = parse_daraja_timestamp(payload.get("TransTime")) or timezone.now()

    matched_member = None
    if bill_ref:
        matched_member = (
            Member.objects.select_related("user")
            .filter(member_number__iexact=bill_ref)
            .first()
        )

    try:
        tx = MpesaTransaction.objects.create(
            channel=MpesaChannel.C2B_PAYBILL,
            member=matched_member,
            purpose=MpesaPurpose.MONTHLY_SHARE if matched_member else MpesaPurpose.UNALLOCATED,
            period_year=timezone.localtime(tx_date).year,
            period_month=timezone.localtime(tx_date).month,
            phone_number=msisdn[:20] or "UNKNOWN",
            account_reference=bill_ref[:60],
            payer_name=payer_name[:150],
            amount=amt,
            amount_received=amt,
            mpesa_receipt_number=trans_id[:40],
            status=MpesaStatus.SUCCESS,
            result_code="0",
            result_description="C2B Paybill payment confirmed",
            transaction_date=tx_date,
            is_unallocated=matched_member is None,
            is_sandbox=cfg["is_sandbox"],
            raw_callback_json=payload,
        )
    except IntegrityError:
        return MpesaTransaction.objects.get(mpesa_receipt_number=trans_id)

    if matched_member is not None:
        return _record_successful_mpesa_transaction(tx)

    # Unmatched C2B -> alert Treasurer & System Admin immediately
    recipients = list(_treasurers_and_admins_qs())
    if recipients:
        notify_users(
            recipients=recipients,
            category=NotificationCategory.CONTRIBUTION,
            title=f"Unallocated M-Pesa C2B Payment: Ksh {amt:,.2f} ({trans_id})",
            message=(
                f"Direct Paybill payment {trans_id} of Ksh {amt:,.2f} from {payer_name or msisdn} "
                f"with Account Ref '{bill_ref or 'BLANK'}' did not match any member number. "
                f"Assign it in the Unallocated Payments queue."
            ),
            link_url=reverse("mpesa:unallocated_list"),
            send_email=True,
            send_sms=False,
        )
    record_audit_event(
        category=AuditCategory.FINANCIAL,
        action="MPESA_C2B_UNALLOCATED",
        actor=None,
        target=tx,
        summary=(
            f"Unmatched C2B payment {trans_id} (Ksh {amt:,.2f}, Account Ref '{bill_ref}') "
            f"queued for manual Treasurer/Admin allocation."
        ),
        metadata={"trans_id": trans_id, "bill_ref": bill_ref, "amount": str(amt)},
        ip_address=ip_address,
    )
    return tx


@transaction.atomic
def allocate_unallocated_mpesa_payment(
    *,
    tx: MpesaTransaction,
    member: Member,
    purpose: str,
    actor: User,
    loan: LoanApplication | None = None,
    fine: Fine | None = None,
    project: InvestmentProject | None = None,
    period_year: int | None = None,
    period_month: int | None = None,
    ip_address: str | None = None,
) -> MpesaTransaction:
    """Assign an unallocated C2B M-Pesa payment to a member & purpose and auto-record it."""
    if not (can_record_money(actor) or can_manage_users(actor)):
        raise PermissionDenied("Only the Treasurer or System Admin may allocate unallocated M-Pesa payments.")

    locked = MpesaTransaction.objects.select_for_update().get(pk=tx.pk)
    if locked.is_recorded or not locked.is_unallocated:
        raise ValidationError("This M-Pesa transaction is already allocated and recorded.")

    locked.member = member
    locked.purpose = purpose
    locked.loan = loan if purpose == MpesaPurpose.LOAN_REPAYMENT else None
    locked.fine = fine if purpose == MpesaPurpose.FINE else None
    locked.project = project if purpose == MpesaPurpose.PROJECT else None
    if period_year:
        locked.period_year = period_year
    if period_month:
        locked.period_month = period_month
    locked.allocated_by = actor
    locked.allocated_at = timezone.now()
    locked.save()

    recorded = _record_successful_mpesa_transaction(locked, actor=actor)
    record_audit_event(
        category=AuditCategory.FINANCIAL,
        action="MPESA_C2B_ALLOCATED",
        actor=actor,
        target=recorded,
        summary=(
            f"{actor.display_name} allocated M-Pesa {recorded.mpesa_receipt_number} "
            f"(Ksh {recorded.effective_amount:,.2f}) to {member.member_number} [{recorded.get_purpose_display()}]."
        ),
        ip_address=ip_address,
    )
    return recorded


# =============================================================================
# 7. M-Pesa Clearing Reconciliation & Sweep to Main I&M Bank Kitale Account
# =============================================================================


@transaction.atomic
def reconcile_mpesa_to_main_bank(
    *,
    tx_ids: list[int],
    bank_transfer_reference: str,
    reconciliation_date: date | None,
    actor: User,
    notes: str = "",
    ip_address: str | None = None,
) -> tuple[JournalEntry, int, Decimal]:
    """
    Reconcile selected confirmed M-Pesa transactions as banked into the Main I&M Bank Kitale
    Account, posting a single balanced double-entry GL transfer:
        DR 1010 Main Bank Account — I&M Bank Kitale
        CR 1015 M-Pesa Clearing Account
    """
    if not (can_record_money(actor) or can_manage_users(actor)):
        raise PermissionDenied("Only the Treasurer or System Admin may reconcile M-Pesa settlements.")

    cleaned_ref = (bank_transfer_reference or "").strip()
    if not cleaned_ref:
        raise ValidationError("Enter the I&M Bank deposit / M-Pesa settlement transfer reference.")

    txs = list(
        MpesaTransaction.objects.select_for_update()
        .filter(
            pk__in=tx_ids,
            status=MpesaStatus.SUCCESS,
            is_reconciled=False,
        )
        .order_by("id")
    )
    if not txs:
        raise ValidationError("No unreconciled successful M-Pesa transactions selected.")

    seed_chart_of_accounts()
    total = sum((_q(t.effective_amount) for t in txs), ZERO)
    rec_date = reconciliation_date or timezone.localdate()
    id_sig = "-".join(str(t.pk) for t in txs[:10])
    source_key = f"mpesa_bank_sweep:{cleaned_ref}:{id_sig}:{len(txs)}"

    journal = post_journal_entry(
        entry_date=rec_date,
        description=(
            f"M-Pesa Clearing Sweep to I&M Bank ({cleaned_ref}) — {len(txs)} transaction(s)"
            + (f" — {notes.strip()}" if notes.strip() else "")
        )[:255],
        lines=[
            (
                GLAccountCode.MAIN_BANK,
                total,
                ZERO,
                f"M-Pesa settlement banked into I&M Bank Kitale ({cleaned_ref})",
            ),
            (
                GLAccountCode.MPESA_CLEARING,
                ZERO,
                total,
                f"Cleared {len(txs)} M-Pesa payment(s) ({cleaned_ref})",
            ),
        ],
        source_module="mpesa",
        source_key=source_key,
        reference_code=cleaned_ref[:60],
        posted_by=actor,
    )

    now = timezone.now()
    for t in txs:
        t.is_reconciled = True
        t.reconciled_by = actor
        t.reconciled_at = now
        t.bank_transfer_reference = cleaned_ref[:80]
        t.reconciliation_journal = journal
        t.save(
            update_fields=[
                "is_reconciled",
                "reconciled_by",
                "reconciled_at",
                "bank_transfer_reference",
                "reconciliation_journal",
                "updated_at",
            ]
        )

    record_audit_event(
        category=AuditCategory.FINANCIAL,
        action="MPESA_RECONCILED_TO_BANK",
        actor=actor,
        target=journal,
        summary=(
            f"Reconciled {len(txs)} M-Pesa payment(s) totaling Ksh {total:,.2f} into "
            f"Main I&M Bank Kitale (Ref: {cleaned_ref}, Journal: {journal.entry_number})."
        ),
        metadata={
            "tx_count": len(txs),
            "total_amount": str(total),
            "bank_transfer_reference": cleaned_ref,
            "journal_number": journal.entry_number,
        },
        ip_address=ip_address,
    )
    return journal, len(txs), total


def get_mpesa_clearing_summary() -> dict[str, Any]:
    """Return live M-Pesa Clearing GL balance vs unreconciled M-Pesa transaction totals."""
    seed_chart_of_accounts()
    gl_balance = get_account_balance(GLAccountCode.MPESA_CLEARING)
    unreconciled_qs = MpesaTransaction.objects.filter(
        status=MpesaStatus.SUCCESS,
        is_reconciled=False,
    )
    unreconciled_total = (
        unreconciled_qs.aggregate(t=Sum("amount_received"))["t"]
        or unreconciled_qs.aggregate(t=Sum("amount"))["t"]
        or ZERO
    )
    unallocated_count = MpesaTransaction.objects.filter(is_unallocated=True).count()
    return {
        "clearing_gl_balance": _q(gl_balance),
        "unreconciled_count": unreconciled_qs.count(),
        "unreconciled_total": _q(unreconciled_total),
        "unallocated_count": unallocated_count,
    }
