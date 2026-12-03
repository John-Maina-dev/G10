"""Forms for enacting versioned 2/3 constitutional setting amendments."""

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.constants import ConstitutionKey
from core.models import (
    ConstitutionSetting,
    check_two_thirds_majority,
    minimum_two_thirds_votes,
    parse_and_validate_setting_value,
)
from core.services import get_int_setting


class ConstitutionAmendmentForm(forms.Form):
    """
    Records a constitutionally approved amendment to a `ConstitutionSetting`.

    Enforces value typing (`Decimal` for amounts/rates, `int` for counts),
    non-identical value change, and the strict 2/3 general-meeting majority rule.
    """

    new_value = forms.CharField(
        label="New Constitutional Value",
        max_length=255,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    meeting_reference = forms.CharField(
        label="General Meeting / AGM Reference",
        max_length=200,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "e.g. AGM 2026 (22 Nov 2026) — Minute 5.2",
            }
        ),
    )
    amendment_date = forms.DateField(
        label="Date of Amendment Meeting",
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    total_eligible_members = forms.IntegerField(
        label="Total Eligible Voting Members",
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "1"}),
    )
    votes_in_favor = forms.IntegerField(
        label="Votes In Favor (must meet 2/3 majority)",
        min_value=0,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
    )
    votes_against = forms.IntegerField(
        label="Votes Against",
        min_value=0,
        initial=0,
        required=False,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
    )
    votes_abstained = forms.IntegerField(
        label="Abstentions",
        min_value=0,
        initial=0,
        required=False,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "0"}),
    )
    approver_names = forms.CharField(
        label="Approving Officers / Resolution Signatories",
        max_length=255,
        required=False,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "e.g. Chairperson & Secretary (Resolution #2026-04)",
            }
        ),
    )
    registrar_approved = forms.BooleanField(
        label="Registrar of Societies Approval Received",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    registrar_reference = forms.CharField(
        label="Registrar Reference No.",
        max_length=100,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Optional filing/approval reference"}
        ),
    )
    registrar_approval_date = forms.DateField(
        label="Registrar Approval Date",
        required=False,
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    reason = forms.CharField(
        label="Amendment Rationale & Summary",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": "Summarize the resolution passed at the general meeting.",
            }
        ),
    )

    def __init__(self, *args, setting: ConstitutionSetting, **kwargs):
        self.setting = setting
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.fields["new_value"].initial = setting.raw_value
            self.fields["total_eligible_members"].initial = get_int_setting(
                ConstitutionKey.MAX_MEMBER_LIMIT
            )

    def clean_new_value(self):
        raw = self.cleaned_data.get("new_value", "")
        canonical = parse_and_validate_setting_value(self.setting.value_type, raw)
        if canonical == self.setting.raw_value:
            raise ValidationError(
                "Enter a value different from the current active setting value."
            )
        return canonical

    def clean(self):
        cleaned = super().clean()
        eligible = cleaned.get("total_eligible_members")
        in_favor = cleaned.get("votes_in_favor")
        against = cleaned.get("votes_against") or 0
        abstained = cleaned.get("votes_abstained") or 0
        cleaned["votes_against"] = against
        cleaned["votes_abstained"] = abstained

        if eligible is not None and in_favor is not None:
            if (in_favor + against + abstained) > eligible:
                raise ValidationError(
                    "Total votes cast (favor + against + abstained) cannot exceed total eligible members."
                )
            if not check_two_thirds_majority(in_favor, eligible):
                min_votes = minimum_two_thirds_votes(eligible)
                self.add_error(
                    "votes_in_favor",
                    (
                        f"Constitutional amendments require at least a 2/3 majority "
                        f"({min_votes} of {eligible} members). Received {in_favor}."
                    ),
                )

        if cleaned.get("registrar_approval_date") and not cleaned.get("registrar_approved"):
            self.add_error(
                "registrar_approved",
                "Check 'Registrar of Societies Approval Received' when specifying an approval date.",
            )

        return cleaned

