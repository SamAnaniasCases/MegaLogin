import calendar
import functools
import re
from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import MAXYEAR, MINYEAR, date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

SHARED_DAY = 23
SHARED_ZONE = "Asia/Manila"
DEFAULT_SCHEDULE_LOCAL_TIME = time(1)
LEGACY_LOCAL_TIME = time(9)

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)
_LOCAL_PERIOD_RE = re.compile(r"^[0-9]{4}-[0-9]{2}$")

DstAdjustment = Literal["none", "skipped_next_valid", "repeated_first_occurrence"]
ScheduleReason = Literal[
    "shared_start_passed",
    "scheduled_preferred_day",
    "proposed_date_passed_next_available_day",
    "no_remaining_day_this_month_next_month",
    "current_month_already_attempted",
]


class InvalidScheduleInputError(ValueError):
    """Raised when schedule configuration or evaluation inputs are invalid."""


@dataclass(frozen=True)
class ScheduledSlot:
    local_date: date
    local_datetime: datetime
    utc_datetime: datetime
    effective_local_period: str
    time_zone: str
    clamped_from_day: int | None
    dst_adjustment: DstAdjustment
    reason: ScheduleReason


def validate_preferred_day(preferred_day: int) -> int:
    """Validate that preferred_day is an integer in 1..31 (excluding bool)."""
    if (
        isinstance(preferred_day, bool)
        or not isinstance(preferred_day, int)
        or not 1 <= preferred_day <= 31
    ):
        raise InvalidScheduleInputError(
            "Preferred day must be an integer between 1 and 31."
        )
    return preferred_day


@functools.lru_cache(maxsize=1)
def _selectable_timezone_set() -> frozenset[str]:
    """Return the cached set of selectable IANA time zone names including UTC."""
    return frozenset(available_timezones()) | {"UTC"}


def validate_iana_timezone(time_zone: str) -> str:
    """Validate that time_zone is an exact, non-padded IANA time zone name."""
    if (
        not isinstance(time_zone, str)
        or not time_zone
        or time_zone.strip() != time_zone
    ):
        raise InvalidScheduleInputError(
            "Time zone must be a valid IANA time zone name."
        )
    if time_zone not in _selectable_timezone_set():
        raise InvalidScheduleInputError(
            "Time zone must be a valid IANA time zone name."
        )
    try:
        ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidScheduleInputError(
            "Time zone must be a valid IANA time zone name."
        ) from exc
    return time_zone


def list_selectable_timezones() -> tuple[str, ...]:
    """Return a sorted tuple of valid IANA time zones including UTC."""
    return tuple(sorted(_selectable_timezone_set()))


def _validate_year_month(year: int, month: int) -> tuple[int, int]:
    if (
        isinstance(year, bool)
        or not isinstance(year, int)
        or not MINYEAR <= year <= MAXYEAR
    ):
        raise InvalidScheduleInputError(
            f"Year must be an integer between {MINYEAR} and {MAXYEAR}."
        )
    if isinstance(month, bool) or not isinstance(month, int) or not 1 <= month <= 12:
        raise InvalidScheduleInputError("Month must be an integer between 1 and 12.")
    return year, month


def _validate_local_time(local_time: time) -> time:
    if not isinstance(local_time, time) or local_time.tzinfo is not None:
        raise InvalidScheduleInputError(
            "local_time must be a timezone-naive datetime.time."
        )
    return local_time


def _validate_now_utc(now_utc: datetime) -> datetime:
    if (
        not isinstance(now_utc, datetime)
        or now_utc.tzinfo is None
        or now_utc.utcoffset() is None
    ):
        raise InvalidScheduleInputError("now_utc must be a timezone-aware datetime.")
    return now_utc.astimezone(timezone.utc)


def _next_year_month(year: int, month: int) -> tuple[int, int]:
    if month == 12:
        if year >= MAXYEAR:
            raise InvalidScheduleInputError(
                f"Schedule year exceeds maximum supported year {MAXYEAR}."
            )
        return year + 1, 1
    return year, month + 1


def _parse_local_period(period: str) -> tuple[int, int]:
    if not isinstance(period, str) or not _LOCAL_PERIOD_RE.fullmatch(period):
        raise InvalidScheduleInputError(
            "after_local_period must use 'YYYY-MM' format with a valid month."
        )
    return _validate_year_month(int(period[:4]), int(period[5:7]))


def _resolve_date_slot(
    *,
    target_date: date,
    tz_name: str,
    tz: ZoneInfo,
    local_time: time,
    clamped_from_day: int | None,
    reason: ScheduleReason,
) -> ScheduledSlot:
    naive_target = datetime.combine(target_date, local_time)
    dt0 = datetime.combine(target_date, local_time, tzinfo=tz).replace(fold=0)
    dt1 = dt0.replace(fold=1)
    utc0 = dt0.astimezone(timezone.utc)
    rt0 = utc0.astimezone(tz)

    if rt0.replace(tzinfo=None) != naive_target:
        utc1 = dt1.astimezone(timezone.utc)
        sec0 = int((utc0 - _EPOCH_UTC).total_seconds())
        sec1 = int((utc1 - _EPOCH_UTC).total_seconds())
        u_lo = min(sec0, sec1) - 3600
        u_hi = max(sec0, sec1) + 3600
        while u_lo < u_hi:
            mid = (u_lo + u_hi) // 2
            mid_local = (
                (_EPOCH_UTC + timedelta(seconds=mid))
                .astimezone(tz)
                .replace(tzinfo=None)
            )
            if mid_local >= naive_target:
                u_hi = mid
            else:
                u_lo = mid + 1
        resolved_utc = _EPOCH_UTC + timedelta(seconds=u_hi)
        resolved_local = resolved_utc.astimezone(tz)
        dst_adjustment: DstAdjustment = "skipped_next_valid"
    elif dt0.utcoffset() != dt1.utcoffset():
        resolved_local = dt0
        resolved_utc = utc0
        dst_adjustment = "repeated_first_occurrence"
    else:
        resolved_local = dt0
        resolved_utc = utc0
        dst_adjustment = "none"

    resolved_date = resolved_local.date()
    return ScheduledSlot(
        local_date=resolved_date,
        local_datetime=resolved_local,
        utc_datetime=resolved_utc,
        effective_local_period=f"{resolved_date.year:04d}-{resolved_date.month:02d}",
        time_zone=tz_name,
        clamped_from_day=clamped_from_day,
        dst_adjustment=dst_adjustment,
        reason=reason,
    )


def resolve_local_slot(
    *,
    year: int,
    month: int,
    preferred_day: int,
    time_zone: str,
    local_time: time = LEGACY_LOCAL_TIME,
) -> ScheduledSlot:
    """Resolve the monthly preferred day for a given year/month and IANA time zone."""
    validated_year, validated_month = _validate_year_month(year, month)
    validated_day = validate_preferred_day(preferred_day)
    tz_name = validate_iana_timezone(time_zone)
    validated_time = _validate_local_time(local_time)

    _, days_in_month = calendar.monthrange(validated_year, validated_month)
    if validated_day > days_in_month:
        target_day = days_in_month
        clamped_from_day: int | None = validated_day
    else:
        target_day = validated_day
        clamped_from_day = None

    return _resolve_date_slot(
        target_date=date(validated_year, validated_month, target_day),
        tz_name=tz_name,
        tz=ZoneInfo(tz_name),
        local_time=validated_time,
        clamped_from_day=clamped_from_day,
        reason="scheduled_preferred_day",
    )


def calculate_following_month_run(
    *,
    preferred_day: int,
    time_zone: str,
    after_local_period: str,
    local_time: time = LEGACY_LOCAL_TIME,
) -> ScheduledSlot:
    """Resolve the preferred slot in the calendar month immediately after after_local_period."""
    year, month = _parse_local_period(after_local_period)
    next_year, next_month = _next_year_month(year, month)
    return resolve_local_slot(
        year=next_year,
        month=next_month,
        preferred_day=preferred_day,
        time_zone=time_zone,
        local_time=local_time,
    )


def calculate_next_scheduled_run(
    *,
    preferred_day: int,
    time_zone: str,
    now_utc: datetime,
    local_time: time = LEGACY_LOCAL_TIME,
    attempted_local_periods: Collection[str] = (),
    current_month_in_progress: bool = False,
) -> ScheduledSlot:
    """Determine the next scheduled UTC/local slot using deterministic month & DST rules."""
    validated_day = validate_preferred_day(preferred_day)
    tz_name = validate_iana_timezone(time_zone)
    validated_time = _validate_local_time(local_time)
    normalized_now_utc = _validate_now_utc(now_utc)
    if isinstance(attempted_local_periods, (str, bytes)):
        raise InvalidScheduleInputError(
            "attempted_local_periods must be a collection of 'YYYY-MM' strings."
        )

    tz = ZoneInfo(tz_name)
    now_local = normalized_now_utc.astimezone(tz)
    current_year, current_month = now_local.year, now_local.month
    current_period = f"{current_year:04d}-{current_month:02d}"

    if current_month_in_progress or current_period in attempted_local_periods:
        next_year, next_month = _next_year_month(current_year, current_month)
        next_slot = resolve_local_slot(
            year=next_year,
            month=next_month,
            preferred_day=validated_day,
            time_zone=tz_name,
            local_time=validated_time,
        )
        return replace(next_slot, reason="current_month_already_attempted")

    proposed = resolve_local_slot(
        year=current_year,
        month=current_month,
        preferred_day=validated_day,
        time_zone=tz_name,
        local_time=validated_time,
    )
    if proposed.utc_datetime > normalized_now_utc:
        return proposed

    next_day = now_local.date() + timedelta(days=1)
    if next_day.year == current_year and next_day.month == current_month:
        return _resolve_date_slot(
            target_date=next_day,
            tz_name=tz_name,
            tz=tz,
            local_time=validated_time,
            clamped_from_day=None,
            reason="proposed_date_passed_next_available_day",
        )

    next_year, next_month = _next_year_month(current_year, current_month)
    rollover_slot = resolve_local_slot(
        year=next_year,
        month=next_month,
        preferred_day=validated_day,
        time_zone=tz_name,
        local_time=validated_time,
    )
    return replace(rollover_slot, reason="no_remaining_day_this_month_next_month")


def _normalize_local_comparison_pair(
    *,
    due_at_utc: datetime,
    time_zone: str,
    now_utc: datetime,
) -> tuple[datetime, datetime, datetime, datetime]:
    due_utc_norm = _validate_now_utc(due_at_utc)
    now_utc_norm = _validate_now_utc(now_utc)
    tz = ZoneInfo(validate_iana_timezone(time_zone))
    return (
        due_utc_norm,
        now_utc_norm,
        due_utc_norm.astimezone(tz),
        now_utc_norm.astimezone(tz),
    )


def is_scheduled_day_elapsed(
    *,
    due_at_utc: datetime,
    time_zone: str,
    now_utc: datetime,
) -> bool:
    """Return True iff due_at has arrived and now's local date is past due's local date."""
    due_utc_norm, now_utc_norm, due_local, now_local = _normalize_local_comparison_pair(
        due_at_utc=due_at_utc,
        time_zone=time_zone,
        now_utc=now_utc,
    )
    return now_utc_norm >= due_utc_norm and now_local.date() > due_local.date()


def is_due_within_planned_local_day(
    *,
    due_at_utc: datetime,
    time_zone: str,
    now_utc: datetime,
) -> bool:
    """Return True iff due_at has arrived and now shares due's local calendar date."""
    due_utc_norm, now_utc_norm, due_local, now_local = _normalize_local_comparison_pair(
        due_at_utc=due_at_utc,
        time_zone=time_zone,
        now_utc=now_utc,
    )
    return now_utc_norm >= due_utc_norm and now_local.date() == due_local.date()


def shared_slot(year: int, month: int) -> ScheduledSlot:
    return resolve_local_slot(
        year=year,
        month=month,
        preferred_day=SHARED_DAY,
        time_zone=SHARED_ZONE,
        local_time=DEFAULT_SCHEDULE_LOCAL_TIME,
    )


def next_shared_slot(
    *, now_utc: datetime, excluded_periods: Collection[str] = ()
) -> ScheduledSlot:
    now = _validate_now_utc(now_utc).astimezone(ZoneInfo(SHARED_ZONE))
    slot = shared_slot(now.year, now.month)
    reason: ScheduleReason = "scheduled_preferred_day"
    if slot.effective_local_period in excluded_periods:
        reason = "current_month_already_attempted"
    elif now >= slot.local_datetime:
        reason = "shared_start_passed"
    if reason != "scheduled_preferred_day":
        slot = shared_slot(*_next_year_month(now.year, now.month))
        while slot.effective_local_period in excluded_periods:
            slot = shared_slot(
                *_next_year_month(slot.local_date.year, slot.local_date.month)
            )
        return replace(slot, reason=reason)
    return slot
