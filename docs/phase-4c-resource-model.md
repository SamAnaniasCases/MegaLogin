# Phase 4C resource and timing model

**15 December 2026 · Estimated.** Keep the 30-minute sweep disabled as the comparison baseline. Preserve the existing owner alarm times. The normal cases fit the documented allowances under these assumptions. Repeated failure or persistent activity can interrupt service. There are **no measured hosted consumption figures** and no evidence of guaranteed zero exposure. [Eligibility and permissions](phase-4c-provider-review.md) and [the execution plan](plans/2026-12-15-phase-4c-hosted-sandbox-validation.md) are separate gates.

## 16 December staged estimate

The attended stage has two Railway services sharing one allowance and one Neon application project. No dispatch, Function, sweep, independent alarm, external email or bucket traffic is needed. Measure actual owner requests, queued wakes, cold starts, idle tails and database time. Do not subtract line items from the full model and treat the difference as observed savings.

For the full layout rechecked [Neon plan limits](https://neon.com/docs/introduction/plans) on 16 December. Published Free allowances include 100 projects, 100 CU-hours per project, 1 GB PG storage per project with a 20 GB aggregate limit and 5 GB egress per project. Confirm the exact account and Function entitlements independently. Keep separate ledgers for application compute, storage and PG replies, scheduler calls and time, exporter calls, time, reads and PUTs, and each empty host's own PG overhead. Count inter-project traffic at the actual metered boundaries. Confirm shared caps and existing usage. Unused host capacity cannot extend application storage. Retain the combined stress comparisons below until measurements allow independent budgets.

In manual mode sum actual pending payload octets, then budget up to 20,000,048 bytes per additional sealed copy, including multiple changes per session and results still in flight. At ten maximum copies the payload alone is 200,000,480 bytes. Add indexes, TOAST, other data, branches, growth and counter lag. Neither the displayed volume nor a local database size measures provider headroom. Apply the [attended stop rule](../infra/validation/runbook.md#attended-manual-website) even below the proposed percentage thresholds. Keep existing expiry and retention when reconciling. No export timing optimization is approved.

## Inputs and calculations

**Locally validated.** [Phase 4B measurements](VALIDATION.md#local-measurements) for one / five / incident give 6.17 / 6.34 / 35.70 child CPU seconds, 105,432 / 105,104 / 106,460 KiB peak single-child RSS, 4 / 4 / 22 DB sessions and 1,338 / 5,722 / 2,331 final bucket bytes. Batch elapsed times were 5.96 / 5.92 / 28.55 s. Incident storage calls were 4 PUT, 6 GET and 2 DELETE across two objects. Zero website requests and one-second quiet samples do not establish sustained sleep. Times include multiple local processes and accelerated retries. Peak child RSS excludes other processes. Do not multiply these samples directly into provider bills.

Reproduce from the merged root with the existing virtual environment and no provider settings. [usage.py](../infra/validation/usage.py) is unchanged. The 31-day month starts at Manila midnight. Reproduced with Python 3.13 on 15 December. Tables round after calculation.

```python
from infra.validation import usage as u

for spacing in (15, 30, 60):
    for links, incident in ((1, False), (5, False), (2, True)):
        row = u.month(spacing, links=links, failed=incident)
        awake = sum(row["railway_min"].values())
        active = awake - row["railway_idle_min"]
        other = row["railway_outbound_bytes"] * 0.05 / 1e9 + 0.015
        print(
            spacing,
            links,
            row,
            active * 0.000463 + awake * 0.0001155 + other,
            awake * 0.0005785 + other,
        )
    for hint in (True, False):
        print(u.retries(spacing, hint=hint, failure_seconds=1))
```

- One/five/incident mean 20/40/100 visits, 10/22/60 exports, 10/22/59 received hints, 3/3/4 scheduler calls including reconciliation and missed checks. Incident includes a lost hint, a duplicate wake, two extra failed writes and 92 owner worker windows. Normal worker windows include three per link and 5/10 maintenance wakes. These maintenance counts are hypothetical.
- Each visit, wake and sweep uses a two-minute window including startup, connect and work. No separate charge for the same cold start. Merge intersecting windows independently for web, dispatcher and worker, adding up to ten minutes after last outbound traffic. Merge web, worker, sweep and hint windows together for the DB with five-minute tails. Dispatcher has no DB. Parallel services still consume separate resources. Compare provider data to this union by timestamp.
- [Railway prices](https://docs.railway.com/pricing/plans) and [bucket billing](https://docs.railway.com/storage-buckets/billing), [Neon plans](https://neon.com/docs/introduction/plans) and [exhaustion](https://neon.com/pricing) checked 15 December 2026. Use decimal GB for conservative sizing and confirm counter units on each provider. Reprice if terms change.

## Railway shared credit

Assume one vCPU while active, zero idle CPU and 0.5 GB throughout awake time for the working estimate. Stress the same awake windows at full CPU even in idle tails. USD credit consumption = vCPU-min × 0.000463 + GB-min × 0.000231 + public GB × 0.05 + 0.015 × rounded bucket GB-month. Assume ten maximum objects, one rounded GB-month, no volume. Builds cost zero per published rates. Model three initial builds and three replacement builds separately from running overlap. No replacement overlap in the table.

| Scenario | Web / dispatcher / worker min | Active + idle min | CPU / memory USD | Egress GB | Estimated USD | Full awake CPU USD | Left of $5 at full CPU |
| --- | --- | --- | --- | --- | --- | --- | --- |
| One | 240 / 36 / 132 | 68 + 340 | .0315 / .0471 | .25 | .1061 | .2635 | 4.7365 |
| Five | 480 / 36 / 336 | 142 + 710 | .0657 / .0984 | .50 | .2042 | .5329 | 4.4671 |
| Incident | 1200 / 37 / 1134 | 398 + 1973 | .1843 / .2739 | 2 | .5731 | 1.4866 | 3.5134 |

**Sensitivity.** Six additional disjoint 12-minute revision windows cost up to $0.0417 before network. A further 60 s of startup per distinct visit/wake adds at most one service-minute each, about $0.116 for 200 starts. Recompute the union if any overlap. One service continuously at 0.5 GB for 44,640 min uses $5.156 in RAM alone at these rates. Even without that failure, $4 of unrelated shared usage plus the incident stress exceeds the credit by $0.487. Stop before either condition. At twelve comparable stress months the scenarios consume $3.16 / $6.39 / $17.84 of usage credit annually. Credits reset independently each cycle. Annual sums cannot cover a bad month.

## Neon windows and calls

DB CU-hours = union awake minutes × average CU / 60. At a constant 0.25 CU the 100 CU-h ceiling allows 400 awake hours. Sweeps alone consume 86.8 / 43.4 / 21.7 CU-h for 2,976 / 1,488 / 744 seven-minute windows. Include connections within the two active minutes, even when empty. Across the three cases use 10 / 22 / 62 write attempts. Function active seconds = sweeps + 10 × attempts + scheduler calls. Waiting seconds = 4 × sweeps + 110 × attempts + 7 × scheduler calls. These are processing and I/O hypotheses, independent of DB awake windows. Invocations = sweeps + received hints + scheduler calls. A write within a sweep adds work, not another invocation.

| Scenario | DB CU-h at 15 / 30 / 60 min | Left at 30 | Calls at 15 / 30 / 60 | Active / waiting hours at 30 | Remaining active / waiting at 30 |
| --- | --- | --- | --- | --- | --- |
| One | 87.34 / 44.25 / 22.55 | 55.75 | 2989 / 1501 / 757 | .442 / 1.965 | 9.558 / 398.035 |
| Five | 87.86 / 45.03 / 23.33 | 54.97 | 3001 / 1513 / 769 | .475 / 2.331 | 9.525 / 397.669 |
| Incident | 88.90 / 46.64 / 24.94 | 53.36 | 3039 / 1551 / 807 | .587 / 3.556 | 9.413 / 396.444 |

Combined Function totals conservatively compared with **one** project's 1M calls, 10 active and 400 waiting hours. If isolation works across separate projects track each independently. At 30 minutes the first three scheduler calls use 3 active and 21 waiting seconds, leaving the rest to the exporter in normal cases. Even the 15-minute incident estimates 1 active and 5.209 waiting hours. Public rejected calls and provider redeliveries also count. Record them. Overlapping invocations may share runtime, so reconcile actual capacity counters rather than summing concurrent wall time.

**Sensitivity.** At 0.5 CU, the incident becomes 177.81 / 93.28 / 49.88 CU-h. One extra minute on all 1,488 nonoverlapping sweeps adds up to 6.2 CU-h at 0.25 CU. A perpetually awake minimum DB consumes 186 CU-h. Twelve 30-minute incident months estimate 559.65 CU-h, without rollover. One normal successful empty sweep can open two sequential direct sessions (2,976 establishments/month before hints), distinct from simultaneous connections. Verify latency, TLS setup and no idle sessions.

## Payload and failure envelope

The original transfer field assumes 1 GB other public output plus **one** sealed payload per attempt. [Queue claims](../infra/neon/exporter/queue.ts) return PG `bytea` as well as sending a separate S3 PUT. Locked `pg` uses text results by default (`pg-protocol/src/serializer.ts`). [PG17 default hex](https://www.postgresql.org/docs/17/datatype-binary.html) can carry 2P + 2 bytes per payload P. Model P = 20,000,048. Verify `SHOW bytea_output`, driver framing, provider treatment of same-region cross-project traffic, compression and actual counters. Do not assume free internal transfer.

| Case | Attempts | Original GB | DB project GB including 1 GB other | Exporter PUT GB | If both count together GB / margin to 5 |
| --- | --- | --- | --- | --- | --- |
| One | 10 | 1.200 | 1.400 | .200 | 1.600 / 3.400 |
| Five | 22 | 1.440 | 1.880 | .440 | 2.320 / 2.680 |
| Incident | 62 | 2.240 | 3.480 | 1.240 | 4.720 / .280 |
| All 60 require three attempts | 180 | 4.600 | 8.200 | 3.600 | 11.800 / −6.800 |

Each row assumes one returned payload and a full outbound PUT per attempt. Allocate the 1 GB once to DB replies and other traffic. The combined column is a sensitivity case, never a proposed shared credential environment. A separate DB project still exceeds 5 GB in the last row. In the incident case another five full payload round trips exceed the combined envelope. Readbacks are bucket egress and Function ingress. Count request headers, acknowledgements, monitoring and TLS overhead from actual counters. Railway web/worker uploads to PG count on Railway, not again as Neon output. The model's fixed Railway GB inputs may be too low for large projections or hex inserts. Measure query results used in sealing separately.

- **Repeated rejection.** 180 PUTs and up to 180 ordinary verification GETs, plus stale reads and cleanup, incur no bucket operation fee. Replacing 62 with 180 attempts adds 1,180 active and 12,980 waiting seconds under the work assumption, about .914 / 7.161 h total at 30 min. If the extra 118 attempts each extend a separate existing sweep by two minutes, add at most .984 CU-h at 0.25 CU. If dispatched as fresh isolated windows instead, add up to 118 calls and 3.45 CU-h. Do not add both. A stale read can return payload bytes from PG even without another PUT.
- **Connection outage.** Assume 12 scheduled deliveries fail and each has two extra 5 s connection timeouts. Add 24 invocations, budget 24 active and 120 waiting seconds for extras. A failed handshake may never wake PG. If all 24 start distinct full DB windows, upper increment .70 CU-h. Unknown retry count, overlap and cold starts require measurement. One extra delivery per half-hour sweep at a disjoint seven minutes would add 43.4 CU-h. Cap locally generated work and stop on a retry storm.
- **Backlog.** Nine retained maximum objects = 180,000,432 bytes. Ten with replacement = 200,000,480. Add 100 pending deletions and the total is 2,200,005,280 bytes, about $0.045 for three rounded GB-months if sustained. At 500 objects even raw bytes exceed 10 decimal GB. There is no proven upper bound on accumulated orphans. Each deletion can require one full GET plus a conditional DELETE. Exporter limits are 25 claims and up to 100 cleanup candidates per drain, subject to a common 600 s start budget. At two 15 s operations per item even 100 deletes can span at least five otherwise empty drains. Exhausted work budgets can starve cleanup.
- **DB backlog is tighter.** Fifty simultaneous maximum pending payloads alone exceed 1 GB. At 40, only about 200 MB remains before application data, TOAST, indexes, dead tuples and other branches. Sixty pending would need 1.20 GB raw. Successful or terminal writes can clear payloads, which does not promise immediate reclaimed storage. Track pending bytes, effective storage and oldest deletion separately. Pause synthetic submissions before growth failure. Keep existing verified copies and all outstanding evidence.

## Cadence decision

**Additional quota checks.** A heartbeat for every 30-minute sweep would generate 1,488 outbound pings per 31 days before retries. At a planning allowance of 2 KB sent per ping, budget about 3 MB inside the exporter traffic margin. At that rate the monitor's 100-entry rolling history covers roughly 50 hours. Capture daily without probing the application. Model six calendar checks plus four separate paths for adverse outcomes, sweep health, cleanup and delivery, leaving ten of twenty slots before per-request alarms or a canary. Ten simultaneous pending copies would consume that entire remainder. Do not treat these slots as a complete per-request solution. For five adverse scheduled outcomes and three application attempts each, budget 15 send attempts plus independent alarm emails. Recheck the inbox's other traffic, send quota, sender status, provider-side queue and receipt separately. Do not send heartbeat emails on every sweep.

**Requires owner decision.** Preserve 01:15 Manila for committed batch, 02:00 for verified monthly backup and 60 minutes from each automatic/manual submission as independent alarm thresholds. Late completion remains late. Do not promise a delivery deadline. Start with signed post-commit hints plus the disabled 30-minute comparison. Hints cost one best-effort call with a 1.5 s client budget. Validate whether a disconnect cancels the Function. A lost hint cannot erase a committed row.

| Interval and offset | One-second failures with hint | Lost hint | Trade-off |
| --- | --- | --- | --- |
| 15 min from +5 | 0 / 20 / 65 | 5 / 20 / 65 | Little compute margin, third attempt already late |
| 30 min from +15 | 0 / 15 / 75 | 15 / 45 / 105 | Middle cost, allows pre-wake DB sleep |
| 60 min from +15 | 0 / 15 / 75 | 15 / 75 / 135 | Cheapest, weakest lost-hint recovery |

Times are attempt starts in minutes assuming the row is ready at the monthly boundary. Add real batch, cold-start, upload and readback latency. A delay is measured **after** failure. Shifting a regular sweep cannot eliminate all alignment misses, especially for arbitrary owner requests. For a lost account wake, attempts at 0/2/6 s can miss a service ready at 8 s. The proposed +20 reconciliation already misses 01:15. A worker first reached after midnight records Missed, never a catch-up sign-in. Lost queued-owner wakes expire at 900 s. No export retry can request an account wake.

**Preferred additional experiment, disabled and unapproved.** Compare one exporter-only monthly schedule at +8 and +50 minutes alongside +15/+45. For each failure take the first allowed tick ≥ failure finish + 5 or + 30 minutes. With one-second failures and ready at zero this gives 0/8/45 with hint, 8/15/50 without. Ready at +9 with lost hint regresses to 15/45/105. Two extra seven-minute checks cost at most .0584 CU-h before overlap and two calls plus work. This needs explicit approval, available trigger capacity, a new ID and strict matching in the exporter. It leaves the monthly account start and pre-wake quiet period intact. Keep +20 and next-day reconciliation separate.

For arbitrary copies consider a bounded eligibility-aware retry only after proving need. Neon [503 Retry-After](https://neon.com/docs/compute/functions/triggers/overview) can defer scheduled delivery by up to 900 s, not directly cover a 30-minute delay or retry an ordinary hint. Repeated deliveries can amplify outages. Current successful drains return 202 even when a row needs another attempt. Never make provider responses the write counter. Retain three SQL-counted writes, 5/30-minute waits, 15-minute stale reconciliation and readback before retry. Avoid holding idle connections or polling. If a hard delivery objective is required, reopen the design with evidence. Keep logical 60-day expiry separate from physical cleanup after suspension.

**Operating proposal.** Alert at 70% and stop new synthetic work at 80% of any applicable allowance or earlier if delayed counters, projected backlog or the next operation can consume the reserve. Require an independently confirmed no-charge hard stop before testing. These margins need owner review and cannot prevent provider charges. See [M9](plans/2026-12-15-phase-4c-hosted-sandbox-validation.md#task-m9--full-credit-cycle).
