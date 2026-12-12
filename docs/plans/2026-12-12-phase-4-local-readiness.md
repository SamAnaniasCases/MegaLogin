# Shared monthly scheduling and local backup readiness implementation plan

> **For agentic workers** The owner approved local implementation. Use Superpowers executing-plans with test-driven development, independent review and scoped re-review. The owner later authorized a local checkpoint commit. Push, PR, merge, cloud activity and real delivery remain out of scope.

- **Roadmap phase** [4. Feasibility validation](../ROADMAP.md#phase-timeline)
- **Status** Done
- **Created** 2026-12-12
- **Last updated** 2026-12-12
- **Completed** 2026-12-12 (local scope only)

**Goal** Let one owner rehearse a single monthly batch, see each account's outcome and verify three independent kinds of encrypted application backup on a disposable local system.

**Architecture** Keep the Django monolith. PostgreSQL coordinates the shared occurrence, per-link work and durable backup requests. Existing commands run outside web requests. A distinct local export process handles only backups. No new queue server, polling service, provider SDK or public worker.

**Tech stack** Python 3.13, Django 5.2, zoneinfo, Psycopg 3, PostgreSQL 17, PyNaCl, uv, pytest-django, Playwright Chromium and Alpine Docker. Evaluate locked Gunicorn and WhiteNoise additions in Task 5.

**Spec and evidence** [Foundation](../PILLAR.md), [F-01 through F-07 and backups](../FEATURES.md), [technical blueprint](../TECH.md), [V-01 through V-03](../VALIDATION.md), [Railway review](../hosting-sandbox-research.md), [prior feasibility draft](2026-12-12-idle-scheduling-zero-charge.md). Preserve the shipped [calendar](2026-12-07-monthly-schedule.md), [scheduled](2026-12-07-scheduled-mega-runs.md), [manual](2026-12-10-manual-mega-test.md) and [history and notice](2026-12-12-status-activity-notices.md) evidence as historical baselines.

## Scope and constraints

- Local only. Set `MEGA_MODE=simulated`, `NOTICE_MODE=simulated`, `MEGA_LIVE_ENABLED=false` and `MEGA_SCHEDULING_ENABLED=false` in every role. Fail closed before any work. Use isolated PG17, synthetic identities, ephemeral keys and local captures. No real MEGA access, files, credentials, production data, external notices, invitations or Phase 6.
- The owner approved Railway Free hosting with strict zero charge exposure, no paid account or required subscription. No account setup, paid fallback, provisioning, deployment, timer registration or remote experiments. Keep GitHub Actions for CI and simulated regression only.
- The 7 December 2026 [personal V-03 waiver](../VALIDATION.md#v-03--mega-permission-and-inactivity-credit) stands. Permission, inactivity credit and file retention remain unverified. Reassess any MEGA reply immediately. Keep direct sign-in reminders and separate per-account eligibility.
- This document supersedes the earlier draft for local work. Google instructions remain historical. No automated rollback that restores old schedules after cutover.

## Dependencies and blockers

**Approved before application changes on 12 December 2026**

1. Confirm `Asia/Manila` for the approved 23rd at 01:00. The target is **17:00 UTC on the 22nd**. Keep F-04's same-day window for already due accounts through the end of the 23rd. An enablement or conversion at or after the start joins next month. A late trigger and a late opt-in have different effects.
2. Approve the owner preview and atomic conversion in Task 1, the regression changes below and the remaining local plan. A silent rewrite could move a run forward or reopen an attempted month. Retaining two active calendars would leave two sources of due work. Use one fixed calendar and per-link participation.
3. Approve creating `codex/phase4-readiness` in this checkout from reverified `main` at `c45c9be`. Carry all modified and untracked docs forward unstaged. Compare names and hashes before and after switching. Stop on unexpected divergence. No stash, reset, clean, stage, commit, push, merge or PR. Implement here with independent review of the full working diff including new files, then scoped re-review of fixes.

**Separate later decisions** Neon Free PG17, Scheduled Functions, Singapore, assigned Railway locations, any dispatcher, export placement, buckets, monitoring and email are proposals. They do not block local work. Keep independent backup storage, offline encrypted downloads, recovery during suspension or outage, key custody, acceptable recovery time and data loss, and final restore and disaster recovery procedures **open**. No restore feature, recovery claim or provider selection in this plan.

## Files and responsibilities

Paths use `app/` for `src/megalogin/` and `commands/` for `src/megalogin/activity/management/commands/`. Brace groups enumerate files.

| Path | Change | Responsibility |
| --- | --- | --- |
| `app/activity/{calendar,models,services,forms,views,urls}.py`, `app/accounts/views.py`, `app/mega/services.py`, `app/templates/` | Modify | One calendar, owner migration preview, per-link decisions and truthful dates |
| `app/activity/{batches,worker_service}.py`, `app/mega/worker_service.py`, `commands/run_scheduled_mega_runs.py` | Add batches, adapt workers | Serial execution, missed periods, durable membership and completion |
| `app/activity/migrations/0004_shared_calendar.py`, `0005_monthly_batch.py`, `0006_backup_request.py` and `0007_backup_cleanup_pending.py` in the same directory | Create | Additive schemas and constraints with PG17 transition checks |
| `app/activity/{backup_requests,backup_export,backup_storage}.py`, `commands/{export_backups,prune_backups}.py` | Create | Durable requests, verified local snapshots and independent cleanup |
| `app/config/`, `Dockerfile`, `scripts/ci/`, `tests/`, `infra/validation/` | Extend locally | Bounded roles, runtime checks, synthetic scenarios and future evidence checklist |
| `README.md`, `docs/{FEATURES,TECH,VALIDATION,ROADMAP}.md`, this plan | Update as verified | Usage, current behavior, gate evidence, timeline and test results |

## Review focus

- A legacy execution can belong to different months in the original zone and Manila. Guard against duplicates in both (Task 1).
- A second process can skip a locked link and claim a different account. A worker can also cross midnight mid-loop (Task 2).
- A late or scoped command must never close an incomplete batch. A removed account must stay removed (Task 2).
- An edit during a batch still warrants its own backup. A crash after writing bytes must never cause a second verified replacement (Task 3).
- A sleeping process cannot enforce expiry, retry or alert deadlines. Separate logical expiry, physical cleanup and actual evidence (Tasks 3, 6 and 7).

## Regression changes for owner review

Preserve all 637 collected IDs, including nine cases in eight browser files, and all unrelated assertions. Keep existing parameter IDs. Keep old names where a name describes legacy input. Test real pre-conversion data when a case concerns a retired behavior. No compatibility switch that runs an old schedule. No skip, xfail, deletion or bulk timestamp replacement.

| Affected cases | Proposed change and coverage retained |
| --- | --- |
| `tests/test_activity_calendar.py:34,98–400` | Keep the 09:00, preferred-day, clamping, DST and tomorrow examples as explicit **legacy** calculations used to interpret migration previews. Assert the active default is 01:00 and the next shared slot never rolls to tomorrow. Preserve generic invalid-input and cutoff cases. |
| `tests/test_activity_schedule_services.py:464,863,1150`, `tests/test_activity_schedule_views.py:272–1246` | Replace arbitrary day/zone success and edit assertions with previews of old → shared dates, tampered override rejection and confirmation. Retain revision races, pause, re-enable, link isolation, denial and exact local/UTC formatting. |
| `tests/test_activity_execution_worker.py:240,441,670,1176,1559`, `tests/test_activity_execution_views.py:222` | Move active due and advancement fixtures to the 23rd. Keep past instants, elapsed-day, rollover, prior outcomes and multi-month limits. Replace a mid-run day edit with a rejected calendar change and an allowed participation change. Extend the single-link concurrency test at line 1493 across links. |
| `tests/browser/test_activity_{schedule,execution,manual_test,history}_journey.py` | Replace editable controls, independent due dates and 09:00 previews with one shared preview and participation controls. Exercise separate outcomes at a common due time. Retain both history cases, manual immutability, privacy and accessibility checks. |
| `tests/test_mega_verification_worker.py:389` and scheduling fixtures in manual, observation and notice tests | Update obsolete setup guidance if needed. Preserve denial until confirmed, exact notice and historical timestamps unrelated to the new due time, stored stage evidence, query budgets and zero ciphertext reads. |

Before editing a test, map its collected ID to the conflicting assertion and replacement. Present additional conflicts for review before changing them. Compare sorted IDs after every milestone. The baseline is fresh collection, never the cumulative pytest cache.

## Tasks

For each behavior change write the named test first, run the focused command to prove the intended failure, implement the minimum change, rerun it and refactor on green. Record date, commands, red and green results, review findings and gaps under each task. The later local commit instruction supersedes the original no-stage and no-commit restriction only.

### Task 1 · Shared monthly schedule and safe migration

**Files** Calendar and owner files above, `app/activity/migrations/0004_shared_calendar.py`, `app/templates/accounts/dashboard.html`, `app/templates/activity/{schedule_edit,schedule_enable,_status,history}.html`, `tests/test_activity_{calendar,schedule_services,schedule_views,shared_migration}.py`, affected regression files, `README.md`, `docs/{FEATURES,TECH}.md`.

**Interfaces** `shared_slot(year: int, month: int) -> ScheduledSlot` and `next_shared_slot(*, now_utc: datetime, excluded_periods: Collection[str]) -> ScheduledSlot`. Keep `Schedule` for per-link state, revision and last success. A single owner calendar records activation and the first effective period.

- [x] Add `test_shared_slot_and_opt_in_boundary` and `test_migrate_mixed_schedules_once`. Require Dec 22 16:59:59 UTC to be early and 17:00:00 due for existing participants. Test January rollover, leap February, host-zone changes, original-zone month edges, pending work and stale previews.
- [x] Run `uv run --locked pytest -q tests/test_activity_calendar.py tests/test_activity_shared_migration.py tests/test_activity_schedule_services.py tests/test_activity_schedule_views.py` before and after changes.
- [x] Migrate disposable PG17 from `activity.0003_notice` with mixed states and from empty. Keep prior values for preview. Block new scheduled claims on unconverted rows. Show old zone, old due time, proposed shared local/UTC start and each link's first opportunity or hold reason. Keep manual work available. No scheduling side effect on GET or schema migration.
- [x] Confirm via owner-only CSRF POST. Recompute under locks in stable order and reject any changed membership, revision, effective date or active scheduled claim. Reconcile elapsed legacy opportunities as Missed without replay before conversion. Explicitly show any superseded unstarted date. Preserve disabled, unverified and paused states, previous observations, revisions and history. Never implicitly enable. Check stored period, executions and actual scheduled attempt instants in the new zone before assigning the first strictly future slot. A recorded Missed also occupies the existing unique slot. For example a missed December 10 run reconciled on December 15 moves that link to January 23. Show this before confirmation and test it. Repeat confirmation is harmless.
- [x] Remove per-link calendar input from every write path including the automation shortcut. Keep per-link enable preview, disable, verification and Test now. Display shared time separately from each link's availability. Store UTC, preserve original execution periods and never invent an original zone when absent. Use the same resolver for advancement. Keep scheduled activity off until Task 2's serial path is available.
- [x] Verify both schema paths, failed conversion rollback, reapplication, disabled/removed links and no loss of history or duplicate current-month work. Reverse schema only on a disposable fixture before activation. After activation prefer a forward fix with scheduled work stopped.

**Evidence** 12 December. Three initial failures exposed the old cutoff, editable overrides and missing confirmation route. The mixed conversion, revised date and rollback tests use synthetic data. The migration regression now requires the new reference to be null and all old field values to match.

### Task 2 · Sequential background processing

**Files** Batch and worker files above, `app/activity/{models,services,notices,outcomes}.py`, `app/activity/migrations/0005_monthly_batch.py`, `tests/test_activity_{batch,execution_worker,manual_test_worker,notice_enqueue}.py`, `tests/test_mega_verification_worker.py`.

**Interfaces** Keep `process_scheduled_mega_runs` and its CLI summary. `MonthlyBatch` is unique by owner and period. `BatchItem` is unique per batch and link reference. Only an unscoped scheduled pass can establish full membership and finalize the batch.

- [x] Add `test_peak_one_across_workers_and_links`, `test_midnight_before_second_claim`, `test_scoped_pass_cannot_finalize` and `test_crash_before_and_after_result`. Run `uv run --locked pytest -q tests/test_activity_batch.py tests/test_activity_execution_worker.py tests/test_activity_manual_test_worker.py tests/test_activity_notice_enqueue.py tests/test_mega_verification_worker.py` red then green.
- [x] Freeze the roster on first full due pass, with stable order and recorded skip reasons. Newly enabled links wait for their first future opportunity. Recheck eligibility, verification version, permission to run, revision and a fresh aware clock per claim and just before starting. Preserve per-link period uniqueness. An isolated `--link-id` simulation uses the same exclusion and period guards. Keep durable evidence that the period started. Test a scoped-only start before midnight followed by a full pass after midnight. Include the prior result once, mark remaining expired due items Missed, and request one backup on full reconciliation. Never credit a scoped pass as full completion.
- [x] Serialize scheduled work across processes with one PostgreSQL session advisory lock on a dedicated direct connection, released on exit. Never hold a transaction over simulated calls. Preserve `MegaLink → Schedule → Execution → MegaVerificationAttempt` lock order, short commits, claim tokens and stale-result rejection. A missing lock or unresolved active claim blocks a new start. Treat a lost connection as interruption, stop the old worker and reconcile durable evidence before continuing.
- [x] Commit each outcome before the next account. Preserve F-03/F-05 on-demand queues and same-link exclusion, F-04 pause rules and F-07 notices and independent dates. Continue after isolated failures. Keep a busy eligible item pending, allow other ready items, and recheck on a bounded subsequent pass. Distinguish lock contention from a terminal skip. Unlink leaves only an anonymous disposition. Reconcile stale intent after 900 seconds with no repeat. A stale manual-worker reconciliation must agree with the batch.
- [x] At local midnight mark each unstarted due opportunity Missed once with neither stage attempted. Preserve the 24-period reconciliation bound. Keep expired periods separate from a current run. Do not create historical snapshots for wholly absent runs. Reconcile an interrupted simulated batch to terminal evidence before finalization, even after midnight.
- [x] Finalize exactly once when all items are terminal, including all-skipped and zero-eligible batches. Preserve failed and uncertain final results. Leave incomplete on infrastructure faults. Keep the existing single simulated notice pass per scheduled command.

**Evidence** 12 December. Four batch tests initially failed. The first serial run passed 241 of 242. The owner approved testing a fresh claim blocking a second link, then reconciliation and late-worker claim loss in May. Both assertions now run in sequence. The owner also approved replacing the two May 20 execution-model expectations with May 22 at 17:00 UTC, retaining completed and cancelled exclusions.

### Task 3 · Backup requests, execution and retention

**Files** Backup files above, `app/activity/{models,services,batches,worker_service,history}.py`, `app/activity/migrations/0006_backup_request.py`, `app/mega/{services,worker_service}.py`, `app/config/backup.py`, `tests/test_backup_{requests,export,retention}.py`.

**Interfaces** `BackupRequest` has a unique category and source pair, request time, state, attempt count, next retry, claim, object reference and verified time. Automatic sources are change IDs, manual sources are owner action IDs, monthly sources are batch IDs. A storage interface offers create-only write, readback and deletion by opaque name. Only isolated local storage is implemented.

- [x] Write `test_commit_and_rollback_matrix`, `test_rapid_reverse_edit_preserves_each_revision`, `test_edit_during_batch`, `test_failed_last_item_still_exports`. Run `uv run --locked pytest -q tests/test_backup_requests.py` before and after implementing durable requests.
- [x] Insert the request in the business transaction. Only committed rows are visible to the exporter. Use an after-commit wake hint with a bounded local drain command for lost hints. Cover link create, change and removal, participation, migration, manual and verification results, safety pauses and recoverable history changes. One request per logical mutation, including a multi-row operation. Exclude reads, rejection, no-op, rollback, transient claims, notice transport and backup bookkeeping. Suppress only writes belonging to monthly processing. Never use a global batch flag.
- [x] In the same transaction as batch completion request exactly one monthly copy, including failed, missed and skipped dispositions. Verify crash before and after commit, duplicate finalize, distinct same-day manual actions and idempotent resubmission. Export and retry failures cannot alter outcomes or call account workers.
- [x] Write `test_ciphertext_only_and_verified_readback`, `test_corruption_and_retry_exhaustion` and `test_category_rotation_and_idle_expiry`. Run `uv run --locked pytest -q tests/test_backup_export.py tests/test_backup_retention.py` red then green.
- [x] Export a bounded consistent view of committed configuration, opaque link references, terminal history, separate observed dates and batch dispositions. Pin each request to immutable, allowlisted application revisions in the same transaction. Test A → B → A before export and require both distinct committed states in order. Release superseded revisions when no pending request needs them. Never stage a plaintext backup object. Preserve final batch evidence even on delayed export, respecting unlink privacy. No raw identifiers, passwords, hashes, credential ciphertext, sessions, keys, tokens, challenges, executable queues or MEGA files. Test field allowlists with synthetic canaries.
- [x] Encrypt in memory with PyNaCl using separate ephemeral test key material before writing anything. Store only ciphertext outside the repo and web roots. Bind format, request, category, counts and snapshot time in the encrypted manifest. Compare readback to a trusted digest recorded separately in PG17 and verify the authenticated contents in isolated tests. Distinguish verified storage from proven restore. No decryption key in web or export settings. Reject wrong keys, tampering, oversized data and incomplete writes.
- [x] Claim with a short transaction, perform I/O outside it and finalize conditionally on the claim. Recover an orphaned write by verified identity and digest or discard it safely. Propose three total attempts with delays of 5 and 30 minutes after failures. Test parallel consumers, lost acknowledgements and terminal failure. Never overwrite a verified object.
- [x] Serialize rotation per category. Keep the three newest verified snapshots by creation time and stable ID. Apply age expiry at creation + 60 × 24 hours to automatic and manual only, even with fewer than three. Exclude expired copies immediately and retry failed deletion visibly via `prune_backups` independently of new writes. Test before/at expiry, a failed fourth export, out-of-order completion and July 23 to September 23 (62 days) plus a failed October monthly replacement.

**Evidence** 12 December. Eight initial failing backup tests. The first combined pass with batch cases passed 12 in 15.89s. A PostgreSQL NOTIFY after commit supports bounded LISTEN or direct drain. Sealed payloads stay in PostgreSQL until verification, expiration or terminal failure. A verified export is local storage evidence only. Recovery remains open.

### Task 4 · Owner backup management

**Files** `app/activity/{views,urls,backup_requests}.py`, `app/templates/accounts/dashboard.html`, `app/templates/activity/backups.html`, `tests/test_backup_views.py`, `tests/browser/test_backup_journey.py`, `README.md`.

**Interfaces** Owner-only `GET /backups/` and CSRF-protected `POST /backups/now/` with one request ID per form action, redirect after POST.

- [x] Write `test_backup_authorization_and_privacy` and `test_back_up_now_without_scheduled_activity`. Run `uv run --locked pytest -q tests/test_backup_views.py tests/browser/test_backup_journey.py` red then green.
- [x] Link from the dashboard without increasing its query budget. Show each category, request time, pending/running/retry/failed/verified status, latest verified time, copies available and expiry. Retain prior success after failure. Label expired or unavailable copies accurately. Distinguish request acceptance from verification. No download, key display or restore control.
- [x] Verify anonymous, expired, non-owner, wrong method, CSRF, duplicate and cross-owner cases, private no-store responses, sanitized errors and browser storage. Test a second deliberate action, keyboard navigation and narrow layout. Closing the browser cannot cancel a committed request.

**Evidence** 12 December. The missing routes and dashboard link failed both tests initially. Owner and Chromium keyboard paths passed on the new page at 360 and 1280 pixels. Impeccable could not resolve the Django static tag for Bootstrap, so stylesheet diagnostics were incomplete. No external delivery.

### Task 5 · Railway-compatible local runtime

**Files** `pyproject.toml`, `uv.lock`, `Dockerfile`, `app/config/{settings,worker,backup,validation,wsgi}.py`, `app/{mega,activity}/checks.py`, `scripts/ci/image.sh`, `infra/validation/grants.sql`, `tests/test_validation_{runtime,roles}.py`, `README.md`.

**Interfaces** Add an explicit local Linux web start using `megalogin.config.wsgi:application` and `PORT`. Retain default `manage.py check` and bounded commands. Only loopback or an isolated container network is used.

- [x] Add `test_runtime_rejects_unsafe_modes` and `test_role_permissions`. Run `uv run --locked pytest -q tests/test_validation_runtime.py tests/test_validation_roles.py` before and after changes.
- [x] Exercise locked WSGI and local static serving, explicit host/origin controls, secure proxy handling, deployment settings and verified TLS against a disposable test database. Keep local defaults. Verify invalid host, certificate, role, mode or key fails closed without sensitive diagnostics. Separate migration, web, worker, export and cleanup grants. Deny credential reads in export and web, restrict cleanup to backup records and exercise link replacement under those grants.
- [x] Smoke-test the same image under 1 vCPU and 0.5 GB memory per service. Record boot, peak usage and exit. Check the worker can be invoked without a dashboard request, closes idle DB connections and exits. Simulate a lost wake and cold 502 locally. No always-on polling, public worker, external scheduler, remote URL or automatic deployment.

**Evidence** 12 December. Four tests failed before adding role checks and replacing a ciphertext read on update. Locked Gunicorn 27.0.1 and WhiteNoise 6.12.0. The first HTTP readiness probe held the only worker connection open. Closing the probe and disabling the unused control socket allowed the [Linux rehearsal](../../infra/validation/local_smoke.py) to pass. Startup plus HTTP checks took 8.07 seconds, web peak 69,324,800 bytes and exit 0 with 1 CPU and 500 MiB. PG17 verified TLS, credential replacement, restricted grants, invalid host and CA, static assets and separate worker, export and cleanup passed. No Free entitlement, region, wake or cost inference.

### Task 6 · Synthetic failure validation and regression

**Files** `tests/test_validation_scenarios.py`, `tests/browser/`, `scripts/ci/{qa,image,secrets}.sh`, `.github/workflows/pr-ci.yml` (reference), this plan and `docs/VALIDATION.md`.

- [x] Add `test_monthly_rehearsal_without_web` and `test_missing_completion_is_not_success`. Run `uv run --locked pytest -q tests/test_validation_scenarios.py` red then green. Use a test-only clock, simulated providers and local observer. Distinguish absent wake, unavailable DB, failed transaction, completed adverse batch and missing backup. Proposed observation points are 01:15 for the batch, 02:00 for monthly backup and 60 minutes from other requests. These are local test values only.
- [x] Exercise duplicate and scoped starts, arbitrary order, crash before and after intent, lost commit acknowledgement, stale worker, partial result, busy account, late wake, a wholly missed month, no eligible accounts, pending change during export, failed final item, independent notice retries and backup-only retries. Prove a missing monthly trigger stays visible even without a worker completion.
- [x] Run the verification matrix below. Review the complete local diff independently, fix findings with reproductions and request scoped re-review. Record findings, resolutions, remaining risks and exact checks. Keep the plan open for any missing required results.

**Evidence** 12 December. Four initial scenario failures covered the missing observer, resaving a due schedule and missing credential material. The first full run passed 644 of 654. Eight failures exposed missing legacy time-zone and pause details, one was the execution-model date, one was the additive migration assertion. See the progress log for reruns. No hosted CI or cloud gate implied.

### Task 7 · Prepare the cloud validation decision

**Files** `infra/validation/runbook.md`, `docs/{hosting-sandbox-research,VALIDATION,ROADMAP}.md`, this plan and the prior feasibility draft.

- [x] Prepare a paper-only matrix for continuing Railway Free. Count services, export isolation, wake and retry paths, network permissions, region assignment, shared credit, bucket unavailability, cleanup timing, failure signals, rollback, teardown and closed-cycle usage reconciliation. List each unresolved provider choice and evidence owner.
- [x] Check that a dispatcher plus web plus private worker consumes all three slots. Compare that option with a restricted wake route on the web service, which could free an exporter slot but would wake the dashboard service and change the idle validation design. Neither is adopted. Reject any topology requiring paid upgrades or a public account worker.
- [x] Review against [V-01 and V-02](../VALIDATION.md) and the [provider review](../hosting-sandbox-research.md). Require separate permission for provider adoption, cloud setup, external monitoring and delivery, recovery and Phase 6. Keep all live and billing paths disabled.

**Evidence** 12 December. [Decision matrix](../../infra/validation/runbook.md) documents two possible topologies, each unresolved dependency and evidence owner. No resources created.

## Verification matrix

Use the isolated setup in `scripts/ci/qa.sh` or document Windows equivalents. Keep temporary evidence outside Git and redact outputs.

| Check | Required result |
| --- | --- |
| Baseline and final | Before code changes and at completion run `uv run --locked pytest --collect-only -q`, `uv run --locked pytest -q` and `uv run --locked pytest -q tests/browser` on disposable PG17 with Chromium. Require all original IDs plus new cases, no unexpected skips or failures. |
| QA | `bash scripts/ci/qa.sh` covers locked sync, `uv run --locked ruff format --check .`, `uv run --locked ruff check .`, `uv run --locked mypy src manage.py`, web and worker checks, `makemigrations --check --dry-run`, `migrate --noinput`, `migrate --check` and `check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`. Also run the new local validation settings and negative mode checks. |
| Audit | Use the workflow's `uv export --locked --no-emit-project --no-hashes -o "$RUNNER_TEMP/locked.txt"` then `uv run --locked pip-audit --strict --no-deps --disable-pip -r "$RUNNER_TEMP/locked.txt"`. Record exact findings or unavailable inputs. |
| Secrets and image | Run pinned Gitleaks directory mode from `scripts/ci/secrets.sh` on all deliverable files including untracked files. A base-to-head scan cannot cover uncommitted changes. Defer the PR range check until commits are authorized. Run `bash -n scripts/ci/image.sh` and `bash scripts/ci/image.sh` for Docker build, PG17 migrations, command smoke tests and pinned Trivy. Record digest, scan scope and findings. |

## Acceptance criteria

- [x] Owner-confirmed conversion and shared schedule work through the UI and independent worker. Eligible links run serially with no expired replay, preserving per-link safety, manual work and dates.
- [x] Three distinct encrypted backup paths, rotation, expiry, failure isolation, status and authorization pass local checks.
- [x] Local runtime and synthetic rehearsal pass. Baseline, new cases, tool results, independent review and re-review have recorded evidence.
- [x] Cloud readiness checklist identifies unresolved approvals. V-01 and V-02 remain open without measurements. Recovery remains undecided. V-03 remains waived and unverified.

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-12 | Read-only baseline and draft | `git ls-remote --exit-code origin refs/heads/main`, `main`, `origin/main` and HEAD agree at `c45c9be`. Tree `1d99e8b` matches `6639bbc`. Five modified and two untracked documents on arrival, nothing staged. Local `.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider --collect-only -q` collected 637 tests in 3.30s, nine Chromium cases across eight suites. No test execution or implementation checks yet. | Owner review of plan, Manila time and branch handling. |
| 2026-12-12 | Independent draft review | Clarified consumed Missed periods, scoped work crossing midnight and rapid reverse edits before export. | Owner decision pending. Implementation review still required. |
| 2026-12-12 | Documentation checks | `git diff --check` passed with a line-ending warning for VALIDATION.md. Checked all 125 relative link paths across the five planning documents touched and whitespace in the three untracked files. Seven tasks, all acceptance checks open. | No code, database or hosting changes. |
| 2026-12-12 | Approval and baseline | Owner approved Manila time, changeover, affected assertions and in-place branch. All eight documentation files carried over. Baseline on disposable PG17.12 passed 637 cases in 517.24s. | Newer owner instruction permits local commit and requests Superpowers subagent-driven development after the checkpoint. |
| 2026-12-12 | Windows equivalents of QA commands above | Locked sync, Ruff format and lint, mypy (83 source files), web, worker, backup and cleanup checks, migration drift, migrate and migrate check, HTTPS deploy check all passed. Locked pip-audit reported no known vulnerabilities. | Use native Docker on Windows. No hosted checks started. |
| 2026-12-12 | Container | Docker build and pinned Trivy 0.77.0 scan of image `sha256:79e8f701c8cfd28eb2b392b225817c14721b1974fb216837ce709ca343fb4ecc` passed, zero vulnerabilities. Gitleaks 8.24.3 directory scan covered 2,327,229 bytes including untracked files, no leaks. | Repeat against final changes. |
| 2026-12-12 | Regression rerun | `python -u -m pytest --tb=short -q` passed all 664 cases collected at start in 681.73s, including Chromium. Added four targeted cases during this run. Fresh collection found 668 total, 637 original IDs retained, ten browser cases across nine files. | Targeted follow-up, independent review and scoped re-review. |
| 2026-12-12 | Supplemental regression | A successful legacy fixture initially omitted both confirmed stages and was rejected by the database. Fixed the fixture. On isolated PG17, `pytest -q tests/test_activity_shared_migration.py tests/test_validation_scenarios.py tests/test_backup_views.py tests/test_activity_execution_worker.py tests/test_activity_notice_models.py tests/browser` passed 59 in 251.93s including all four additional cases and all Chromium cases. Ruff passed 153 files and mypy passed 83 source files. Directory Gitleaks passed 2,336,901 bytes. | Independent review after local checkpoint. |
| 2026-12-12 | Checkpoint and independent Superpowers review | Local commit `2ce55e6` on the approved branch. Pinned Gitleaks scanned the commit range from `c45c9be`, no leaks. Reviewer requested fixes to simultaneous edit snapshots, in-flight saves, cleanup after readback failure, notification failure, conversion beyond 24 months and stale export claims. | One scoped implementation pass. |
| 2026-12-12 | Reproductions | `pytest -q tests/test_phase4_review.py` on isolated PG17 failed all seven new cases in 8.78s before fixes. Default web and worker image checks passed. Image rejected E003 and both invalid notice configurations as expected. | Verify fixes and re-review. |
| 2026-12-12 | Regression isolation | An overlapping 668-case run finished with 624 passed, 39 failures and five setup errors in 513.04s. The schema migration test loaded the new 0007 migration after process startup. The earlier model then inserted NULL for the new cleanup flag. | Discarded that disposable DB and started a fresh run after schema changes stopped. |
| 2026-12-12 | Focused fixes | Seven red cases plus related backup, migration, execution, role and scenario tests passed 70 in 106.67s. Migration 0007 applied. Updated cleanup grants passed the TLS rehearsal. The rebuilt image passed Trivy with zero vulnerabilities. | Scoped independent review confirmed the six fixes and raised a potential owner foreign-key deadlock. |
| 2026-12-12 | Owner lock regression | A new two-connection test reproduced PostgreSQL DeadlockDetected in 4.93s. Narrowed the owner lock to FOR NO KEY UPDATE while preserving full locks on existing links and schedules. All 81 tests across review, migration, schedule services, schedule views and batch files passed in 69.09s. The independent reviewer approved the residual change. | No open independent review findings. |
| 2026-12-12 | Final checks | Fresh collection includes all 637 original test IDs and 41 additional cases, including ten Chromium cases across nine files in total. Ruff format and lint passed (155 files formatted), mypy passed (84 source files). No migration drift. No deployment warnings. All four runtime role checks passed. | Finish full and supplementary runs and the local fix commit. |
| 2026-12-12 | Final Linux and supplementary checks | `docker build`, [local smoke](../../infra/validation/local_smoke.py) and pinned Trivy 0.77.0 passed on `sha256:2febce96de7b809b251d863c6e89f6865702ac9ec4aeebedbd85e65ea8e41e9a`, zero vulnerabilities. Web probes took 11.88s and peaked at 69,206,016 bytes. `pytest -q tests/test_backup_export.py tests/test_phase4_review.py tests/browser` passed 22 in 206.64s, including the final owner lock, oversized input, strict manifest allowlist and all ten Chromium cases. | Windows-native equivalents used in place of executing the Linux CI scripts end to end. |
| 2026-12-12 | Local acceptance | Freshly migrated PG17.12 passed all 675 cases collected at the start of `python -u -m pytest --tb=short -q` in 618.00s. Final collection added three cases after that run started. All three passed in the 22-case supplement. The final owner-lock change was also covered by the 81-case focused pass. Together the runs cover all 678 collected IDs, with no original test missing. | Owner approved a separate local fix commit. No push, hosted CI, provisioning, recovery decision or Phase 6. |

**Evidence limits** — Counts above overlap. No single 678-case run was performed. The simulated 502 represents a lost response after commit. The local observer and synthetic clock do not measure actual cloud sleep, wake or billing. Peak memory was sampled for web only. The image and worker commands were exercised separately on Windows. Directory and Git range scans cover this local scope. The [cloud decision matrix](../../infra/validation/runbook.md) remains open.
