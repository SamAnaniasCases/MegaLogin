from __future__ import annotations

import uuid
from typing import cast

from django.contrib.auth.base_user import AbstractBaseUser
from django.http import Http404, HttpRequest, HttpResponseBase
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from megalogin.accounts.decorators import no_store, owner_required
from megalogin.accounts.models import Owner
from megalogin.accounts.views import build_dashboard_context
from megalogin.mega.crypto import CredentialEncryptionConfigError
from megalogin.mega.forms import (
    MegaCredentialUpdateForm,
    MegaLinkCreateForm,
    MegaLinkRemoveForm,
)
from megalogin.mega.provider import LiveMegaDisabledError
from megalogin.mega.services import (
    AutomationUnavailableError,
    DuplicateMegaLinkError,
    EligibilityConfirmationRequiredError,
    MegaLinkNotFoundError,
    VerificationAlreadyInProgressError,
    create_mega_link,
    get_owner_mega_link,
    remove_mega_link,
    request_mega_link_verification,
    set_mega_automation_enabled,
    update_mega_link_credentials,
)

ENCRYPTION_CONFIG_ERROR_MESSAGE = (
    "Credential encryption is not configured properly. No changes were saved."
)


def _require_owner() -> Owner:
    owner = Owner.get_current()
    if owner is None:
        raise Http404("Owner not found.")
    return owner


@no_store
@owner_required
@require_http_methods(["GET", "POST"])
def link_create_view(request: HttpRequest) -> HttpResponseBase:
    owner = _require_owner()
    status_code = 200

    if request.method == "POST":
        form = MegaLinkCreateForm(data=request.POST)
        if form.is_valid():
            try:
                create_mega_link(
                    owner,
                    account_identifier=form.cleaned_data["account_identifier"],
                    password=form.cleaned_data["mega_password"],
                    eligibility_confirmed=form.cleaned_data["eligibility_confirmed"],
                )
            except DuplicateMegaLinkError:
                form.add_error(None, "This MEGA account is already linked.")
                status_code = 409
            except CredentialEncryptionConfigError:
                form.add_error(None, ENCRYPTION_CONFIG_ERROR_MESSAGE)
                status_code = 503
            except (EligibilityConfirmationRequiredError, ValueError) as exc:
                form.add_error(None, str(exc))
            else:
                return redirect(f"{reverse('dashboard')}?mega=linked")
    else:
        form = MegaLinkCreateForm()

    return render(
        request,
        "mega/link_create.html",
        {"form": form},
        status=status_code,
    )


@no_store
@owner_required
@require_http_methods(["GET", "POST"])
def link_credentials_view(
    request: HttpRequest,
    link_id: uuid.UUID,
) -> HttpResponseBase:
    owner = _require_owner()
    try:
        link = get_owner_mega_link(owner, link_id=link_id)
    except MegaLinkNotFoundError as exc:
        raise Http404("Linked MEGA account was not found.") from exc

    user = cast(AbstractBaseUser, request.user)
    status_code = 200

    if request.method == "POST":
        form = MegaCredentialUpdateForm(user=user, data=request.POST)
        if form.is_valid():
            try:
                update_mega_link_credentials(
                    owner,
                    link_id=link.pk,
                    new_password=form.cleaned_data["new_mega_password"],
                )
            except MegaLinkNotFoundError as exc:
                raise Http404("Linked MEGA account was not found.") from exc
            except CredentialEncryptionConfigError:
                form.add_error(None, ENCRYPTION_CONFIG_ERROR_MESSAGE)
                status_code = 503
            except ValueError as exc:
                form.add_error(None, str(exc))
            else:
                return redirect(f"{reverse('dashboard')}?mega=credentials_updated")
    else:
        form = MegaCredentialUpdateForm(user=user)

    return render(
        request,
        "mega/credentials_update.html",
        {"form": form, "link": link},
        status=status_code,
    )


@no_store
@owner_required
@require_http_methods(["GET", "POST"])
def link_remove_view(
    request: HttpRequest,
    link_id: uuid.UUID,
) -> HttpResponseBase:
    owner = _require_owner()
    try:
        link = get_owner_mega_link(owner, link_id=link_id)
    except MegaLinkNotFoundError as exc:
        raise Http404("Linked MEGA account was not found.") from exc

    user = cast(AbstractBaseUser, request.user)

    if request.method == "POST":
        form = MegaLinkRemoveForm(user=user, data=request.POST)
        if form.is_valid():
            try:
                remove_mega_link(owner, link_id=link.pk)
            except MegaLinkNotFoundError as exc:
                raise Http404("Linked MEGA account was not found.") from exc
            return redirect(f"{reverse('dashboard')}?mega=removed")
    else:
        form = MegaLinkRemoveForm(user=user)

    return render(
        request,
        "mega/link_remove.html",
        {"form": form, "link": link},
    )


@no_store
@owner_required
@require_POST
def link_automation_view(
    request: HttpRequest,
    link_id: uuid.UUID,
) -> HttpResponseBase:
    owner = _require_owner()
    try:
        link = get_owner_mega_link(owner, link_id=link_id)
    except MegaLinkNotFoundError as exc:
        raise Http404("Linked MEGA account was not found.") from exc

    action = request.POST.get("action", "")
    if action == "disable":
        try:
            set_mega_automation_enabled(owner, link_id=link.pk, enabled=False)
        except MegaLinkNotFoundError as exc:
            raise Http404("Linked MEGA account was not found.") from exc
        return redirect(f"{reverse('dashboard')}?mega=automation_disabled")

    try:
        set_mega_automation_enabled(owner, link_id=link.pk, enabled=True)
    except MegaLinkNotFoundError as exc:
        raise Http404("Linked MEGA account was not found.") from exc
    except (AutomationUnavailableError, LiveMegaDisabledError) as exc:
        return render(
            request,
            "accounts/dashboard.html",
            build_dashboard_context(
                request,
                owner=owner,
                automation_error=str(exc),
            ),
            status=409,
        )

    return redirect(f"{reverse('dashboard')}?mega=schedule_enabled")


@no_store
@owner_required
@require_POST
def link_verify_view(
    request: HttpRequest,
    link_id: uuid.UUID,
) -> HttpResponseBase:
    owner = _require_owner()
    try:
        request_mega_link_verification(
            owner, link_id=link_id, retry_proof=request.POST.get("retry_proof")
        )
    except MegaLinkNotFoundError as exc:
        raise Http404("Linked MEGA account was not found.") from exc
    except VerificationAlreadyInProgressError as exc:
        return render(
            request,
            "accounts/dashboard.html",
            build_dashboard_context(
                request,
                owner=owner,
                verification_error=str(exc),
            ),
            status=409,
        )

    return redirect(f"{reverse('dashboard')}?mega=verification_queued")
