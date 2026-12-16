# Phase 4C hosted sandbox validation implementation plan

- **Roadmap phase** [Phase 4C · Feasibility validation](../ROADMAP.md#phase-timeline)
- **Status** In progress · local implementation, hosted execution awaits separate approval
- **Created** 2026-12-15
- **Last updated** 2026-12-16
- **Completed** Pending measured acceptance

**First target** By 22 December 2026 Manila time, prioritize a working synthetic website with monthly automation paused. This date is a target, subject to provider eligibility, security checks and separate deployment approval. No December 23 schedule is authorized.

**Phase goal** Determine whether the approved cardless layout can process a real monthly occurrence unattended, safely preserve synthetic outcomes and deliver independent warnings through a complete credit cycle. The owner deferred independent monitoring and email until after website deployment. Defer backup timing optimization and full hosted reliability experiments until then, retaining sealing, queue visibility and existing protections throughout.

**Architecture** A Singapore Neon Scheduled Function reaches the Railway dispatcher and private worker without waking the Django website. The website can request private queued work. A separate Neon Function exports sealed PG17 rows to one Railway bucket. GitHub Actions remains CI-only.

**Tech stack** Existing Python 3.13, Django, Gunicorn, WhiteNoise, Psycopg, PostgreSQL 17, Node 24, TypeScript, Docker, pytest and Chromium.

**Spec and evidence** [Foundation](../PILLAR.md), [F-01–F-07 and backups](../FEATURES.md), [technical blueprint](../TECH.md), [approved design](../superpowers/specs/2026-12-14-hosting-architecture-design.md), [local prerequisites](2026-12-12-phase-4-local-readiness.md), [Phase 4B](2026-12-14-phase-4b-hosted-runtime.md), [V-01–V-03](../VALIDATION.md), [research baseline](../hosting-sandbox-research.md), [compatibility](../phase-4c-provider-review.md) and [resource model](../phase-4c-resource-model.md).

## Scope and constraints

- **Local work only.** Owner approved the Phase 4C branch, four local packages, independent reviews and separate local milestone commits. Push, hosting, external delivery, provider actions, hosted fault tests and Phase 6 remain closed.
- Enforce `MEGA_MODE=simulated`, `NOTICE_MODE=simulated`, `MEGA_LIVE_ENABLED=false` and `MEGA_SCHEDULING_ENABLED=false`. These switches do not stop synthetic work. No live credentials, file access, other owners, P-02, production data or provider identifiers in evidence. Never record credentials, raw URLs with secret paths, headers, session data or account identifiers.
- No payment method, billing activation, subscription, auto-upgrade, overage or paid fallback. No fourth service, polling worker, alternative host, external timer for execution or public worker. Stop the affected path on conflict. Keep unrelated investigation available.
- Preserve one owner and individually eligible links. Start paused. Owner confirms schedule migration. Shared 23rd at 01:00 Asia/Manila, sequential asynchronous outcomes, durable claims and direct advisory locks. Never replay expired or uncertain sign-ins. Manual and verification queues expire only if unstarted at 900 seconds from original submission. GET remains read-only.
- Keep [backup invariants](../FEATURES.md#megalogin-backups), 20,000,000 encoded bytes / 20,000,048 sealed, format 1, stable names, conditional writes, digest, readback, three writes, 5/30-minute backoffs, 15-minute stale leases, tracked delayed deletion and independence from sign-in. Latest three verified per category. Automatic/manual expire at 60 days. Monthly until replaced. No recovery work or restore claim. Keep the 7 December V-03 waiver unverified. Reassess on any reply.

## Dependencies and blockers

**Owner decisions in priority order.** Each decision is independent. A missing decision leaves that action closed.

1. Branch approved and created from verified remote main. Preserve all drafts. No reset, stash, cleanup or force operation.
2. Keep application owner credentials forbidden. Only the [isolated host exception](../phase-4c-provider-review.md#permission-checks-before-real-configuration) is approved locally. Require verified project identity and effective permissions before any Functions rollout.
3. For the website, establish continuing Free eligibility, usable networking, counter visibility and an agreed stop threshold first. After the website, revisit alert thresholds, the 30-minute comparison, optional +8/+50 monthly experiment and monitoring coverage. Decide on the [channel shortlist](../phase-4c-provider-review.md#monitoring-and-owner-notices) separately. An additional trigger, delivery adapter, notice-only retry path or late-PUT mitigation needs its own approved design and tests.
4. Only after paper gates, consider a narrow no-data isolation probe, followed by a separate full sandbox decision. Require explicit authorization for each provider account, OAuth/repository connection, project, credential, provisioned resource, deployment, registration, activation, external delivery, fault injection, exhaustion, removal and any live phase. No automated releases or manual CI runs.
5. Keep each reviewed local package and its tests in a separate commit. Future M6–M10 evidence, pushes, PRs, CI dispatch and merges require separate authorization. No secret artifacts.

## Files and responsibilities

| Path | Change | Responsibility |
| --- | --- | --- |
| This plan, [roadmap](../ROADMAP.md), [evidence](../VALIDATION.md) | Draft and maintain | Decision ledger, phase status and gate results |
| [Provider review](../phase-4c-provider-review.md), [model](../phase-4c-resource-model.md), [inventory](2026-12-15-phase-4c-pytest-ids.txt) | Create | Dated sources, assumptions and preserved test IDs |
| [Runbook](../../infra/validation/runbook.md), [environment](../../infra/validation/hosted-environment.md), [grants](../../infra/validation/grants.sql), [service inventories](../../infra/railway/) | Review and update | Setup, isolation, effective configuration, rollback |
| [Functions](../../infra/neon/), [Django](../../src/megalogin/), [tests](../../tests/), [local harnesses](../../infra/validation/) | Local changes only within approved tasks | Existing entry points and contract checks |

## Review focus

- Provider injects metadata or owner credentials despite a clean local manifest. Deny unknown authority before any side effect (M2/M6).
- A private cold wake outlasts one hop, or an edge changes the signed request framing. Prove one committed receipt and no repeat attempt (M7).
- A PUT arrives after the final missing check. Keep ownership evidence and prevent orphan loss or unsafe deletion (M7).
- A missing first invocation, late duplicate or overlapping owner backup hides failure. Pre-arm independent expectations and require actual receipt (M5/M7/M8).
- Concurrent projects, service traffic or byte expansion consume headroom while counters lag. Stop early and reconcile the full cycle (M3/M9).

## Tasks

### Task M1 · Post-merge verification

**Files and interfaces** [CI](../../.github/workflows/pr-ci.yml), [CI scripts](../../scripts/ci/), [inventory](2026-12-15-phase-4c-pytest-ids.txt). Compare Git objects, GitHub head/run and case-sensitive collected IDs.

- [x] Inspect checkout, branches, both diffs and untracked paths. Confirm remote tips and both merge parents. Compare trees for equivalence including all nine commits and check for later changes.
- [x] Read GitHub PR, workflow attempts, all job conclusions, annotations and QA logs. Confirm Node build and tests actually ran.
- [x] Collect previous baseline in a temporary archive and current tree in a clean child environment. Require every previous ID and preserve canonical inventory.

**Evidence · 15 December 2026.** Started clean at `C:\Users\Sam\Sam Folder\Repository\MegaLogin`. `git --no-optional-locks status --porcelain=v2 --branch --untracked-files=all`, `git diff --stat`, `git diff --cached --stat`, `git branch -vv` showed no changes. Phase 4B branch tracked its matching remote +0/−0. Local main `6a99679` was ten behind. `git ls-remote origin refs/heads/main refs/heads/codex/phase4b-hosted-runtime`, `git show -s --format="%H %P %T %s" origin/main`, `git rev-parse "HEAD^{tree}"` and `git diff --exit-code HEAD origin/main` established the [merge and CI record](../VALIDATION.md#phase-4c-preflight). No fetch or branch change. GitHub CLI unavailable. Used read-only REST, with existing authentication for QA log counts after anonymous 403.

To reproduce collection, use clean disposable local settings as in [QA](../../scripts/ci/qa.sh), with only OS essentials, synthetic flags, temporary Django and PG settings, public credential key/version, no worker or provider settings. Use the same locked interpreter for both roots. Export `git archive --format=zip 6a99679 src tests manage.py pyproject.toml infra` into a temporary directory outside this checkout and extract there. Run `python -m pytest --collect-only -q -p no:cacheprovider` in each root. On Windows the launcher used `.venv/Scripts/python.exe -I -B -` and a sanitized subprocess environment. Keep only lines starting `tests/` containing `::`. Require no duplicates. Sort ordinally, join with LF, encode UTF-8 without BOM or final newline and hash SHA-256. Compare sets, never just counts.

| Revision | Unique IDs | Chromium cases / suites | SHA-256 |
| --- | --- | --- | --- |
| `6a99679` | 678 | 10 / 9 | `200223adbdbebf1b47813a7f846afc34f30e6041714aabdab24d263507ca7005` |
| `e905a5a` = `dc4ea72` tree | 819 | 11 / 10 | `bff76b5e7fd4a3a088835bf8a08ba758d04b553ab09d9f7c88a4cb0577bc6718` |

Zero missing, 141 additions. Initial inventory included a terminal LF, removed to match the established convention. Recheck by canonicalizing line endings on other checkouts. Local Node 24.18.0 `node --test "test/*.test.ts"` in `infra/neon` exited zero. A Windows output encoding error printing the first summary was corrected with ASCII-safe output. Repeat 12 passed, zero failures/skips in 3.455 s. No immediate repeat of the [647.78 s local run](../VALIDATION.md#15-december-2026--final-phase-4b-checks) given exact tree and full hosted result.

### Task M2 · Provider and security compatibility

**Files and interfaces** [Provider matrix](../phase-4c-provider-review.md), `infra/neon/{scheduler,exporter}/index.ts`, `infra/neon/trigger.ts`, `src/megalogin/config/{runtime,hosted}.py`, `src/megalogin/runtime/wake.py`.

- [x] Compare provider sources with the deployment inventory, locked packages, direct sessions, isolated roles, ingress, retry semantics, Free restrictions and storage contract. Separate unknowns from verified limits.
- [x] With valid local schedule envelopes, synthetic keys and injected stub transports, compare the two handlers with individual metadata and URL names added. Require zero network calls.
- [ ] Resolve the actual metadata formats, independent empty-host creation path, maximum enabled schedules, account-specific limits and effective isolation before a full sandbox. Reserve the minimal probe for separate consent.

**Evidence · 15 December.** [Local preflight](../VALIDATION.md#phase-4c-preflight) reproduced the 503s. The [Neon guide](https://neon.com/docs/compute/functions/environment-variables) documents three non-secret names. The credential-injection contradiction remains unresolved.

### Task M2a · Local Function compatibility

- [x] Test first in `infra/neon/test/{scheduler,exporter}.test.ts` using existing valid requests and stub transports only. Expect 202 and one call with each optional documented metadata name alone and all three together. Use `NEON_BRANCH=main`, a synthetic `NEON_BRANCH_ID` shaped like `br-cool-darkness-123456`, and a Singapore `NEON_FUNCTION_HOST_SUFFIX` shaped like `.compute.c-2.ap-southeast-1.aws.neon.tech`. Preserve absence for local use. Restrict these inert fields to bounded, safe shapes for this sandbox. Never derive an endpoint or authority from them.
- [x] Assert 503 and zero calls on malformed metadata, unknown names including arbitrary `NEON_*`, both owner URLs separately and together even empty, or incompatible role credentials alongside valid metadata. Keep existing mode and role restrictions. Run `npm --prefix infra/neon test` red before changing code.
- [x] Use one small pure shared metadata validator in `infra/neon/metadata.ts` from both existing `index.ts` environment checks. Do not filter the process environment or log values. Preserve all existing tests, trigger definitions, schedule logic, and bundle isolation. Rerun Node tests, integration, formatting, lint, types and builds green.

**Evidence · 15 December.** `npm --prefix infra/neon test` on the new cases before implementation initially had ten failures including Windows directory access. With esbuild access restored, 15 passed and nine failed as expected. Eight 503s reproduced the metadata defect, and the scheduler input check required the new validator. After implementation all 24 passed. Independent specification and quality review approved the six-file change without findings. The [shared validator](../../infra/neon/metadata.ts) permits only main, two bounded lowercase ID words and six digits after the branch prefix, and a Singapore cluster suffix. These are deliberately narrow fixture assumptions. No general provider format or hosted acceptance inferred.

### Task M2b · Paused profile approved for local implementation

On 16 December the owner authorized the following sequence on the existing branch. This supersedes earlier local approval holds below. The owner subsequently authorized one local commit per completed, reviewed package including the prior session. No push, PR, merge, hosted CI dispatch, provider action, external delivery, live access or scheduling activation is authorized.

1. [x] Implement and test the manual web and private worker profile with the application database alone. Include authenticated pending volume and an attended storage stop rule.
2. [x] Normalize forwarded host case, check Railway documentation and preserve strict ingress validation. Require observed edge isolation before use.
3. [x] Reproduce cleanup reversal with the restricted login and protect retired rows with a reversible PostgreSQL migration. Verify actual grants.
4. [x] Extend M2a for three independent Singapore projects. Pin injected URLs to isolated empty hosts and exclude the application endpoint. Prove project assignments and effective privileges separately at M6/M7.
5. [x] Review each package, run targeted checks then one consolidated PG17 regression against the preserved inventory, Node, scanner and Linux rehearsals.
6. [x] Reconcile operational documentation and obtain independent whole-change review. Decide manual and unattended readiness separately.

**Original failure.** The full [hosted role guard](../../src/megalogin/config/runtime.py) needs an exporter destination and distinct wake keys even before a database connection. Omitting the scheduling trigger does not close the [worker boot drain](../../src/megalogin/runtime/drain.py). The four mandatory simulation settings permit synthetic monthly work. Manual mode stages two services from the approved architecture with no substitution for the exporter.

- [x] First add failing cases to `tests/test_hosted_config.py`, `tests/test_worker_wake.py`, scheduling, owner view and backup tests. Cover malformed opt-in, partial configuration, signed due wakes, previously committed due receipts, direct scheduled commands and crafted enable requests. Preserve every full-profile test.
- [x] Require one explicit hosted web and worker setting, `HOSTED_STAGE=manual`. Default to unchanged full checks when absent. Reject mixed settings, due/export authority, missing queued keys, incorrect role credentials and insecure destinations. Keep private queued signatures, 900-second expiry and independent encryption keys.
- [x] Deny scheduled claims and activation at the service boundary. Reject due requests before persistence. Drain queued receipts only, leaving unresolved due work untouched. Require a fresh paused installation. Keep configuration migration separate.
- [x] Seal snapshots transactionally under existing rules, omit exporter callbacks entirely and show pending exports plus paused automation in the authenticated UI. No local fallback, fictitious verification or change to retention. Test simulated verification, manual tests and backup visibility end to end, including reboot and no external requests.
- [x] Verify local profile separately from the full runtime, inspect both roles and provider inventories, then run the local implementation gate. Require independent review and reconcile backlog and receipts before any future transition. Approval of this code path leaves deployment and external actions closed.

### Task M3 · Zero-charge feasibility

**Files and interfaces** [usage.py](../../infra/validation/usage.py), [usage tests](../../tests/test_hosted_usage.py) and [resource model](../phase-4c-resource-model.md).

- [x] Evaluate `month`, `retries` and overlap assumptions. Compute all nine DB cases, resource headroom, transfer and failure bounds.
- [ ] Replace assumptions with component-level counters and enforcement evidence at M9.

**Evidence · 15 December.** [Reproduction and scenario tables](../phase-4c-resource-model.md#inputs-and-calculations) match all nine prior estimates. Shared credit, maximum payload and continuous-awake cases can exhaust limits.

### Task M4 · Backup reliability (timing and hosted experiments deferred)

**Files and interfaces** `src/megalogin/activity/backup_requests.py`, `infra/neon/exporter/{index,queue,bucket,neon}.ts`, [export tests](../../tests/test_export_contract.py).

- [x] Compare offsets, targeted retries and lost hints with positive failure duration. Distinguish retry eligibility, alarm time, retention and physical removal.
- [ ] Obtain cadence decision and establish a safe late-write bound or reviewed mitigation. No changed trigger.

**Evidence · 15 December.** [Timing comparison](../phase-4c-resource-model.md#cadence-decision) and [conditional operation test design](../phase-4c-provider-review.md#railway-bucket-contract). No tested periodic option guarantees the alarm times.

### Task M5 · Independent monitoring and email (deferred until after website deployment)

**Files and interfaces** `src/megalogin/activity/{observer,notice_delivery}.py`, `src/megalogin/runtime/drain.py`, [collector tests](../../tests/test_hosted_rehearsal.py).

- [x] Compare calendar alarms and HTTPS senders, including account inactivity, retention and first-signal failure.
- [ ] Obtain channel and coverage decisions, then separate integration and delivery approvals. Before any implementation, specify failure tests for missing registration, older pending copies masked by newer ones, monitor failure and ambiguous submission.

**Evidence · 15 December.** [Decision matrix and detection design](../phase-4c-provider-review.md#monitoring-and-owner-notices). No channel adopted or contacted for delivery. No current proof of timely notice retries or externally witnessed receipt.

### Task M6 · Controlled synthetic provisioning

**Files and interfaces** [Hosted matrix](../../infra/validation/hosted-environment.md), [grants](../../infra/validation/grants.sql), [five-role smoke](../../infra/validation/local_smoke.py), [bootstrap](../../src/megalogin/accounts/management/commands/bootstrap_owner.py), [validation record](../VALIDATION.md). Record signed-off scope and sanitized evidence here and in the validation record. No commands against a provider until authorized.

- [ ] Verify plan terms again, cardless status, no pending payment or automatic upgrade, trial transition, full Free workspace credit, limits, counter visibility and ability to disable work. Obtain an approved stop procedure and resource list. No initial source connection. Stop if creating an empty resource starts a deployment without separate approval.
- [ ] Resolve M2 via authoritative evidence or the separately gated [probe](../phase-4c-provider-review.md#permission-checks-before-real-configuration). Require three independently verified projects and no shared application owner authority. Obtain full provisioning approval separately afterward.
- [ ] Create only authorized resources. Record actual regions and zero usage baseline. Use a dedicated Singapore PG17 database. Through an isolated administrator create five ordinary SQL logins with unique disposable credentials. Revoke PUBLIC create, grant schema creation to migration only. Verify direct trusted TLS and negative CA/host checks before schema work.
- [ ] In a dedicated operator process using `--settings=megalogin.config.hosted_migration`, run `python manage.py migrate --noinput`, `python manage.py migrate --check` and `python manage.py bootstrap_owner` on a new empty installation. Use a private interactive terminal and no captured identifier output. Verify one non-staff synthetic owner, refusal of a second and paused automation. Apply reviewed grants using the authorized object grantor, remove migration access and test all role denials, lock contention and disconnect release.
- [ ] Prepare one private bucket and three empty services. Verify credential scope, no lifecycle rules or broad automatic references. Compare staged settings with the inventories. Confirm private worker only, web and dispatcher routes still blocked, all hints and claims gated. Prepare two isolated Function environments without deploying application code or registering triggers. If controls require deploying, move that action to M7 under its own approval.

**Evidence required** Redacted plan and policy results, grant denials, TLS checks, placements, counters, approval references and complete inventory. No hosted result yet.

### Task M7 · Hosted synthetic runtime validation

**Files and interfaces** [Runbook](../../infra/validation/runbook.md#hosted-rehearsal-gates), [service inventories](../../infra/railway/), [scheduler](../../infra/neon/scheduler/neon.ts), [exporter](../../infra/neon/exporter/neon.ts), `tests/test_{dispatcher,worker_wake,request_expiry,hosted_rehearsal,export_contract}.py`. Use synthetic fixtures and redacted outcomes only.

- [ ] After deployment approval, verify build canaries and provenance per [release controls](../phase-4c-provider-review.md#release-controls). Build the two bundles separately. Use reviewed trigger-free deployment inputs unless registration was separately approved. Confirm no implicit triggers appeared. Never deploy the checked-in examples directly. No migration during startup.
- [ ] Verify isolation first with no useful downstream authority. Establish exporter origin and dispatcher address, then deploy gated exporter, private worker, restricted dispatcher, web and scheduler in dependency order. Stage domains before exposing services. Verify secrets and mode combinations one component at a time. Worker boot can drain receipts, so require an empty queue and paused state. Keep all automatic sources disabled. If placeholder trigger IDs prevent useful operation, wait for separate disabled-registration approval before positive tests.
- [ ] Only with registration permission create the four definitions explicitly disabled. List remote and inherited triggers, require four reviewed names with unique IDs and null next runs. Bind IDs privately. Independently recheck after deploy. Never activate here without separate schedule consent. If a genuine positive trigger is needed, defer that check to approved activation. Never forge provider authority.
- [ ] Verify real HTTPS, exact host/CSRF, owner authentication, private status, static assets, correct proxy and no secret canaries in provider logs. Require no public worker domain, TCP proxy or alternate route. Check wrong sender, path, payload, replay, stale signature, header stripping and denied direct access. Confirm signed queued and due routes independently, one durable receipt before 202, no scheduled website request.
- [ ] Observe quiet web, worker, dispatcher and PG independently, then measure cold and warm DNS, TLS, application and receipt latency. Close the browser after each queue submission. Test never-started manual and verification requests at <900, =900 and >900 s locally and bracket the boundary using actual hosted timestamps. Check unchanged eligibility, read-only GET, protected fresh retry, no monthly obstruction. Claimed work follows interruption rules.
- [ ] With explicit hosted fault consent exercise cold 502, lost, duplicate and delayed acknowledgements, DB unreachable, connection loss, competing claims, worker exit before claim, after intent and after commit. Require reconciliation without replay, missed-day cutoff, independent partial/unconfirmed outcomes, confirmed dates and one monthly snapshot even with failed or skipped final items. Require owner edits to remain separate.
- [ ] Test single consumer, all categories, maximum size and one over, 5/30-minute eligibility, stale leases, rejected, lost and late PUTs, conflicting ETags, failed deletion and backlog resumption per [bucket procedure](../phase-4c-provider-review.md#railway-bucket-contract). Use approved synthetic denials instead of exhausting credit. Verify retention through restarts. Require no account activity from any export.
- [ ] Only after separate channel, integration and external delivery approvals, execute the [detection matrix](../phase-4c-provider-review.md#detection-design-to-prove) with one intended owner. Verify actual inbox times, absence alarms during total app outage and delivery-failure visibility. Preserve simulated settings here. A real application-channel test requires a separately approved exception outside this simulated rehearsal. Without it, V-01 remains open.

**Evidence required** Candidate commit, effective configuration and image/bundle hashes, aggregate timestamps, attempt counts, outcomes, distinct observer and owner receipts, usage deltas, denials and unresolved failures. No hosted result yet.

### Task M8 · Witnessed monthly occurrence

**Files and interfaces** [Monthly rules](../FEATURES.md#f-06--monthly-schedule), [batches](../../src/megalogin/activity/batches.py), [timing model](../phase-4c-resource-model.md#cadence-decision), `docs/VALIDATION.md`.

| Definition | UTC cron | Intent | State |
| --- | --- | --- | --- |
| monthly | `0 17 22 * *` | 23rd 01:00 Manila | Fixed, disabled |
| reconcile | `20 17 22 * *` | 01:20 stale work | Proposal, disabled |
| missed | `5 16 23 * *` | 24th 00:05 Manila | Proposal, disabled |
| sweep | `15,45 * * * *` | Export and cleanup | Proposal, disabled |

- [ ] Obtain specific activation permission by name and occurrence. Confirm low usage, new synthetic links explicitly eligible, owner-confirmed schedule, monitor armed before first trigger and no conflicting work. Ensure a quiet pre-window with database suspended, website and worker sleeping, no owner probes and owner computer off.
- [ ] Witness an actual monthly occurrence through provider timestamps and independent records. Verify no scheduled web traffic, automatic private wake, direct DB connection, serial attempts with independent dates, one outcome per eligible account and exactly one verified monthly backup. No synthetic clock acceleration as a substitute.
- [ ] Compare trigger, committed receipt, batch commit, adverse result, verified copy, monitor arrival and inbox times in UTC and Manila. Record lateness against 01:15, 02:00 and individual +60-minute alarms. Confirm recovery to sleep. Disable under approved stop controls after the agreed observation window.

**Evidence required** A complete chronological record, independent owner receipt and no duplicate or privacy breach. An accelerated run is supplemental only and also requires approval.

### Task M9 · Full credit cycle

**Files and interfaces** [Resource worksheets](../phase-4c-resource-model.md), provider usage statements, `docs/VALIDATION.md`. May overlap M8 if expressly authorized for the full interval.

- [ ] Start at each continuing Free cycle boundary after trial. Record provider timezone, opening balance, unrelated usage and limits. Observe through each distinct reset and delayed posting period. Capture daily and before/after releases, wakes, approved failures and teardown. Do not use synthetic service probes to read usage.
- [ ] Record by component and interval UTC start/end, active CPU, GB-min, sleep tails, builds, retries, network direction and bytes, object counts/rounded GB-month, pending deletions, DB CU-h and storage, Function invocation/active/waiting counters, monitor jobs, mail quotas and amount due. Measure disjoint windows and reconcile shared totals. [Neon plan metrics](https://neon.com/docs/introduction/plans#usage-metrics) omit some Function figures from the project summary. Require a usable Free counter source or leave the gate open.
- [ ] Compare measured outcomes with every modeled envelope. Account for delayed counters and suspension policies without causing intentional exhaustion. Verify no card, billable overage, balance owed or upgrade path triggered. Record remaining headroom, conservative annual projection, partial-cycle exclusions and any post-removal changes. Recheck in the first operating cycle if ever released.

**Evidence required** Complete reconciled provider statements and proven non-billable enforcement for every dependency. A low forecast, notification or zero invoice alone is insufficient.

### Task M10 · Acceptance review

**Files and interfaces** `docs/{VALIDATION,ROADMAP}.md`, this ledger, approved commit range, redacted measurements and receipts.

- [ ] Obtain independent specification, implementation, security, reliability and cost reviews. Resolve findings with scoped re-review and a final whole-change review. Record gaps, owners and residual risk decisions.
- [ ] Evaluate each gate below against dated evidence. Mark only supported results. On conflict retain the stop and return to the owner before design changes. Keep direct personal reminders while unverified. Never automatically authorize Phase 6.

**Evidence required** Independent findings and dispositions, cost reconciliation and explicit owner decision on each gate.

## December website checkpoint

**Owner decision · 15 December.** Prioritize a working synthetic website with monthly automation paused by 22 December Manila time. This checkpoint cannot close M6–M10 or V-01/V-02. An unresolved Functions gate excludes both Functions and all dependent automation. It does not prevent evaluating Railway web, private worker and an independently secured Neon database.

1. **Before provisioning.** Confirm the workspace can run on continuing Railway Free by the target date. A new [trial](https://docs.railway.com/pricing/free-plan) can outlast this window. Do not spend credits to force transition. Check advertised Singapore availability for Neon PostgreSQL, Railway’s assigned-region policy, networking and sleep support, storage and workspace credit. Agree on usage limits and stop controls. Fail closed if any limit requires payment. Obtain separate resource approval.
2. **Before deployment.** Require an independently reviewed local path that can start without the exporter and cannot run monthly work. The original full profile requires export configuration on both roles and a due key on the worker. Leaving those blank breaks startup. Never use dummy destinations, fake service credentials or a public worker to work around this. Require separate release and deployment decisions.
3. **Website acceptance.** After approved provisioning, verify the actual Neon region, direct TLS and M6 database controls before migration and bootstrap on fresh synthetic data. After approved deployment, record Railway’s assigned placement and verify private DNS, inbound HTTPS, outbound verified TLS, sleep, wake, counters and the applicable M7 route checks. Require one authenticated owner, static assets, read-only status, explicit paused state, simulated verification and one manual test completed after browser close. Check durable outcomes, no scheduled claim, no external delivery and a visible count of queued encrypted backups. Confirm an unauthenticated visitor cannot see data. Stop if state or cost cannot be accounted for.
4. **Bound the rehearsal.** Inspect queue count, bytes and database headroom before and after each short session. Fifty maximum-size sealed snapshots alone exceed 1 GB decimal before database overhead. Pause submissions well before the agreed limit. No copy in the same database counts as a verified export. Do not discard queued data to free space. Keep automation disabled until the full isolation, export, detection and activation gates pass.

## Local implementation gate

For the approved local implementation use Superpowers subagent-driven development. Dispatch fresh narrowly scoped implementers. Record failing tests before behavior changes, minimal changes and green reruns. Obtain separate spec and quality reviews, scoped re-review and whole-change review. Use separate disposable PG17 clusters for simultaneous suites. Freeze migrations during regression. Use isolated shells per role with no ambient provider configuration. Keep the full inventory plus additions.

- [x] Follow the [Phase 4B verification matrix](2026-12-14-phase-4b-hosted-runtime.md#verification-matrix) for exact locked setup, Ruff, mypy, Django role and deployment checks, schema application, both audits, JS/TS checks, integration, build, image migration, Trivy and Gitleaks. Run `bash scripts/ci/functions.sh` and the QA and scan scripts or isolated equivalents. Avoid duplicating the consolidated run.
- [x] Cover `uv run --locked pytest -q tests/test_hosted_inventory.py tests/test_validation_roles.py tests/test_scheduler_contract.py tests/test_export_contract.py tests/test_hosted_usage.py` within the consolidated run. Require direct TLS, denial matrix, cross-runtime maximum payload and disabled definitions. Use [local Docker commands](../../README.md#rehearse-phase-4b-locally) for both smoke scripts against one rebuilt image.
- [x] After stabilization run `uv run --locked pytest -q --tb=short` once against fresh PG17 including Chromium. Require zero failures/skips and preserve all 819 IDs including 11 browser cases in ten suites and all 24 pre-existing Node tests separately (including the 12 from Phase 4B). Record counts without adding overlaps.

## Abort, rollback and teardown

1. Stop on uncertain billing, exposure, overbroad grants, missing isolation, drift, privacy leak, duplicate attempt, unexplained data loss, unusable counters or exhausted reserve. During the attended paused website checkpoint, stop on loss of operator oversight or queue visibility. For automated rehearsals, stop if independent monitoring is absent. Require a pre-authorized emergency stop before activation. Block ingress, revoke wake authority, disable triggers, hints, submissions and automatic releases. Prevent new claims and stop restarts. Account for a queued minute and up to 72 h of prior deliveries.
2. Record in-flight state, allow bounded shutdown and reconcile under existing guards. Preserve duplicate evidence. Never retry uncertain sign-ins. Quarantine ambiguous objects. Revoke runtime credentials and sessions. No automatic rollback. Only after deployment approval restore a known compatible reviewed image/configuration with triggers blocked, fresh keys and empty or reconciled queues. Old Railway rollback can restore old variables. Recheck schema, signatures, routes and permissions. On DB loss keep paused and follow [the deferred recovery boundary](../superpowers/specs/2026-12-14-hosting-architecture-design.md#scope-of-the-recovery-decision).
3. Obtain explicit deletion scope. Inventory only designated synthetic objects via separate limited inspection. Reconcile verified, failed, orphaned and pending rows. Leave suspended cleanup pending until renewal. Match ownership, digest and ETag before authorized deletion. Remove approved schedules, Functions, routes, services, bucket, DB and projects in dependency order. Revoke residual keys, integrations and test monitors last. Do not remove unrelated resources.
4. Verify absence of reachable routes, triggers, stale invocations, active credentials and continuing usage. Recheck after retention windows including bucket deletion at 52 h. Record delayed counters through cycle close. Unresolved cleanup keeps the gate open.

## Acceptance criteria

- [x] Verified merge, exact baseline, direct sources, model and decision proposals recorded.
- [ ] **V-01** Real scheduled idle occurrence, owner computer off, zero scheduled web requests, verified private wake, durable serial outcomes, persistence, duplicate/crash/cutoff matrix, one verified monthly copy, safe retention and cleanup, timely independent missing/adverse alarms, actual monitor and application-channel owner receipts.
- [ ] **V-02** Continuing cardless enforcement, actual regional and permission fit, measured component and shared headroom through complete cycles, failure and suspension behavior accounted for, teardown and delayed statements reconciled, annual projection reviewed.
- [ ] Monitoring, late-write handling and remaining risks resolved or explicitly assessed within the non-negotiable boundaries. Independent reviews and owner acceptance recorded. V-03 remains waived and unverified. Recovery deferred.

## 16 December verification ledger

Evidence here is local only. The 15 December entries below describe the previous candidate. The owner authorized local commits during this session. The earlier no-commit hold is superseded only for reviewed packages. Original work isolated in `5d369a8` against `dc4ea72`, 24 Node passes and no directory scan findings. No branch change or external release.

For Windows, run the commands below with the locked .venv interpreter, clean OS-only inherited environment, generated per-process keys, the four literal simulated settings and disposable loopback `postgres:17` (17.12). The local wrapper `.venv/Scripts/python.exe -I -B .superpowers/sdd/2026-12-16-phase4c/qa.py` uses `unit` for no DB, `test` for independent random-port clusters and `regress` for the normal 55432 port. All invoke `python -m pytest -q --tb=short -p no:cacheprovider` plus the listed arguments. Worker checks omit credential public key/version and use only a fresh private key. Web, browser and unrelated processes receive no worker private key. The wrapper is local scratch, not a deployment prerequisite.

| Targeted arguments | Red and correction | Green |
| --- | --- | --- |
| `tests/test_hosted_config.py tests/test_dispatcher.py -k stage` | 6 failed before stage validation and unrelated-role refusal | 6 passed |
| `tests/test_worker_wake.py tests/test_backup_requests.py -k manual_stage` | 4 failed, 1 passed. A direct second drain also exposed a supervisor-hidden refusal. Filter pending receipts before both drain checks. | 5 passed. Combined with the two config files and `-k 'not test_process_death_after_intent'` passed 46. The child interpreter requires the fixed-port consolidated run. |
| `tests/test_manual_stage_scheduling.py` | 13 initial failures. Added deterministic roster and stale-claim coverage, 3 failed with `-k 'pending_batch or stale_monthly'`. | 14 passed after guarding commands, services, claims, batch transitions and scheduled reconciliation. |
| `tests/test_manual_stage_views.py tests/browser/test_manual_stage.py` | 4 failed and 3 passed. Two additional failures exposed an old pending copy displayed as expired and misleading availability guidance. | 7 initial passes, then 66 passed with `tests/test_backup_views.py tests/browser/test_backup_journey.py tests/test_activity_schedule_views.py`, including 360 and 1280 pixel Chromium checks. |
| `tests/test_hosted_inventory.py` | Missing manual overlay failed once. Later two policy and role inventory tests failed for the three-project settings. | 6 passed after each update. |
| `tests/test_hosted_config.py -k 'ingress or proxy or unsafe_configuration'` | 1 failed, 4 passed before case normalization | 5 passed. Independent spec and quality review accepted local behavior. |
| `tests/test_manual_stage_scheduling.py tests/test_worker_wake.py -k 'manual_to_full or paused_dashboard or manual_stage'` | Review requested an explicit safe cutover, pause before final export, and accurate unresolved-claim wording. Reproduced old dashboard, state label and direct action errors with `-k paused_dashboard`. | 19 passed, then final expanded dashboard/history and both service assertions passed individually. Scoped re-review approved. |
| `tests/test_export_contract.py -k 'retirement or cleanup_cannot or cleanup_can'` | Five failures before the trigger, including real cleanup login restoring verified status from deleting and expired. | Five new cases green. Independent spec and quality review found no issues. No grant expansion. |
| `npm --prefix infra/neon test` | 21 failures in the expanded suite before endpoint parser and digest checks. | 41 passed, including original 24 and three integration cases. |
| `python infra/validation/local_smoke.py megalogin:phase4c-bf84205097d1` | Prior image passed full startup then failed at the new manual web check as expected. | Rebuild required for new profile. |

### Consolidated checks

- **Python and schema.** `uv sync --locked --check --offline` checked 58 installed packages after the sandbox denied the interpreter cache write and the isolated external retry succeeded. `uv export --locked --no-emit-project --no-hashes --offline -o <scratch>/requirements.txt` then `pip-audit --strict --no-deps --disable-pip -r <scratch>/requirements.txt` reported no known vulnerabilities. Auditor prefers hashes. `ruff format --check .` initially flagged one scheduler fixture. After `ruff format tests/test_scheduler_contract.py`, all 193 files passed, `ruff check .` passed and `mypy src manage.py` reported 98 clean files.
- **Fresh PG17.12.** `python manage.py` followed by each of `check`, `check --settings=megalogin.config.worker`, `makemigrations --check --dry-run`, `migrate --noinput`, `migrate --check`, `check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy` succeeded. No schema drift. Applied all historical migrations through activity 0008 and the reversible [0009 trigger](../../src/megalogin/activity/migrations/0009_backup_retirement.py).
- **Functions.** In a clean temporary copy of infra/neon, Node 24.18.0, `npm ci --no-fund --no-audit`, `npm run format:check`, `npm run lint`, `npm run typecheck`, `npm test`, `npm run test:integration`, `npm run build`, `npm audit` passed, 41 tests with no skips, 3 named integrations plus 2 file entries in filtered run, zero reported vulnerabilities. Metafiles confirmed four local scheduler inputs, only node:crypto and node:timers/promises external, 617 exporter inputs including queue, bucket, PG and S3. `node --check infra/validation/rehearse.mjs` and `biome format` and `biome lint --error-on-warnings` with `--config-path=infra/neon/biome.json infra/validation/rehearse.mjs` passed. Independent specification and quality review approved. Documented the narrow URL grammar and request-time 503 after review.
- **Local runtime.** `python infra/validation/local_smoke.py megalogin:phase4c-98a4de5b5ff8` verified the restricted cleanup denial on two previously verified rows. The first run then failed at the manual worker docker exec probe. Diagnostics were intentionally suppressed. An isolated manual check and a full rerun using the same image and unchanged assertions, with an error-class and line-number diagnostic wrapper, passed. Cause not established. Manual worker boot left a due receipt untouched, rejected the due route, verified and tested a synthetic link through queued wakes, and retained sealed pending backups. Full wake replay, restricted grants, hostname and CA denials and no idle connections passed. Repeat cold-start checks during an authorized rehearsal.
- **Image and integrated simulation.** Git Bash `bash scripts/ci/image.sh` using the 15 December scratch path conversion and clean BuildKit environment built `sha256:98a4de5b5ff8696d9a4fb1764aece1890e52c85951431e9bfaaa8cdf559610c6`. Image checks passed. Pinned Trivy 0.77.0 updated the vulnerability database and found zero vulnerabilities, with a third-party SBOM accuracy warning. Tagged and confirmed matching ID as `megalogin:phase4c-98a4de5b5ff8`. `python -u infra/validation/hosted_smoke.py megalogin:phase4c-98a4de5b5ff8` passed one, five and fault scenarios with no scheduled web traffic, serialized runs, sealed export and offline signal checks. One and five links reached batch completion in 10.14 and 8.92 s and export in 17.94 and 16.87 s. Runner and PG exited zero with no remaining application sessions. These timings measure local simulation only.

- **Consolidated regression.** `python -m pytest --collect-only -q --tb=short -p no:cacheprovider` compared case-sensitive complete IDs with the [canonical file](2026-12-15-phase-4c-pytest-ids.txt). Both inventories duplicate-free, 819 retained, 0 missing, 44 added. One `python -m pytest -q --tb=short -p no:cacheprovider` on fresh PG17.12 passed 863 in 805.46 s, zero failures or skips. All 12 Chromium cases across 11 suites ran, including the original 11 across ten suites. The new browser journey uses a stubbed queued transport and simulated worker functions. The Docker rehearsal checks the private listener independently. Includes scheduler, restricted roles, cross-runtime ciphertext, cleanup guards, migration rollback and deployment inventory tests.
- **Package review.** Independent spec and code quality reviews accepted ingress, retirement and local Function isolation. M2b re-review accepted the transition checks, corrected cutover order and frozen-claim wording. No hosted assurance inferred. The Function inventory now describes unknown-format refusal at request time. No manifest or lockfile changes.

- **Candidate integrity.** `git diff --check dc4ea72` passed. `git diff --name-status dc4ea72` gives the complete file inventory. Checked changed Markdown files for valid local paths, heading anchors, table widths and trailing whitespace with the scratch `links.py` script. Copied only files from `git ls-files -co --exclude-standard` to an isolated temporary directory. `docker run --rm --network none -v <directory>:/scan:ro zricethezav/gitleaks:v8.24.3@sha256:e1b35e12a8c6fa8901f060459cfb6b2fc4c484d3afbe3b029733a3bbfab07055 dir --redact=100 /scan` found no leaks including new deliverables. No source, dependency or migration changes during the consolidated regression.

- **Final review.** A fresh reviewer examined the complete diff from `dc4ea72` through `9894639` plus the eight documentation changes. A historical blanket URL prohibition could be confused with the current isolation rule. Marked it as historical and linked the runbook to the current decision. Scoped re-review approved the local scope with no remaining findings. Independently confirmed the original inventory hash. The one unreproduced manual probe failure and the full-worker boot preconditions remain operational caveats. Neither readiness decision authorizes provider actions.

### Local milestones

| Commit | Scope |
| --- | --- |
| `5d369a8` | Prior Phase 4C preflight drafts, canonical inventory and M2a |
| `a48904d` | Manual profile, operator UI, service guards, tests and rehearsal |
| `77c0e32` | Forwarded hostname normalization and negative peer/header tests |
| `537cfac` | Retirement migration and real restricted-role checks |
| `9894639` | Function metadata, endpoint pinning, digest, inventory and tests |

### Path to 22 December Manila

- **16–17 December.** Review this candidate and decide whether to authorize account-specific eligibility checks. Establish an existing continuing cardless Free path and a hard stop with no fallback. A new 30-day trial may run past the target. Never force exhaustion or pay to meet the date.
- **18–20 December, only if approved.** Agree on limits and reserve. Obtain individual resource and source-release decisions, then validate the application project, roles, placement and ingress before admitting any owner traffic. Use no Functions or external delivery.
- **21–22 December, only if separately approved.** Rehearse the [manual checklist](../../infra/validation/runbook.md#attended-manual-website) with a single synthetic owner. Stop on ambiguity or missing evidence and move the date if necessary. No 23 December automation. Revisit full isolation and external delivery afterward.

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-16 | Local implementation | [Verification ledger](#16-december-verification-ledger) and [separate readiness decisions](../VALIDATION.md#16-december-2026--local-staged-website). | Manual website first. No hosted or scheduled acceptance yet. |
| 2026-12-15 | M1 | [PR #11](https://github.com/SamAnaniasCases/MegaLogin/pull/11), five successful checks, exact tree and [819 IDs](2026-12-15-phase-4c-pytest-ids.txt). | Preserve all IDs. Pinned action runtime warnings remain. |
| 2026-12-15 | M2 | [Provider review](../phase-4c-provider-review.md) and stub probe. | Metadata 503 and unresolved owner URL exclusion. No hosted evidence. |
| 2026-12-15 | M3–M5 | [Resource model](../phase-4c-resource-model.md), retry experiments and channel shortlist drafted. | Owner decisions outstanding. M6–M10 unexecuted. |
| 2026-12-15 | Draft verification | Clean child environment, `python -m pytest -q -p no:cacheprovider tests/test_hosted_inventory.py tests/test_hosted_usage.py` passed 15 in 2.34 s. Repeat collection exactly matched all 819 canonical IDs and the saved SHA-256. `git diff --check`, untracked whitespace, table, local link and anchor checks passed. | Documentation drafts only. No provider or live tests. |
| 2026-12-15 | Scope and branch | Rechecked `git ls-remote origin refs/heads/main`, then `git switch --no-track -c codex/phase4c-hosted-sandbox-validation origin/main` at `dc4ea72`. Six drafts retained. | Local only. Paused synthetic website first, M4 timing and M5 deferred. |
| 2026-12-15 | M2a and tooling | Node 24.18.0, npm 11.16.0. In a clean temporary copy of `infra/neon`, `npm ci --no-fund --no-audit`, `npm run format:check`, `npm run lint`, `npm run typecheck`, `npm test`, `npm run test:integration`, `npm run build` passed. 24 tests including all 12 original cases. Integration listed three named cases plus two file entries. | Node syntax and Biome checks on the rehearsal passed as in [CI](../../scripts/ci/functions.sh). Neither Function deployed. |
| 2026-12-15 | Locked dependencies and static checks | `uv sync --locked --check --offline` checked 58 installed packages. `uv export --locked --no-emit-project --no-hashes` to a temporary file, `pip-audit --strict --no-deps --disable-pip -r <export>` and `npm --prefix infra/neon audit` reported zero known vulnerabilities. Auditor recommends hashed inputs. | `ruff format --check .` initially flagged the model example. Ran `ruff format docs/phase-4c-resource-model.md`, repeated check passed 189 files. `ruff check .` and `mypy src manage.py` passed, 97 typed files. |
| 2026-12-15 | Startup probe | Separate offline `.venv/Scripts/python.exe -I -B -` processes called `_validate_hosted_environment(role)` with disposable valid settings. Both controls passed. Remove `WAKE_EXPORT_URL`, the matching `WAKE_EXPORT_<ROLE>_KEY`, or both, restoring each time. Worker also tested without `WAKE_DUE_KEY`. | Seven expected configuration refusals. A paused rollout without Functions needs M2b or a separately reviewed solution. |
| 2026-12-15 | Secrets | Pinned offline Gitleaks 8.24.3 from [CI](../../scripts/ci/secrets.sh), `dir --redact=100 .` over 242 tracked and non-ignored candidate files and `git --redact=100 --log-opts=6a99679..HEAD .` over nine commits. | No leaks found. No staged files or new commits. |
| 2026-12-15 | Image | First isolated attempt lacked the Windows BuildKit plugin path. Restored ProgramFiles and ProgramData, set `DOCKER_BUILDKIT=1` and `MSYS_NO_PATHCONV=1`. Ran Git Bash on a temporary copy of [image.sh](../../scripts/ci/image.sh) with `scratch=$(cygpath -am "$(mktemp -d)")`. | Image `sha256:bf84205097d1d3dbdf26961cc144891c05adbc958f575f2e041097e2ac3cdcc7`, migrations, web and worker checks, command denials and Trivy 0.77.0 passed. Database downloaded at 14:19:01 UTC, no vulnerabilities reported. Third-party SBOM accuracy warning. |
| 2026-12-15 | Schema and controls | Isolated [QA](../../scripts/ci/qa.sh) equivalents with OS essentials, synthetic flags and generated disposable keys. Local `postgres:17` 17.12 on loopback port 55432, tmpfs. `python manage.py check`, separate worker `check --settings=megalogin.config.worker`, `makemigrations --check --dry-run`, `migrate --noinput`, `migrate --check` and `check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy` passed. | No model drift. Private key scoped to worker check. Separate isolated clusters for image checks and rehearsals. |
| 2026-12-15 | Local rehearsal | `python infra/validation/local_smoke.py <image-id>` on the candidate above passed PG17 TLS, five-role grants, credential replacement, static and HTTP probes, private wake replay, command checks, hostname and CA denials. Boot and HTTP probes 26.95 s, 69,242,880 peak bytes. | No idle sessions. Full simulated configuration only. |
| 2026-12-15 | Integrated rehearsal | The isolated script rejected a raw image ID before starting. `docker image tag <image-id> megalogin:phase4c-bf84205097d1`, checked matching image IDs, then `python infra/validation/hosted_smoke.py megalogin:phase4c-bf84205097d1` exited 0. | One, five and fault workloads passed. Zero scheduled web traffic, serialized simulated activity, local encrypted export and offline collector assertions. One and five links reached batch commit at 9.07 and 10.30 s, export at 15.55 and 20.90 s. Runner and PG exited cleanly. These local times cannot establish cloud timing or provider fit. |
| 2026-12-15 | Consolidated regression | `.venv/Scripts/python.exe -m pytest --collect-only -q -p no:cacheprovider` contained every canonical ID exactly once. `.venv/Scripts/python.exe -m pytest -q --tb=short -p no:cacheprovider` on disposable PostgreSQL 17.12 passed 819 in 939.83 s, zero failures or skips. | Includes 11 Chromium cases in ten suites, deployment inventory, role denials, scheduler and cross-runtime sealed payload tests. No overlapping counts or hosted rerun. |
| 2026-12-15 | Whole-change review | Independent reviewer approved M2a. Clarified the attended stop rule, separated published availability from post-deployment proof, and added an M6 check for reversal of a retired copy's status under existing cleanup grants. Scoped re-review approved all three edits. | No outstanding review findings. M2b is a proposal only. No new Git commits, deployments or activation. |
