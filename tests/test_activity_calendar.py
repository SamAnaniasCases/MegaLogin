from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

import pytest
from django.apps import apps
from django.conf import settings
from django.utils import timezone as dj_timezone

from megalogin.activity.apps import ActivityConfig
from megalogin.activity.calendar import (
    DEFAULT_SCHEDULE_LOCAL_TIME,
    LEGACY_LOCAL_TIME,
    InvalidScheduleInputError,
    ScheduledSlot,
    _selectable_timezone_set,
    calculate_following_month_run,
    calculate_next_scheduled_run,
    is_due_within_planned_local_day,
    is_scheduled_day_elapsed,
    list_selectable_timezones,
    resolve_local_slot,
    validate_iana_timezone,
    validate_preferred_day,
)


def test_activity_app_registered():
    assert "megalogin.activity" in settings.INSTALLED_APPS
    app_config = apps.get_app_config("activity")
    assert isinstance(app_config, ActivityConfig)
    assert app_config.name == "megalogin.activity"
    assert app_config.default_auto_field == "django.db.models.BigAutoField"


def test_default_schedule_local_time_is_naive_9am():
    assert LEGACY_LOCAL_TIME == time(9, 0)
    assert DEFAULT_SCHEDULE_LOCAL_TIME == time(1, 0)
    assert DEFAULT_SCHEDULE_LOCAL_TIME.tzinfo is None


@pytest.mark.parametrize("day", [1, 15, 28, 31])
def test_validate_preferred_day_accepts_valid_range(day):
    assert validate_preferred_day(day) == day


@pytest.mark.parametrize("bad_day", [True, False, 0, -1, 32, 1.5, "15", None])
def test_validate_preferred_day_rejects_invalid_values(bad_day):
    with pytest.raises(InvalidScheduleInputError):
        validate_preferred_day(bad_day)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "zone_name",
    [
        "UTC",
        "America/New_York",
        "Asia/Manila",
        "Pacific/Auckland",
        "Australia/Lord_Howe",
        "America/Havana",
    ],
)
def test_validate_iana_timezone_accepts_valid_zones(zone_name):
    assert validate_iana_timezone(zone_name) == zone_name


@pytest.mark.parametrize(
    "bad_zone",
    [
        "",
        "   ",
        " UTC",
        "UTC ",
        " America/New_York ",
        "UTC+8",
        "GMT+08:00",
        "Invalid/Zone",
        "../UTC",
        123,
        None,
    ],
)
def test_validate_iana_timezone_rejects_invalid_zones(bad_zone):
    with pytest.raises(InvalidScheduleInputError):
        validate_iana_timezone(bad_zone)  # type: ignore[arg-type]


def test_list_selectable_timezones_is_sorted_and_valid():
    zones = list_selectable_timezones()
    assert isinstance(zones, tuple)
    assert zones == tuple(sorted(zones))
    assert "UTC" in zones
    assert "America/New_York" in zones
    assert "Asia/Manila" in zones
    assert "Pacific/Auckland" in zones
    for sample in ("UTC", "America/New_York", "Asia/Manila", "Pacific/Auckland"):
        assert validate_iana_timezone(sample) == sample


def test_resolve_local_slot_standard_day():
    slot = resolve_local_slot(
        year=2026,
        month=3,
        preferred_day=15,
        time_zone="UTC",
    )
    assert slot == ScheduledSlot(
        local_date=date(2026, 3, 15),
        local_datetime=datetime(2026, 3, 15, 9, 0, tzinfo=ZoneInfo("UTC")),
        utc_datetime=datetime(2026, 3, 15, 9, 0, tzinfo=timezone.utc),
        effective_local_period="2026-03",
        time_zone="UTC",
        clamped_from_day=None,
        dst_adjustment="none",
        reason="scheduled_preferred_day",
    )


@pytest.mark.parametrize(
    ("year", "month", "preferred_day", "expected_date", "expected_clamped"),
    [
        (2026, 2, 31, date(2026, 2, 28), 31),
        (2024, 2, 31, date(2024, 2, 29), 31),
        (2024, 2, 30, date(2024, 2, 29), 30),
        (2024, 2, 29, date(2024, 2, 29), None),
        (2026, 4, 31, date(2026, 4, 30), 31),
        (2026, 3, 31, date(2026, 3, 31), None),
    ],
)
def test_resolve_local_slot_clamps_month_end_days(
    year, month, preferred_day, expected_date, expected_clamped
):
    slot = resolve_local_slot(
        year=year,
        month=month,
        preferred_day=preferred_day,
        time_zone="Asia/Manila",
    )
    assert slot.local_date == expected_date
    assert slot.clamped_from_day == expected_clamped
    assert slot.effective_local_period == f"{year:04d}-{month:02d}"
    assert slot.dst_adjustment == "none"
    assert slot.reason == "scheduled_preferred_day"


@pytest.mark.parametrize(
    (
        "time_zone",
        "year",
        "month",
        "day",
        "local_time",
        "expected_local_dt",
        "expected_utc_dt",
    ),
    [
        (
            "America/New_York",
            2026,
            3,
            8,
            time(2, 30),
            datetime(2026, 3, 8, 3, 0, tzinfo=ZoneInfo("America/New_York")),
            datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc),
        ),
        (
            "Australia/Lord_Howe",
            2026,
            10,
            4,
            time(2, 15),
            datetime(2026, 10, 4, 2, 30, tzinfo=ZoneInfo("Australia/Lord_Howe")),
            datetime(2026, 10, 3, 15, 30, tzinfo=timezone.utc),
        ),
        (
            "America/Havana",
            2026,
            3,
            8,
            time(0, 30),
            datetime(2026, 3, 8, 1, 0, tzinfo=ZoneInfo("America/Havana")),
            datetime(2026, 3, 8, 5, 0, tzinfo=timezone.utc),
        ),
    ],
)
def test_resolve_local_slot_dst_spring_forward_skipped_time(
    time_zone, year, month, day, local_time, expected_local_dt, expected_utc_dt
):
    slot = resolve_local_slot(
        year=year,
        month=month,
        preferred_day=day,
        time_zone=time_zone,
        local_time=local_time,
    )
    assert slot.local_date == date(year, month, day)
    assert slot.local_datetime == expected_local_dt
    assert slot.utc_datetime == expected_utc_dt
    assert slot.dst_adjustment == "skipped_next_valid"
    assert slot.reason == "scheduled_preferred_day"


@pytest.mark.parametrize(
    (
        "time_zone",
        "year",
        "month",
        "day",
        "local_time",
        "expected_utc_dt",
    ),
    [
        (
            "America/New_York",
            2026,
            11,
            1,
            time(1, 30),
            datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc),
        ),
        (
            "Europe/London",
            2026,
            10,
            25,
            time(1, 30),
            datetime(2026, 10, 25, 0, 30, tzinfo=timezone.utc),
        ),
    ],
)
def test_resolve_local_slot_dst_fall_back_uses_first_occurrence(
    time_zone, year, month, day, local_time, expected_utc_dt
):
    slot = resolve_local_slot(
        year=year,
        month=month,
        preferred_day=day,
        time_zone=time_zone,
        local_time=local_time,
    )
    assert slot.local_date == date(year, month, day)
    assert slot.local_datetime.fold == 0
    assert slot.utc_datetime == expected_utc_dt
    assert slot.dst_adjustment == "repeated_first_occurrence"
    assert slot.reason == "scheduled_preferred_day"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"year": 0, "month": 1, "preferred_day": 1, "time_zone": "UTC"},
        {"year": 10000, "month": 1, "preferred_day": 1, "time_zone": "UTC"},
        {"year": True, "month": 1, "preferred_day": 1, "time_zone": "UTC"},
        {"year": 2026, "month": 0, "preferred_day": 1, "time_zone": "UTC"},
        {"year": 2026, "month": 13, "preferred_day": 1, "time_zone": "UTC"},
        {"year": 2026, "month": False, "preferred_day": 1, "time_zone": "UTC"},
        {
            "year": 2026,
            "month": 3,
            "preferred_day": 15,
            "time_zone": "UTC",
            "local_time": time(9, 0, tzinfo=timezone.utc),
        },
    ],
)
def test_resolve_local_slot_rejects_invalid_inputs(kwargs):
    with pytest.raises(InvalidScheduleInputError):
        resolve_local_slot(**kwargs)


def test_calculate_following_month_run_handles_clamping_and_year_rollover():
    april_slot = calculate_following_month_run(
        preferred_day=31,
        time_zone="UTC",
        after_local_period="2026-03",
    )
    assert april_slot.local_date == date(2026, 4, 30)
    assert april_slot.effective_local_period == "2026-04"
    assert april_slot.clamped_from_day == 31
    assert april_slot.reason == "scheduled_preferred_day"

    jan_slot = calculate_following_month_run(
        preferred_day=15,
        time_zone="Asia/Manila",
        after_local_period="2026-12",
    )
    assert jan_slot.local_date == date(2027, 1, 15)
    assert jan_slot.effective_local_period == "2027-01"
    assert jan_slot.clamped_from_day is None
    assert jan_slot.reason == "scheduled_preferred_day"


@pytest.mark.parametrize(
    "bad_period",
    ["", "2026-00", "2026-13", "2026/03", "26-03", "2026-3", "0000-01", 202603],
)
def test_calculate_following_month_run_rejects_invalid_period(bad_period):
    with pytest.raises(InvalidScheduleInputError):
        calculate_following_month_run(
            preferred_day=15,
            time_zone="UTC",
            after_local_period=bad_period,  # type: ignore[arg-type]
        )


def test_calculate_next_scheduled_run_uses_preferred_day_when_in_future():
    slot = calculate_next_scheduled_run(
        preferred_day=15,
        time_zone="Asia/Manila",
        now_utc=datetime(2026, 3, 15, 0, 59, tzinfo=timezone.utc),  # 08:59 +08:00
    )
    assert slot.local_date == date(2026, 3, 15)
    assert slot.utc_datetime == datetime(2026, 3, 15, 1, 0, tzinfo=timezone.utc)
    assert slot.effective_local_period == "2026-03"
    assert slot.reason == "scheduled_preferred_day"


def test_calculate_next_scheduled_run_moves_to_next_day_when_preferred_passed():
    slot = calculate_next_scheduled_run(
        preferred_day=15,
        time_zone="UTC",
        now_utc=datetime(2026, 3, 15, 9, 0, tzinfo=timezone.utc),  # exact tie -> passed
    )
    assert slot.local_date == date(2026, 3, 16)
    assert slot.utc_datetime == datetime(2026, 3, 16, 9, 0, tzinfo=timezone.utc)
    assert slot.effective_local_period == "2026-03"
    assert slot.clamped_from_day is None
    assert slot.reason == "proposed_date_passed_next_available_day"


def test_calculate_next_scheduled_run_rolls_to_next_month_on_month_end():
    slot = calculate_next_scheduled_run(
        preferred_day=31,
        time_zone="UTC",
        now_utc=datetime(2026, 2, 28, 9, 0, tzinfo=timezone.utc),
    )
    assert slot.local_date == date(2026, 3, 31)
    assert slot.effective_local_period == "2026-03"
    assert slot.clamped_from_day is None
    assert slot.reason == "no_remaining_day_this_month_next_month"


def test_calculate_next_scheduled_run_uses_local_timezone_for_month_boundary():
    # 2026-03-31 17:00 UTC is 2026-04-01 01:00 in Asia/Manila (+08:00)
    slot = calculate_next_scheduled_run(
        preferred_day=31,
        time_zone="Asia/Manila",
        now_utc=datetime(2026, 3, 31, 17, 0, tzinfo=timezone.utc),
    )
    assert slot.local_date == date(2026, 4, 30)
    assert slot.effective_local_period == "2026-04"
    assert slot.clamped_from_day == 31
    assert slot.reason == "scheduled_preferred_day"


def test_calculate_next_scheduled_run_skips_current_month_when_attempted_or_in_progress():
    slot_attempted = calculate_next_scheduled_run(
        preferred_day=20,
        time_zone="UTC",
        now_utc=datetime(2026, 3, 10, 8, 0, tzinfo=timezone.utc),
        attempted_local_periods={"2026-02", "2026-03"},
    )
    assert slot_attempted.local_date == date(2026, 4, 20)
    assert slot_attempted.effective_local_period == "2026-04"
    assert slot_attempted.reason == "current_month_already_attempted"

    slot_in_progress = calculate_next_scheduled_run(
        preferred_day=20,
        time_zone="UTC",
        now_utc=datetime(2026, 3, 10, 8, 0, tzinfo=timezone.utc),
        current_month_in_progress=True,
    )
    assert slot_in_progress.local_date == date(2026, 4, 20)
    assert slot_in_progress.effective_local_period == "2026-04"
    assert slot_in_progress.reason == "current_month_already_attempted"

    # Prior month attempt does not skip current month
    slot_prior_only = calculate_next_scheduled_run(
        preferred_day=20,
        time_zone="UTC",
        now_utc=datetime(2026, 3, 10, 8, 0, tzinfo=timezone.utc),
        attempted_local_periods={"2026-02"},
    )
    assert slot_prior_only.local_date == date(2026, 3, 20)
    assert slot_prior_only.reason == "scheduled_preferred_day"


def test_calculate_next_scheduled_run_applies_dst_to_next_available_day():
    slot = calculate_next_scheduled_run(
        preferred_day=1,
        time_zone="America/New_York",
        now_utc=datetime(2026, 3, 7, 15, 0, tzinfo=timezone.utc),
        local_time=time(2, 30),
    )
    assert slot.local_date == date(2026, 3, 8)
    assert slot.local_datetime == datetime(
        2026, 3, 8, 3, 0, tzinfo=ZoneInfo("America/New_York")
    )
    assert slot.utc_datetime == datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc)
    assert slot.dst_adjustment == "skipped_next_valid"
    assert slot.clamped_from_day is None
    assert slot.reason == "proposed_date_passed_next_available_day"


def test_calculate_next_scheduled_run_rejects_naive_now_or_aware_local_time():
    with pytest.raises(InvalidScheduleInputError):
        calculate_next_scheduled_run(
            preferred_day=15,
            time_zone="UTC",
            now_utc=datetime(2026, 3, 10, 8, 0),
        )

    with pytest.raises(InvalidScheduleInputError):
        calculate_next_scheduled_run(
            preferred_day=15,
            time_zone="UTC",
            now_utc=datetime(2026, 3, 10, 8, 0, tzinfo=timezone.utc),
            local_time=time(9, 0, tzinfo=timezone.utc),
        )

    with pytest.raises(InvalidScheduleInputError):
        calculate_next_scheduled_run(
            preferred_day=15,
            time_zone="UTC",
            now_utc=datetime(2026, 3, 10, 8, 0, tzinfo=timezone.utc),
            attempted_local_periods="2026-03",
        )


def test_selectable_timezone_set_is_cached_and_matches_selectable_list():
    tz_set = _selectable_timezone_set()
    assert isinstance(tz_set, frozenset)
    assert _selectable_timezone_set() is tz_set
    assert _selectable_timezone_set.cache_info().maxsize == 1
    assert set(list_selectable_timezones()) == tz_set
    assert "UTC" in tz_set
    assert validate_iana_timezone("Europe/Berlin") == "Europe/Berlin"


def test_century_non_leap_year_2100_clamps_february_and_restores_march():
    feb_slot = resolve_local_slot(
        year=2100,
        month=2,
        preferred_day=31,
        time_zone="UTC",
    )
    assert feb_slot.local_date == date(2100, 2, 28)
    assert feb_slot.effective_local_period == "2100-02"
    assert feb_slot.clamped_from_day == 31

    mar_slot = resolve_local_slot(
        year=2100,
        month=3,
        preferred_day=31,
        time_zone="UTC",
    )
    assert mar_slot.local_date == date(2100, 3, 31)
    assert mar_slot.effective_local_period == "2100-03"
    assert mar_slot.clamped_from_day is None

    following_mar = calculate_following_month_run(
        preferred_day=31,
        time_zone="UTC",
        after_local_period="2100-02",
    )
    assert following_mar == mar_slot

    next_feb = calculate_next_scheduled_run(
        preferred_day=31,
        time_zone="UTC",
        now_utc=datetime(2100, 2, 1, 8, 0, tzinfo=timezone.utc),
    )
    assert next_feb == feb_slot


@pytest.mark.parametrize("active_tz", ["Asia/Tokyo", "America/Los_Angeles"])
def test_europe_berlin_schedule_is_invariant_under_django_timezone_override(
    active_tz,
):
    now_utc = datetime(2026, 3, 31, 22, 30, tzinfo=timezone.utc)
    baseline_next = calculate_next_scheduled_run(
        preferred_day=15,
        time_zone="Europe/Berlin",
        now_utc=now_utc,
    )
    baseline_slot = resolve_local_slot(
        year=2026,
        month=4,
        preferred_day=15,
        time_zone="Europe/Berlin",
    )

    with dj_timezone.override(active_tz):
        assert dj_timezone.get_current_timezone_name() == active_tz
        overridden_next = calculate_next_scheduled_run(
            preferred_day=15,
            time_zone="Europe/Berlin",
            now_utc=now_utc,
        )
        overridden_slot = resolve_local_slot(
            year=2026,
            month=4,
            preferred_day=15,
            time_zone="Europe/Berlin",
        )

    assert overridden_next.utc_datetime == baseline_next.utc_datetime
    assert overridden_next.local_datetime == baseline_next.local_datetime
    assert (
        overridden_next.effective_local_period == baseline_next.effective_local_period
    )
    assert overridden_next == baseline_next

    assert overridden_slot.utc_datetime == baseline_slot.utc_datetime
    assert overridden_slot.local_datetime == baseline_slot.local_datetime
    assert (
        overridden_slot.effective_local_period == baseline_slot.effective_local_period
    )
    assert overridden_slot == baseline_slot


@pytest.mark.parametrize(
    ("time_zone", "due_at_utc", "now_utc", "expected_elapsed", "expected_due_within"),
    [
        # Before due_at -> (False, False)
        (
            "America/New_York",
            datetime(2026, 4, 15, 13, 0, tzinfo=timezone.utc),  # 09:00 EDT
            datetime(2026, 4, 15, 12, 59, 59, tzinfo=timezone.utc),  # 08:59:59 EDT
            False,
            False,
        ),
        (
            "America/New_York",
            datetime(2026, 4, 15, 13, 0, tzinfo=timezone.utc),
            datetime(2026, 4, 14, 13, 0, tzinfo=timezone.utc),  # prior day
            False,
            False,
        ),
        # Exact due_at -> (False, True)
        (
            "America/New_York",
            datetime(2026, 4, 15, 13, 0, tzinfo=timezone.utc),  # 09:00 EDT
            datetime(2026, 4, 15, 13, 0, tzinfo=timezone.utc),
            False,
            True,
        ),
        # Across UTC date boundary while still same planned local day -> (False, True)
        (
            "America/New_York",
            datetime(2026, 4, 15, 13, 0, tzinfo=timezone.utc),  # 2026-04-15 09:00 EDT
            datetime(2026, 4, 16, 3, 30, tzinfo=timezone.utc),  # 2026-04-15 23:30 EDT
            False,
            True,
        ),
        (
            "America/New_York",
            datetime(2026, 4, 15, 13, 0, tzinfo=timezone.utc),  # 2026-04-15 09:00 EDT
            datetime(
                2026, 4, 16, 3, 59, 59, tzinfo=timezone.utc
            ),  # 2026-04-15 23:59:59 EDT
            False,
            True,
        ),
        # Exact local midnight next day -> (True, False)
        (
            "America/New_York",
            datetime(2026, 4, 15, 13, 0, tzinfo=timezone.utc),  # 2026-04-15 09:00 EDT
            datetime(
                2026, 4, 16, 4, 0, 0, tzinfo=timezone.utc
            ),  # 2026-04-16 00:00:00 EDT
            True,
            False,
        ),
        # Spring-forward DST local day (2026-03-08 America/New_York, 23h day)
        (
            "America/New_York",
            datetime(
                2026, 3, 8, 13, 0, tzinfo=timezone.utc
            ),  # 2026-03-08 09:00 EDT (-04:00)
            datetime(
                2026, 3, 8, 12, 59, 59, tzinfo=timezone.utc
            ),  # 08:59:59 EDT (before due)
            False,
            False,
        ),
        (
            "America/New_York",
            datetime(2026, 3, 8, 13, 0, tzinfo=timezone.utc),  # 2026-03-08 09:00 EDT
            datetime(
                2026, 3, 9, 3, 59, 59, tzinfo=timezone.utc
            ),  # 2026-03-08 23:59:59 EDT
            False,
            True,
        ),
        (
            "America/New_York",
            datetime(2026, 3, 8, 13, 0, tzinfo=timezone.utc),  # 2026-03-08 09:00 EDT
            datetime(
                2026, 3, 9, 4, 0, 0, tzinfo=timezone.utc
            ),  # 2026-03-09 00:00:00 EDT
            True,
            False,
        ),
        # Fall-back DST local day (2026-11-01 America/New_York, 25h day)
        (
            "America/New_York",
            datetime(
                2026, 11, 1, 5, 30, tzinfo=timezone.utc
            ),  # 01:30 EDT (first occurrence)
            datetime(
                2026, 11, 1, 6, 30, tzinfo=timezone.utc
            ),  # 01:30 EST (second occurrence, same day)
            False,
            True,
        ),
        (
            "America/New_York",
            datetime(
                2026, 11, 1, 14, 0, tzinfo=timezone.utc
            ),  # 2026-11-01 09:00 EST (-05:00)
            datetime(
                2026, 11, 2, 4, 59, 59, tzinfo=timezone.utc
            ),  # 2026-11-01 23:59:59 EST
            False,
            True,
        ),
        (
            "America/New_York",
            datetime(2026, 11, 1, 14, 0, tzinfo=timezone.utc),  # 2026-11-01 09:00 EST
            datetime(
                2026, 11, 2, 5, 0, 0, tzinfo=timezone.utc
            ),  # 2026-11-02 00:00:00 EST
            True,
            False,
        ),
    ],
)
def test_local_day_cutoff_helpers_fixed_clock_and_dst(
    time_zone,
    due_at_utc,
    now_utc,
    expected_elapsed,
    expected_due_within,
):
    assert (
        is_scheduled_day_elapsed(
            due_at_utc=due_at_utc,
            time_zone=time_zone,
            now_utc=now_utc,
        )
        is expected_elapsed
    )
    assert (
        is_due_within_planned_local_day(
            due_at_utc=due_at_utc,
            time_zone=time_zone,
            now_utc=now_utc,
        )
        is expected_due_within
    )


def test_local_day_cutoff_helpers_reject_naive_datetimes_and_invalid_timezones():
    aware = datetime(2026, 4, 15, 13, 0, tzinfo=timezone.utc)
    naive = datetime(2026, 4, 15, 13, 0)

    for fn in (is_scheduled_day_elapsed, is_due_within_planned_local_day):
        with pytest.raises(InvalidScheduleInputError):
            fn(due_at_utc=naive, time_zone="UTC", now_utc=aware)
        with pytest.raises(InvalidScheduleInputError):
            fn(due_at_utc=aware, time_zone="UTC", now_utc=naive)
        with pytest.raises(InvalidScheduleInputError):
            fn(due_at_utc=aware, time_zone="Invalid/Zone", now_utc=aware)
        with pytest.raises(InvalidScheduleInputError):
            fn(due_at_utc=aware, time_zone=" UTC", now_utc=aware)
