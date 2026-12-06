# Baseline pull-request CI and QA implementation plan

- **Roadmap phase** [5. Personal app with simulated MEGA](../ROADMAP.md#phase-timeline)
- **Status** In progress · local implementation approved on 2026-12-06
- **Created** 2026-12-06
- **Last updated** 2026-12-06
- **Completed** Pending verification

**Goal** Give every pull request to `main` a repeatable check of the scaffold and a clear merge decision. The first feature to use the checks will be [private owner access (F-01)](2026-12-05-private-owner-access.md).

**Architecture** Run GitHub Actions on a fresh Linux runner with a disposable PostgreSQL 17 service. Exercise the application over loopback. Build and scan a Linux image locally within the job.

**Tech stack** Python 3.13, uv, Django 5.2, pytest-django, Ruff, mypy, Playwright Chromium, Docker, pip-audit, Gitleaks and Trivy.

**Spec and evidence** [TECH §12, PR and merge requirements](../TECH.md#12-cicd-pipeline), [TECH §9, QA](../TECH.md#9-testing-and-quality-assurance), [F-01](../FEATURES.md#f-01--private-website-account), [foundation](../PILLAR.md) and [validation gates](../VALIDATION.md). On 5 December a clean scaffold export passed locked installation, fresh migrations, Django checks and seven pytest cases. HTTP checks verified the public page, local CSS and closed dashboard. [Scaffold verification record](2026-12-05-app-scaffold.md)

## Scope and constraints

- Generate ephemeral Django and database values for each run. Use synthetic data and keep live MEGA disabled. The scaffold has no provider call. Future provider scenarios must use a fake adapter.
- Limit this milestone to PR checks and merge review. Cloud provisioning, staging, deployment and rollback exercises require a separately approved session. V-01 through V-03 remain open.

## Dependencies and blockers

- The owner approved implementation and requested local verification only. Before any future hosted run, confirm Actions availability, private-repository runner allowance and required-check controls before starting hosted runs. If a control requires paid access, record the gap and use the owner's documented merge checklist pending a decision. Record actual enforcement separately.
- Owner access stays queued under its own plan. Its PR will extend the browser and authorization assertions for the approved behavior.

## Files and responsibilities

| Path | Responsibility |
| --- | --- |
| `.github/workflows/pr-ci.yml` | PR trigger, disposable services, named checks and redacted results. |
| `pyproject.toml`, `uv.lock` | Lock Python QA tools and configure linting, typing and test discovery. |
| `src/megalogin/config/ci_deploy.py` | Import scaffold settings and apply the HTTPS, cookie and HSTS settings for the deploy check only. |
| `tests/test_scaffold.py`, `tests/browser/test_public_scaffold.py` | Preserve the seven existing cases and add browser smoke coverage. |
| `Dockerfile`, `.dockerignore` | Build a local Linux application image from the runtime lock and tracked application inputs. |
| `README.md`, this plan, [roadmap](../ROADMAP.md) | Local reproduction instructions, merge checklist, dated results and milestone status. |

## Review focus

Check for stale locks, accidental use of a persistent database, browser tests that miss a failed stylesheet request, scans that report success after an error, and critical jobs skipped on a PR. Tasks 1–4 give each failure an observable result.

## Tasks

### Task 1 · Reproduce scaffold and static checks on a PR

- [x] Create a `pull_request` workflow targeting `main`, with read-only contents permission, no repository secrets, no persisted checkout credentials and third-party actions pinned to reviewed full commit SHAs. Run on documentation-only PRs as well.
- [x] Add locked QA dependencies and configure Ruff and mypy. Run `uv sync --locked`, `uv run --locked ruff format --check .`, `uv run --locked ruff check .` and `uv run --locked mypy src manage.py`. Verify a manifest change that needs a lock update fails the sync step.
- [x] Start a healthy, per-job PostgreSQL 17 service at the scaffold's loopback port 55432 with database and role `megalogin` and a disposable password shared with Django. Give the role permission to create the pytest database. Use runner-local storage with no reused volume.
- [x] Run each command with `uv run --locked`: `python manage.py check`, `python manage.py makemigrations --check --dry-run`, `python manage.py migrate --noinput`, `python manage.py migrate --check` and `pytest -q tests/test_scaffold.py`. Verify seven passes, including SQL confirmation of PostgreSQL 17 and both missing-setting redaction cases. Keep whole-suite discovery enabled for future feature tests in the final workflow.
- [x] Run `uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy` with a generated high-entropy key and safe CI settings. Require zero warnings without silencing checks. Retain ordinary loopback settings for HTTP tests.

**Evidence** 2026-12-06, working tree based on `fcef877`. The local QA script passed locked sync, Ruff formatting and linting, mypy (seven source files), migration drift and pending-migration checks, and fresh migrations. Django reported zero issues for both configurations. The SQL regression confirmed PostgreSQL major version 17. Adding a dependency to a temporary manifest made locked sync exit nonzero. Actionlint 1.7.7 passed on the workflow. Hosted execution is pending.

### Task 2 · Exercise the running site in Chromium

- [x] Use pytest-django’s `live_server` against the disposable PostgreSQL test database. Its fixture starts Django on an available loopback port, serves static files and stops the server on teardown. The QA job timeout bounds the suite.
- [x] Install the locked Playwright Chromium revision. In the browser test, restrict page requests to loopback and verify the home page returns 200, displays the signed-out and live-disabled text, and loads the vendored Bootstrap CSS with HTTP 200 and a CSS content type. Verify anonymous dashboard access returns 403 and signup returns 404.
- [x] Run `uv run --locked pytest -q` with the server ready. Verify the seven scaffold cases and the new browser case are collected. Temporarily break the CSS path in a disposable checkout and confirm the browser assertion fails. Restore it and repeat.

**Evidence** 2026-12-06. The seven scaffold cases and one Chromium case passed. Temporarily changing the link to a missing stylesheet made the browser assertion time out waiting for the expected CSS response. Restoring the template returned eight passes. A subsequent run of `bash scripts/ci/qa.sh` under Git Bash and Docker Desktop passed all eight in 7.85 seconds. The suite records no browser captures.

### Task 3 · Build and scan the PR candidate

- [x] Build the Linux candidate with `docker build --iidfile` and use the resulting image ID throughout. Exclude local configuration, Git history, environments and database state from the build context. Install locked runtime dependencies. Run the built image's `python manage.py migrate --noinput` against a second empty disposable PostgreSQL 17 database using the scaffold's expected connection settings. Record the local image ID.
- [x] Audit locked Python packages with pip-audit, scan PR commits and the candidate tree with redacted Gitleaks output, and scan the same local image ID for vulnerabilities with Trivy. Pin scanner versions. Require scanner errors and findings to fail their checks. Any vulnerability exception needs an owner-reviewed advisory ID, rationale, scope and expiry.
- [x] Verify failure propagation with a harmless synthetic secret-scanner fixture in a disposable checkout and a deliberate scanner input error. Discard fixtures after verification. Keep the image on the runner and omit registry credentials.

**Evidence** 2026-12-06. The initial Debian-based candidate migrated successfully but failed its image scan. The Alpine 3.24.4 candidate uses upgraded runtime packages and omits pip and its bootstrap wheel. Image `sha256:c8d6b51b128c602cb9bea84c48f3ef67b519f32e9f3ecd6d06f804a77799d41d` migrated a second empty PostgreSQL 17 database. The final pinned Trivy 0.77.0 scan reported zero findings across the OS and five Python packages. pip-audit 2.10.1 found no known vulnerabilities in the locked requirements on Windows and in a disposable Linux Python 3.13 container. Gitleaks 8.24.3 found no leaks in the candidate tree or the scanned history in a temporary standalone clone. It rejected both a synthetic canary and an invalid commit range. No exceptions were added.

### Task 4 · Verify the merge decision and owner-access handoff

- [ ] Make a stable `PR baseline` status depend on every critical job and evaluate failure, cancellation and skipped dependencies as blocking. Configure it as required on `main` if available. Document the exact check names and local reproduction steps in the README.
- [ ] On a verification PR, demonstrate a harmless failing assertion blocks the status, then remove it and verify the green run on the corrected commit. Inspect permissions and logs. Archive only a sanitized summary of check names, counts and results for seven days. Exclude browser traces, screenshots, server logs, environment dumps and database contents.
- [ ] Record both run links and revisions, merge enforcement or its gap, and the artifact inspection below. Update Phase 5 only for verified results. Carry the baseline into the owner-access PR, where route expectations can change alongside tests for the approved sign-in and session flows.

**Evidence** 2026-12-06. Local evaluation of the workflow’s aggregate expression passed for four successes and failed for each tested failure, skip and cancellation. Actionlint passed. The artifact upload is configured for a single summary file with seven-day retention. The owner requested local verification only. Hosted run links, uploaded artifact inspection and required-check enforcement remain pending.

## Acceptance criteria

- [ ] A clean PR run passes locked static checks, deploy checks, fresh migrations, the scaffold regressions, browser smoke and all three scans.
- [ ] The locally built Linux image applies migrations on an empty database. Runner teardown discards databases and image.
- [ ] A failing critical check blocks the baseline status. Merge review and evidence retention follow Task 4, with any host enforcement gap recorded.
- [x] Verification uses synthetic inputs throughout. The owner-access feature remains first in the queue, with cloud and live-provider gates tracked separately.

## Progress log

| Date | Milestone | Outcome and evidence | Next step |
| --- | --- | --- | --- |
| 2026-12-06 | Plan prepared | Mapped TECH §12 PR and merge checks to the verified scaffold. Implementation and PR run evidence are pending. | Owner review before implementation. |
| 2026-12-06 | Local implementation and QA | Verified scaffold, browser, scanner and aggregate failure paths. Recorded the image remediation above. | Hosted verification deferred by owner. Private owner access stays queued. |
