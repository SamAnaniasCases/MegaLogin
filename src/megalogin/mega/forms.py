from __future__ import annotations

from typing import Any

from django import forms
from django.contrib.auth.base_user import AbstractBaseUser


class MegaLinkCreateForm(forms.Form):
    account_identifier = forms.EmailField(
        label="MEGA account email",
        max_length=254,
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "autocomplete": "off",
            }
        ),
    )
    mega_password = forms.CharField(
        label="MEGA password",
        strip=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={
                "class": "form-control",
                "autocomplete": "new-password",
            },
        ),
    )
    eligibility_confirmed = forms.BooleanField(
        label="I confirm this is my own eligible personal MEGA account.",
        required=True,
        widget=forms.CheckboxInput(
            attrs={
                "class": "form-check-input",
            }
        ),
    )


class MegaCredentialUpdateForm(forms.Form):
    current_owner_password = forms.CharField(
        label="Current MegaLogin password",
        strip=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={
                "class": "form-control",
                "autocomplete": "current-password",
            },
        ),
    )
    new_mega_password = forms.CharField(
        label="New MEGA password",
        strip=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={
                "class": "form-control",
                "autocomplete": "new-password",
            },
        ),
    )

    def __init__(
        self,
        user: AbstractBaseUser,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_current_owner_password(self) -> str:
        password = self.cleaned_data["current_owner_password"]
        if not self.user.check_password(password):
            raise forms.ValidationError("Current MegaLogin password is incorrect.")
        return password


class MegaLinkRemoveForm(forms.Form):
    current_owner_password = forms.CharField(
        label="Current MegaLogin password",
        strip=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={
                "class": "form-control",
                "autocomplete": "current-password",
            },
        ),
    )

    def __init__(
        self,
        user: AbstractBaseUser,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_current_owner_password(self) -> str:
        password = self.cleaned_data["current_owner_password"]
        if not self.user.check_password(password):
            raise forms.ValidationError("Current MegaLogin password is incorrect.")
        return password
