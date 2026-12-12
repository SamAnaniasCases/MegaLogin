# Status, activity history, and attention notices (F-07) implementation plan

> **For agentic workers** Use `superpowers:subagent-driven-development` with independent review per task. Stop before pushing or opening a PR.

- **Roadmap phase** [5. Personal app with simulated MEGA](../ROADMAP.md#phase-timeline) · final milestone
- **Status** In progress
- **Created** 2026-12-12
- **Last updated** 2026-12-12
- **Completed** _Pending verification_

**Goal** Let the owner see what happened on each linked account, when sign-in and a full scheduled cycle were last confirmed, and which problems still need attention.

**Architecture** Keep verification attempts and executions as the history sources. Share one interpretation of their stage evidence across the dashboard, activity page and notices. Save one durable notice alongside each qualifying execution, then let a worker capture it independently of authentication and web requests.

**Tech stack** Python 3.13, Django 5.2, server-rendered HTML with local Bootstrap, PostgreSQL 17, Psycopg 3, uv, pytest-django, Playwright Chromium and the existing Alpine image. No new service or runtime dependency.

**Spec and evidence** [F-07](../FEATURES.md#f-07--status-activity-history-and-attention-notices) and [F-01 through F-06](../FEATURES.md), [PILLAR](../PILLAR.md), [TECH §§2, 4–12 and 14](../TECH.md), [validation gates](../VALIDATION.md), [F-04](2026-12-07-scheduled-mega-runs.md) and [F-05](2026-12-10-manual-mega-test.md).

## Scope and constraints

- One website owner, multiple personally owned links. Use only synthetic records, disposable PostgreSQL 17, ephemeral keys, deterministic clocks and isolated processes. Keep `MEGA_MODE=simulated`, `MEGA_LIVE_ENABLED=false`, `MEGA_SCHEDULING_ENABLED=false` and `NOTICE_MODE=simulated`. No outbound notice traffic, live scheduling, live MEGA, P-02, provisioning or deployment.
- Both pages must say “MegaLogin shows only what it observed in simulated mode (MEGA_MODE=simulated). Live MEGA remains disabled in Phase 5. These records do not prove MEGA inactivity credit or file retention.” Keep the independent reminder and direct [MEGA sign-in](https://mega.nz/login) guidance. Never follow that link in tests.
- Preserve all current authentication, targeted closure, overlap, pause, enablement, local-day and schedule advancement rules. Notice retries never retry sign-in. Web uses only the public credential key and version. Worker settings alone receive `CREDENTIAL_PRIVATE_KEY`. Notice code never loads a credential or uses the key to decrypt.
- Phase 5 can demonstrate local capture with the site closed. Receipt outside MegaLogin, timeliness when the worker stops, delivery cost and independent monitoring remain unverified release requirements. V-01/V-02 require a separate owner-approved session and billing boundary. V-03 was waived on 7 December 2026 and remains unverified. Record any new provider evidence in [VALIDATION](../VALIDATION.md).

## Dependencies and blockers

**Baseline verified on 12 December.** Clean `main` and remote `main` at `f8b82d3`. [PR #8](https://github.com/SamAnaniasCases/MegaLogin/pull/8) merged `356f5bb` with an identical tree. All five [hosted checks](https://github.com/SamAnaniasCases/MegaLogin/actions/runs/48943542402) passed. F-05 records 536 local passes including seven Chromium suites. F-05 is Done. The owner approved F-07 on 12 December.

### Approved decisions

On 12 December 2026 the owner approved all five recommendations, including the local feature branch and subagent-driven implementation. Hosted CI and merge remain outside this session.

| Decision | Approved for Phase 5 | Other option and consequence |
| --- | --- | --- |
| 1. Channel | A worker-only in-memory capture adapter and durable PostgreSQL status. Keep payloads transient. Choose an existing email inbox or webhook for Phase 6/7 only after checking privacy, cost and actual receipt. | Choose a future channel now to guide wording. Both real transports stay unavailable in Phase 5. |
| 2. Triggers | Only completed scheduled **Missed**, **Failed**, **Partial** and **Unconfirmed**, including stale-worker reconciliation. Show manual and verification problems on the site. | Also notify on manual uncertain closure or pause and verification challenges. Requires explicit event rules and a verification source with its own uniqueness guarantee. |
| 3. History and unlink | One `/activity/` page with per-link shortcuts. Retain 12 calendar months while linked and remove visible history and notices on unlink. Keep existing in-flight cleanup. | A dashboard-only list gets crowded. Retaining redacted tombstones would change TECH §4 and needs a retention decision first. |
| 4. Delivery and acknowledgement | A bounded pass after each successful scheduled worker command plus standalone `deliver_owner_notices` for retries and testing. No dismiss or acknowledge action. | Standalone only needs an extra invocation. A manual command pass is useful if triggers expand. Acknowledgement needs an owner-only CSRF-protected write and must never mark delivery or closure confirmed. |
| 5. Git and execution | Leave these three docs uncommitted for review. After approval, branch from current main as `codex/f07-status-activity-notices`, commit docs first there, then implement with Superpowers subagent-driven development and independent review per task. | Follow F-05’s local docs-first commit on main and then a feature branch if explicitly preferred. Native execution in one session with a final independent review is also available. No push, PR or merge in this planning session. |

## Owner-visible behavior

| Question | Source and display rule |
| --- | --- |
| What can run now? | Show current **Pending verification**, **Verified** or **Authentication required** independently of **Disabled**, **Scheduled**, **In progress** or **Paused**. Show the plain reason, recovery step and unavailable next date for a pause. Keep the next planned local date, named zone and UTC when scheduled. Manual work never changes automation to In progress. |
| What happened? | Name **Verification**, **Manual test** or **Scheduled run**. Show **Queued**, **Running** (existing In progress wording may accompany it) or **Cancelled** separately from completed results. Show both stages, including **Not attempted**. A superseded result stays identified as such. Label current status separately from historical observations. |
| What counts as partial? | For the intended account, confirmed sign-in with failed or unconfirmed closure displays **Partial** plus the exact sign-out stage and possible-open-session warning. A missing closure attempt stays **Not attempted** with uncertainty visible. Both confirmations are required for **Successful**. Rejection, challenge and mismatch are **Failed**. An elapsed slot is **Missed** with both stages **Not attempted**. Interrupted or indeterminate authentication is **Unconfirmed**. Never infer session safety from a default stage. |
| When did sign-in last succeed? | **Last confirmed sign-in** includes intended-account verification, manual and scheduled sign-ins, even with failed or uncertain closure. Preserve earlier evidence across a later failure, miss or credential edit. Exclude mismatches, lost claims and results already stale at completion. Do not infer it from current verification state, a claim or a due date. |
| When did a scheduled cycle last succeed? | **Last successful scheduled run** reads only `Schedule.last_successful_scheduled_run_at`. Keep its existing current-credential, enabled and both-confirmed write rule. A manual test, verification, miss, partial result or notice never writes it. |
| What if there is no data? | On a new link say “No attempt yet.” After verification alone say “No manual test or scheduled run yet.” Use “No activity in the last 12 months” if earlier activity may have expired. Distinguish no confirmed sign-in, an empty filter, expired history and a missed slot with no authentication. Keep “None yet” for the existing scheduled-success field. Avoid an all-time claim after retention. |
| Is action still needed? | Show a per-link attention count with the latest unresolved reason, date, safe next step and link to all matching events. Older delivery problems remain discoverable after a newer success. Distinguish “Pending capture”, “Captured in simulation”, “Capture failed” and “Capture unconfirmed”. Capture never proves delivery to a person or resolves the underlying run. |

## Files and responsibilities

Paths below and in tasks use `app/` as shorthand for `src/megalogin/`. Test paths are relative to the repository root.

| Path | Change | Responsibility |
| --- | --- | --- |
| `app/mega/models.py`, `app/mega/migrations/0003_link_signin_observation.py`, `app/mega/worker_service.py` | Modify, create migration | Independent sign-in summary and observed time in the shared cycle |
| `app/activity/models.py`, `app/activity/migrations/0003_notice.py` | Modify, create migration | Durable notice, constraints and indexes |
| `app/activity/outcomes.py`, `app/activity/notices.py`, `app/activity/worker_service.py` | Create first two, modify worker | Shared safe classification, transactional enqueue and sign-in recording |
| `app/config/settings.py`, `app/activity/apps.py`, `app/activity/checks.py`, `app/activity/notice_delivery.py` | Modify first two, create last two | Guard configuration, capture, retry and recovery |
| `app/activity/management/commands/` | Modify scheduled command, add delivery and retention commands | Bounded worker entry points |
| `app/activity/history.py`, `app/mega/services.py`, `app/activity/services.py` | Create history, modify reads | Scoped timeline, retention and bounded summaries |
| `app/accounts/views.py`, `app/activity/views.py`, `app/activity/urls.py`, `app/templates/accounts/dashboard.html`, `app/templates/activity/history.html` | Modify, create history template | Owner-only status, filters, attention and navigation |
| `tests/`, `tests/browser/`, `scripts/ci/image.sh`, `scripts/ci/qa.sh`, `README.md`, this plan and [roadmap](../ROADMAP.md) | Extend | Regression evidence, local instructions and scope |

## Review focus

1. A wrong account may return a confirmed stage. Never credit that link, even when closure fails (Tasks 1, 5).
2. The manual worker also reconciles stale scheduled work. Both entry points must create the same single notice (Task 2).
3. A worker dies after capture but before saving. A second worker must preserve uncertainty and reject a late success (Task 3).
4. Tied timestamps, edited zones and old records can reorder history or hide real problems. Keep deterministic pages and distinguish recorded times from planned times (Tasks 4, 5).
5. Unlink during claim or delivery must never recreate the account, queue a run or expose identifiers (Tasks 3, 4, 6).

## Regression contract

**No existing assertion needs removal or weakening.** Preserve all 536 collected cases and all seven existing browser files. Add focused tests where existing assertions check only text presence.

- F-01 and scaffold keep private access, expiry, setup, session and sign-out checks. F-02 keeps credential lifecycle, isolation and cascade deletion. F-03 keeps exact verification guidance, challenge behavior and strict card counts. F-06 keeps calendar, preview, date formatting and schedule immutability checks.
- F-03/F-04/F-05 worker tests in `tests/test_mega_verification_worker.py`, `tests/test_activity_execution_worker.py` and `tests/test_activity_manual_test_worker.py` expect stored `unconfirmed` for `signout_unconfirmed`. Preserve the raw observation, CLI schema and failure mapping. Change the **displayed overall result** and notice summary using the two stages. Keep “Session closure not confirmed” and “Sign-out: Unconfirmed”. Existing view and Chromium substring checks still apply. Assert the **overall badge itself** reads Partial in the new tests.
- Keep conditional “Latest verification”, “Latest manual test” and “Latest scheduled run” rows, one Pending verification and one Disabled on untouched cards, scoped direct links, button states and alert text. Place general simulation copy outside cards. Preserve the F-06 test that excludes “None yet” from a card with a scheduled success.
- Preserve the exact two-query three-tuple contract for `list_owner_mega_links_for_dashboard`, one query per nonempty latest-execution helper and three for `build_dashboard_context(request, owner=owner)` in both execution and manual view suites. Preserve zero ciphertext reads, all existing constraints and both workers’ transaction, overlap and cleanup assertions.

## Tasks

Before Task 1, capture baseline node IDs and run `uv run --locked pytest -q` on the approved branch with a fresh disposable PG17 database. Expect 536 passes including seven Chromium files. Use the same isolation for each task. Each test step gives the required assertions. Run the named command before implementation, confirm the expected missing behavior, then rerun it after the change. Record the date, command, result and commit under Evidence. Commit only that task’s reviewed files after green checks.

### Task 1 · Distinguish confirmed sign-in from completed cycles

**Files** `app/mega/{models.py,worker_service.py,migrations/0003_link_signin_observation.py}`, `app/activity/{worker_service.py,outcomes.py}`, `tests/test_activity_observations.py`.

**Interfaces** Extend `AuthCycleResult` with `signin_confirmed_at: datetime | None = None`. Add `record_confirmed_signin(link: MegaLink, result: AuthCycleResult) -> None` in the shared worker module. In `outcomes.py`, expose `describe_outcome(row: Execution | MegaVerificationAttempt) -> OutcomeDisplay`, a frozen value with kind, status, overall label, both stage labels, reason, action and closure warning.

- [ ] Write `test_confirmed_dates_diverge` using distinct UTC instants. Verify A at t1, complete a scheduled cycle at t2, then a manual success at t3 and scheduled uncertain logout at t4. Assert the two dates respectively equal `(t1, None)`, `(t2, t2)`, `(t3, t2)` and `(t4, t2)`. Repeat with failed logout, no schedule, later misses, an older completion, rotation and a second link. Test sign-in at t4 and closure at t5 separately.
- [ ] Write `test_stage_evidence` for every behavior-table row, including mismatched identity with confirmed sign-in and failed logout, a missing session handle, stale claims, interrupted verification, unknown codes and a thrown logout exception. Assert `display.overall == "Partial"` and `display.signout == "Unconfirmed"` for the matching-account case. Preserve the stored outcome. Run `uv run --locked pytest -q tests/test_activity_observations.py` and confirm red.
- [ ] Add nullable `MegaLink.last_confirmed_signin_at` without a default or destructive backfill. Capture the UTC observation immediately after the simulated response in memory, using the injected worker instant for deterministic runs. Always perform existing targeted logout before any database write, even on a clock or mapping error. Only propagate a timestamp after matching the intended identity.
- [ ] In `_persist_verification_result`, `_persist_scheduled_result` and `_persist_manual_test_result`, update only the locked link’s summary when the claim still owns a current, matched confirmation and the new time is later. Keep the scheduled-success writer intact. Do not reset a historical confirmation on credential edit. For legacy rows lacking an exact observation, show “Confirmed by [completion time]” from the newest eligible retained `finished_at` only, with a clear precision label. Never invent a sign-in instant.
- [ ] Implement the table in one allowlisted mapper. Use fixed explanations for challenge, rejected credentials, mismatch, unavailable service, interruption, failed closure, elapsed day and superseded work. Unknown values get a generic uncertainty message. Keep codes internal. Rerun the focused command and `uv run --locked pytest -q tests/test_mega_verification_worker.py tests/test_activity_execution_worker.py tests/test_activity_manual_test_worker.py`. Require all green and existing idle-transaction checks intact.
- [ ] Commit as `Record confirmed sign-ins independently of scheduled success`.

**Evidence** Pending. Record both clock sequences and the mismatch exclusion.

### Task 2 · Persist and deduplicate attention in the result transaction

**Files** `app/activity/{models.py,migrations/0003_notice.py,notices.py,worker_service.py}`, `tests/test_activity_notice_models.py`, `tests/test_activity_notice_enqueue.py`.

**Interfaces** `enqueue_scheduled_notice(execution: Execution) -> Notice | None` consumes the locked completed row inside its existing transaction. No delivery side effects.

- [ ] Write `test_notice_constraints` using real PostgreSQL inserts and savepoints. Expect `IntegrityError` on duplicate execution/channel even with different event kind, non-capture channel, invalid kind/status, invalid attempt range, half a claim, missing required dates or a retry on a terminal state. Prove two links or two missed periods can each have a notice. Inspect actual indexes and field allowlist.
- [ ] Write `test_atomic_attention` covering all four scheduled triggers, multiple elapsed periods, stale scheduled recovery from either command, mid-flight credential edits and a lost claim. Verify `Notice.objects.filter(execution=event).count() == 1` after duplicate ticks and concurrent writers. Inject faults before and after insertion. From a second connection verify neither a terminal execution nor its schedule transition becomes visible without its notice. Recover a rolled-back running claim through stale reconciliation without another login. Require zero rows for success, queued, running, cancelled, manual, verification or deleted links.
- [ ] Run `uv run --locked pytest -q tests/test_activity_notice_models.py tests/test_activity_notice_enqueue.py` and confirm red.
- [ ] Add `Notice` with UUID key, non-null `execution` FK (`CASCADE`), `event_kind` (missed, failed, partial, unconfirmed per displayed classification), `channel=simulated`, `status` (pending, sent, failed, unconfirmed), `attempt_count`, nullable UUID `claim_token`, `claimed_at`, `last_attempt_at`, `next_attempt_at`, `sent_at`, plus `created_at` and `updated_at`. Store no address, MEGA identifier, body, raw error, key, credential, session or provider response. Enforce `UniqueConstraint(fields=["execution", "channel"])`. Index due work, outstanding claims and creation age.
- [ ] Enforce vocabulary and state shapes with database checks. Attempts range from 0 to 3, with last-attempt time iff positive. Fresh pending has a due time equal to the injected result time and zero attempts. A claimed pending row has both claim fields, a positive count and no due time. Only failed rows below the cap get another due time after an attempt. Sent alone has a capture time. Sent, unconfirmed and exhausted failure have no retry or claim.
- [ ] Call the helper inside `_persist_scheduled_result`, `reconcile_overdue_schedules` for each new miss and `reconcile_stale_executions` after the guarded save. Use the database key with `get_or_create` without resetting an existing status. Preserve lock order `MegaLink → Schedule → Execution → MegaVerificationAttempt → Notice`, skipping unused tables. No signals, post-commit enqueue gap or retroactive alerts for pre-migration results.
- [ ] Rerun the focused command. With `MigrationExecutor`, migrate from `mega.0002_mega_verification` and `activity.0002_execution` containing representative rows. Verify preserved values and empty notice queue. On a separate empty disposable PG17 run `uv run --locked python manage.py migrate --noinput`, inspect `sqlmigrate activity 0003`, reverse activity to `0002_execution` then mega to `0002_mega_verification`, reapply and run `migrate --check` and `makemigrations --check --dry-run` through the same runner. Review actual FK locks. Never reverse a populated owner database.
- [ ] Commit as `Queue one captured-channel notice per adverse scheduled execution`.

**Evidence** Pending. Record migration paths, constraint failures, rollback and concurrent deduplication results.

### Task 3 · Capture without a transaction and recover uncertain delivery

**Files** `app/config/settings.py`, `app/activity/{apps.py,checks.py,notice_delivery.py}`, `app/activity/management/commands/{deliver_owner_notices.py,run_scheduled_mega_runs.py}`, `tests/test_activity_notice_delivery.py`, `tests/test_activity_notice_commands.py`.

**Interfaces** `NoticeAdapter.capture(message: NoticeMessage) -> CaptureResult` returns captured, rejected or uncertain. `deliver_due_notices(*, now_utc: datetime, limit: int = 25, link_id: UUID | None = None) -> DeliverySummary` returns counts only. Pass the simulated scenario to the adapter through a keyword-only `scenario: str = "captured"` argument on that service. Worker invocation is `uv run --locked python manage.py deliver_owner_notices --settings=megalogin.config.worker`.

- [ ] Write `test_capture_boundary` with `django_db(transaction=True)`, separate thread connections and a barrier. Inside every adapter call assert `not connection.in_atomic_block` and `connection.connection.info.transaction_status == TransactionStatus.IDLE`. Two workers competing for one event produce one call. Check no locks prevent a concurrent unlink. Assert no MEGA, SMTP, Django email, HTTP or other external calls, even under misconfiguration.
- [ ] Write `test_delivery_recovery` for every transition below, just before and at each deadline, a late worker, wrong token, lost response and a second unaffected link. Write `test_worker_guards` for invalid role, missing/invalid worker key, invalid mode, live flags, naive clock, bad UUID and bounds. Assert zero claims and no adapter calls. Run `uv run --locked pytest -q tests/test_activity_notice_delivery.py tests/test_activity_notice_commands.py` and confirm red.
- [ ] Default absent `NOTICE_MODE` to simulated for existing processes. Reject blank or any other value through a registered `megalogin.activity.E001` system check for both roles and repeat the guard at worker entry and adapter construction, including direct calls and skipped checks. Keep existing `megalogin.mega.E001`–`E006`. Only construct the local capture sink. No configurable transport import, endpoint, recipient, secret or network fallback.
- [ ] Render from trusted enums and UTC dates only. Include event kind, scheduled period, observation time, a plain summary, simulation warning and direct action. For a miss use “The scheduled day passed without a sign-in. Sign in directly through MEGA now.” For uncertain closure say which stage succeeded and advise reviewing active sessions directly before resuming. Include the fixed URL `https://mega.nz/login`. No account label, link ID, address, URL parameters or free-form provider text. Keep captured messages in process for tests only. Worker output contains counts.
- [ ] Implement these transitions with bounded work, one committed claim per call and a guarded final update. Refuse an ambient transaction. Use `select_for_update(skip_locked=True, of=("self",))` on notice rows only. Check the live relationship and claim again before capture. Never recreate deleted rows.

| Boundary | Required result |
| --- | --- |
| Before claim commit | Rollback leaves a due row and no capture. Select oldest due first with UUID tie-break, at most 25 per invocation. |
| Committed intent | Increment attempts and persist token and time before calling. A second worker skips fresh claims. A crash before calling is indistinguishable from a lost response after restart. |
| Confirmed local capture | Conditional update matching pending, row and token sets `sent`, records `sent_at` and clears claim. Further passes do nothing. |
| Explicit rejection before acceptance | Persist `failed`. Retry at +5 minutes after attempt 1 and +30 minutes after attempt 2. Stop after attempt 3. Never sleep or retry within the same pass. |
| Timeout, exception of unknown effect, lost result or crash after capture | Set `unconfirmed` immediately if possible. Reconcile abandoned claims aged at least 15 minutes to unconfirmed in bounded batches on restart. No automatic resend. A late finalizer updates zero rows. |
| Unlink before or during capture | Skip a missing row. In-flight local capture may finish with an anonymous payload. Discard the result after deletion. No reinsertion or later retry. |

- [ ] Add standalone options `--limit` (1–25), `--link-id`, `--now` (aware ISO timestamp) and simulated `--scenario` (captured, rejected, uncertain). After the scheduled **command** commits, run one independent pass respecting its link and clock. Leave both worker service APIs, manual command and existing scheduled JSON intact. Capture failure cannot roll back a run or repeat authentication. Standalone retries also pick up scheduled notices reconciled by the manual worker. No web dispatch or background timer.
- [ ] Rerun both suites and the original scheduled and manual worker tests. Verify an empty command returns sanitized JSON with `processed == 0`, repeated invocation cannot resend, adapter exceptions never reach logs, and a fresh process sees the persisted state.
- [ ] Commit as `Capture simulated notices with bounded retry and crash recovery`.

**Evidence** Pending. Record idle status, failure timeline, stale recovery, negative settings and subprocess results.

### Task 4 · Read a bounded timeline and enforce retention

**Files** `app/activity/{history.py,services.py}`, `app/mega/services.py`, `app/activity/management/commands/prune_activity_history.py`, `tests/test_activity_history.py`, `tests/test_activity_retention.py`.

**Interfaces** `activity_page(owner: Owner, *, link_id: UUID | None, kind: str | None, attention: bool, cursor: str | None, now_utc: datetime) -> ActivityPage` returns scoped link choices, current summaries, up to 25 entries and a next cursor. `prune_activity_history --settings=megalogin.config.worker` removes one bounded batch using the same cutoff.

- [ ] Write `test_timeline_pages` with 51 interleaved attempts, manual and scheduled rows across links, including equal timestamps and the same UUID in different sources. Assert page lengths 25, 25, 1 with no duplicates or gaps. Cover a newer insert between pages, date or zone edits, misses sharing a reconciliation time, all filters, forged cursors, empty results and access using a synthetic unrelated owner reference. Never weaken the owner singleton to seed tests.
- [ ] Write `test_history_window_and_unlink` with exact cutoff, one microsecond before it, leap day, active claims, a paused link, a removed link and an unaffected link. Ensure expiry cannot reopen a current scheduled period. Run `uv run --locked pytest -q tests/test_activity_history.py tests/test_activity_retention.py` and confirm red.
- [ ] Scope **each** source by `link__owner=owner` and optional validated link before combining. Project matching typed columns with `values()` and `UNION ALL`, clearing model ordering. Use `finished_at`, else `claimed_at`, else `requested_at` for verification or `created_at` for executions. Keep due UTC and original local period separately. Do not imply today’s schedule zone was the original zone. Query notice state using the simulated channel only. Never fetch claim tokens, credentials or full provider data.
- [ ] Sort newest first by `(observed_at, kind, id)` descending. Apply strict lexicographic continuation in each branch before the union, fetch 26 and return 25. Sign the bounded cursor with the filter values. Use opaque UUIDs for link references. Recheck ownership on every request. Use only `verification`, `manual_test` and `scheduled` for kind, and `attention=1` for the attention list. Filter changes restart pagination. No unbounded merge, per-row fetch or total count.
- [ ] Apply a rolling 12-calendar-month UTC window to completed and cancelled records using the observation date, clamping 29 February to 28 February. Include the exact cutoff. Keep active work available for reconciliation. Use the same policy for latest rows, linked notices, delivery eligibility and browsing. For fixed-date April 2026 fixtures in `tests/test_activity_execution_views.py` and `tests/test_activity_manual_test_views.py`, freeze the read-side cutoff in those tests so wall-clock drift cannot expire their samples. Leave all existing assertions intact. Preserve current link and schedule summaries after detail expiry. Never treat a pruned delivery as sent.
- [ ] Implement explicit worker pruning of up to 100 expired source rows per pass, rechecking status under locks and cascading notices. Skip live notice claims and reconcile expired claims first. Exercise repeat passes. Never prune a row needed for an active claim or the current local month’s uniqueness guard. Do not change current verification, schedule or pause state. When details expire, retain plain recovery guidance for a current pause without asserting a historical cause.
- [ ] Preserve `remove_mega_link` hard deletion and existing scoped cleanup of a session already opened. Cancel unstarted work, delete ciphertext, cascade attempts, executions and notices, and keep late completions from recreating rows. No redacted history after unlink or inheritance on relink. Confirm new test, verify, scheduled and notice claims on the removed UUID do nothing or return 404. Check no impact on another link.
- [ ] Rerun the focused command. Require at most three SQL statements for `activity_page` including link choices, current state and notice information. Assert the same bound at 1 and 100 links with multiple pages using a forbidden-`ciphertext` SQL wrapper.
- [ ] Commit as `Read and expire owner-scoped activity across all three sources`.

**Evidence** Pending. Record pagination, retention, unlink races and SQL counts.

### Task 5 · Show the owner what happened and what to do

**Files** `app/accounts/views.py`, `app/activity/{views.py,urls.py,history.py}`, `app/mega/services.py`, `app/templates/{accounts/dashboard.html,activity/history.html}`, `tests/test_activity_history_views.py`, `tests/test_activity_attention_views.py`, `tests/test_activity_notice_privacy.py`.

**Interfaces** `activity_history_view(request: HttpRequest) -> HttpResponseBase` at `GET /activity/` named `activity_history`, with `link`, `kind`, `attention` and `cursor` query parameters. Reuse `build_dashboard_context` and existing per-link display helpers.

- [ ] Write `test_history_access` and `test_attention_survives_later_success`. Seed a missed or partial run followed by success on A and a clean B. Assert the older pending, failed or uncertain capture still appears only on A, with correct time, action, next date, pause reason and both stage labels. Assert a captured notice cannot hide a pause or imply owner receipt. Test the full behavior table on dashboard and history, including no links, first attempt, empty matches and unknown codes.
- [ ] Write `test_notice_canaries` using synthetic unique passwords, key material, ciphertext, addresses, simulated handles, challenge values, arbitrary failure text, HTML and thrown adapter messages. Scan rendered content, headers and redirects, logs, exception paths, command streams, history and notice rows, capture payloads and browser artifacts. Assert no secret or raw code reflection. Allow the existing private display label only in owner-facing account context and the underlying link record. The encrypted credential column remains confined to its existing storage path. Do not print failing canary values.
- [ ] Run `uv run --locked pytest -q tests/test_activity_history_views.py tests/test_activity_attention_views.py tests/test_activity_notice_privacy.py` and confirm red.
- [ ] Apply `@no_store`, `@owner_required`, then `@require_GET`. Anonymous and expired sessions redirect 302 to `/login/`. Non-owners including superusers get exactly 403 “Access denied.” before parsing filters. Return an explicit generic 404 response for inaccessible, missing or malformed link UUIDs so the outer cache decorator runs. Reject invalid, repeated or oversized filters and invalid cursors with generic 400. Assert `Cache-Control: no-store, private` on successes, redirects, denials, bad filters and 404/405 responses. A CSRF-valid POST gets 405, missing CSRF gets middleware 403, and neither writes activity. Keep existing form CSRF tests. Verify GET and refresh cause no business writes or adapter calls.
- [ ] Add an all-activity link and per-card filtered links. Use owner-only labels on the page, UTC `<time>` elements, semantic headings, labeled filters, keyboard navigation and a next-page link preserving filters. Render the behavior table with escaped text and accessible warnings. Use `rel="noopener noreferrer"` for direct MEGA links. Never put emails in URLs. No state mutation for reading, acknowledging or dismissing.
- [ ] Annotate the existing owner-scoped link query with correlated subqueries for legacy confirmation, unresolved notice count and most recent problem. Prioritize pending, failed and unconfirmed captures independently of the latest execution. Show latest capture state alongside its triggering run. For events predating the notice migration, say “No notice recorded” without implying success. Link to all retained adverse scheduled events, including captured ones. Preserve current pause and possible-open-session guidance separately. Use the same display rules in history. Avoid joining one-to-many rows into link cards.
- [ ] Rerun the focused command plus `uv run --locked pytest -q tests/test_activity_execution_views.py tests/test_activity_manual_test_views.py tests/test_activity_schedule_views.py tests/test_mega_verification_views.py tests/test_owner_sessions.py`. Assert the exact helper budgets above and at most 12 SQL statements per authenticated GET including session overhead, constant with link count. Inspect executed SQL through template rendering, pagination and error responses. Require zero `MegaCredential.ciphertext` queries from web reads or notice processing.
- [ ] Commit as `Show independent status, activity history and attention on private pages`.

**Evidence** Pending. Record authorization matrix, actual query counts, privacy checks and rendered outcomes.

### Task 6 · Exercise the full journey and verify the milestone

**Files** `tests/browser/test_activity_history_journey.py`, `scripts/ci/{qa.sh,image.sh}`, `README.md`, this plan and [ROADMAP](../ROADMAP.md). Reuse `scripts/ci/{postgres.sh,secrets.sh}` and `.github/workflows/pr-ci.yml`.

**Interfaces** Chromium against `live_server` with `service_workers="block"`, `restrict_to_server` and isolated worker subprocesses as in `tests/browser/test_activity_manual_test_journey.py`. Use a loopback-only disposable `postgres:17` instance with generated secrets and teardown. Never reuse a running personal database or pass keys in command arguments.

- [ ] Write the journey first. Verify anonymous denial, sign in, create A/B/C and confirm first-use copy. Verify A/B through `run_mega_verification`, leave C pending. Configure and enable A and B. On A run a successful manual test through **Test now** and `run_manual_mega_tests`, then a successful scheduled cycle and a subsequent scheduled uncertain logout. Use `--now` on the scheduled command at successive due instants after the manual test. The manual CLI has no clock option. Assert **Partial**, the exact unconfirmed sign-out, changed sign-in date, unchanged scheduled success, paused explanation and captured-only notice. On B miss a day with `run_scheduled_mega_runs`, verify both stages unattempted and duplicate invocation harmless. Confirm C is unchanged.
- [ ] In a separate scenario create pending work in an isolated worker subprocess through `process_scheduled_mega_runs`, which omits the automatic command pass. Run isolated `deliver_owner_notices` first with rejection, then at the retry deadline with uncertainty, reload and check truthful persistent banners. Seed enough synthetic observations for two pages, filter by link and kind, paginate, unlink B, confirm the old URL returns 404, sign out and revisit history. Check narrow and wide screens, keyboard order, focus, contrast and status announcements. Assert no unexpected requests, secret storage, console output or leaked subprocess values. Disable sensitive screenshots, traces and videos.
- [ ] Run `uv run --locked pytest -q tests/browser/test_activity_history_journey.py` against the candidate. Verify the new checks fail if the activity route or the overall Partial badge is missing. Require a pass, `blocked_requests == []` and web without a private key throughout. Keep database helper connections isolated from the browser event loop.
- [ ] Document the local capture commands, retry schedule, pruning, status glossary, no real delivery, direct reminder and release limits. Set simulated modes explicitly in CI. Extend Alpine smoke checks for empty delivery and pruning, negative notice mode and existing worker commands. Keep LF line endings.
- [ ] Run every verification group below on the candidate and after any fixes. Record actual results, scoped exceptions or blockers. Commit as `Verify simulated activity and notice recovery end to end`. Review the full branch, including migration and secret boundaries. Recheck final committed range for leaks.

| Group | Command or check and pass condition |
| --- | --- |
| Locked QA | Run `bash scripts/ci/qa.sh` in the supported Linux environment or record equivalent Windows checks. Require `uv sync --locked`, `uv run --locked ruff format --check .`, `uv run --locked ruff check .`, `uv run --locked mypy src manage.py` and `uv run --locked python manage.py check` clean. |
| PostgreSQL and roles | Repeat Task 2 migrations and rollback on disposable PG17. Run isolated `uv run --locked python manage.py check --settings=megalogin.config.worker` and `uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`. Verify negative E001–E006 individually, including web private-key rejection, invalid worker key, live MEGA and scheduling. Invalid notice mode must fail in both roles before dispatch. |
| Regression | Install Chromium with `uv run --locked playwright install --with-deps chromium` on Linux. Compare `uv run --locked pytest --collect-only -q` node IDs to the baseline. Run `uv run --locked pytest -q` and `uv run --locked pytest -q tests/browser`. Require all original 536 plus new cases, all seven prior suites plus the new journey, no hidden skips or weakened checks. |
| Dependencies and secrets | Run `uv export --locked --no-emit-project --no-hashes -o "$RUNNER_TEMP/locked.txt"` in CI scratch space and `uv run --locked pip-audit --strict --no-deps --disable-pip -r "$RUNNER_TEMP/locked.txt"`. Run `bash scripts/ci/secrets.sh` in a clean checkout with verified `PR_BASE_SHA` and `PR_HEAD_SHA` for both Gitleaks directory and Git scans. Require no findings. |
| Alpine | Run `bash -n scripts/ci/image.sh` and `bash scripts/ci/image.sh`. Require Dockerfile build, PG17 migration, web check, zoneinfo, isolated worker check, empty scheduled/manual/notice commands, empty pruning, negative E003 and notice-mode checks, and pinned Trivy image scan with exit 0. Record image digest and findings. |
| Completion | After authorization for a PR, verify hosted **Scaffold QA**, **Dependency audit**, **Secret scan**, **Image migration and scan** and **PR baseline** against its final head. Record review and merge commit. Update the roadmap with the dated Phase 5 result only after acceptance evidence. Keep live operation and cloud gates separate. |

**Evidence** Pending. Record exact test counts, browser checks, scans, image digest, review and hosted check link. No F-07 implementation checks have run during planning.

## Acceptance criteria

| F-07 requirement | Evidence required before checking off |
| --- | --- |
| [ ] Owner can tell verification, manual tests and scheduled runs apart per link, with current state, latest attempt, next date and empty states. | Tasks 4–6, mixed-source pagination, dashboard and Chromium journey |
| [ ] Confirmed sign-in with unconfirmed sign-out displays **Partial**. Only both confirmed stages can complete a cycle. Dates stay independent. | Tasks 1, 5 and 6, stage matrix, exact timestamp sequence and overall badge checks |
| [ ] A missed cycle creates one notice, preserves both previous confirmed dates and guides the owner to MEGA. All other approved adverse events are covered. | Tasks 1–3 and 6, PG17 atomicity, multi-month misses, duplicate triggers and worker subprocess |
| [ ] Failure or uncertainty remains visible. Capture is simulated, bounded, transaction-free and independent of sign-in. | Tasks 2, 3 and 5, constraint, retry, crash, idle-transaction and older-problem checks |
| [ ] Unauthenticated visitors see no history. Non-owners, removed links and malformed input expose nothing. History and deletion respect the retention policy. | Tasks 4–6, web matrix, CSRF, expiry, unlink and late-worker tests |
| [ ] Both pages and payloads use safe copy. No credential reads on status paths, secret leaks, delivery claims or policy guarantees. | Tasks 3–6, query budgets, canaries, simulated gates and browser checks |
| [ ] All regressions, migrations, local and hosted checks pass. Phase 5 evidence explicitly excludes real-world notice receipt and live operation. | Task 6, full QA table, reviewed PR and dated roadmap entry |

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-12 | Plan prepared | Checked branch, merge, hosted results, governing documents, worker paths, query contracts and existing assertions. Updated F-05 completion evidence and linked this draft from Phase 5. No feature code or data changed. | Owner review of decisions 1–5 before implementation. |
| 2026-12-12 | Owner approval | All five recommendations accepted. Created `codex/f07-status-activity-notices` from `f8b82d3` for the docs-first commit and implementation. | Verify all six tasks locally. Stop before push or PR. |
