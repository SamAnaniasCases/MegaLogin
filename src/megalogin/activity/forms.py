from __future__ import annotations

from django import forms

from megalogin.activity.calendar import SHARED_DAY, SHARED_ZONE


class ScheduleEditForm(forms.Form):
    def clean(self):
        data = super().clean() or {}
        if (
            self.data.get("preferred_day", str(SHARED_DAY)) != str(SHARED_DAY)
            or self.data.get("time_zone", SHARED_ZONE) != SHARED_ZONE
        ):
            raise forms.ValidationError(
                "The shared monthly date and time zone cannot be overridden."
            )
        data.update(preferred_day=SHARED_DAY, time_zone=SHARED_ZONE)
        return data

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


class ScheduleEnableConfirmForm(forms.Form):
    expected_revision = forms.IntegerField(
        required=False,
        widget=forms.HiddenInput(),
    )
