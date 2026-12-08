# Scheduled MEGA sign-in and sign-out (F-04) implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task after owner approval. Steps use checkbox (`- [ ]`) syntax for tracking.

- **Roadmap phase** [5. Personal app with simulated MEGA](../ROADMAP.md#phase-timeline)
- **Status** In progress
- **Created** 2026-12-07
- **Last updated** 2026-12-08
- **Completed** _Pending verification_

**Goal** Execute due simulated monthly MEGA sign-in and immediate scoped sign-out cycles independently per linked account via an atomic worker command (`run_scheduled_mega_runs`) backed by a PostgreSQL 17 `Execution` model, reconciling stale interrupted runs and elapsed missed days without auto-replay or next-day catch-up, and surfacing per-link run status and separate stage outcomes on `/dashboard/` while keeping live MEGA disabled throughout Phase 5.

**Architecture** Extend `megalogin.activity` with pure local-day cutoff helpers (`calendar.py`), a purely additive PostgreSQL 17 `Execution` model (`models.py`, migration `0002_execution.py`) enforcing unique scheduled attempts per `(link, effective_local_period)`, at most one active execution per link, and confirmed-both-stages success invariants, an atomic worker engine (`activity/worker_service.py`) sharing transaction-free decrypt/sign-in/sign-out execution with `megalogin.mega.worker_service` under strict `MegaLink -> Schedule -> Execution` lock ordering, a worker-only management command (`run_scheduled_mega_runs`), and a bounded single-query dashboard integration (`accounts/views.py`, `templates/accounts/dashboard.html`) that preserves all 424 existing F-01/F-02/F-03/F-06 tests unchanged.

**Tech stack** Python 3.13 (`zoneinfo` + `tzdata`), uv, Django 5.2 LTS, PostgreSQL 17 (`psycopg`), `PyNaCl` (`SealedBox` X25519/XSalsa20-Poly1305), server-rendered Django templates, vendored Bootstrap 5.3.8 CSS, pytest-django, Playwright Chromium, Ruff, mypy, `pip-audit`, Gitleaks, Alpine Linux `Dockerfile`, and Trivy.

**Spec and evidence** [F-04 Scheduled MEGA sign-in and sign-out](../FEATURES.md#f-04--scheduled-mega-sign-in-and-sign-out), [F-06 Monthly schedule](../FEATURES.md#f-06--monthly-schedule), [F-07 Status vocabulary](../FEATURES.md#f-07--status-activity-history-and-attention-notices), [F-02 Linked MEGA account management](../FEATURES.md#f-02--linked-mega-account-management), [F-03 MEGA account verification](../FEATURES.md#f-03--mega-account-verification), [project foundation](../PILLAR.md), [database, security, and background jobs blueprint](../TECH.md#7-background-jobs-and-scheduling), [validation gates and 7 Dec 2026 V-03 owner waiver](../VALIDATION.md), and [merged F-06 plan](2026-12-07-monthly-schedule.md).

## Scope and constraints

- **Strict F-04 scope for single owner and multiple personally owned linked MEGA accounts:** Covers the PostgreSQL 17 `Execution` model, atomic worker scheduling/reconciliation services, `run_scheduled_mega_runs` worker management command, and `/dashboard/` display of F-04 run state and separate sign-in/sign-out outcomes (`MEGA_MODE=simulated` only; zero live MEGA calls throughout Phase 5). Manual sign-in/sign-out tests (F-05), full activity history views and outbound owner attention notices (F-07), friend invitations (P-02), and cloud provisioning/deployment remain strictly out of scope.
- **Simulated-only enforcement throughout Phase 5 & V-03 waiver accuracy:**
  - `MEGA_MODE=simulated`, `MEGA_LIVE_ENABLED=false`, and `MEGA_SCHEDULING_ENABLED=false` remain strictly enforced by `megalogin.mega.E004` in both web and worker roles, and both `process_scheduled_mega_runs` and `run_scheduled_mega_runs` fail closed if any flag deviates.
  - Although the owner explicitly waived the V-03 MEGA Support confirmation gate on 7 December 2026 for future Phase 6 personal use (`docs/VALIDATION.md`, `docs/PILLAR.md`), Phase 5 remains strictly simulated and MegaLogin must always state clearly that live MEGA is disabled in Phase 5 and that a confirmed sign-in does not prove MEGA inactivity credit.
- **Strict web/worker role and key separation (`E001`–`E006`):**
  - Web settings (`PROCESS_ROLE = "web"`) hold only `CREDENTIAL_PUBLIC_KEY` and `CREDENTIAL_KEY_VERSION`, reject `CREDENTIAL_PRIVATE_KEY` (`E003`), never decrypt `MegaCredential.ciphertext`, never query `ciphertext` on `/dashboard/`, and never invoke `SimulatedMegaAdapter`.
  - Worker settings (`megalogin.config.worker`, `PROCESS_ROLE = "worker"`) hold `CREDENTIAL_PRIVATE_KEY` (`E005`), fail closed before claiming any work if the key is missing/invalid, and verify PyNaCl envelope binding `(owner_id, link_id, credential_version, key_version, account_identifier)` before calling `SimulatedMegaAdapter`.
  - `run_scheduled_mega_runs` rejects `PROCESS_ROLE != "worker"` with `CommandError`.
- **PostgreSQL 17 integrity, concurrency, and crash-boundary invariants:**
  - `Execution` is purely additive (`0002_execution.py`, zero `ALTER TABLE` locks on `Schedule` or `MegaLink`).
  - Unique scheduled execution per `(link, effective_local_period)` (`activity_exec_unique_scheduled_link_period`, `condition=Q(kind="scheduled")`) ensures duplicate scheduler invocations never execute a second scheduled attempt in the same local month.
  - Partial unique constraint (`activity_exec_one_active_per_link`, `condition=Q(status__in=["queued", "running"])`) allows at most one active execution per link.
  - Check constraint (`activity_exec_success_requires_signin_and_signout`) ensures `overall_outcome="successful"` requires BOTH `signin_outcome="confirmed"` and `signout_outcome="confirmed"`.
  - Additional check constraints enforce positive `credential_version` / `schedule_revision`, scheduled runs require `YYYY-MM` period + non-null `due_at` + non-null `schedule_revision`, manual tests clear `effective_local_period` / `due_at`, `missed` executions require `kind="scheduled"`, `status="completed"`, `signin_outcome="not_attempted"`, `signout_outcome="not_attempted"`, and `running` executions require non-null `claim_token` and `claimed_at`.
  - **Strict global lock ordering:** `MegaLink -> Schedule -> Execution -> MegaVerificationAttempt` across all worker and web write transactions.
  - **Zero DB transactions across `SimulatedMegaAdapter` calls:** Claim in Transaction 1 (`select_for_update(skip_locked=True)`), decrypt + revalidate + execute `sign_in`/`sign_out` outside any atomic block (`TransactionStatus.IDLE`), and persist in Transaction 2.
  - **One active authentication operation per link:** Scheduled claim skips any link with an active (`queued`/`running`) `MegaVerificationAttempt`, and `request_mega_link_verification` returns `409 Conflict` (`VerificationAlreadyInProgressError`) if an active (`queued`/`running`) `Execution` exists for that link.
- **Scheduling, reconciliation, adverse-outcome, and mid-flight rules:**
  - **Startup stale-run reconciliation:** Any `Execution` left `running` longer than `reconcile_stale_seconds` (default `900`) is reconciled as `status="completed"`, `signin_outcome="unknown"`, `signout_outcome="unconfirmed"`, `overall_outcome="unconfirmed"`, `failure_code="worker_interrupted"`, pausing `MegaLink.automation_state = "paused"` and suspending `Schedule` (`is_enabled=False`, `next_due_at=None`) without ever auto-replaying an ambiguous sign-in.
  - **Overdue missed-day reconciliation:** Enabled schedules on eligible, verified, `scheduled` links whose planned local calendar day in `Schedule.time_zone` has elapsed (`now_utc >= next_due_at` and `now_local.date() > due_local.date()`) are recorded as **Missed** (`overall_outcome="missed"`, `signin_outcome="not_attempted"`, `signout_outcome="not_attempted"`, `failure_code="scheduled_day_elapsed"`), advancing `Schedule.next_due_at` / `effective_local_period` to the next monthly date (iterating up to `_MAX_MISSED_PERIODS_PER_RUN = 24` for multi-month outages; no next-day catch-up) and never advancing `last_successful_scheduled_run_at`.
  - **Due same-day claim & pre-call revalidation:** Enabled schedules with `next_due_at <= now_utc` within their planned local calendar day (`now_local.date() == due_local.date()`) on eligible, currently verified, `scheduled` links are claimed by recording attempt intent (`Execution(status="running")`, `Schedule.last_attempted_local_period`, `MegaLink.automation_state = "in_progress"`) before decrypting. Immediately before `adapter.sign_in`, the worker revalidates eligibility, current verification, enablement, and `claim_token`, cancelling cleanly (`status="cancelled"`, `overall_outcome="cancelled"`) without contacting MEGA if revoked in the gap.
  - **Immediate scoped sign-out & outcome transitions:** Whenever `sign_in` returns a `session_handle`, the worker immediately calls `adapter.sign_out(session_handle=...)` (including on `account_mismatch` and mid-flight credential update / disable / unlink) without touching stored files, settings, or other sessions.
    - `successful` (current credentials, schedule still enabled, `in_progress`): updates `Schedule.last_successful_scheduled_run_at = now_utc`, advances `next_due_at`/`effective_local_period` to next month (preserving any next-month edit made while `in_progress`), returns `automation_state = "scheduled"`.
    - `mfa_required`: sets `verification_state = "authentication_required"` (clears `verified_at`/`verified_credential_version`), sets `automation_state = "paused"`, suspends `Schedule` (`next_due_at=None`).
    - `signout_failed` / `signout_unconfirmed`: sets `automation_state = "paused"`, suspends `Schedule` (`next_due_at=None`), surfaces prominent open-session warning, keeps `verification_state = "verified"`, and leaves `last_successful_scheduled_run_at` unchanged.
    - `invalid_credentials` / `account_mismatch` / `credential_decryption_failed` / `credential_binding_mismatch`: resets `verification_state = "pending_verification"` (clears `verified_at`/`verified_credential_version`), sets `automation_state = "paused"`, suspends `Schedule` (`next_due_at=None`).
    - `provider_error` / `network_error` / `unknown_error` (no session opened): records `failed`/`unconfirmed`, advances `Schedule` to next month (no same-month catch-up), returns `automation_state = "scheduled"`, leaves `last_successful_scheduled_run_at` unchanged.
    - Mid-flight credential update / owner disable / unlink: closes any opened session safely without crashing, recreating rows, re-enabling, or advancing `last_successful_scheduled_run_at`.
  - **Independence & never-run guard:** Disabled, unverified, `Authentication required`, `Paused`, and ineligible links never run. One link's failure, pause, or crypto error never affects any other link.
- **Secret-canary non-leakage and dashboard security:**
  - `/dashboard/` retains `Cache-Control: no-store, private`, owner-only access, and zero `MegaCredential.ciphertext` SQL queries.
  - Synthetic MEGA passwords, owner passwords, `CREDENTIAL_PRIVATE_KEY`, `CREDENTIAL_PUBLIC_KEY`, ciphertext, simulated session handles (`sim-sess-`), and MEGA emails never appear in `megalogin.activity.security` / `megalogin.mega.security` logs, worker CLI stdout/stderr, `Execution` DB rows, redirect `Location` headers, URLs, `localStorage`/`sessionStorage`, or CI artifacts. Raw `failure_code` values are never echoed verbatim in HTML.
- **Disposable PostgreSQL 17, synthetic data, and open Phase 4 gates:** All local and CI checks use disposable PostgreSQL 17, ephemeral X25519 keys, and synthetic accounts. Cloud provisioning and deployment require a separately approved session (V-01, V-02 remain open).

## Dependencies and blockers

- **Merged baseline on `main` (`0b24de3`, PR #6):** Monthly schedule (F-06) merged with 424 passing tests (including 5 Playwright Chromium suites); F-06 plan marked **Done**. Working tree on `main` currently carries uncommitted 7 December 2026 V-03 owner-waiver documentation updates (`AGENTS.md`, `docs/PILLAR.md`, `docs/ROADMAP.md`, `docs/VALIDATION.md`).
- **Confirmed owner decisions (2026-12-08):**
  1. **Overdue same-day vs missed-day cutoff:** Full planned local calendar day in `Schedule.time_zone` (`due_at <= now_utc` and `now_local.date() == due_local.date()`, i.e. `09:00`–`23:59:59` local; once local midnight passes, mark **Missed** and advance `next_due_at` to next month with no next-day catch-up), matching `TECH.md` §7.
  2. **Pause behavior on partial/unconfirmed sign-out, MFA, and rejected/mismatched credentials:**
     - `mfa_required` -> `verification_state = "authentication_required"` (clear `verified_at`/`verified_credential_version`), `automation_state = "paused"`, suspend `Schedule`;
     - `signout_failed` / `signout_unconfirmed` / `worker_interrupted` -> `automation_state = "paused"`, suspend `Schedule`, surface open-session warning while keeping `verification_state = "verified"` so the owner can inspect/close MEGA sessions and explicitly re-enable via preview-before-confirm;
     - `invalid_credentials` / `account_mismatch` / crypto decryption-binding errors -> reset to `verification_state = "pending_verification"` (clear `verified_at`/`verified_credential_version`), `automation_state = "paused"`, suspend `Schedule`;
     - transient `provider_error` / `network_error` / `unknown_error` (no session opened) -> record `Failed`/`Unconfirmed`, stay `automation_state = "scheduled"`, advance `next_due_at` to next month (no same-month retry), leave `last_successful_scheduled_run_at` unchanged.
  3. **Docs commit & branch:** Commit the V-03 waiver + F-06 Done + F-04 plan docs bundle on `main` first (without pushing), then branch `feat/scheduled-mega-runs` off `main` for F-04 implementation.
  4. **Execution approach:** Subagent-driven development (`superpowers:subagent-driven-development`) on `feat/scheduled-mega-runs`.

## Existing F-01 / F-02 / F-03 / F-06 assertions: changes vs preserved checks

### Assertions, code, and scripts that change or expand

| Location | Current behavior | Updated F-04 behavior |
| --- | --- | --- |
| Existing test suites (`tests/test_*.py`, `tests/browser/test_*.py`) | 424 passing tests across scaffold, F-01, F-02, F-03, and F-06 (including 5 Playwright Chromium suites). | **Zero breaking edits to any of the 424 existing tests.** Every existing assertion continues to pass unmodified. |
| `src/megalogin/mega/worker_service.py` | `_execute_verification` performs decryption, binding check, adapter `sign_in`/`sign_out`, and outcome mapping inline. | Extracts a shared transaction-free `run_credential_auth_cycle` helper reused by both F-03 verification and F-04 scheduled execution (zero behavioral change to F-03). |
| `src/megalogin/mega/services.py` | `list_owner_mega_links_for_dashboard` returns 3-tuples in 2 queries; `update_mega_link_credentials` / `remove_mega_link` cancel queued verifications and suspend schedules; `request_mega_link_verification` checks active verifications. | Keeps `list_owner_mega_links_for_dashboard` **100% unchanged** (3-tuples in 2 queries, preserving `django_assert_num_queries(2)`). Extends `update_mega_link_credentials` and `remove_mega_link` to cancel queued `Execution` rows in `MegaLink -> Schedule -> Execution -> MegaVerificationAttempt` lock order, and extends `request_mega_link_verification` to block (`409`) if an active `Execution` exists. |
| `scripts/ci/image.sh` | Verifies Alpine `migrate --noinput`, web `check`, `zoneinfo`, worker `check`, negative web `E003`, and Trivy. | Keeps all existing Alpine checks and **adds** a worker smoke check running `python manage.py run_scheduled_mega_runs --settings=megalogin.config.worker` inside the built Alpine container against PG17 (asserting exit 0 and sanitized JSON `processed == 0`). |
| `README.md` | Documents local web server, simulated verification worker, and simulated monthly schedule config. | Adds a short subsection showing how to run `python manage.py run_scheduled_mega_runs --settings=megalogin.config.worker` locally (with optional `--now` / `--scenario` in simulated mode) while keeping live MEGA disabled. |

### Existing F-01, F-02, F-03, F-06, scaffold, and Chromium assertions that MUST continue to pass unchanged

- **`tests/test_scaffold.py`**, **`tests/test_owner_setup.py`**, **`tests/test_owner_access.py`**, **`tests/test_owner_sessions.py`**: All scaffold & F-01 tests pass unmodified.
- **`tests/test_mega_crypto.py`**, **`tests/test_mega_models_services.py`**, **`tests/test_mega_views.py`**, **`tests/test_mega_provider.py`**, **`tests/test_mega_verification_worker.py`**, **`tests/test_mega_verification_views.py`**: All F-02 & F-03 tests pass unmodified (including exact verified-link copy, `expect_manual_mega_link=False` assertions, `_assert_no_ciphertext_query`, and `pending_card.lower().count("disabled") == 1`).
- **`tests/test_activity_calendar.py`**, **`tests/test_activity_schedule_services.py`**, **`tests/test_activity_schedule_views.py`**: All F-06 tests pass unmodified (including `django_assert_num_queries(2)` on `list_owner_mega_links_for_dashboard`, `in_progress` schedule edit/pause tests, and `V-03` / `MEGA_MODE=simulated` assertions).
- **All 5 Playwright Chromium suites** (`test_public_scaffold.py`, `test_owner_journey.py`, `test_mega_link_journey.py`, `test_mega_verification_journey.py`, `test_activity_schedule_journey.py`): Pass 100% unmodified because `<dt>Latest scheduled run</dt>` renders **only** when `entry.latest_execution is not None`, preserving strict-mode locators and exact text counts on every card with no executions yet.

## Files and responsibilities

| Path | Change | Responsibility |
| --- | --- | --- |
| `src/megalogin/activity/calendar.py` | Modify | Add pure, clock-injected `is_scheduled_day_elapsed` and `is_due_within_planned_local_day` local-calendar-day cutoff helpers. |
| `src/megalogin/activity/models.py`, `src/megalogin/activity/migrations/0002_execution.py` | Modify / Create | Add PostgreSQL 17 `Execution` model with 9 constraints (including unique scheduled `(link, effective_local_period)`, partial unique active-per-link, and confirmed-both-stages success) and 3 indexes. |
| `src/megalogin/activity/services.py` | Modify | Add `latest_scheduled_executions_by_link_id` (`DISTINCT ON`, zero ciphertext), `cancel_queued_executions_for_locked_link`, and existing-execution period check so edits/re-enables never reopen a month with an `Execution`. |
| `src/megalogin/mega/services.py` | Modify | Keep `list_owner_mega_links_for_dashboard` unchanged; cancel queued `Execution` rows on credential update/unlink in strict lock order; block `request_mega_link_verification` while an `Execution` is active. |
| `src/megalogin/mega/worker_service.py` | Modify | Extract reusable transaction-free `AuthCycleResult` / `run_credential_auth_cycle` helper (with optional `pre_signin_check` callback) shared by F-03 and F-04. |
| `src/megalogin/activity/worker_service.py` | Create | Atomic `reconcile_stale_executions`, `reconcile_overdue_schedules`, and `process_scheduled_mega_runs` with `MegaLink -> Schedule -> Execution` lock order, zero open DB transactions across adapter calls, pre-call revalidation, immediate scoped sign-out, adverse/mid-flight transitions, and sanitized `megalogin.activity.security` logging. |
| `src/megalogin/activity/management/__init__.py`, `management/commands/__init__.py`, `management/commands/run_scheduled_mega_runs.py` | Create | Worker management command (`--link-id`, `--scenario`, `--reconcile-stale-seconds`, `--now`) enforcing `PROCESS_ROLE == "worker"`, `MEGA_MODE == "simulated"`, `MEGA_LIVE_ENABLED=false`, `MEGA_SCHEDULING_ENABLED=false`, and `CREDENTIAL_PRIVATE_KEY` only in worker role. |
| `src/megalogin/accounts/views.py`, `src/megalogin/templates/accounts/dashboard.html` | Modify | Fetch latest scheduled executions in 1 bounded query (zero ciphertext), render `In progress`/`Paused` (with pause reason)/`Scheduled`/`Disabled`, `Latest scheduled run` with separate sign-in/sign-out stages, open-session alerts, updated `Last successful scheduled run` vs `Next planned run`, and simulated-mode / Phase 5 live-disabled copy. |
| `tests/test_activity_calendar.py`, `tests/test_activity_execution_models.py`, `tests/test_activity_execution_worker.py`, `tests/test_activity_execution_views.py`, `tests/browser/test_activity_execution_journey.py` | Modify / Create | Fixed-clock cutoff unit tests, PG17 constraint/migration/rollback tests, comprehensive worker/concurrency/crash/mid-flight/CLI tests, dashboard/auth/secret-canary view tests, and Playwright Chromium E2E journey with isolated worker subprocess. |
| `scripts/ci/image.sh`, `README.md`, this plan, `docs/ROADMAP.md` | Modify | Alpine `run_scheduled_mega_runs` container smoke check, local scheduled worker docs, recorded evidence, and roadmap updates. |

## Review focus

- **Worker crash between `adapter.sign_in` and Transaction 2 (stale `running` execution + late-waking worker):** Reconciling a stale `running` execution must mark it `Unconfirmed` (`worker_interrupted`), pause automation without auto-replaying sign-in, and prevent a late-waking hung worker from overwriting the reconciled row or re-enabling the schedule (`claim_token` + `status="running"` guard). Covered in Task 2 (`tests/test_activity_execution_worker.py`).
- **Duplicate scheduler triggers and overlapping verification vs scheduled sign-in on PostgreSQL 17:** Concurrent `process_scheduled_mega_runs` invocations for a due schedule must invoke `adapter.sign_in` at most once (enforced by `SKIP LOCKED`, `activity_exec_unique_scheduled_link_period`, and `activity_exec_one_active_per_link`), and a queued/running `MegaVerificationAttempt` must block a scheduled claim (and an active `Execution` must block `POST /verify/` with `409 Conflict`). Covered in Tasks 1 & 2 (`tests/test_activity_execution_models.py`, `tests/test_activity_execution_worker.py`).
- **Mid-flight owner edit, disable, credential rotation, or unlink during `SimulatedMegaAdapter`:** Must hold zero DB transactions during adapter calls (`TransactionStatus.IDLE`), cancel before `sign_in` if disabled/rotated/unlinked prior to the call, ALWAYS close an already-opened session via `adapter.sign_out(session_handle)`, preserve an owner's next-month schedule edit made while `in_progress`, and never crash, recreate rows, or advance `last_successful_scheduled_run_at` on rotate/disable/unlink. Covered in Task 2 (`tests/test_activity_execution_worker.py`).
- **Time-zone midnight & DST cutoff between same-day due and elapsed-day `Missed` (including multi-month outage):** A schedule due at `09:00 America/New_York` checked at `23:30 America/New_York` (already next UTC calendar day!) must still execute as same-day; checked at `00:00 America/New_York` next day must reconcile as `Missed` (`not_attempted`/`not_attempted`) without next-day catch-up; a multi-month outage must record each elapsed month (bounded) and land `next_due_at` on the true upcoming monthly slot. Covered in Tasks 1 & 2 (`tests/test_activity_calendar.py`, `tests/test_activity_execution_worker.py`).
- **Zero regressions across all 424 existing tests, zero ciphertext queries, and sanitized failure/secret hygiene:** Keep `list_owner_mega_links_for_dashboard` as 3-tuples in 2 queries, attach latest scheduled executions in 1 separate `DISTINCT ON` query without touching `ciphertext`, render `Latest scheduled run` only when an `Execution` exists so unverified card text counts stay unchanged, and never leak raw `failure_code`, emails, passwords, keys, or `sim-sess-` handles anywhere. Covered in Tasks 1, 3, & 4.

## Tasks

### Task 1 · Calendar local-day cutoff helpers, PostgreSQL 17 `Execution` model & migration `0002_execution`, and schedule/lifecycle hooks

**Files** `src/megalogin/activity/calendar.py`, `src/megalogin/activity/models.py`, `src/megalogin/activity/migrations/0002_execution.py`, `src/megalogin/activity/services.py`, `src/megalogin/mega/services.py`, `tests/test_activity_calendar.py`, `tests/test_activity_execution_models.py`.

**Interfaces**
- Consumes: `MegaLink`, `MegaVerificationAttempt` (`megalogin.mega.models`); `Schedule` (`megalogin.activity.models`); `_validate_now_utc`, `validate_iana_timezone` (`megalogin.activity.calendar`).
- Produces:
  - `src/megalogin/activity/calendar.py`:
    - `is_scheduled_day_elapsed(*, due_at_utc: datetime, time_zone: str, now_utc: datetime) -> bool`
    - `is_due_within_planned_local_day(*, due_at_utc: datetime, time_zone: str, now_utc: datetime) -> bool`
  - `src/megalogin/activity/models.py`:
    - `Execution` model (`id`, `link`, `kind` [`scheduled`/`manual_test`], `effective_local_period`, `due_at`, `credential_version`, `schedule_revision`, `status` [`queued`/`running`/`completed`/`cancelled`], `claim_token`, `signin_outcome`, `signout_outcome`, `overall_outcome` [`pending`/`successful`/`partial`/`failed`/`missed`/`unconfirmed`/`cancelled`], `failure_code`, `stale_credential_result`, `created_at`, `claimed_at`, `finished_at`) with 9 PostgreSQL 17 constraints (`activity_exec_unique_scheduled_link_period`, `activity_exec_one_active_per_link`, `activity_exec_success_requires_signin_and_signout`, `activity_exec_cred_version_positive`, `activity_exec_sched_rev_positive`, `activity_exec_scheduled_requires_period_due_and_rev`, `activity_exec_manual_clears_period_and_due`, `activity_exec_missed_requires_not_attempted`, `activity_exec_running_requires_claim`) and 3 indexes (`activity_exec_link_created_idx`, `activity_exec_status_claimed_idx`, `activity_exec_kind_due_idx`).
  - `src/megalogin/activity/services.py`:
    - `latest_scheduled_executions_by_link_id(link_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, Execution]`
    - `cancel_queued_executions_for_locked_link(link: MegaLink, *, reason: str, now_utc: datetime | None = None) -> list[tuple[uuid.UUID, int]]`
    - Updated `_attempted_periods_for_link(link: MegaLink, schedule: Schedule | None, now_utc: datetime) -> tuple[str, ...]` so preview/save/enable also detects existing scheduled `Execution` rows for the current local month.
  - `src/megalogin/mega/services.py`:
    - `list_owner_mega_links_for_dashboard` remains unchanged (3-tuples in 2 queries).
    - `request_mega_link_verification` raises `VerificationAlreadyInProgressError` if an active (`queued`/`running`) `Execution` exists for `link`.
    - `update_mega_link_credentials` and `remove_mega_link` cancel queued `Execution` rows strictly in `MegaLink -> Schedule -> Execution -> MegaVerificationAttempt` lock order.

- [ ] Write failing unit tests in `tests/test_activity_calendar.py` covering fixed-clock `is_scheduled_day_elapsed` and `is_due_within_planned_local_day`: before `due_at` (`False`, `False`), exact `due_at` (`False`, `True`), `23:59:59` local across UTC date boundary (`America/New_York` 23:30 EDT = next UTC day -> `False`, `True`), exact local midnight next day (`00:00:00` local -> `True`, `False`), spring-forward and fall-back DST local days (`23h` and `25h` local days), and naive datetime / invalid zone rejection (`InvalidScheduleInputError`).
- [ ] Write failing PostgreSQL 17 model, constraint, index, and lifecycle tests in `tests/test_activity_execution_models.py` covering:
  - All 9 DB constraints (`IntegrityError` on duplicate scheduled `(link, effective_local_period)`, second active `queued`/`running` execution on same link, `overall_outcome="successful"` without both `signin_outcome="confirmed"` and `signout_outcome="confirmed"`, `credential_version=0`, `schedule_revision=0`, scheduled missing period/due/rev or bad `YYYY-MM`, manual with non-empty period/due, `missed` with non-`not_attempted` stage or non-`completed` status, `running` missing `claim_token`/`claimed_at`).
  - Independent links CAN have simultaneous active executions and identical `effective_local_period`.
  - All 3 PostgreSQL indexes verified via `pg_indexes`.
  - `latest_scheduled_executions_by_link_id` returns latest scheduled execution per link in 1 query (`django_assert_num_queries(1)`), ignores `manual_test` rows, and executes zero `ciphertext` queries.
  - `preview_mega_link_schedule` / `save_mega_link_schedule` / `enable_mega_link_schedule` roll to next month if a scheduled `Execution` exists for the current local month even if `Schedule.last_attempted_local_period` were empty.
  - `request_mega_link_verification` raises `VerificationAlreadyInProgressError` when an active `Execution` exists on that link (without blocking another link); `update_mega_link_credentials` and `remove_mega_link` cancel queued `Execution` rows cleanly and `CASCADE`-delete `Execution` rows on unlink without touching other links.
- [ ] Run `uv run --locked pytest -q tests/test_activity_calendar.py tests/test_activity_execution_models.py` and confirm failure.
- [ ] Implement `calendar.py` helpers, `Execution` model, generate `activity/migrations/0002_execution.py`, and update `activity/services.py` and `mega/services.py`.
- [ ] Run `uv run --locked python manage.py migrate --noinput`, rollback & re-apply (`migrate activity 0001_initial --noinput` then `migrate --noinput`), `uv run --locked python manage.py makemigrations --check --dry-run`, `uv run --locked pytest -q tests/test_activity_calendar.py tests/test_activity_execution_models.py tests/test_activity_schedule_services.py tests/test_mega_models_services.py`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`. Expected: all pass with zero errors.

**Evidence** _Pending implementation._

### Task 2 · Shared auth-cycle helper, atomic scheduled worker service, crash/concurrency handling, and `run_scheduled_mega_runs` command

**Files** `src/megalogin/mega/worker_service.py`, `src/megalogin/activity/worker_service.py`, `src/megalogin/activity/management/__init__.py`, `src/megalogin/activity/management/commands/__init__.py`, `src/megalogin/activity/management/commands/run_scheduled_mega_runs.py`, `tests/test_activity_execution_worker.py`.

**Interfaces**
- Consumes: `MegaCredential`, `MegaLink`, `MegaVerificationAttempt` (`megalogin.mega.models`); `Schedule`, `Execution` (`megalogin.activity.models`); `calculate_following_month_run`, `is_due_within_planned_local_day`, `is_scheduled_day_elapsed` (`megalogin.activity.calendar`); `suspend_schedule_for_locked_link` (`megalogin.activity.services`); `MegaProviderAdapter`, `SimulatedScenario`, `get_mega_provider_adapter`, `LiveMegaDisabledError` (`megalogin.mega.provider`); `validate_private_key_config` (`megalogin.mega.crypto`).
- Produces:
  - `src/megalogin/mega/worker_service.py`:
    - `AuthCycleResult` (frozen dataclass: `signin_outcome: str`, `signout_outcome: str`, `overall_outcome: str`, `failure_code: str`, `cancelled: bool = False`)
    - `run_credential_auth_cycle(*, ciphertext: bytes, private_key_b64: str, expected_owner_id: int, expected_link_id: uuid.UUID, expected_credential_version: int, expected_key_version: str, expected_account_identifier: str, adapter: MegaProviderAdapter, pre_signin_check: Callable[[], str | None] | None = None) -> AuthCycleResult`
  - `src/megalogin/activity/worker_service.py`:
    - `ScheduledWorkerSummary` (`TypedDict`: `reconciled_stale: int`, `missed: int`, `processed: int`, `cancelled: int`, `outcomes: list[dict[str, str]]`)
    - `reconcile_stale_executions(*, now_utc: datetime | None = None, max_age_seconds: int = 900, link_id: uuid.UUID | None = None) -> int`
    - `reconcile_overdue_schedules(*, now_utc: datetime | None = None, link_id: uuid.UUID | None = None) -> int`
    - `process_scheduled_mega_runs(*, private_key_b64: str, adapter: MegaProviderAdapter | None = None, link_id: uuid.UUID | None = None, now_utc: datetime | None = None, reconcile_stale_seconds: int = 900) -> ScheduledWorkerSummary`
  - `src/megalogin/activity/management/commands/run_scheduled_mega_runs.py`:
    - `python manage.py run_scheduled_mega_runs --settings=megalogin.config.worker [--link-id UUID] [--scenario SCENARIO] [--reconcile-stale-seconds N] [--now ISO8601_UTC]`

- [ ] Write failing PostgreSQL 17 integration, concurrency, crash-boundary, and CLI tests in `tests/test_activity_execution_worker.py` covering:
  - Startup fail-closed checks: invalid/missing `CREDENTIAL_PRIVATE_KEY` (no key echo), `MEGA_MODE != "simulated"`, `MEGA_LIVE_ENABLED=True`, `MEGA_SCHEDULING_ENABLED=True`, negative `reconcile_stale_seconds`, naive `now_utc` -> zero DB mutations, zero adapter calls.
  - Eligible due same-day run (`next_due_at <= now_utc` within planned local day, including UTC-next-day / local-same-day case): creates `Execution(confirmed/confirmed/successful)`, updates `Schedule.last_successful_scheduled_run_at`, sets `last_attempted_local_period`, advances `next_due_at` & `effective_local_period` to next month (including day-31 Feb->Mar clamping return), leaves `adapter.open_sessions == frozenset()`.
  - Never runs disabled, unverified, `Authentication required`, `Paused`, ineligible, future `next_due_at`, or link with active `MegaVerificationAttempt` (zero `Execution` rows, zero adapter calls).
  - Overdue missed-day reconciliation (single missed day at local `00:00` and 2-month outage): records `Execution(kind="scheduled", status="completed", overall_outcome="missed", signin_outcome="not_attempted", signout_outcome="not_attempted", failure_code="scheduled_day_elapsed")`, advances `Schedule.next_due_at` to next monthly date (no next-day catch-up), never advances `last_successful_scheduled_run_at`, zero adapter calls; if current month's slot is today, runs today after reconciling prior missed months.
  - All adverse outcomes: `INVALID_CREDENTIALS`, `MFA_REQUIRED`, `SIGNOUT_FAILED`, `SIGNOUT_UNCONFIRMED`, `ACCOUNT_MISMATCH` (confirms opened session was closed!), `PROVIDER_ERROR`, `NETWORK_ERROR`, `UNKNOWN_ERROR`, `CryptoError`, `CredentialEnvelopeBindingError`, and unexpected adapter exceptions on `sign_in` / `sign_out` — verifying exact `Execution` stage outcomes, `MegaLink` verification/automation transitions, `Schedule` pause vs next-month advancement, `last_successful_scheduled_run_at` never advancing on any non-success, and sanitized `megalogin.activity.security` logs (`INFO`/`WARNING`/`ERROR`).
  - Zero open DB transactions (`connection.in_atomic_block is False` and `TransactionStatus.IDLE`) during both `adapter.sign_in` and `adapter.sign_out`.
  - Pre-call revalidation cancellation: if schedule is disabled, credentials rotated, or link removed between Transaction 1 claim and `adapter.sign_in`, cancels cleanly without ever calling `adapter.sign_in`.
  - Mid-flight mutations during `adapter.sign_in` (via `ThreadPoolExecutor` / `django_db(transaction=True)`):
    - Mid-flight credential update -> closes opened session, persists `stale_credential_result=True`, leaves link `pending_verification`/`disabled` and `Schedule` paused, never advances `last_successful_scheduled_run_at`.
    - Mid-flight owner disable -> closes opened session, persists observed outcomes, leaves link `disabled` and `Schedule` paused, never advances `last_successful_scheduled_run_at`.
    - Mid-flight owner schedule edit while `in_progress` -> closes opened session, persists `successful`, updates `last_successful_scheduled_run_at`, and preserves the owner's edited next-month `next_due_at` / `time_zone`.
    - Mid-flight link removal (both `CONFIRMED` and `SIGNOUT_FAILED`) -> closes opened session (for `CONFIRMED`), does not crash or recreate rows, emits sanitized `INFO`/`ERROR` log.
  - Crash boundaries & stale `running` reconciliation:
    - Fresh `running` execution (`claimed_at > cutoff`) is untouched by a second tick and blocks duplicate runs.
    - Stale `running` execution (`claimed_at <= cutoff`) is reconciled as `completed` / `unknown` / `unconfirmed` / `unconfirmed` / `worker_interrupted`, pauses `MegaLink` & `Schedule`, never advances `last_successful_scheduled_run_at`, and never auto-replays on subsequent ticks.
    - Late-waking hung worker attempting Transaction 2 after reconciliation hits claim-loss guard without overwriting the reconciled `Execution` or unpausing `Schedule`.
  - Duplicate triggers & concurrent workers (`ThreadPoolExecutor` + `threading.Barrier(2)`): two simultaneous `process_scheduled_mega_runs` calls on the same due schedule invoke `adapter.sign_in` **exactly once**, and a follow-up duplicate invocation at the same `now_utc` processes `0` runs.
  - Multi-link independence: single tick with 6 links (success, MFA, signout_unconfirmed, missed, disabled, pending) leaves each link in its exact independent state.
  - Management command & isolated worker subprocess CLI: rejects `PROCESS_ROLE="web"`, live/scheduling flags, bad `--link-id`, bad `--now`, negative `--reconcile-stale-seconds`; isolated subprocess using `megalogin.config.worker` (without `CREDENTIAL_PUBLIC_KEY`) executes due link cleanly and leaks zero emails, passwords, private keys, or `sim-sess-` handles in stdout/stderr.
- [ ] Run `uv run --locked pytest -q tests/test_activity_execution_worker.py` and confirm failure.
- [ ] Extract `run_credential_auth_cycle` in `src/megalogin/mega/worker_service.py`, implement `src/megalogin/activity/worker_service.py`, and implement `src/megalogin/activity/management/commands/run_scheduled_mega_runs.py`.
- [ ] Run `uv run --locked pytest -q tests/test_activity_execution_worker.py tests/test_mega_verification_worker.py tests/test_activity_execution_models.py tests/test_activity_schedule_services.py`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`. Expected: all pass with zero errors.

**Evidence** _Pending implementation._

### Task 3 · `/dashboard/` F-04 execution state and stage-outcome integration + web and secret-canary tests

**Files** `src/megalogin/accounts/views.py`, `src/megalogin/templates/accounts/dashboard.html`, `tests/test_activity_execution_views.py`.

**Interfaces**
- Consumes: `Execution` (`megalogin.activity.models`); `latest_scheduled_executions_by_link_id` (`megalogin.activity.services`); `list_owner_mega_links_for_dashboard` (`megalogin.mega.services`, unchanged 3-tuple contract); `format_schedule_instant` (`megalogin.accounts.views`).
- Produces:
  - Extended `MegaLinkDisplayEntry` and `build_mega_link_display_entry(link, latest_attempt, schedule=None, latest_execution=None)` with execution display fields (`latest_execution`, `automation_guidance_message`, `exec_status_label`, `exec_signin_label`, `exec_signout_label`, `exec_guidance_message`, `exec_alert_level`, `exec_open_session_warning`, `exec_open_session_warning_message`, `exec_stale_notice`, `exec_show_manual_mega_link`, `exec_timestamp_text`, `exec_period`).
  - Updated `templates/accounts/dashboard.html`:
    - Displays `In progress` / `Paused` (with explicit pause reason) / `Scheduled` / `Disabled` in `Automation` and accurate `Monthly schedule` status (`Run in progress (simulated)`, `Scheduled (simulated)`, `Paused — next run unavailable`, `Not configured`).
    - Conditionally renders `<dt class="col-sm-4">Latest scheduled run</dt>` ONLY when `entry.latest_execution` is not `None`, showing outcome label, timestamp, `Period YYYY-MM`, `MEGA_MODE=simulated`, separate `Sign-in: ... · Sign-out: ...` stage line, stale notice, open-session `role="alert"` warning, plain-language guidance (never echoing raw `failure_code`), and manual MEGA link when owner action is needed.
    - Strictly preserves all unverified/verified-without-execution card text counts so zero existing F-01/F-02/F-03/F-06 view or Chromium tests break.

- [ ] Write failing web tests in `tests/test_activity_execution_views.py` covering:
  - Anonymous (`302 /login/`) and authenticated non-owner (`403` `"Access denied."`) cannot see any execution data on `/dashboard/` (`Cache-Control: no-store`).
  - Zero `MegaCredential.ciphertext` SQL queries on `/dashboard/` across all execution states (`_assert_no_ciphertext_query`).
  - Rendering of all automation states (`Scheduled`, `In progress`, `Paused` with distinct reasons for `mfa_required`, `signout_failed`, `signout_unconfirmed`, `worker_interrupted`, `invalid_credentials`, `account_mismatch`, and `Disabled`) and all `Latest scheduled run` outcomes (`Successful`, `Missed`, `Partial`, `Unconfirmed`, `Failed`, `In progress`, `Cancelled`, plus stale mid-flight credential update and unmapped `failure_code` canary non-leakage).
  - Separate `Sign-in: ...` and `Sign-out: ...` labels, updated `Last successful scheduled run` (local + UTC) vs `Next planned run` (next month), simulated-mode (`MEGA_MODE=simulated`) and Phase 5 live-disabled / unverified-inactivity-credit copy, open-session `role="alert"` warning + `https://mega.nz/login` link (`rel="noopener noreferrer"`).
  - Multi-link card isolation (one card `Scheduled`/`Successful`, one `Paused`/`Unconfirmed`, one `Scheduled`/`Missed`, one `Pending verification`/`Disabled` keeping `card.count("Pending verification") == 1` and `card.lower().count("disabled") == 1`).
  - Secret-canary non-leakage across all execution outcomes in HTML, HTTP headers, `Execution` DB rows, and `megalogin.activity.security` / `megalogin.mega.security` logs.
- [ ] Run `uv run --locked pytest -q tests/test_activity_execution_views.py` and confirm failure.
- [ ] Update `src/megalogin/accounts/views.py` and `src/megalogin/templates/accounts/dashboard.html`.
- [ ] Run `uv run --locked pytest -q tests/test_activity_execution_views.py tests/test_activity_schedule_views.py tests/test_mega_verification_views.py tests/test_mega_views.py tests/test_owner_access.py tests/test_owner_sessions.py tests/test_owner_setup.py tests/test_scaffold.py`, `uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`. Expected: all pass with zero errors.

**Evidence** _Pending implementation._

### Task 4 · Playwright Chromium F-04 journey with isolated worker subprocess, Alpine container CLI check, docs, and full QA/security verification

**Files** `tests/browser/test_activity_execution_journey.py`, `scripts/ci/image.sh`, `README.md`, this plan, `docs/ROADMAP.md`.

**Interfaces** End-to-end Chromium journey exercising the real web `live_server` (no `CREDENTIAL_PRIVATE_KEY`) alongside isolated worker subprocesses (`run_mega_verification` and `run_scheduled_mega_runs --now=... --scenario=...`), with `service_workers="block"` and zero external requests (`restrict_to_server`).

- [ ] Write `tests/browser/test_activity_execution_journey.py` exercising in Chromium:
  - Owner signs in, links Link A, Link B, and Link C (synthetic); verifies Link A and Link B via isolated `run_mega_verification` subprocess while leaving Link C unverified (`Pending verification` / `Disabled`).
  - Configures and enables monthly schedules on Link A (`preferred_day=15`, `America/New_York`) and Link B (`preferred_day=10`, `Asia/Tokyo`).
  - Runs isolated `run_scheduled_mega_runs` subprocess at Link A's exact due UTC instant (`--now=<link_a_due_iso> --scenario=confirmed`): verifies `/dashboard/` updates Link A's `Last successful scheduled run`, advances `Next planned run` to next month, renders `Latest scheduled run` (`Successful`, `Sign-in: Confirmed`, `Sign-out: Confirmed`, `MEGA_MODE=simulated`), leaves Link B & Link C untouched; runs a duplicate `run_scheduled_mega_runs` at the exact same `--now` and confirms `processed == 0` and only 1 `Execution` row exists for Link A's period.
  - Runs isolated `run_scheduled_mega_runs` subprocess on the local day AFTER Link B's planned local day (`--now=<link_b_next_day_iso>`): verifies `/dashboard/` shows Link B `Latest scheduled run` = `Missed` (`Sign-in: Not attempted`, `Sign-out: Not attempted`), advances Link B's `Next planned run` to next month, keeps `Last successful scheduled run: None yet`, and surfaces manual MEGA link.
  - Runs isolated `run_scheduled_mega_runs` subprocess at Link B's next due instant with `--scenario=signout_unconfirmed`: verifies `/dashboard/` shows Link B `Automation` = `Paused`, `Latest scheduled run` = `Unconfirmed` (`Sign-in: Confirmed`, `Sign-out: Unconfirmed`), prominent `role="alert"` open-session warning + `https://mega.nz/login` link, `Enable schedule` available to explicitly resume, and Link A untouched.
  - Runs isolated `run_scheduled_mega_runs` subprocess at Link A's next due instant with `--scenario=mfa_required`: verifies `/dashboard/` shows Link A `Verification` = `Authentication required`, `Automation` = `Paused`, `Latest scheduled run` = `Failed` (`Sign-in: Authentication required`, `Sign-out: Not attempted`), `Enable schedule` hidden, and Link C still `Pending verification` / `Disabled` with zero `Execution` rows.
  - Asserts throughout that zero synthetic MEGA passwords, owner passwords, `CREDENTIAL_PRIVATE_KEY`, MEGA emails (in worker output), or `sim-sess-` handles appear in DOM, HTML, URLs, `localStorage`, `sessionStorage`, or worker stdout/stderr, and `blocked_requests == []`.
- [ ] Update `scripts/ci/image.sh` (preserving LF line endings, validated with `bash -n scripts/ci/image.sh`) to run an Alpine container worker smoke check (`python manage.py run_scheduled_mega_runs --settings=megalogin.config.worker` -> exit 0, JSON `processed == 0`), and update `README.md` with local simulated scheduled worker commands.
- [ ] Run the full verification suite against disposable PostgreSQL 17:
  - `uv sync --locked`
  - `uv run --locked ruff format --check .`
  - `uv run --locked ruff check .`
  - `uv run --locked mypy src manage.py`
  - `uv run --locked python manage.py check`
  - Isolated worker check (`CREDENTIAL_PRIVATE_KEY=<ephemeral> python manage.py check --settings=megalogin.config.worker`), negative web `E003` check, negative `MEGA_SCHEDULING_ENABLED=true` `E004` check, and worker `run_scheduled_mega_runs --settings=megalogin.config.worker` empty-DB smoke check
  - `uv run --locked python manage.py makemigrations --check --dry-run`
  - `uv run --locked python manage.py migrate --noinput`, rollback & re-apply (`migrate activity 0001_initial --noinput` -> `migrate --noinput`), and `migrate --check`
  - `uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`
  - `uv run --locked pytest -q` (all 424 existing tests + all new F-04 unit, PostgreSQL 17, view, and Playwright Chromium suites)
  - `pip-audit --strict --no-deps --disable-pip` against locked export
  - Gitleaks scan (`scripts/ci/secrets.sh` / clean archive + git commit range)
  - Alpine `Dockerfile` build, PostgreSQL 17 web + worker + `zoneinfo` + `run_scheduled_mega_runs` + negative `E003` checks, and Trivy scan (`scripts/ci/image.sh`)
- [ ] Record all verification results in this plan's **Evidence** sections and **Progress log**, mark completed criteria, and update [ROADMAP.md](../ROADMAP.md).

**Evidence** _Pending implementation._

## Acceptance criteria

| F-04 criterion | Verification mapping |
| --- | --- |
| PostgreSQL 17 `Execution` model in `megalogin.activity` enforces unique scheduled execution per `(link, effective_local_period)`, partial unique active (`queued`/`running`) execution per link, and `overall_outcome="successful"` requiring BOTH `signin_outcome="confirmed"` and `signout_outcome="confirmed"`, with clean additive migration & rollback. | `tests/test_activity_execution_models.py`, `manage.py migrate` / rollback / `makemigrations --check --dry-run`. |
| Worker command `run_scheduled_mega_runs --settings=megalogin.config.worker` enforces `PROCESS_ROLE == "worker"`, `MEGA_MODE == "simulated"`, `MEGA_LIVE_ENABLED=false`, `MEGA_SCHEDULING_ENABLED=false`, `CREDENTIAL_PRIVATE_KEY` only in worker role (`E003`/`E005`), zero open DB transactions across `SimulatedMegaAdapter` calls, and strict `MegaLink -> Schedule -> Execution` lock ordering. | `tests/test_activity_execution_worker.py`, `tests/test_mega_provider.py`, `scripts/ci/qa.sh`, `scripts/ci/image.sh`. |
| Stale `running` executions reconcile on startup as `Unconfirmed` (`worker_interrupted`), pausing automation without ever auto-replaying an ambiguous sign-in, and blocking late writes via `claim_token`. | `tests/test_activity_execution_worker.py`. |
| Overdue enabled schedules whose planned local calendar day elapsed reconcile as `Missed` (`not_attempted`/`not_attempted`), advancing `Schedule.next_due_at` to the next monthly date (no next-day catch-up) and never advancing `last_successful_scheduled_run_at`. | `tests/test_activity_calendar.py`, `tests/test_activity_execution_worker.py`, `tests/browser/test_activity_execution_journey.py`. |
| Due, eligible, enabled, currently verified schedules within their planned local day record attempt intent before decrypting, revalidate immediately before `SimulatedMegaAdapter`, close only the session opened by that execution, persist separate sign-in/sign-out outcomes, advance `Schedule` to next month, and update `last_successful_scheduled_run_at` ONLY when both stages are confirmed for the current credential version. Duplicate scheduler triggers execute at most once. | `tests/test_activity_execution_worker.py`, `tests/browser/test_activity_execution_journey.py`. |
| Adverse outcomes (rejected sign-in, MFA `Authentication required`, confirmed sign-in + failed/unconfirmed sign-out with open-session warning, account mismatch closing opened session, provider/network/unknown errors, crypto errors) and mid-flight credential update / disable / edit / unlink are handled safely without crashing, re-enabling, or advancing success; disabled/unverified/`Authentication required`/ineligible links never run; linked accounts remain independent. | `tests/test_activity_execution_worker.py`, `tests/test_activity_execution_views.py`, `tests/browser/test_activity_execution_journey.py`. |
| `/dashboard/` displays `In progress`/`Paused`/`Scheduled`/`Disabled`, latest scheduled run with separate sign-in/sign-out stages, updated `Last successful scheduled run` vs `Next planned run`, and clear simulated-mode / Phase 5 live-disabled copy while preserving `Cache-Control: no-store`, zero `ciphertext` queries, secret-canary non-leakage, and all 424 existing F-01/F-02/F-03/F-06 tests unchanged. | `tests/test_activity_execution_views.py`, `tests/browser/test_activity_execution_journey.py`, full `pytest -q`, `scripts/ci/secrets.sh`. |
| Full QA, security, and container verification passes (`ruff`, `mypy`, Django deploy checks, PostgreSQL 17 migrations/rollback, all unit/PG17/view/Chromium tests, `pip-audit`, Gitleaks, Alpine `Dockerfile` build/migration/`zoneinfo`/`run_scheduled_mega_runs`/Trivy). | Full local & hosted PR CI run (`scripts/ci/{qa,secrets,image}.sh` + `pip-audit`). |

- [ ] All F-04 acceptance criteria above are verified on disposable PostgreSQL 17 and green hosted `PR baseline`.
- [ ] All 424 existing F-01, F-02, F-03, F-06, scaffold, and Playwright Chromium tests continue to pass unchanged.
- [ ] Live MEGA access and live scheduling remain strictly disabled throughout Phase 5; Phase 4 cloud gates (V-01, V-02) remain open and V-03 remains recorded as waived by owner (unverified).

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-07 | Plan drafted | Marked merged F-06 plan **Done** (`0b24de3`, PR #6, 424 passing tests), created F-04 implementation plan, and linked F-04 from Phase 5 in [ROADMAP.md](../ROADMAP.md), preserving the owner's uncommitted 7 December 2026 V-03 waiver doc updates on `main`. | Owner review of F-04 plan and open decisions (overdue cutoff, pause-on-partial/MFA/credential-rejection behavior, docs commit/branch handling, and execution approach) before implementing F-04. |
| 2026-12-08 | Decisions confirmed & branch created | Owner approved F-04 plan, all 4 recommended decisions, and subagent-driven development. Committed V-03 waiver, F-06 Done, and F-04 plan on `main` and branched `feat/scheduled-mega-runs`. | Implement Tasks 1–4 against disposable PostgreSQL 17. |
