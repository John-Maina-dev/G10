"""
Core financial calculations & approval workflow services for the `loans` app.

Full workflow:
  Draft -> Submitted -> Voting (all members; borrower excluded for unsecured)
        -> Approved / Rejected
        -> Disbursed (Treasurer only, linked to MemberLedgerEntry)
        -> Active
        -> Cleared / Defaulted (or Topped Up)

All monetary calculations use exact `Decimal` arithmetic (`ROUND_HALF_UP`) and
read every constitutional rate, cap, tenure, fee, and threshold from `ConstitutionSetting`.
"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Case, Count, DecimalField, F, Q, Sum, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import User, UserRole
from accounts.permissions import PermissionCode, can_record_money, has_role_permission
from contributions.models import LedgerEntryType, MemberLedgerEntry, PaymentMethod
from contributions.services import (
    add_months,
    get_member_backdated_shares_details,
    split_amount_into_installments,
)
from core.constants import ConstitutionKey
from core.models import NotificationCategory
from core.notifications import notify_user, notify_users
from core.services import (
    get_decimal_setting,
    get_int_setting,
    get_rate_fraction,
    get_text_setting,
)
from loans.models import (
    CollateralVerificationStatus,
    InterestMethod,
    LIVE_LOAN_STATUSES,
    LoanApplication,
    LoanApprovalVote,
    LoanCollateral,
    LoanInstallment,
    LoanInstallmentStatus,
    LoanPenaltyLog,
    LoanRepayment,
    LoanStatus,
    LoanStatusHistory,
    LoanType,
    RepaymentSource,
    VoteDecision,
)
from members.models import Member, MemberStatus

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")

# Valid values for `ConstitutionKey.LONG_TERM_50PCT_INTERPRETATION`
INTERPRETATION_SHARES_PLUS_50_PCT = "SHARES_PLUS_50_PCT"
INTERPRETATION_PCT_OF_SHARES = "PCT_OF_SHARES"


def _q(value: Decimal) -> Decimal:
    return Decimal(value).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _record_status_transition(
    loan: LoanApplication,
    *,
    from_status: str,
    to_status: str,
    changed_by=None,
    note: str = "",
) -> LoanStatusHistory:
    return LoanStatusHistory.objects.create(
        loan=loan,
        from_status=from_status,
        to_status=to_status,
        changed_by=changed_by,
        note=(note or "")[:255],
    )


# =============================================================================
# 1. Eligibility, 50% Rule Setting, Processing Fee & Top-Up Checks
# =============================================================================


def compute_unsecured_long_term_limit(backdated_shares: Decimal) -> tuple[Decimal, str]:
    """
    Compute the Long-Term Unsecured ceiling using `LONG_TERM_50PCT_INTERPRETATION`:
    - `SHARES_PLUS_50_PCT`: `backdated_shares * (1 + cap_pct/100)` (150% of shares)
    - `PCT_OF_SHARES`: `backdated_shares * (cap_pct/100)` (50% of shares)
    """
    shares = _q(backdated_shares)
    mode = get_text_setting(ConstitutionKey.LONG_TERM_50PCT_INTERPRETATION).strip().upper()
    cap_fraction = get_rate_fraction(ConstitutionKey.LONG_TERM_UNSECURED_CAP_PCT)

    if mode == INTERPRETATION_PCT_OF_SHARES:
        return _q(shares * cap_fraction), INTERPRETATION_PCT_OF_SHARES

    return _q(shares * (Decimal("1.00") + cap_fraction)), INTERPRETATION_SHARES_PLUS_50_PCT


def calculate_processing_fee(loan_type: str, approved_amount: Decimal) -> tuple[Decimal, Decimal]:
    """Return `(fee_rate_pct, fee_amount)`. Emergency = 0%; Short/Long-Term = 0.5%."""
    amount = _q(approved_amount)
    if loan_type == LoanType.EMERGENCY:
        return ZERO, ZERO
    rate_pct = get_decimal_setting(ConstitutionKey.LOAN_PROCESSING_FEE_PCT)
    rate_fraction = get_rate_fraction(ConstitutionKey.LOAN_PROCESSING_FEE_PCT)
    return _q(rate_pct), _q(amount * rate_fraction)


def get_loan_type_parameters(loan_type: str) -> dict:
    """Read tenure bounds, interest rate, and method from `ConstitutionSetting`."""
    if loan_type == LoanType.EMERGENCY:
        max_m = get_int_setting(ConstitutionKey.EMERGENCY_LOAN_MAX_MONTHS)
        return {
            "min_months": 1,
            "max_months": max_m,
            "rate_pct": get_decimal_setting(ConstitutionKey.EMERGENCY_LOAN_INTEREST_PCT),
            "annual_rate_pct": ZERO,
            "interest_method": InterestMethod.FLAT,
        }
    if loan_type == LoanType.SHORT_TERM:
        max_m = get_int_setting(ConstitutionKey.SHORT_TERM_LOAN_MAX_MONTHS)
        return {
            "min_months": 1,
            "max_months": max_m,
            "rate_pct": get_decimal_setting(ConstitutionKey.SHORT_TERM_LOAN_INTEREST_PCT),
            "annual_rate_pct": ZERO,
            "interest_method": InterestMethod.FLAT,
        }
    if loan_type in {LoanType.LONG_TERM_UNSECURED, LoanType.LONG_TERM_SECURED}:
        return {
            "min_months": get_int_setting(ConstitutionKey.LONG_TERM_LOAN_MIN_MONTHS),
            "max_months": get_int_setting(ConstitutionKey.LONG_TERM_LOAN_MAX_MONTHS),
            "rate_pct": get_decimal_setting(
                ConstitutionKey.LONG_TERM_LOAN_MONTHLY_INTEREST_PCT
            ),
            "annual_rate_pct": get_decimal_setting(
                ConstitutionKey.LONG_TERM_LOAN_ANNUAL_INTEREST_PCT
            ),
            "interest_method": InterestMethod.REDUCING_BALANCE_EQUAL_PRINCIPAL,
        }
    raise ValidationError(f"Unknown loan_type '{loan_type}'.")


def evaluate_loan_eligibility(
    *,
    member: Member,
    loan_type: str,
    requested_amount: Decimal,
    tenure_months: int,
    as_of_date: date | None = None,
    previous_loan: LoanApplication | None = None,
) -> dict:
    """Validate a proposed loan against 3-month backdated shares, 50% rule, tenure, and top-up rules."""
    ref_date = as_of_date or timezone.localdate()
    amount = _q(requested_amount)
    errors: dict[str, list[str]] = {}

    if member.status != MemberStatus.ACTIVE:
        errors.setdefault("member", []).append(
            f"Only Active members can apply for loans (current status: {member.get_status_display()})."
        )

    if amount <= ZERO:
        errors.setdefault("requested_amount", []).append("Loan amount must be greater than zero.")

    share_details = get_member_backdated_shares_details(member, as_of_date=ref_date)
    backdated_shares = share_details["backdated_shares"]
    if backdated_shares <= ZERO:
        errors.setdefault("requested_amount", []).append(
            f"Member has Ksh 0.00 in shares backdated {share_details['backdate_months']} months "
            f"(cutoff {share_details['cutoff_date']}). Shares held for at least "
            f"{share_details['backdate_months']} months are required to borrow."
        )

    params = get_loan_type_parameters(loan_type)
    min_m, max_m = params["min_months"], params["max_months"]
    if tenure_months < min_m or tenure_months > max_m:
        errors.setdefault("tenure_months", []).append(
            f"{LoanType(loan_type).label} tenure must be between {min_m} and {max_m} month(s)."
        )

    unsecured_limit, interpretation_mode = compute_unsecured_long_term_limit(backdated_shares)

    if loan_type in {LoanType.EMERGENCY, LoanType.SHORT_TERM}:
        if backdated_shares > ZERO and amount > backdated_shares:
            errors.setdefault("requested_amount", []).append(
                f"{LoanType(loan_type).label} cannot exceed 3-month backdated shares "
                f"(Ksh {backdated_shares:,.2f})."
            )
    elif loan_type == LoanType.LONG_TERM_UNSECURED:
        if backdated_shares > ZERO and amount > unsecured_limit:
            errors.setdefault("requested_amount", []).append(
                f"Amount (Ksh {amount:,.2f}) exceeds the Long-Term Unsecured ceiling "
                f"(Ksh {unsecured_limit:,.2f} under rule '{interpretation_mode}'). "
                f"Apply for a Long-Term Secured loan with collateral (logbook or title deed + lawyer's oath)."
            )

    fee_rate_pct, fee_amount = calculate_processing_fee(loan_type, amount)

    prior_paid_months = 0
    offset_amount = ZERO
    if previous_loan is not None:
        if previous_loan.member_id != member.pk:
            errors.setdefault("previous_loan", []).append(
                "Top-up can only offset an active loan belonging to the same member."
            )
        if previous_loan.status != LoanStatus.ACTIVE:
            errors.setdefault("previous_loan", []).append(
                "Only an ACTIVE loan can be topped up."
            )
        min_repaid_pct = get_decimal_setting(ConstitutionKey.TOP_UP_MIN_REPAID_PCT)
        repaid_pct = previous_loan.principal_repaid_percentage
        if repaid_pct < min_repaid_pct:
            errors.setdefault("previous_loan", []).append(
                f"Top-up is allowed only after at least {min_repaid_pct:.2f}% of the existing loan "
                f"principal is repaid (currently {repaid_pct:.2f}% repaid)."
            )

        prior_paid_months = previous_loan.prior_paid_months + previous_loan.paid_installments_count
        max_total_months = get_int_setting(ConstitutionKey.TOP_UP_MAX_TOTAL_MONTHS)
        if prior_paid_months + tenure_months > max_total_months:
            remaining_allowed = max(0, max_total_months - prior_paid_months)
            errors.setdefault("tenure_months", []).append(
                f"Combined top-up period ({prior_paid_months} paid + {tenure_months} new = "
                f"{prior_paid_months + tenure_months} months) exceeds the constitutional maximum of "
                f"{max_total_months} months. Maximum permitted tenure is {remaining_allowed} month(s)."
            )

        offset_amount = previous_loan.total_outstanding
        if amount <= (offset_amount + fee_amount):
            errors.setdefault("requested_amount", []).append(
                f"Top-up amount (Ksh {amount:,.2f}) must exceed the existing loan payoff "
                f"(Ksh {offset_amount:,.2f}) plus processing fee (Ksh {fee_amount:,.2f})."
            )

    if errors:
        raise ValidationError(errors)

    net_disbursed = _q(amount - fee_amount - offset_amount)
    return {
        "as_of_date": ref_date,
        "backdated_shares": backdated_shares,
        "backdate_cutoff_date": share_details["cutoff_date"],
        "unsecured_limit": unsecured_limit,
        "interpretation_mode": interpretation_mode,
        "interest_rate_pct": params["rate_pct"],
        "annual_interest_rate_pct": params["annual_rate_pct"],
        "interest_method": params["interest_method"],
        "processing_fee_rate_pct": fee_rate_pct,
        "processing_fee_amount": fee_amount,
        "prior_paid_months": prior_paid_months,
        "offset_amount": offset_amount,
        "net_disbursed_amount": net_disbursed,
    }


# =============================================================================
# 2. Repayment Schedule Generator
# =============================================================================


@dataclass(frozen=True)
class ScheduleRow:
    installment_number: int
    due_date: date
    opening_balance: Decimal
    principal_due: Decimal
    interest_due: Decimal
    closing_balance: Decimal

    @property
    def total_due(self) -> Decimal:
        return _q(self.principal_due + self.interest_due)


def generate_repayment_schedule(
    *,
    principal: Decimal,
    loan_type: str,
    tenure_months: int,
    disbursement_date: date,
    interest_rate_pct: Decimal | None = None,
    interest_method: str | None = None,
) -> list[ScheduleRow]:
    """Pure `Decimal` repayment schedule generator for Flat and Reducing Balance loans."""
    principal = _q(principal)
    if principal <= ZERO:
        raise ValidationError("Principal must be positive.")
    if tenure_months <= 0:
        raise ValidationError("Tenure must be at least 1 month.")

    params = get_loan_type_parameters(loan_type)
    rate_pct = _q(interest_rate_pct if interest_rate_pct is not None else params["rate_pct"])
    method = interest_method or params["interest_method"]
    rate = rate_pct / Decimal("100")

    rows: list[ScheduleRow] = []

    if method == InterestMethod.FLAT:
        total_interest = _q(principal * rate)
        principal_parts = split_amount_into_installments(principal, tenure_months)
        interest_parts = split_amount_into_installments(total_interest, tenure_months)

        balance = principal
        for idx in range(1, tenure_months + 1):
            p_due = principal_parts[idx - 1]
            i_due = interest_parts[idx - 1]
            closing = _q(balance - p_due)
            rows.append(
                ScheduleRow(
                    installment_number=idx,
                    due_date=add_months(disbursement_date, idx),
                    opening_balance=balance,
                    principal_due=p_due,
                    interest_due=i_due,
                    closing_balance=closing,
                )
            )
            balance = closing
        return rows

    if method == InterestMethod.REDUCING_BALANCE_EQUAL_PRINCIPAL:
        principal_parts = split_amount_into_installments(principal, tenure_months)
        balance = principal
        for idx in range(1, tenure_months + 1):
            p_due = principal_parts[idx - 1]
            i_due = _q(balance * rate)
            closing = _q(balance - p_due)
            rows.append(
                ScheduleRow(
                    installment_number=idx,
                    due_date=add_months(disbursement_date, idx),
                    opening_balance=balance,
                    principal_due=p_due,
                    interest_due=i_due,
                    closing_balance=closing,
                )
            )
            balance = closing
        return rows

    if method == InterestMethod.REDUCING_BALANCE_EMI:
        if rate == ZERO:
            principal_parts = split_amount_into_installments(principal, tenure_months)
            balance = principal
            for idx in range(1, tenure_months + 1):
                p_due = principal_parts[idx - 1]
                closing = _q(balance - p_due)
                rows.append(
                    ScheduleRow(
                        installment_number=idx,
                        due_date=add_months(disbursement_date, idx),
                        opening_balance=balance,
                        principal_due=p_due,
                        interest_due=ZERO,
                        closing_balance=closing,
                    )
                )
                balance = closing
            return rows

        factor = (Decimal("1") + rate) ** tenure_months
        emi = _q((principal * rate * factor) / (factor - Decimal("1")))
        balance = principal
        for idx in range(1, tenure_months + 1):
            i_due = _q(balance * rate)
            if idx == tenure_months:
                p_due = balance
            else:
                p_due = _q(emi - i_due)
                if p_due > balance:
                    p_due = balance
            closing = _q(balance - p_due)
            rows.append(
                ScheduleRow(
                    installment_number=idx,
                    due_date=add_months(disbursement_date, idx),
                    opening_balance=balance,
                    principal_due=p_due,
                    interest_due=i_due,
                    closing_balance=closing,
                )
            )
            balance = closing
        return rows

    raise ValidationError(f"Unsupported interest method: '{method}'.")


# =============================================================================
# 3. Approval Workflow: Draft -> Submitted -> Voting -> Approved / Rejected
# =============================================================================


def _generate_next_sequence(model_cls, field_name: str, prefix: str) -> str:
    codes = model_cls.objects.select_for_update().filter(
        **{f"{field_name}__startswith": prefix}
    ).values_list(field_name, flat=True)
    max_seq = 0
    for code in codes:
        match = re.search(r"(\d+)$", code or "")
        if match:
            max_seq = max(max_seq, int(match.group(1)))
    return f"{prefix}{max_seq + 1:04d}"


def get_required_voters(loan: LoanApplication):
    """
    Return all Active Members required to approve `loan`:
    - Unsecured Long-Term loans (`excludes_borrower_from_voting=True`):
      ALL active members EXCLUDING the borrower (approved in borrower's absence).
    - All other loan types (Emergency, Short-Term, Secured Long-Term):
      ALL active members.
    """
    qs = Member.objects.filter(status=MemberStatus.ACTIVE).select_related("user")
    if loan.excludes_borrower_from_voting:
        qs = qs.exclude(pk=loan.member_id)
    return qs


def get_approval_progress(loan: LoanApplication) -> dict:
    """Return unanimous vote progress counts and pending voters."""
    required = list(get_required_voters(loan))
    required_ids = {m.pk for m in required}
    votes = list(loan.approval_votes.select_related("voter").all())
    approved_ids = {
        v.voter_id
        for v in votes
        if v.decision == VoteDecision.APPROVED and v.voter_id in required_ids
    }
    rejected_votes = [v for v in votes if v.decision == VoteDecision.REJECTED]
    return {
        "required_count": len(required_ids),
        "approved_count": len(approved_ids),
        "rejected_count": len(rejected_votes),
        "excludes_borrower": loan.excludes_borrower_from_voting,
        "is_unanimously_approved": (
            len(required_ids) > 0
            and len(approved_ids) == len(required_ids)
            and not rejected_votes
        ),
        "pending_voters": [m for m in required if m.pk not in approved_ids],
    }


def notify_members_of_new_vote(loan: LoanApplication) -> int:
    """
    Send in-app + email notifications to all eligible voting members when a
    loan enters VOTING status (excludes borrower for unsecured loans).
    """
    eligible_voters = list(get_required_voters(loan))
    recipients = [m.user for m in eligible_voters if m.user_id is not None]
    exclusion_note = (
        " (Unsecured loan — borrower excluded from voting.)"
        if loan.excludes_borrower_from_voting
        else ""
    )
    created = notify_users(
        recipients=recipients,
        category=NotificationCategory.LOAN_VOTE,
        title=f"New Loan Vote: {loan.loan_number} ({loan.member.full_name})",
        message=(
            f"{loan.member.full_name} ({loan.member.member_number}) has submitted a "
            f"{loan.get_loan_type_display()} application for Ksh {loan.approved_amount:,.2f} "
            f"over {loan.tenure_months} month(s). Unanimous member approval is required."
            f"{exclusion_note} Please review and cast your Approve/Reject vote."
        ),
        link_url=loan.get_absolute_url(),
    )
    return len(created)


@transaction.atomic
def create_loan_application(
    *,
    member: Member,
    loan_type: str,
    requested_amount: Decimal,
    tenure_months: int,
    purpose: str,
    created_by,
    application_date: date | None = None,
    previous_loan: LoanApplication | None = None,
    interest_method: str | None = None,
    application_form_document=None,
    save_as_draft: bool = False,
) -> LoanApplication:
    """
    Validate eligibility and create a `LoanApplication`.

    - `save_as_draft=True`: Saves in `DRAFT` status without opening voting or sending notifications.
    - `save_as_draft=False` (default): Records `DRAFT -> SUBMITTED -> VOTING` and notifies all eligible voters.
    """
    app_date = application_date or timezone.localdate()
    info = evaluate_loan_eligibility(
        member=member,
        loan_type=loan_type,
        requested_amount=requested_amount,
        tenure_months=tenure_months,
        as_of_date=app_date,
        previous_loan=previous_loan,
    )

    chosen_method = interest_method or info["interest_method"]
    loan_number = _generate_next_sequence(
        LoanApplication, "loan_number", f"G10-LN-{app_date.year}-"
    )
    loan = LoanApplication.objects.create(
        loan_number=loan_number,
        member=member,
        loan_type=loan_type,
        is_top_up=previous_loan is not None,
        previous_loan=previous_loan,
        prior_paid_months=info["prior_paid_months"],
        application_date=app_date,
        backdated_shares_snapshot=info["backdated_shares"],
        unsecured_limit_snapshot=info["unsecured_limit"],
        interpretation_snapshot=info["interpretation_mode"],
        requested_amount=_q(requested_amount),
        approved_amount=_q(requested_amount),
        tenure_months=tenure_months,
        interest_rate_pct=info["interest_rate_pct"],
        annual_interest_rate_pct=info["annual_interest_rate_pct"],
        interest_method=chosen_method,
        processing_fee_rate_pct=info["processing_fee_rate_pct"],
        processing_fee_amount=info["processing_fee_amount"],
        offset_amount=info["offset_amount"],
        net_disbursed_amount=info["net_disbursed_amount"],
        purpose=(purpose or "").strip(),
        application_form_document=application_form_document,
        status=LoanStatus.DRAFT,
        created_by=created_by,
    )
    _record_status_transition(
        loan,
        from_status="",
        to_status=LoanStatus.DRAFT,
        changed_by=created_by,
        note="Loan application drafted.",
    )

    if not save_as_draft:
        submit_loan_application(loan=loan, submitted_by=created_by, open_voting=True)

    return loan


@transaction.atomic
def submit_loan_application(
    *,
    loan: LoanApplication,
    submitted_by,
    open_voting: bool = True,
) -> LoanApplication:
    """
    Submit a `DRAFT` loan (`DRAFT -> SUBMITTED`) and optionally open voting
    immediately (`SUBMITTED -> VOTING`), notifying all eligible voters.
    """
    locked = LoanApplication.objects.select_for_update().get(pk=loan.pk)
    if locked.status != LoanStatus.DRAFT:
        raise ValidationError("Only DRAFT loan applications can be submitted.")

    # Re-verify constitutional eligibility at submission time
    evaluate_loan_eligibility(
        member=locked.member,
        loan_type=locked.loan_type,
        requested_amount=locked.requested_amount,
        tenure_months=locked.tenure_months,
        as_of_date=locked.application_date,
        previous_loan=locked.previous_loan,
    )

    now = timezone.now()
    locked.status = LoanStatus.SUBMITTED
    locked.submitted_at = now
    locked.save(update_fields=["status", "submitted_at", "updated_at"])
    _record_status_transition(
        locked,
        from_status=LoanStatus.DRAFT,
        to_status=LoanStatus.SUBMITTED,
        changed_by=submitted_by,
        note="Loan application submitted.",
    )

    if open_voting:
        open_loan_voting(loan=locked, opened_by=submitted_by)

    loan.refresh_from_db()
    return loan


@transaction.atomic
def open_loan_voting(*, loan: LoanApplication, opened_by=None) -> LoanApplication:
    """Move a `SUBMITTED` loan into `VOTING` status and notify all eligible voters."""
    locked = LoanApplication.objects.select_for_update().get(pk=loan.pk)
    if locked.status != LoanStatus.SUBMITTED:
        raise ValidationError("Only SUBMITTED loans can open for member voting.")

    locked.status = LoanStatus.VOTING
    locked.voting_opened_at = timezone.now()
    locked.save(update_fields=["status", "voting_opened_at", "updated_at"])
    _record_status_transition(
        locked,
        from_status=LoanStatus.SUBMITTED,
        to_status=LoanStatus.VOTING,
        changed_by=opened_by,
        note="Voting opened for eligible members.",
    )

    notify_members_of_new_vote(locked)
    loan.refresh_from_db()
    return loan


def _promote_to_approved_if_ready(loan: LoanApplication, actor=None) -> bool:
    """
    Move `VOTING -> APPROVED` once unanimous member votes are cast (and for
    Secured Long-Term loans, complete verified collateral + lawyer's oath exists).
    """
    if loan.status != LoanStatus.VOTING:
        return False

    progress = get_approval_progress(loan)
    if not progress["is_unanimously_approved"]:
        return False

    if loan.requires_collateral:
        has_verified = any(c.is_complete_and_verified for c in loan.collaterals.all())
        if not has_verified:
            return False

    loan.status = LoanStatus.APPROVED
    loan.approved_at = timezone.now()
    loan.save(update_fields=["status", "approved_at", "updated_at"])
    _record_status_transition(
        loan,
        from_status=LoanStatus.VOTING,
        to_status=LoanStatus.APPROVED,
        changed_by=actor,
        note=f"Unanimously approved ({progress['approved_count']}/{progress['required_count']} votes).",
    )

    # Notify borrower & Treasurers that loan is approved and ready for disbursement
    if loan.member.user_id:
        notify_user(
            recipient=loan.member.user,
            category=NotificationCategory.LOAN_STATUS,
            title=f"Loan Approved: {loan.loan_number}",
            message=(
                f"Your {loan.get_loan_type_display()} application for Ksh {loan.approved_amount:,.2f} "
                f"has received unanimous member approval and is now queued for Treasurer disbursement."
            ),
            link_url=loan.get_absolute_url(),
        )
    treasurers = User.objects.filter(role=UserRole.TREASURER, is_active=True)
    notify_users(
        recipients=treasurers,
        category=NotificationCategory.LOAN_STATUS,
        title=f"Loan Ready for Disbursement: {loan.loan_number}",
        message=(
            f"{loan.loan_number} for {loan.member.full_name} (Ksh {loan.approved_amount:,.2f}) "
            f"is unanimously APPROVED and ready for disbursement."
        ),
        link_url=loan.get_absolute_url(),
    )
    return True


@transaction.atomic
def cast_loan_approval_vote(
    *,
    loan: LoanApplication,
    voter: Member,
    decision: str,
    comment: str = "",
    actor=None,
) -> LoanApprovalVote:
    """
    Record an active member's timestamped Approve/Reject vote with comment.

    - Loan must be in `VOTING` status.
    - For unsecured loans (`LONG_TERM_UNSECURED`), the borrower is strictly excluded from voting.
    - Rejecting a loan requires a comment and moves the loan `VOTING -> REJECTED`.
    - Reaching 100% unanimous approval moves `VOTING -> APPROVED` (with verified collateral for secured loans).
    """
    locked = LoanApplication.objects.select_for_update().get(pk=loan.pk)
    if locked.status != LoanStatus.VOTING:
        raise ValidationError("Votes can only be cast while the loan is in VOTING status.")
    if voter.status != MemberStatus.ACTIVE:
        raise ValidationError("Only active members may vote on loan applications.")
    if locked.excludes_borrower_from_voting and voter.pk == locked.member_id:
        raise PermissionDenied(
            "For unsecured loans, the borrower is excluded from voting (approved in borrower's absence)."
        )

    cleaned_comment = (comment or "").strip()
    if decision == VoteDecision.REJECTED and not cleaned_comment:
        raise ValidationError(
            {"comment": "Please provide a reason/comment when rejecting a loan application."}
        )

    vote, _ = LoanApprovalVote.objects.update_or_create(
        loan=locked,
        voter=voter,
        defaults={"decision": decision, "comment": cleaned_comment},
    )

    actor_user = actor or voter.user
    if decision == VoteDecision.REJECTED:
        locked.status = LoanStatus.REJECTED
        locked.rejected_at = timezone.now()
        locked.save(update_fields=["status", "rejected_at", "updated_at"])
        _record_status_transition(
            locked,
            from_status=LoanStatus.VOTING,
            to_status=LoanStatus.REJECTED,
            changed_by=actor_user,
            note=f"Rejected by {voter.full_name}: {cleaned_comment}",
        )
        if locked.member.user_id:
            notify_user(
                recipient=locked.member.user,
                category=NotificationCategory.LOAN_STATUS,
                title=f"Loan Application Rejected: {locked.loan_number}",
                message=(
                    f"Your loan application {locked.loan_number} was rejected during member voting. "
                    f"Comment: {cleaned_comment}"
                ),
                link_url=locked.get_absolute_url(),
            )
    else:
        _promote_to_approved_if_ready(locked, actor=actor_user)

    loan.refresh_from_db()
    return vote


@transaction.atomic
def verify_collateral(
    *,
    collateral: LoanCollateral,
    verified_by,
    status: str,
    notes: str = "",
) -> LoanCollateral:
    """Verify or reject collateral + lawyer's oath; promotes unanimous VOTING loan to APPROVED."""
    if not has_role_permission(verified_by, PermissionCode.MANAGE_LOANS):
        raise PermissionDenied("You do not have permission to verify loan collateral.")
    if status == CollateralVerificationStatus.VERIFIED and (
        not collateral.collateral_document or not collateral.lawyers_oath_document
    ):
        raise ValidationError(
            "Both the collateral document (logbook/title deed) and lawyer's written oath are required."
        )

    collateral.verification_status = status
    collateral.verified_by = verified_by
    collateral.verified_at = timezone.now()
    collateral.verification_notes = (notes or "").strip()
    collateral.save()

    loan = LoanApplication.objects.select_for_update().get(pk=collateral.loan_id)
    if status == CollateralVerificationStatus.VERIFIED:
        _promote_to_approved_if_ready(loan, actor=verified_by)

    return collateral


# =============================================================================
# 4. Treasurer Disbursement (Linked to Ledger), Activation & Default Transition
# =============================================================================


@transaction.atomic
def activate_loan(*, loan: LoanApplication, activated_by=None) -> LoanApplication:
    """Transition a `DISBURSED` loan into `ACTIVE` repayment status."""
    locked = LoanApplication.objects.select_for_update().get(pk=loan.pk)
    if locked.status != LoanStatus.DISBURSED:
        raise ValidationError("Only DISBURSED loans can be activated.")

    locked.status = LoanStatus.ACTIVE
    locked.activated_at = timezone.now()
    locked.save(update_fields=["status", "activated_at", "updated_at"])
    _record_status_transition(
        locked,
        from_status=LoanStatus.DISBURSED,
        to_status=LoanStatus.ACTIVE,
        changed_by=activated_by,
        note="Loan activated for scheduled repayments.",
    )
    loan.refresh_from_db()
    return loan


@transaction.atomic
def disburse_loan(
    *,
    loan: LoanApplication,
    disbursed_by,
    disbursement_date: date | None = None,
    payment_method: str = PaymentMethod.EFT,
    payment_reference: str = "",
    activate_immediately: bool = True,
) -> LoanApplication:
    """
    Disburse an `APPROVED` loan, link disbursement & processing fee directly to
    `contributions.MemberLedgerEntry`, generate the repayment schedule, offset any
    previous Top-Up loan, and transition `APPROVED -> DISBURSED` (and `-> ACTIVE`
    when `activate_immediately=True`).

    STRICT RBAC: Only the Treasurer (`can_record_money`) may disburse loan funds.
    """
    if not can_record_money(disbursed_by):
        raise PermissionDenied("Only the Treasurer is permitted to disburse loan funds.")

    locked = LoanApplication.objects.select_for_update().get(pk=loan.pk)
    if locked.status != LoanStatus.APPROVED:
        raise ValidationError("Only unanimously APPROVED loans may be disbursed.")

    if locked.requires_collateral:
        has_verified = any(c.is_complete_and_verified for c in locked.collaterals.all())
        if not has_verified:
            raise ValidationError(
                "Secured Long-Term loans require verified collateral (vehicle logbook or "
                "land title deed) AND a lawyer's written oath before disbursement."
            )

    disb_date = disbursement_date or timezone.localdate()

    # Recompute exact payoff offset on Top-Up loans right at disbursement time
    offset_amount = ZERO
    if locked.is_top_up and locked.previous_loan_id is not None:
        prev = LoanApplication.objects.select_for_update().get(pk=locked.previous_loan_id)
        if prev.status != LoanStatus.ACTIVE:
            raise ValidationError("The previous loan being topped up is no longer active.")
        offset_amount = prev.total_outstanding
        if locked.approved_amount <= (offset_amount + locked.processing_fee_amount):
            raise ValidationError(
                f"Approved top-up amount (Ksh {locked.approved_amount:,.2f}) is insufficient to cover "
                f"previous loan balance (Ksh {offset_amount:,.2f}) plus processing fee "
                f"(Ksh {locked.processing_fee_amount:,.2f})."
            )
        if offset_amount > ZERO:
            record_loan_repayment(
                loan=prev,
                amount=offset_amount,
                recorded_by=disbursed_by,
                payment_date=disb_date,
                payment_method=PaymentMethod.EFT,
                payment_reference=f"OFFSET-BY-{locked.loan_number}",
                source=RepaymentSource.TOP_UP_OFFSET,
                notes=f"Settled via Top-Up Loan {locked.loan_number}",
            )
        prev.refresh_from_db()
        prev_from = prev.status
        prev.status = LoanStatus.TOPPED_UP
        prev.closed_date = disb_date
        prev.save(update_fields=["status", "closed_date", "updated_at"])
        _record_status_transition(
            prev,
            from_status=prev_from,
            to_status=LoanStatus.TOPPED_UP,
            changed_by=disbursed_by,
            note=f"Offset by Top-Up loan {locked.loan_number} (Ksh {offset_amount:,.2f}).",
        )

    net_disbursed = _q(locked.approved_amount - locked.processing_fee_amount - offset_amount)

    # Link Treasurer disbursement & processing fee to the immutable MemberLedgerEntry
    disb_ledger = MemberLedgerEntry.objects.create(
        member=locked.member,
        entry_type=LedgerEntryType.LOAN_DISBURSEMENT,
        amount=net_disbursed,
        transaction_date=disb_date,
        recorded_by=disbursed_by,
        reference_code=locked.loan_number,
        description=(
            f"Loan Disbursement — {locked.loan_number} ({locked.get_loan_type_display()})"
            + (f" [Ref: {payment_reference.strip()}]" if (payment_reference or "").strip() else "")
        ),
    )

    fee_ledger = None
    if locked.processing_fee_amount > ZERO:
        fee_ledger = MemberLedgerEntry.objects.create(
            member=locked.member,
            entry_type=LedgerEntryType.LOAN_PROCESSING_FEE,
            amount=locked.processing_fee_amount,
            transaction_date=disb_date,
            recorded_by=disbursed_by,
            reference_code=locked.loan_number,
            description=(
                f"Loan Processing Fee ({locked.processing_fee_rate_pct:.2f}%) — {locked.loan_number}"
            ),
        )

    # Generate repayment schedule
    schedule = generate_repayment_schedule(
        principal=locked.approved_amount,
        loan_type=locked.loan_type,
        tenure_months=locked.tenure_months,
        disbursement_date=disb_date,
        interest_rate_pct=locked.interest_rate_pct,
        interest_method=locked.interest_method,
    )
    LoanInstallment.objects.bulk_create(
        [
            LoanInstallment(
                loan=locked,
                installment_number=row.installment_number,
                due_date=row.due_date,
                opening_balance=row.opening_balance,
                principal_due=row.principal_due,
                interest_due=row.interest_due,
                closing_balance=row.closing_balance,
                status=LoanInstallmentStatus.PENDING,
            )
            for row in schedule
        ]
    )

    # Transition APPROVED -> DISBURSED
    locked.offset_amount = offset_amount
    locked.net_disbursed_amount = net_disbursed
    locked.disbursed_date = disb_date
    locked.disbursed_by = disbursed_by
    locked.disbursement_method = payment_method
    locked.disbursement_reference = (payment_reference or "").strip()
    locked.disbursement_ledger_entry = disb_ledger
    locked.processing_fee_ledger_entry = fee_ledger
    locked.status = LoanStatus.DISBURSED
    locked.save()
    _record_status_transition(
        locked,
        from_status=LoanStatus.APPROVED,
        to_status=LoanStatus.DISBURSED,
        changed_by=disbursed_by,
        note=(
            f"Disbursed Ksh {net_disbursed:,.2f} (Fee: Ksh {locked.processing_fee_amount:,.2f}, "
            f"Offset: Ksh {offset_amount:,.2f}). Ledger entry #{disb_ledger.pk}."
        ),
    )

    if activate_immediately:
        activate_loan(loan=locked, activated_by=disbursed_by)

    if locked.member.user_id:
        notify_user(
            recipient=locked.member.user,
            category=NotificationCategory.LOAN_STATUS,
            title=f"Loan Disbursed: {locked.loan_number}",
            message=(
                f"Your loan {locked.loan_number} has been disbursed by the Treasurer. "
                f"Net cash paid: Ksh {net_disbursed:,.2f} (Approved: Ksh {locked.approved_amount:,.2f}, "
                f"Fee: Ksh {locked.processing_fee_amount:,.2f}, Offset: Ksh {offset_amount:,.2f})."
            ),
            link_url=locked.get_absolute_url(),
        )

    loan.refresh_from_db()
    return loan


@transaction.atomic
def mark_loan_defaulted(
    *,
    loan: LoanApplication,
    marked_by=None,
    reason: str = "",
) -> LoanApplication:
    """Transition an `ACTIVE` loan to `DEFAULTED` (e.g., arrears > 6 months)."""
    locked = LoanApplication.objects.select_for_update().get(pk=loan.pk)
    if locked.status != LoanStatus.ACTIVE:
        raise ValidationError("Only ACTIVE loans can be marked DEFAULTED.")

    locked.status = LoanStatus.DEFAULTED
    locked.defaulted_at = timezone.now()
    locked.save(update_fields=["status", "defaulted_at", "updated_at"])
    _record_status_transition(
        locked,
        from_status=LoanStatus.ACTIVE,
        to_status=LoanStatus.DEFAULTED,
        changed_by=marked_by,
        note=reason or "Loan marked defaulted due to prolonged arrears.",
    )

    if locked.member.user_id:
        notify_user(
            recipient=locked.member.user,
            category=NotificationCategory.LOAN_STATUS,
            title=f"Loan Default Notice: {locked.loan_number}",
            message=(
                f"Loan {locked.loan_number} has been marked DEFAULTED. "
                f"{reason or 'Outstanding arrears exceed constitutional threshold.'}"
            ),
            link_url=locked.get_absolute_url(),
        )
    loan.refresh_from_db()
    return loan


# =============================================================================
# 5. 5% Compounded Monthly Late Installment Penalty & Auto-Default Check
# =============================================================================


def _count_overdue_months(due_date: date, as_of_date: date) -> int:
    if as_of_date <= due_date:
        return 0
    months = 1
    while add_months(due_date, months) < as_of_date:
        months += 1
    return months


@transaction.atomic
def assess_late_loan_penalties(
    as_of_date: date | None = None,
    loan: LoanApplication | None = None,
    recorded_by=None,
) -> dict[str, Decimal | int]:
    """
    Apply the constitutional 5% compounded monthly late installment penalty and
    automatically transition ACTIVE loans exceeding `LOAN_ARREARS_AGM_DEDUCTION_MONTHS`
    (default > 6 months) to `DEFAULTED`.

    Skipped entirely during Data Migration Mode, and never applies automatic penalties
    to historical installments with `due_date <= migration_go_live_date`.
    """
    from core.migration_guard import get_migration_go_live_date, is_migration_mode_active

    if is_migration_mode_active():
        return {
            "penalties_created": 0,
            "total_penalty_amount": ZERO,
            "loans_marked_defaulted": 0,
            "skipped_migration_mode": True,
        }

    today = as_of_date or timezone.localdate()
    go_live_date = get_migration_go_live_date()
    rate_pct = _q(get_decimal_setting(ConstitutionKey.LOAN_LATE_PENALTY_MONTHLY_PCT))
    rate_fraction = get_rate_fraction(ConstitutionKey.LOAN_LATE_PENALTY_MONTHLY_PCT)
    default_threshold_months = get_int_setting(
        ConstitutionKey.LOAN_ARREARS_AGM_DEDUCTION_MONTHS
    )

    qs = (
        LoanInstallment.objects.select_for_update()
        .select_related("loan")
        .filter(
            loan__status__in=[LoanStatus.ACTIVE, LoanStatus.DEFAULTED],
            due_date__lt=today,
        )
        .exclude(status=LoanInstallmentStatus.PAID)
        .order_by("loan_id", "installment_number")
    )
    if go_live_date is not None:
        qs = qs.filter(due_date__gt=go_live_date)
    if loan is not None:
        qs = qs.filter(loan=loan)

    penalties_created = 0
    total_penalty_amount = ZERO
    loans_exceeding_default: set[int] = set()

    for inst in qs:
        if inst.balance_remaining <= ZERO:
            inst.status = LoanInstallmentStatus.PAID
            inst.save(update_fields=["status"])
            continue

        elapsed_months = _count_overdue_months(inst.due_date, today)
        existing_indices = set(
            inst.penalty_logs.values_list("penalty_month_index", flat=True)
        )

        for month_idx in range(1, elapsed_months + 1):
            if month_idx in existing_indices:
                continue
            compounding_base = inst.balance_remaining
            if compounding_base <= ZERO:
                break
            penalty = _q(compounding_base * rate_fraction)
            inst.penalty_accrued = _q(inst.penalty_accrued + penalty)
            resulting_balance = inst.balance_remaining

            LoanPenaltyLog.objects.create(
                loan=inst.loan,
                installment=inst,
                penalty_month_index=month_idx,
                assessment_date=today,
                compounding_base=compounding_base,
                rate_pct=rate_pct,
                penalty_amount=penalty,
                resulting_overdue_balance=resulting_balance,
                recorded_by=recorded_by,
            )
            penalties_created += 1
            total_penalty_amount = _q(total_penalty_amount + penalty)

        inst.months_overdue = elapsed_months
        inst.status = LoanInstallmentStatus.OVERDUE
        inst.save(update_fields=["penalty_accrued", "months_overdue", "status"])

        if (
            elapsed_months > default_threshold_months
            and inst.loan.status == LoanStatus.ACTIVE
        ):
            loans_exceeding_default.add(inst.loan_id)

    loans_marked_defaulted = 0
    for loan_id in loans_exceeding_default:
        target = LoanApplication.objects.get(pk=loan_id)
        if target.status == LoanStatus.ACTIVE:
            mark_loan_defaulted(
                loan=target,
                marked_by=recorded_by,
                reason=(
                    f"Installment overdue > {default_threshold_months} months "
                    f"(subject to AGM share deduction)."
                ),
            )
            loans_marked_defaulted += 1

    return {
        "penalties_created": penalties_created,
        "total_penalty_amount": total_penalty_amount,
        "loans_marked_defaulted": loans_marked_defaulted,
    }


# =============================================================================
# 6. Loan Repayment Recording (Treasurer Only, Waterfall Allocation + Ledger Link)
# =============================================================================


@transaction.atomic
def record_loan_repayment(
    *,
    loan: LoanApplication,
    amount: Decimal,
    recorded_by,
    payment_date: date | None = None,
    payment_method: str = PaymentMethod.BANK_DEPOSIT,
    payment_reference: str = "",
    source: str = RepaymentSource.DIRECT_PAYMENT,
    notes: str = "",
    allow_automated_mpesa: bool = False,
    custom_receipt_number: str = "",
    is_backdated: bool = False,
    backdate_reason: str = "",
) -> LoanRepayment:
    """
    Record a loan repayment using waterfall allocation (**Penalties -> Interest -> Principal**),
    linked directly to `contributions.MemberLedgerEntry`, and moving `ACTIVE`/`DEFAULTED` ->
    `CLEARED` once fully repaid.
    """
    from core.audit import record_audit_event
    from core.constants import RecordSource
    from core.migration_guard import assert_date_not_locked_by_finalized_migration
    from core.models import AuditCategory

    if not allow_automated_mpesa and not can_record_money(recorded_by):
        raise PermissionDenied("Only the Treasurer is permitted to record loan repayments.")

    tx_date = payment_date or timezone.localdate()
    assert_date_not_locked_by_finalized_migration(tx_date)

    cleaned_backdate_reason = (backdate_reason or "").strip()
    if is_backdated and len(cleaned_backdate_reason) < 5:
        raise ValidationError(
            {"backdate_reason": "Provide a clear reason for this backdated entry (at least 5 characters)."}
        )
    cleaned_custom_receipt = (custom_receipt_number or "").strip().upper()
    if cleaned_custom_receipt and LoanRepayment.objects.filter(receipt_number=cleaned_custom_receipt).exists():
        raise ValidationError(
            {"original_receipt_number": f"Loan repayment receipt '{cleaned_custom_receipt}' already exists."}
        )
    source_tag = RecordSource.BACKDATED if is_backdated else RecordSource.LIVE
    amount = _q(amount)
    if amount <= ZERO:
        raise ValidationError({"amount": "Repayment amount must be greater than zero."})

    locked_loan = LoanApplication.objects.select_for_update().get(pk=loan.pk)
    if locked_loan.status not in {LoanStatus.ACTIVE, LoanStatus.DEFAULTED}:
        raise ValidationError("Repayments can only be recorded on ACTIVE or DEFAULTED loans.")

    total_due_now = locked_loan.total_outstanding
    if amount > total_due_now:
        raise ValidationError(
            {
                "amount": (
                    f"Repayment (Ksh {amount:,.2f}) exceeds total outstanding loan balance "
                    f"(Ksh {total_due_now:,.2f})."
                )
            }
        )

    remaining = amount
    total_penalty_paid = ZERO
    total_interest_paid = ZERO
    total_principal_paid = ZERO

    installments = list(
        locked_loan.installments.select_for_update()
        .exclude(status=LoanInstallmentStatus.PAID)
        .order_by("installment_number")
    )

    for inst in installments:
        if remaining <= ZERO:
            break

        if inst.unpaid_penalty > ZERO and remaining > ZERO:
            pay_pen = min(remaining, inst.unpaid_penalty)
            inst.penalty_paid = _q(inst.penalty_paid + pay_pen)
            total_penalty_paid = _q(total_penalty_paid + pay_pen)
            remaining = _q(remaining - pay_pen)

        if inst.unpaid_interest > ZERO and remaining > ZERO:
            pay_int = min(remaining, inst.unpaid_interest)
            inst.interest_paid = _q(inst.interest_paid + pay_int)
            total_interest_paid = _q(total_interest_paid + pay_int)
            remaining = _q(remaining - pay_int)

        if inst.unpaid_principal > ZERO and remaining > ZERO:
            pay_prin = min(remaining, inst.unpaid_principal)
            inst.principal_paid = _q(inst.principal_paid + pay_prin)
            total_principal_paid = _q(total_principal_paid + pay_prin)
            remaining = _q(remaining - pay_prin)

        if inst.balance_remaining <= ZERO:
            inst.status = LoanInstallmentStatus.PAID
            inst.paid_date = tx_date
        elif inst.total_paid > ZERO and inst.status != LoanInstallmentStatus.OVERDUE:
            inst.status = LoanInstallmentStatus.PARTIAL
        inst.save()

    receipt_number = cleaned_custom_receipt or _generate_next_sequence(
        LoanRepayment, "receipt_number", f"G10-LRCT-{tx_date.year}-"
    )
    ledger_type = (
        LedgerEntryType.LOAN_TOP_UP_OFFSET
        if source == RepaymentSource.TOP_UP_OFFSET
        else LedgerEntryType.LOAN_REPAYMENT
    )
    rep_ledger = MemberLedgerEntry.objects.create(
        member=locked_loan.member,
        entry_type=ledger_type,
        amount=amount,
        transaction_date=tx_date,
        recorded_by=recorded_by,
        reference_code=receipt_number,
        description=(
            f"Loan Repayment ({receipt_number}) — {locked_loan.loan_number} "
            f"[P: {total_principal_paid:,.2f}, I: {total_interest_paid:,.2f}, Pen: {total_penalty_paid:,.2f}]"
        ),
        data_source=source_tag,
        backdate_reason=cleaned_backdate_reason[:255],
    )

    repayment = LoanRepayment.objects.create(
        receipt_number=receipt_number,
        loan=locked_loan,
        payment_date=tx_date,
        total_amount=amount,
        principal_portion=total_principal_paid,
        interest_portion=total_interest_paid,
        penalty_portion=total_penalty_paid,
        payment_method=payment_method,
        payment_reference=(payment_reference or "").strip(),
        source=source,
        ledger_entry=rep_ledger,
        recorded_by=recorded_by,
        notes=(notes or "").strip(),
        data_source=source_tag,
        backdate_reason=cleaned_backdate_reason[:255],
    )
    if is_backdated:
        record_audit_event(
            category=AuditCategory.LOAN,
            action="BACKDATED_ENTRY_RECORDED",
            actor=recorded_by,
            target=repayment,
            summary=(
                f"Backdated loan repayment {receipt_number} for {locked_loan.loan_number} "
                f"(date: {tx_date}, amount: Ksh {amount:,.2f}). Reason: {cleaned_backdate_reason}"
            )[:255],
            metadata={"loan_number": locked_loan.loan_number, "payment_date": str(tx_date), "reason": cleaned_backdate_reason},
        )

    # Clear or restore defaulted loan status cleanly
    prev_status = locked_loan.status
    if locked_loan.total_outstanding <= ZERO and source != RepaymentSource.TOP_UP_OFFSET:
        locked_loan.status = LoanStatus.CLEARED
        locked_loan.closed_date = tx_date
        locked_loan.save(update_fields=["status", "closed_date", "updated_at"])
        _record_status_transition(
            locked_loan,
            from_status=prev_status,
            to_status=LoanStatus.CLEARED,
            changed_by=recorded_by,
            note=f"Loan fully cleared via repayment {receipt_number}.",
        )
        if locked_loan.member.user_id:
            notify_user(
                recipient=locked_loan.member.user,
                category=NotificationCategory.LOAN_STATUS,
                title=f"Loan Cleared: {locked_loan.loan_number}",
                message=(
                    f"Congratulations! Your loan {locked_loan.loan_number} is now fully CLEARED "
                    f"(final receipt {receipt_number})."
                ),
                link_url=locked_loan.get_absolute_url(),
            )
    elif prev_status == LoanStatus.DEFAULTED:
        threshold = get_int_setting(ConstitutionKey.LOAN_ARREARS_AGM_DEDUCTION_MONTHS)
        if locked_loan.max_months_overdue <= threshold:
            locked_loan.status = LoanStatus.ACTIVE
            locked_loan.save(update_fields=["status", "updated_at"])
            _record_status_transition(
                locked_loan,
                from_status=LoanStatus.DEFAULTED,
                to_status=LoanStatus.ACTIVE,
                changed_by=recorded_by,
                note=f"Loan restored to ACTIVE after arrears payment {receipt_number}.",
            )

    return repayment


# =============================================================================
# 7. Member & Group Loan Portfolio Summaries
# =============================================================================


def get_member_loan_summary(
    member: Member,
    as_of_date: date | None = None,
    share_details: dict | None = None,
) -> dict:
    """Aggregate complete loan portfolio and borrowing eligibility for a member without N+1 queries."""
    today = as_of_date or timezone.localdate()
    if share_details is None:
        share_details = get_member_backdated_shares_details(member, as_of_date=today)
    unsecured_limit, interpretation_mode = compute_unsecured_long_term_limit(
        share_details["backdated_shares"]
    )
    agm_deduction_months = get_int_setting(
        ConstitutionKey.LOAN_ARREARS_AGM_DEDUCTION_MONTHS
    )

    loans = list(LoanApplication.objects.filter(member=member).prefetch_related("installments"))
    active_loans = [ln for ln in loans if ln.status in LIVE_LOAN_STATUSES]

    outstanding_principal = sum((ln.outstanding_principal for ln in active_loans), ZERO)
    outstanding_interest = sum((ln.outstanding_interest for ln in active_loans), ZERO)
    outstanding_penalties = sum((ln.outstanding_penalties for ln in active_loans), ZERO)
    total_outstanding = _q(outstanding_principal + outstanding_interest + outstanding_penalties)
    total_repaid = sum(
        (ln.principal_repaid + ln.interest_repaid + ln.penalties_repaid for ln in loans),
        ZERO,
    )
    agm_deductible_loans = [
        ln for ln in active_loans if ln.max_months_overdue > agm_deduction_months
    ]

    return {
        "loans": loans,
        "active_loans": active_loans,
        "active_loans_count": len(active_loans),
        "backdated_shares": share_details["backdated_shares"],
        "backdate_cutoff_date": share_details["cutoff_date"],
        "unsecured_long_term_limit": unsecured_limit,
        "interpretation_mode": interpretation_mode,
        "outstanding_principal": _q(outstanding_principal),
        "outstanding_interest": _q(outstanding_interest),
        "outstanding_penalties": _q(outstanding_penalties),
        "total_outstanding": total_outstanding,
        "total_repaid": _q(total_repaid),
        "agm_deduction_months": agm_deduction_months,
        "agm_deductible_loans": agm_deductible_loans,
    }


def get_group_loan_portfolio_totals() -> dict:
    """Aggregate group-wide active/defaulted loan balances strictly via SQL (2 queries total)."""
    agm_months = get_int_setting(ConstitutionKey.LOAN_ARREARS_AGM_DEDUCTION_MONTHS)
    money_field = DecimalField(max_digits=14, decimal_places=2)

    loan_counts = LoanApplication.objects.aggregate(
        active_cnt=Count("id", distinct=True, filter=Q(status__in=LIVE_LOAN_STATUSES)),
        pending_cnt=Count(
            "id",
            distinct=True,
            filter=Q(
                status__in=[
                    LoanStatus.DRAFT,
                    LoanStatus.SUBMITTED,
                    LoanStatus.VOTING,
                    LoanStatus.APPROVED,
                ]
            ),
        ),
        agm_cnt=Count(
            "id",
            distinct=True,
            filter=Q(status=LoanStatus.DEFAULTED)
            | (
                Q(status__in=LIVE_LOAN_STATUSES)
                & Q(installments__months_overdue__gt=agm_months)
                & ~Q(installments__status=LoanInstallmentStatus.PAID)
            ),
        ),
        no_inst_principal=Coalesce(
            Sum(
                "approved_amount",
                filter=Q(status__in=LIVE_LOAN_STATUSES, installments__isnull=True),
            ),
            ZERO,
        ),
    )

    inst_agg = LoanInstallment.objects.filter(loan__status__in=LIVE_LOAN_STATUSES).aggregate(
        out_prin=Coalesce(
            Sum(
                Case(
                    When(
                        principal_due__gt=F("principal_paid"),
                        then=F("principal_due") - F("principal_paid"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        ),
        out_int=Coalesce(
            Sum(
                Case(
                    When(
                        interest_due__gt=F("interest_paid"),
                        then=F("interest_due") - F("interest_paid"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        ),
        out_pen=Coalesce(
            Sum(
                Case(
                    When(
                        penalty_accrued__gt=F("penalty_paid"),
                        then=F("penalty_accrued") - F("penalty_paid"),
                    ),
                    default=Value(ZERO),
                    output_field=money_field,
                )
            ),
            ZERO,
        ),
    )

    outstanding_principal = _q(inst_agg["out_prin"] + loan_counts["no_inst_principal"])
    outstanding_interest = _q(inst_agg["out_int"])
    outstanding_penalties = _q(inst_agg["out_pen"])

    return {
        "active_loans_count": int(loan_counts["active_cnt"] or 0),
        "pending_loans_count": int(loan_counts["pending_cnt"] or 0),
        "outstanding_principal": outstanding_principal,
        "outstanding_interest": outstanding_interest,
        "outstanding_penalties": outstanding_penalties,
        "total_outstanding": _q(
            outstanding_principal + outstanding_interest + outstanding_penalties
        ),
        "agm_arrears_count": int(loan_counts["agm_cnt"] or 0),
    }
