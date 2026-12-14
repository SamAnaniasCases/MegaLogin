# Phase 4B hosted runtime implementation plan

> **For agentic workers** After owner approval, use Superpowers subagent-driven-development with test-driven development. Work in task order. Each milestone ends with independent specification and code-quality review, fixes and scoped re-review. Only the coordinating agent may commit, subject to explicit authorization.

- **Roadmap phase** [4B · Hosted runtime implementation](../ROADMAP.md#phase-timeline) within Phase 4
- **Status** In progress
- **Created** 2026-12-14
- **Last updated** 2026-12-14
- **Completed** Open

**Goal** Rehearse the approved monthly, on-demand and encrypted backup paths on an isolated local system while the dashboard can sleep.

**Architecture** Neon schedules a due check through a restricted Railway dispatcher. A private Django worker processes committed work against Singapore PostgreSQL 17. The website wakes that worker directly after owner submissions. A separate Neon Function drains sealed backup requests into one private Railway bucket. Use local substitutes throughout this plan.

**Tech stack** Existing Python 3.13, Django 5.2, Psycopg 3, PyNaCl, Gunicorn, WhiteNoise, PostgreSQL 17, uv, pytest, Playwright and Docker. Proposed additions are TypeScript on Node.js 24 for both Functions, npm lockfile, pg and the modular S3 client for export only.

**Spec and evidence** [Approved design](../superpowers/specs/2026-12-14-hosting-architecture-design.md), [foundation](../PILLAR.md), [F-01–F-07 and backups](../FEATURES.md), [technical blueprint](../TECH.md), [validation gates](../VALIDATION.md), [provider decision](../hosting-sandbox-research.md), [local prerequisite](2026-12-12-phase-4-local-readiness.md), [runbook](../../infra/validation/runbook.md). Reuse only the failure cases from the [superseded Google draft](2026-12-12-idle-scheduling-zero-charge.md).

## Scope and constraints

- One owner, synthetic links and disposable keys. Set `MEGA_MODE=simulated`, `NOTICE_MODE=simulated`, `MEGA_LIVE_ENABLED=false`, `MEGA_SCHEDULING_ENABLED=false`. Keep live access, MEGA files, real credentials, other owners, invitations, production data and Phase 6 out. Preserve the 7 December 2026 personal V-03 waiver. Permission, inactivity credit and file retention remain unverified. Reassess immediately if MEGA replies.
- Strict zero-charge exposure. No accounts, payment method, billing, provisioning, deployment, registered triggers, bucket access, external monitoring or delivery. No fourth Railway service, polling worker, other provider or paid fallback. GitHub Actions stays CI-only. Use isolated network fixtures for runtime checks. No secret values, raw identifiers or request dumps in logs, browser storage, fixtures or evidence.
- Keep scheduled work at 01:00 Asia/Manila on the 23rd, with the existing midnight cutoff, confirmation flow, strictly future opt-in and sequential roster. Keep manual and verification submission separate from monthly eligibility. Apply the approved deadline to all never-started requests, including local CLI processing.
- Recovery work deferred by the owner on 14 December. Preserve encryption and retention. No independent storage, download, custody policy, recovery objectives, restore tooling or exercises here. Loss of the database may require setup, relinking, verification and schedule configuration from scratch. History and duplicate guards may be lost. Stop old triggers and workers, treat uncertain activity as unknown and require explicit future participation from a paused installation.

## Dependencies and blockers

**Approved 14 December 2026** The owner authorized local implementation on `codex/phase4b-hosted-runtime`. Immediately before switching, compare HEAD, local main, origin/main and remote main to `6a99679`. Capture names, staged status and SHA-256 of all changed and untracked files. Use `git switch -c codex/phase4b-hosted-runtime` in this checkout and compare again. Preserve every byte across the switch. Investigate any drift without resetting, cleaning, stashing or overwriting owner work.

**Local commits approved 14 December 2026** The owner authorized one documentation checkpoint covering the original seven files and this plan, then one scoped commit per reviewed milestone with its evidence. Verify paths and staged diff before each. No push, merge, PR or new hosted run.

**Provider constraints checked 14 December 2026** These affect the local contracts. Hosted evidence remains a later approval.

| Source | Consequence |
| --- | --- |
| [Railway Free](https://docs.railway.com/pricing/free-plan), [sleep](https://docs.railway.com/deployments/serverless), [private network](https://docs.railway.com/networking/private-networking), [edge headers](https://docs.railway.com/networking/public-networking/specs-and-limits) | Three services consume all slots. No continuing Free cron. Model private wake, initial 502, outbound inactivity for 5–10 minutes and connection closure. Verify actual private routing, trusted ingress and outbound PG access later. |
| [Neon connections](https://neon.com/docs/connect/connection-pooling), [TLS](https://neon.com/docs/connect/connect-securely) | Transaction pooling breaks session locks. Require direct verified connections and trusted roots. Fail on a pooler hostname for locked work. |
| [Neon runtime](https://neon.com/docs/compute/functions/overview), [environment](https://neon.com/docs/compute/functions/environment-variables), [limits](https://neon.com/docs/compute/functions/reference/runtime-limits) | Singapore and Node 24 are supported. Use separate Functions-only deployments without attached Postgres. Attached Postgres supplies owner rights through both URLs. Reject either variable even if the other is overridden. An isolate can disappear between invocations. |
| [Schedule](https://neon.com/docs/compute/functions/triggers/schedule), [trigger delivery](https://neon.com/docs/compute/functions/triggers/overview) | Public POST arrives without application credentials. Only the Neon edge strips client trigger headers. Invocation ID correlates retries, which may arrive out of order for up to 72 hours. A successful response ends provider retries. Later reconciliation needs its own wake. |
| [Bucket capabilities](https://docs.railway.com/storage-buckets), [billing](https://docs.railway.com/storage-buckets/billing) | No object locks, versioning or server-side encryption. Exact conditional PUT behavior and effective key scope require proof. Stop hosted use if atomic create-only writes or one-bucket isolation fail. Lifecycle deletion at UTC midnight cannot enforce exact application expiry. Credit exhaustion suspends access. Limited Trial eligibility differs between guides. Require continuing Free. |
| [Outbound restrictions](https://docs.railway.com/networking/outbound-networking) | Free excludes SMTP. Leave independent monitoring and email providers unselected. Simulated signals cannot prove delivery. |

## Files and responsibilities

Paths below use `app/` for `src/megalogin/`, `fn/` for `infra/neon/` and `lab/` for `infra/validation/`. Brace groups list individual files. New names and operating intervals are proposals.

| Path | Change | Responsibility |
| --- | --- | --- |
| `app/config/`, `lab/grants.sql`, `lab/local_smoke.py` | Extend | Role-specific settings, web launch, verified TLS and permission tests |
| `app/runtime/` | Create | Small shared signing and transport module, standalone dispatcher and private worker entry points |
| `app/{activity,mega}/`, `app/accounts/views.py`, `app/templates/` | Extend | On-commit hints, existing durable work, deadline reconciliation and owner display |
| `fn/{scheduler,exporter}/`, `fn/test/` | Create | Independently bundled handlers and synthetic provider contracts |
| `lab/`, `tests/`, `scripts/ci/` | Extend | Disposable rehearsal, failure injection, measurement and regression |
| `infra/railway/`, `README.md`, `docs/{FEATURES,TECH,VALIDATION,ROADMAP}.md`, this plan | Prepare or update | Disabled examples, operating instructions and evidence |

## Review focus

1. A duplicate arrives after dispatcher restart or while work is busy. A replay must never start a second attempt or count as completion (M2–M3).
2. A link lock or a previous account consumes the last second before expiry. Read time again under lock and distinguish a running claim (M4).
3. The owner retries while the dashboard, history and calendar preview still see an old queue row. Show one consistent deadline with no GET writes (M4).
4. A trigger claims a valid occurrence but has a forged origin or unexpected owner authority. Reject before any outbound call (M5–M6).
5. A final PUT succeeds before a crash, or deletion is suspended during rotation. Recover by digest and fence stale writers without a fourth write or loss of good copies (M6–M7).

## Tasks

For each unchecked behavior step, give a fresh implementer the listed files, inputs, tests, safety constraints and exact acceptance checks. Record the focused failure before changing behavior. Run the same check green and refactor on green. Use a separate disposable PG17 database per concurrent suite. Freeze migration files during any full run. Compare collected IDs against the saved baseline at each milestone. Review tracked and untracked changes first for specification compliance, then independently for code quality. Return findings to the implementer with regression tests and obtain scoped re-review. Update this ledger, the roadmap and relevant governing docs before marking a milestone complete.

### Task M1 · Hosted runtime configuration

**Files** Add `app/config/{hosted,hosted_worker,hosted_migration,start_hosted_web}.py` and `tests/test_hosted_config.py`. Extend `app/config/runtime.py`, `lab/{grants.sql,local_smoke.py}`. Use `settings.py`, `worker.py`, `validation.py`, `start_web.py` in `app/config/` and the root Dockerfile as regression anchors.

**Interfaces** `hosted_database(role: str) -> dict[str, Any]` consumes explicit host, port, name, role-bound login, password and roots. New settings opt in by entry point. Keep current loopback defaults, local CA path and image default command.

- [x] Save sorted original node IDs outside Git using the collection procedure below. Test `test_hosted_rejects_unsafe_configuration` and `test_hosted_web_proxy_and_static` red with `uv run --locked pytest -q tests/test_hosted_config.py tests/test_validation_runtime.py tests/test_validation_roles.py`.
- [x] Require exact modes, separate keys, non-debug startup, valid PORT, explicit allowed host and matching HTTPS origin, trusted proxy handling, secure cookies, CSRF and WhiteNoise. Reject wildcard hosts, ambiguous forwarded headers, unexpected secrets, weak TLS and wrong roles without reflecting values. Suppress raw application IDs, headers, paths, bodies and driver errors in hosted logs.
- [x] Require direct PG17, verify-full and bounded connect timeout. Close web connections per request and task connections on every exit. Test the actual five identities including denied operations. Keep migration authority out of serving processes. Recheck grants with every added table.
- [x] Repeat tests green. Build the existing image and run the TLS smoke command below with valid and invalid CA, wrong hostname, static, invalid Host and role probes. Confirm no idle database sessions and no automatic migration on web startup.

**Evidence** 14 December 2026. PG17.12 focused command above via .venv had four new failures then eight passes in 25.49s after matching forwarded headers. The Linux grant probe failed as expected until UPDATE was restricted. Review exposed alternate DSNs and raw worker-key reuse. Three regressions failed in 12.34s, then all seven hosted tests passed in 45.16s. Scoped re-review approved both fixes and lowercase pooler coverage. Ruff and mypy (88 source files) passed. Collection 685, original 678 retained. `docker build -q -t megalogin:phase4b .` and `.venv/Scripts/python.exe -u infra/validation/local_smoke.py megalogin:phase4b` passed on the [rebuilt image](../VALIDATION.md#phase-4b-local-evidence).

### Task M2 · Restricted dispatcher

**Files** Add `app/runtime/{__init__,wake,dispatcher}.py` and `tests/test_dispatcher.py`. Keep `app/config/urls.py` free of wake routes.

**Interfaces** Standalone Gunicorn WSGI `megalogin.runtime.dispatcher:application` accepts only `POST /v1/due`. Use an empty body and signed headers. `send_wake(kind: WakeKind, event_id: str) -> bool` selects a fixed target from role configuration. Success means durable acceptance by the receiver.

- [x] Run `uv run --locked pytest -q tests/test_dispatcher.py` red for `test_only_signed_due_can_forward` and `test_cold_wake_and_lost_ack`. Boot without Django settings, database, account keys or bucket permissions.
- [x] Use separate random HMAC-SHA256 keys per hop. Sign version, sender, audience, method, path, Unix seconds, opaque event ID, nonce and empty-body digest in fixed order. Validate strict header grammar, constant-time MAC and ±60 seconds. Reject query parameters, overrides, extra payload, wrong audience, reused nonce, bad methods and untrusted destinations. Disable redirects and ambient proxies. Share deterministic Python/Node test vectors generated with ephemeral material.
- [x] Re-sign for the single private worker due path. Coalesce duplicates in a bounded short-lived cache. M3 supplies durable deduplication across restarts. Model three attempts total at 0, +2 and +6 seconds with bounded timeouts, fresh nonces and the same event ID. Retry transient failures only. Use one end-to-end deadline and count each hop, including cold dispatcher failures. Avoid multiplying retry loops across hops. Return minimal 202 only on acceptance, otherwise a sanitized denial or 503. Never imply account success.
- [x] Repeat green against an isolated HTTP substitute. Assert exactly zero downstream requests on denial and bounded calls on 502, timeout, lost response, redirect or refusal.

**Evidence** 14 December 2026. Both entry tests failed before implementation. `.venv/Scripts/python.exe -m pytest -q --tb=short tests/test_dispatcher.py` initially passed 10 in 3.79s. Review reproduced incomplete headers accepted as a response and missing first-hop timing coverage (5 failed in 7.75s). Final 14 passed in 9.95s. Zero calls on denial. A cold public 502, lost acknowledgement and successful retry consumed three public and two private calls within eight seconds. The private reply now requires one byte after commit. Scoped re-review approved both fixes. Ruff and mypy passed, 699 collected with all 678 retained.

### Task M3 · Private worker and owner wake

**Files** Add `app/runtime/{worker,drain}.py`, `app/activity/migrations/0008_worker_wake.py`, `tests/test_worker_wake.py`. Extend `app/activity/{models,services,worker_service,batches}.py`, `app/mega/{services,worker_service}.py`, `app/accounts/views.py` and `lab/grants.sql`. Reuse `app/activity/{locks,notice_delivery}.py` and the CLI services.

**Interfaces** Private WSGI `megalogin.runtime.worker:application` accepts dispatcher-only `POST /v1/due` and web-only `POST /v1/queued` under distinct keys. `drain_wakes() -> None` handles only these fixed scopes. No external clock, link, scenario, shell or command arguments.

- [x] Run `uv run --locked pytest -q tests/test_worker_wake.py tests/test_activity_batch.py tests/test_validation_scenarios.py` red. Test `test_commit_before_wake_and_disconnect`, `test_duplicate_after_restart`, `test_private_scope_and_interruption`. Require public app 404, rejection of cross-scope keys and no wake after rollback.
- [x] In hosted mode send a bounded hint after commit from `request_manual_mega_test` and `request_mega_link_verification`. Keep local command workflows. Show hosted queue acceptance without CLI instructions or a success claim. No sign-in inside a web process. On lost hints the durable requests survive and M4 governs their deadlines.
- [x] Add a worker-only receipt keyed by scope and opaque event ID with pending/completed timestamps, no account data. Commit before 202. Use one bounded, supervised drain in the private process, activated on start and on accepted work, including unfinished duplicate receipts. Protect the final empty check against a concurrent hint. Recover pending work on the next wake after process loss. Bound receipt retention beyond the replay horizon. No polling or reliance on in-memory state for correctness.
- [x] Serialize drains across processes via a distinct direct session advisory lock. Reconcile stale executions and verifications before new claims. Due passes call unscoped `process_scheduled_mega_runs` and one simulated `deliver_due_notices` pass. Queued passes use `process_manual_mega_tests` and `process_queued_verifications`. Preserve CLI entry points, session-loss guards, claim tokens, per-link exclusions and separate timestamps. A lock miss or incomplete roster cannot signal completion. New invocations re-evaluate current time. Stop claims on shutdown, finish bounded cleanup and close connections.
- [x] Repeat green. Use PG17 barriers, kill/restart and lost acknowledgement tests. Verify no open transaction during adapter work, one scheduled operation at a time, no replay after intent, no eligible link on a fresh installation and no idle polling. Test migration from 0007 and empty schema. Keep hosted entry points isolated until M4 passes.

**Evidence** 14 December 2026. PostgreSQL 17.12 focused suite using pytest -q tests/test_worker_wake.py tests/test_activity_batch.py tests/test_validation_scenarios.py tests/test_hosted_config.py. Initial failures 5 worker and 2 environment, then 26 passed after correcting a negative signer fixture. Independent specification and quality review found three gaps. Three regressions reproduced in 13.52s. Generation comparison caught an unfinished retry at unlock, the next-day locked link yielded one Missed and zero adapter calls on retry, and the blocked finalization released the drain lock on timeout and recovered without another attempt. All 29 passed in 66.78s. Scoped review approved both. Upgrade from 0007 and fresh schema passed. Post-commit hints 2, rollback 0, one verification after lost acknowledgement, process death after intent reconciled without replay. Docker image 538df1a3f0a6 passed local_smoke.py with private Gunicorn both scopes, duplicate coalesced, five PG17 TLS roles, receipt denials, worker lock/statement limits 2/15 seconds, negative CA and hostname, zero idle sessions. The 120s budget stops new claims and does not terminate work already started. Collection 709, all 678 retained including ten Chromium cases. Ruff format and lint 172 files, project mypy 96 files passed. An additional test-inclusive mypy run flagged three existing diagnostics at tests/test_activity_execution_worker.py lines 74 and 1469 outside the project scope.

### Task M4 · Expire never-started owner requests

**Files** Add `app/activity/deadlines.py`, `tests/test_request_expiry.py`, `tests/browser/test_request_expiry.py`. Extend `app/activity/{services,worker_service,transition,history,outcomes}.py`, `app/mega/{services,worker_service}.py`, `app/accounts/views.py`, `app/templates/accounts/dashboard.html`, `app/templates/activity/{_status,history}.html` and the retention tests below.

**Interfaces** `expired_at(row: Execution | MegaVerificationAttempt, now: datetime) -> datetime | None` is a pure projection. `expire_locked_requests(link: MegaLink, now: datetime) -> int` handles terminal writes in a caller-owned transaction. Use the existing cancelled state with a dedicated `request_expired` reason and finish time at the deadline. Expose expiry distinctly to the owner. Preserve the existing encrypted format and terminal history.

- [x] Run `uv run --locked pytest -q tests/test_request_expiry.py tests/test_activity_retention.py tests/test_activity_shared_migration.py tests/browser/test_request_expiry.py` red. Parameterize both queues at 899.999999, 900 and 900.000001 seconds, repeat wakes and check a delayed second claim in one pass.
- [x] Use manual `Execution.created_at` or verification `MegaVerificationAttempt.requested_at` plus exactly 900 seconds. Only queued rows without claim time or token qualify. Never expire scheduled or running work. Re-read server time after locking, before each claim, including when a previous account took time. Keep explicit test clocks isolated. Apply the existing 900-second interrupted-operation policy from claim time separately.
- [x] Respect MegaLink → Schedule → Execution → MegaVerificationAttempt lock order. Reconcile on submission, before claim, conflicting credential changes, calendar confirmation, overdue and current monthly checks. Preserve existing eligibility, verification evidence, scheduled dates, pause state and confirmed timestamps. No authentication, notice or monthly Missed from expiry itself. Treat persisted terminal history as recoverable under the existing change policy. Avoid duplicate backups on repeated reconciliation.
- [x] Project expiry using server time on dashboard, history, controls and transition preview. Show **Request expired before it started**, the deadline timestamp and both stages **Not attempted**. Allow a fresh owner-only CSRF POST with a new submission time. Keep GET free of business writes and hints. Check pagination, ordering, privacy, query count and ability to retry while the worker sleeps.
- [x] Repeat green. Race two workers, retry against claim, lock wait crossing expiry, stale completion, credential change and monthly eligibility at the boundary. Assert one terminal disposition for the old row, at most one fresh request and no duplicate sign-in. Run all manual, verification, batch, history and schedule tests plus Chromium.

**Legacy coverage** In `tests/test_activity_retention.py`, `test_active_work_remains_visible_across_simulated_clocks` prioritizes year-old queued rows, and `test_prune_reconciles_before_expiry_and_skips_active_work` expects the queued submission timestamp. Retain the original IDs. Preserve old running claims, fresh queued priority over future-dated completions, retention boundaries and pruning protections. Add separate expired projection and deadline ordering assertions. Check `tests/test_activity_history_views.py::test_empty_states` for mixed clocks. Preserve the local worker guidance in `tests/test_mega_verification_views.py::test_owner_queue_running_and_duplicate_conflict_flow` and add hosted-mode assertions. Document actual failing IDs, conflicting assertions and equivalent coverage before edits. No blanket time changes, skips, xfails or weakened checks.

**Evidence** 14 December 2026. PG17.12 expiry, retention, shared migration and browser paths initially 29 failed and 13 passed, then 42 passed in 38.70s. Both queues started at 899.999999 seconds and expired at 900 and 900.000001 without affecting running claims. In test_activity_retention.py, test_active_work_remains_visible_across_simulated_clocks now checks year-old queue expiry and fresh priority over future completions. test_prune_reconciles_before_expiry_and_skips_active_work observes the deadline and still checks queued storage and running protection. test_activity_history.py test_constant_queries[1] and [100] allow only claim_token IS NULL, retaining deferred value, ciphertext, query limit and pagination assertions. All four legacy conflicts reproduced before edits. Broad run over 35 files including Chromium had 612 passes and one new cursor assertion failure. Django timestamp signatures can change, so both cursors are now tested for identical page contents. Follow-up 74 passed in 76.17s. Reviewed fixes reproduced six failures for replay and midnight, corrected two contention fixtures and moved claim-state assertions outside the adapter. Expiry, browser at 360 and 1280 px, batch, manual services and views, verification views, retention, shared migration and worker wake then passed 117 tests in 128.18s. A stale retry form returned 409 after fast completion. Two concurrent retries produced one fresh operation. Credential and scheduled contention, interrupted operation handling, midnight rollover and read-only GET passed. Mixed-clock stale forms reproduced two failures, then 64 passed in 76.47s including both queue types, Chromium and dashboard query counts. Scoped specification and quality review approved. Collection 761, 678 original IDs retained, 11 Chromium in 10 files. Ruff 176 files and mypy 97 passed.

### Task M5 · Neon Scheduled Function

**Files** Add `fn/{package.json,package-lock.json,tsconfig.json,biome.json,trigger.ts}`, `fn/scheduler/{index,neon}.ts`, `fn/test/{trigger,scheduler}.test.ts` and `tests/test_scheduler_contract.py`. Keep provider configuration inert.

**Interfaces** [Node.js 24 fetch handler](https://neon.com/docs/compute/functions/get-started) with `fetch(request: Request): Promise<Response>`. A fixed monthly trigger uses `0 17 22 * *` UTC. Only M2's due operation is available. Derive an opaque stable event ID per validated occurrence, never send an execution time.

- [ ] Run `npm --prefix infra/neon test` and `uv run --locked pytest -q tests/test_scheduler_contract.py tests/test_dispatcher.py` red. Test December 22 at 17:00 UTC → December 23 at 01:00 Manila, year rollover and the December 23 16:00 UTC cutoff.
- [ ] Validate trusted Neon ingress with `X-Neon-Trigger-Invocation-Id`, matching body ID, exact path, POST, schema version 1, allowlisted schedule trigger ID/type and expected UTC `data.scheduled_at`. Model header stripping at a separate local ingress. Deny missing, spoofed, malformed, future and unrelated events. Ignore retry diagnostics and never echo them. Reject either `DATABASE_URL` or `DATABASE_URL_UNPOOLED`, storage, worker, migration and MEGA authority before networking.
- [ ] Sign the fixed dispatcher call. Simulate duplicate, delayed, out-of-order and lost deliveries through the real local dispatcher. Keep delivery retries distinct from application retries. No indefinite Retry-After extension. Test a separate due check at +20 minutes and a next-day check at 00:05 Manila with distinct expected trigger identities. The worker's own clock and PostgreSQL decide due, interrupted or missed. An expired day permits reconciliation only. A wholly absent month gets no fabricated successful batch or backup.
- [ ] Repeat green and run the Node checks below. Verify the scheduler bundle contains no exporter, database or bucket client and zero calls on denied input.

**Evidence** Pending. Record cross-runtime signature, provenance, timing and retry tests.

### Task M6 · Separate exporter and bucket adapter

**Files** Add `fn/exporter/{index,neon,queue,bucket}.ts`, `fn/test/{exporter,bucket}.test.ts`, `lab/bucket_stub.py` and `tests/test_export_contract.py`. Extend `app/activity/backup_requests.py`, `app/runtime/wake.py`, `lab/grants.sql` and Node lockfile. Reference `app/activity/{backup_export,backup_storage,models}.py`.

**Interfaces** Export-only `fetch` handler accepts authenticated empty drain hints after web or worker commit, plus a validated independent sweep. `drain(): Promise<number>` counts verified rows. The bucket adapter supports conditional create, bounded read and delete by opaque UUID only. No account invocation, application owner connection or decryption key.

- [ ] Run `npm --prefix infra/neon test` and `uv run --locked pytest -q tests/test_export_contract.py tests/test_backup_export.py tests/test_backup_retention.py tests/test_backup_requests.py tests/test_phase4_review.py` red. Exercise real restricted PG17 roles and an isolated S3-compatible HTTP substitute with no public route or credential fallback.
- [ ] Keep Python sealing and the committed queue. Retain local NOTIFY, Python drain and directory storage as the development option. Switch hosted hints only after commit. For comparisons use equivalent separate queues. Never run two implementations against one queue. Reject both injected URLs and unrelated privileges. Supply dedicated export and cleanup connections with verified TLS. Restrict SQL to necessary backup columns, deny digest and object identity changes by the exporter, and prove cleanup cannot read payloads. No new permissions to link or credential tables.
- [ ] Preserve session lock 472302 on a direct client through each pass, short claim transactions, conditional finalization by claim and status, 25 exports per pass and bounded deletion batches of 100. No bucket I/O in transactions. Stop on lock/session loss. Persist attempts before writing. Retry after 5 then 30 minutes from failure, maximum three writes including SDK retries. Reconcile stale claims at 15 minutes by readback first, including the final attempt. Close clients on all paths.
- [ ] Preserve format 1. Python limits encoded plaintext to 20,000,000 bytes. Sealed-box overhead is 48 bytes. Verify exact-limit and one-over fixtures, same ciphertext through Node without re-encoding, SHA-256 before PUT and after GET, truncated, oversized, corrupt and wrong-key cases. Only the isolated Python test may decrypt. Inspect allowlisted manifest, counts, history, dispositions and absence of secret canaries.
- [ ] Use a fixed HTTPS endpoint and bucket, explicit credentials, UUID hex plus `.sealed`, single PUT with `If-None-Match: *` and automatic SDK retries disabled. On an existing object verify identity and digest. No check-then-overwrite fallback. Test lost responses, conflicting bytes and orphan cleanup. Retain pending deletion state through suspension and retry after access resumes. Never delete unrelated objects or displace verified copies after failed replacement.
- [ ] Keep newest three verified per category by request time then ID. Automatic committed edits and owner **Back up now** copies expire at exactly 60 × 24 hours even while idle. Monthly copies never age out. Require one monthly request after the entire roster, including skips and a failed final link. Test rollback, duplicate form submission, concurrent edits, failed fourth replacement, out-of-order verification, 62-day monthly span and delayed cleanup. Repeat both suites green.

**Evidence** Pending. Record bytes, digest agreement, row transitions, grants, physical deletion backlog and zero account calls during retries.

### Task M7 · Integrated synthetic rehearsal and measurement

**Files** Add `lab/{hosted_smoke,usage}.py`, `tests/test_hosted_rehearsal.py` and `tests/test_hosted_usage.py`. Extend `app/activity/observer.py`, `tests/test_validation_scenarios.py` and [validation evidence](../VALIDATION.md).

**Interfaces** `uv run --locked python infra/validation/hosted_smoke.py megalogin:phase4b` launches disposable, network-isolated processes and returns a nonzero exit for any unmet expectation. Keep fault injection and accelerated clocks in the harness. No remote targets. Use an independent local collector of expected periods, committed completion signals and deadlines alongside the read-only DB observer.

- [ ] Run `uv run --locked pytest -q tests/test_hosted_rehearsal.py tests/test_hosted_usage.py tests/test_validation_scenarios.py` red. Distinguish a missing trigger, failed wake, unavailable DB, failed commit, completed adverse result, missing export and missing observation.
- [ ] With web stopped, simulate database unavailability then startup, cold 502, denied dispatch, duplicate trigger, acknowledgement loss and worker death before/after intent and commit. Assert one active scheduled adapter, exact per-link calls, separate partial and uncertain outcomes, stale reconciliation without replay, one missed day and a single final monthly copy. Measure web traffic as zero for scheduled work.
- [ ] Separately exercise owner edits during processing, browser exit, both expiries and retries, manual backup concurrent with batch completion, dropped export hint, exporter death, bucket suspension and failed cleanup followed by resumed access. Check simulated notice-only passes at +5 and +30 minutes after respective rejections, stale capture at 900 seconds and no retry of ambiguous delivery. Simulate missing first signal and monitor failure even when the app and DB are stopped. Model batch deadline 01:15, monthly backup 02:00 Manila and other backups +60 minutes. No observer starts account work.
- [ ] Compare single wake versus two additional attempts, +20-minute reconciliation and next-day check. Compare 15-, 30- and 60-minute export sweeps with and without lost hints. Offset sweeps away from the monthly wake and preserve a quiet interval before it. Record retry lag and deadline misses, especially a lost hint plus 5/30-minute backoff. No timing guarantee from a retry threshold.
- [ ] Repeat green and run the isolated command. Report one-link, five-link and failure workloads. Measure local cold latency, process CPU, peak memory, network bytes, database sessions, attempts, object and deletion counts, idle traffic and all exits. Separate modeled Railway service-minutes, idle tails, outbound traffic and storage from Neon CU-hours, transfer, invocations and active/waiting time. Count overlapping wake windows once per resource. Reproduce the prior 1,488 × 7/60 × 0.25 = 43.4 CU-hour illustration before replacing assumptions. Local timings cannot establish actual sleep, consumption or cost.

**Evidence** Pending. Record exact environment, scenario results, resource table and proposed cadence with limitations.

### Task M8 · Hosted validation preparation and final regression

**Files** Add `infra/railway/{web,dispatcher,worker}.toml`, `lab/hosted-environment.md`, `tests/test_hosted_inventory.py` and `scripts/ci/functions.sh`. Review `fn/{scheduler,exporter}/neon.ts`, `Dockerfile`, `.dockerignore`, `.github/workflows/pr-ci.yml`, `scripts/ci/{qa,image,secrets}.sh`. Update `lab/runbook.md`, `README.md`, governing docs and this ledger.

- [ ] Run `uv run --locked pytest -q tests/test_hosted_inventory.py` red for unsafe settings, public worker, extra service, shared credentials, enabled schedules, auto-deploy, absent cleanup or paid fallback. Prepare inert config examples using the existing image and explicit per-service entry points. Include only placeholder variables, build/runtime separation, role and route matrix, trigger identities, retry limits and kill switches. Keep Functions deployment separate from CI. Add locked Node checks to the existing QA path without weakening the five checks.
- [ ] Document a future separately approved cardless Free preflight. Check actual regions, grants, effective injected environment, PG17 connectivity, trusted ingress, protected private wake, true conditional PUT, bucket suspension and shared quota enforcement. Require a real monthly occurrence with owner computer off, web asleep and database idle. Separate synthetic rehearsals from witnessed independent alerts and application receipt. Stop on uncertainty, payment, forced upgrade or failed isolation.
- [ ] Document abort and teardown order. Disable triggers and hints, stop new claims, reconcile uncertain work, revoke access, inventory pending objects, remove only approved resources and verify absence including retention windows, delayed usage and the first closed cycle. No commands against actual infrastructure. Repeat inventory tests green.
- [ ] Obtain independent whole-change specification and quality reviews. Reproduce findings red, fix, re-run affected checks and obtain scoped re-review. Freeze implementation, migrations and test inventory. Run the full matrix below, finishing with one consolidated regression on a fresh PG17 database. Repeat affected verification and the consolidated run after any behavioral fix.

**Evidence** Pending. Record exact commands, versions, durations, totals, review disposition and outstanding hosted gates.

## Verification matrix

Use the [local setup](../../README.md) with disposable PG17 and generated role-specific keys. Record equivalent Windows commands if a Linux script cannot run. Keep credentials and raw artifacts outside Git.

| Check | Command and required result |
| --- | --- |
| Collection | `uv run --locked pytest --collect-only -q -p no:cacheprovider`. Save only node IDs, sorted ordinally, UTF-8, LF joined without final LF. Compare sets, require zero missing original IDs including all ten Chromium cases across nine files. Do not use cached counts. |
| Python and Django | `uv sync --locked`, `uv run --locked ruff format --check .`, `uv run --locked ruff check .`, `uv run --locked mypy src manage.py`, `uv run --locked python manage.py check` for default and each relevant isolated role. Run `check --deploy --fail-level WARNING` for ci_deploy, validation and hosted web settings. Require negative-mode checks and no warnings. |
| Schema | With the migration role, run `uv run --locked python manage.py makemigrations --check --dry-run`, `migrate --noinput` and `migrate --check` through manage.py. Test empty and previous schemas. Verify PG17 version, TLS, permissions and denial matrix. |
| Node 24 | In `infra/neon/` run `npm ci`, `npm run format:check`, `npm run lint`, `npm run typecheck`, `npm test`, `npm run test:integration`, `npm run build`, `npm audit`. Require isolated scheduler and exporter builds, cross-runtime contracts and no unresolved findings. |
| Container and scanners | `docker build -t megalogin:phase4b .`, `uv run --locked python infra/validation/local_smoke.py megalogin:phase4b`, M7 rehearsal and `bash scripts/ci/image.sh` including pinned Trivy. Run pinned Gitleaks directory scan on deliverables including untracked files and `bash scripts/ci/secrets.sh` for authorized commit ranges. Record image digest and scanner database freshness. |
| Python dependencies | Export locked requirements to a temporary file with `uv export --locked --no-emit-project --no-hashes -o <file>`. Run `uv run --locked pip-audit --strict --no-deps --disable-pip -r <file>`. Document any unavailable audit input or findings. |
| Regression | Run `bash scripts/ci/qa.sh` or recorded equivalents, `uv run --locked pytest -q tests/browser` with Chromium and finally `uv run --locked pytest -q --tb=short` with every original and added case in one run. Require no unexpected omissions, failures or skips. Never add overlapping results. |
| Documentation | `git diff --check`, untracked whitespace and relative link checks. Verify approvals, evidence and open gates agree across documents. |

## Acceptance criteria

- [ ] M1–M4 demonstrate fail-closed configuration, least privilege, authenticated private execution, truthful status and precise expiry under concurrency.
- [ ] M5–M6 demonstrate isolated Functions, schedule and backup parity, bounded retries, verified readback and safe cleanup using synthetic data.
- [ ] M7–M8 demonstrate the complete local failure matrix, measurements, inert deployment configuration and a separately gated runbook.
- [ ] Original test inventory retained, new coverage and consolidated run recorded. Independent reviews and scoped re-reviews have no unresolved required changes.
- [ ] V-01 and V-02 remain open for actual hosted evidence. V-03 remains waived and unverified. Recovery, external delivery, cloud setup and live work carry no implied approval.

## Progress log

Resume at the first unchecked step after verifying the current working tree. Append one row per meaningful checkpoint with command, actual outcome, correction, review and next action. Link long synthetic results from the relevant task. Record failures even after they are resolved.

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-14 | Baseline | `git status --short --branch --untracked-files=all` showed main, six modified documents and the untracked design, nothing staged. Initial sandbox DNS failed. Read-only `git ls-remote origin refs/heads/main refs/pull/10/head` confirmed remote main at `6a99679` and PR #10 at `7e76c92`. Local main and origin/main match. `git merge-base --is-ancestor 2ce55e6 7e76c92` exited 0. HEAD and PR head share tree `7c74645519504707ed38d7967d8b3461e45f95cf`. | Preserve all incoming work. |
| 2026-12-14 | [PR #10](https://github.com/SamAnaniasCases/MegaLogin/pull/10) and [Actions](https://github.com/SamAnaniasCases/MegaLogin/actions/runs/49282822989) | GitHub jobs API reported completed success for Scaffold QA, Dependency audit, Image migration and scan, Secret scan and PR baseline on `7e76c92`. | Existing run only. |
| 2026-12-14 | Local inventory | Initial collection failed on missing DJANGO_SECRET_KEY. Using ephemeral shell settings, `.venv/Scripts/python.exe -m pytest --collect-only -q -p no:cacheprovider` collected 678 in 6.58 s, ten Chromium cases in nine files. Sorted ID SHA-256 `200223ADBDBEBF1B47813A7F846AFC34F30E6041714AABDAB24D263507CA7005`. Local Node v24.18.0, npm 11.16.0, PyNaCl crypto_box_SEALBYTES 48. | Collection only. Save full ID list before code edits. |
| 2026-12-14 | Design review and draft | Reviewed the seven incoming documents, domain services, local runtime, grants, prior validation and provider contracts. Only this plan and the roadmap were edited. | Await plan and branch approval. Commit permission separate. M1–M8 unstarted. |
| 2026-12-14 | Plan checks | `git diff --check` exited 0. Checked all eight changed or untracked documents for trailing spaces and 139 relative file links with no missing paths. Eight milestones have evidence slots. Six incoming files outside the roadmap retained their SHA-256 hashes. The roadmap now links this plan and keeps the previous progress entries together in the table. | No branch, staging, commit, runtime change or hosted experiment. |
| 2026-12-14 | Approval | Owner approved local M1–M8, the in-place branch and nine local commits. Main and remote main rechecked at 6a99679. All eight SHA-256 hashes unchanged across the switch to codex/phase4b-hosted-runtime. | M1. No cloud, external delivery or Git publication. |
| 2026-12-14 | M1 · Hosted runtime configuration | Hosted settings, direct TLS and five local role checks passed. | M2. Actual proxy network and hosted access remain open. |
| 2026-12-14 | M2 · Restricted dispatcher | Standalone dispatcher and bounded signed requests verified on loopback. | M3 adds durable worker receipts. M5 owns scheduled retries. |
| 2026-12-14 | M3 · Private worker and owner wake | Private worker receipts, wake after commit and interrupted-work reconciliation passed local tests. | M4 adds the deadline for never-started requests. Hosted access remains closed. |
| 2026-12-14 | M4 · Expire never-started owner requests | Never-started owner requests expire at 900 seconds, with read-only display and protected retries. | M5 scheduled Function next. No cloud or live sign-in authorization. |
