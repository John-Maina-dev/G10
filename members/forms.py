"""Forms for Member profiles and confidential Next of Kin nominations."""

from django import forms
from django.db.models import Q

from accounts.models import User
from members.models import Member, NextOfKin


class MemberForm(forms.ModelForm):
    """Create / edit form for a G-10 member profile including photo and signature."""

    class Meta:
        model = Member
        fields = (
            "member_number",
            "full_name",
            "id_number",
            "phone",
            "email",
            "date_joined",
            "membership_type",
            "status",
            "user",
            "photo",
            "signature",
        )
        widgets = {
            "member_number": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Leave blank to auto-generate (e.g. G10-001)",
                }
            ),
            "full_name": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Full legal name"}
            ),
            "id_number": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "National ID or Passport No."}
            ),
            "phone": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "e.g. 0712345678 or +254712345678"}
            ),
            "email": forms.EmailInput(
                attrs={"class": "form-control", "placeholder": "member@example.com"}
            ),
            "date_joined": forms.DateInput(
                attrs={"class": "form-control", "type": "date"}
            ),
            "membership_type": forms.Select(attrs={"class": "form-select"}),
            "status": forms.Select(attrs={"class": "form-select"}),
            "user": forms.Select(attrs={"class": "form-select"}),
            "photo": forms.ClearableFileInput(
                attrs={"class": "form-control", "accept": "image/*"}
            ),
            "signature": forms.ClearableFileInput(
                attrs={"class": "form-control", "accept": "image/*"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Restrict linkable login accounts to unlinked users (plus current linked user on edit).
        unlinked_filter = Q(member_profile__isnull=True)
        if self.instance and self.instance.pk and self.instance.user_id:
            unlinked_filter |= Q(pk=self.instance.user_id)
        self.fields["user"].queryset = User.objects.filter(unlinked_filter).order_by(
            "first_name", "last_name", "email"
        )
        self.fields["user"].required = False
        self.fields["user"].empty_label = "— Not linked to a login account —"
        if not (self.instance and self.instance.pk and self.instance.is_personal_data_purged):
            self.fields["id_number"].required = True
            self.fields["phone"].required = True
            self.fields["email"].required = True


class NextOfKinForm(forms.ModelForm):
    """Confidential Next of Kin nomination form (Secretary & own member only)."""

    class Meta:
        model = NextOfKin
        fields = (
            "full_name",
            "relationship",
            "id_number",
            "phone",
            "email",
            "address",
            "allocation_percentage",
            "is_primary",
            "is_trustee",
            "notes",
        )
        widgets = {
            "full_name": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Nominee full name"}
            ),
            "relationship": forms.Select(attrs={"class": "form-select"}),
            "id_number": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "National ID / Passport (optional)"}
            ),
            "phone": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "e.g. 0712345678"}
            ),
            "email": forms.EmailInput(
                attrs={"class": "form-control", "placeholder": "nominee@example.com (optional)"}
            ),
            "address": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Postal or residential address"}
            ),
            "allocation_percentage": forms.NumberInput(
                attrs={"class": "form-control", "step": "0.01", "min": "0.01", "max": "100.00"}
            ),
            "is_primary": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_trustee": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "notes": forms.Textarea(
                attrs={"class": "form-control", "rows": 3, "placeholder": "Confidential instructions"}
            ),
        }

    def __init__(self, *args, member: Member | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        if member is not None:
            self.instance.member = member

