"""Models for G-10 member profiles and confidential Next of Kin nominations."""

from io import BytesIO
from pathlib import Path
import re
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone

from accounts.validators import normalize_phone_number, validate_phone_number
from core.constants import ConstitutionKey, RecordSource
from core.crypto import EncryptedTextField, mask_identifier
from core.services import get_decimal_setting, get_int_setting
from core.validators import (
    validate_national_id_number,
    validate_no_script_injection,
    validate_safe_image_upload,
)


class MembershipType(models.TextChoices):
    """Founding (28 Apr 2019, Ksh 100k) vs. Joining (Ksh 500k) membership."""

    FOUNDING = "FOUNDING", "Founding Member"
    JOINING = "JOINING", "Joining Member"


class MemberStatus(models.TextChoices):
    """Constitutional membership lifecycle statuses."""

    ACTIVE = "ACTIVE", "Active"
    SUSPENDED = "SUSPENDED", "Suspended"
    RESIGNED = "RESIGNED", "Resigned"
    EXPELLED = "EXPELLED", "Expelled"
    DECEASED = "DECEASED", "Deceased"
    ARCHIVED = "ARCHIVED", "Archived"


class RelationshipChoices(models.TextChoices):
    """Standard relationship categories for Next of Kin / Trustee nominations."""

    SPOUSE = "SPOUSE", "Spouse"
    CHILD = "CHILD", "Child"
    PARENT = "PARENT", "Parent"
    SIBLING = "SIBLING", "Sibling"
    TRUSTEE = "TRUSTEE", "Trustee"
    OTHER = "OTHER", "Other"


class Member(models.Model):
    """
    G-10 Self Help Group member profile.

    All constitutional monetary amounts and windows (entry shares, monthly
    shares, welfare levy, payment periods) are read dynamically from
    `core.ConstitutionSetting` via `core.services` — never hard-coded.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="member_profile",
        help_text="Optional login account linked to this member.",
    )
    member_number = models.CharField(
        max_length=20,
        unique=True,
        blank=True,
        db_index=True,
        help_text="Unique group number (auto-generated e.g. G10-001 if left blank).",
    )
    full_name = models.CharField(
        max_length=200,
        db_index=True,
        validators=[validate_no_script_injection],
    )
    id_number = models.CharField(
        max_length=20,
        unique=True,
        null=True,
        blank=True,
        verbose_name="ID Number",
        validators=[validate_national_id_number],
        help_text="National ID or Passport number (masked to non-authorized roles; cleared if personal data is purged).",
    )
    phone = models.CharField(
        max_length=20,
        unique=True,
        null=True,
        blank=True,
        validators=[validate_phone_number],
        help_text="Kenyan mobile number (e.g. 0712345678 or +254712345678; cleared if personal data is purged).",
    )
    email = models.EmailField(unique=True, null=True, blank=True)
    photo = models.ImageField(
        upload_to="members/photos/",
        blank=True,
        null=True,
        validators=[validate_safe_image_upload],
        help_text="Passport-style member photo (JPG/PNG/WEBP, max 5 MB).",
    )
    photo_thumbnail = models.ImageField(
        upload_to="members/photos/thumbs/",
        blank=True,
        null=True,
        editable=False,
        help_text="Auto-generated 128x128 optimized JPEG thumbnail for fast list views.",
    )
    date_joined = models.DateField(default=timezone.localdate, db_index=True)
    membership_type = models.CharField(
        max_length=15,
        choices=MembershipType.choices,
        default=MembershipType.JOINING,
        db_index=True,
    )
    status = models.CharField(
        max_length=15,
        choices=MemberStatus.choices,
        default=MemberStatus.ACTIVE,
        db_index=True,
    )
    signature = models.ImageField(
        upload_to="members/signatures/",
        blank=True,
        null=True,
        validators=[validate_safe_image_upload],
        help_text="Scanned specimen signature for records and verification (JPG/PNG/WEBP, max 5 MB).",
    )

    # Audit metadata
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="members_created",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="members_updated",
    )
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    is_personal_data_purged = models.BooleanField(
        default=False,
        db_index=True,
        help_text="True once personal data has been permanently purged while keeping accounting history intact.",
    )
    purged_at = models.DateTimeField(null=True, blank=True)
    statement_pdf_exported_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Last timestamp a full PDF statement was exported (required before personal data purge).",
    )
    statement_xlsx_exported_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Last timestamp a full Excel statement was exported (required before personal data purge).",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["member_number"]
        indexes = [
            models.Index(fields=["status", "member_number"]),
            models.Index(fields=["status", "membership_type"]),
            models.Index(fields=["date_joined"]),
        ]
        verbose_name = "Member"
        verbose_name_plural = "Members"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Track initial photo name without triggering deferred-field queries on .only()/.defer()
        self._initial_photo_name = self.__dict__.get("photo") or ""

    @classmethod
    def generate_next_member_number(cls) -> str:
        """Generate the next sequential member number in format `G10-001`."""
        max_num = 0
        for code in cls.objects.values_list("member_number", flat=True):
            match = re.search(r"(\d+)$", code or "")
            if match:
                max_num = max(max_num, int(match.group(1)))
        return f"G10-{max_num + 1:03d}"

    def clean(self):
        super().clean()
        if not self.is_personal_data_purged:
            missing = {}
            if not (self.id_number or "").strip():
                missing["id_number"] = "National ID or Passport number is required."
            if not (self.phone or "").strip():
                missing["phone"] = "Phone number is required."
            if not (self.email or "").strip():
                missing["email"] = "Email address is required."
            if missing:
                raise ValidationError(missing)
        if self.phone:
            self.phone = normalize_phone_number(self.phone)
        if self.email:
            self.email = self.email.strip().lower()
        if self.id_number:
            self.id_number = self.id_number.strip()
        if self.member_number:
            self.member_number = self.member_number.strip().upper()
        if self.status == MemberStatus.ACTIVE:
            max_limit = get_int_setting(ConstitutionKey.MAX_MEMBER_LIMIT)
            active_others = (
                Member.objects.filter(status=MemberStatus.ACTIVE)
                .exclude(pk=self.pk)
                .count()
            )
            if active_others >= max_limit:
                raise ValidationError(
                    {
                        "status": (
                            f"Constitutional membership cap reached: G-10 has {active_others} active "
                            f"members (MAX_MEMBER_LIMIT = {max_limit}). Expanding membership requires "
                            f"a 2/3 majority vote constitutional amendment."
                        )
                    }
                )

    def _generate_photo_thumbnail(self) -> None:
        """Build an optimized 128x128 center-cropped JPEG thumbnail on photo upload."""
        if not self.photo:
            if self.photo_thumbnail:
                self.photo_thumbnail = None
            return
        try:
            from PIL import Image, ImageOps

            self.photo.open("rb")
            with Image.open(self.photo) as img:
                img = ImageOps.exif_transpose(img)
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                elif img.mode == "L":
                    img = img.convert("RGB")
                thumb = ImageOps.fit(img, (128, 128), method=Image.Resampling.LANCZOS)
                buf = BytesIO()
                thumb.save(buf, format="JPEG", quality=82, optimize=True)
                stem = Path(self.photo.name).stem
                thumb_name = f"{stem}_thumb.jpg"
                self.photo_thumbnail.save(thumb_name, ContentFile(buf.getvalue()), save=False)
        except Exception:
            # Never fail a member save if an existing legacy photo is missing on disk
            pass

    @property
    def avatar_url(self) -> str:
        """Return lightweight thumbnail URL when available, falling back to full photo."""
        if self.photo_thumbnail:
            return self.photo_thumbnail.url
        if self.photo:
            return self.photo.url
        return ""

    def save(self, *args, **kwargs):
        if self.phone:
            self.phone = normalize_phone_number(self.phone)
        if self.email:
            self.email = self.email.strip().lower()
        if self.id_number:
            self.id_number = self.id_number.strip()
        if not self.member_number:
            self.member_number = self.generate_next_member_number()
        else:
            self.member_number = self.member_number.strip().upper()

        update_fields = kwargs.get("update_fields")
        photo_in_scope = update_fields is None or "photo" in update_fields
        current_photo_name = self.photo.name if self.photo else ""
        if photo_in_scope and (
            current_photo_name != getattr(self, "_initial_photo_name", "")
            or (current_photo_name and not self.photo_thumbnail)
        ):
            self._generate_photo_thumbnail()
            if update_fields is not None:
                kwargs["update_fields"] = list(set(update_fields) | {"photo_thumbnail"})

        super().save(*args, **kwargs)
        self._initial_photo_name = self.photo.name if self.photo else ""

    def get_absolute_url(self) -> str:
        return reverse("members:detail", kwargs={"pk": self.pk})

    @property
    def is_founding(self) -> bool:
        return self.membership_type == MembershipType.FOUNDING

    @property
    def entry_share_required(self) -> Decimal:
        """Read Founding or Joining entry share dynamically from ConstitutionSetting."""
        key = (
            ConstitutionKey.FOUNDING_ENTRY_SHARE
            if self.is_founding
            else ConstitutionKey.JOINING_ENTRY_SHARE
        )
        return get_decimal_setting(key)

    @property
    def joining_deposit_required(self) -> Decimal:
        """Read joining cash deposit dynamically from ConstitutionSetting."""
        if self.is_founding:
            return Decimal("0.00")
        return get_decimal_setting(ConstitutionKey.JOINING_CASH_DEPOSIT)

    @property
    def joining_balance_required(self) -> Decimal:
        """Read remaining joining share balance dynamically from ConstitutionSetting."""
        if self.is_founding:
            return Decimal("0.00")
        return get_decimal_setting(ConstitutionKey.JOINING_SHARE_BALANCE)

    @property
    def entry_share_payment_months(self) -> int:
        """Read Founding/Joining entry share payment window from ConstitutionSetting."""
        key = (
            ConstitutionKey.FOUNDING_ENTRY_SHARE_MONTHS
            if self.is_founding
            else ConstitutionKey.JOINING_BALANCE_MONTHS
        )
        return get_int_setting(key)

    @property
    def monthly_share_required(self) -> Decimal:
        """Read minimum monthly share contribution from ConstitutionSetting."""
        return get_decimal_setting(ConstitutionKey.MONTHLY_SHARE_CONTRIBUTION)

    @property
    def monthly_welfare_required(self) -> Decimal:
        """Read monthly welfare contribution from ConstitutionSetting."""
        return get_decimal_setting(ConstitutionKey.MONTHLY_WELFARE_CONTRIBUTION)

    @property
    def masked_id_number(self) -> str:
        """Masked ID/Passport number (e.g. ••••0001) for non-privileged views & audit logs."""
        if self.is_personal_data_purged or not self.id_number:
            return "Purged"
        return mask_identifier(self.id_number, visible_tail=4)

    @property
    def status_badge_class(self) -> str:
        """Bootstrap 5 contextual badge class matching member status."""
        return {
            MemberStatus.ACTIVE: "success",
            MemberStatus.SUSPENDED: "warning",
            MemberStatus.RESIGNED: "secondary",
            MemberStatus.EXPELLED: "danger",
            MemberStatus.DECEASED: "dark",
            MemberStatus.ARCHIVED: "dark",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.member_number} — {self.full_name}"


class NextOfKin(models.Model):
    """
    Confidential Next of Kin / Trustee nomination filed with the Secretary.

    Access is strictly restricted to the Secretary and the member themselves.
    On death of a member, 100% of shares less obligations are paid to the
    next of kin or trustee, and investment shares vest in the next of kin.
    """

    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name="next_of_kin",
    )
    full_name = models.CharField(max_length=200, validators=[validate_no_script_injection])
    relationship = models.CharField(
        max_length=20,
        choices=RelationshipChoices.choices,
    )
    id_number = EncryptedTextField(
        blank=True,
        verbose_name="ID / Passport Number",
        validators=[validate_national_id_number],
        help_text="Stored encrypted at rest (Fernet AES-128-CBC + HMAC-SHA256).",
    )
    phone = models.CharField(
        max_length=20,
        validators=[validate_phone_number],
        help_text="Contact phone number (e.g. 0712345678 or +254712345678).",
    )
    email = models.EmailField(blank=True)
    address = models.CharField(max_length=255, blank=True, validators=[validate_no_script_injection])
    allocation_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("100.00"),
        validators=[
            MinValueValidator(Decimal("0.01")),
            MaxValueValidator(Decimal("100.00")),
        ],
        help_text="Percentage share of benefits allocated to this nominee (1%–100%).",
    )
    is_primary = models.BooleanField(default=True)
    is_trustee = models.BooleanField(
        default=False,
        help_text="Designates a trustee authorized to receive estate payouts.",
    )
    notes = EncryptedTextField(
        blank=True,
        validators=[validate_no_script_injection],
        help_text="Confidential custody notes encrypted at rest with the Secretary.",
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_next_of_kin",
    )
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_primary", "-allocation_percentage", "full_name"]
        verbose_name = "Next of Kin"
        verbose_name_plural = "Next of Kin"

    def clean(self):
        super().clean()
        if self.phone:
            self.phone = normalize_phone_number(self.phone)
        if self.email:
            self.email = self.email.strip().lower()

        # Ensure cumulative allocation across a member's nominees does not exceed 100.00%.
        if self.member_id and self.allocation_percentage is not None:
            others_qs = NextOfKin.objects.filter(member_id=self.member_id)
            if self.pk:
                others_qs = others_qs.exclude(pk=self.pk)
            existing_total = others_qs.aggregate(total=Sum("allocation_percentage"))["total"] or Decimal("0.00")
            if existing_total + self.allocation_percentage > Decimal("100.00"):
                remaining = Decimal("100.00") - existing_total
                raise ValidationError(
                    {
                        "allocation_percentage": (
                            f"Total next-of-kin allocation cannot exceed 100.00%. "
                            f"Remaining available allocation is {remaining:.2f}%."
                        )
                    }
                )

    def save(self, *args, **kwargs):
        if self.phone:
            self.phone = normalize_phone_number(self.phone)
        if self.email:
            self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    @property
    def masked_id_number(self) -> str:
        return mask_identifier(self.id_number, visible_tail=4)

    def __str__(self) -> str:
        return f"{self.full_name} ({self.get_relationship_display()}) — {self.member.member_number}"


class MemberDeletionOption(models.TextChoices):
    """Action recorded in the permanent MemberDeletionRecord ledger."""

    HARD_DELETE = "HARD_DELETE", "Permanent Delete (No History)"
    ARCHIVE = "ARCHIVE", "Archived (Records Preserved)"
    PURGE_PERSONAL_DATA = "PURGE_PERSONAL_DATA", "Personal Data Purged (Financial Records Kept)"


class ImmutableMemberDeletionQuerySet(models.QuerySet):
    """Prevents ORM `.update()` or `.delete()` against permanent `MemberDeletionRecord`s."""

    def update(self, **kwargs):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied("MemberDeletionRecord entries are permanent and cannot be modified.")

    def delete(self):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied("MemberDeletionRecord entries are permanent and cannot be deleted.")


class ImmutableMemberDeletionManager(models.Manager):
    def get_queryset(self):
        return ImmutableMemberDeletionQuerySet(self.model, using=self._db)


class MemberDeletionRecord(models.Model):
    """
    Permanent, non-deletable record of every System Admin member deletion, archive,
    or personal-data purge. Cannot be edited or deleted via the UI or ORM.
    """

    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="member_deletion_records",
    )
    deleted_by_email = models.CharField(max_length=254, db_index=True)
    deleted_at = models.DateTimeField(default=timezone.now, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    reason = models.TextField()
    member_number = models.CharField(max_length=20, db_index=True)
    option_used = models.CharField(
        max_length=25,
        choices=MemberDeletionOption.choices,
        db_index=True,
    )
    records_kept_counts = models.JSONField(
        default=dict,
        blank=True,
        help_text="Itemized counts of financial & group records preserved (empty for hard delete).",
    )
    total_records_kept = models.PositiveIntegerField(default=0)
    linked_user_action = models.CharField(max_length=60, blank=True, default="")
    statement_exported_pdf = models.BooleanField(default=False)
    statement_exported_xlsx = models.BooleanField(default=False)

    objects = ImmutableMemberDeletionManager()

    class Meta:
        ordering = ["-deleted_at", "-id"]
        verbose_name = "Member Deletion Record"
        verbose_name_plural = "Member Deletion Records"

    def save(self, *args, **kwargs):
        from django.core.exceptions import PermissionDenied

        if self.pk is not None and not kwargs.get("force_insert", False):
            raise PermissionDenied("MemberDeletionRecord entries are permanent and cannot be modified.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied("MemberDeletionRecord entries are permanent and cannot be deleted.")

    def __str__(self) -> str:
        return (
            f"{self.member_number} [{self.get_option_used_display()}] by "
            f"{self.deleted_by_email} on {self.deleted_at:%Y-%m-%d %H:%M}"
        )
