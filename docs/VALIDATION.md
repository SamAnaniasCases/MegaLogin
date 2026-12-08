# MegaLogin validation

Last reviewed on **7 December 2026**. This file records evidence and release gates for the one-account personal scope in [PILLAR.md](PILLAR.md), [FEATURES.md](FEATURES.md), and [TECH.md](TECH.md). Track phase progress in [ROADMAP.md](ROADMAP.md).

| Check | Current status | Evidence still needed |
| --- | --- | --- |
| V-01 · Scheduling while idle | Provider capability documented | A scheduled cloud dry run with the website idle, followed by persistence, duplicate-trigger, and missed-run checks. |
| V-02 · Zero-subscription hosting | Published allowances and preliminary estimate checked | Verify the selected region and all billable services, obtain the owner's acceptance of any overage exposure, and measure trial usage. |
| V-03 · MEGA permission and inactivity credit | Waived by owner (unverified) | No written confirmation received from MEGA Support. On 7 December 2026 the owner explicitly waived this gate for their own personal account, accepting account-ban and unconfirmed-inactivity-credit risk. Record MEGA's answer here if a response arrives later. |

The initial review used public provider documentation and checked the estimates below. No cloud resources were provisioned, no MEGA account was accessed, and no support request was sent.

## V-01 · Scheduling while idle

**Verified in documentation.** Cloud Scheduler can independently start an authenticated Cloud Run Job. Neon retains the database when idle compute scales to zero and wakes on a connection. The dashboard can therefore sleep while a separate job checks its schedule. This capability review gives us a design to test. [Scheduled Cloud Run jobs](https://docs.cloud.google.com/run/docs/execute/jobs-on-schedule) · [Neon scale to zero](https://neon.com/docs/introduction/scale-to-zero)

**Cloud dry run.** Use an isolated, cost-bounded deployment with synthetic data and a simulated provider. Start after the owner accepts any billing exposure under V-02.

1. Set up a synthetic due record and leave the dashboard unvisited until the web service and database compute have idled. Let the scheduler invoke the worker directly.
2. Record the scheduled time, actual worker start, and database write. Reopen the dashboard afterward and confirm that the saved result is visible. Check that a fresh worker instance can read it too.
3. Deliver a duplicate trigger for the same scheduled period. Confirm that only one simulated sign-in and sign-out attempt is recorded.
4. Simulate a missed invocation, then resume scheduling. Verify that the independent monitor alerts, the run is marked missed, and the worker preserves the next planned monthly date without replaying the missed sign-in.
5. Simulate a successful sign-in followed by failed or unconfirmed sign-out. Verify that the result is partial, the last successful cycle is preserved, and the owner receives an attention notice.

**Pass evidence.** Record the environment, dates, redacted execution references, stored outcomes, and alert receipt. Keep this check open until the scheduled dry run and failure checks pass. A route invoked manually or a local simulation can help troubleshoot but cannot establish cloud scheduling reliability.

## V-02 · Zero-subscription hosting

**Initial estimate.** One scheduler definition wakes the worker hourly. In a 31-day month that is 744 checks. At one vCPU, 0.5 GiB RAM, and the one-minute billing minimum for each instance, those checks alone use **44,640 vCPU-seconds** and **22,320 GiB-seconds**. That is about 19% of the published job CPU allowance and 5% of its memory allowance using Google's `us-central1` reference pricing. Estimate another **15.5 Neon CU-hours** for those checks if compute stays active for five minutes per tick at 0.25 CU. These figures exclude longer runs, manual tests, backups, dashboard activity, and other usage on the billing account. [Cloud Run pricing](https://cloud.google.com/run/pricing) · [Neon pricing](https://neon.com/pricing)

| Cost component | Published terms checked | What to measure or confirm |
| --- | --- | --- |
| Dashboard and worker | Cloud Run has free usage allowances for services and jobs. Job instances have a one-minute billing minimum. Free pricing is expressed against `us-central1` rates. [Cloud Run pricing](https://cloud.google.com/run/pricing) | Price the chosen region and billing mode. Check instance limits, actual billed durations, image pulls, and account-wide usage. |
| Scheduler | Three scheduler definitions per billing account are included in the free allowance. Execution frequency is separate from the number of definitions. [Cloud Scheduler pricing](https://cloud.google.com/scheduler/pricing) | Count existing definitions across the account, including any separate backup schedule. |
| Database | Neon Free publishes 100 CU-hours, 1 GB of PostgreSQL storage, and 5 GB of network transfer per project. It can suspend compute when usage is exhausted. [Neon pricing](https://neon.com/pricing) | Measure actual wake time, database size and traffic, and recovery behavior. |
| Container images and secrets | Google lists 0.5 GB of Artifact Registry storage per month and six active secret versions under its free allowances. Secret access operations have a separate quota. [Google Cloud Free Tier](https://docs.cloud.google.com/free/docs/free-cloud-features) · [Secret Manager pricing](https://cloud.google.com/secret-manager/pricing) | Check image size and cleanup, the number of retained versions after rotation, and access calls during cold starts. |
| Backups, networking, logs, and notices | Google publishes service- and region-specific allowances. Backup storage, transfer, retention, and notices need separate checks. [Google Cloud Free Tier](https://docs.cloud.google.com/free/docs/free-cloud-features) · [Healthchecks.io pricing](https://healthchecks.io/pricing/) | Choose and price the backup destination and notice channel. Measure total storage, requests, egress to Neon and MEGA, logging, and monitor delivery. |

**Decision before provisioning.** Google Cloud requires a billing account and can charge for usage beyond its free allowances. Alerts-only budgets notify the owner without stopping charges. If the owner requires a hard no-charge setup, verify enforceable spending controls for every billable component or choose a different option before provisioning. [Google Cloud Free Tier](https://docs.cloud.google.com/free/docs/free-cloud-features) · [Google Cloud budget documentation](https://docs.cloud.google.com/billing/docs/how-to/budgets)

**Pass evidence.** Record component settings, region and quota assumptions, a usage report from the dry run, a conservative monthly projection, and any accepted residual overage risk. Recheck after the first billing period before treating $0 as observed. If the design cannot meet the owner's cost boundary, keep the independent manual sign-in reminder while evaluating alternatives.

## V-03 · MEGA permission and inactivity credit

**Verified in documentation.** MEGA advises ordinary sign-in through its website or apps and recommends signing in at least once every three months. MEGA also publishes SDK and scriptable client capabilities for authentication and logout. The published material reviewed does not resolve whether an unattended private cloud sign-in followed by immediate server-side logout qualifies when it avoids file access. MEGA's published terms impose requirements on direct API use and application availability. [Account expiry](https://help.mega.io/accounts/create-account/account-expiry) · [Data deletion](https://help.mega.io/files-folders/data-deletion/data-deleted-by-mega) · [Official MEGA SDK](https://github.com/meganz/sdk) · [MEGA Terms of Service](https://mega.io/terms) · [MEGA-published installer terms](https://github.com/meganz/MEGAsync/blob/master/installer/terms.txt)

**Draft for MEGA Support.**

> I own a free MEGA account and am evaluating a private tool that would use MEGA's official SDK from a cloud job at most once a month. It would authenticate to my account, verify sign-in, and immediately end only the session it just opened. It would avoid listing, reading, or changing any files or account settings. Does MEGA allow this unattended use? Would this exact sign-in and immediate sign-out count toward the free account's inactivity requirement? How can I verify that MEGA recorded qualifying activity without accessing files? Please also let me know whether this private use requires developer registration or approval, and whether a supported authorization method can preserve existing MFA without storing my MEGA password or disabling MFA.

**Pass evidence.** Record the date and a redacted copy or reference to the provider's written answer. Confirm permission, whether this exact flow counts, and how to verify activity and session closure using the approved method. A successful SDK login, local logout, or session-history entry alone is insufficient.

**Owner waiver (7 December 2026).** No written reply was received from MEGA Support. The project owner explicitly waived V-03 for their own personal account on 7 December 2026, accepting the risk of MEGA Terms enforcement (including account suspension/ban) and the fact that inactivity credit remains unverified. Phase 5 development and automated tests remain strictly simulated (`MEGA_MODE=simulated`); Phase 6 live integration may proceed under this recorded waiver only for the owner's own account, while continuing to surface that inactivity credit is unverified and keeping a separate backup and manual sign-in reminder. If MEGA Support responds later, record the answer here and re-evaluate compliance immediately.

## Evidence log

| Date | Work completed | Outcome |
| --- | --- | --- |
| 5 December 2026 | Checked provider documentation and calculated the initial worker and database workload. Reviewed MEGA's public inactivity and access documentation. | Scheduling has a documented path. The estimated core usage fits published allowances under the stated assumptions. The dry run, actual cost, and MEGA confirmation remain open. |
| 7 December 2026 | Owner reviewed V-03 risks (potential Terms enforcement / account ban and unconfirmed inactivity credit) after receiving no reply from MEGA Support. | Owner explicitly waived V-03 for personal single-owner use (recorded as **Waived by owner (unverified)** — not completed/verified). Phase 5 stays simulated; V-01 and V-02 remain open before cloud provisioning. |
