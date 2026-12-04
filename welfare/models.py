"""
Models for the G-10 Welfare module:
- Interim Welfare Committees formed by the Chairperson
- Welfare Claims (Sick/Admitted Member 100k, Spouse 50k, Death of Member 150k,
  Death of Spouse/Parent/Child 100k — all read dynamically from ConstitutionSetting)
- Mandatory Welfare Refund tracking through the Treasurer until fully repaid

Monthly Ksh 1,500 welfare contributions are stored in `contributions.WelfareContribution`
so every ledger entry and receipt stays unified without duplication.
"""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone

from contributions.models import MemberLedgerEntry, PaymentMethod
from core.constants import ConstitutionKey, RecordSource
from core.validators import validate_safe_document_upload
from members.models import Member

ZERO = Decimal("0.00")


class WelfareEventType(models.TextChoices):
    """Constitutional welfare benefit categories."""

    SICK_MEMBER = "SICK_MEMBER", "Sick & Admitted Member"
    SICK_SPOUSE = "SICK_SPOUSE", "Sick & Admitted Spouse"
    DEATH_MEMBER = "DEATH_MEMBER", "Death of Member (Paid to Family)"
    DEATH_SPOUSE = "DEATH_SPOUSE", "Death of Spouse"
    DEATH_PARENT = "DEATH_PARENT", "Death of Parent"
    DEATH_CHILD = "DEATH_CHILD", "Death of Child"


# Maps each event type to its authoritative `ConstitutionKey`
WELFARE_EVENT_SETTING_KEY_MAP: dict[str, str] = {
    WelfareEventType.SICK_MEMBER: ConstitutionKey.WELFARE_SICK_MEMBER_PAYOUT,
    WelfareEventType.SICK_SPOUSE: ConstitutionKey.WELFARE_SICK_SPOUSE_PAYOUT,
    WelfareEventType.DEATH_MEMBER: ConstitutionKey.WELFARE_DEATH_MEMBER_PAYOUT,
    WelfareEventType.DEATH_SPOUSE: ConstitutionKey.WELFARE_DEATH_DEPENDENT_PAYOUT,
    WelfareEventType.DEATH_PARENT: ConstitutionKey.WELFARE_DEATH_DEPENDENT_PAYOUT,
    WelfareEventType.DEATH_CHILD: ConstitutionKey.WELFARE_DEATH_DEPENDENT_PAYOUT,
}


class CommitteeRole(models.TextChoices):
    CHAIR = "CHAIR", "Committee Chair"
    SECRETARY = "SECRETARY", "Committee Secretary"
    MEMBER = "MEMBER", "Committee Member"


class WelfareClaimStatus(models.TextChoices):
    SUBMITTED = "SUBMITTED", "Submitted"
    UNDER_REVIEW = "UNDER_REVIEW", "Under Committee Review"
    APPROVED = "APPROVED", "Approved (Pending Payout)"
    REJECTED = "REJECTED", "Rejected"
    DISBURSED = "DISBURSED", "Paid Out (Awaiting Refund)"
    REFUNDING = "REFUNDING", "Partially Refunded"
    FULLY_REFUNDED = "FULLY_REFUNDED", "Fully Refunded"


class InterimWelfareCommittee(models.Model):
    """Interim Welfare Committee constituted by the Chairperson to review & coordinate welfare support."""

    committee_code = models.CharField(max_length=30, unique=True, db_index=True)
    name = models.CharField(max_length=200)
    mandate = models.TextField(blank=True)
    formed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="formed_welfare_committees",
        help_text="Chairperson who formed this interim committee.",
    )
    formed_date = models.DateField(default=timezone.localdate)
    dissolved_date = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_active", "-formed_date", "-id"]
        verbose_name = "Interim Welfare Committee"
        verbose_name_plural = "Interim Welfare Committees"

    def get_absolute_url(self) -> str:
        return reverse("welfare:committee_detail", kwargs={"pk": self.pk})

    def __str__(self) -> str:
        state = "Active" if self.is_active else "Dissolved"
        return f"{self.committee_code} — {self.name} ({state})"


class InterimWelfareCommitteeMember(models.Model):
    """Individual member appointed to an Interim Welfare Committee."""

    committee = models.ForeignKey(
        InterimWelfareCommittee,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="welfare_committee_appointments",
    )
    role = models.CharField(
        max_length=15,
        choices=CommitteeRole.choices,
        default=CommitteeRole.MEMBER,
    )
    appointed_date = models.DateField(default=timezone.localdate)

    class Meta:
        unique_together = [("committee", "member")]
        ordering = ["committee", "role", "member__member_number"]
        verbose_name = "Interim Welfare Committee Member"
        verbose_name_plural = "Interim Welfare Committee Members"

    def __str__(self) -> str:
        return f"{self.member.full_name} ({self.get_role_display()}) — {self.committee.committee_code}"


class WelfareClaim(models.Model):
    """
    Constitutional welfare benefit claim & refundable advance tracker.

    All welfare money advanced is strictly refundable to the group through the Treasurer.
    """

    claim_number = models.CharField(max_length=30, unique=True, db_index=True)
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="welfare_claims",
    )
    event_type = models.CharField(
        max_length=20,
        choices=WelfareEventType.choices,
        db_index=True,
    )
    beneficiary_name = models.CharField(
        max_length=200,
        help_text="Member, spouse, or family / next-of-kin recipient of the welfare payout.",
    )
    beneficiary_relationship = models.CharField(max_length=100, blank=True)
    event_date = models.DateField(default=timezone.localdate, db_index=True)
    hospital_or_facility = models.CharField(
        max_length=200,
        blank=True,
        help_text="Hospital name (for sick/admitted claims) or burial/facility location.",
    )
    entitled_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Constitutional benefit amount snapshotted from ConstitutionSetting.",
    )
    supporting_document = models.FileField(
        upload_to="welfare/claims/",
        blank=True,
        null=True,
        validators=[validate_safe_document_upload],
        help_text="Hospital admission letter, medical report, burial permit, or death certificate.",
    )
    description = models.TextField()
    interim_committee = models.ForeignKey(
        InterimWelfareCommittee,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="claims",
        help_text="Optional Interim Welfare Committee assigned by the Chairperson to review this claim.",
    )
    status = models.CharField(
        max_length=20,
        choices=WelfareClaimStatus.choices,
        default=WelfareClaimStatus.SUBMITTED,
        db_index=True,
    )

    # Approval / Rejection audit
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="submitted_welfare_claims",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_welfare_claims",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_notes = models.TextField(blank=True)
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="rejected_welfare_claims",
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)

    # Treasurer Payout audit (linked to MemberLedgerEntry)
    disbursed_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    disbursed_date = models.DateField(null=True, blank=True)
    disbursed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="disbursed_welfare_claims",
    )
    payout_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.EFT,
        blank=True,
    )
    payout_reference = models.CharField(max_length=100, blank=True)
    payout_ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="welfare_payout_record",
    )

    # Refund progress (mandatory per constitution)
    total_refunded = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    fully_refunded_at = models.DateTimeField(null=True, blank=True)
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    backdate_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-event_date", "-id"]
        indexes = [
            models.Index(fields=["member", "status"]),
            models.Index(fields=["status", "disbursed_date"]),
        ]
        verbose_name = "Welfare Claim"
        verbose_name_plural = "Welfare Claims"

    def get_absolute_url(self) -> str:
        return reverse("welfare:claim_detail", kwargs={"pk": self.pk})

    @property
    def refund_balance_outstanding(self) -> Decimal:
        if self.disbursed_amount <= ZERO:
            return ZERO
        rem = self.disbursed_amount - self.total_refunded
        return rem if rem > ZERO else ZERO

    @property
    def refund_progress_pct(self) -> Decimal:
        if self.disbursed_amount <= ZERO:
            return ZERO
        pct = (self.total_refunded * Decimal("100")) / self.disbursed_amount
        return min(Decimal("100.00"), pct.quantize(Decimal("0.01")))

    @property
    def is_refund_complete(self) -> bool:
        return self.disbursed_amount > ZERO and self.total_refunded >= self.disbursed_amount

    @property
    def status_badge_class(self) -> str:
        return {
            WelfareClaimStatus.SUBMITTED: "info text-dark",
            WelfareClaimStatus.UNDER_REVIEW: "warning text-dark",
            WelfareClaimStatus.APPROVED: "primary",
            WelfareClaimStatus.REJECTED: "danger",
            WelfareClaimStatus.DISBURSED: "danger bg-opacity-75",
            WelfareClaimStatus.REFUNDING: "warning text-dark",
            WelfareClaimStatus.FULLY_REFUNDED: "success",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.claim_number} — {self.member.member_number} ({self.get_event_type_display()})"


class WelfareRefund(models.Model):
    """
    Refund installment recorded by the Treasurer until a disbursed welfare advance
    is 100% repaid to the group welfare fund.
    """

    receipt_number = models.CharField(max_length=30, unique=True, db_index=True)
    claim = models.ForeignKey(
        WelfareClaim,
        on_delete=models.PROTECT,
        related_name="refunds",
    )
    payer_member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="welfare_refunds_paid",
        help_text="Member remitting the refund installment (defaults to the beneficiary member).",
    )
    refund_date = models.DateField(default=timezone.localdate, db_index=True)
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.BANK_DEPOSIT,
    )
    payment_reference = models.CharField(max_length=100, blank=True)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="received_welfare_refunds",
        help_text="Treasurer who received this welfare refund.",
    )
    ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="welfare_refund_record",
    )
    notes = models.TextField(blank=True)
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    backdate_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-refund_date", "-id"]
        verbose_name = "Welfare Refund"
        verbose_name_plural = "Welfare Refunds"

    def __str__(self) -> str:
        return f"{self.receipt_number} — {self.claim.claim_number} (Ksh {self.amount:,.2f})"
