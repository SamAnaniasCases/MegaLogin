# MegaLogin hosting architecture

**16 December staging decision.** The following describes the eventual unattended design. The first [attended website](../../../infra/validation/runbook.md#attended-manual-website) omits both Functions, dispatcher and bucket. For full operation use [three isolated Singapore projects](../../phase-4c-provider-review.md#permission-checks-before-real-configuration) with no Functions in the application project. A host database may hold no application data. Require independent evidence for all credentials and bindings. These local design approvals grant no deployment authority.

**14 December 2026 · Phase 4** · Owner-approved providers and service layout. Hosted feasibility remains unmeasured. The operating details below are design recommendations for review.

## What the owner gets

The monthly batch can start with the dashboard asleep and the owner's computer off. The owner can still request a manual test, verification or backup at any time. The website remains private to one owner. Each personally owned account must qualify separately. Keep the 7 December [V-03 waiver](../../VALIDATION.md#v-03--mega-permission-and-inactivity-credit). MEGA permission, inactivity credit and file retention remain unverified.

## Selected layout

| Component | Responsibility | Access boundary |
| --- | --- | --- |
| Railway Free 1 · Django web | Owner login, settings, status and durable on-demand requests | Public HTTPS with owner authentication. Web database role and public encryption keys only. |
| Railway Free 2 · Dispatcher | Accept a verified scheduler request and wake the private worker | Public HTTPS, fixed operation and private destination. No database, bucket or account credentials. |
| Railway Free 3 · Django worker | Process eligible work sequentially using the existing domain services | Private network only. Worker database role and synthetic credential key. No bucket access or public domain. |
| Neon Free PostgreSQL 17 · Singapore | Durable account state, schedule, claims, outcomes and sealed backup requests | Verified TLS. Separate web, worker, export, cleanup and migration rights. Use a direct session for session locks. |
| Neon Scheduled Function · Singapore | Initiate due checks without relying on Railway cron | Scheduler identity only. No application database or bucket access. |
| Separate Neon export Function · Singapore | Drain committed sealed objects, verify readback and run bounded retention work | Restricted backup records and one private Railway Storage Bucket. No account tables, private decryption key or worker access. |
| GitHub Actions | CI and synthetic regression | No production timer or deployment on merge. |

The owner chose the dispatcher over a wake route on the website so scheduled activity can leave the website asleep. A fourth Railway exporter exceeds the [three-service limit](https://docs.railway.com/pricing/free-plan). Neon runs the export adapter. Keep the existing Python exporter as the local reference. Do not run both consumers on the same queue during a trial.

## How work starts and finishes

1. At **17:00 UTC on the 22nd** (`0 17 22 * *`), the [Neon schedule](https://neon.com/docs/compute/functions/triggers/schedule) requests a due check for **01:00 Asia/Manila on the 23rd**. Validate [trigger provenance](https://neon.com/docs/compute/functions/triggers/overview) and expected occurrence. Use authenticated, short-lived, replay-resistant requests across each service boundary. No caller chooses a link, clock, scenario, URL or command.
2. The dispatcher wakes the private worker. The worker checks its own clock and PostgreSQL state. Reuse the direct session lock, monthly roster, stale-claim reconciliation and per-account period guard. Persist each outcome before the next attempt. Return only minimal status. An accepted wake never establishes batch completion.
3. After an owner action commits, the web process can wake the private worker directly for queued manual tests or verification. The browser can close. A separate authenticated hint from web or worker can wake the exporter after commit. The database remains authoritative when a hint is lost.
4. A full batch, including failed and skipped results, creates one sealed monthly request. Independent owner edits still create automatic requests. The exporter accepts a drain signal only. It cannot request a sign-in. Preserve the [three retention policies](../../FEATURES.md#megalogin-backups), stable object IDs, create-only writes, digest verification, three-attempt limit, retry delays, stale-claim handling and failed-object cleanup. Test the hosted adapter against the same fixtures as the Python exporter, including a 20 MB snapshot.
5. Close database connections after work. Avoid permanent listeners and queue polling. A [cold wake can return 502](https://docs.railway.com/deployments/serverless). Retry a wake only within a bounded window. Duplicate signals must converge on the same database state. After midnight Manila time, record elapsed opportunities as Missed without replaying account activity.

## Owner decision on manual work

**Approved 14 December 2026, pending implementation.** A manual test or verification must start within 15 minutes of its original submission. A retry of the wake signal never extends that deadline. At or after the deadline, an unclaimed request is expired. Display “Request expired before it started” with its time and an owner-initiated retry. Show both stages as unattempted. Do not record a missed monthly run, pause the account, change verification evidence or advance the schedule.

Derive the expired display from server time on reads, even when the worker is asleep. Reconcile under the existing link and request locks before any claim, new submission, schedule conversion or monthly eligibility check. Competing workers must see exactly one result. If already claimed, the existing interrupted-work rules take precedence. Never replay a sign-in or turn a running request into an unstarted one. Test just before, exactly at and after the deadline, a simultaneous claim and retry, and an expired request immediately before the monthly batch.

## Recommended operating details to validate

- Keep scheduler and exporter in isolated Function deployments. Prefer functions-only environments without attached application Postgres. Neon can inject owner-level [pooled and direct database URLs](https://neon.com/docs/compute/functions/environment-variables). Verify neither is available to the scheduler or exporter. Supply only the restricted database access required for export and cleanup. Keep migration credentials out of runtime. Check whether bucket permissions can enforce isolation. Stop if separation cannot be demonstrated.
- Use the existing durable queue for work. For a local rehearsal model two additional wake attempts after a lost response, a later reconciliation after the 15-minute stale-claim interval and a next-day missed check. Model a separate half-hourly export sweep for missed hints, delayed retries and idle expiry. This performs no account work. Retry times are eligibility thresholds. Actual dispatch can occur later. A 31-day month at two sweeps per hour gives 1,488 checks. At an assumed seven awake minutes per check and 0.25 CU, that alone could use 43.4 CU-hours. This is a sizing example, not a measurement. Measure the effect on [Neon Free allowances](https://neon.com/docs/introduction/plans) before adopting any cadence. Keep a quiet interval before the monthly wake so database sleep can be observed.
- Monitor committed batch and export completion independently. A Neon outage can interrupt both the database and timer. The proposed local checkpoints remain 01:15 for the batch, 02:00 for its backup and one hour for other requests. A missing signal must remain visible even when the application is down. Independent monitoring and email have no selected provider. [Railway Free excludes SMTP](https://docs.railway.com/networking/outbound-networking). Any real delivery needs separate approval.

## Scope of the recovery decision

The owner chose to skip a recovery strategy for this milestone. Keep automatic, manual and monthly backups, encryption, readback checks, expiry and cleanup. Defer independent storage, offline downloads, key custody, recovery objectives, restore tooling and disaster-recovery exercises. No recovery claim follows from a verified copy. Disposable rehearsal keys are suitable only for synthetic data.

Total loss of the application database can erase owner access, linked-account records, stored credentials, schedule and pause settings, verification state, execution history, duplicate-prevention records and notice and backup metadata. It does not delete the underlying MEGA accounts or files. Missed activity can still go unnoticed. Keep a separate direct sign-in reminder. If records are lost, stop triggers, retire old workers and treat prior activity as unknown. Any fresh setup starts paused and requires owner setup, relinking, eligibility checks and verification. Never replay an uncertain month.

## Evidence and authorization

Use continuing cardless Free plans only. No payment method, subscription, overage or paid fallback. [Railway Free](https://docs.railway.com/pricing/free-plan) assigns service regions and provides one project, three services, up to 1 vCPU and 0.5 GB per service, and a shared monthly $5 usage allowance. Singapore is selected for [Neon](https://neon.com/docs/compute/functions/overview). Measure actual region paths and TLS connectivity, including Railway to Neon and Neon to the bucket over public HTTPS. [Bucket access stops at credit exhaustion](https://docs.railway.com/storage-buckets/billing). Track object count and outstanding deletion work through suspension. Never upgrade automatically.

The merged [local prerequisite](../../plans/2026-12-12-phase-4-local-readiness.md) has no hosted listener, dispatcher, Neon Functions or bucket adapter. Next, simulate the contracts locally with synthetic data, simulated MEGA and notices, live access and live scheduling disabled. Use the [runbook](../../../infra/validation/runbook.md) for later evidence. No cloud account creation, deployment, timer registration, external delivery or Phase 6 is authorized. [V-01 and V-02](../../VALIDATION.md) remain open until measured.
