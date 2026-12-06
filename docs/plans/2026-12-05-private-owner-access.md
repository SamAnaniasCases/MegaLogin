# Private owner access implementation plan

- **Roadmap phase** [5. Personal app with simulated MEGA](../ROADMAP.md#phase-timeline)
- **Status** Done
- **Created** 2026-12-05
- **Last updated** 2026-12-06
- **Completed** 2026-12-06

**Goal** Let the owner create one website identity privately via the local console, sign in, open the owner-only dashboard, change their website password, and sign out—while keeping public registration closed, live MEGA disabled, and all PR CI checks green.

**Architecture** Keep the scaffold's Django user and database session tables. Add a `megalogin.accounts` app with a database-enforced singleton `Owner` record pointing to one Django user and a database-backed login throttle table. A trusted local management command (`bootstrap_owner`) creates the user and `Owner` record atomically. Server-rendered Django views and forms enforce active owner membership, CSRF, cache prevention, sign-in throttling, and server-side idle/absolute session deadlines.

**Tech stack** Python 3.13, uv, Django 5.2, PostgreSQL 17, Argon2id via `argon2-cffi`, server-rendered templates, vendored Bootstrap 5.3.8 CSS, pytest-django, Playwright Chromium, Ruff, mypy, and the GitHub Actions PR CI baseline.

**Spec and evidence** [F-01 private website account](../FEATURES.md#f-01--private-website-account), [single-owner foundation](../PILLAR.md), [security and privacy defaults](../TECH.md#5-security-and-privacy), [open validation gates](../VALIDATION.md), [verified scaffold](2026-12-05-app-scaffold.md), and [baseline PR CI and QA](2026-12-06-baseline-pr-ci-qa.md).

## Scope and constraints

- **Single website owner, independent of MEGA.** Trusted local setup creates one website account with a fixed username chosen at setup and a changeable password. Use synthetic credentials generated at test time. Keep public registration closed (`/signup/` returns `404`) and expose no HTTP setup endpoint.
- **Owner-only dashboard and live-disabled boundary.** Offer a sign-in link from the public home page `/` (keeping `/` form-free). The private dashboard `/dashboard/` shows the signed-in state, password-change and sign-out controls, and the existing `Live automation is disabled` notice. Linked MEGA accounts, history, and scheduling follow in separate milestones.
- **Expected behavior by actor class:**
  - **Website owner** (active user bound to the singleton `Owner` record): can sign in at `/login/`, view `/dashboard/`, change password at `/password/change/` (requiring current password), and sign out via `POST /logout/`.
  - **Anonymous visitor** (unauthenticated or expired session): can view `/` (`200`) and `/login/` (`200`). `GET` or `POST` to `/dashboard/` or `/password/change/` redirects (`302`) to `/login/` with no private content in the response body. `POST /logout/` (with valid CSRF) redirects (`302`) to `/login/`. `GET` or `POST` `/signup/` returns `404`.
  - **Authenticated non-owner** (any active Django user—including a superuser—not bound to the singleton `Owner` record, or an inactive owner): receives `403 Forbidden` with a generic message and no private data on `GET` or `POST` to `/dashboard/` and `/password/change/`. Attempting to sign in at `/login/` as a non-owner fails with the same generic invalid-credentials message as an unknown user and establishes no session.
  - **Attempt to create a second owner:** no HTTP setup or sign-up route exists. Running `bootstrap_owner` when an owner already exists—or concurrently across separate database connections—refuses creation, rolls back the losing transaction, and leaves the existing owner and user intact.
- **Disposable PostgreSQL 17 and synthetic data.** All automated tests and CI jobs use disposable PostgreSQL 17 databases and synthetic credentials. Keep live MEGA disabled with zero external MEGA calls.
- **Out of scope for this milestone.** Cloud provisioning, staging, deployment, and rollback exercises require a separately approved session (V-01 through V-03 remain open). Owner-access recovery remains a separate pre-release decision.

## Dependencies and blockers

- **Baseline `main` (`36e6d1c`).** Builds on the merged scaffold (PR #1) and working GitHub Actions PR CI baseline (PR #2). Owner access is the first feature PR to run through **Scaffold QA**, **Dependency audit**, **Secret scan**, **Image migration and scan**, and **PR baseline**.
- **Existing migrations and data.** Retain existing Django migrations and data. An existing Django user, including a superuser, must never become the owner implicitly. Resolve a setup username collision by asking the operator to choose another username.
- **Alpine container compatibility.** Adding `argon2-cffi` must stay compatible with the locked Alpine 3.13 `Dockerfile` build, `pip-audit`, and Trivy image scan.
- **Approval gate.** Owner review and approval of this plan starts implementation on a short-lived feature branch.

## Scaffold and Chromium assertion changes vs preserved checks

### Assertions that change when owner access becomes available

| Location | Previous scaffold assertion | Updated owner-access assertion |
| --- | --- | --- |
| `tests/test_scaffold.py::test_private_dashboard_is_closed` | `GET /dashboard/` returns `403`. | Anonymous `GET /dashboard/` returns `302` with `Location: /login/` and no private dashboard text in the response body. |
| `tests/browser/test_public_scaffold.py::test_public_scaffold_in_chromium` | Navigating to `/dashboard/` returns `403`. | Navigating to `/dashboard/` while signed out redirects to `/login/`, renders the sign-in form, and shows no private dashboard content. |
| `README.md` loopback HTTP smoke check | `curl.exe` asserts `/dashboard/` returns `403`. | Asserts `/dashboard/` returns `302` to `/login/` without leaking private content. |

### Scaffold, Chromium, and privacy checks that must continue to pass

- `test_public_page`: `GET /` returns `200`, displays `"MegaLogin"`, `"Signed out"`, and `"Live automation is disabled"`, references `/static/vendor/bootstrap/bootstrap.min.css`, and contains no `<form` (only a link to `/login/`).
- `test_bootstrap_is_vendored`: Bootstrap `v5.3.8` CSS remains vendored locally; Chromium enforces zero external requests (`assert not blocked_requests`) and `text/css` `200` response.
- `test_no_registration`: `/signup/` continues to return `404` in both Django test client and Chromium.
- `test_postgres_major_version`: Test database remains PostgreSQL 17 (`server_version_num // 10000 == 17`).
- `test_missing_configuration`: Missing `DJANGO_SECRET_KEY` or `POSTGRES_PASSWORD` fails `manage.py check` without leaking the other secret in stderr.
- **Privacy and security invariants:** `Cache-Control: no-store` on private responses; CSRF enforcement on all state-changing `POST` routes; fixed internal post-login destination (`/dashboard/`); zero credentials, password hashes, or session IDs in logs, URLs, error pages, `localStorage`/`sessionStorage`, or CI artifacts; `manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy` passes with zero warnings; live MEGA remains disabled.

## Files and responsibilities

| Path | Change | Responsibility |
| --- | --- | --- |
| `src/megalogin/accounts/{__init__.py,apps.py,models.py,migrations/__init__.py,migrations/0001_initial.py,migrations/0002_loginthrottle.py}` | Create | Singleton `Owner` binding (`id = 1` check constraint + `OneToOneField` to user) and database-backed `LoginThrottle` state. |
| `src/megalogin/accounts/management/{__init__.py,commands/__init__.py,commands/bootstrap_owner.py}` | Create | Trusted interactive local setup, password validation, and atomic owner creation. |
| `src/megalogin/accounts/{forms.py,views.py,urls.py,middleware.py,throttling.py}` | Create | Owner-only routes, authentication/password forms, sign-in rate limits, and server-side idle/absolute session deadlines. |
| `src/megalogin/config/{settings.py,urls.py}`, `pyproject.toml`, `uv.lock` | Modify | Install `megalogin.accounts` and `argon2-cffi`; configure database sessions, auth/session middleware, template context processors, Argon2id-first password hashers, password validators, cookie flags, and routes. |
| `src/megalogin/templates/home.html`, `src/megalogin/templates/accounts/{login,dashboard,password_change}.html` | Modify / create | Public entry page with sign-in link, accessible server-rendered forms, and private dashboard shell. |
| `tests/{test_owner_setup,test_owner_access,test_owner_sessions}.py`, `tests/test_scaffold.py` | Create / modify | Unit, PostgreSQL 17 integration, authorization, session, throttle, and updated scaffold regression tests. |
| `tests/browser/test_public_scaffold.py`, `tests/browser/test_owner_journey.py` | Modify / create | Updated anonymous Chromium smoke check and full owner browser journey (sign-in, dashboard, password change, sign-out, keyboard/labels, zero browser storage). |
| `README.md`, this plan, and [ROADMAP.md](../ROADMAP.md) | Modify | Local bootstrap/smoke instructions, recorded verification evidence, and milestone progress log. |

## Review focus

- **Concurrent setup race:** Concurrent `bootstrap_owner` transactions on separate PostgreSQL connections must leave exactly one `Owner` and one newly created user; the losing transaction rolls back cleanly and preserves the original owner and password.
- **Non-owner isolation:** Anonymous, expired, inactive, and unrelated authenticated users (including a Django superuser not linked to `Owner`) cannot view private content or submit account changes. Non-owner sign-in attempts return the same generic failure as unknown usernames.
- **CSRF, cache, and redirect safety:** Reject `POST` state changes without valid CSRF tokens. Serve private responses with `Cache-Control: no-store`. Always redirect post-login to the fixed internal `/dashboard/` destination (never honor untrusted `next` URLs).
- **Session deadlines and throttling boundaries:** Exercise 30-minute idle and 12-hour absolute deadlines independently without sleeping (including exact boundary behavior). Throttling recovers after the 10-minute cooldown, does not extend cooldown on blocked retries, stores only keyed digests, and prunes stale records.
- **Zero secret leakage and container compatibility:** Keep passwords and session IDs out of logs, URLs, error pages, browser storage, and CI artifacts. Verify `argon2-cffi` builds and migrates cleanly inside the Alpine `Dockerfile` and passes `pip-audit`, `gitleaks`, and `Trivy`.

## Tasks

### Task 1 · Bootstrap one owner from the local console

**Files** `src/megalogin/accounts/{__init__.py,apps.py,models.py,migrations/__init__.py,migrations/0001_initial.py}`, `src/megalogin/accounts/management/{__init__.py,commands/__init__.py,commands/bootstrap_owner.py}`, `src/megalogin/config/settings.py`, `pyproject.toml`, `uv.lock`, and `tests/test_owner_setup.py`.

**Interfaces** `uv run --locked python manage.py bootstrap_owner` prompts interactively for username and a hidden password with confirmation. Expose no password CLI argument and no HTTP setup route.

- [x] Write failing tests in `tests/test_owner_setup.py` covering successful creation, weak or mismatched passwords, an occupied username (including an existing superuser who must not become owner), repeat setup refusal, and competing PostgreSQL transactions. Assert a normal active non-staff/non-superuser account, Argon2id password hash prefix (`argon2$`), exactly one `Owner` row (`pk=1`), and rollback of the losing transaction.
- [x] Add `argon2-cffi` to `pyproject.toml` and refresh `uv.lock`. Register `megalogin.accounts`, configure `PASSWORD_HASHERS` with `Argon2PasswordHasher` first, and enable Django `AUTH_PASSWORD_VALIDATORS`. Implement `Owner` with fixed primary key `1`, a database `CheckConstraint` (`id=1`), and a `OneToOneField` to `AUTH_USER_MODEL`. Implement `bootstrap_owner` in a single atomic transaction using the operator's trusted local shell as setup authority.
- [x] Run `uv run --locked pytest -q tests/test_owner_setup.py`, `uv run --locked ruff format --check .`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`. Apply migrations both to an empty PostgreSQL 17 database and to an existing scaffold database with the original auth migrations already applied.

**Evidence** 2026-12-06 (`82a8087`). Locked `argon2-cffi==25.1.0` (`argon2-cffi-bindings==26.2.0`). `pytest -q tests/test_owner_setup.py tests/test_scaffold.py`: 18 passed (PostgreSQL 17, including concurrent setup race). Fresh and scaffold-upgrade migrations (`migrate --noinput`, `migrate accounts zero --noinput`, `migrate --noinput`), `ruff`, `mypy`, `manage.py check`, and `makemigrations --check` passed. Independent task review approved.

### Task 2 · Sign in, use the dashboard, change password, and sign out

**Files** `src/megalogin/accounts/{forms.py,views.py,urls.py}`, `src/megalogin/config/{settings.py,urls.py}`, `src/megalogin/templates/home.html`, `src/megalogin/templates/accounts/{login,dashboard,password_change}.html`, `tests/test_owner_access.py`, and `tests/test_scaffold.py`.

**Interfaces** `GET /`, `GET/POST /login/`, `GET /dashboard/`, `GET/POST /password/change/`, `POST /logout/`. Successful login redirects to fixed `/dashboard/`. Anonymous `/dashboard/` and `/password/change/` redirect (`302`) to `/login/`. Authenticated non-owners receive `403`. `/signup/` stays `404`.

- [x] Write failing tests in `tests/test_owner_access.py` for valid and invalid sign-in, non-owner sign-in rejection with generic error, anonymous redirect (`302` to `/login/` with no private body), authenticated non-owner `403` on `GET`/`POST` `/dashboard/` and `/password/change/`, access revoked after `POST /logout/`, CSRF rejection on `POST` routes, password change with correct and incorrect current password, other-session invalidation on password change, `Cache-Control: no-store` on private responses, and fixed post-login destination (ignoring `?next=https://example.com`). Update `tests/test_scaffold.py::test_private_dashboard_is_closed` for the login redirect contract while keeping all other scaffold assertions intact.
- [x] Enable `SessionMiddleware`, `AuthenticationMiddleware`, and template context processors in `settings.py`; configure `LOGIN_URL = "/login/"`, `SESSION_COOKIE_HTTPONLY = True`, and `SESSION_COOKIE_SAMESITE = "Lax"`. Implement owner-only views and forms using Django database sessions, CSRF protection, `update_session_auth_hash` (preserving current session while invalidating other owner sessions), generic sign-in errors, and `Cache-Control: no-store` headers. Add the sign-in link to `home.html` (no `<form` on `/`) and accessible templates with explicit labels and error summaries.
- [x] Run `uv run --locked pytest -q tests/test_owner_access.py tests/test_scaffold.py`, `uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`.

**Evidence** 2026-12-06 (`05bd7d4`). `pytest -q tests/test_owner_access.py tests/test_scaffold.py tests/test_owner_setup.py`: 42 passed. `ruff`, `mypy`, `manage.py check`, `manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`, and `makemigrations --check` passed with zero warnings. Independent task review approved.

### Task 3 · Enforce session/sign-in limits, Chromium journey, and PR CI verification

**Files** `src/megalogin/accounts/{models.py,middleware.py,throttling.py,views.py}`, `src/megalogin/config/settings.py`, `tests/test_owner_sessions.py`, `tests/browser/test_public_scaffold.py`, `tests/browser/test_owner_journey.py`, `README.md`, this plan, and `docs/ROADMAP.md`.

**Interfaces** Server-enforced 30-minute idle and 12-hour absolute session deadlines. Sign-in throttling: 5 failed attempts per account or source within a 10-minute window triggers a 10-minute cooldown; blocked attempts do not extend the cooldown; direct peer address used for loopback deployment; keyed HMAC digests stored for throttle identifiers with bounded pruning.

- [x] Write failing tests in `tests/test_owner_sessions.py` for idle (30 min) and absolute (12 h) boundaries without sleeping, session key rotation on login, database session deletion on logout, throttle cooldown across new browser sessions, concurrent failed attempts, unknown usernames, cooldown recovery, stale bucket cleanup, keyed-digest storage (no raw username/IP persisted), and secret-canary checks confirming passwords and session IDs never appear in logs, error responses, or URLs.
- [x] Implement server-side session deadline middleware and database-backed throttling with minimal allowlisted security event codes (`INFO`/`WARNING`, no credentials or session IDs).
- [x] Update `tests/browser/test_public_scaffold.py` for the anonymous `/dashboard/` -> `/login/` redirect while keeping vendored CSS, signed-out/live-disabled copy, `/signup/` `404`, and zero external requests intact. Add `tests/browser/test_owner_journey.py` to exercise the full Chromium journey (anonymous redirect, invalid login, valid login, dashboard visibility, keyboard-navigable password change, sign-out, old password rejected, new password accepted, and empty `localStorage`/`sessionStorage`).
- [x] Update `README.md` with `bootstrap_owner` and the revised loopback HTTP smoke check. Run the full local and PR CI verification suite against disposable PostgreSQL 17 and verify all four GitHub Actions jobs (**Scaffold QA**, **Dependency audit**, **Secret scan**, **Image migration and scan**) plus **PR baseline** pass on the feature PR:

```powershell
uv sync --locked
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked mypy src manage.py
docker compose up --wait -d db
uv run --locked python manage.py migrate --noinput
uv run --locked python manage.py makemigrations --check --dry-run
uv run --locked python manage.py check
uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy
uv run --locked pytest -q
```

**Evidence** 2026-12-06 (`00b6a64`, `68ef1a8`, `83f9a12`, merged to `main` via PR #3 at `3d4a103`). Local verification against disposable PostgreSQL 17: `ruff format --check .` (39 files), `ruff check .`, `mypy src manage.py` (21 files), `manage.py check`, `manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`, `makemigrations --check --dry-run`, and full `pytest -q` (53 passed, including both Playwright Chromium suites) all passed with zero warnings. `pip-audit --strict --no-deps --disable-pip` found zero vulnerabilities. Alpine 3.13 `Dockerfile` image (`sha256:0c0dfcd3a1e5b56d36189fddbe286a0205580a37e933986222df6df8b3487ee1`) built cleanly with `argon2-cffi==25.1.0` and applied all migrations (`accounts.0001_initial`, `accounts.0002_loginthrottle`) to a fresh empty PostgreSQL 17 container. Hosted GitHub Actions PR baseline passed all checks on `83f9a12` and PR #3 merged to `main` at `3d4a103`.

## Acceptance criteria and verification map

| Acceptance criterion | Verification step |
| --- | --- |
| **AC-1 · Private single-owner setup.** Trusted local console creates one active owner with Argon2id hashing; second setup (sequential or concurrent) is refused and leaves the original owner intact; fresh and scaffold-upgrade migrations pass on PostgreSQL 17. | `uv run --locked pytest -q tests/test_owner_setup.py`, fresh + upgrade `manage.py migrate --noinput` on PostgreSQL 17, and repeat `bootstrap_owner` refusal check. |
| **AC-2 · Owner browser journey.** Owner signs in, accesses `/dashboard/`, changes password (requiring current password, preserving current session, invalidating other sessions), signs out, and can sign back in only with the new password. | `uv run --locked pytest -q tests/test_owner_access.py tests/browser/test_owner_journey.py`. |
| **AC-3 · Anonymous and non-owner isolation.** Anonymous visitors are redirected (`302`) from `/dashboard/` and `/password/change/` to `/login/` with no private content; authenticated non-owners (including superusers) receive `403`; public `/signup/` stays `404`. | `uv run --locked pytest -q tests/test_owner_access.py tests/test_scaffold.py tests/browser/test_public_scaffold.py`. |
| **AC-4 · Session, CSRF, cache, and throttling controls.** CSRF enforced on all `POST`s; `Cache-Control: no-store` on private pages; fixed post-login redirect; session rotation on login and deletion on logout; 30-min idle and 12-h absolute expiry; 5/10-min throttle with 10-min non-extending cooldown. | `uv run --locked pytest -q tests/test_owner_access.py tests/test_owner_sessions.py`. |
| **AC-5 · Privacy, zero-leakage, and live-MEGA-disabled invariants.** No credentials or session IDs in logs, URLs, error pages, browser storage, or artifacts; zero external browser requests; live MEGA remains disabled; `check --deploy` has zero warnings. | `tests/test_scaffold.py`, `tests/test_owner_sessions.py`, `tests/browser/test_public_scaffold.py`, `tests/browser/test_owner_journey.py`, and `manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`. |
| **AC-6 · PR CI baseline green.** All four PR jobs (**Scaffold QA**, **Dependency audit**, **Secret scan**, **Image migration and scan**) and **PR baseline** pass on the feature PR using disposable PostgreSQL 17 and synthetic data; results are recorded in this plan and `docs/ROADMAP.md`. | Local `scripts/ci/{qa,secrets,image}.sh` + `pip-audit` and hosted GitHub Actions PR run on the owner-access branch. |

- [x] AC-1 verified and recorded.
- [x] AC-2 verified and recorded.
- [x] AC-3 verified and recorded.
- [x] AC-4 verified and recorded.
- [x] AC-5 verified and recorded.
- [x] AC-6 verified and recorded (local QA, `pip-audit`, Alpine container migration, and hosted GitHub Actions `PR baseline` all green on `83f9a12`; merged via PR #3 at `3d4a103`).

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-05 | Plan drafted | Scaffold baseline committed at `fcef877`. Owner-access tasks and checks await implementation. | Owner review. |
| 2026-12-06 | Plan updated for PR CI baseline | Aligned dependencies with `main` (`36e6d1c`), specified actor-class behaviors, mapped ACs to verification steps, and documented scaffold/Chromium assertion changes vs preserved privacy checks. | Owner review and decision confirmation before implementation. |
| 2026-12-06 | Tasks 1–3 implemented and locally verified | 53 pytest + Chromium tests, `ruff`, `mypy`, `check --deploy`, `pip-audit`, and Alpine image migration passed against disposable PostgreSQL 17; per-task and whole-branch reviews completed. | Push branch `feat/private-owner-access`, open PR, and confirm hosted GitHub Actions `PR baseline` passes (AC-6). |
| 2026-12-06 | PR #3 merged to `main` (`3d4a103`) | Hosted GitHub Actions `PR baseline` passed on `83f9a12`, manual loopback browser preview verified, and F-01 merged to `main`. | Plan next Phase 5 milestone: F-02 (Linked MEGA account management with simulated MEGA). |
