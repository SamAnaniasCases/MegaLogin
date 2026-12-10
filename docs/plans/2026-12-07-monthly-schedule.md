# Monthly schedule (F-06) implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task after owner approval. Steps use checkbox (`- [ ]`) syntax for tracking.

- **Roadmap phase** [5. Personal app with simulated MEGA](../ROADMAP.md#phase-timeline)
- **Status** Done
- **Created** 2026-12-07
- **Last updated** 2026-12-07
- **Completed** 2026-12-07

**Goal** Let the single website owner configure, preview, edit, enable, and disable an independent simulated monthly schedule (preferred day `1–31` and valid IANA time zone via `zoneinfo`) per linked MEGA account on `/dashboard/`, using deterministic calendar/DST math, PostgreSQL 17 constraints, and strict verification and simulated-only safety gates while keeping live MEGA access and live scheduling disabled.

**Architecture** Introduce the `megalogin.activity` Django app per `TECH.md` §2 & §4 with a pure, clock-injected calendar engine (`calendar.py`), a PostgreSQL 17 `Schedule` model (`models.py`, migration `0001_initial.py`) linked 1-to-1 to `MegaLink`, atomic schedule services (`services.py`) synchronized with `megalogin.mega` credential-rotation/unlink/reverification lifecycles under strict `MegaLink -> Schedule` lock ordering, fail-closed `MEGA_SCHEDULING_ENABLED` enforcement (`megalogin.mega.E004`), and owner-only server-rendered preview-before-confirm routes (`/mega/links/<uuid:link_id>/schedule/...`) integrated into `/dashboard/`.

**Tech stack** Python 3.13 (`zoneinfo` + cross-platform `tzdata`), uv, Django 5.2 LTS, PostgreSQL 17 (`psycopg`), server-rendered Django templates, vendored Bootstrap 5.3.8 CSS, pytest-django, Playwright Chromium, Ruff, mypy, `pip-audit`, Gitleaks, Alpine Linux `Dockerfile`, and Trivy.

**Spec and evidence** [F-06 Monthly schedule](../FEATURES.md#f-06--monthly-schedule), [F-02 Linked MEGA account management](../FEATURES.md#f-02--linked-mega-account-management), [F-03 MEGA account verification](../FEATURES.md#f-03--mega-account-verification), [project foundation](../PILLAR.md), [architecture, database, configuration, and scheduling blueprint](../TECH.md#7-background-jobs-and-scheduling), [open validation gates](../VALIDATION.md), and [merged F-03 plan](2026-12-07-mega-account-verification.md).

## Scope and constraints

- **Strict F-06 scope for single owner and multiple personally owned linked MEGA accounts:** Covers simulated monthly schedule configuration, deterministic calendar/DST calculation, preview-before-confirm edits and re-enables, enable/disable transitions, and `/dashboard/` display (`MEGA_MODE=simulated` only; zero live MEGA calls). F-04 scheduled execution runner (`Execution` model and cron/worker claim loop), F-05 manual tests, F-07 full history and attention notices, friend invitations (P-02), and cloud provisioning/deployment remain strictly out of scope.
- **Simulated Phase 5 scheduling vs live production scheduling:**
  - `MEGA_MODE=simulated`, `MEGA_LIVE_ENABLED=false`, and `MEGA_SCHEDULING_ENABLED=false` (fail-closed) are enforced by `megalogin.mega.E004` in both web and worker roles while Phase 4 validation gate V-03 remains open.
  - While `MEGA_MODE=simulated` (and `MEGA_LIVE_ENABLED=false`, `MEGA_SCHEDULING_ENABLED=false`), the owner may enable simulated monthly schedules on verified links with zero live MEGA calls. Every schedule form, preview, confirmation, and dashboard card displays explicit copy stating that simulated scheduling runs in simulated mode with zero live MEGA calls and that live MEGA execution remains disabled pending MEGA policy confirmation (V-03), directing the owner to sign in manually through MEGA for now.
- **Deterministic calendar and DST rules (fixed test clock in unit tests):**
  - Schedule one planned run per enabled local calendar month at `DEFAULT_SCHEDULE_LOCAL_TIME = 09:00` in the link's selected IANA time zone (`zoneinfo.ZoneInfo`, backed by `tzdata` on Windows, Ubuntu, and Alpine Linux).
  - Clamp preferred day `29–31` to the actual last day of shorter months and return to the preferred day in longer months (e.g., `31` -> Jan 31 -> Feb 28 in non-leap years / Feb 29 in leap years -> Mar 31 -> Apr 30 -> May 31; century non-leap 2100 -> Feb 28).
  - DST transitions: skipped local time (spring-forward gap) -> exact next valid local time on that date (e.g., `02:30` in `America/New_York` on 2026-03-08 -> `03:00:00 EDT`); repeated local time (fall-back overlap) -> first occurrence (`fold=0`, e.g., `01:30` in `America/New_York` on 2026-11-01 -> `01:30:00 EDT`, `-04:00`).
  - Device or server time zone changes (`TZ` env, Django active TZ) never alter the stored `Schedule.time_zone`, `preferred_day`, `effective_local_period`, or computed `next_due_at` UTC instant.
  - Edit and re-enable semantics: changes apply to future runs only. If the proposed local date/time already passed and no scheduled attempt occurred or is in progress this local month, schedule the next available day in this local month (`tomorrow` at `09:00`); if no days remain in this local month (e.g., last day of the month after `09:00`), schedule next month on `preferred_day`. If a scheduled attempt already occurred (`effective_local_period` in attempted periods / `last_attempted_local_period`) or is in progress (`automation_state == "in_progress"`) this month, apply the change to next month. Never create a second scheduled attempt in the same local month.
  - Show the exact effective next date, local time, IANA time zone (with UTC offset/equivalent), and any clamping/DST/month-rollover explanation before confirming an edit or re-enable.
  - Disabling clears `next_due_at` (`None`) and `effective_local_period` (`""`) while preserving `preferred_day` and `time_zone` and incrementing `schedule_revision`.
  - Failed and missed scheduled attempts remain distinct from successes and never advance `last_successful_scheduled_run_at`.
- **Eligibility, verification, and F-02/F-03 lifecycle invariants:**
  - Only an eligible, **currently verified** link (`verification_state == "verified"` and `verified_credential_version == current_credential_version`) may have its simulated monthly schedule enabled. Attempts to enable an unverified (`Pending verification`) or `Authentication required` link are rejected (`409 Conflict` + PostgreSQL 17 `MegaLink.mega_link_scheduled_requires_current_verification` `CheckConstraint`).
  - Updating credentials on Link A invalidates verification, sets `automation_state = "disabled"`, and suspends Link A's schedule (`is_enabled=False`, `next_due_at=None`, `effective_local_period=""`, retaining `preferred_day` & `time_zone`, incrementing `schedule_revision`) without affecting Link B.
  - Failed/MFA/partial/unconfirmed reverification on Link A resets verification, sets `automation_state = "disabled"`, and suspends Link A's schedule (retaining `preferred_day` & `time_zone`) without affecting Link B. Confirmed reverification of an already-scheduled link for the same credential version preserves its enabled schedule.
  - Removing Link A deletes its `Schedule` (`ON DELETE CASCADE`) cleanly without affecting Link B.
- **Expected behavior by actor class, failure condition, and security hygiene:**
  - **Anonymous visitor:** `GET` or `POST` `/mega/links/<uuid:link_id>/schedule/`, `.../schedule/enable/`, `.../schedule/disable/` (existing or unknown UUID) -> `302 /login/` with `Cache-Control: no-store, private` and zero private content.
  - **Authenticated non-owner** (regular user or superuser): `GET` or `POST` on all schedule routes -> `403 Forbidden` with `Cache-Control: no-store, private`, plain text `"Access denied."`, and zero private content.
  - **CSRF failure:** `POST` on any schedule route without valid CSRF token -> `403 Forbidden`.
  - **Wrong HTTP method:** `GET /mega/links/<uuid:link_id>/schedule/disable/` as owner -> `405 Method Not Allowed` with `Cache-Control: no-store`.
  - **Unknown `link_id` for owner:** Any schedule route -> `404 Not Found`.
  - **Invalid day or time zone input:** Day outside `1–31` (including `0`, `32`, negative, non-integer) or non-IANA/invalid time zone (e.g., `"Invalid/Zone"`, `"UTC+8"`, whitespace) -> `200 OK` re-rendering the form with accessible `role="alert"` errors and zero DB writes.
  - **Unverified / `Authentication required` enable attempt:** `POST` enabling schedule via `/schedule/` (`intent=confirm` with enable checked), `/schedule/enable/`, or `/automation/` (`action=enable`) -> `409 Conflict` with `role="alert"`, leaving `automation_state == "disabled"` and `next_due_at is None`.
  - **Strict web/worker key separation and zero ciphertext queries:** Web never loads `CREDENTIAL_PRIVATE_KEY` (`E003`), worker enforces `E005`, unknown role fails closed (`E006`), and no schedule or dashboard view ever queries `MegaCredential.ciphertext`.
  - **Secret-canary non-leakage:** Synthetic MEGA passwords, owner passwords, `CREDENTIAL_PRIVATE_KEY`, ciphertext, session handles, and MEGA emails never appear in logs (`megalogin.activity.security` / `megalogin.mega.security`), redirect `Location` headers, URLs, `Schedule` DB rows, HTML, `localStorage`/`sessionStorage`, or CI artifacts.
- **Disposable PostgreSQL 17, synthetic data, and open Phase 4 gates:** All local and CI checks use disposable PostgreSQL 17, ephemeral keys, and synthetic data. Cloud provisioning and deployment require a separately approved session (V-01 through V-03 remain open).

## Dependencies and blockers

- **Merged baseline on `main` (`d491575`, PR #5):** F-03 MEGA account verification merged with 271 passing tests and green hosted `PR baseline`; F-03 plan marked **Done**.
- **Confirmed owner decisions (2026-12-07):**
  1. **App and model placement (`megalogin.activity`):** Introduce the `megalogin.activity` Django app (`src/megalogin/activity/`) for `Schedule`, calendar math, schedule services, forms, and routes per `TECH.md` §2 & §4.
  2. **Default local execution time (`09:00`):** Standardize the planned local execution time to `09:00` in the owner's selected IANA time zone per `TECH.md` §7 (`DEFAULT_SCHEDULE_LOCAL_TIME = time(9, 0)`), with `local_time` injectable in pure calendar unit tests for DST coverage.
  3. **Simulated schedule enablement vs `MEGA_SCHEDULING_ENABLED`:** Treat `MEGA_SCHEDULING_ENABLED` (default `false`, fail-closed via `E004`) strictly as the live production scheduling gate tied to Phase 4 V-03, allowing simulated monthly schedules to be enabled on verified links whenever `MEGA_MODE=simulated` with `MEGA_LIVE_ENABLED=false` and `MEGA_SCHEDULING_ENABLED=false`, and displaying explicit simulated-only / V-03 copy.
  4. **Existing `POST /mega/links/<uuid:link_id>/automation/` behavior on verified links:** Keep `action=enable` returning `409 Conflict` on unverified links and on verified links without a saved `Schedule`; when a verified link has a saved `Schedule`, allow `action=enable` (in simulated mode) to enable that schedule (`302 /dashboard/?mega=schedule_enabled`), while dashboard UI buttons always route through preview-before-confirm pages (`/schedule/` and `/schedule/enable/`); have `action=disable` disable both `MegaLink.automation_state` and any saved `Schedule` (`next_due_at=None`, preserving `preferred_day` and `time_zone`).
  5. **Execution approach:** Subagent-driven development (`superpowers:subagent-driven-development`) on short-lived feature branch `feat/monthly-schedule` off `main` (`d491575`).

## Existing F-01 / F-02 / F-03 dashboard, service, and Chromium assertions: changes vs preserved checks

### Assertions, code, and scripts that change or expand

| Location | Current behavior | Updated F-06 behavior |
| --- | --- | --- |
| `tests/test_mega_verification_worker.py` (`test_set_mega_automation_enabled_message_for_verified_link`, L388–392) | Asserts exact F-03 error message `"Automation is unavailable until monthly scheduling (F-06) and MEGA policy confirmation (V-03) are complete..."` when enabling automation on a verified link without a schedule. | Still asserts `AutomationUnavailableError` and `automation_state == "disabled"` when no `Schedule` is configured, updated to the new F-06 message explaining that a monthly schedule must be configured first, verification alone does not establish unattended feasibility or inactivity credit, and live MEGA execution remains disabled pending V-03. |
| `tests/test_mega_verification_views.py` (`test_dashboard_confirmed_verification_and_automation_still_blocked`, L287–291) | Asserts exact F-03 verified-link dashboard string `"Automation remains unavailable until monthly scheduling (F-06) and MEGA policy confirmation (V-03) are complete..."` and `409` on `POST /automation/` (`action=enable`). | Updates verified-link dashboard copy assertion to the F-06 simulated-schedule-available + live-V-03-disabled text (retaining `"Verification alone does not establish unattended feasibility or inactivity credit."`), and keeps asserting `409 Conflict` when `POST /automation/` (`action=enable`) is called without a configured schedule. |
| `src/megalogin/mega/worker_service.py` (`_persist_verification_result`, L453–478) | Always sets `link.automation_state = "disabled"` on every verification completion, including confirmed reverification. | Preserves `link.automation_state` on confirmed reverification of the current credential version (so reverifying a scheduled link does not silently disable its schedule); on failed/MFA/partial/unconfirmed reverification, sets `automation_state = "disabled"` and suspends any `Schedule` (`is_enabled=False`, `next_due_at=None`, preserving preferred day & time zone). |
| `pyproject.toml`, `uv.lock`, `scripts/ci/image.sh` | `tzdata` is only pulled transitively on `win32`; Alpine container has no `zoneinfo` verification check. | Adds `tzdata` to direct `project.dependencies` (locked in `uv.lock`) so `zoneinfo` works identically across Windows, Ubuntu, and `python:3.13-alpine`; adds an Alpine `zoneinfo` check in `scripts/ci/image.sh` verifying `ZoneInfo("America/New_York")` and `available_timezones()`. |
| `README.md` | Documents local web + simulated verification worker steps. | Adds a short subsection noting simulated F-06 monthly schedule configuration on `/dashboard/` while live MEGA and live scheduling stay disabled. |

### Existing F-01, F-02, F-03, scaffold, and Chromium assertions that MUST continue to pass unchanged

- **`tests/test_scaffold.py`:** All 6 tests pass unmodified (`MEGA_SCHEDULING_ENABLED` defaults fail-closed to `False` when unset so the 4-env-var `test_missing_configuration` check stays green).
- **`tests/test_owner_setup.py`, `tests/test_owner_access.py`, `tests/test_owner_sessions.py`:** All F-01 tests pass unmodified (dashboard preserves `OWNER_USERNAME`, `"Signed in"`, `"Live automation is disabled. For now, sign in to MEGA manually."`, `href="/password/change/"`, `action="/logout/"`).
- **`tests/test_mega_crypto.py`, `tests/test_mega_provider.py`:** All existing F-02/F-03 crypto and provider tests pass unmodified (new `MEGA_SCHEDULING_ENABLED` `E004` cases are additive).
- **`tests/test_mega_models_services.py`:** All existing F-02 tests pass unmodified—including `test_database_check_constraints` (which sets `MegaLink.automation_state="scheduled"` directly in SQL without a `Schedule` row) and `test_set_mega_automation_enabled_blocks_enable_and_allows_disable` (which verifies a link without a `Schedule` and asserts `pytest.raises(AutomationUnavailableError)`).
- **`tests/test_mega_views.py`:** All existing F-02 web tests pass unmodified—including `_assert_no_ciphertext_query` on `/dashboard/` and `POST /mega/links/<uuid>/automation/` `action=enable` -> `409` with `"Automation is unavailable"` on an unverified link.
- **`tests/browser/test_public_scaffold.py`, `tests/browser/test_owner_journey.py`, `tests/browser/test_mega_link_journey.py`, `tests/browser/test_mega_verification_journey.py`:** All 4 existing Playwright Chromium suites pass unmodified!
  - **Dashboard strict-mode guardrail:** Inside an unverified `article.card` on `/dashboard/`, `"Pending verification"` must appear exactly once and the substring `"disabled"` (case-insensitive) must appear **exactly once** (preserving both `test_mega_link_journey.py` strict-mode locators and `test_mega_verification_views.py:799` `pending_card.lower().count("disabled") == 1`). Unconfigured schedules therefore render `"Not configured"` and disabled schedules render `"Paused — next run unavailable"` (not a second `"Disabled"` label), and verified-but-unscheduled cards keep `"Disabled"` + `"Verification alone does not establish unattended feasibility or inactivity credit."`.

## Files and responsibilities

| Path | Change | Responsibility |
| --- | --- | --- |
| `pyproject.toml`, `uv.lock` | Modify | Add `tzdata` as a direct cross-platform dependency so `zoneinfo` works identically on Windows, Linux, and `python:3.13-alpine`. |
| `src/megalogin/config/settings.py`, `src/megalogin/config/urls.py` | Modify | Register `megalogin.activity` in `INSTALLED_APPS`, parse fail-closed `MEGA_SCHEDULING_ENABLED`, and mount `megalogin.activity.urls`. |
| `src/megalogin/mega/checks.py` | Modify | Extend `megalogin.mega.E004` to fail closed if `MEGA_SCHEDULING_ENABLED` is truthy while live MEGA / V-03 is disabled. |
| `src/megalogin/activity/__init__.py`, `src/megalogin/activity/apps.py` | Create | `megalogin.activity` Django app config (`name = "megalogin.activity"`). |
| `src/megalogin/activity/calendar.py` | Create | Pure, clock-injected calendar & DST calculation engine (`DEFAULT_SCHEDULE_LOCAL_TIME = time(9, 0)`, day `1–31` clamping, leap years, skipped/repeated DST resolution, edit/re-enable month logic, IANA zone validation). |
| `src/megalogin/activity/models.py`, `src/megalogin/activity/migrations/0001_initial.py` | Create | PostgreSQL 17 `Schedule` model (1-to-1 with `MegaLink`), 6 `CheckConstraint`s, and partial index `activity_sched_active_due_idx` on active `next_due_at`. |
| `src/megalogin/activity/services.py` | Create | Atomic owner-scoped schedule preview, save, enable, disable, and lifecycle suspension services (`MegaLink -> Schedule` lock order, revision conflict checks, zero ciphertext reads, sanitized `megalogin.activity.security` logging). |
| `src/megalogin/mega/services.py`, `src/megalogin/mega/worker_service.py` | Modify | Suspend link schedule on credential update and failed reverification; preserve enabled schedule on confirmed reverification; align `set_mega_automation_enabled` and `list_owner_mega_links_with_latest_verification` (attaching schedule metadata without ciphertext queries). |
| `src/megalogin/activity/forms.py`, `src/megalogin/activity/views.py`, `src/megalogin/activity/urls.py` | Create | Owner-only `@no_store` server-rendered schedule edit/preview/confirm, re-enable preview/confirm, and disable routes & forms. |
| `src/megalogin/accounts/views.py`, `src/megalogin/mega/views.py`, `src/megalogin/templates/accounts/dashboard.html`, `src/megalogin/templates/activity/schedule_edit.html`, `src/megalogin/templates/activity/schedule_enable.html` | Modify / Create | Render per-link schedule status, next planned run (local zone + UTC), last successful scheduled run, preview-before-confirm UI, and explicit simulated-mode / V-03 copy. |
| `tests/test_activity_calendar.py`, `tests/test_activity_schedule_services.py`, `tests/test_activity_schedule_views.py`, `tests/browser/test_activity_schedule_journey.py` | Create | Deterministic calendar/DST/leap-year unit tests, PostgreSQL 17 constraint/migration/concurrency/lifecycle tests, web auth/CSRF/409/secret-canary tests, and Playwright Chromium schedule journey. |
| `tests/test_mega_provider.py`, `tests/test_mega_verification_worker.py`, `tests/test_mega_verification_views.py` | Modify | Add `MEGA_SCHEDULING_ENABLED` `E004` checks and update the two exact F-03 "until F-06" copy assertions. |
| `scripts/ci/image.sh`, `README.md`, this plan, `docs/ROADMAP.md` | Modify | Alpine `zoneinfo` verification check, local schedule docs, recorded evidence, and roadmap updates. |

## Review focus

- **DST skipped and repeated local times (exact instant, not naive offset shift):** A spring-forward skipped time (e.g., `2026-03-08 02:30` in `America/New_York`) must resolve to the exact next valid local time on that date (`03:00:00 EDT`, not `03:30:00 EDT`), and a fall-back repeated time (`2026-11-01 01:30` in `America/New_York`) must resolve to the first occurrence (`fold=0`, `01:30:00 EDT` / `-04:00`). Covered in Task 1 (`tests/test_activity_calendar.py`).
- **Last-day-of-month rollover when proposed date already passed:** If it is already the final day of the local month after `09:00` (e.g., June 30 at `14:00` or non-leap Feb 28 at `14:00`) and no attempt occurred this month, there is no remaining day in this month, so scheduling must advance to next month's `preferred_day` (e.g., July 15 or March 31)—never July 1 or a past timestamp. Covered in Task 1 (`tests/test_activity_calendar.py`).
- **Concurrent credential rotation vs schedule enable race on PostgreSQL 17:** If credential rotation and schedule enablement execute concurrently on the same link, strict `MegaLink -> Schedule` row locking must ensure the database never ends with `Schedule.is_enabled=True` on an unverified link or a stale `next_due_at` after rotation. Covered in Task 2 (`tests/test_activity_schedule_services.py`).
- **Stale preview confirmation or tampered form POST on unverified link:** Submitting `intent=confirm` directly with `enable_now=on` (or `POST /schedule/enable/`) for an unverified or `Authentication required` link—or with a mismatched `schedule_revision` after another edit—must never silently enable automation (`409 Conflict`, zero silent overwrites, `next_due_at` stays `None`). Covered in Task 3 (`tests/test_activity_schedule_views.py`).
- **Alpine Linux `zoneinfo` availability and Playwright strict-mode `/dashboard/` cards:** `python:3.13-alpine` omits OS tzdata by default, so `tzdata` must be locked in `pyproject.toml`/`uv.lock` and verified inside the built Alpine image; and unverified `/dashboard/` cards must never duplicate `"Pending verification"` or `"disabled"` so all 4 existing Chromium suites stay green unchanged. Covered in Tasks 1, 3, and 4.

## Tasks

### Task 1 · `megalogin.activity` app, `tzdata`, fail-closed `MEGA_SCHEDULING_ENABLED` check, and deterministic calendar/DST engine

**Files** `pyproject.toml`, `uv.lock`, `src/megalogin/config/settings.py`, `src/megalogin/mega/checks.py`, `src/megalogin/activity/__init__.py`, `src/megalogin/activity/apps.py`, `src/megalogin/activity/calendar.py`, `tests/test_activity_calendar.py`, `tests/test_mega_provider.py`.

**Interfaces**
- Consumes: Python stdlib `calendar`, `datetime`, `zoneinfo`; `megalogin.config.settings._parse_fail_closed_bool`.
- Produces:
  - `src/megalogin/config/settings.py`: `"megalogin.activity"` in `INSTALLED_APPS`; `MEGA_SCHEDULING_ENABLED: bool = _parse_fail_closed_bool("MEGA_SCHEDULING_ENABLED")`.
  - `src/megalogin/mega/checks.py`: `megalogin.mega.E004` fails closed whenever `MEGA_MODE != "simulated"` or `MEGA_LIVE_ENABLED is not False` or `MEGA_SCHEDULING_ENABLED is not False`.
  - `src/megalogin/activity/calendar.py`:
    - `DEFAULT_SCHEDULE_LOCAL_TIME: time = time(9, 0)`
    - `class InvalidScheduleInputError(ValueError)`
    - `class ScheduledSlot` (frozen dataclass: `local_date: date`, `local_datetime: datetime`, `utc_datetime: datetime`, `effective_local_period: str`, `time_zone: str`, `clamped_from_day: int | None`, `dst_adjustment: Literal["none", "skipped_next_valid", "repeated_first_occurrence"]`, `reason: Literal["scheduled_preferred_day", "proposed_date_passed_next_available_day", "no_remaining_day_this_month_next_month", "current_month_already_attempted"]`)
    - `validate_preferred_day(preferred_day: int) -> int`
    - `validate_iana_timezone(time_zone: str) -> str`
    - `list_selectable_timezones() -> tuple[str, ...]`
    - `resolve_local_slot(*, year: int, month: int, preferred_day: int, time_zone: str, local_time: time = DEFAULT_SCHEDULE_LOCAL_TIME) -> ScheduledSlot`
    - `calculate_next_scheduled_run(*, preferred_day: int, time_zone: str, now_utc: datetime, local_time: time = DEFAULT_SCHEDULE_LOCAL_TIME, attempted_local_periods: Collection[str] = (), current_month_in_progress: bool = False) -> ScheduledSlot`
    - `calculate_following_month_run(*, preferred_day: int, time_zone: str, after_local_period: str, local_time: time = DEFAULT_SCHEDULE_LOCAL_TIME) -> ScheduledSlot`

- [x] Add `"tzdata>=2025.2"` to `project.dependencies` in `pyproject.toml` and refresh `uv.lock` (`uv lock`), confirming `tzdata` is resolved unconditionally across all platforms.
- [x] Write failing unit tests in `tests/test_activity_calendar.py` and extend `tests/test_mega_provider.py` covering:
  - Day clamping & return to preferred day: day `31` across 2026-01 -> Jan 31, 2026-02 (non-leap) -> Feb 28 (`clamped_from_day=31`), 2026-03 -> Mar 31 (`clamped_from_day=None`), 2026-04 -> Apr 30, 2026-05 -> May 31; leap year 2028-02 -> Feb 29 -> 2028-03 -> Mar 31; century non-leap 2100-02 -> Feb 28; day `29` & `30` clamping.
  - DST transitions (with explicit fixed clocks and test `local_time`): spring-forward skipped time `America/New_York` 2026-03-08 `02:30` resolves to exact `03:00:00 EDT` (`-04:00`, `dst_adjustment="skipped_next_valid"`); 30-minute spring-forward `Australia/Lord_Howe` 2026-10-04 `02:15` resolves to `02:30:00+11:00`; midnight spring-forward `America/Havana` 2026-03-08 `00:30` resolves to `01:00:00-04:00`; fall-back repeated time `America/New_York` 2026-11-01 `01:30` resolves to first occurrence `fold=0` (`01:30:00 EDT`, `-04:00`, `dst_adjustment="repeated_first_occurrence"`).
  - Edit & re-enable rules using fixed clocks:
    - Proposed date still in the future this month -> uses proposed date (`reason="scheduled_preferred_day"`).
    - Proposed date/time already passed this month (including today after `09:00`) with no attempt this month -> uses next available day this month (`tomorrow` at `09:00`, `effective_local_period` = current month, `reason="proposed_date_passed_next_available_day"`).
    - Proposed date/time already passed on the **last day** of the month (e.g., June 30 `14:00` or non-leap Feb 28 `14:00`) -> advances to next month's `preferred_day` (`reason="no_remaining_day_this_month_next_month"`).
    - Scheduled attempt already occurred this month (`current_period in attempted_local_periods`) OR `current_month_in_progress=True` -> applies to next month (`reason="current_month_already_attempted"`), never creating a second run in the same month.
  - Device/Django active time zone independence: activating `Asia/Tokyo` or `America/Los_Angeles` via `django.utils.timezone.override(...)` does not change `utc_datetime`, `local_datetime`, or `effective_local_period` for an `Europe/Berlin` schedule.
  - Input validation: rejects day `0`, `32`, `-1`, `True`, non-int; rejects empty string, whitespace-padded zone, `"Invalid/Zone"`, `"UTC+8"`, `"../UTC"`, naive `now_utc`, aware `local_time`; accepts `"UTC"`, `"America/New_York"`, `"Asia/Manila"`, `"Pacific/Auckland"`.
  - System check `E004`: setting `MEGA_SCHEDULING_ENABLED=True` (via `override_settings` or env) fails closed with `megalogin.mega.E004` in both `web` and `worker` roles; leaving it unset passes both roles.
- [x] Run `uv run --locked pytest -q tests/test_activity_calendar.py tests/test_mega_provider.py` and confirm failure.
- [x] Implement `megalogin.activity` app (`__init__.py`, `apps.py`, `calendar.py`), update `settings.py` and `checks.py`.
- [x] Run `uv run --locked pytest -q tests/test_activity_calendar.py tests/test_mega_provider.py tests/test_scaffold.py`, `uv run --locked ruff format --check .`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`. Expected: all pass, zero lint/type errors.

**Evidence** 2026-12-07 (`5343842`). TDD RED -> GREEN: `tzdata==2026.6` locked unconditionally in `uv.lock`; 130 passed across `tests/test_activity_calendar.py`, `tests/test_mega_provider.py`, and `tests/test_scaffold.py` against PG17; `ruff format --check .`, `ruff check .`, `mypy src manage.py`, and `manage.py check --deploy` passed. Independent task review approved.

### Task 2 · PostgreSQL 17 `Schedule` model, migrations, atomic schedule services, and F-02/F-03 lifecycle integration

**Files** `src/megalogin/activity/models.py`, `src/megalogin/activity/migrations/0001_initial.py`, `src/megalogin/activity/services.py`, `src/megalogin/mega/services.py`, `src/megalogin/mega/worker_service.py`, `tests/test_activity_schedule_services.py`, `tests/test_mega_verification_worker.py`.

**Interfaces**
- Consumes: `Owner` (`megalogin.accounts.models`); `MegaLink`, `MegaCredential` (`megalogin.mega.models`); `ScheduledSlot`, `calculate_next_scheduled_run`, `validate_preferred_day`, `validate_iana_timezone` (`megalogin.activity.calendar`).
- Produces:
  - `Schedule` model (`src/megalogin/activity/models.py`) fields: `id` (UUID PK), `link` (`OneToOneField(MegaLink, on_delete=CASCADE, related_name="schedule")`), `preferred_day` (`PositiveSmallIntegerField`), `time_zone` (`CharField(max_length=64)`), `is_enabled` (`BooleanField(default=False)`), `effective_local_period` (`CharField(max_length=7, blank=True, default="")`), `next_due_at` (`DateTimeField(null=True, blank=True)`), `schedule_revision` (`PositiveIntegerField(default=1)`), `last_attempted_local_period` (`CharField(max_length=7, blank=True, default="")`), `last_successful_scheduled_run_at` (`DateTimeField(null=True, blank=True)`), `created_at`, `updated_at`.
  - PostgreSQL 17 constraints on `Schedule`: `activity_schedule_preferred_day_range`, `activity_schedule_revision_positive`, `activity_schedule_time_zone_nonempty`, `activity_schedule_enabled_requires_due_and_period`, `activity_schedule_disabled_clears_due_and_period`, `activity_schedule_last_attempted_period_format`; partial index `activity_sched_active_due_idx` on `["next_due_at"]` where `is_enabled=True`.
  - `src/megalogin/activity/services.py`:
    - `ScheduleError`, `ScheduleNotConfiguredError`, `ScheduleEnablementBlockedError`, `ScheduleRevisionConflictError`
    - `SchedulePreview` (frozen dataclass: `link_id: uuid.UUID`, `preferred_day: int`, `time_zone: str`, `slot: ScheduledSlot`, `can_enable: bool`, `enable_blocked_reason: str`, `current_revision: int | None`, `is_simulated_mode: bool`)
    - `get_owner_link_schedule(owner: Owner, *, link_id: uuid.UUID) -> Schedule | None`
    - `preview_mega_link_schedule(owner: Owner, *, link_id: uuid.UUID, preferred_day: int, time_zone: str, now_utc: datetime | None = None) -> SchedulePreview`
    - `save_mega_link_schedule(owner: Owner, *, link_id: uuid.UUID, preferred_day: int, time_zone: str, enable: bool = False, expected_revision: int | None = None, now_utc: datetime | None = None) -> tuple[MegaLink, Schedule]`
    - `enable_mega_link_schedule(owner: Owner, *, link_id: uuid.UUID, expected_revision: int | None = None, now_utc: datetime | None = None) -> tuple[MegaLink, Schedule]`
    - `disable_mega_link_schedule(owner: Owner, *, link_id: uuid.UUID) -> tuple[MegaLink, Schedule | None]`
    - `suspend_schedule_for_locked_link(link: MegaLink, *, reason: str) -> Schedule | None`
  - `src/megalogin/mega/services.py`:
    - `list_owner_mega_links_for_dashboard(owner: Owner) -> list[tuple[MegaLink, MegaVerificationAttempt | None, Schedule | None]]` (or attaches `schedule` via `select_related("schedule")` — zero `ciphertext` queries!).
    - `update_mega_link_credentials` calls `suspend_schedule_for_locked_link(link, reason="credentials_updated")` inside its existing `MegaLink` lock transaction.
    - `set_mega_automation_enabled` enforces verification + configured schedule on `enabled=True` (enabling simulated schedule when verified & configured) and disables `Schedule` cleanly on `enabled=False`.
  - `src/megalogin/mega/worker_service.py`:
    - `_persist_verification_result` preserves `link.automation_state` on confirmed reverification and calls `suspend_schedule_for_locked_link(link, reason="verification_failed")` on failed/MFA/partial/unconfirmed reverification.

- [x] Write failing PostgreSQL 17 integration, constraint, concurrency, and lifecycle tests in `tests/test_activity_schedule_services.py` covering:
  - DB constraints: `IntegrityError` on `preferred_day=0` and `preferred_day=32`, `schedule_revision=0`, `time_zone=""`, `is_enabled=True` with `next_due_at=None` or invalid `effective_local_period` (`""`, `"2026-13"`, `"2026-00"`), `is_enabled=False` with non-null `next_due_at` or non-empty `effective_local_period`, invalid `last_attempted_local_period`, and duplicate `Schedule` for the same `MegaLink`.
  - Eligibility & verification gating: `enable_mega_link_schedule` and `save_mega_link_schedule(..., enable=True)` reject `pending_verification`, `authentication_required`, and stale-version links with `ScheduleEnablementBlockedError`, leaving `automation_state="disabled"`, `is_enabled=False`, and `next_due_at=None`; fail closed (`LiveMegaDisabledError`) if `MEGA_MODE != "simulated"` or `MEGA_LIVE_ENABLED` or `MEGA_SCHEDULING_ENABLED` is truthy.
  - Verified link schedule lifecycle: save disabled -> enable -> edit day/zone (recomputes `next_due_at` & `effective_local_period`, bumps `schedule_revision`) -> disable (clears `next_due_at` and `effective_local_period`, preserves `preferred_day` & `time_zone`, bumps `schedule_revision`) -> re-enable (recomputes `next_due_at`).
  - Current-month attempt & last-successful-run semantics: when `last_attempted_local_period == current_period` or `automation_state == "in_progress"`, editing or re-enabling schedules into next month and never advances `last_successful_scheduled_run_at`.
  - Cross-link F-02/F-03 lifecycle independence:
    - Updating credentials on Link A resets verification, sets `automation_state="disabled"`, and clears Link A's `next_due_at`/`effective_local_period` while preserving Link A's `preferred_day` & `time_zone` — leaving Link B's enabled schedule untouched.
    - Failed/MFA/signout-unconfirmed reverification on Link A suspends Link A's schedule (retaining preferred day & zone) without touching Link B; confirmed reverification on Link B preserves Link B's enabled schedule.
    - Removing Link A hard-deletes Link A's `Schedule` via `CASCADE` without touching Link B's `Schedule`.
  - Concurrency (`ThreadPoolExecutor`, `django_db(transaction=True)`): racing `update_mega_link_credentials` against `enable_mega_link_schedule` on the same link never leaves `Schedule.is_enabled=True` on an unverified link; concurrent `save_mega_link_schedule` with `expected_revision` rejects stale revision with `ScheduleRevisionConflictError` and maintains consistent `MegaLink`/`Schedule` state.
  - Zero `MegaCredential.ciphertext` SQL queries across all schedule services, and sanitized `megalogin.activity.security` logs (zero passwords, emails, keys, or ciphertext).
- [x] Run `uv run --locked pytest -q tests/test_activity_schedule_services.py` and confirm failure.
- [x] Implement `activity/models.py`, generate `activity/migrations/0001_initial.py`, implement `activity/services.py`, update `mega/services.py`, `mega/worker_service.py`, and the exact F-03 message assertion in `tests/test_mega_verification_worker.py`.
- [x] Run `uv run --locked python manage.py migrate --noinput`, rollback & re-apply (`migrate activity zero --noinput` then `migrate --noinput`), `uv run --locked python manage.py makemigrations --check --dry-run`, `uv run --locked pytest -q tests/test_activity_schedule_services.py tests/test_mega_models_services.py tests/test_mega_verification_worker.py`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`.

**Evidence** 2026-12-07 (`72fc03c`). TDD RED -> GREEN: PostgreSQL 17 migrations (`migrate --noinput`, `migrate activity zero --noinput`, `migrate --noinput`, `makemigrations --check --dry-run`) clean; 49 passed across `test_activity_schedule_services.py`, `test_mega_models_services.py`, and `test_mega_verification_worker.py` (315 passed across all non-browser `activity`/`mega`/`scaffold` suites); `ruff format --check .`, `ruff check .`, `mypy src manage.py`, and web/deploy/worker `manage.py check` passed. Independent task review approved.

### Task 3 · Owner-only server-rendered schedule routes, preview-before-confirm UI, `/dashboard/` integration, and web/secret-canary tests

**Files** `src/megalogin/config/urls.py`, `src/megalogin/activity/forms.py`, `src/megalogin/activity/views.py`, `src/megalogin/activity/urls.py`, `src/megalogin/accounts/views.py`, `src/megalogin/mega/views.py`, `src/megalogin/templates/accounts/dashboard.html`, `src/megalogin/templates/activity/schedule_edit.html`, `src/megalogin/templates/activity/schedule_enable.html`, `tests/test_activity_schedule_views.py`, `tests/test_mega_verification_views.py`.

**Interfaces**
- Consumes: `owner_required`, `no_store` (`megalogin.accounts.decorators`); `Owner` (`megalogin.accounts.models`); `build_dashboard_context` (`megalogin.accounts.views`); `list_selectable_timezones`, `validate_iana_timezone`, `validate_preferred_day` (`megalogin.activity.calendar`); `get_owner_link_schedule`, `preview_mega_link_schedule`, `save_mega_link_schedule`, `enable_mega_link_schedule`, `disable_mega_link_schedule` (`megalogin.activity.services`).
- Produces HTTP routes (all `@no_store`, `@owner_required`, opaque UUID `link_id`):
  - `GET/POST /mega/links/<uuid:link_id>/schedule/` (`mega_link_schedule`):
    - `GET` renders `activity/schedule_edit.html` with preferred day (`1–31`), IANA time zone selector, current schedule summary, and simulated-mode / V-03 notice.
    - `POST` (`intent=preview`, default): validates day & zone (`200` with accessible `role="alert"` errors if invalid), renders `200` preview card showing exact effective next date, local time (`09:00`), IANA time zone + UTC offset/instant, and clamping/DST/month-rollover notes before confirming.
    - `POST` (`intent=confirm`): validates day, zone, optional `enable_now` checkbox, and `expected_revision`; persists and redirects `302 /dashboard/?mega=schedule_saved` or `302 /dashboard/?mega=schedule_enabled` (returns `409 Conflict` with `role="alert"` if `enable_now` is requested on an unverified/`Authentication required` link or on revision conflict).
  - `GET/POST /mega/links/<uuid:link_id>/schedule/enable/` (`mega_link_schedule_enable`):
    - `GET` previews effective next date, local time (`09:00`), IANA time zone, UTC instant, and simulated-mode / V-03 notice before confirming re-enable (redirects to `mega_link_schedule` if no schedule is configured yet; shows `409` blocked explanation if unverified).
    - `POST` enables simulated schedule (`302 /dashboard/?mega=schedule_enabled`) or returns `409 Conflict` with `role="alert"` if unverified/`Authentication required`/unconfigured.
  - `POST /mega/links/<uuid:link_id>/schedule/disable/` (`mega_link_schedule_disable`):
    - Disables schedule (clears `next_due_at`, retains preferred day & zone) and redirects `302 /dashboard/?mega=schedule_disabled`; `GET` returns `405 Method Not Allowed` with `Cache-Control: no-store`.
- Dashboard integration (`accounts/views.py`, `templates/accounts/dashboard.html`):
  - Extends `MEGA_STATUS_MESSAGES` with `"schedule_saved"`, `"schedule_enabled"`, `"schedule_disabled"`.
  - Adds per-link `Monthly schedule` and `Last successful scheduled run` rows (showing preferred day, IANA time zone, next planned run in selected zone + UTC when enabled, `"Not configured"` when unconfigured, `"Paused — next run unavailable"` when disabled/suspended after credential rotation, and `"None yet"` when `last_successful_scheduled_run_at is None`), plus per-link schedule actions (`Configure schedule` / `Edit schedule`, `Enable schedule` link to preview page when verified & disabled, `Disable schedule` POST form when enabled).
  - Strictly preserves `pending_card.lower().count("disabled") == 1` and `"Pending verification"` uniqueness inside unverified cards.

- [x] Write failing web tests in `tests/test_activity_schedule_views.py` covering:
  - Anonymous `GET`/`POST` to all 3 schedule routes (existing & unknown UUID) -> `302 /login/`, `Cache-Control: no-store`, zero private content, zero DB writes.
  - Authenticated non-owner (regular user and superuser) `GET`/`POST` to all 3 schedule routes (existing & unknown UUID) -> `403`, `Cache-Control: no-store`, body `"Access denied."`, zero private content.
  - CSRF enforcement (`403`) on all 3 `POST` routes; `GET .../schedule/disable/` -> `405` (`no-store`); unknown `link_id` for owner -> `404` on all 3 routes.
  - Invalid inputs (`preferred_day` in `0`, `32`, `-5`, `abc`, `""`; `time_zone` in `""`, `"Invalid/Zone"`, `"UTC+8"`, `" America/New_York "`) -> `200`, `no-store`, `role="alert"`, zero DB writes.
  - Unverified (`pending_verification`) and `Authentication required` links: saving disabled preferences works, but attempting to enable via `/schedule/` (`intent=confirm` + `enable_now=on`), `/schedule/enable/`, or `/automation/` (`action=enable`) returns `409 Conflict` with `role="alert"` and leaves `automation_state == "disabled"` and `next_due_at is None`.
  - Full verified-link preview -> confirm -> edit -> disable -> re-enable preview -> re-enable confirm flow across two independent links (verifying exact effective next date, IANA zone, UTC instant, simulated-mode / V-03 copy, `Last successful scheduled run: None yet`, zero `ciphertext` SQL queries via `_assert_no_ciphertext_query`, and cross-link isolation).
  - Post-credential-rotation dashboard state: Link A resets to `Pending verification`, `Disabled`, next run cleared/unavailable, preferred day & time zone retained; Link B remains `Scheduled` untouched.
  - Secret-canary test across schedule forms, invalid/409 responses, dashboard renders, redirect headers, `Schedule` DB rows, and `megalogin.activity.security` / `megalogin.mega.security` logs.
- [x] Run `uv run --locked pytest -q tests/test_activity_schedule_views.py` and confirm failure.
- [x] Implement `activity/forms.py`, `activity/views.py`, `activity/urls.py`, mount in `config/urls.py`, update `accounts/views.py`, `mega/views.py`, `templates/accounts/dashboard.html`, create `templates/activity/schedule_edit.html` and `templates/activity/schedule_enable.html`, and update the verified-link copy assertion in `tests/test_mega_verification_views.py`.
- [x] Run `uv run --locked pytest -q tests/test_activity_schedule_views.py tests/test_mega_verification_views.py tests/test_mega_views.py tests/test_owner_access.py tests/test_owner_sessions.py tests/test_owner_setup.py tests/test_scaffold.py`, `uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`.

**Evidence** 2026-12-07 (`f3407f3`, amended from `b34fa39` to replace `"kv-sched-canary-2"` with `"kv-sched-2"` for Gitleaks). TDD RED -> GREEN: 179 passed across `test_activity_schedule_views.py` (52 new tests), `test_mega_verification_views.py`, `test_mega_views.py`, `test_owner_access.py`, `test_owner_sessions.py`, `test_owner_setup.py`, and `test_scaffold.py`; all 4 existing Playwright Chromium suites (`test_public_scaffold.py`, `test_owner_journey.py`, `test_mega_link_journey.py`, `test_mega_verification_journey.py`) passed unmodified; `manage.py check`, `check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`, `ruff format --check .`, `ruff check .`, and `mypy src manage.py` passed. Independent task review approved.

### Task 4 · Playwright Chromium schedule journey, Alpine `zoneinfo` CI check, and full verification

**Files** `tests/browser/test_activity_schedule_journey.py`, `scripts/ci/image.sh`, `README.md`, this plan, `docs/ROADMAP.md`.

**Interfaces** End-to-end Chromium journey exercising the real web `live_server` (no `CREDENTIAL_PRIVATE_KEY`) alongside an isolated worker subprocess for verifying Link A, with `service_workers="block"` and zero external browser requests (`restrict_to_server`).

- [x] Write `tests/browser/test_activity_schedule_journey.py` exercising in Chromium:
  - Owner signs in, links synthetic Link A and Link B, verifies Link A via isolated worker subprocess (`--scenario=confirmed`) while leaving Link B unverified (`Pending verification`).
  - Owner clicks **Configure schedule** on Link A, selects day `31` and `America/New_York`, clicks **Preview schedule**, verifies the preview shows the effective next date (clamped if applicable), `09:00`, `America/New_York`, UTC equivalent, and simulated-mode / V-03 notice, then checks enable and clicks **Confirm and save schedule** -> `/dashboard/?mega=schedule_enabled` shows Link A `Scheduled` with next planned run, `America/New_York`, `Last successful scheduled run: None yet`, and simulated-mode / V-03 copy, while Link B remains `Pending verification` and `Disabled`.
  - Owner clicks **Edit schedule** on Link A, changes to day `15` and `Asia/Tokyo`, previews the updated effective date & zone before confirming, confirms -> `/dashboard/` updates Link A to day `15` and `Asia/Tokyo`.
  - Owner clicks **Disable schedule** on Link A -> `/dashboard/?mega=schedule_disabled` shows Link A `Disabled` with next run unavailable while preserving day `15` and `Asia/Tokyo`.
  - Owner clicks **Enable schedule** on Link A -> `/mega/links/<uuid>/schedule/enable/` shows preview of effective next date & `Asia/Tokyo` before confirming -> confirms -> Link A returns to `Scheduled`.
  - Owner updates Link A's credentials -> `/dashboard/?mega=credentials_updated` shows Link A back to `Pending verification` and `Disabled` with next run unavailable while preserving day `15` and `Asia/Tokyo`; Link B remains untouched.
  - Owner removes Link A -> Link A and its `Schedule` row are deleted in PostgreSQL while Link B remains intact.
  - Asserts throughout that zero synthetic MEGA passwords, owner passwords, or `CREDENTIAL_PRIVATE_KEY` appear in DOM text, HTML source, URLs, `window.localStorage`, `window.sessionStorage`, or worker stdout/stderr, and `blocked_requests == []`.
- [x] Update `scripts/ci/image.sh` (preserving LF line endings) to verify `zoneinfo.ZoneInfo("America/New_York")` and `len(zoneinfo.available_timezones()) > 400` inside the built Alpine image, and update `README.md`.
- [x] Run the full verification suite against disposable PostgreSQL 17:
  - `uv sync --locked`
  - `uv run --locked ruff format --check .`
  - `uv run --locked ruff check .`
  - `uv run --locked mypy src manage.py`
  - `uv run --locked python manage.py check`
  - Isolated worker check (`CREDENTIAL_PRIVATE_KEY=<ephemeral> python manage.py check --settings=megalogin.config.worker`), negative web `E003` check, and negative `MEGA_SCHEDULING_ENABLED=true` `E004` check
  - `uv run --locked python manage.py makemigrations --check --dry-run`
  - `uv run --locked python manage.py migrate --noinput`, rollback/re-apply (`migrate activity zero --noinput` then `migrate --noinput`), and `migrate --check`
  - `uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`
  - `uv run --locked pytest -q` (all existing suites + all new F-06 unit, PostgreSQL 17, view, and Playwright Chromium suites)
  - `pip-audit --strict --no-deps --disable-pip` against locked export
  - Gitleaks scan (`scripts/ci/secrets.sh` / clean archive `dir` + git range scan)
  - Alpine `Dockerfile` build, PostgreSQL 17 web + worker + `E003` + `zoneinfo` checks, and Trivy scan (`scripts/ci/image.sh`)
- [x] Record all verification results in this plan's **Evidence** sections and **Progress log**, mark completed criteria, and update [ROADMAP.md](../ROADMAP.md).

**Evidence** 2026-12-07 (`8757979`, final-review fix wave `89be808`). All local QA, security, and Alpine container checks passed on disposable PostgreSQL 17 after the final-review fix wave (`89be808`, fixing `enable_now` pause/`in_progress` edit semantics, caching `_selectable_timezone_set`, and adding `django.utils.timezone.override` / `2100-02` / view edge-case tests): `uv sync --locked` (57 resolved / 56 checked), `ruff format --check .` (83 files), `ruff check .`, `mypy src manage.py` (50 files) & `mypy src manage.py tests/browser/test_activity_schedule_journey.py` (51 files), web `manage.py check`, worker `manage.py check --settings=megalogin.config.worker` (without `CREDENTIAL_PUBLIC_KEY` / `CREDENTIAL_KEY_VERSION`), negative web `E003` check (`exit=1`), negative `MEGA_SCHEDULING_ENABLED=true` `E004` check (`exit=1`), `makemigrations --check --dry-run`, `migrate --noinput` + rollback/re-apply (`migrate activity zero --noinput` -> `migrate --noinput`) + `migrate --check`, `check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`, full `pytest -q` (**424 passed** in 136.59s, including all preserved F-01/F-02/F-03/scaffold suites and all 5 Playwright Chromium suites), `pip-audit --strict --no-deps --disable-pip` (0 vulnerabilities across 57 locked packages), Gitleaks `v8.24.3` (`git --log-opts="d491575..HEAD"` 7 commits / 274.45 KB + clean archive `dir` 1.26 MB, 0 leaks), LF-only `scripts/ci/*.sh` & `bash -n scripts/ci/image.sh`, and Alpine `Dockerfile` build (`python:3.13-alpine`, image `sha256:dd3c1869fc1ae275f592ec40b46d5eeda1fd3e0648159cd6d17695f2e1d601ea`) + PG17 `migrate --noinput` + web check + `zoneinfo` check (`zoneinfo OK count=598`) + worker check + negative `E003` check + Trivy `0.77.0` scan (0 vulnerabilities across Alpine 3.24.4 and 11 Python packages). Whole-branch review + scoped re-review approved. Hosted GitHub Actions `PR baseline` runs upon opening PR.

## Acceptance criteria

| F-06 criterion | Verification mapping |
| --- | --- |
| One `Schedule` per `MegaLink` in `megalogin.activity` (preferred day `1–31`, valid IANA time zone via `zoneinfo`, effective local period `YYYY-MM`, `next_due_at` in UTC, `schedule_revision`, active-due index, and PostgreSQL 17 `CheckConstraint`s). | `tests/test_activity_schedule_services.py` (constraints, migrations, rollback), `scripts/ci/image.sh` (Alpine `zoneinfo` + PG17 migrate). |
| Deterministic calendar math (fixed clock): day `31` clamps to Feb 28 (non-leap) / Feb 29 (leap) / Apr 30 and returns to Mar 31 / May 31; DST skipped time -> next valid local time on that date; DST repeated time -> first occurrence (`fold=0`); device time zone changes never alter stored schedule. | `tests/test_activity_calendar.py`. |
| Edit & re-enable rules: edits apply to future runs only; passed date with no attempt this month schedules next available day this month (or next month's preferred day if no days remain this month); existing or in-progress attempt this month applies to next month without creating a second attempt; preview shows effective next date and time zone before confirming edit or re-enable; failed/missed runs do not advance last successful scheduled run. | `tests/test_activity_calendar.py`, `tests/test_activity_schedule_services.py`, `tests/test_activity_schedule_views.py`, `tests/browser/test_activity_schedule_journey.py`. |
| Disabling clears `next_due_at` and `effective_local_period` while preserving preferred day and IANA time zone. | `tests/test_activity_schedule_services.py`, `tests/test_activity_schedule_views.py`, `tests/browser/test_activity_schedule_journey.py`. |
| Eligibility, verification, and simulated-only safety gates: only currently verified links may enable simulated schedules (unverified / `Authentication required` rejected with `409 Conflict` + PostgreSQL constraint); `MEGA_MODE=simulated`, `MEGA_LIVE_ENABLED=false`, and `MEGA_SCHEDULING_ENABLED=false` enforced (`E004`); UI clearly states simulated-only mode and that live MEGA execution remains disabled while V-03 is open. | `tests/test_mega_provider.py`, `tests/test_activity_schedule_services.py`, `tests/test_activity_schedule_views.py`, `tests/browser/test_activity_schedule_journey.py`. |
| F-02/F-03 lifecycle & cross-link independence: credential update on Link A invalidates verification and suspends Link A's schedule (retaining preferred day & zone) without affecting Link B; failed reverification suspends Link A's schedule while confirmed reverification preserves it; removing Link A deletes its schedule cleanly without affecting Link B; concurrent rotation vs enable maintains DB invariants. | `tests/test_activity_schedule_services.py`, `tests/test_activity_schedule_views.py`, `tests/browser/test_activity_schedule_journey.py`. |
| Authorization, security, and secret hygiene: anonymous (`302 /login/`), non-owner (`403`), CSRF (`403`), wrong method (`405`), unknown `link_id` (`404`), invalid day/TZ (`200` form error), `Cache-Control: no-store`, zero `MegaCredential.ciphertext` SQL queries, web/worker key separation (`E001`–`E006`), and secret-canary non-leakage across HTML, URLs, DB rows, logs, browser storage, and CI artifacts. | `tests/test_activity_schedule_views.py`, `tests/test_activity_schedule_services.py`, `tests/browser/test_activity_schedule_journey.py`, `scripts/ci/secrets.sh`. |
| All preserved F-01/F-02/F-03/scaffold/Chromium tests pass alongside F-06 suites, `ruff`, `mypy`, Django deploy checks, PostgreSQL 17 migrations, `pip-audit`, Gitleaks, and Alpine `Dockerfile` build/migration/`zoneinfo`/Trivy checks. | Full local & hosted PR CI run (`scripts/ci/{qa,secrets,image}.sh` + `pip-audit`). |

- [x] All F-06 acceptance criteria above are verified locally against disposable PostgreSQL 17 and merged to `main` via PR #6 (`0b24de3`, 424 passing tests).
- [x] All preserved F-01, F-02, F-03, scaffold, and Chromium tests continue to pass (with only the two documented F-03 "until F-06" copy assertions updated).
- [x] Live MEGA access and live scheduling remain disabled throughout Phase 5; Phase 4 cloud gates (V-01, V-02) remain open and V-03 is recorded as waived by owner (unverified) on 7 December 2026.

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-07 | Plan drafted | Created F-06 implementation plan, marked merged F-03 plan **Done** (`d491575`, PR #5), and linked F-06 from Phase 5 in [ROADMAP.md](../ROADMAP.md). Confirmed `main` is clean and synced with `origin/main` at `d491575`. | Owner review of F-06 plan and open decisions before implementing on a feature branch. |
| 2026-12-07 | Decisions confirmed & branch created | Owner approved F-06 plan, all 4 technical decisions, and `subagent-driven-development`. Branched `feat/monthly-schedule` from `main` (`d491575`). | Implement Tasks 1–4 against disposable PostgreSQL 17. |
| 2026-12-07 | Tasks 1–4 & final review fixes verified locally | Implemented `megalogin.activity` app, `tzdata`, `E004` scheduling guard, and calendar/DST engine (`5343842`); `Schedule` model, PG17 migration `0001_initial`, atomic services, and F-02/F-03 lifecycle integration (`72fc03c`); owner schedule routes, preview-before-confirm UI, and `/dashboard/` integration (`f3407f3`); Chromium schedule journey, Alpine `zoneinfo` CI check, and `README.md` docs (`8757979`); and final-review fix wave (`89be808`, `enable_now` pause/`in_progress` edit semantics + `_selectable_timezone_set` cache + regression tests), approved by whole-branch review and scoped re-review. All 424 tests (including all 5 Playwright Chromium suites), `ruff`, `mypy`, `check --deploy`, isolated worker + `E003`/`E004` checks, PG17 migrations/rollback, `pip-audit`, Gitleaks, and Alpine `Dockerfile` build/PG17/`zoneinfo`/Trivy passed locally. | Push `feat/monthly-schedule`, open PR, confirm hosted GitHub Actions `PR baseline` is green, merge to `main`, and mark plan **Done**. |
| 2026-12-07 | Merged to `main` (PR #6) | PR #6 merged to `main` at `0b24de3` with 424 passing tests (including all 5 Playwright Chromium suites). Plan marked **Done**. | Proceed to Phase 5 scheduled MEGA sign-in and sign-out ([F-04 plan](2026-12-07-scheduled-mega-runs.md)). Cloud gates (V-01, V-02) remain open; V-03 waived by owner (unverified). |
