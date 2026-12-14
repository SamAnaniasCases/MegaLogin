# Idle scheduling and zero-charge hosting implementation plan

> **Superseded for execution, 12 December 2026.** Use the [local prerequisite plan](2026-12-12-phase-4-local-readiness.md) for owner review. The tasks below preserve the earlier research and failure scenarios. Do not run them. Any Railway experiment requires a separate approved provider-specific plan. Decisions about recovery, key custody and external delivery do not block local simulations.

> **For agentic workers** Approval draft only. After explicit implementation approval use `superpowers:executing-plans` or `superpowers:subagent-driven-development` as chosen by the owner. Stop at each independent approval checkpoint. No automatic Git publication or cloud actions.

- **Roadmap phase** [4. Feasibility validation](../ROADMAP.md#phase-timeline)
- **Status** Deferred
- **Created** 2026-12-12
- **Last updated** 2026-12-12
- **Completed** Open

**Goal** Determine whether a scheduled simulated cycle survives an idle dashboard and sleeping database, and whether the complete service can run with no charge exposure.

**Revision, 12 December 2026.** The [shared calendar](../FEATURES.md#f-06--monthly-schedule), [one-at-a-time background processing](../FEATURES.md#f-04--scheduled-mega-sign-in-and-sign-out) and [three backup triggers](../FEATURES.md#megalogin-backups) replace the original hourly polling and daily backup proposal. These are requested changes to the simulated baseline. This draft grants no implementation approval.

**Owner decision, 12 December 2026.** [Railway Free](../hosting-sandbox-research.md) approved for hosting only. Independent recovery remains an open problem. Keep the scheduler, database region, storage destination, key custody and external alert path undecided. The Google-specific tasks, dependencies, limits and commands below are historical proposals. Do not execute them. Adapt the plan for Railway before implementation.

**Architecture** Retain Django and PostgreSQL as the authority for monthly work. Start with provider-independent, local simulated tests. Evaluate a dashboard, dispatcher and private worker within Railway Free’s three-service limit. Prove independent completion monitoring and recovery before closing validation.

**Tech stack** Python 3.13, Django 5.2, Psycopg 3, PyNaCl, PostgreSQL 17, uv, pytest, Playwright Chromium and Alpine. Proposed additions are Gunicorn, WhiteNoise and the Cloud Storage client. Evaluate dependency licenses, size and locked builds before use.

**Spec and evidence** [PILLAR](../PILLAR.md), [F-01–F-07](../FEATURES.md), [TECH §§2, 4–9 and 11–17](../TECH.md), [V-02 research and costs](../VALIDATION.md#v-02--zero-subscription-hosting), [V-01](../VALIDATION.md#v-01--scheduling-while-idle), [F-04](2026-12-07-scheduled-mega-runs.md), [F-05](2026-12-10-manual-mega-test.md) and [F-07](2026-12-12-status-activity-notices.md).

## Scope and constraints

- Strict zero-charge exposure, no paid account. Never upgrade, buy a domain, start a paid trial, add a billing fallback or rely on a budget as enforcement. Do not spend the one-time trial before local readiness and the owner's explicit decision that the evidence is worthwhile.
- One private owner, synthetic `.invalid` links only. No P-02, production credentials, MEGA traffic, real sessions, production data or external notices in this experiment. Explicitly set `MEGA_MODE=simulated`, `NOTICE_MODE=simulated`, `MEGA_LIVE_ENABLED=false` and `MEGA_SCHEDULING_ENABLED=false`. Check all four in every application role before work. No live adapter or delivery switch.
- Separately approved tests of monitoring and actual channel receipt are outside the isolated run. Hold evidence open when omitted. Keep the manual sign-in reminder and independent copies of irreplaceable files. The [7 December waiver](../VALIDATION.md#v-03--mega-permission-and-inactivity-credit) accepts Terms/ban and unverified inactivity-credit risk for personal use. No proof of permission, qualifying activity or retention.
- Baseline `c45c9be` equals PR #9 head by tree. Preserve every one of 637 test IDs, all assertions and nine cases across eight Chromium suites. Use only disposable PG17 for development. Keep destructive operations and cloud credentials out of routine automated tests. Test migrations on disposable PG17. Run cloud checks manually under the authorized project only.

## Dependencies and blockers

The owner chose strict zero-charge exposure and Railway Free on 12 December. Other entries below are recommendations for review. The draft can be reviewed now. Finalize local design before coding, then resolve only the approvals relevant to each subsequent step.

| # | Decision and proposed choice | Alternative and consequence | Decision point |
| --- | --- | --- | --- |
| 1 | **Chosen** strict zero, no paid account. Only a verified non-billable trial could qualify for the Oregon experiment. | Target $0 accepts residual charges. An explicit paid allowance needs an amount, period and enforceable scope. Google cannot guarantee even a small aggregate ceiling. Both excluded. | Settled. No waiver by implication. |
| 2 | **Approved** Railway Free for hosting. Local readiness first. | Continuing Google hosting fails the billing boundary. Revisit alternatives with the owner if Railway fails validation. | No provisioning approval. Verify continued Free eligibility and hard stops before a trial. |
| 3 | Railway assigns the hosting region. Singapore is proposed for Neon PostgreSQL and scheduled Functions. | A different scheduler may allow other database regions. Measure cross-provider latency and review data transit. | Confirm provider, region and privacy choices before setup. |
| 4 | One batch on the 23rd at 1:00 AM. Assume `Asia/Manila` pending confirmation. One scheduled account at a time across all workers. Keep manual work on demand. Start with one task, parallelism 1, 1 vCPU, 512 MiB, zero automatic retries. Web min 0, max 1, concurrency 2, 30 s timeout. | A single trigger can be missed. Plan independent monitoring and bounded recovery for interrupted work, notices and failed exports. | Confirm the time zone, migration and recovery procedure before coding. Measure sequential duration before accepting a 120 s trial timeout. |
| 5 | Neon Free PG17, target 0.25 CU. Encrypt each automatic, manual and monthly backup. Rehearse isolated restore. | Keep the [three newest verified copies in each category](../FEATURES.md#megalogin-backups). Apply 60-day expiry only to automatic and manual backups. | Verify lifecycle support. Recovery deferred. Resolve acceptable data loss, recovery time and independent access before implementing recovery. Local backup requests and retention tests can proceed separately. |
| 6 | Role-specific DB grants and identities, pinned single-region secrets. Web encrypts only, worker decrypts, recovery key offline. | Shared runtime permissions increase exposure. Per-role bundles complicate rotation. Keep keys separate even if that exceeds allowances. | Approve grants and custody design before coding. Actual key custodian and rotation window before setup. |
| 7 | Local capture first. Prefer managed, independent worker and backup checks with email to an existing inbox. Prefer existing verified free sender for future notices. | Private webhook avoids domain cost but has token URL, privacy and attention risks. Healthchecks email pings need a sender. No compatible channel means receipt and cost evidence stay open. | Select free channel and address or destination privately before separately approving outbound tests. |
| 8 | Seven-day trial around one real monthly occurrence, plus isolated fault rehearsals. Teardown immediately, review +24 h, +72 h and first closed period. | This tests one scheduled event. It cannot demonstrate repeated monthly reliability. | Approve thresholds before trial, dates and rollback operator at execution. |
| 9 | Local readiness milestone required, Tasks 1–4. | Direct deployment lacks a server, remote DB settings, grants, monitoring and recovery tools. | Approve local work separately. |
| 10 | Leave this draft uncommitted on main. Later use `codex/phase4-readiness` from reverified main, docs-first scoped commit, native execution with independent review. | Subagent-driven work adds per-task review at higher coordination cost. Separate docs branch isolates review but adds another handoff. | Choose execution method and branch before coding. Commit, push, PR and merge each need explicit authorization. |

**Hard stops.** No non-billable trial or unwillingness to accept verification holds means local-only. No suitable continuing host means V-02 blocked even after a successful trial. Do not silently switch providers. No approval of external tests means simulated and local alarm evidence only. [TECH §5](../TECH.md#5-security-and-privacy) precludes secret URLs. Use a compatible channel or seek explicit approval of a revised design. Never log ping destinations.

### Prerequisite before the cloud trial

Prepare a separate local change plan for the shared calendar, sequential batch and backup requests before modifying the shipped features. Review `src/megalogin/activity/models.py`, `calendar.py`, `services.py`, `worker_service.py`, `forms.py`, `views.py` and `urls.py` in that package, plus `src/megalogin/mega/services.py` and owner templates. Test migration from differing schedules, short months, edits after the shared date and preservation of previous attempts. In `tests/test_activity_calendar.py` and `tests/test_activity_execution_worker.py`, verify no early work at 00:59:59 and a due batch at 01:00 on the 23rd. The existing 09:00 baseline must change with the scheduler. Verify the same instant in UTC and the selected zone. Keep the 637 baseline tests and eight browser suites. Surface any conflicting legacy assertions for explicit review before changing them.

## Files and responsibilities

All paths below are proposed for later work. Existing worker commands and feature tests are regression anchors.

| Path | Change | Responsibility |
| --- | --- | --- |
| `pyproject.toml`, `uv.lock`, `Dockerfile`, `scripts/ci/image.sh` | Modify | Locked runtime, static assets, web and job smoke tests without changing default CLI checks. |
| `src/megalogin/config/staging.py`, `src/megalogin/config/staging_worker.py`, `src/megalogin/config/health.py`, `src/megalogin/config/staging_urls.py` | Create | Isolated web/worker settings, TLS, role gates, authorized probe routes and logging. |
| `infra/validation/grants.sql`, `infra/validation/resources.yaml`, `infra/validation/runbook.md` | Create | Reviewed PostgreSQL grants, non-secret resource inventory and explicit setup, observation, rollback and removal checklist. No auto-apply. |
| `src/megalogin/mega/services.py` | Modify if grants require | Avoid loading stored ciphertext on web replacement. |
| `src/megalogin/activity/management/commands/run_validation_tick.py`, `src/megalogin/activity/monitoring.py` | Create | Compose existing services, report bounded counts and capture completion locally. |
| `src/megalogin/activity/management/commands/prepare_validation.py`, `src/megalogin/activity/validation_scenarios.py` | Create | Staging-only synthetic fixtures, fault cases and sanitized assertions. |
| `src/megalogin/activity/backup.py`, `src/megalogin/activity/management/commands/export_history.py`, `src/megalogin/activity/management/commands/restore_history.py` | Create | Allowlisted export, encrypted object, offline isolated restore. |
| `tests/test_validation_runtime.py`, `tests/test_validation_roles.py`, `tests/test_validation_tick.py`, `tests/test_validation_recovery.py`, `tests/test_validation_inventory.py` | Create | Failure-first tests for Tasks 1–4. |
| `docs/plans/2026-12-12-idle-scheduling-zero-charge.md`, `docs/VALIDATION.md`, `docs/ROADMAP.md` | Update on evidence | Task results, gate evidence and phase decisions respectively. |

## Review focus

- A cold database or permission failure must prevent a healthy heartbeat, even if Scheduler succeeded.
- Concurrent tasks, including a late worker after a crash, must never repeat an uncertain authentication or notice.
- A late trigger on the shared day and an expired local calendar day have different outcomes.
- A restored backup must never restore authorization, deleted links or pending sends.
- A healthy invoice after credits, paused schedules or hidden retained objects can conceal costs.

## Tasks

For each local task first run the focused test on the missing behavior, record the expected failure, then rerun after the change. Keep private evidence outside Git. Record date, revision, redacted references, actual results and deviations below. A failed or skipped requirement stays unchecked.

### Task 1 · Private runtime and database permissions

**Files** Runtime, grants and service paths above, `tests/test_validation_runtime.py`, `tests/test_validation_roles.py`. Inspect `src/megalogin/config/settings.py`, `src/megalogin/config/worker.py`, `src/megalogin/config/ci_deploy.py` and `src/megalogin/mega/checks.py`.

**Interfaces** `megalogin.config.staging` and `megalogin.config.staging_worker` select settings independent of local defaults. The [web container](https://docs.cloud.google.com/run/docs/container-contract) serves `megalogin.config.wsgi:application` on `0.0.0.0:$PORT`. Jobs exit on completion.

- [ ] Save sorted baseline IDs from `uv run --locked pytest --collect-only -q` and run `uv run --locked pytest -q` at the approved clean baseline. Verify 637 including all browser cases. Use the same PG17 and browser setup as `scripts/ci/qa.sh`.
- [ ] Run `uv run --locked pytest -q tests/test_validation_runtime.py tests/test_validation_roles.py`. Require tests for invalid modes, bad host, failed CA/hostname verification, missing key or grant, forbidden role crossover and zero secret-canary output.
- [ ] Add startup checks before WSGI serves requests, explicit allowed host and origin, trusted HTTPS proxy handling, secure cookies, CSRF, static collection/serving, no debug, body or query logging. Replace default application logs containing owner, link and execution IDs with an allowlist of event type, aggregate counters, duration and severity in staging. Use direct PostgreSQL, system roots and `verify-full`, 10 s connect timeout, short connections and no database keepalive probes. Keep [IAM authentication](https://docs.cloud.google.com/run/docs/securing/managing-access) plus Django owner checks. Expose only private `/health/live` without DB and `/health/ready` with a bounded read. No periodic HTTP probes.
- [ ] Separate migration owner, limited runtime web and worker logins, and read-only backup views. Grant only observed table, column and sequence rights. Check web insert, replace and unlink with ciphertext reads denied. Current `update_or_create` can materialize the row. If necessary use a scoped write-only update/create under the existing link lock. Deny runtime DDL, worker session/password reads, backup credential reads, and web access to the private key. Test with real limited PG roles.
- [ ] Re-run focused tests and isolated `uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.staging` and worker `check --settings=megalogin.config.staging_worker` with generated local material. Verify static rendering, owner access and unauthorized denial. Keep existing E003/E004/E005 and activity E001 negative checks.

**Evidence** Pending. Record bootstrap, deny matrix, TLS failures and container readback.

### Task 2 · Deterministic tick, independent completion evidence and faults

**Files** Tick, monitoring and fixture paths above, `tests/test_validation_tick.py`. Reuse `src/megalogin/activity/worker_service.py`, `src/megalogin/activity/notice_delivery.py`, `src/megalogin/mega/worker_service.py` and `src/megalogin/mega/provider.py`.

**Interfaces** `manage.py run_validation_tick` has no clock or scenario override. `prepare_validation` accepts only fixed synthetic cases in an explicitly disposable environment. Use distinct fixtures for wall-clock and accelerated checks. No public trigger.

- [ ] Run `uv run --locked pytest -q tests/test_validation_tick.py`. Cover failed connect, stale claims, duplicate triggers, partial results, interruption before commit, monitor outage and untouched second link. Require a failing exit and no healthy signal on infrastructure failure.
- [ ] Prove peak scheduled account concurrency is one even with duplicate starts. A failed or paused account must not block the next. Persist each result and reconcile interrupted batches before requesting one final export. Test independent deadlines for notices, stale work and failed dispatch without waiting a month.
- [ ] Invoke `process_scheduled_mega_runs` then `deliver_due_notices` once, equivalent to `run_scheduled_mega_runs`. Do not also run the CLI capture pass. Keep a 900 s stale threshold. Emit counts and duration only. Distinguish a committed adverse business outcome from a failed transaction. Record completion only after committed reconciliation and capture pass. Count unresolved items and flag capture errors separately. Never replay a sign-in to recover telemetry.
- [ ] Create a separate local observer of expected slots with proposed grace periods of 15 min for the shared monthly batch and 60 min for each requested backup. Test missing, late, duplicate, failed and recovered signals with a fixed clock and no network. Only the scheduled job can satisfy the scheduled check. Operator jobs and duplicate fault probes must not mask an outage.
- [ ] Make controlled synthetic seeds and fault hooks unavailable to the normal web process and scheduled identity. Instrument adapter call counts without credentials, link names or session handles. Re-run focused tests plus `uv run --locked pytest -q tests/test_activity_execution_worker.py tests/test_activity_manual_test_worker.py tests/test_activity_notice_delivery.py tests/test_activity_notice_commands.py`.

**Evidence** Pending. Local observer output alone cannot establish independent cloud detection.

### Task 3 · Encrypted backup and safe recovery

**Files** Backup paths, `infra/validation/grants.sql`, `tests/test_validation_recovery.py`.

**Interfaces** `export_history` writes a versioned, bounded logical snapshot with a unique key per committed change, manual request or monthly batch. Multiple backups on the same UTC day must coexist. `restore_history` accepts a verified object into an empty isolated PG17 target only. Neither needs the worker decryption key. Use staging web settings with public material and separate DB login for the export process. No web server runs in this job.

- [ ] Run `uv run --locked pytest -q tests/test_validation_recovery.py`. Seed an unlink after backup, an ambiguous in-flight run, stale verification and notice state. Require wrong key, modified manifest, duplicate restore, stale target, oversized data and non-disposable target to fail safely.
- [ ] Verify a committed edit, unlink, manual test result and owner-only **Back up now** each produce a distinct request. Verify rollback and backup status writes produce none. Test a concurrent edit during the batch, a failed last account, zero eligible accounts, duplicate completion and a crash before export. Expect one monthly request after finalization, separate change and manual requests, and backup-only recovery.
- [ ] With a synthetic clock, create four verified snapshots per category. Check that rotation removes only the oldest in that category. A failed fourth upload must never evict a good copy. Test just before and at 60 days with no intervening activity. Expire automatic and manual snapshots independently, keeping monthly copies until replaced. Test the gap from July 23 through September 23 and a failed October replacement. Verify provider cleanup and count temporary storage during rotation.
- [ ] Use consistent read-only views of synthetic link references, schedule preferences, completed stage outcomes and independent confirmed timestamps. Preserve minimal history and pending incident facts for reconciliation only. Exclude credential rows including ciphertext, owner hashes, website sessions, keys, tokens, request bodies, raw identities, challenge material and active permissions. No full database dump. Scan decrypted test contents against a field allowlist and canaries.
- [ ] Encrypt locally with the dedicated recovery public key before upload. Keep private recovery material offline, separate from worker and storage. Use immutable object creation, a trusted separately recorded digest and manifest with schema, UTC, counts and digest. Verify provenance as well as integrity. Confirm upload metadata before recording the backup completion signal. No list, overwrite, delete or restore rights for the writer. Test local storage doubles without external calls.
- [ ] Restore offline to fresh migrated PG17 with timers, sends and live paths disabled. Bootstrap a new synthetic owner privately and explicitly reconcile retained links against current removals. Exclude unapproved links and preserve incident facts without runnable queues. Restore disabled, pending verification and without credentials. Require fresh eligibility, credentials, verification and explicit enablement for future use. Compare counts, independent dates and history, and prove zero runnable work. Re-run the focused tests.

**Evidence** Pending. Record recovery time and data gap against the last valid export.

### Task 4 · Auditable inventory and readiness gate

**Files** `infra/validation/resources.yaml`, `infra/validation/runbook.md`, `tests/test_validation_inventory.py`, `scripts/ci/image.sh`, `scripts/ci/qa.sh`, `scripts/ci/secrets.sh`, `.github/workflows/pr-ci.yml`.

**Interfaces** Non-secret inventory maps each name to region, service identity, command, maximums, trigger, expected meter, deletion method and independent absence check. No credentials or provider state files in Git.

- [ ] Run `uv run --locked pytest -q tests/test_validation_inventory.py`. Reject missing controls, public web access, mutable tags, cross-role secret access, nonzero retries, unbounded tasks, trial upgrade, external sinks or any resource without a teardown check.
- [ ] Specify one private web service, monthly batch job, event-driven export job, on-demand verification and manual jobs, operator-only scenario job, one monthly Scheduler definition for the trial, one repository, private bucket, single-region pinned secrets, Neon Free project and attributable logs. Use one digest. Use a trusted ephemeral operator environment for `migrate --noinput` and interactive `bootstrap_owner`. Do not put bootstrap input in job arguments. Use disposable placeholders and ephemeral non-web Django signing keys.
- [ ] Restrict Scheduler OAuth clients to [invoking their named jobs](https://docs.cloud.google.com/run/docs/execute/jobs-on-schedule) without overrides. Distinguish deployer, migrator, web, worker, backup, operator and recovery grants. No project-wide secret accessor, downloaded service-account keys or shared DB admin role. Worker alone receives the credential private key. Use separate synthetic keys. Keep the verification and manual commands operator-only. The scheduled CLI does not drain either queue. Handle `prune_activity_history` as bounded operator maintenance during the trial. Rehearse rotation and retiring prior versions after re-encryption or safe synthetic re-seeding.
- [ ] Re-run the inventory tests. Run `bash scripts/ci/qa.sh`, `bash scripts/ci/secrets.sh`, `bash scripts/ci/image.sh` and the locked dependency audit from the workflow in the supported isolated environment. Require clean Ruff, mypy, Django deploy and mode checks, migrations, pip-audit, Gitleaks and Alpine/Trivy. Compare baseline node IDs as a subset, no skips or weakened tests. Run `uv run --locked pytest -q tests/browser` and verify all nine original cases in eight files.
- [ ] Verify local owner journey, exact job commands, simulated-only network policy, restricted roles, rollback to the previous compatible image and cleanup against disposable doubles. Stop for independent review. Obtain separate authorization for any branch, commits and hosted actions.

**Evidence** Pending. Record test counts, review, image digest and measured compressed size. No local result passes either gate.

### Task 5 · Non-billable preflight and conditional setup

**Files** `infra/validation/resources.yaml`, `infra/validation/runbook.md`, `docs/VALIDATION.md`.

**Interfaces** Owner decisions and read-only account evidence → dated go/no-go record. No cloud actions until separately authorized.

- [ ] **Checkpoint A** Review the local milestone. Decide whether a non-repeatable trial is worthwhile given the permanent-host blocker. Before signup obtain explicit approval of the payment verification method, possible hold, identity checks and provider communications. If not eligible, decline any paid alternative and stop. Do not create a second trial.
- [ ] **Checkpoint B** After separately authorized account verification, document non-billable status, no fees, no linked paid fallback, at least 14 trial days and $10 trial credit remaining, project isolation, MFA, service availability, storage location, shared allowances, expiry and teardown owner. The headroom figures are proposed operational margins only. Check free-only Neon, monitoring and any sender separately. Reject unknown billing behavior. Obtain explicit provisioning and deployment approval with exact dates, inventory, automatic expiry and removal authority before creating resources.
- [ ] Record baseline service inventories, project region and usage meters, current credit balance, no other workloads and free quota consumption. Disable optional scanning and paid extras. Use a private Standard bucket with explicit end-of-trial cleanup, no retention lock, versioning or soft delete for synthetic objects. Verify policy at creation. Use platform logging controls to exclude unnecessary URLs, headers and identifying fields. If provider defaults break privacy or the boundary, stop and tear down.
- [ ] Set up the isolated project in stages with timers paused. Apply limited grants, run migrations and bootstrap. Verify `SHOW server_version`, TLS, role denials, web IAM denial, private owner access, static assets and both simulated gates on the deployed digest. Use the [private service test path](https://docs.cloud.google.com/run/docs/authenticating/developers) and verify authenticated HTTPS, CSRF and cookies end to end before recording success. Do not relax host, cookie or origin controls for a local proxy. Check resource configuration against Task 4 and inspect redacted logs. No periodic web requests. Seed before starting the observation clock.
- [ ] Set an absolute UTC stop time in the runbook and enforce a finite validation window in the tick/export entry points. A self-stopped task can still incur execution units. Assign a manual stop operator and independent reminder. Scheduler must be deleted. Budget for one monthly trigger, up to 25 controlled test starts and up to 20 exports. Count any extra wake-ups separately and reprice before approval. The first unexpected duplicate requires reconciliation against the start count. Stop for a repeat outside the approved test, any missing mode guard, unexplained meter, exhausted headroom, fee prompt or unexpected network call. Log only the fact of a stop.

**Evidence** Pending. No signup, trial entitlement, account access or approval assumed.

### Task 6 · Seven-day synthetic observation and failure matrix

**Files** `infra/validation/runbook.md`, `docs/VALIDATION.md`, this plan. Use the Task 2 worker and existing command entry points with staging worker settings.

**Interfaces** Match UTC expected slots to redacted Scheduler events, Run starts and exits, DB commits, notice counts, completion events and measured latency. Keep the expected list outside the worker. Choose a seven-day window containing the real scheduled date. Use separate synthetic fixtures for accelerated tests.

- [ ] **Days 1–2** Set the monthly trigger for the 23rd at 01:00 in the confirmed zone. With `Asia/Manila`, expect 17:00 UTC on the 22nd. Check the provider’s next occurrence and application due time before the idle window. Align the window so the real occurrence falls on day 2. Leave the web service unvisited for at least 30 minutes and DB query-free beyond five minutes before the due tick. Turn the owner computer off through the monthly trigger, sequential processing and final backup. Confirm using owner attestation, no request traffic, zero web instances and Neon idle→active history collected afterward. Do not wake either service to observe it. If the real monthly event lacks evidence, leave the gate open. A forced run cannot replace it.
- [ ] **Pass timing** For every ordinary slot require a scheduled start and durable completion within 15 minutes of scheduled UTC, task within 120 s. Record cold start, DB connection latency, completion lag, billable duration, peak memory and failures. Require one due success with confirmed stages, one next monthly date and both confirmed timestamps. Verify that the monthly backup starts only after all outcomes are committed. Confirm the stored record from another job instance and a fresh web revision. Check anonymous denial and owner history after idle.
- [ ] **Days 3–5** Run the matrix on isolated synthetic fixtures. Rehearse a withheld trigger and failed worker separately from the real monthly occurrence. Account for each planned fault and require zero unexplained gaps. Never count a forced failure as a healthy completion.
- [ ] **Days 6–7** Verify recovery with a separate controlled invocation and the restore check below. Label any forced invocation separately from the scheduled evidence. Capture Neon activity and monitor history at least daily, using control-plane evidence after each idle window. Do not prolong the trial by default. Report planned versus actual counts and every exception.

| Case | Injection and verification | Required result |
| --- | --- | --- |
| Duplicate and concurrent starts | Two overlapping operator jobs on a separate due fixture with a controlled barrier, followed by a repeat. Compare adapter counters and committed rows by link and local period. | Exactly one simulated cycle, one scheduled row, one advancement. Same-link manual/verification overlap blocked. Another eligible link proceeds. |
| Missed tick vs missed day | Withhold a synthetic trigger in the observer rehearsal. Separately seed a previously due local day and a same-day eligible fixture. Use aware `--now` only on an isolated operator case. | A skipped tick alone creates no fabricated miss. Expired day produces one Missed with both stages not attempted, no sign-in, unchanged confirmed dates, one notice and next monthly date. Eligible same-day work can run once. |
| Partial and manual | Establish earlier scheduled success. Queue a manual success through `run_manual_mega_tests` and later simulate `signout_unconfirmed` via `run_scheduled_mega_runs --scenario signout_unconfirmed` scoped to the fixture. | Manual entry preserves schedule and scheduled success. Partial advances `MegaLink.last_confirmed_signin_at` only, preserves `Schedule.last_successful_scheduled_run_at`, pauses automation and shows uncertainty and one captured notice. |
| Lost worker | Fail one isolated rehearsal execution before commit using a pre-reviewed reversible staging fault. Separately interrupt a synthetic claim after intent and before finalization. Restore configuration before testing recovery. | No healthy signal on failure. A new worker reconciles a stale running claim after 900 s without replay. Uncertain evidence stays unconfirmed. A late result cannot overwrite it. |
| Notice contention and retries | Seed pending via service without CLI auto-capture. Race two `deliver_owner_notices` processes. Exercise `--scenario rejected` before and at +5 min and +30 min from the preceding attempt. Test `uncertain`, crash after claim and stale-token finalization separately. | One row per execution/channel, no early retry, ≤3 attempts, no retry after capture, uncertainty or exhaustion. Stale claim at 15 min becomes unconfirmed. No new authentication. Verify truthful dashboard wording. |
| Final account and backup handoff | Use three synthetic links. Observe one at a time, with the last reporting an uncertain sign-out. Interrupt once before batch finalization and separately after finalization but before export dispatch. Resume from durable records. | No early monthly export. Reconciliation finalizes the batch once, preserving Partial and earlier successes. Exactly one monthly backup contains all three results. Redelivery never starts another account attempt. Flag a missing completion independently. |
| Changes and manual backup | Save an owner edit during the batch, request **Back up now** twice as separate actions, then retry one request with the same ID. | The edit and both distinct manual requests each produce a backup. Retrying the same request produces no extra copy. All three remain distinct from the monthly backup. |
| Backup loss and restore | Use separate fault fixture to reject one upload, observe no completion. Verify encrypted copies from all three triggers survive fresh instances. Check a second same-day export and retention with aged synthetic objects locally. Retrieve latest valid copy privately, restore in empty offline PG17. | No false success. Record checksum, manifest, counts, timestamps, no excluded fields or active work, deletion reconciliation, measured data gap and recovery time within the agreed targets. No reliance on same-project history. |

**Evidence** Pending. For each row record expected and actual UTC, aliases, image revision, counters before/after, committed result, latency, pass/fail and exceptions. Never retain raw logs, private screenshots, secrets, personal addresses, claim tokens or session material.

### Task 7 · Independent alarm and receipt checkpoints

**Files** `infra/validation/runbook.md`, `docs/VALIDATION.md`. Any real sender integration needs a separate reviewed design and plan.

- [ ] During isolation compare synthetic completion records against expected slots with the Task 2 observer. Label results simulated. Missing Scheduler dispatch, accepted invocation with broken worker, unavailable DB and failed export must all be distinguishable. No real ping, alert, email or webhook.
- [ ] **Checkpoint C** Only with separate advance approval of provider, fee enforcement, data, destination, number of signals and timing, rehearse independent monitoring outside the isolated run. If it needs cloud resources, obtain its own Task 5 approval and repeat Task 8. Monitor the scheduled monthly batch and its final backup independently. Track manual and change-triggered requests by their own deadlines, with no dashboard probes. Establish healthy signals first. Withhold one trigger, fail one worker and suppress one backup success separately. Successful dispatch must never mask a missing completion.
- [ ] Proposed deadlines in the shared zone are 01:15 for a missing batch completion and 02:00 for a missing monthly backup, both on the 23rd. For event-driven exports measure 60 minutes from the request. Require witnessed owner email receipt within a further 10 minutes and a recovery signal after resolution. Test a missed first invocation when there is no start signal. Verify that the monitor can detect a missing monthly backup even if no export request was ever committed. Record redacted occurrence, detection, receipt and recovery UTC times, and test a broken monitoring path. Record false alarms or failures. Retain a manual fallback. On alert, check the last persisted result and independent backup status. Repair the failed component, reconcile uncertain work and retry only the failed export if needed. Never replay an attempted or expired sign-in.
- [ ] **Checkpoint D** Separately approve one synthetic application attention delivery through the chosen channel to the owner, outside this simulation, without live MEGA. Verify minimal content, visible receipt within 10 min of submission, suppression of duplicates, safe failure behavior and actual cost. Record acceptance and owner acknowledgment independently. Monitoring mail alone cannot prove F-07 delivery. If deferred, V-01 stays open under the existing receipt criterion.

**Evidence** Pending. Never wait for these approvals with resources running. Proceed to cleanup immediately at the agreed end or on abort.

### Task 8 · Rollback, removal and cost reconciliation

**Files** `infra/validation/resources.yaml`, `infra/validation/runbook.md`, `docs/VALIDATION.md`, `docs/ROADMAP.md`, this plan.

- [ ] At baseline, daily, on failures and before teardown, capture aggregate jobs, retries, CPU/RAM time, web requests, scheduler definition-days, CU-h, storage, network flows, registry byte-hours, scans, secret version-hours/reads, logs, monitoring, export operations and delivery counts. Separate gross SKU usage, allowances consumed, trial credits, other discounts and payable totals. Stop at any unexpected cost or before 70% of the monthly Neon compute, transfer or storage limit is consumed. Keep registry ≤0.4 GiB, active secret versions ≤6, accesses ≤7,000, exports ≤20 MB each and trial credit draw ≤$1. These proposed stop thresholds are detection rules, never guarantees. Reconcile actuals against [the model](../VALIDATION.md#workload-and-exposure-model).
- [ ] On abort pause the monthly trigger and backup dispatch, revoke invocation, stop new web writes, account for running executions and reconcile stale claims without replay. Preserve sanitized evidence. Roll back compatible service and job digests together only within authorization. Otherwise tear down. Never use a destructive migration rollback or revive a restored schedule.
- [ ] Delete the monthly schedule and any temporary recovery triggers including paused definitions, drain/cancel executions and remove all jobs, service revisions and services. Delete registry manifests, tags, untagged layers and repository. Remove all bucket versions, retained objects and bucket. Verify soft-deleted inventory and any lifecycle lag until empty. Destroy secret versions including disabled ones and remove secrets. Remove temporary identities, IAM bindings, integrations, checks, policies, sinks and custom log buckets. Revoke test DB access, delete Neon branches, endpoints, project and restore copies. Remove temporary recovery material after evidence review.
- [ ] Compare inventories in every used region against baseline using provider lists and object counts. Record zero residual chargeable resources before unlinking and shutting down only the isolated trial project. Confirm no unrelated account changes, scheduled traffic or linked paid services. Track mandatory provider retention, pending deletion, unresolved fees and failed removals as open items until verified. Never delete a shared project or billing account.
- [ ] Recheck usage and outstanding liabilities at +24 h, +72 h and first closed statement or equivalent usage period without keeping resources alive. Reports can lag longer. Capture evidence before access expires. If reports are unavailable mark unknown. Recalculate month/year for the measured footprint, failures and future channel without credits. Recheck terms before any later deployment.

**Evidence** Pending. Attach only redacted inventory deltas, usage totals, deletion status, timestamps and next review date.

## Acceptance criteria

- [ ] Tasks 1–4 pass the entire regression and privacy contract. Independent review and owner approval recorded. This completes local readiness only.
- [ ] V-01 has Tasks 5–8 evidence for the intended host including idle, persistence, concurrency, failed jobs, stale work, missed days, independent timestamps, bounded notices, restore, alert detection and witnessed receipts. Do not transfer results between providers.
- [ ] V-02 has Task 8 reconciliation plus provider evidence of sustainable zero exposure for every component at exhaustion and after credits expire. Current Oregon trial cannot meet this alone.
- [ ] Phase 6 requires completed simulated Phase 5, both accepted validation gates, any new MEGA response assessed, recorded waiver still applicable, per-account eligibility and separate owner approval. Resolve any conflict with stricter live-operation wording in TECH and FEATURES before enabling anything. No automatic authorization for live access, credential storage, scheduling or release.

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-12 | Planning only | [PR #9](https://github.com/SamAnaniasCases/MegaLogin/pull/9) and [hosted checks](https://github.com/SamAnaniasCases/MegaLogin/actions/runs/48962621167) verified. Reviewed existing command boundaries and [provider evidence](../VALIDATION.md). | Owner review. No implementation, external communication tests or provisioning approved. Sustainable hosting unresolved. |
| 2026-12-12 | Revised draft | Replaced hourly activity checks and daily exports with shared monthly processing and three backup triggers. | Pending local feature plan, calendar migration choices, recovery timing and retention. No behavior changed. |
| 2026-12-12 | Schedule and backup policy recorded | Shared start on the 23rd at 01:00. Owner chose three verified copies per category with 60-day expiry only for manual and automatic backups. | Confirm time zone, migration and recovery thresholds. Managed email is proposed. Hosting and scheduling providers remain under research. |
| 2026-12-12 | Railway Free approved for hosting. | Recovery remains open. No implementation or provisioning in this session. | Revise for Railway and create the local prerequisite plan before coding. Defer recovery-dependent steps. |
