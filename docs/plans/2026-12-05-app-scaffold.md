# Local application scaffold implementation plan

- **Roadmap phase** [5. Personal app with simulated MEGA](../ROADMAP.md#phase-timeline)
- **Status** Done
- **Created** 2026-12-05
- **Last updated** 2026-12-05
- **Completed** 2026-12-05

**Goal** From a fresh checkout, start MegaLogin locally and verify that a signed-out visitor can load the site while private access stays closed.

**Architecture** Run a Django development server on loopback with a local PostgreSQL 17 container. Serve one public, server-rendered entry page. Reserve `/dashboard/` with an unconditional denial until owner authentication is implemented. The scaffold has no account data or operation that requires a MEGA adapter.

**Tech stack** Python 3.13, Django 5.2 LTS, Django templates and staticfiles, locally served Bootstrap 5.3 CSS, Psycopg 3, PostgreSQL 17, uv and pytest-django. Resolve patched releases within the selected series at implementation time and commit the Python lockfile.

**Spec and evidence** [Single-owner access, F-01](../FEATURES.md#f-01--private-website-account) supplies the privacy requirement. [Foundation](../PILLAR.md), [technical blueprint](../TECH.md#1-technology-stack), and [validation gates V-01 through V-03](../VALIDATION.md) govern the scope.

## Scope and constraints

- Show the site name, signed-out state, and a brief explanation that live automation is disabled. Omit account identifiers, credential inputs and registration. Owner setup, sessions, dashboard content and worker behavior belong to later milestones.
- Run entirely locally after dependency and image downloads. Use synthetic inputs. There is no provider SDK, live-mode switch, scheduler, deployment configuration or cloud account prerequisite.
- Scope settings to local development, including loopback hosts and debug-off responses. Serve vendored CSS through the development server's staticfiles option in the startup command below.

## Dependencies and blockers

- The owner approved implementation on 2026-12-05. Local verification needs uv, Python 3.13 (installable with uv), Docker with Compose v2 and a running Linux container engine, PowerShell, and free loopback ports 55432 and 8000.
- The [cloud dry run, billing decision and MEGA confirmation](../VALIDATION.md) stay open for their respective phases. None is a prerequisite for this milestone.

## Files and responsibilities

| Path | Change | Responsibility |
| --- | --- | --- |
| `.python-version`, `pyproject.toml`, `uv.lock` | Create | Pin Python minor, declare and lock runtime/test dependencies, configure pytest and the src import path. |
| `compose.yaml` | Create | Local PostgreSQL 17 with readiness check, project-scoped data volume and loopback-only port. Require the local database password from the environment. |
| `manage.py`, `src/megalogin/__init__.py`, `src/megalogin/config/__init__.py`, `src/megalogin/config/settings.py`, `src/megalogin/config/urls.py`, `src/megalogin/config/wsgi.py` | Create | Django entry points, PostgreSQL settings, public page and closed dashboard route. |
| `src/megalogin/templates/home.html`, `src/megalogin/static/vendor/bootstrap/bootstrap.min.css`, `src/megalogin/static/vendor/bootstrap/LICENSE` | Create | Semantic signed-out page, local stylesheet and upstream license. Document stylesheet release and source in the README. |
| `tests/test_scaffold.py` | Create | Check public HTML, private-route denial, missing registration, static asset and actual PostgreSQL connection. |
| `README.md`, `.gitignore` | Modify as needed | Document prerequisites, startup, smoke check, shutdown and local volume reuse. Exclude generated environments, caches and local secret files. |
| This plan and [ROADMAP.md](../ROADMAP.md) | Update | Record observed results, then update only the milestone and phase status supported by them. |

## Review focus

- Confirm the private route denies anonymous access and public registration has no route.
- Confirm a fresh install uses the lock, discovers templates and serves the stylesheet with debug disabled.
- Check the database engine and major version through SQL so an accidental SQLite fallback cannot pass.
- Missing required settings must produce an actionable error naming the variable without echoing its value. Keep generated local values in the shell. Reuse the original database password for subsequent starts of the same volume.

## Tasks

### Task 1 · Boot the local Django application and check its routes

**Files** The runtime, database, template, static and test files listed above.

**Interfaces** `GET /` returns 200 with a locally styled signed-out page. `GET /dashboard/` returns 403. `GET /signup/` returns 404. PostgreSQL uses database and role `megalogin` at `127.0.0.1:55432`.

- [x] Add the dependency manifest, lock and database configuration. Define pytest checks for the three routes, stylesheet discovery, missing configuration, and a PostgreSQL query asserting `server_version_num` is in the 17 series. Observe the initial failure before adding the Django project.
- [x] Add the Django entry points, local-only settings and page. Use a generic denial response. Include pinned Bootstrap CSS and its license. Keep the database password and Django secret key out of tracked files.
- [x] Run the setup and verification commands below. Record versions, exit results and any deviations.

**Evidence** 2026-12-05. The initial pytest invocation exited 1 because the Django project did not exist. With the project in place, all migrations applied and the Django check passed. The first suite run had six passes and one failure caused by spacing in the upstream Bootstrap banner. The corrected test checks its version tokens. A review also identified a potential leak in assertion diagnostics, so the missing-configuration subprocess now receives synthetic markers. Inspection of the dependency manifest, settings, Compose service and two URL patterns found only local database and web operations. [Route and configuration checks](../../tests/test_scaffold.py)

### Task 2 · Reproduce startup and smoke checks from a clean copy

**Files** `README.md`, `.gitignore`, this plan and `docs/ROADMAP.md`.

- [x] Document the following PowerShell commands from the checkout root. Use a fresh project volume on first setup. Generate settings once in the startup shell, which stays open for the server.

```powershell
uv python install 3.13
uv sync --locked
$env:POSTGRES_PASSWORD = (uv run --locked python -c "import secrets; print(secrets.token_urlsafe(32))")
$env:DJANGO_SECRET_KEY = (uv run --locked python -c "import secrets; print(secrets.token_urlsafe(64))")
docker compose up --wait -d db
uv run --locked python manage.py migrate --noinput
uv run --locked python manage.py check
uv run --locked pytest -q
uv run --locked python manage.py runserver 127.0.0.1:8000 --insecure --noreload
```

- [x] Run this HTTP smoke check in a second PowerShell terminal. It reads the actual server and asset without requiring either secret.

```powershell
$root = 'http://127.0.0.1:8000'
$page = Invoke-WebRequest -UseBasicParsing "$root/"
if ($page.StatusCode -ne 200 -or $page.Content -notmatch 'MegaLogin' -or $page.Content -notmatch 'Signed out') { throw 'Signed-out page check failed' }
$asset = '/static/vendor/bootstrap/bootstrap.min.css'
if (-not $page.Content.Contains($asset)) { throw 'Page is missing its local stylesheet' }
$css = Invoke-WebRequest -UseBasicParsing "$root$asset"
if ($css.StatusCode -ne 200 -or $css.Headers['Content-Type'] -notmatch 'text/css') { throw 'Stylesheet check failed' }
$status = curl.exe --silent --output NUL --write-out '%{http_code}' "$root/dashboard/"
if ($status -ne '403') { throw "Expected private route to return 403, got $status" }
```

- [x] Repeat the documented sequence from a clean checkout or a clean export of the candidate tracked files, with an empty local database and no inherited virtual environment. Stop the server with Ctrl+C and run `docker compose down` in the startup shell. Record the tested revision or export, actual commands, versions and outcomes. Report any unavailable prerequisite as a verification gap.
- [x] When all criteria pass, mark the scaffold done, move Phase 5 to In progress, and add a dated roadmap entry linking the evidence.

**Evidence** 2026-12-05. Exported the tracked and candidate files reported by `git ls-files --cached --others --exclude-standard` on branch `codex/local-scaffold` (base `6b6b7f0`) into the new directory `megalogin-export-f44b46bc`. Ran the commands above with uv 0.13.13, Python 3.13.18, Django 5.2.20, Psycopg 3.3.9, Compose 5.2.0 and PostgreSQL 17.12. Locked sync created a fresh environment, migrations applied to a new volume, Django reported zero issues, and pytest reported seven passes in 5.24 seconds. The README HTTP checks passed for the signed-out page (200), local CSS (200, text/css) and dashboard (403). The registration route returned 404 in pytest. The verification harness launched the documented server command as a child process, stopped it after the requests and removed its uniquely named disposable Compose volume. The README shutdown command retains the development volume.

## Acceptance criteria

- [x] A fresh copy with the documented prerequisites installs from the lockfile, migrates an empty local PostgreSQL 17 database, and passes Django checks and pytest.
- [x] The running site passes the HTTP smoke check, including the local CSS and private-route denial. No private data or signup is exposed.
- [x] Runtime and test paths need no MEGA credentials, provider access or cloud resources. Record the settings, dependency and route inspection alongside the test results.
- [x] Startup instructions reproduce the observed results. Phase 5 records the scaffold milestone, with owner workflows and Phase 4 validation gates still outstanding.

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-05 | Plan prepared | Initial inspection found a clean `main` at `6b6b7f0` with project documentation and skill metadata. Application code and dependency manifests were absent. | Owner review before implementation. |
| 2026-12-05 | Scaffold verified | Fresh export passed migrations, checks, seven tests and HTTP smoke checks. | Continue Phase 5 with private owner access. |
