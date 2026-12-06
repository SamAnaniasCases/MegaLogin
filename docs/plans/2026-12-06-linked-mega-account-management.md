# Linked MEGA account management (F-02) implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task after owner approval. Steps use checkbox (`- [ ]`) syntax for tracking.

- **Roadmap phase** [5. Personal app with simulated MEGA](../ROADMAP.md#phase-timeline)
- **Status** Done
- **Created** 2026-12-06
- **Last updated** 2026-12-06
- **Completed** 2026-12-06

**Goal** Let the single website owner add, inspect, update credentials for, and remove one or more personally owned eligible MEGA accounts on the private dashboard—encrypting submitted credentials with PyNaCl sealed boxes using a web-only public key while keeping automation disabled and live MEGA access off.

**Architecture** Add a `megalogin.mega` Django app alongside `megalogin.accounts` with PostgreSQL 17 models (`MegaLink` and `MegaCredential`), a PyNaCl sealed-box encryption module (`crypto.py`), startup configuration checks (`checks.py`), owner-scoped atomic services (`services.py`), and server-rendered owner-only routes (`/mega/links/*`) keyed by opaque UUID `link_id` and integrated into `/dashboard/`. The web process holds only `CREDENTIAL_PUBLIC_KEY` and `CREDENTIAL_KEY_VERSION` (never `CREDENTIAL_PRIVATE_KEY`), binds every sealed-box envelope to `(owner_id, link_id, credential_version, key_version)`, rejects duplicate links for the same normalized identifier, keeps each link's state independent, and deletes stored ciphertext immediately on unlink without contacting MEGA.

**Tech stack** Python 3.13, uv, Django 5.2 LTS, PostgreSQL 17 (`psycopg`), `PyNaCl` (libsodium X25519/XSalsa20-Poly1305 `SealedBox`), server-rendered Django templates, vendored Bootstrap 5.3.8 CSS, pytest-django, Playwright Chromium, Ruff, mypy, `pip-audit`, Gitleaks, Alpine Linux `Dockerfile`, and Trivy.

**Spec and evidence** [F-02 linked MEGA account management](../FEATURES.md#f-02--linked-mega-account-management), [P-01 personal multi-account approval](../FEATURES.md#p-01--additional-personally-owned-mega-accounts), [F-07 status vocabulary](../FEATURES.md#f-07--status-activity-history-and-attention-notices), [project foundation](../PILLAR.md), [database, encryption, and security architecture](../TECH.md#4-database-design-and-data-management), [open validation gates](../VALIDATION.md), and [merged F-01 private owner access](2026-12-05-private-owner-access.md).

## Scope and constraints

- **Single website owner, multiple personally owned MEGA links (owner-approved 2026-12-06).** Strictly F-02 (with P-01 multi-link support for the single owner so multiple synthetic accounts can be tested side-by-side in Phase 5). Friend invitations (P-02) and public registration remain out of scope. Verification runs (F-03), scheduled runs (F-04), manual tests (F-05), monthly schedules (F-06), and history/notices (F-07) follow in later plans. Live MEGA operation still requires per-account policy eligibility under MEGA's terms (which restrict multiple free accounts per person).
- **Lifecycle and isolation invariants:**
  - Every newly added link starts with `verification_state="pending_verification"` (**Pending verification**), `automation_state="disabled"` (**Disabled**), `current_credential_version=1`, and an explicit owner eligibility confirmation timestamp.
  - Automation stays unavailable in F-02 until F-03 verification and MEGA policy confirmation (V-03) exist. Any attempt to enable automation on a link is rejected (`409 Conflict`) and leaves `automation_state="disabled"`.
  - Updating credentials on link A increments link A's `current_credential_version` (`N -> N + 1`), resets link A's `verification_state` to `pending_verification`, clears link A's `verified_at` and `verified_credential_version`, keeps link A's `automation_state="disabled"`, and atomically replaces link A's `MegaCredential` ciphertext bound to the new version—leaving all other links untouched.
  - Removing link A atomically deletes link A's stored `MegaCredential` ciphertext and `MegaLink` record, leaves all other links intact, leaves the actual MEGA account and its files untouched (zero external MEGA calls), and permits re-linking that identifier afterward.
- **Web/worker key separation and zero credential display:**
  - Web configuration reads only `CREDENTIAL_PUBLIC_KEY` (base64-encoded 32-byte X25519 public key) and `CREDENTIAL_KEY_VERSION` (non-empty ASCII identifier `^[A-Za-z0-9._-]{1,32}$`). The web process never reads, requires, or stores `CREDENTIAL_PRIVATE_KEY`.
  - Sealed-box plaintext is a canonical JSON envelope binding `owner_id`, `link_id`, `credential_version`, `key_version`, `credential_kind`, `account_identifier`, and `secret`.
  - Stored MEGA credentials are never displayed back in forms (`render_value=False`), HTML pages, redirect URLs, logs, error messages, `localStorage`/`sessionStorage`, or CI artifacts. Routes use opaque UUID `link_id` values—never the MEGA email address.
- **Expected behavior by actor class and error condition:**
  - **Website owner:** Can view all linked accounts and their independent states on `/dashboard/`, add multiple distinct eligible MEGA accounts at `/mega/links/add/`, update a link's credentials at `/mega/links/<uuid:link_id>/credentials/`, and remove a link at `/mega/links/<uuid:link_id>/remove/`. Attempting to enable automation via `POST /mega/links/<uuid:link_id>/automation/` returns `409 Conflict` with a clear explanation and keeps automation disabled. Accessing an unknown `link_id` returns `404 Not Found`.
  - **Anonymous visitor:** `GET` or `POST` to any `/mega/links/*` route redirects (`302`) to `/login/` with `Cache-Control: no-store, private` and zero private content in the response body.
  - **Authenticated non-owner** (any active Django user—including a superuser—not bound to the singleton `Owner`, or an inactive owner): `GET` or `POST` to any `/mega/links/*` route returns `403 Forbidden` with `Cache-Control: no-store, private`, a generic plain-text message, and zero private content (even for non-existent `link_id` values).
  - **Duplicate linked account attempt:** Submitting `POST /mega/links/add/` with the same normalized MEGA email (case/whitespace-insensitive) as an existing link returns `409 Conflict`, writes nothing to the database, never echoes the submitted password, and explains that the account is already linked. Concurrent duplicate inserts are rejected cleanly by PostgreSQL 17's `mega_link_unique_owner_identifier` constraint, while concurrent inserts of distinct emails both succeed.
  - **Invalid or missing encryption key configuration:** `manage.py check` and `manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy` fail with Django system-check errors (`megalogin.mega.E001`/`E002`). If a write is attempted at runtime while configuration is invalid or missing, the service raises `CredentialEncryptionConfigError`, rolls back the transaction (zero DB writes), logs a sanitized event (`mega_credential_config_invalid` without secrets or key material), and the view returns `503 Service Unavailable` with a generic error and no echoed password.
- **Disposable PostgreSQL 17, synthetic data, and live-MEGA-off boundary:** All tests and CI runs use disposable PostgreSQL 17 containers, ephemeral test keypairs, and synthetic MEGA emails/passwords. Live MEGA access remains disabled with zero outbound network calls. Cloud provisioning and deployment require a separately approved session (V-01 through V-03 remain open).

## Dependencies and blockers

- **Merged baseline on `main` (`c20128d`).** Builds on PR #2 (working GitHub Actions PR CI baseline) and PR #3 (`3d4a103`, F-01 private owner access with 53 passing tests).
- **Alpine container compatibility for `PyNaCl`.** Adding `PyNaCl` to `pyproject.toml` and `uv.lock` must install cleanly inside `Dockerfile` (`python:3.13-alpine`, `uv sync --locked --no-dev --no-cache`) without adding unnecessary build tools if `musllinux` wheels are available, apply migrations against PostgreSQL 17, and pass `pip-audit --strict` and Trivy (`--exit-code 1`).
- **Confirmed owner decisions (2026-12-06):**
  1. **Reauthentication:** Require the owner's current MegaLogin website password on **Update credentials** (`/mega/links/<uuid:link_id>/credentials/`) and **Remove link** (`/mega/links/<uuid:link_id>/remove/`) per `TECH.md` §5. **Add link** (`/mega/links/add/`) relies on the active 30-minute-idle owner session. Wrong current MegaLogin password leaves the link and credentials unchanged and never echoes any submitted password.
  2. **Unlink persistence:** Hard-delete `MegaLink` (cascading to hard-delete `MegaCredential` ciphertext) in F-02 so zero MEGA account metadata remains in the database after removal, while emitting an allowlisted `mega_link_removed` security log event.
  3. **Encryption key validation:** Enforce `CREDENTIAL_PUBLIC_KEY`, `CREDENTIAL_KEY_VERSION`, and absence of `CREDENTIAL_PRIVATE_KEY` via Django system checks (`Error` level on `manage.py check` and `check --deploy`) plus a runtime `503 Service Unavailable` fail-closed guard with atomic rollback in `crypto.py`/views.
  4. **Execution approach:** Subagent-driven development on a short-lived feature branch off `main`.

## Existing dashboard and Chromium assertions: changes vs preserved checks

### Assertions and scripts that must change

| Location | Current behavior | Updated F-02 behavior |
| --- | --- | --- |
| `tests/test_scaffold.py::test_missing_configuration` | Injects only `DJANGO_SECRET_KEY` and `POSTGRES_PASSWORD` into the subprocess env and checks that omitting either fails `manage.py check`. | Injects all four required web config vars (`DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD`, `CREDENTIAL_PUBLIC_KEY`, `CREDENTIAL_KEY_VERSION`) and parametrizes missing checks across all four, asserting the remaining values never leak in stderr. |
| `scripts/ci/qa.sh` and `scripts/ci/image.sh` | Export only `DJANGO_SECRET_KEY` and `POSTGRES_PASSWORD`. | Also export an ephemeral `CREDENTIAL_PUBLIC_KEY` (valid base64 32-byte key) and `CREDENTIAL_KEY_VERSION=ci-v1` (never `CREDENTIAL_PRIVATE_KEY`) so `manage.py check`, `check --deploy`, `pytest`, and Alpine image migration checks succeed. |
| `README.md` local setup instructions | Sets `POSTGRES_PASSWORD` and `DJANGO_SECRET_KEY` in the PowerShell startup shell. | Adds generating ephemeral local `CREDENTIAL_PUBLIC_KEY` and `CREDENTIAL_KEY_VERSION` alongside the existing two env vars. |

### F-01, scaffold, Chromium, and privacy checks that must continue to pass unchanged

- `tests/test_scaffold.py`: `test_public_page` (`GET /` returns `200`, `"MegaLogin"`, `"Signed out"`, `"Live automation is disabled"`, vendored Bootstrap CSS, no `<form`), `test_bootstrap_is_vendored` (`Bootstrap v5.3.8`), `test_private_dashboard_is_closed` (anonymous `/dashboard/` -> `302 /login/`), `test_no_registration` (`/signup/` -> `404`), and `test_postgres_major_version` (PostgreSQL 17).
- `tests/test_owner_setup.py`: All singleton `Owner` and `bootstrap_owner` tests (including concurrent PostgreSQL setup race).
- `tests/test_owner_access.py`: All F-01 login, dashboard (`OWNER_USERNAME`, `"Signed in"`, `href="/password/change/"`, `action="/logout/"`, `"Live automation is disabled. For now, sign in to MEGA manually."`), password change, logout, anonymous redirect, non-owner `403`, CSRF, and `no-store` tests.
- `tests/test_owner_sessions.py`: All 30-minute idle, 12-hour absolute, session rotation, throttling, and F-01 secret-canary log tests.
- `tests/browser/test_public_scaffold.py` and `tests/browser/test_owner_journey.py`: Both existing Chromium suites must pass unmodified (zero external requests, vendored CSS, keyboard/labeled flows, zero `localStorage`/`sessionStorage`).

## Files and responsibilities

| Path | Change | Responsibility |
| --- | --- | --- |
| `pyproject.toml`, `uv.lock` | Modify | Add `PyNaCl` to runtime dependencies and refresh locked resolution. |
| `src/megalogin/accounts/decorators.py`, `src/megalogin/accounts/views.py` | Create / modify | Extract shared `owner_required` and `no_store` decorators for reuse by `megalogin.mega`; include owner's `MegaLink` list (metadata only, never ciphertext) in `dashboard_view`. |
| `src/megalogin/mega/__init__.py`, `apps.py`, `checks.py`, `crypto.py` | Create | `megalogin.mega` app config, Django system checks for `CREDENTIAL_PUBLIC_KEY`/`CREDENTIAL_KEY_VERSION`/`CREDENTIAL_PRIVATE_KEY`, and PyNaCl sealed-box envelope encryption/decryption with binding verification. |
| `src/megalogin/mega/models.py`, `migrations/__init__.py`, `migrations/0001_initial.py` | Create | `MegaLink` and `MegaCredential` PostgreSQL 17 models and database constraints. |
| `src/megalogin/mega/services.py` | Create | Owner-scoped atomic services for list, get, create, credential update, remove, and automation transition guard, plus allowlisted security logging. |
| `src/megalogin/mega/forms.py`, `views.py`, `urls.py` | Create | Server-rendered owner-only forms and routes (`/mega/links/add/`, `/mega/links/<uuid:link_id>/credentials/`, `/mega/links/<uuid:link_id>/remove/`, `/mega/links/<uuid:link_id>/automation/`). |
| `src/megalogin/config/settings.py`, `src/megalogin/config/urls.py` | Modify | Register `megalogin.mega`, expose `CREDENTIAL_PUBLIC_KEY` and `CREDENTIAL_KEY_VERSION` settings (never `CREDENTIAL_PRIVATE_KEY`), and mount `megalogin.mega.urls`. |
| `src/megalogin/templates/accounts/dashboard.html`, `src/megalogin/templates/mega/{link_create,credentials_update,link_remove}.html` | Modify / create | Dashboard linked-accounts section (empty & multi-link list) and accessible Bootstrap 5.3.8 forms with `render_value=False` password inputs and explicit manual-MEGA guidance. |
| `tests/test_mega_crypto.py`, `tests/test_mega_models_services.py`, `tests/test_mega_views.py`, `tests/browser/test_mega_link_journey.py`, `tests/test_scaffold.py` | Create / modify | Unit, PostgreSQL 17 integration, concurrency, cross-link isolation, authorization, secret-canary, and Playwright Chromium suites. |
| `scripts/ci/qa.sh`, `scripts/ci/image.sh`, `README.md`, this plan, [ROADMAP.md](../ROADMAP.md) | Modify | Ephemeral CI public-key env vars, local run docs, recorded verification evidence, and roadmap update. |

## Review focus

- **Cross-link envelope binding integrity:** Swapping `MegaCredential.ciphertext` between Link A and Link B (or across owners, credential versions, or key versions) must fail decryption binding checks; tampering with a single byte of ciphertext must fail `CryptoError`.
- **Concurrent duplicate vs distinct link races on PostgreSQL 17:** Concurrent `create_mega_link` calls for the *same* normalized email must leave exactly one `MegaLink` and one `MegaCredential` with clean rollback of the loser; concurrent calls for two *different* emails must both succeed independently.
- **Cross-link mutation isolation:** Updating credentials or removing Link A must never mutate Link B's version, verification state, automation state, or `MegaCredential` ciphertext.
- **Misconfigured encryption key fail-closed behavior:** Missing, truncated, non-base64, or wrong-length `CREDENTIAL_PUBLIC_KEY` (or missing/invalid `CREDENTIAL_KEY_VERSION`) must fail `manage.py check` / `check --deploy` and return `503` with zero database writes and zero leaked secrets on web form submission.
- **Secret-canary leakage and Alpine container compatibility:** Synthetic MEGA password canaries must never appear in HTML responses, redirect `Location` headers, form inputs, `megalogin.mega.security` logs, browser `localStorage`/`sessionStorage`, or CI artifacts. Synthetic MEGA emails must never appear in URLs or logs. `PyNaCl` must build, migrate, and pass `pip-audit`, Gitleaks, and Trivy inside `python:3.13-alpine`.

## Tasks

### Task 1 · PyNaCl sealed-box encryption and key configuration checks

**Files** `pyproject.toml`, `uv.lock`, `src/megalogin/config/settings.py`, `src/megalogin/mega/{__init__.py,apps.py,crypto.py,checks.py}`, `tests/test_mega_crypto.py`, and `tests/test_scaffold.py`.

**Interfaces**
- Settings: `CREDENTIAL_PUBLIC_KEY: str` and `CREDENTIAL_KEY_VERSION: str` read from environment in `settings.py` (never `CREDENTIAL_PRIVATE_KEY`).
- `src/megalogin/mega/crypto.py`:
  - `class CredentialEncryptionConfigError(RuntimeError)`
  - `class CredentialEnvelopeBindingError(ValueError)`
  - `class DecryptedCredentialEnvelope(TypedDict)` with keys `owner_id: int`, `link_id: str`, `credential_version: int`, `key_version: str`, `credential_kind: str`, `account_identifier: str`, `secret: str`
  - `validate_public_key_config(public_key_b64: str, key_version: str) -> tuple[PublicKey, str]`
  - `encrypt_credential_envelope(*, owner_id: int, link_id: str, credential_version: int, credential_kind: str, account_identifier: str, secret: str, public_key_b64: str | None = None, key_version: str | None = None) -> tuple[bytes, str]` (returns `(ciphertext, key_version)`)
  - `decrypt_credential_envelope(ciphertext: bytes, *, private_key_b64: str, expected_owner_id: int, expected_link_id: str, expected_credential_version: int, expected_key_version: str) -> DecryptedCredentialEnvelope` (worker/test-only helper; takes explicit private key, never reads web settings)
- `src/megalogin/mega/checks.py`: Django system checks `megalogin.mega.E001` (missing/invalid `CREDENTIAL_PUBLIC_KEY`), `megalogin.mega.E002` (missing/invalid `CREDENTIAL_KEY_VERSION`), and `megalogin.mega.E003` (`CREDENTIAL_PRIVATE_KEY` must not be exposed to the web settings environment).

- [x] Write failing tests in `tests/test_mega_crypto.py` covering: sealed-box round-trip with ephemeral X25519 keypair, non-deterministic ciphertext for identical inputs, plaintext password/email absent from raw ciphertext bytes, single-byte ciphertext tamper rejection, binding mismatch rejection for wrong `owner_id`, `link_id`, `credential_version`, or `key_version`, missing/malformed `CREDENTIAL_PUBLIC_KEY` (empty, non-base64, wrong byte length) and `CREDENTIAL_KEY_VERSION` (empty, whitespace/invalid chars, >32 chars) raising `CredentialEncryptionConfigError` without echoing key or secret, and Django system check errors (`E001`/`E002`/`E003`). Update `tests/test_scaffold.py::test_missing_configuration` to cover all four required web env vars.
- [x] Run `uv run --locked pytest -q tests/test_mega_crypto.py tests/test_scaffold.py` and confirm the new tests fail.
- [x] Add `PyNaCl` to `pyproject.toml`, refresh `uv.lock`, register `megalogin.mega` in `INSTALLED_APPS`, wire `CREDENTIAL_PUBLIC_KEY` and `CREDENTIAL_KEY_VERSION` in `settings.py`, and implement `apps.py`, `crypto.py`, and `checks.py`.
- [x] Run `uv run --locked pytest -q tests/test_mega_crypto.py tests/test_scaffold.py`, `uv run --locked ruff format --check .`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`. Expected: all tests pass, zero lint/type errors.

**Evidence** 2026-12-06 (`d16d241`, plus final-review low-order key hardening). Locked `pynacl==1.6.2`. `pytest -q tests/test_mega_crypto.py tests/test_scaffold.py`: 31 passed (32 after adding low-order Curve25519 key test). `ruff format --check .`, `ruff check .`, `mypy src manage.py`, and `manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy` passed. Independent task review approved.

### Task 2 · `MegaLink` and `MegaCredential` PostgreSQL 17 models, constraints, and services

**Files** `src/megalogin/mega/{models.py,services.py,migrations/__init__.py,migrations/0001_initial.py}` and `tests/test_mega_models_services.py`.

**Interfaces**
- Consumes: `Owner` (`megalogin.accounts.models`), `encrypt_credential_envelope` / `CredentialEncryptionConfigError` (`megalogin.mega.crypto`).
- Produces:
  - `MegaLink` (`UUIDField` PK, `owner` FK to `Owner` with `on_delete=PROTECT`, `display_identifier`, `normalized_identifier`, `eligibility_confirmed_at`, `verification_state` choices `pending_verification`/`verified`/`authentication_required`, `verified_at`, `verified_credential_version`, `current_credential_version`, `automation_state` choices `disabled`/`scheduled`/`in_progress`/`paused`, `created_at`, `updated_at`, `credentials_updated_at`) with PostgreSQL constraints `mega_link_unique_owner_identifier` (`UniqueConstraint(fields=["owner", "normalized_identifier"])`), `mega_link_cred_version_positive`, and `mega_link_scheduled_requires_current_verification`.
  - `MegaCredential` (`OneToOneField(MegaLink, on_delete=CASCADE, related_name="credential")`, `credential_kind`, `credential_version`, `key_version`, `ciphertext` `BinaryField`, `created_at`) with `mega_credential_version_positive`.
  - Typed exceptions in `services.py`: `MegaLinkError`, `DuplicateMegaLinkError`, `MegaLinkNotFoundError`, `EligibilityConfirmationRequiredError`, `AutomationUnavailableError`.
  - Service functions in `services.py`:
    - `list_owner_mega_links(owner: Owner) -> list[MegaLink]` (metadata only; never reads `ciphertext`)
    - `get_owner_mega_link(owner: Owner, *, link_id: uuid.UUID) -> MegaLink` (raises `MegaLinkNotFoundError` if missing)
    - `create_mega_link(owner: Owner, *, account_identifier: str, password: str, eligibility_confirmed: bool) -> MegaLink`
    - `update_mega_link_credentials(owner: Owner, *, link_id: uuid.UUID, new_password: str) -> MegaLink`
    - `remove_mega_link(owner: Owner, *, link_id: uuid.UUID) -> None`
    - `set_mega_automation_enabled(owner: Owner, *, link_id: uuid.UUID, enabled: bool) -> MegaLink`

- [x] Write failing PostgreSQL 17 integration tests in `tests/test_mega_models_services.py` covering:
  - Creating multiple distinct links for the same owner: each normalizes its email identifier, starts `pending_verification` + `disabled` + `current_credential_version=1`, stores an encrypted `MegaCredential` whose decrypted envelope binds `(owner.pk, str(link.pk), 1, key_version)`, and requires `eligibility_confirmed=True`.
  - Attempting a duplicate link (same normalized email, including case/whitespace variance) raises `DuplicateMegaLinkError`; concurrent `ThreadPoolExecutor` creation for the same email leaves exactly one link, while concurrent creation for two distinct emails succeeds with two independent links.
  - Database `CheckConstraint` rejects setting `automation_state="scheduled"` when unverified or when `verified_credential_version != current_credential_version`.
  - `set_mega_automation_enabled(owner, link_id=..., enabled=True)` raises `AutomationUnavailableError` (even if a synthetic fixture sets `verification_state="verified"`, because policy confirmation / live MEGA is off in F-02); `enabled=False` is an idempotent no-op.
  - `update_mega_link_credentials` on Link A increments Link A's `current_credential_version`, resets Link A's `verification_state` to `pending_verification`, clears `verified_at` and `verified_credential_version`, keeps `automation_state="disabled"`, replaces Link A's ciphertext bound to the new version, leaves `display_identifier` unchanged, and leaves Link B completely untouched.
  - `remove_mega_link` on Link A deletes Link A's `MegaCredential` (ciphertext gone) and `MegaLink` atomically, leaves Link B and its ciphertext intact, makes zero external calls, and allows re-linking Link A's email afterward.
  - Missing or invalid encryption key config rolls back `create_mega_link` and `update_mega_link_credentials` atomically (previous ciphertext and version stay intact on failed update).
  - Security logger `megalogin.mega.security` emits allowlisted events (`mega_link_created`, `mega_credentials_updated`, `mega_link_removed`, `mega_automation_blocked`, `mega_credential_config_invalid`) with zero passwords, emails, or ciphertext.
- [x] Run `uv run --locked pytest -q tests/test_mega_models_services.py` and confirm failure.
- [x] Implement `models.py`, generate `0001_initial.py`, and implement `services.py`.
- [x] Run `uv run --locked python manage.py migrate --noinput`, `uv run --locked python manage.py makemigrations --check --dry-run`, `uv run --locked pytest -q tests/test_mega_models_services.py`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`. Also verify rollback/re-apply (`migrate mega zero --noinput` then `migrate --noinput`) on PostgreSQL 17.

**Evidence** 2026-12-06 (`e4de741`). PostgreSQL 17 migrations (`migrate --noinput`, `migrate mega zero --noinput`, `migrate --noinput`, `makemigrations --check --dry-run`) clean. `pytest -q tests/test_mega_models_services.py tests/test_mega_crypto.py tests/test_scaffold.py`: 43 passed. `ruff`, `mypy` clean. Independent task review approved.

### Task 3 · Owner-only routes, forms, dashboard UI, and secret-canary web tests

**Files** `src/megalogin/accounts/{decorators.py,views.py}`, `src/megalogin/config/urls.py`, `src/megalogin/mega/{forms.py,views.py,urls.py}`, `src/megalogin/templates/accounts/dashboard.html`, `src/megalogin/templates/mega/{link_create,credentials_update,link_remove}.html`, and `tests/test_mega_views.py`.

**Interfaces**
- Consumes: `owner_required`, `no_store` (`megalogin.accounts.decorators`); `MegaLink` and `services.py` (`megalogin.mega`).
- Produces HTTP routes:
  - `GET /dashboard/` (extended with linked MEGA accounts section; preserves all F-01 elements and copy)
  - `GET/POST /mega/links/add/` (`mega_link_create`)
  - `GET/POST /mega/links/<uuid:link_id>/credentials/` (`mega_link_credentials`)
  - `GET/POST /mega/links/<uuid:link_id>/remove/` (`mega_link_remove`)
  - `POST /mega/links/<uuid:link_id>/automation/` (`mega_link_automation`)

- [x] Write failing tests in `tests/test_mega_views.py` covering:
  - Anonymous `GET`/`POST` to all `/mega/links/*` routes (both existing and unknown UUIDs) -> `302` to `/login/`, `Cache-Control: no-store`, zero private content.
  - Authenticated non-owner (regular user and superuser) `GET`/`POST` to all `/mega/links/*` routes -> `403`, `Cache-Control: no-store`, zero private content.
  - CSRF enforcement on all `POST` `/mega/links/*` routes (`403` without CSRF token).
  - Full owner multi-account flow via Django test client: dashboard empty state -> add Link A (`302 /dashboard/?mega=linked`) -> add Link B (`302 /dashboard/?mega=linked`) -> dashboard lists both Link A and Link B with independent eligibility, **Pending verification**, **Disabled**, credential version `1`, manual MEGA sign-in guidance, and never any password -> update Link A credentials with current MegaLogin password (`302 /dashboard/?mega=credentials_updated`, Link A version `2`, Link B remains version `1`, form password inputs blank on `GET`; wrong current MegaLogin password returns `200` form error, leaves version/ciphertext unchanged, and echoes neither password) -> remove Link A with current MegaLogin password (`302 /dashboard/?mega=removed`, Link A ciphertext gone, Link B intact; wrong current MegaLogin password returns `200` form error, leaves Link A intact, and echoes no password).
  - Conflict & error handling: `POST /mega/links/add/` with a duplicate normalized email returns `409 Conflict` with error alert and no echoed password; `POST /mega/links/<uuid>/automation/` with `action=enable` returns `409 Conflict` and keeps automation disabled; invalid/missing encryption key config on add/update returns `503 Service Unavailable`, rolls back DB, and echoes no password; unknown `link_id` for owner returns `404 Not Found`.
  - Secret-canary leakage test across add, invalid form submit, duplicate `409`, config-error `503`, credential update, remove, redirect `Location` headers, and captured `megalogin.mega.security` logs.
- [x] Run `uv run --locked pytest -q tests/test_mega_views.py` and confirm failure.
- [x] Extract `owner_required` and `no_store` to `src/megalogin/accounts/decorators.py`, implement `mega/{forms,views,urls}.py`, mount `mega.urls` in `config/urls.py`, update `dashboard_view` and `dashboard.html`, and create the three `templates/mega/*.html` templates.
- [x] Run `uv run --locked pytest -q tests/test_mega_views.py tests/test_owner_access.py tests/test_owner_sessions.py tests/test_owner_setup.py tests/test_scaffold.py`, `uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`.

**Evidence** 2026-12-06 (`b77a5d5`). 46 RED -> 46 GREEN in `tests/test_mega_views.py`; full non-browser suite 133 passed (all F-01 and scaffold tests preserved). `ruff`, `mypy`, and `manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy` passed. Independent task review approved.

### Task 4 · Playwright Chromium journey, CI/Alpine compatibility, and full verification

**Files** `tests/browser/test_mega_link_journey.py`, `scripts/ci/qa.sh`, `scripts/ci/image.sh`, `README.md`, this plan, and `docs/ROADMAP.md`.

**Interfaces** Full end-to-end owner browser journey in Chromium with zero external network requests (`restrict_to_server`), plus updated CI scripts and local setup instructions.

- [x] Write `tests/browser/test_mega_link_journey.py` exercising in Chromium (with `service_workers="block"` and external requests aborted):
  - Owner signs in -> `/dashboard/` shows `"Live automation is disabled"` and no linked accounts.
  - Owner adds two distinct synthetic MEGA accounts via labeled forms + keyboard -> `/dashboard/` displays both accounts with their identifiers, **Pending verification**, **Disabled**, credential version `1`, and unavailable automation notices.
  - Owner updates credentials on the first link -> verifies MEGA password and current MegaLogin password inputs are empty (`""`), submits current MegaLogin password and a new synthetic MEGA password -> `/dashboard/` shows version `2` on the first link while the second link stays at version `1`, both **Pending verification** and **Disabled**.
  - Owner removes the first link -> verifies confirmation page states the actual MEGA account stays untouched, enters current MegaLogin password and confirms removal -> `/dashboard/` shows only the second link remaining and PostgreSQL holds only the second link's `MegaCredential`.
  - Asserts throughout that none of the synthetic MEGA passwords appear in DOM text, HTML source, URL, `window.localStorage`, or `window.sessionStorage`, and `blocked_requests` is empty.
- [x] Update `scripts/ci/qa.sh`, `scripts/ci/image.sh`, and `README.md` to export ephemeral `CREDENTIAL_PUBLIC_KEY` and `CREDENTIAL_KEY_VERSION` (never `CREDENTIAL_PRIVATE_KEY`).
- [x] Run the full verification suite against disposable PostgreSQL 17 and verify Alpine image compatibility:
  - `uv sync --locked`
  - `uv run --locked ruff format --check .`
  - `uv run --locked ruff check .`
  - `uv run --locked mypy src manage.py`
  - `uv run --locked python manage.py check`
  - `uv run --locked python manage.py makemigrations --check --dry-run`
  - `uv run --locked python manage.py migrate --noinput` and `migrate --check`
  - `uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`
  - `uv run --locked pytest -q` (all unit, PostgreSQL 17 integration, and Playwright Chromium suites)
  - `pip-audit --strict --no-deps --disable-pip` against locked export
  - Gitleaks scan (`scripts/ci/secrets.sh`)
  - Alpine `Dockerfile` build, PostgreSQL 17 container migration, and Trivy vulnerability scan (`scripts/ci/image.sh`)
- [x] Record all verification results in this plan's **Evidence** sections and **Progress log**, mark completed criteria, and update [ROADMAP.md](../ROADMAP.md).

**Evidence** 2026-12-06 (`74251ac`, `5cd54cd`, merged to `main` via PR #4 at `38ed3fc`). All 11 local QA, security, and container checks passed: `ruff format --check .`, `ruff check .`, `mypy src manage.py`, `manage.py check`, `makemigrations --check --dry-run`, `migrate --noinput` & `migrate --check`, `check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`, full `pytest -q` (137 passed including all Playwright Chromium suites), `pip-audit --strict` (0 vulns), Gitleaks (`main..HEAD` + clean checkout `dir`, 0 leaks), and Alpine `Dockerfile` build (`pynacl==1.6.2` `musllinux_1_2` wheel) + PostgreSQL 17 migration/check + Trivy (0 vulns). LF preserved on `.sh` scripts. Hosted GitHub Actions `PR baseline` passed on PR #4.

## Acceptance criteria

| F-02 criterion | Verification mapping |
| --- | --- |
| Owner can add multiple distinct eligible MEGA accounts and view each link's eligibility, verification, and automation state independently on `/dashboard/`. | `tests/test_mega_models_services.py`, `tests/test_mega_views.py`, `tests/browser/test_mega_link_journey.py`. |
| Every new link starts unverified (`Pending verification`) and disabled (`Disabled`); automation cannot be enabled until F-03 verification and policy confirmation exist. | `tests/test_mega_models_services.py` (including DB `CheckConstraint` and service guard), `tests/test_mega_views.py` (`409` on enable attempt), `tests/browser/test_mega_link_journey.py`. |
| Updating credentials on one link increments its `credential_version`, invalidates its verification, keeps its automation disabled, re-encrypts ciphertext bound to its new version, and leaves other links untouched. | `tests/test_mega_crypto.py`, `tests/test_mega_models_services.py`, `tests/test_mega_views.py`, `tests/browser/test_mega_link_journey.py`. |
| Removing a link deletes its stored credential ciphertext atomically, leaves other links intact, and leaves the actual MEGA account untouched (zero external MEGA calls). | `tests/test_mega_models_services.py`, `tests/test_mega_views.py`, `tests/browser/test_mega_link_journey.py` (`restrict_to_server`). |
| Credentials are encrypted with PyNaCl sealed boxes bound to `(owner_id, link_id, credential_version, key_version)`; web process holds only `CREDENTIAL_PUBLIC_KEY` and `CREDENTIAL_KEY_VERSION` (never `CREDENTIAL_PRIVATE_KEY`); stored credentials are never displayed or leaked. | `tests/test_mega_crypto.py`, `tests/test_mega_views.py` (secret-canary checks), `tests/browser/test_mega_link_journey.py` (DOM/URL/storage checks), `scripts/ci/secrets.sh` (Gitleaks). |
| Anonymous visitors (`302 /login/`), authenticated non-owners (`403`), duplicate link attempts (`409` + PostgreSQL 17 unique constraint/concurrency), unknown link IDs (`404`), and missing/invalid key config (`manage.py check` failure + `503` rollback) behave as specified. | `tests/test_mega_crypto.py`, `tests/test_scaffold.py`, `tests/test_mega_models_services.py`, `tests/test_mega_views.py`. |
| All F-01, scaffold, Chromium, QA, security, and Alpine container checks pass (`ruff`, `mypy`, `check --deploy`, PostgreSQL 17 migrations, `pytest`, `pip-audit`, Gitleaks, Alpine `Dockerfile` build/migrate/Trivy). | Full `scripts/ci/{qa,secrets,image}.sh` and `pip-audit` runs on disposable PostgreSQL 17 and hosted PR CI baseline. |

- [x] All F-02 acceptance criteria above are verified with recorded local and hosted PR CI evidence (PR #4, `38ed3fc`).
- [x] All existing F-01 and scaffold tests continue to pass.
- [x] Live MEGA access remains disabled and Phase 4 gates (V-01 through V-03) remain explicitly open.

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-06 | Plan drafted | Created F-02 implementation plan and linked from Phase 5 in [ROADMAP.md](../ROADMAP.md). | Owner review of plan and open decisions before starting implementation. |
| 2026-12-06 | Scope expanded (Option B) | Owner explicitly approved supporting multiple personally owned MEGA links (P-01 folded into F-02) for broader simulated testing. Updated [PILLAR.md](../PILLAR.md), [FEATURES.md](../FEATURES.md), [TECH.md](../TECH.md), [ROADMAP.md](../ROADMAP.md), `AGENTS.md`, and this plan with opaque UUID routes (`/mega/links/*`) and cross-link isolation tests. | Confirm remaining 3 plan decisions and execution approach before implementation. |
| 2026-12-06 | Tasks 1–4 implemented & verified locally | Implemented PyNaCl sealed-box crypto/checks (`d16d241`), PostgreSQL 17 models/migrations/services (`e4de741`), owner-only views/forms/UI (`b77a5d5`), and Chromium multi-link journey + CI/README updates (`74251ac`), plus final-review hardening (`5cd54cd`). All 137 tests (including Chromium), `ruff`, `mypy`, `check --deploy`, `pip-audit`, Gitleaks, and Alpine `Dockerfile` build/PG17 migrate/Trivy passed locally. | Push branch, open PR, and verify hosted GitHub Actions `PR baseline` before merging to `main` and marking plan **Done**. |
| 2026-12-06 | Merged to `main` (PR #4) | Merged PR #4 (`38ed3fc`) with green hosted GitHub Actions `PR baseline` and all 137 passing tests. Plan marked **Done**. | Plan and implement F-03 (MEGA account verification with simulated MEGA). Phase 4 gates (V-01–V-03) remain open. |
