# MegaLogin roadmap

Last updated on **7 December 2026**. This is the project timeline and progress tracker. Phases show dependency order. Add target dates when the owner has agreed to them and record actual completion dates when evidence is available.

Use the [implementation plan template](plans/README.md) for work within each phase. Link active and completed plans from the relevant phase row. Keep task checklists and verification evidence in the plan file, and record milestone status here.

## Phase timeline

| Phase | Status | Progress and remaining work | Completion evidence |
| --- | --- | --- | --- |
| 1. Project foundation | Done | Defined the preservation goal, private scope, limits, and decision rules. | [PILLAR.md](PILLAR.md) |
| 2. Functional scope | Done | Defined the seven baseline features. Personal multi-account support (P-01) was approved on 6 December 2026 and folded into F-02; friend invitations (P-02) remain a proposal. | [FEATURES.md](FEATURES.md) |
| 3. Technical blueprint | Done | Chose a proposed cloud design with on-demand jobs because the owner has no always-on equipment. Identified security, cost, and MEGA assumptions to validate. | [TECH.md](TECH.md) |
| 4. Feasibility validation | In progress | Checked provider capabilities and modeled the initial free-tier workload. Cloud dry run and final cost review (V-01, V-02) remain open; MEGA confirmation (V-03) was explicitly waived by the owner on 7 December 2026 (unverified — risk accepted). | [VALIDATION.md](VALIDATION.md) records the separate gates, evidence, and the owner's V-03 waiver. |
| 5. Personal app with simulated MEGA | In progress | [Baseline pull-request CI and QA](plans/2026-12-06-baseline-pr-ci-qa.md), [Private owner setup and access (F-01)](plans/2026-12-05-private-owner-access.md), [Linked MEGA account management (F-02)](plans/2026-12-06-linked-mega-account-management.md), [MEGA account verification (F-03)](plans/2026-12-07-mega-account-verification.md), and [Monthly schedule (F-06)](plans/2026-12-07-monthly-schedule.md) are merged on `main` (PR #2–PR #6). [Scheduled MEGA sign-in and sign-out (F-04)](plans/2026-12-07-scheduled-mega-runs.md) is planned for owner review; manual tests (F-05) and status/history/notices (F-07) follow. | [Verified scaffold](plans/2026-12-05-app-scaffold.md); [F-01 merged at `3d4a103`](plans/2026-12-05-private-owner-access.md); [F-02 merged at `38ed3fc`](plans/2026-12-06-linked-mega-account-management.md); [F-03 merged at `d491575`](plans/2026-12-07-mega-account-verification.md); [F-06 merged at `0b24de3`](plans/2026-12-07-monthly-schedule.md) with 424 passing tests; [F-04 plan](plans/2026-12-07-scheduled-mega-runs.md) drafted. |
| 6. MEGA integration and release checks | Waiting on Phase 5 & V-01/V-02 | Build live MEGA adapter after Phase 5 (under the owner's recorded 7 December 2026 V-03 waiver unless MEGA replies otherwise). Verify scoped sign-out, authentication and MFA behavior, secret handling, and safe recovery. Rehearse backup restore and alerts. | Measured cost check (V-01/V-02), recorded V-03 status (waived or confirmed), security and failure tests, and restore rehearsal have evidence. |
| 7. Private release and monitoring | Not started | Release for the single eligible owner account. Observe the first scheduled cycle, actual billing, and alert delivery. Keep the manual reminder until the service can be relied on. | First cycle and billing period reviewed, with service recovery instructions in place. |
| 8. Optional account expansion | Deferred | Personal multi-account linking (P-01) was promoted into Phase 5 (F-02) on 6 December 2026. Evaluate friend invitations (P-02) separately if MEGA permits revocable delegation. | Explicit scope approval and provider eligibility evidence for friend invitations (P-02). |

## Current phase checklist

- [x] Verify the providers document an independent scheduler and database wake-on-connect.
- [x] Estimate the cloud worker and database use against published free allowances.
- [x] Check MEGA's public documentation and prepare a focused support question.
- [ ] Confirm the owner's billing boundary and select an isolated cloud dry-run setup.
- [ ] Run the idle, persistence, duplicate-trigger, missed-run, and partial-result checks with synthetic data.
- [ ] Measure usage and verify the full cost model, including backups and notices.
- [ ] Obtain and record MEGA's response on permission, inactivity credit, and how to verify the exact operation. *(Waived by owner on 7 December 2026 — unverified; update if MEGA Support replies.)*

The hosting dry run and the MEGA policy inquiry can proceed independently. Continue using direct MEGA sign-in while the automation is unverified.

## Progress log

| Date | Progress | Next checkpoint |
| --- | --- | --- |
| 5 December 2026 | Recorded the existing foundation, feature scope, and cloud architecture. Added validation evidence and an ordered phase tracker. | Resolve billing exposure for the dry run and obtain MEGA's response. |
| 5 December 2026 | [Phase 5 scaffold](plans/2026-12-05-app-scaffold.md) passed locked installation, PostgreSQL migrations, seven tests and loopback HTTP checks from a clean export. | Private owner setup and access. Cloud and MEGA gates remain open. |
| 6 December 2026 | Prepared the [baseline PR CI and QA plan](plans/2026-12-06-baseline-pr-ci-qa.md) for owner review. | Approve the baseline plan, then verify its checks before starting the private owner-access feature. |
| 6 December 2026 | [Phase 5 CI baseline](plans/2026-12-06-baseline-pr-ci-qa.md) passed local QA, image migration and scanner checks. | Owner requested local verification only. Hosted red/green runs and merge protection remain pending. |
| 6 December 2026 | [Private owner setup and access (F-01)](plans/2026-12-05-private-owner-access.md) merged to `main` via PR #3 (`3d4a103`) with all 53 tests and hosted GitHub Actions `PR baseline` green. | Plan and implement F-02 (Linked MEGA account management with simulated MEGA). Cloud and MEGA gates (Phase 4) remain open. |
| 6 December 2026 | Prepared the [F-02 linked MEGA account management plan](plans/2026-12-06-linked-mega-account-management.md) for owner review; owner approved expanding personal scope to multiple linked MEGA accounts (P-01 folded into F-02) for broader simulated testing. | Confirm remaining F-02 plan decisions and start implementation on a feature branch. Cloud and MEGA gates (Phase 4) remain open. |
| 6 December 2026 | [Linked MEGA account management (F-02)](plans/2026-12-06-linked-mega-account-management.md) merged to `main` via PR #4 (`38ed3fc`) with 137 passing tests (including Playwright Chromium) and green hosted GitHub Actions `PR baseline`. | Plan and implement F-03 (MEGA account verification with simulated MEGA). Cloud and MEGA gates (Phase 4) remain open. |
| 7 December 2026 | Implemented and locally verified [MEGA account verification (F-03)](plans/2026-12-07-mega-account-verification.md) on `feat/mega-account-verification` (271 passing tests incl. 4 Chromium suites, `ruff`, `mypy`, `check --deploy`, isolated worker + negative `E003` checks, `pip-audit`, Gitleaks, and Alpine `Dockerfile` web/worker/Trivy clean). | Push branch, open PR, confirm hosted GitHub Actions `PR baseline`, merge to `main`, and mark F-03 plan **Done**. Cloud and MEGA gates (Phase 4) remain open. |
| 7 December 2026 | [MEGA account verification (F-03)](plans/2026-12-07-mega-account-verification.md) merged to `main` via PR #5 (`d491575`) with 271 passing tests and green hosted GitHub Actions `PR baseline`; F-03 plan marked **Done**. Prepared the [Monthly schedule (F-06)](plans/2026-12-07-monthly-schedule.md) implementation plan for owner review. | Confirm F-06 plan decisions and start implementation on a feature branch. Cloud and MEGA gates (Phase 4) remain open. |
| 7 December 2026 | Implemented and locally verified [Monthly schedule (F-06)](plans/2026-12-07-monthly-schedule.md) on `feat/monthly-schedule` (424 passing tests incl. 5 Chromium suites, `ruff`, `mypy`, `check --deploy`, isolated worker + negative `E003`/`E004` checks, PG17 migrations/rollback, `pip-audit`, Gitleaks, and Alpine `Dockerfile` build/PG17/`zoneinfo`/Trivy clean; whole-branch review and scoped re-review approved). | Push branch, open PR, confirm hosted GitHub Actions `PR baseline`, merge to `main`, and mark F-06 plan **Done**. Cloud and MEGA gates (Phase 4) remain open. |
| 7 December 2026 | Recorded the owner's explicit risk waiver for [V-03](VALIDATION.md#v-03--mega-permission-and-inactivity-credit) in [PILLAR.md](PILLAR.md), [VALIDATION.md](VALIDATION.md), [ROADMAP.md](ROADMAP.md), and [AGENTS.md](../AGENTS.md) (marked **Waived by owner (unverified)**, not completed). | Complete remaining Phase 5 simulated features (F-04, F-05, F-07) and resolve Phase 4 cloud dry-run/cost gates (V-01, V-02) before Phase 6 live MEGA integration. |
| 7 December 2026 | [Monthly schedule (F-06)](plans/2026-12-07-monthly-schedule.md) merged to `main` via PR #6 (`0b24de3`, 424 passing tests) and marked **Done**. Prepared the [Scheduled MEGA sign-in and sign-out (F-04)](plans/2026-12-07-scheduled-mega-runs.md) implementation plan for owner review. | Confirm F-04 plan decisions (overdue cutoff, pause behavior, docs commit/branch handling, execution approach) and start F-04 implementation on a feature branch. Phase 4 cloud gates (V-01, V-02) remain open; V-03 waived by owner (unverified). |

When a phase changes, update its status and add a dated progress entry linking to the deliverable or validation evidence. Record blockers where they affect the timeline. Update the governing document before promoting a scope change into an active phase.
