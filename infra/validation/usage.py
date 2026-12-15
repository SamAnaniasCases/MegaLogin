"""Counterfactual wake schedules. All windows are minutes relative to Manila 01:00."""


def minutes(windows):
    total = 0
    end = float("-inf")
    for start, stop in sorted(windows):
        total += max(0, stop - max(start, end))
        end = max(end, stop)
    return total


def illustration():
    return 1488 * 7 / 60 * 0.25


def sweeps(interval):
    # A 31-day month. Keep at least ten quiet minutes before the monthly wake.
    offset = {15: 5, 30: 15, 60: 15}[interval]
    start = -(22 * 24 + 1) * 60
    return range(start + offset, start + 31 * 24 * 60, interval)


def retries(interval, *, hint, failure_seconds=0):
    """Two rejected writes, then success. A retry becomes eligible after each failure."""
    ticks = iter(t for t in sweeps(interval) if t > 0)
    attempts = [0 if hint else next(ticks)]
    lag = []
    for wait in (5, 30):
        eligible = attempts[-1] + wait + failure_seconds / 60
        attempts.append(next(t for t in ticks if t >= eligible))
        lag.append(round(attempts[-1] - eligible, 4))
    return dict(attempts=attempts, retry_lag_min=lag, late=attempts[-1] >= 60)


def wakes(ready_seconds, *, retries, reconcile=False, missed=False):
    starts = [0, 2, 6] if retries else [0]
    if reconcile:
        starts.append(20 * 60)
    if missed:
        starts.append((23 * 60 + 5) * 60)
    delay = next((s for s in starts if s >= ready_seconds), None)
    return dict(
        delay_s=delay,
        late=delay is None or delay >= 900,
        result="missing"
        if delay is None
        else "missed"
        if delay >= 23 * 3600
        else "started",
    )


def project(interval, worker, dispatcher, web, *, tail, sweep_min=2, hints=()):
    """One direct DB, one replica per service. Dispatcher never connects to PG."""
    starts = sweeps(interval)
    services = dict(worker=worker, dispatcher=dispatcher, web=web)
    active = {k: minutes(v) for k, v in services.items()}
    awake = {k: minutes((a, b + tail) for a, b in v) for k, v in services.items()}
    db = [(t, t + sweep_min) for t in starts] + worker + web + list(hints)
    return dict(
        railway_min=awake,
        railway_idle_min=sum(awake.values()) - sum(active.values()),
        db_cu_h=minutes((a, b + 5) for a, b in db) * 0.25 / 60,
        functions=len(starts) + len(dispatcher) + len(hints),
    )


def month(interval, *, links, failed):
    """31-day sizing example based on docs/hosting-sandbox-research.md. No billing prediction."""
    visits, exports, outbound_mb = (
        (100, 60, 2000) if failed else (20, 10, 250) if links == 1 else (40, 22, 500)
    )
    # Visits six hours apart from the first Manila noon. Overlap owner submissions
    # with their worker calls, export hints one minute after the corresponding wake.
    start = -(22 * 24 + 1) * 60
    web = [(start + 720 + i * 360, start + 722 + i * 360) for i in range(visits)]
    dispatcher = [(0, 2), (20, 22), (1385, 1387)]
    if failed:
        dispatcher.append((1, 3))
    worker = dispatcher + web[: 92 if failed else 3 * links]
    if not failed:
        # Five or ten additional independent maintenance wakes.
        worker += [(t + 60, t + 62) for t, _ in web[: 5 if links == 1 else 10]]
    hints = [(t + 1, t + 3) for t, _ in web[: exports - 1]]
    if not failed:
        hints.append((1, 3))
    result = project(interval, worker, dispatcher, web, tail=10, hints=hints)
    # Explicit hypotheses, in seconds, per invocation. Waiting is time in I/O,
    # not the interval between scheduled invocations. Include suspended writes.
    attempts = exports + 2 * int(failed)
    checks = len(sweeps(interval))
    result.update(
        neon_active_s=checks + 10 * attempts + len(dispatcher),
        neon_waiting_s=checks * 4 + 110 * attempts + 7 * len(dispatcher),
        railway_outbound_bytes=outbound_mb * 1_000_000,
        neon_transfer_bytes=1_000_000_000 + 20_000_048 * attempts,
        bucket_bytes=10 * 20_000_048,
    )
    return result


def comparisons():
    return {
        "illustration_cu_h": illustration(),
        "wakes": {
            delay: [
                wakes(delay, retries=i >= 1, reconcile=i >= 2, missed=i >= 3)
                for i in range(4)
            ]
            for delay in (4, 8, 3600)
        },
        "exports": {
            n: [
                retries(n, hint=hint, failure_seconds=seconds)
                for seconds in (0, 1)
                for hint in (True, False)
            ]
            for n in (15, 30, 60)
        },
        "model": {
            n: [
                month(n, links=links, failed=failed)
                for links, failed in [(1, False), (5, False), (2, True)]
            ]
            for n in (15, 30, 60)
        },
    }
