"""Custom User model supporting email/phone login, approval statuses, and G-10 constitutional roles."""

from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from django.db import models
from django.utils import timezone

from accounts.validators import normalize_phone_number, validate_phone_number


class UserRole(models.TextChoices):
    """Constitutional officers and system roles for G-10 Self Help Group."""

    CHAIRPERSON = "CHAIRPERSON", "Chairperson"
    SECRETARY = "SECRETARY", "Secretary"
    TREASURER = "TREASURER", "Treasurer"
    CHIEF_WHIP = "CHIEF_WHIP", "Chief Whip"
    AUDITOR = "AUDITOR", "Auditor"
    MEMBER = "MEMBER", "Member"
    SYSTEM_ADMIN = "SYSTEM_ADMIN", "System Admin"


class AccountStatus(models.TextChoices):
    """Lifecycle approval status governing login and active session access."""

    PENDING = "PENDING", "Pending Approval"
    ACTIVE = "ACTIVE", "Active"
    REJECTED = "REJECTED", "Rejected"
    SUSPENDED = "SUSPENDED", "Suspended"
    DEACTIVATED = "DEACTIVATED", "Deactivated"
    ARCHIVED = "ARCHIVED", "Archived"


class AccountApprovalAction(models.TextChoices):
    """Audit event types recorded in `AccountApprovalLog`."""

    REGISTERED = "REGISTERED", "Self-Registered (Pending)"
    CREATED = "CREATED", "Account Created (Pending)"
    APPROVED = "APPROVED", "Approved"
    REJECTED = "REJECTED", "Rejected"
    SUSPENDED = "SUSPENDED", "Suspended"
    REACTIVATED = "REACTIVATED", "Reactivated"
    DEACTIVATED = "DEACTIVATED", "Deactivated"
    ARCHIVED = "ARCHIVED", "Archived (Financial History Preserved)"
    RESTORED = "RESTORED", "Restored from Archive"
    ROLE_ASSIGNED = "ROLE_ASSIGNED", "Role / Member Linked"
    PASSWORD_RESET = "PASSWORD_RESET", "Admin Password Reset"
    FORCE_PASSWORD_CHANGE = "FORCE_PASSWORD_CHANGE", "Forced Password Change"
    RESET_LINK_SENT = "RESET_LINK_SENT", "Password Reset Link Sent"
    RESET_LINK_OPENED = "RESET_LINK_OPENED", "Password Reset Link Opened"
    RESET_LINK_USED = "RESET_LINK_USED", "Password Reset Link Used"
    RESET_LINK_INVALIDATED = "RESET_LINK_INVALIDATED", "Password Reset Links Invalidated"


class ResetLinkStatus(models.TextChoices):
    """Lifecycle state of an admin-issued single-use password reset link."""

    SENT = "SENT", "Sent"
    OPENED = "OPENED", "Opened"
    USED = "USED", "Used"
    EXPIRED = "EXPIRED", "Expired"
    INVALIDATED = "INVALIDATED", "Invalidated"


ACCOUNT_STATUS_MESSAGES: dict[str, str] = {
    AccountStatus.PENDING: "Your account is awaiting approval by the System Admin",
    AccountStatus.REJECTED: "Your account was rejected",
    AccountStatus.SUSPENDED: "Your account is suspended. Contact the admin.",
    AccountStatus.DEACTIVATED: "Your account has been deactivated. Contact the admin.",
    AccountStatus.ARCHIVED: "Your account has been archived. Contact the admin.",
}


class UserManager(BaseUserManager):
    """Custom manager for G-10 User using email as the primary identifier."""

    use_in_migrations = True

    def _create_user(self, email, phone_number, password, **extra_fields):
        if not email:
            raise ValueError("An email address is required.")
        if not phone_number:
            raise ValueError("A phone number is required.")

        normalized_email = self.normalize_email(email).lower()
        normalized_phone = normalize_phone_number(phone_number)

        status = extra_fields.setdefault("account_status", AccountStatus.PENDING)
        extra_fields["is_active"] = status == AccountStatus.ACTIVE

        user = self.model(
            email=normalized_email,
            phone_number=normalized_phone,
            **extra_fields,
        )
        user.set_password(password)
        user.full_clean()
        user.save(using=self._db)
        return user

    def create_user(self, email, phone_number, password=None, **extra_fields):
        """
        Create and save a regular G-10 user.

        Every newly created user starts as `PENDING` (unable to log in until approved
        by a System Admin) unless `account_status=AccountStatus.ACTIVE` is explicitly passed.
        """
        extra_fields.setdefault("role", UserRole.MEMBER)
        extra_fields.setdefault("is_staff", extra_fields["role"] == UserRole.SYSTEM_ADMIN)
        extra_fields.setdefault("is_superuser", False)
        extra_fields.setdefault("account_status", AccountStatus.PENDING)
        return self._create_user(email, phone_number, password, **extra_fields)

    def create_superuser(self, email, phone_number, password=None, **extra_fields):
        """Create and save a CLI System Admin superuser who starts immediately ACTIVE."""
        extra_fields.setdefault("role", UserRole.SYSTEM_ADMIN)
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields["account_status"] = AccountStatus.ACTIVE
        extra_fields["is_active"] = True
        extra_fields.setdefault("approved_at", timezone.now())

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")

        return self._create_user(email, phone_number, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    """
    Custom G-10 User model.

    Users authenticate with either their email address or Kenyan phone number
    via `accounts.backends.EmailOrPhoneBackend`, strictly requiring `account_status == ACTIVE`.
    """

    email = models.EmailField(
        unique=True,
        db_index=True,
        verbose_name="email address",
    )
    phone_number = models.CharField(
        max_length=20,
        unique=True,
        db_index=True,
        validators=[validate_phone_number],
        help_text="Kenyan mobile number (e.g. 0712345678 or +254712345678).",
    )
    first_name = models.CharField(max_length=150, blank=True)
    last_name = models.CharField(max_length=150, blank=True)
    id_number = models.CharField(
        max_length=20,
        blank=True,
        default="",
        db_index=True,
        verbose_name="National ID / Passport Number",
        help_text="Provided during registration for System Admin verification.",
    )
    role = models.CharField(
        max_length=20,
        choices=UserRole.choices,
        default=UserRole.MEMBER,
        db_index=True,
    )
    account_status = models.CharField(
        max_length=20,
        choices=AccountStatus.choices,
        default=AccountStatus.PENDING,
        db_index=True,
        help_text="Only ACTIVE accounts approved by a System Admin may log in.",
    )
    is_active = models.BooleanField(default=False)
    is_staff = models.BooleanField(
        default=False,
        help_text="Designates whether the user can access the Django admin site.",
    )
    must_change_password = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Require this user to set a new password upon next login.",
    )
    date_joined = models.DateTimeField(default=timezone.now)

    # Approval / Rejection / Status Audit Fields
    approved_by = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_user_accounts",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="rejected_user_accounts",
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)
    status_reason = models.TextField(blank=True)
    status_changed_at = models.DateTimeField(null=True, blank=True)
    status_changed_by = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="status_changed_user_accounts",
    )
    status_change_ip = models.GenericIPAddressField(null=True, blank=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["phone_number", "first_name", "last_name"]

    class Meta:
        ordering = ["first_name", "last_name", "email"]
        indexes = [
            models.Index(fields=["account_status", "-date_joined"]),
            models.Index(fields=["role", "account_status"]),
        ]
        verbose_name = "User"
        verbose_name_plural = "Users"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._orig_is_active = self.__dict__.get("is_active")
        self._orig_account_status = self.__dict__.get("account_status")

    def clean(self):
        super().clean()
        if self.email:
            self.email = self.__class__.objects.normalize_email(self.email).lower()
        if self.phone_number:
            self.phone_number = normalize_phone_number(self.phone_number)
        if self.id_number:
            self.id_number = self.id_number.strip()

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.__class__.objects.normalize_email(self.email).lower()
        if self.phone_number:
            self.phone_number = normalize_phone_number(self.phone_number)
        if self.id_number:
            self.id_number = self.id_number.strip()
        if self.role == UserRole.SYSTEM_ADMIN or self.is_superuser:
            self.is_staff = True
        # If an existing ACTIVE user had `is_active` explicitly flipped to False without touching `account_status`,
        # automatically treat it as DEACTIVATED so Django's standard `is_active = False` remains honored.
        if (
            self.pk is not None
            and self._orig_is_active is True
            and self.is_active is False
            and self.account_status == AccountStatus.ACTIVE
            and self._orig_account_status == AccountStatus.ACTIVE
        ):
            self.account_status = AccountStatus.DEACTIVATED
        # Keep Django's `is_active` strictly synchronized with `account_status == ACTIVE`
        self.is_active = self.account_status == AccountStatus.ACTIVE
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            uf = set(update_fields)
            if "account_status" in uf or "is_active" in uf:
                kwargs["update_fields"] = list(uf | {"is_active", "account_status"})
        super().save(*args, **kwargs)
        self._orig_is_active = self.is_active
        self._orig_account_status = self.account_status

    def get_full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    def get_short_name(self) -> str:
        return self.first_name or self.email

    @property
    def display_name(self) -> str:
        return self.get_full_name() or self.email

    @property
    def is_account_active(self) -> bool:
        return self.account_status == AccountStatus.ACTIVE and self.is_active

    @property
    def status_badge_class(self) -> str:
        return {
            AccountStatus.PENDING: "warning text-dark",
            AccountStatus.ACTIVE: "success",
            AccountStatus.REJECTED: "danger",
            AccountStatus.SUSPENDED: "danger",
            AccountStatus.DEACTIVATED: "secondary",
            AccountStatus.ARCHIVED: "dark",
        }.get(self.account_status, "secondary")

    def get_login_blocked_message(self) -> str:
        base = ACCOUNT_STATUS_MESSAGES.get(
            self.account_status,
            "Your account is not active. Please contact the System Admin.",
        )
        if self.account_status == AccountStatus.REJECTED and self.rejection_reason:
            return f"{base}: {self.rejection_reason}"
        return base

    # Role convenience checks
    @property
    def is_chairperson(self) -> bool:
        return self.role == UserRole.CHAIRPERSON

    @property
    def is_secretary(self) -> bool:
        return self.role == UserRole.SECRETARY

    @property
    def is_treasurer(self) -> bool:
        return self.role == UserRole.TREASURER

    @property
    def is_chief_whip(self) -> bool:
        return self.role == UserRole.CHIEF_WHIP

    @property
    def is_auditor(self) -> bool:
        return self.role == UserRole.AUDITOR

    @property
    def is_member_role(self) -> bool:
        return self.role == UserRole.MEMBER

    @property
    def is_system_admin(self) -> bool:
        return self.role == UserRole.SYSTEM_ADMIN

    def __str__(self) -> str:
        name = self.get_full_name()
        return f"{name} ({self.get_role_display()})" if name else f"{self.email} ({self.get_role_display()})"


class AccountApprovalLog(models.Model):
    """Full audit trail of every registration, approval, rejection, suspension & admin action."""

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="approval_history",
    )
    action = models.CharField(
        max_length=30,
        choices=AccountApprovalAction.choices,
        db_index=True,
    )
    from_status = models.CharField(
        max_length=20,
        choices=AccountStatus.choices,
        blank=True,
    )
    to_status = models.CharField(
        max_length=20,
        choices=AccountStatus.choices,
        blank=True,
    )
    performed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="performed_account_approvals",
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    reason = models.TextField(blank=True)
    assigned_role = models.CharField(max_length=20, blank=True)
    linked_member_ref = models.CharField(max_length=120, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
        ]
        verbose_name = "Account Approval Audit Entry"
        verbose_name_plural = "Account Approval Audit Entries"

    def __str__(self) -> str:
        return f"{self.user.email} | {self.get_action_display()} ({self.created_at:%Y-%m-%d %H:%M})"


class AdminPasswordResetLink(models.Model):
    """
    Secure, single-use, time-limited password reset link issued by a System Admin.

    Only the SHA-256 hash of the cryptographically random token is stored in the database;
    the raw token is shown once to the System Admin for copy/WhatsApp sharing and sent
    via email (and SMS if configured). The admin never sees or sets the user's password.
    """

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="admin_reset_links",
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="issued_reset_links",
    )
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    status = models.CharField(
        max_length=20,
        choices=ResetLinkStatus.choices,
        default=ResetLinkStatus.SENT,
        db_index=True,
    )
    expires_at = models.DateTimeField(db_index=True)
    sent_via_email = models.BooleanField(default=False)
    sent_via_sms = models.BooleanField(default=False)
    opened_at = models.DateTimeField(null=True, blank=True)
    used_at = models.DateTimeField(null=True, blank=True)
    invalidated_at = models.DateTimeField(null=True, blank=True)
    created_ip = models.GenericIPAddressField(null=True, blank=True)
    used_ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["user", "status", "-created_at"]),
        ]
        verbose_name = "Admin Password Reset Link"
        verbose_name_plural = "Admin Password Reset Links"

    @property
    def effective_status(self) -> str:
        if self.status in {ResetLinkStatus.SENT, ResetLinkStatus.OPENED} and timezone.now() > self.expires_at:
            return ResetLinkStatus.EXPIRED
        return self.status

    @property
    def effective_status_display(self) -> str:
        return dict(ResetLinkStatus.choices).get(self.effective_status, self.effective_status)

    @property
    def status_badge_class(self) -> str:
        return {
            ResetLinkStatus.SENT: "primary",
            ResetLinkStatus.OPENED: "info text-dark",
            ResetLinkStatus.USED: "success",
            ResetLinkStatus.EXPIRED: "secondary",
            ResetLinkStatus.INVALIDATED: "warning text-dark",
        }.get(self.effective_status, "secondary")

    @property
    def is_usable(self) -> bool:
        return (
            self.status in {ResetLinkStatus.SENT, ResetLinkStatus.OPENED}
            and timezone.now() <= self.expires_at
            and self.user.account_status == AccountStatus.ACTIVE
        )

    def __str__(self) -> str:
        return f"ResetLink({self.user.email}, {self.effective_status}, exp={self.expires_at:%Y-%m-%d %H:%M})"
