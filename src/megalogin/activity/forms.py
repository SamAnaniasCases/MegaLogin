from __future__ import annotations

from django import forms

from megalogin.activity.calendar import (
    InvalidScheduleInputError,
    list_selectable_timezones,
    validate_iana_timezone,
    validate_preferred_day,
)


def _timezone_choices() -> list[tuple[str, str]]:
    return [(tz, tz) for tz in list_selectable_timezones()]


class ScheduleEditForm(forms.Form):
    preferred_day = forms.IntegerField(
        label="Preferred day of month (1-31)",
        min_value=1,
        max_value=31,
        widget=forms.NumberInput(
            attrs={
                "class": "form-control",
                "min": "1",
                "max": "31",
            }
        ),
    )
    time_zone = forms.ChoiceField(
        label="Time zone (IANA)",
        choices=_timezone_choices(),
        error_messages={"invalid_choice": "Select a valid IANA time zone."},
        widget=forms.Select(
            attrs={
                "class": "form-select",
            }
        ),
    )
    enable_now = forms.BooleanField(
        label="Enable simulated monthly schedule now",
        required=False,
        widget=forms.CheckboxInput(
            attrs={
                "class": "form-check-input",
            }
        ),
    )
    expected_revision = forms.IntegerField(
        required=False,
        widget=forms.HiddenInput(),
    )

    def clean_preferred_day(self) -> int:
        day = self.cleaned_data["preferred_day"]
        try:
            return validate_preferred_day(day)
        except InvalidScheduleInputError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean_time_zone(self) -> str:
        tz_name = str(self.cleaned_data["time_zone"])
        try:
            return validate_iana_timezone(tz_name)
        except InvalidScheduleInputError as exc:
            raise forms.ValidationError(str(exc)) from exc


class ScheduleEnableConfirmForm(forms.Form):
    expected_revision = forms.IntegerField(
        required=False,
        widget=forms.HiddenInput(),
    )
