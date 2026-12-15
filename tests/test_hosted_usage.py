import pytest


def test_overlapping_windows_and_illustration():
    from infra.validation import usage

    assert usage.minutes([(10, 15), (2, 8), (1, 4), (1, 3), (8, 9)]) == 13
    assert usage.minutes([]) == 0
    assert usage.illustration() == pytest.approx(43.4)


@pytest.mark.parametrize(
    ("interval", "sweeps", "attempts"),
    [
        (15, 2976, [5, 20, 50]),
        (30, 1488, [15, 45, 75]),
        (60, 744, [15, 75, 135]),
    ],
)
def test_sweeps_recover_dropped_hint_and_wait_for_backoff(interval, sweeps, attempts):
    from infra.validation import usage

    starts = usage.sweeps(interval)
    assert len(starts) == sweeps
    assert max(s for s in starts if s < 0) <= -10
    lost = usage.retries(interval, hint=False)
    assert lost["attempts"] == attempts
    assert lost["late"] == (attempts[-1] >= 60)
    assert usage.retries(interval, hint=True)["attempts"][0] == 0


def test_retry_and_reconciliation_are_distinct():
    from infra.validation import usage

    assert usage.wakes(ready_seconds=4, retries=False)["result"] == "missing"
    assert usage.wakes(ready_seconds=4, retries=True)["delay_s"] == 6
    recovered = usage.wakes(ready_seconds=8, retries=True, reconcile=True)
    assert recovered["delay_s"] == 1200 and recovered["late"]
    assert (
        usage.wakes(ready_seconds=3600, retries=True, reconcile=True, missed=True)[
            "result"
        ]
        == "missed"
    )


def test_project_merged_resource_windows_separate_from_measured_bytes():
    from infra.validation import usage

    costs = usage.project(30, [(0, 1), (0.5, 1)], [(0, 1)], [], tail=10)
    assert costs["railway_min"] == {"worker": 11, "dispatcher": 11, "web": 0}
    assert costs["railway_idle_min"] == 20
    assert costs["db_cu_h"] == pytest.approx((1488 * 7 + 6) * 0.25 / 60)
    assert costs["functions"] == 1488 + 1


@pytest.mark.parametrize(
    ("interval", "with_hint", "without_hint"),
    [
        (15, [0, 20, 65], [5, 20, 65]),
        (30, [0, 15, 75], [15, 45, 105]),
        (60, [0, 15, 75], [15, 75, 135]),
    ],
)
def test_positive_failure_duration_misses_sweep_at_exact_threshold(
    interval, with_hint, without_hint
):
    from infra.validation import usage

    for hint, expected in [(True, with_hint), (False, without_hint)]:
        row = usage.retries(interval, hint=hint, failure_seconds=1)
        assert row["attempts"] == expected and row["late"]


def test_monthly_model_separates_provider_resources_and_includes_hints():
    from infra.validation import usage

    scenario = usage.month(30, links=1, failed=False)
    assert scenario["functions"] == 1488 + 3 + 10
    assert scenario["railway_min"]["web"] > 0
    assert scenario["db_cu_h"] > 43.4
    assert scenario["neon_active_s"] > 0 and scenario["neon_waiting_s"] > 0
    assert scenario["neon_transfer_bytes"] > scenario["railway_outbound_bytes"] > 0
    assert scenario["bucket_bytes"] > 0
