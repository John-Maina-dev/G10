"""
Automatic immutable audit signal hooks capturing ALL sensitive actions across G-10:
- Authentication (login success, login failure, logout)
- User account & constitutional role changes
- Member profile & confidential Next of Kin changes (strictly redacting raw IDs!)
- 2/3 Constitution Setting Amendments
- Treasurer receipts, loan approvals/disbursements/repayments, welfare payouts/refunds
- Investment transfers, profit distributions & Next-of-Kin share vesting
- Fines, 3-of-4 signatory payment vouchers, bank signatories & annual dividends
- Membership exits, dissolution plans, dual-signed certificates, audit committees/reports & amendments
"""

from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from core.audit import record_audit_event
from core.models import AuditCategory, AuditLog, ConstitutionSettingHistory


def _get_client_ip(request) -> str | None:
    if request is None:
        return None
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


# =============================================================================
# 1. Authentication Events (Login Success, Failure, Logout)
# =============================================================================


@receiver(user_logged_in)
def audit_user_login(sender, request, user, **kwargs):
    record_audit_event(
        category=AuditCategory.AUTH,
        action="LOGIN_SUCCESS",
        actor=user,
        target=user,
        summary=f"User {user.email} ({user.get_role_display()}) signed in.",
        ip_address=_get_client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", "") if request else "",
    )


@receiver(user_logged_out)
def audit_user_logout(sender, request, user, **kwargs):
    if user is None:
        return
    record_audit_event(
        category=AuditCategory.AUTH,
        action="LOGOUT",
        actor=user,
        target=user,
        summary=f"User {user.email} signed out.",
        ip_address=_get_client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", "") if request else "",
    )


@receiver(user_login_failed)
def audit_user_login_failed(sender, credentials, request, **kwargs):
    identifier = (credentials or {}).get("username") or (credentials or {}).get("email") or "unknown"
    record_audit_event(
        category=AuditCategory.AUTH,
        action="LOGIN_FAILED",
        actor=None,
        actor_email=str(identifier)[:254],
        actor_role="ANONYMOUS",
        summary=f"Failed login attempt for identifier '{identifier}'.",
        metadata={"attempted_identifier": str(identifier)[:120]},
        ip_address=_get_client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", "") if request else "",
    )


# =============================================================================
# 2. Constitution 2/3 Amendments
# =============================================================================


@receiver(post_save, sender=ConstitutionSettingHistory)
def audit_constitution_amendment(sender, instance: ConstitutionSettingHistory, created: bool, **kwargs):
    if not created or instance.change_type == "INITIAL_ADOPTION":
        return
    record_audit_event(
        category=AuditCategory.CONSTITUTION,
        action="CONSTITUTION_AMENDED",
        actor=instance.approved_by,
        target=instance.setting,
        summary=(
            f"Amended {instance.setting.key} v{instance.version}: "
            f"{instance.previous_value} -> {instance.new_value} "
            f"({instance.votes_in_favor}/{instance.total_eligible_members} votes, {instance.meeting_reference})."
        ),
        metadata={
            "setting_key": instance.setting.key,
            "version": instance.version,
            "previous_value": instance.previous_value,
            "new_value": instance.new_value,
            "registrar_approved": instance.registrar_approved,
        },
    )


# =============================================================================
# 3. Cross-App Sensitive Model Audit Hooks (Safely Registered on App Ready)
# =============================================================================


def connect_sensitive_model_audit_signals() -> None:
    """Connect audit signal receivers for sensitive domain models across all installed G-10 apps."""
    from accounts.models import User
    from contributions.models import ContributionReceipt
    from finance.accounting_models import (
        BankReconciliation,
        MainBankSignatory,
        OperatingTransaction,
        PaymentVoucher,
        PaymentVoucherApproval,
        PettyCashTransaction,
    )
    from finance.models import DividendCycle, Fine, FinePayment
    from governance.leadership_models import (
        AGMElection,
        AuditCommittee,
        AuditFinding,
        AuditReport,
        ConstitutionAmendmentProposal,
        OfficeBearerTerm,
        OfficerHandover,
    )
    from governance.models import DissolutionPlan, MemberCertificate, MembershipExit
    from investments.models import InvestmentShareVesting, MainToProjectTransfer, ProfitDistribution
    from loans.models import LoanApplication, LoanApprovalVote, LoanCollateral, LoanRepayment
    from meetings.models import Meeting
    from members.models import Member, NextOfKin
    from welfare.models import WelfareClaim, WelfareRefund

    # Track previous User role & active flag to detect RBAC privilege changes
    @receiver(pre_save, sender=User, weak=False)
    def _capture_user_prev(sender, instance: User, **kwargs):
        if instance.pk:
            prev = User.objects.filter(pk=instance.pk).values("role", "is_active", "is_staff").first()
            instance._audit_prev_state = prev  # type: ignore[attr-defined]

    @receiver(post_save, sender=User, weak=False)
    def _audit_user_save(sender, instance: User, created: bool, **kwargs):
        if created:
            record_audit_event(
                category=AuditCategory.RBAC,
                action="USER_CREATED",
                target=instance,
                summary=f"Created user account {instance.email} with role {instance.role}.",
                metadata={"role": instance.role, "is_active": instance.is_active},
            )
            return
        prev = getattr(instance, "_audit_prev_state", None)
        if prev and (
            prev["role"] != instance.role
            or prev["is_active"] != instance.is_active
            or prev["is_staff"] != instance.is_staff
        ):
            record_audit_event(
                category=AuditCategory.RBAC,
                action="USER_ROLE_OR_STATUS_CHANGED",
                target=instance,
                summary=(
                    f"Updated user {instance.email}: role {prev['role']}->{instance.role}, "
                    f"active {prev['is_active']}->{instance.is_active}."
                ),
                metadata={
                    "old_role": prev["role"],
                    "new_role": instance.role,
                    "old_active": prev["is_active"],
                    "new_active": instance.is_active,
                },
            )

    @receiver(post_save, sender=Member, weak=False)
    def _audit_member_save(sender, instance: Member, created: bool, **kwargs):
        record_audit_event(
            category=AuditCategory.PRIVACY_ID,
            action="MEMBER_CREATED" if created else "MEMBER_UPDATED",
            actor=instance.updated_by or instance.created_by,
            target=instance,
            summary=(
                f"{'Registered' if created else 'Updated'} member {instance.member_number} "
                f"({instance.full_name}, status={instance.status}, ID={instance.masked_id_number})."
            ),
            metadata={"member_number": instance.member_number, "status": instance.status},
        )

    @receiver(post_save, sender=NextOfKin, weak=False)
    def _audit_nok_save(sender, instance: NextOfKin, created: bool, **kwargs):
        record_audit_event(
            category=AuditCategory.PRIVACY_NOK,
            action="NOK_CREATED" if created else "NOK_UPDATED",
            actor=instance.recorded_by,
            target=instance,
            target_repr=f"NextOfKin for {instance.member.member_number}",
            summary=(
                f"{'Recorded' if created else 'Updated'} confidential Next of Kin nomination "
                f"for {instance.member.member_number} ({instance.relationship}, {instance.allocation_percentage}%)."
            ),
            metadata={"member_number": instance.member.member_number, "relationship": instance.relationship},
        )

    @receiver(post_delete, sender=NextOfKin, weak=False)
    def _audit_nok_delete(sender, instance: NextOfKin, **kwargs):
        try:
            member_ref = instance.member.member_number
        except Exception:
            member_ref = f"member#{instance.member_id}"
        record_audit_event(
            category=AuditCategory.PRIVACY_NOK,
            action="NOK_DELETED",
            target_model="members.nextofkin",
            target_pk=str(instance.pk),
            target_repr=f"NextOfKin for {member_ref}",
            summary=f"Deleted confidential Next of Kin nomination for {member_ref}.",
        )

    @receiver(post_save, sender=ContributionReceipt, weak=False)
    def _audit_receipt(sender, instance: ContributionReceipt, created: bool, **kwargs):
        if not created:
            return
        record_audit_event(
            category=AuditCategory.FINANCIAL,
            action="CONTRIBUTION_RECEIPT_ISSUED",
            actor=instance.issued_by,
            target=instance,
            summary=f"Issued receipt {instance.receipt_number} for {instance.member.member_number}: Ksh {instance.total_amount:,.2f}.",
            metadata={"amount": str(instance.total_amount), "method": instance.payment_method},
        )

    @receiver(post_save, sender=LoanApplication, weak=False)
    def _audit_loan(sender, instance: LoanApplication, created: bool, **kwargs):
        record_audit_event(
            category=AuditCategory.LOAN,
            action="LOAN_CREATED" if created else f"LOAN_STATUS_{instance.status}",
            actor=instance.disbursed_by or instance.created_by,
            target=instance,
            summary=f"Loan {instance.loan_number} ({instance.member.member_number}): Ksh {instance.approved_amount:,.2f} [{instance.status}].",
            metadata={"loan_type": instance.loan_type, "status": instance.status},
        )

    @receiver(post_save, sender=LoanApprovalVote, weak=False)
    def _audit_loan_vote(sender, instance: LoanApprovalVote, created: bool, **kwargs):
        if not created:
            return
        record_audit_event(
            category=AuditCategory.LOAN,
            action="LOAN_VOTE_CAST",
            actor=instance.voter.user,
            target=instance.loan,
            summary=f"Member {instance.voter.member_number} voted {instance.decision} on loan {instance.loan.loan_number}.",
        )

    @receiver(post_save, sender=LoanRepayment, weak=False)
    def _audit_loan_repayment(sender, instance: LoanRepayment, created: bool, **kwargs):
        if not created:
            return
        record_audit_event(
            category=AuditCategory.LOAN,
            action="LOAN_REPAYMENT_RECORDED",
            actor=instance.recorded_by,
            target=instance,
            summary=f"Loan repayment {instance.receipt_number} on {instance.loan.loan_number}: Ksh {instance.total_amount:,.2f}.",
            metadata={"source": instance.source, "amount": str(instance.total_amount)},
        )

    @receiver(post_save, sender=WelfareClaim, weak=False)
    def _audit_welfare_claim(sender, instance: WelfareClaim, created: bool, **kwargs):
        record_audit_event(
            category=AuditCategory.WELFARE,
            action="WELFARE_CLAIM_SUBMITTED" if created else f"WELFARE_CLAIM_{instance.status}",
            actor=instance.disbursed_by or instance.approved_by or instance.submitted_by,
            target=instance,
            summary=f"Welfare claim {instance.claim_number} ({instance.member.member_number}): Ksh {instance.entitled_amount:,.2f} [{instance.status}].",
        )

    @receiver(post_save, sender=WelfareRefund, weak=False)
    def _audit_welfare_refund(sender, instance: WelfareRefund, created: bool, **kwargs):
        if not created:
            return
        record_audit_event(
            category=AuditCategory.WELFARE,
            action="WELFARE_REFUND_RECORDED",
            actor=instance.received_by,
            target=instance,
            summary=f"Welfare refund {instance.receipt_number} for {instance.claim.claim_number}: Ksh {instance.amount:,.2f}.",
        )

    @receiver(post_save, sender=Fine, weak=False)
    def _audit_fine(sender, instance: Fine, created: bool, **kwargs):
        if not created:
            return
        record_audit_event(
            category=AuditCategory.FINANCIAL,
            action="FINE_RAISED",
            actor=instance.raised_by,
            target=instance,
            summary=f"Fine {instance.fine_number} raised on {instance.member.member_number}: Ksh {instance.amount:,.2f} ({instance.fine_type}).",
        )

    @receiver(post_save, sender=FinePayment, weak=False)
    def _audit_fine_payment(sender, instance: FinePayment, created: bool, **kwargs):
        if not created:
            return
        record_audit_event(
            category=AuditCategory.FINANCIAL,
            action="FINE_COLLECTED",
            actor=instance.collected_by,
            target=instance,
            summary=f"Collected fine {instance.fine.fine_number} ({instance.receipt_number}): Ksh {instance.amount:,.2f}.",
        )

    @receiver(post_save, sender=MainBankSignatory, weak=False)
    def _audit_bank_signatory(sender, instance: MainBankSignatory, created: bool, **kwargs):
        record_audit_event(
            category=AuditCategory.FINANCIAL,
            action="BANK_SIGNATORY_APPOINTED" if created else "BANK_SIGNATORY_UPDATED",
            actor=instance.appointed_by,
            target=instance,
            summary=f"Main Bank signatory seat {instance.seat}: {instance.display_name} (active={instance.is_active}).",
        )

    @receiver(post_save, sender=PaymentVoucher, weak=False)
    def _audit_payment_voucher(sender, instance: PaymentVoucher, created: bool, **kwargs):
        record_audit_event(
            category=AuditCategory.FINANCIAL,
            action="PAYMENT_VOUCHER_CREATED" if created else f"PAYMENT_VOUCHER_{instance.status}",
            actor=instance.executed_by or instance.initiated_by,
            target=instance,
            summary=f"Payment Voucher {instance.voucher_number} to {instance.payee_name}: Ksh {instance.amount:,.2f} [{instance.status}].",
        )

    @receiver(post_save, sender=PaymentVoucherApproval, weak=False)
    def _audit_voucher_sig(sender, instance: PaymentVoucherApproval, created: bool, **kwargs):
        if not created:
            return
        record_audit_event(
            category=AuditCategory.FINANCIAL,
            action="PAYMENT_VOUCHER_SIGNED",
            actor=instance.signed_by,
            target=instance.voucher,
            summary=f"Signatory {instance.signatory.seat} recorded {instance.decision} on {instance.voucher.voucher_number}.",
        )

    @receiver(post_save, sender=DividendCycle, weak=False)
    def _audit_dividend(sender, instance: DividendCycle, created: bool, **kwargs):
        record_audit_event(
            category=AuditCategory.FINANCIAL,
            action="DIVIDEND_CYCLE_CREATED" if created else f"DIVIDEND_CYCLE_{instance.status}",
            actor=instance.paid_by or instance.approved_by or instance.generated_by,
            target=instance,
            summary=f"Dividend Cycle {instance.cycle_code} (FY {instance.financial_year}): Pool Ksh {instance.total_dividend_pool:,.2f} [{instance.status}].",
        )

    @receiver(post_save, sender=MainToProjectTransfer, weak=False)
    def _audit_project_transfer(sender, instance: MainToProjectTransfer, created: bool, **kwargs):
        if not created:
            return
        record_audit_event(
            category=AuditCategory.INVESTMENT,
            action="MAIN_TO_PROJECT_TRANSFER",
            actor=instance.executed_by,
            target=instance,
            summary=f"Transferred Ksh {instance.amount:,.2f} from Main Bank to {instance.project_account.project.project_code}.",
        )

    @receiver(post_save, sender=InvestmentShareVesting, weak=False)
    def _audit_inv_vesting(sender, instance: InvestmentShareVesting, created: bool, **kwargs):
        if not created:
            return
        record_audit_event(
            category=AuditCategory.PRIVACY_NOK,
            action="INVESTMENT_SHARES_VESTED_TO_NOK",
            actor=instance.vested_by,
            target=instance,
            target_repr=f"Vesting for {instance.holding.member.member_number}",
            summary=f"Vested Ksh {instance.vested_amount:,.2f} ({instance.allocation_percentage}%) project shares to confidential Next of Kin.",
        )

    @receiver(post_save, sender=ProfitDistribution, weak=False)
    def _audit_profit_dist(sender, instance: ProfitDistribution, created: bool, **kwargs):
        if not created:
            return
        record_audit_event(
            category=AuditCategory.INVESTMENT,
            action="PROJECT_PROFIT_DISTRIBUTED",
            actor=instance.recorded_by,
            target=instance,
            summary=f"Distributed Ksh {instance.total_amount:,.2f} profit on {instance.project.project_code} ({instance.period_label}).",
        )

    for model_cls, cat, prefix in (
        (LoanCollateral, AuditCategory.LOAN, "LOAN_COLLATERAL"),
        (PettyCashTransaction, AuditCategory.FINANCIAL, "PETTY_CASH"),
        (OperatingTransaction, AuditCategory.FINANCIAL, "OPERATING_TRANSACTION"),
        (BankReconciliation, AuditCategory.FINANCIAL, "BANK_RECONCILIATION"),
        (Meeting, AuditCategory.GOVERNANCE, "MEETING"),
        (MembershipExit, AuditCategory.GOVERNANCE, "MEMBERSHIP_EXIT"),
        (DissolutionPlan, AuditCategory.GOVERNANCE, "DISSOLUTION_PLAN"),
        (MemberCertificate, AuditCategory.GOVERNANCE, "MEMBER_CERTIFICATE"),
        (AuditCommittee, AuditCategory.GOVERNANCE, "AUDIT_COMMITTEE"),
        (AuditReport, AuditCategory.GOVERNANCE, "AUDIT_REPORT"),
        (AuditFinding, AuditCategory.GOVERNANCE, "AUDIT_FINDING"),
        (ConstitutionAmendmentProposal, AuditCategory.CONSTITUTION, "AMENDMENT_PROPOSAL"),
        (AGMElection, AuditCategory.GOVERNANCE, "AGM_ELECTION"),
        (OfficeBearerTerm, AuditCategory.GOVERNANCE, "OFFICE_BEARER_TERM"),
        (OfficerHandover, AuditCategory.GOVERNANCE, "OFFICER_HANDOVER"),
    ):
        def _make_handler(c=cat, p=prefix):
            def _handler(sender, instance, created, **kwargs):
                st = getattr(instance, "status", "")
                record_audit_event(
                    category=c,
                    action=f"{p}_CREATED" if created else f"{p}_{st}",
                    target=instance,
                    summary=f"{p}: {instance}",
                )
            return _handler

        post_save.connect(_make_handler(), sender=model_cls, weak=False)

