"""Forms for email/phone authentication, self-registration, approvals, password reset & user management."""

import re

from django import forms
from django.contrib.auth import authenticate, password_validation
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordResetForm,
    SetPasswordForm,
    UserChangeForm,
    UserCreationForm,
)
from django.core.exceptions import ValidationError
from django.db.models import Q

from accounts.models import AccountStatus, User, UserRole
from accounts.validators import normalize_phone_number, validate_phone_number
from core.validators import validate_national_id_number, validate_no_script_injection
from members.models import Member


def validate_dynamic_password_strength(password: str, user=None) -> None:
    """Enforce dynamic password rules configured in System Settings plus Django validators."""
    min_len = 8
    req_upper = True
    req_digit = True
    req_special = False
    try:
        from core.system_settings_services import get_system_settings

        sys_cfg = get_system_settings()
        min_len = max(6, int(sys_cfg.password_min_length or 8))
        req_upper = bool(sys_cfg.password_require_uppercase)
        req_digit = bool(sys_cfg.password_require_digit)
        req_special = bool(sys_cfg.password_require_special)
    except Exception:
        pass

    errors: list[str] = []
    if len(password or "") < min_len:
        errors.append(f"Password must be at least {min_len} characters long.")
    if req_upper and not re.search(r"[A-Z]", password or ""):
        errors.append("Password must include at least one uppercase letter.")
    if req_digit and not re.search(r"\d", password or ""):
        errors.append("Password must include at least one number.")
    if req_special and not re.search(r"[^A-Za-z0-9]", password or ""):
        errors.append("Password must include at least one special character.")
    if errors:
        raise ValidationError(errors)

    password_validation.validate_password(password, user=user)


class EmailOrPhoneAuthenticationForm(AuthenticationForm):
    """
    Login form accepting either an email address or a Kenyan phone number.

    Displays clear, friendly messages when a valid user's account is PENDING,
    REJECTED, SUSPENDED, or DEACTIVATED instead of silently showing an opaque error.
    """

    username = forms.CharField(
        label="Email or Phone Number",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "e.g. member@g10.or.ke or 0712345678",
                "autocomplete": "username",
                "autofocus": True,
            }
        ),
    )
    password = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Enter your password",
                "autocomplete": "current-password",
            }
        ),
    )

    error_messages = {
        "invalid_login": (
            "Please enter a valid email address or phone number and password."
        ),
        "inactive": "Your account is awaiting approval by the System Admin",
    }

    def _lookup_user(self, identifier: str) -> User | None:
        ident = (identifier or "").strip()
        if not ident:
            return None
        try:
            if "@" in ident:
                return User.objects.get(email__iexact=ident)
            return User.objects.get(phone_number=normalize_phone_number(ident))
        except (User.DoesNotExist, ValidationError):
            return None

    def clean(self):
        username = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")

        if username is not None and password:
            self.user_cache = authenticate(
                self.request, username=username, password=password
            )
            if self.user_cache is None:
                # Check if the credentials match a non-ACTIVE account to return exact friendly message
                candidate = self._lookup_user(username)
                if (
                    candidate is not None
                    and candidate.check_password(password)
                    and candidate.account_status != AccountStatus.ACTIVE
                ):
                    raise ValidationError(
                        candidate.get_login_blocked_message(),
                        code=f"account_{candidate.account_status.lower()}",
                    )
                raise self.get_invalid_login_error()
            else:
                self.confirm_login_allowed(self.user_cache)

        return self.cleaned_data

    def confirm_login_allowed(self, user):
        if getattr(user, "account_status", None) != AccountStatus.ACTIVE or not user.is_active:
            raise ValidationError(
                user.get_login_blocked_message(),
                code=f"account_{getattr(user, 'account_status', 'inactive').lower()}",
            )


class SelfRegistrationForm(forms.Form):
    """Public self-registration form creating a PENDING user account awaiting System Admin approval."""

    full_name = forms.CharField(
        label="Full Name",
        max_length=200,
        validators=[validate_no_script_injection],
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "e.g. Jane Wanjiku Kamau",
                "autocomplete": "name",
            }
        ),
    )
    id_number = forms.CharField(
        label="National ID / Passport Number",
        max_length=20,
        validators=[validate_national_id_number],
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "e.g. 28451234",
            }
        ),
    )
    phone_number = forms.CharField(
        label="Phone Number",
        max_length=20,
        validators=[validate_phone_number],
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "e.g. 0712345678 or +254712345678",
                "autocomplete": "tel",
                "data-g10-phone": "1",
            }
        ),
    )
    email = forms.EmailField(
        label="Email Address",
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "placeholder": "e.g. jane@example.com",
                "autocomplete": "email",
            }
        ),
    )
    password1 = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Create a strong password",
                "autocomplete": "new-password",
            }
        ),
    )
    password2 = forms.CharField(
        label="Confirm Password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Re-enter your password",
                "autocomplete": "new-password",
            }
        ),
    )

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("An account with this email address already exists.")
        try:
            from core.system_settings_services import get_system_settings

            allowed_raw = (get_system_settings().allowed_email_domains or "").strip()
            if allowed_raw:
                allowed = [d.strip().lower().lstrip("@") for d in allowed_raw.split(",") if d.strip()]
                domain = email.split("@", 1)[-1].lower()
                if allowed and domain not in allowed:
                    raise ValidationError(
                        f"Registration is restricted to approved email domain(s): {', '.join(allowed)}."
                    )
        except ValidationError:
            raise
        except Exception:
            pass
        return email

    def clean_phone_number(self):
        phone = normalize_phone_number(self.cleaned_data.get("phone_number") or "")
        if User.objects.filter(phone_number=phone).exists():
            raise ValidationError("An account with this phone number already exists.")
        return phone

    def clean_password2(self):
        p1 = self.cleaned_data.get("password1")
        p2 = self.cleaned_data.get("password2")
        if p1 and p2 and p1 != p2:
            raise ValidationError("The two password fields do not match.")
        if p1:
            validate_dynamic_password_strength(p1)
        return p2


class CustomUserCreationForm(UserCreationForm):
    """System Admin form for creating a new G-10 User (starts as PENDING until approved)."""

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("email", "phone_number", "first_name", "last_name", "id_number", "role")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field_name, field in self.fields.items():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "form-check-input")
            elif isinstance(field.widget, forms.Select):
                field.widget.attrs.setdefault("class", "form-select")
            else:
                field.widget.attrs.setdefault("class", "form-control")

    def save(self, commit=True):
        user = super().save(commit=False)
        user.account_status = AccountStatus.PENDING
        user.is_active = False
        if commit:
            user.save()
        return user


class CustomUserChangeForm(UserChangeForm):
    """Django Admin form for editing an existing G-10 User."""

    class Meta(UserChangeForm.Meta):
        model = User
        fields = (
            "email",
            "phone_number",
            "first_name",
            "last_name",
            "id_number",
            "role",
            "account_status",
            "must_change_password",
            "is_active",
            "is_staff",
        )


class UserRoleUpdateForm(forms.ModelForm):
    """System Admin UI form for updating a user's details and role."""

    class Meta:
        model = User
        fields = ("first_name", "last_name", "id_number", "email", "phone_number", "role")
        widgets = {
            "first_name": forms.TextInput(attrs={"class": "form-control"}),
            "last_name": forms.TextInput(attrs={"class": "form-control"}),
            "id_number": forms.TextInput(attrs={"class": "form-control"}),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
            "phone_number": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "e.g. 0712345678 or +254712345678"}
            ),
            "role": forms.Select(attrs={"class": "form-select"}),
        }


class ApproveAssignRoleForm(forms.Form):
    """System Admin form to approve an applicant, assign a constitutional role & link a Member."""

    role = forms.ChoiceField(
        label="Assign Role",
        choices=UserRole.choices,
        initial=UserRole.MEMBER,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    member = forms.ModelChoiceField(
        label="Link to Existing Member Record (optional)",
        queryset=Member.objects.none(),
        required=False,
        empty_label="— Do not link a member yet —",
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    reason = forms.CharField(
        label="Approval Note (optional)",
        required=False,
        max_length=255,
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "placeholder": "e.g. Verified ID at monthly meeting"}
        ),
    )

    def __init__(self, *args, target_user: User | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        if target_user is not None:
            self.fields["role"].initial = target_user.role
            self.fields["member"].queryset = Member.objects.filter(
                Q(user__isnull=True) | Q(user=target_user)
            ).order_by("member_number")
            linked = getattr(target_user, "member_profile", None)
            if linked is not None:
                self.fields["member"].initial = linked.pk
        else:
            self.fields["member"].queryset = Member.objects.filter(user__isnull=True).order_by(
                "member_number"
            )


class RejectAccountForm(forms.Form):
    """System Admin rejection form with strictly required reason."""

    reason = forms.CharField(
        label="Rejection Reason",
        required=True,
        widget=forms.Textarea(
            attrs={
                "class": "form-control form-control-sm",
                "rows": 2,
                "placeholder": "Required: explain why this account application was rejected...",
                "required": True,
            }
        ),
    )

    def clean_reason(self):
        val = (self.cleaned_data.get("reason") or "").strip()
        if not val:
            raise ValidationError("Please provide a reason for rejecting this account.")
        return val


class AdminResetPasswordForm(forms.Form):
    """System Admin form to reset a user's password and enforce change on next login."""

    new_password1 = forms.CharField(
        label="New Temporary Password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={"class": "form-control form-control-sm", "autocomplete": "new-password"}
        ),
    )
    new_password2 = forms.CharField(
        label="Confirm Temporary Password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={"class": "form-control form-control-sm", "autocomplete": "new-password"}
        ),
    )
    force_change = forms.BooleanField(
        label="Force password change on next login",
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get("new_password1")
        p2 = cleaned.get("new_password2")
        if p1 and p2 and p1 != p2:
            self.add_error("new_password2", "The two password fields do not match.")
        elif p1:
            try:
                validate_dynamic_password_strength(p1)
            except ValidationError as exc:
                self.add_error("new_password1", exc)
        return cleaned


class ForcePasswordChangeForm(SetPasswordForm):
    """Password change form shown to users whose account has `must_change_password=True`."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-control")

    def clean(self):
        cleaned = super().clean()
        p2 = cleaned.get("new_password2")
        if p2 and not self.errors.get("new_password2"):
            try:
                validate_dynamic_password_strength(p2, user=self.user)
            except ValidationError as exc:
                self.add_error("new_password2", exc)
        return cleaned


class AdminResetLinkSetPasswordForm(forms.Form):
    """Self-service password set form for users opening an admin-issued single-use reset link."""

    new_password1 = forms.CharField(
        label="New Password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "autocomplete": "new-password",
                "placeholder": "Create a strong new password",
            }
        ),
    )
    new_password2 = forms.CharField(
        label="Confirm New Password",
        strip=False,
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "autocomplete": "new-password",
                "placeholder": "Re-enter your new password",
            }
        ),
    )

    def __init__(self, *args, target_user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.target_user = target_user

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get("new_password1")
        p2 = cleaned.get("new_password2")
        if p1 and p2 and p1 != p2:
            self.add_error("new_password2", "The two password fields do not match.")
        elif p1:
            try:
                validate_dynamic_password_strength(p1, user=self.target_user)
            except ValidationError as exc:
                self.add_error("new_password1", exc)
        return cleaned


class ActiveAccountPasswordResetForm(PasswordResetForm):
    """
    Forgot-password form that strictly respects `AccountStatus.ACTIVE`.

    PENDING, REJECTED, SUSPENDED, and DEACTIVATED accounts are excluded from
    password reset emails so blocked users cannot bypass approval via reset links.
    """

    email = forms.EmailField(
        label="Registered Email Address",
        max_length=254,
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "autocomplete": "email",
                "placeholder": "Enter your registered email address",
            }
        ),
    )

    def get_users(self, email):
        return User.objects.filter(
            email__iexact=email,
            is_active=True,
            account_status=AccountStatus.ACTIVE,
        )

    def send_mail(
        self,
        subject_template_name,
        email_template_name,
        context,
        from_email,
        to_email,
        html_email_template_name=None,
    ):
        from django.template import loader

        subject = loader.render_to_string(subject_template_name, context)
        subject = "".join(subject.splitlines())
        body = loader.render_to_string(email_template_name, context)
        try:
            from core.system_settings_services import send_email_with_system_settings

            send_email_with_system_settings(
                subject=subject,
                body=body,
                recipient_list=[to_email],
                fail_silently=True,
            )
        except Exception:
            super().send_mail(
                subject_template_name,
                email_template_name,
                context,
                from_email,
                to_email,
                html_email_template_name=html_email_template_name,
            )
