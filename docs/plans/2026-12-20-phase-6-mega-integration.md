# Phase 6 MEGA integration implementation plan

- **Roadmap phase** [Phase 6 · MEGA integration and release checks](../ROADMAP.md#phase-timeline)
- **Status** Paused by the owner on 20 December 2026 at M2. See the [restart notes](../ROADMAP.md#project-on-hold). No live implementation, security exception or real-account test approved.
- **Created** 2026-12-20
- **Last updated** 2026-12-20
- **Completed** Pending acceptance

**Goal** Decide whether MegaLogin can authenticate the intended eligible account and immediately close only its own session without touching files or changing account settings. Determine separately whether this protects against inactivity.

**Architecture** Evaluate a disposable native helper inside the private worker. One invocation owns one complete attempt. PostgreSQL owns claims and outcomes. Django stays responsible for owner access and presentation. The existing simulation remains the default.

**Tech stack** Existing Python 3.13, Django, PostgreSQL 17, Docker, pytest and Chromium. No MEGA client selected. Native helper paths below are conditional on a new candidate. No installation or platform change approved.

**Spec and evidence** [Foundation](../PILLAR.md) · [F-01 to F-07 and backups](../FEATURES.md) · [Integration design](../TECH.md#3-mega-integration-and-automation) · [Public research](../VALIDATION.md#phase-6-feasibility-review) · [Hosting design](../superpowers/specs/2026-12-14-hosting-architecture-design.md) · [Phase 4C](2026-12-15-phase-4c-hosted-sandbox-validation.md#acceptance-criteria)

## Sequencing decision

**Sequence if resumed.** The [owner's pause](../ROADMAP.md#project-on-hold) supersedes the instructions to proceed below. All tasks remain dormant.

**Owner decision · 20 December 2026.** Proceed with B followed by an early C decision. Prioritize the SDK safety review. If it passes, test only the remaining failure cases offline, prove local isolation, then seek approval for a single attended local trial before broader hosted validation. The owner must explicitly approve any real MEGA account test.

**Current result** [MEGA supports selective logout](../VALIDATION.md#logout-and-identity-decision). Neither [mega-rs](../VALIDATION.md#mega-rs-identity-and-session-review) nor the [other candidates](../VALIDATION.md#alternatives-to-the-stock-sdk) cleared identity and transport checks. Hold M3 and M5. Do not collect credentials or test an account.

**Personal experiment · 20 December 2026.** The owner chose to evaluate login and immediate logout independently of the [No-go for unattended inactivity protection](../VALIDATION.md#final-inactivity-credit-assessment). Only offline evaluation of a local logout URL exception with inert markers was approved. No email lookup, even in the model. Keep identity unverified until independently established. The [offline results](../VALIDATION.md#offline-authentication-experiment) support pausing further work until evidence changes. Keep ordinary owner sign-ins and separate copies of important files. Follow the [warning procedure](../VALIDATION.md#inactivity-warnings) if notified.

| Option | Benefit | Cost and decision |
| --- | --- | --- |
| A · Finish Phase 4C first | Establishes scheduling, alerts and costs. | Delays discovery of SDK blockers. Retain the full gates for hosting and release. |
| B · Offline feasibility first | Checks SDK behavior against scope without account or hosting exposure. | Selected. Mocks can test failure handling only after source review clears a path. |
| C · Early local trial decision | One attended attempt could establish real authentication and logout before the hosted cycle finishes. | Selected conditionally after B. Account enforcement, mutation and stranded-session risks remain. A local success would establish neither cloud compatibility nor inactivity credit. |

**Approval boundary** The sequence is approved. The exception and test are not. Do not request credentials, register an app, contact MEGA, install dependencies, implement live access or change hosting under this decision. Retain direct MEGA sign-ins and reminders.

**Decision order** M1 requirements and M2 source clearance → M3 targeted mocks → M4 local safeguards → M5 early trial decision → hosted M4 checks and full Phase 4C gates → M6 website acceptance. No automatic advancement. If early C is declined, leave real access blocked and retain the original gates.

## Scope and constraints

- Preserve the [standing site](2026-12-15-phase-4c-hosted-sandbox-validation.md#standing-synthetic-website) and its retained test data. Keep `HOSTED_STAGE=manual`, `MEGA_MODE=simulated`, `NOTICE_MODE=simulated`, `MEGA_LIVE_ENABLED=false` and `MEGA_SCHEDULING_ENABLED=false`. Leave dispatcher, triggers, exporter and external delivery inactive. No redeploy, shortcut authentication or cloud trials.
- One private owner. No P-02, other people's credentials, duplicate Free accounts, browser automation, raw API, file or tree operations, account changes, session reuse or global logout. Use synthetic data in development and all automated tests. Keep credentials, keys, identifiers and SDK payloads out of fixtures, evidence, logs, URLs, arguments and browser storage.
- Keep cardless Free with no subscription, auto-upgrade or paid fallback. [Costs and limits](../VALIDATION.md#phase-6-resource-estimate) include a $3.50 warning and $4 operator stop. Direct access bypasses launcher checks. Stop earlier if delayed usage or projections threaten the reserve. No automatic $4 shutdown.
- Work only within each recorded approval. No Git operations changing branch, index or history without permission. Use the project test workflow for later approved work. Keep evidence in this plan and [VALIDATION](../VALIDATION.md). Update [ROADMAP](../ROADMAP.md) on milestone or blocker changes.

## Dependencies and blockers

1. **Provider scope.** Resolve valid app key, registration, licence, any approval and eligibility under [current requirements](../VALIDATION.md#policy-and-account-eligibility). The [7 December waiver](../VALIDATION.md#v-03--mega-permission-and-inactivity-credit) stands for personal use and accepts ban and unknown-credit risks. No repeat waiver or Support reply required to plan. Record any reply and reassess immediately. No third-party contact authorized.
2. **Technical safety.** Require evidence before a live request that no implicit extra account work, upgrade, file access or persistent SDK state can occur. Establish independent identity and remote closure without tree fetch. MFA requiring fresh human input rules out unattended use of that flow.
3. **Live gate.** [V-01](../VALIDATION.md#v-01--scheduling-while-idle) and [V-02](../VALIDATION.md#v-02--zero-subscription-hosting) remain open and required before live work. Only a separately documented owner exception could defer them for the one M5 local attempt. No exception applies to the website, cloud deployment, additional accounts or scheduling. Developer, eligibility and safety requirements always apply.
4. **Reliance.** Under [F-04](../FEATURES.md#f-04--scheduled-mega-sign-in-and-sign-out), scheduled operation requires a permitted method and confirmation that this exact unattended sequence counts. Keep direct sign-ins and a separate copy of irreplaceable files. Never claim retention.

## Files and responsibilities

Paths below are relative to the repository root. The module paths in tasks are relative to `src/megalogin/`. Proposed files are future work only.

| Path | Change | Responsibility |
| --- | --- | --- |
| `docs/VALIDATION.md`, `docs/TECH.md`, `docs/ROADMAP.md` and both phase plans | Document | Evidence, decisions, prerequisites and status |
| `src/megalogin/mega/provider.py`, `src/megalogin/mega/worker_service.py` | Review, later adapt | Provider interface and shared credential cycle |
| `src/megalogin/activity/worker_service.py`, `src/megalogin/runtime/worker.py` | Reuse and verify | Claims, serial work, outcomes and recovery |
| `tests/test_mega_cycle_contract.py` | Proposed offline only | Fake lifecycle, ordering, fault injection and redaction |
| `native/mega_cycle/`, `src/megalogin/mega/native_cycle.py` | Conditional after gates | Minimal helper and worker-only transport |
| `Dockerfile`, `src/megalogin/config/`, `infra/validation/hosted-environment.md` | Review before change | Isolation, runtime limits and fail-closed modes |
| `infra/validation/runbook.md`, `infra/neon/` | Review | Shutdown, recovery, inactive schedules and export checks |

## Review focus

The existing `MegaProviderAdapter.sign_in` returns a `SignInResult` and `sign_out` takes a session handle. `run_credential_auth_cycle` attempts cleanup when a handle returns, but a raised sign-in can leave no handle. Compare that failure with a single helper-owned cycle. Do not pass an SDK session across processes. A simulated success must never authorize a real link.

### Outcomes and emergency stop

| Observation | Required behavior |
| --- | --- |
| Definitive rejection with no session | Failed, logout unnecessary. Require correction and reverification. |
| MFA or challenge | Authentication required. Preserve MFA. No stored seed or code, automatic resubmission or bypass. Direct the owner to MEGA. |
| Throttle, blocked account, provider error or timeout | Respect backoff. No automatic login retry. If a session might exist, flag uncertainty and require review. |
| Missing or wrong identity after login | Immediately close only the owned session if identifiable. Fail verification and never advance the intended account's timestamp. |
| Matching identity, failed or ambiguous remote logout | Partial, preserve confirmed sign-in separately. Local cleanup, process exit, generic success or ambiguous invalid-session responses do not suffice. |
| Lost worker, response or database after dispatch | Treat as unknown unless stronger evidence survived. Reconcile stale intent without replay. Never create another session to test closure. |
| Matched identity and confirmed same-session server logout | Technical success only. Keep inactivity credit separate. |

On any breach, freeze new submissions, claims and triggers. Allow only bounded cleanup of the known session, even on cancellation or lost persistence. If targeting is uncertain, stop and direct the owner to MEGA for session review. Do not terminate unrelated sessions. Preserve redacted timestamps and stage codes, invalidate affected access, rotate compromised material under owner control, isolate the candidate and restore simulation. Reconcile outstanding claims before any authorized restart. Never present rollback as undoing a remote action.

## Tasks

Each milestone requires dated evidence and an explicit pass or stop decision. Commands below are future offline checks against isolated synthetic data. Run from the checkout with the locked environment, network denied except disposable loopback PG17. No live tests in CI.

### M1 · Establish official capabilities

**Objective and approval** Public research is authorized. Use the foundation and Phase 4C baseline. Exclude account queries, registration and contact.

**Files and interface** `docs/VALIDATION.md` and `docs/TECH.md`. Compare public Terms, Help, SDK header and implementation, bindings and MEGAcmd.

- [x] Cross-check the operations against pinned sources, document developer obligations and separate findings from assumptions. [20 December review](../VALIDATION.md#phase-6-feasibility-review) found implicit account operations and conditional local logout.
- [ ] Classify each remaining developer requirement as satisfied, inapplicable with evidence, or blocking. Recheck candidate revision and licence before selection. Do not treat an unverified registration path as approval.

**Acceptance and evidence** Record source dates, candidate scope and a defensible go or stop for each issue. **Stop and rollback** Reject unsupported paths, retain simulation and flag superseded findings. No external state to reverse.

### M2 · Decide whether a safe design exists

**Objective and approval** Option B includes source review and local synthetic checks of the existing worker and URL containment. No client build or real-account operation. Unresolved registration remains a live blocker.

**Files and interface** `mega/provider.py`, `mega/worker_service.py`, `activity/worker_service.py`, `Dockerfile` and `docs/TECH.md`. Compare the split interface with one isolated invocation returning stage enums, match status, safe reason and time.

- [x] Trace the unmodified public and low-level login routes. [20 December evidence](../VALIDATION.md#m2-sdk-safety-decision) covers password and MFA, identity, automatic commands, internal retries, partial and full login, logout and teardown. Both revisions fail scope review.
- [x] Compare alternatives to the official SDK. [20 December results](../VALIDATION.md#alternatives-to-the-stock-sdk) cover MEGAcmd, web login, WebDAV, S4, delegated access and independent Python, Go, JavaScript, C# and Rust clients.
- [x] Trace mega-rs 0.8.0 account identity, request construction and sign-out. [20 December findings](../VALIDATION.md#mega-rs-identity-and-session-review) cover 20 source assertions. Neither an account handle learned on first use nor logging controls alone clear M2.
- [x] Check MEGA's own session controls and identity test setup. The [20 December review](../VALIDATION.md#what-the-provider-evidence-establishes) confirms selective browser logout and finds that the email test fetches nodes by default.
- [x] [Evaluate a local logout URL exception offline](../VALIDATION.md#offline-authentication-experiment). The inert marker reached an in-process observer. No exception cleared.
- [ ] **Check transport first.** Prefer documented logout without session material in a URL. Otherwise require a separate security decision after demonstrating containment on the exact candidate. Stop before login if neither path clears review. A proxy, HTTPS setting or log filter alone fails this check.
- [ ] **Verify the first identity binding.** Require a trusted, independently obtained account handle or a verified identity returned with login. Document provenance and match inside the helper without exporting the handle or session. A separate email-only request needs new evidence and explicit scope approval. The owner excluded it. No profile read, input echo or first-use self-match.
- [ ] **Review the candidate.** Check developer requirements, approved operations and account eligibility. Require a single session owner, strict response count and one bounded authentication dispatch across all layers. Neither technical success nor the V-03 waiver establishes inactivity credit.
- [ ] Compare native helper portability, dependency licences and runtime isolation with MEGAcmd and binding availability. Model hostile or malformed output, inherited environment, crash dumps and a lost parent. Specify absolute deadlines with a reserved cleanup window.

**Acceptance and evidence** Record a branch-by-branch decision with source links and controls. **Stop and rollback** The stock paths failed review. Keep the existing adapter. Portability, licence and isolation checks remain open for any replacement.

#### Evidence needed before reopening M2

Resume technical review on evidence for the following two questions. Reconsider reliance separately if MEGA clarifies permission and credit for this exact sequence. No provider contact authorized.

1. Does MEGA support closing only the new session without placing its secret in the URL, and what result confirms that closure?
2. Can the owner independently obtain the account handle returned at login, or can login itself return a verified primary email? Keep the flow to login and logout only.

Record the supporting source, scope and date for both answers. If either remains unresolved, keep the reminder and direct sign-in path. A decision to change security policy or allow additional reads is outside this approval. Even if both are resolved, the [early C gate](#m5--one-attended-technical-trial) still requires separate owner approval before any account test.

#### Possible requirement adjustments

**Evaluation only.** Retain existing rules by default. Resolve method eligibility and developer requirements first. If an alternative clears only one blocker, the other still stops the trial. No exception grants permission to access a real account.

| Proposed decision | Narrowest scope to consider | Residual risk and rejection criteria |
| --- | --- | --- |
| Identity verification | Owner retained login and logout only. Model missing identity as unverified. Never use a separate email lookup. | A simulated input echo passed the current worker. A live candidate must prevent that result and close any owned session on uncertainty. |
| Session transport | Owner authorized synthetic evaluation only. Model a single logout from a disposable local process directly to a fixed HTTPS destination. Keep the URL rule everywhere else. | Reject redirects, referrers, proxies, diagnostics, retries and persisted state. Inspect failures and cleanup as well as success. Provider retention remains unknown. A live exception requires a separate security decision. |

**Do not relax** MFA, account eligibility, the file and settings boundary, session-specific remote confirmation or the distinction between technical success and inactivity credit. Never count a login-only result as a completed cycle. No password retention or cloud use under either proposal. If an adjustment is ever approved, record its scope, expiry, failure handling and affected governing requirements before revising M2–M4 acceptance checks. The V-01/V-02 exception decision and real-account approval in M5 remain separate.

### M3 · Challenge the design with mocks

**Objective and approval** Conditional under B, currently blocked by M2. Exercise an isolated test double only after a credible candidate is identified. No SDK, network, production adapter or startup changes. Do not repeat Phase 5 website testing.

**Files and interface** Proposed `tests/test_mega_cycle_contract.py`, existing `tests/test_mega_provider.py` and `tests/test_mega_verification_worker.py`. Model events and outcomes without actual secrets or session identifiers.

- [ ] Write failing cases for every outcome above plus echoed identity, automatic upgrade, quota or tree access, local success, late callbacks, repeated wake, cancellation and process loss. Record the initial failures.
- [ ] Add cases for missing enrolment, first-use self-match, mismatched case in an opaque handle, swapped links, stale revisions and identity missing after login. Require zero dispatch on invalid prerequisites and scoped cleanup for an already opened session. Never update verification or success dates on a mismatch.
- [ ] Reject missing, duplicate, extra, wrong-attempt and late logout acknowledgments. Exercise both client and transport timeouts. Count actual synthetic sends, including any redirects or lower-level retries. Require one authentication dispatch at most, no replay and no session retained on disk.
- [ ] Implement a test-only state machine. Assert zero forbidden operations, at most one authentication, immediate scoped cleanup for an owned open session and no persistence of sensitive values. Capture only synthetic event names.
- [ ] Run `uv run --offline --frozen pytest -q tests/test_mega_cycle_contract.py tests/test_mega_provider.py tests/test_mega_verification_worker.py`. Require all cases green with no outbound requests.

**Acceptance and evidence** Record test counts, event order, negative controls and gaps between mocks and the real library. **Stop and rollback** Discard the isolated candidate on leakage, duplicate calls or false success. Preserve existing tests and simulation.

### M4 · Prove credential and deployment readiness

**Objective and approval** After M2–M3 pass, obtain separate owner approval for local dependency evaluation and synthetic security tests. No provider setup or deployment. Require the local checks below before early C. Defer hosted checks until after the local decision.

**Files and interface** `mega/crypto.py`, `config/hosted.py`, `config/hosted_worker.py`, `config/railway_domain.py`, `Dockerfile`, `infra/validation/hosted-environment.md` and `infra/validation/runbook.md`. Trace credential entry through worker decryption and destruction.

- [ ] **Local before M5.** Verify a pinned, licence-reviewed local build under an unprivileged account with network denied. Use isolated fakes for SDK interactions. Trace automatic commands, retries, storage and shutdown. No upstream live suites. No Railway, Neon, website, database, launcher or hosted secrets.
- [ ] **Local before M5.** Prove private, bounded input and allowlisted output with harmless markers. Deny dumps, SDK logging, shared caches and inherited environment. Test timeout, crash, shutdown, orphan cleanup and marker absence in process arguments, images, logs, storage and backups.
- [ ] Inspect synthetic outbound request targets, redirect handling, proxy settings, retries, error formatting and trace output using only inert markers. Require a fixed approved HTTPS destination, no secret-bearing URLs, no unapproved requests and no marker disclosure. Block on ambiguous evidence. Never enable an actual MEGA endpoint during this rehearsal.
- [ ] **Hosted before M6.** Compare non-root Alpine and Debian worker builds. Measure combined worker and helper memory, CPU, startup, disk, image and cleanup under [Free limits](../VALIDATION.md#phase-6-resource-estimate).
- [ ] **Hosted before M6.** Require runtime-only secret delivery, restricted roles and verified TLS. Test web encryption only, worker-only decryption, rotation, revocation, deletion and isolated recovery. Verify trusted ingress and correct hostname without synthetic exceptions. Document custody, recovery objectives and retention before any reversible storage decision.
- [ ] **Hosted before M6.** Run `uv run --offline --frozen pytest -q tests/test_mega_crypto.py tests/test_hosted_config.py tests/test_hosted_inventory.py tests/test_backup_export.py` plus the isolation checks above. Require all passes, including rejection of mixed profiles.

**Acceptance and evidence** Record build digests, licence review, measured headroom, synthetic traces and separate local and hosted verdicts. Local evidence cannot clear hosted gates. **Stop and rollback** Reject any environment with build access to secrets, untrusted proxy, durable residue, unexplained actions or resource risk. Remove only disposable artifacts. Keep hosted use blocked until independently proven.

### M5 · One attended technical trial

**Objective and approval** Early C remains blocked. Require M1–M3 clearance, M4 local evidence, resolved developer obligations, eligible owner account and separate approval for any live implementation. Before testing, require V-01/V-02 pass evidence or an explicit local-only exception, plus the owner's affirmative approval for this exact real-account attempt. No website, credential retention, schedule or second attempt.

**Files and interface** Proposed `native/mega_cycle/main.cpp` and `src/megalogin/mega/native_cycle.py`, plus `infra/validation/runbook.md`. One expiring authorization for one account and build. No general-purpose client interface.

- [ ] Present the owner with the reviewed revision and build, account eligibility without identifiers, remaining risks, allowed operations, observation method, local isolation, expiry, stop time, cleanup budget and emergency procedure. No test if identity or closure cannot be established.
- [ ] If V-01 or V-02 remains open, ask whether to defer those gates for this single local attempt only. Record the decision, scope and expiry. Keep both gates open for hosted work.
- [ ] Obtain separate explicit approval for one supervised attempt on one eligible personally owned account with the reviewed build. No real-account lookup, prelogin, credential entry or network probe before approval. A change of scope or build, expiry, refusal, interruption or consumed attempt requires a new decision. Never collect secrets in chat.
- [ ] Review the minimal implementation against M2 and repeat local M3–M4 checks on the exact approved candidate before any live use.
- [ ] Only under the separate trial authorization, have the owner use an approved private local input path. Observe one attempt and immediate scoped logout. Record only event types, UTC times, match and terminal outcomes. Keep credentials and SDK internals out of evidence.
- [ ] Correlate the server acknowledgment with the owned session. Have the owner use an existing trusted browser session for [selective session review](https://help.mega.io/security/data-protection/login-sessions) before and after, without sharing session details. Confirm other sessions remain unaffected. If a session remains open, the owner may close only the positively identified trial session. Record manual intervention as a failed or uncertain automated logout. Never use bulk logout or a new login as a probe. Check the sanitized operation trace for unexpected access, changes and residue.

**Acceptance and evidence** Require matched identity, remote closure, untouched files, settings and other sessions, no residue and a redacted owner-witnessed report. Owner activity can confound any inactivity inference. **Stop and rollback** On challenge, uncertainty or deviation, follow [emergency stop](#outcomes-and-emergency-stop), disable trial access and require review. No retry or automatic progression.

### M6 · Verify the private website path

**Objective and approval** After M5, hosted M4 clearance and full V-01/V-02 pass evidence, require a permitted website method, explicit custody decision and separate implementation, hosting and live acceptance approvals. Keep the standing simulation isolated and scheduling off. Limit scope to F-01, F-02, F-03, F-05 and F-07 for one eligible link.

**Files and interface** `mega/services.py`, `mega/views.py`, `mega/worker_service.py`, `activity/worker_service.py`, `runtime/worker.py` and `tests/browser/`. Reuse protected submissions, durable receipts and history.

- [ ] Test owner authentication, CSRF, reauthentication, disabled-by-default links and secret replacement or removal. Reject synthetic links, historic receipts and unapproved accounts on the candidate. Keep notices simulated until separately cleared.
- [ ] Check the 900-second start deadline, duplicate wakes, browser close, stale credential revisions, failed persistence and shutdown. Preserve known outcomes, pause unresolved sessions and keep verification separate from Test now and scheduled history.
- [ ] Run `uv run --offline --frozen pytest -q tests/browser tests/test_activity_manual_test_worker.py tests/test_worker_wake.py`. Require all synthetic journeys green. Witness only the separately approved hosted actions within their attempt budget.

**Acceptance and evidence** Record counts, redacted stage history, paused controls, isolation checks and owner observations. No credential redisplay or credit claims. **Stop and rollback** On mixed modes, exposure or incorrect outcomes, block new work, reconcile in-flight claims and withdraw only the candidate. Revoke affected access.

### M7 · Check additional eligible personal links

**Objective and approval** Conditional after M6. Require policy evidence and owner approval per additional link. No friends, new Free test accounts or automatic expansion. Defer this milestone if a second eligible account has no preservation need.

**Files and interface** `mega/models.py`, `mega/services.py`, `activity/worker_service.py`, `tests/test_activity_execution_worker.py` and `tests/browser/test_mega_link_journey.py`. Preserve per-link identity, revisions and serial processing.

- [ ] Use two synthetic links to test normalized duplicates, separate credentials, changes, removal, crossed results, MFA and failed logout. Ensure each invocation is fresh. A failure on one link cannot verify or overwrite the other.
- [ ] Run `uv run --offline --frozen pytest -q tests/test_activity_execution_worker.py tests/browser/test_mega_link_journey.py` and the M3 matrix across both links. Require correct attribution, one active attempt at a time and no state reuse.

**Acceptance and evidence** Record eligibility decisions without account identifiers, test counts and independent outcomes. Require separate trial evidence for each live addition. **Stop and rollback** Keep uncertain links disabled. Revoke the affected grant and freeze all work on any cross-link discrepancy. Single-account readiness can proceed with M7 explicitly deferred.

### M8 · Assess scheduling and release readiness

**Objective and approval** After M6 and M7 disposition, recheck V-01/V-02, permission and exact inactivity credit. Require owner approval for recovery, monitoring, any external delivery and release review. No schedule activation or Phase 7 release in this task.

**Files and interface** `activity/worker_service.py`, `activity/notice_delivery.py`, `activity/backup_export.py`, `infra/neon/scheduler/neon.ts`, `infra/neon/exporter/neon.ts` and [validation runbook](../../infra/validation/runbook.md#evidence-required-before-operational-use).

- [ ] Reuse the Phase 4C ledger. Verify the shared 23rd at 01:00 Asia/Manila, website idle, owner computer off, sequential eligible links, one attempt per period, crashes, duplicates, missed day, pause and one final monthly backup. No replay from backup or notice retries.
- [ ] Rehearse isolated restore with synthetic ciphertext, stale permission invalidation and re-verification. Verify independent missing-run and backup alerts, adverse results and witnessed owner receipts under separate authorization. A stored simulated notice is insufficient.
- [ ] Run `uv run --offline --frozen pytest -q` in the isolated harness. Review [Phase 4C acceptance](2026-12-15-phase-4c-hosted-sandbox-validation.md#acceptance-criteria), native resource deltas, shared credit through a complete cycle, delayed billing and shutdown evidence. Keep every trigger off pending explicit release.

**Acceptance and evidence** Require passing regression results, dated restore and receipt records, reconciled no-charge headroom, qualifying-activity evidence and a written Phase 7 decision. **Stop and rollback** Any missing proof, uncertain MFA path or inability to stop safely keeps automation off. Retain direct sign-ins. Release and first-cycle observation belong to Phase 7.

## Acceptance criteria

- [ ] A reviewed, eligible method meets the exact operation limits. No implicit account changes or file access.
- [ ] Technical trial and website evidence confirm identity and remote closure independently. Security, interruption, restore and alert checks pass.
- [ ] V-01 and V-02 have measured pass records. V-03 status remains explicit. Scheduling has separate permission and credit evidence.
- [ ] M7 is verified or explicitly deferred. Owner decisions, residual risks and Phase 7 disposition are recorded. A no-go is a useful finding and leaves implementation incomplete.

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-20 | M1 research and planning | [Source review](../VALIDATION.md#phase-6-feasibility-review) and [synthetic baseline](../VALIDATION.md#hosted-browser-acceptance) reviewed. No milestone completed. | Review B. Registration, implicit operations, identity, closure, custody, V-01 and V-02 remain unresolved. |
| 2026-12-20 | Documentation verification | Checked 491 local Markdown links and anchors across the five documents with zero failures. Confirmed all eight milestone sections, five mode values, existing file references and clean `git diff --check -- docs`. Compared saved content with intended edits against the pre-edit working files. | Documentation checks only. No application tests, SDK execution, live requests or hosted checks in this review. |
| 2026-12-20 | Owner selected B then early C | [M2 review](../VALIDATION.md#m2-sdk-safety-decision) found a blocking account-plan query in v10.23.0 and the reviewed development revision. All 24 source assertions passed. All 501 local links and anchors resolved. Approval, mode and whitespace checks passed. No M3 mock, native build, real account or provider action. | Require a compliant SDK path before M3. M5 exception and trial approval remain outstanding. |
| 2026-12-20 | M2 alternative methods | [Comparison](../VALIDATION.md#alternatives-to-the-stock-sdk) and 17 static source checks. All 514 local links and anchors, approval gates and whitespace checks passed. A current-session logout request is plausible without a file fetch. Identity, transport and provider requirements remain unresolved. | Hold M3 and early C. No third-party contact or account probe. Require explicit owner approval before real testing. |
| 2026-12-20 | M2 mega-rs follow-up | [Identity and transport review](../VALIDATION.md#mega-rs-identity-and-session-review). Twenty static checks passed. No library installation, prototype or account access. | Require evidence for both gates before M3. No early C exception or real-account test approved. |
| 2026-12-20 | M2 feasibility decision | [Provider evidence and options](../VALIDATION.md#logout-and-identity-decision). Eleven source checks passed. No test against MEGA. | Recommend pausing further implementation. Requirements, waiver and real-account approval boundary unchanged. |
| 2026-12-20 | Final inactivity credit review | [No-go recommendation](../VALIDATION.md#final-inactivity-credit-assessment). Five public MEGA pages and eight SDK source assertions checked. No qualifying-activity confirmation or live testing. | Reopen the investment decision only on material provider evidence. No change to V-03 or trial approval requirements. |
| 2026-12-20 | Personal authentication experiment | [Nine worker cases, eight URL cases, a debug control and 16 source checks](../VALIDATION.md#offline-authentication-experiment). All 54 provider tests passed. Containment failed. | No extra identity request. Recommend pausing at M2. No live access, trial or schedule approved. |
| 2026-12-20 | Owner paused development | [Handoff](../ROADMAP.md#project-on-hold) records the last known state and remaining risks. | No active work. Resume with M2 only if the owner reopens the project. |
