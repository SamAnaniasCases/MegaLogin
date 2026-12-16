from __future__ import annotations

import uuid
from typing import Any, TypeVar

from django import forms
from django.conf import settings
from django.http import (
    Http404,
    HttpRequest,
    HttpResponseBadRequest,
    HttpResponseBase,
    HttpResponseNotFound,
    QueryDict,
)
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from megalogin.accounts.decorators import no_store, owner_required
from megalogin.accounts.models import Owner
from megalogin.accounts.views import (
    build_dashboard_context,
    build_link_entries,
    format_schedule_instant,
    manual_backup_summary,
)
from megalogin.activity import history
from megalogin.activity.calendar import InvalidScheduleInputError
from megalogin.activity.forms import ScheduleEditForm, ScheduleEnableConfirmForm
from megalogin.activity.models import Schedule
from megalogin.activity.services import (
    ManualTestAlreadyInProgressError,
    ManualTestBlockedError,
    ScheduleEnablementBlockedError,
    ScheduleNotConfiguredError,
    SchedulePreview,
    ScheduleRevisionConflictError,
    disable_mega_link_schedule,
    enable_mega_link_schedule,
    get_owner_link_schedule,
    preview_mega_link_schedule,
    request_manual_mega_test,
    save_mega_link_schedule,
)
from megalogin.mega.models import MegaLink
from megalogin.mega.provider import LiveMegaDisabledError
from megalogin.mega.services import (
    MegaLinkNotFoundError,
    dashboard_rows_for_links,
    get_owner_mega_link,
)

_FormT = TypeVar("_FormT", bound=forms.Form)

_ROLLOVER_NOTES: dict[str, str] = {
    "shared_start_passed": "This month’s shared start has already passed. Participation starts next month.",
    "proposed_date_passed_next_available_day": (
        "This month's preferred day has already passed with no monthly attempt yet, "
        "so the next run is scheduled for the next available day this month."
    ),
    "no_remaining_day_this_month_next_month": (
        "No days remain in the current month after today's slot, so the run "
        "rolls over to next month's preferred day."
    ),
    "current_month_already_attempted": (
        "The current month already has a scheduled attempt (or run in progress), "
        "so this change rolls over to next month without creating a second "
        "attempt this month."
    ),
}


def _require_owner() -> Owner:
    owner = Owner.get_current()
    if owner is None:
        raise Http404("Owner not found.")
    return owner


def _paused_schedule_response(request: HttpRequest) -> HttpResponseBase:
    if request.method == "GET":
        return redirect("dashboard")
    return render(
        request,
        "accounts/dashboard.html",
        build_dashboard_context(
            request,
            automation_error="Schedule changes are unavailable while monthly automation is paused.",
        ),
        status=409,
    )


@no_store
@owner_required
@require_GET
def activity_history_view(request: HttpRequest) -> HttpResponseBase:
    bad_request = HttpResponseBadRequest(
        "Invalid activity filters.", content_type="text/plain"
    )
    raw_query = request.META.get("QUERY_STRING", "")
    if len(raw_query) > 1024 or raw_query.count("&") > 3:
        return bad_request
    filters = request.GET
    if any(
        name not in {"link", "kind", "attention", "cursor"} or len(values) != 1
        for name, values in filters.lists()
    ):
        return bad_request
    if "attention" in filters and filters["attention"] != "1":
        return bad_request
    kind = filters.get("kind") or None
    attention = "attention" in filters
    raw_id = filters.get("link", "")
    missing = HttpResponseNotFound("Account not found.", content_type="text/plain")
    try:
        link_id = uuid.UUID(raw_id) if raw_id else None
    except ValueError:
        return missing
    if link_id and str(link_id) != raw_id.lower():
        return missing
    now = history.read_now()
    try:
        page = history.activity_page(
            _require_owner(),
            link_id=link_id,
            kind=kind,
            attention=attention,
            cursor=filters.get("cursor"),
            now_utc=now,
        )
    except MegaLink.DoesNotExist:
        return missing
    except ValueError:
        return bad_request
    rows = dashboard_rows_for_links(
        [summary.link for summary in page.summaries], now_utc=now
    )
    return render(
        request,
        "activity/history.html",
        {
            "page": page,
            "current_entries": build_link_entries(rows, now_utc=now),
            "selected_link": link_id,
            "kind": kind,
            "attention": attention,
            "filtered": bool(kind or attention or "cursor" in filters),
        },
    )


def _build_preview_context(
    preview: SchedulePreview,
    *,
    enable_now_requested: bool = False,
) -> dict[str, Any]:
    slot = preview.slot
    local_with_offset, utc_text = format_schedule_instant(
        slot.utc_datetime,
        slot.time_zone,
    )
    clamping_note = ""
    if slot.clamped_from_day is not None:
        clamping_note = (
            f"Preferred day {slot.clamped_from_day} does not exist in "
            f"{slot.effective_local_period}; this month's run is clamped to "
            f"{slot.local_date.isoformat()}."
        )

    dst_note = ""
    if slot.dst_adjustment == "skipped_next_valid":
        dst_note = (
            f"Daylight saving time skips the target local time on "
            f"{slot.local_date.isoformat()} in {slot.time_zone}; adjusted to the "
            f"next valid local time ({slot.local_datetime.strftime('%H:%M')})."
        )
    elif slot.dst_adjustment == "repeated_first_occurrence":
        dst_note = (
            f"Daylight saving time repeats this local time on "
            f"{slot.local_date.isoformat()} in {slot.time_zone}; using the first "
            f"occurrence ({slot.local_datetime.strftime('%H:%M')})."
        )

    return {
        "preferred_day": preview.preferred_day,
        "time_zone": preview.time_zone,
        "local_datetime_text": local_with_offset,
        "utc_datetime_text": utc_text,
        "effective_local_period": slot.effective_local_period,
        "clamping_note": clamping_note,
        "dst_note": dst_note,
        "rollover_note": _ROLLOVER_NOTES.get(slot.reason, ""),
        "can_enable": preview.can_enable,
        "enable_blocked_reason": preview.enable_blocked_reason,
        "enable_now_requested": enable_now_requested,
        "is_simulated_mode": preview.is_simulated_mode,
    }


def _build_current_schedule_summary(schedule: Schedule | None) -> dict[str, Any] | None:
    if schedule is None:
        return None
    if schedule.is_enabled and schedule.next_due_at is not None:
        local_due, utc_due = format_schedule_instant(
            schedule.next_due_at,
            schedule.time_zone,
        )
        status_label = "Scheduled (simulated)"
        next_run_text = f"{local_due} · {utc_due}"
    else:
        status_label = "Paused — next run unavailable"
        next_run_text = "Unavailable while paused"

    if schedule.last_successful_scheduled_run_at is None:
        last_run_text = "None yet"
    else:
        local_last, utc_last = format_schedule_instant(
            schedule.last_successful_scheduled_run_at,
            schedule.time_zone,
        )
        last_run_text = f"{local_last} · {utc_last}"

    return {
        "preferred_day": schedule.preferred_day,
        "time_zone": schedule.time_zone,
        "status_label": status_label,
        "next_run_text": next_run_text,
        "last_run_text": last_run_text,
        "is_enabled": schedule.is_enabled,
    }


def _get_schedule_or_404(
    owner: Owner,
    *,
    link_id: uuid.UUID,
) -> Schedule | None:
    try:
        return get_owner_link_schedule(owner, link_id=link_id)
    except MegaLinkNotFoundError as exc:
        raise Http404("Linked MEGA account was not found.") from exc


def _preview_for_link(
    owner: Owner,
    *,
    link_id: uuid.UUID,
    preferred_day: int,
    time_zone: str,
    enable_now_requested: bool,
) -> dict[str, Any]:
    try:
        preview_obj = preview_mega_link_schedule(
            owner,
            link_id=link_id,
            preferred_day=preferred_day,
            time_zone=time_zone,
        )
    except MegaLinkNotFoundError as exc:
        raise Http404("Linked MEGA account was not found.") from exc
    return _build_preview_context(
        preview_obj,
        enable_now_requested=enable_now_requested,
    )


def _rebind_form_with_revision(
    form_cls: type[_FormT],
    post_data: QueryDict,
    revision: int,
) -> _FormT:
    updated_data = post_data.copy()
    updated_data["expected_revision"] = str(revision)
    rebound = form_cls(data=updated_data)
    rebound.is_valid()
    return rebound


@no_store
@owner_required
@require_http_methods(["GET", "POST"])
def link_schedule_view(
    request: HttpRequest,
    link_id: uuid.UUID,
) -> HttpResponseBase:
    if settings.HOSTED_MANUAL_STAGE:
        return _paused_schedule_response(request)
    owner = _require_owner()
    try:
        link = get_owner_mega_link(owner, link_id=link_id)
        schedule = get_owner_link_schedule(owner, link_id=link.pk)
    except MegaLinkNotFoundError as exc:
        raise Http404("Linked MEGA account was not found.") from exc

    status_code = 200
    preview_context: dict[str, Any] | None = None

    if request.method == "POST":
        intent = request.POST.get("intent", "preview")
        form = ScheduleEditForm(data=request.POST)
        if form.is_valid():
            preferred_day = form.cleaned_data["preferred_day"]
            time_zone = form.cleaned_data["time_zone"]
            enable_now = bool(form.cleaned_data["enable_now"])
            expected_revision = form.cleaned_data["expected_revision"]

            if intent == "confirm":
                was_enabled = schedule is not None and schedule.is_enabled
                try:
                    _, saved_schedule = save_mega_link_schedule(
                        owner,
                        link_id=link.pk,
                        preferred_day=preferred_day,
                        time_zone=time_zone,
                        desired_enabled=enable_now,
                        expected_revision=expected_revision,
                    )
                except MegaLinkNotFoundError as exc:
                    raise Http404("Linked MEGA account was not found.") from exc
                except (
                    ScheduleEnablementBlockedError,
                    ScheduleRevisionConflictError,
                    LiveMegaDisabledError,
                ) as exc:
                    status_code = 409
                    schedule = _get_schedule_or_404(owner, link_id=link.pk)
                    if isinstance(exc, ScheduleRevisionConflictError):
                        form = _rebind_form_with_revision(
                            ScheduleEditForm,
                            request.POST,
                            0 if schedule is None else schedule.schedule_revision,
                        )
                    form.add_error(None, str(exc))
                    preview_context = _preview_for_link(
                        owner,
                        link_id=link.pk,
                        preferred_day=preferred_day,
                        time_zone=time_zone,
                        enable_now_requested=enable_now,
                    )
                except InvalidScheduleInputError as exc:
                    form.add_error(None, str(exc))
                else:
                    if was_enabled and not saved_schedule.is_enabled:
                        status_key = "schedule_disabled"
                    elif saved_schedule.is_enabled:
                        status_key = "schedule_enabled"
                    else:
                        status_key = "schedule_saved"
                    return redirect(f"{reverse('dashboard')}?mega={status_key}")
            else:
                preview_context = _preview_for_link(
                    owner,
                    link_id=link.pk,
                    preferred_day=preferred_day,
                    time_zone=time_zone,
                    enable_now_requested=enable_now,
                )
    else:
        if schedule is None:
            initial: dict[str, Any] = {
                "preferred_day": 1,
                "time_zone": "UTC",
                "enable_now": False,
                "expected_revision": 0,
            }
        else:
            initial = {
                "preferred_day": schedule.preferred_day,
                "time_zone": schedule.time_zone,
                "enable_now": schedule.is_enabled,
                "expected_revision": schedule.schedule_revision,
            }
        form = ScheduleEditForm(initial=initial)

    return render(
        request,
        "activity/schedule_edit.html",
        {
            "form": form,
            "link": link,
            "schedule": schedule,
            "current_schedule": _build_current_schedule_summary(schedule),
            "preview": preview_context,
        },
        status=status_code,
    )


@no_store
@owner_required
@require_http_methods(["GET", "POST"])
def link_schedule_enable_view(
    request: HttpRequest,
    link_id: uuid.UUID,
) -> HttpResponseBase:
    if settings.HOSTED_MANUAL_STAGE:
        return _paused_schedule_response(request)
    owner = _require_owner()
    try:
        link = get_owner_mega_link(owner, link_id=link_id)
        schedule = get_owner_link_schedule(owner, link_id=link.pk)
    except MegaLinkNotFoundError as exc:
        raise Http404("Linked MEGA account was not found.") from exc

    if request.method == "GET":
        if schedule is None:
            return redirect("mega_link_schedule", link_id=link.pk)
        form = ScheduleEnableConfirmForm(
            initial={"expected_revision": schedule.schedule_revision}
        )
        return render(
            request,
            "activity/schedule_enable.html",
            {
                "form": form,
                "link": link,
                "schedule": schedule,
                "preview": _preview_for_link(
                    owner,
                    link_id=link.pk,
                    preferred_day=schedule.preferred_day,
                    time_zone=schedule.time_zone,
                    enable_now_requested=True,
                ),
            },
        )

    status_code = 200
    form = ScheduleEnableConfirmForm(data=request.POST)
    if form.is_valid():
        try:
            enable_mega_link_schedule(
                owner,
                link_id=link.pk,
                expected_revision=form.cleaned_data["expected_revision"],
            )
        except MegaLinkNotFoundError as exc:
            raise Http404("Linked MEGA account was not found.") from exc
        except ScheduleNotConfiguredError as exc:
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
        except (
            ScheduleEnablementBlockedError,
            ScheduleRevisionConflictError,
            LiveMegaDisabledError,
        ) as exc:
            status_code = 409
            schedule = _get_schedule_or_404(owner, link_id=link.pk)
            if schedule is None:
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
            if isinstance(exc, ScheduleRevisionConflictError):
                form = _rebind_form_with_revision(
                    ScheduleEnableConfirmForm,
                    request.POST,
                    schedule.schedule_revision,
                )
            form.add_error(None, str(exc))
        else:
            return redirect(f"{reverse('dashboard')}?mega=schedule_enabled")

    if schedule is None:
        return redirect("mega_link_schedule", link_id=link.pk)

    return render(
        request,
        "activity/schedule_enable.html",
        {
            "form": form,
            "link": link,
            "schedule": schedule,
            "preview": _preview_for_link(
                owner,
                link_id=link.pk,
                preferred_day=schedule.preferred_day,
                time_zone=schedule.time_zone,
                enable_now_requested=True,
            ),
        },
        status=status_code,
    )


@no_store
@owner_required
@require_POST
def link_schedule_disable_view(
    request: HttpRequest,
    link_id: uuid.UUID,
) -> HttpResponseBase:
    owner = _require_owner()
    try:
        disable_mega_link_schedule(owner, link_id=link_id)
    except MegaLinkNotFoundError as exc:
        raise Http404("Linked MEGA account was not found.") from exc
    return redirect(f"{reverse('dashboard')}?mega=schedule_disabled")


@no_store
@owner_required
@require_POST
def link_manual_test_view(
    request: HttpRequest,
    link_id: uuid.UUID,
) -> HttpResponseBase:
    """Queue a simulated manual sign-in/sign-out test for one linked MEGA account."""
    owner = _require_owner()
    try:
        request_manual_mega_test(
            owner, link_id=link_id, retry_proof=request.POST.get("retry_proof")
        )
    except MegaLinkNotFoundError as exc:
        raise Http404("Linked MEGA account was not found.") from exc
    except (
        ManualTestBlockedError,
        ManualTestAlreadyInProgressError,
        LiveMegaDisabledError,
    ) as exc:
        return render(
            request,
            "accounts/dashboard.html",
            build_dashboard_context(
                request,
                owner=owner,
                manual_test_error=str(exc),
            ),
            status=409,
        )
    return redirect(f"{reverse('dashboard')}?mega=manual_test_queued")


@no_store
@owner_required
@require_http_methods(["GET", "POST"])
def calendar_transition(request: HttpRequest) -> HttpResponseBase:
    from django.utils import timezone

    from .calendar import next_shared_slot
    from .transition import confirm_transition, preview_transition

    if settings.HOSTED_MANUAL_STAGE:
        return _paused_schedule_response(request)
    owner = _require_owner()
    error = ""
    if request.method == "POST":
        try:
            complete = confirm_transition(owner, request.POST.get("confirmation", ""))
        except (ScheduleRevisionConflictError, LiveMegaDisabledError) as exc:
            error = str(exc)
        else:
            return redirect("dashboard" if complete else "calendar_transition")
    now = timezone.now()
    rows, confirmation = preview_transition(owner, now)
    return render(
        request,
        "activity/calendar_transition.html",
        {
            "rows": rows,
            "backlog": next((row for row in rows if row.more_elapsed), None),
            "confirmation": confirmation,
            "next": next_shared_slot(now_utc=now),
            "blocked": any(row.blocked for row in rows),
            "error": error,
        },
        status=409 if error else 200,
    )


@no_store
@owner_required
@require_GET
def backups(request: HttpRequest) -> HttpResponseBase:
    from django.utils import timezone

    from .backup_export import LIFETIME, PENDING_CLEANUP, expired
    from .models import BackupRequest

    now = timezone.now()
    groups = []
    for category in BackupRequest.CATEGORIES:
        requests = (
            BackupRequest.objects.filter(category=category)
            .only("requested_at", "status", "verified_at")
            .order_by("-requested_at", "-pk")
        )
        latest = requests.first()
        ttl = None if category == "monthly" else LIFETIME
        if (
            latest
            and ttl
            and latest.requested_at + ttl <= now
            and (not settings.HOSTED_MANUAL_STAGE or latest.status == "verified")
        ):
            latest.status = "expired"
        copies = list(requests.filter(status="verified").exclude(expired(now))[:3])
        groups.append(
            dict(
                category=category,
                latest=latest,
                available=len(copies),
                verified=max(
                    (row.verified_at for row in copies if row.verified_at is not None),
                    default=None,
                ),
                expiry=copies[-1].requested_at + ttl if copies and ttl else None,
                cleanup=requests.filter(PENDING_CLEANUP).exists(),
            )
        )
    return render(
        request,
        "activity/backups.html",
        {
            "groups": groups,
            "action": uuid.uuid4(),
            "manual_backups": manual_backup_summary(),
        },
    )


@no_store
@owner_required
@require_POST
def back_up_now(request: HttpRequest) -> HttpResponseBase:
    from .backup_requests import request_manual

    try:
        request_manual(uuid.UUID(request.POST.get("action", "")))
    except ValueError:
        return HttpResponseBadRequest("Unable to request this backup.")
    return redirect("backups")
