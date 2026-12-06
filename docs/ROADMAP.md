# MegaLogin roadmap

Last updated on **6 December 2026**. This is the project timeline and progress tracker. Phases show dependency order. Add target dates when the owner has agreed to them and record actual completion dates when evidence is available.

Use the [implementation plan template](plans/README.md) for work within each phase. Link active and completed plans from the relevant phase row. Keep task checklists and verification evidence in the plan file, and record milestone status here.

## Phase timeline

| Phase | Status | Progress and remaining work | Completion evidence |
| --- | --- | --- | --- |
| 1. Project foundation | Done | Defined the preservation goal, private scope, limits, and decision rules. | [PILLAR.md](PILLAR.md) |
| 2. Functional scope | Done | Defined the seven baseline features. Additional personally owned accounts and friend invitations remain proposals. | [FEATURES.md](FEATURES.md) |
| 3. Technical blueprint | Done | Chose a proposed cloud design with on-demand jobs because the owner has no always-on equipment. Identified security, cost, and MEGA assumptions to validate. | [TECH.md](TECH.md) |
| 4. Feasibility validation | In progress | Checked provider capabilities and modeled the initial free-tier workload. Cloud dry run, final cost review, and MEGA confirmation remain open. | [VALIDATION.md](VALIDATION.md) records the separate gates and evidence. |
| 5. Personal app with simulated MEGA | In progress | [Baseline pull-request CI and QA](plans/2026-12-06-baseline-pr-ci-qa.md) is implemented in the Phase 5 worktree and locally verified. [Private owner setup and access](plans/2026-12-05-private-owner-access.md) is the first feature queued to use the checks, subject to its own plan approval. Simulated account and scheduling flows, history, and notices follow. | [Verified scaffold startup and smoke checks](plans/2026-12-05-app-scaffold.md). Eight local tests passed. Hosted PR verification and owner workflow tests are pending. |
| 6. MEGA integration and release checks | Waiting on MEGA | Use a permitted integration only after validation. Verify scoped sign-out, authentication and MFA behavior, secret handling, and safe recovery. Rehearse backup restore and alerts. | The MEGA gate, measured cost check, security and failure tests, and restore rehearsal have evidence. |
| 7. Private release and monitoring | Not started | Release for the single eligible owner account. Observe the first scheduled cycle, actual billing, and alert delivery. Keep the manual reminder until the service can be relied on. | First cycle and billing period reviewed, with service recovery instructions in place. |
| 8. Optional account expansion | Deferred | Consider more eligible accounts owned by the same user first. Evaluate friend invitations separately if MEGA permits revocable delegation. | Explicit scope approval and provider eligibility evidence for each proposed extension. |

## Current phase checklist

- [x] Verify the providers document an independent scheduler and database wake-on-connect.
- [x] Estimate the cloud worker and database use against published free allowances.
- [x] Check MEGA's public documentation and prepare a focused support question.
- [ ] Confirm the owner's billing boundary and select an isolated cloud dry-run setup.
- [ ] Run the idle, persistence, duplicate-trigger, missed-run, and partial-result checks with synthetic data.
- [ ] Measure usage and verify the full cost model, including backups and notices.
- [ ] Obtain and record MEGA's response on permission, inactivity credit, and how to verify the exact operation.

The hosting dry run and the MEGA policy inquiry can proceed independently. Continue using direct MEGA sign-in while the automation is unverified.

## Progress log

| Date | Progress | Next checkpoint |
| --- | --- | --- |
| 5 December 2026 | Recorded the existing foundation, feature scope, and cloud architecture. Added validation evidence and an ordered phase tracker. | Resolve billing exposure for the dry run and obtain MEGA's response. |
| 5 December 2026 | [Phase 5 scaffold](plans/2026-12-05-app-scaffold.md) passed locked installation, PostgreSQL migrations, seven tests and loopback HTTP checks from a clean export. | Private owner setup and access. Cloud and MEGA gates remain open. |
| 6 December 2026 | Prepared the [baseline PR CI and QA plan](plans/2026-12-06-baseline-pr-ci-qa.md) for owner review. | Approve the baseline plan, then verify its checks before starting the private owner-access feature. |
| 6 December 2026 | [Phase 5 CI baseline](plans/2026-12-06-baseline-pr-ci-qa.md) passed local QA, image migration and scanner checks. | Owner requested local verification only. Hosted red/green runs and merge protection remain pending. |
| 6 December 2026 | [Private owner setup and access (F-01)](plans/2026-12-05-private-owner-access.md) implemented on `feat/private-owner-access` and locally verified (53 pytest + Chromium tests, `ruff`, `mypy`, `check --deploy`, `pip-audit`, Alpine image migration on PostgreSQL 17). | Push branch and open PR to verify hosted GitHub Actions `PR baseline` (AC-6) before merging to `main`. |

When a phase changes, update its status and add a dated progress entry linking to the deliverable or validation evidence. Record blockers where they affect the timeline. Update the governing document before promoting a scope change into an active phase.
