# Private owner access implementation plan

- **Roadmap phase** [5. Personal app with simulated MEGA](../ROADMAP.md#phase-timeline)
- **Status** Not started
- **Created** 2026-12-05
- **Last updated** 2026-12-05
- **Completed** Pending verification

**Goal** Let the owner create one website identity privately, sign in, open the private dashboard, change their website password and sign out.

**Architecture** Keep the scaffold's Django user and database session tables. Add a singleton owner record pointing to one Django user. A trusted local management command creates the user and owner record in one transaction. Every private view checks active owner membership. Use Django's authentication and password forms for the browser flows.

**Tech stack** Python 3.13, Django 5.2, PostgreSQL 17, Argon2id via argon2-cffi, server-rendered templates, local Bootstrap CSS and pytest-django.

**Spec and evidence** [F-01 private website account](../FEATURES.md#f-01--private-website-account), [single-owner foundation](../PILLAR.md), [security and privacy defaults](../TECH.md#5-security-and-privacy), [open validation gates](../VALIDATION.md) and [verified scaffold](2026-12-05-app-scaffold.md).

## Scope and constraints

- Propose a fixed website username chosen at setup and a changeable password. Use synthetic credentials generated at test time. Keep the website identity independent of MEGA.
- Offer sign-in from the public home page. The private dashboard contains the signed-in state, password-change and sign-out controls, and the existing live-automation-disabled message. Account linking, history and scheduling follow in separate milestones.
- Local loopback development only. Keep the cloud dry run, live MEGA access and production release behind their existing gates. Owner recovery remains a separate decision before release.

## Dependencies and blockers

- Build on scaffold commit `fcef877`. Use its [startup prerequisites](../../README.md#run-the-local-scaffold) and an isolated local database for verification. Approval of this plan starts implementation.
- Retain existing Django migrations and data. An existing Django user, including a superuser, must never become the owner implicitly. Resolve a setup username collision by asking the operator to choose another username.

## Files and responsibilities

| Path | Change | Responsibility |
| --- | --- | --- |
| `src/megalogin/accounts/{__init__.py,models.py,migrations/__init__.py,migrations/0001_initial.py}` | Create | Singleton owner binding and database-backed login throttle state. |
| `src/megalogin/accounts/management/{__init__.py,commands/__init__.py,commands/bootstrap_owner.py}` | Create | Trusted interactive setup, validation and atomic creation. |
| `src/megalogin/accounts/{views.py,urls.py,middleware.py,throttling.py}` | Create | Owner-only routes, sign-in limits and session deadlines. |
| `src/megalogin/config/{settings.py,urls.py}`, `pyproject.toml`, `uv.lock` | Modify | Install app and Argon2, configure Django sessions, middleware, password validation and routes. |
| `src/megalogin/templates/home.html`, `src/megalogin/templates/accounts/{login,dashboard,password_change}.html` | Modify / create | Public entry link, accessible forms and private dashboard shell. |
| `tests/{test_owner_setup,test_owner_access,test_owner_sessions}.py`, `tests/test_scaffold.py` | Create / modify | Database, route, session and regression checks. |
| `README.md`, this plan and [ROADMAP.md](../ROADMAP.md) | Modify | Operator instructions, revised HTTP smoke check, results and milestone status. |

## Review focus

- Concurrent setup attempts on different database connections must leave one owner and one newly created user. A failed setup must preserve the original password and owner.
- Anonymous, expired, inactive and unrelated authenticated users cannot read private content or submit account changes. Keep password material and session identifiers out of logs, URLs, error pages and test artifacts.
- Reject state changes without valid CSRF protection. Serve private responses with cache prevention. Use an internal, fixed post-login destination.
- Exercise inactivity and absolute deadlines independently, including at the boundary. Throttling must recover after cooldown and have bounded storage.

## Tasks

### Task 1 · Bootstrap one owner from the local console

**Files** Account models, migration, management command, project settings, dependency files and `tests/test_owner_setup.py`.

**Interfaces** `uv run --locked python manage.py bootstrap_owner` prompts for username and a hidden password with confirmation. Expose no password argument or HTTP setup route.

- [ ] First test successful creation, weak or mismatched passwords, an occupied username, repeat setup and competing transactions. Assert a normal active user, Argon2id hashing, exactly one owner and rollback of the losing transaction.
- [ ] Enforce the singleton with a fixed primary key and database check constraint plus a unique user relation. Register Argon2 first and enable Django password validators. Use the operator's trusted local shell as setup authority.
- [ ] Run `uv run --locked pytest -q tests/test_owner_setup.py`. Apply the migration both to an empty database and to an existing scaffold database with the original auth migrations applied.

**Evidence** Pending.

### Task 2 · Sign in, use the dashboard, change password and sign out

**Files** Account views and URLs, project middleware settings and routes, templates, `tests/test_owner_access.py` and `tests/test_scaffold.py`.

**Interfaces** GET/POST `/login/`, GET `/dashboard/`, GET/POST `/password/change/`, POST `/logout/`. Successful login leads to the dashboard. Anonymous dashboard access redirects to sign-in, replacing the scaffold's temporary 403. Keep `/signup/` unavailable.

- [ ] Write route tests for valid and invalid login, access after logout, CSRF rejection, an unrelated user, and password change with correct and incorrect current passwords. Exercise both GET and POST on protected routes. Update the old dashboard expectation.
- [ ] Use Django's database sessions, CSRF middleware, owner check and password-change form. On successful change preserve the current session via Django's session update mechanism and invalidate other sessions. A failed change preserves the existing password. Use generic sign-in failures and keep private pages out of caches.
- [ ] Run `uv run --locked pytest -q tests/test_owner_access.py tests/test_scaffold.py`. Confirm keyboard navigation, field labels and error feedback in the running site.

**Evidence** Pending.

### Task 3 · Enforce session and sign-in limits and reproduce the owner journey

**Files** Session middleware, throttling, settings, sign-in view, `tests/test_owner_sessions.py`, README, this plan and roadmap.

**Interfaces** Enforce the blueprint's 30-minute idle and 12-hour absolute limits on the server. Propose five failed attempts per account or source in a 10-minute window followed by a 10-minute cooldown. Blocked attempts do not extend that deadline. Use the direct peer address for this loopback deployment.

- [ ] Test time boundaries without sleeping, session rotation on login, invalidation on logout, and cooldown across new browser sessions. Cover concurrent failures, unknown usernames, expired throttle entries and generic responses. Use bounded account buckets and expire stale source records. Store keyed digests for throttle identifiers. Record minimal security event codes.
- [ ] Use HttpOnly, SameSite session cookies and document the loopback HTTP development setting. Secure cookies and HTTPS are release requirements. Keep credentials out of diagnostics and browser storage.
- [ ] From a clean checkout with the README environment set, run the commands below. Repeat the bootstrap command to verify refusal. In a browser, open the dashboard while signed out, sign in, change password, sign out, and verify that only the new password restores access. Update the README's old 403 smoke check to assert a sign-in redirect and check the anonymous response for private content.

```powershell
uv sync --locked
docker compose up --wait -d db
uv run --locked python manage.py migrate --noinput
uv run --locked python manage.py makemigrations --check --dry-run
uv run --locked python manage.py check
uv run --locked pytest -q
uv run --locked python manage.py bootstrap_owner
uv run --locked python manage.py runserver 127.0.0.1:8000 --insecure --noreload
```

**Evidence** Pending. Record the versions, test results and observed browser outcomes without recording credentials or cookies.

## Acceptance criteria

- [ ] Private setup creates exactly one owner, including under concurrent attempts. Both fresh and scaffold-upgrade migrations pass.
- [ ] The owner completes the browser journey. Anonymous and unrelated identities cannot access private data, and public registration stays unavailable.
- [ ] CSRF, password validation, password-change reauthentication, throttling, session rotation, expiry and logout checks pass. The entire scaffold regression suite passes with its updated dashboard contract.
- [ ] Record actual results in this plan before updating the milestone. Phase 5 stays in progress while linked-account management and other owner workflows remain open.

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-05 | Plan drafted | Scaffold baseline committed at `fcef877`. Owner-access tasks and checks await implementation. | Owner review. |
