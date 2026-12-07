# MEGA account verification (F-03) implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task after owner approval. Steps use checkbox (`- [ ]`) syntax for tracking.

- **Roadmap phase** [5. Personal app with simulated MEGA](../ROADMAP.md#phase-timeline)
- **Status** Done
- **Created** 2026-12-07
- **Last updated** 2026-12-07
- **Completed** 2026-12-07

**Goal** Let the single website owner trigger and review simulated MEGA account verification (and reverification) per linked account on `/dashboard/`—strictly preserving web/worker encryption key separation, confirming both sign-in and immediate session closure before marking a link `Verified`, enforcing PostgreSQL 17 concurrency and staleness invariants, and keeping live MEGA and automation disabled.

**Architecture** Extend `megalogin.mega` with a worker-owned provider adapter contract (`provider.py`) backed solely by `SimulatedMegaAdapter` (`MEGA_MODE=simulated`, zero external network calls, zero file/setting operations), a dedicated worker settings module (`megalogin.config.worker`) so `CREDENTIAL_PRIVATE_KEY` is accepted only in the worker role while the web process keeps `megalogin.mega.E003`, a `MegaVerificationAttempt` PostgreSQL 17 model (`models.py`, migration `0002`) with a partial unique constraint blocking overlapping active attempts per link, atomic worker claim/decrypt/verify/persist services (`worker_service.py`) and management command (`run_mega_verification`), and an owner-only `POST /mega/links/<uuid:link_id>/verify/` endpoint integrated into `/dashboard/` with separate sign-in and sign-out outcome reporting.

**Tech stack** Python 3.13, uv, Django 5.2 LTS, PostgreSQL 17 (`psycopg`), `PyNaCl` (`SealedBox` X25519/XSalsa20-Poly1305), server-rendered Django templates, vendored Bootstrap 5.3.8 CSS, pytest-django, Playwright Chromium, Ruff, mypy, `pip-audit`, Gitleaks, Alpine Linux `Dockerfile`, and Trivy.

**Spec and evidence** [F-03 MEGA account verification](../FEATURES.md#f-03--mega-account-verification), [F-02 linked MEGA account management](../FEATURES.md#f-02--linked-mega-account-management), [F-07 status and stage vocabulary](../FEATURES.md#f-07--status-activity-history-and-attention-notices), [project foundation](../PILLAR.md), [MEGA adapter contract, database, encryption, and worker design](../TECH.md#3-mega-integration-and-automation), [open validation gates](../VALIDATION.md), and [merged F-02 plan](2026-12-06-linked-mega-account-management.md).

## Scope and constraints

- **Strict F-03 scope for single owner and multiple personally owned linked MEGA accounts:** Live MEGA remains strictly disabled (`MEGA_MODE=simulated` only; any live mode or `MEGA_LIVE_ENABLED` fails closed). Scheduling (F-04), manual tests (F-05), monthly schedules (F-06), history/notices (F-07), friend invitations (P-02), and cloud provisioning remain out of scope.
- **Simulated MEGA adapter boundary:** Zero external network calls, zero file-tree/sync/storage access, and zero account-settings modifications. Deterministically simulates: confirmed sign-in + confirmed sign-out, invalid credentials, MFA / additional authentication challenge, confirmed sign-in + failed sign-out, confirmed sign-in + unconfirmed sign-out, account identity mismatch, and provider/network/unknown errors.
- **Strict web/worker key separation:**
  - Web settings (`megalogin.config.settings`, `megalogin.config.ci_deploy`, `PROCESS_ROLE = "web"`) hold only `CREDENTIAL_PUBLIC_KEY` and `CREDENTIAL_KEY_VERSION`, reject `CREDENTIAL_PRIVATE_KEY` via `megalogin.mega.E003`, never decrypt `MegaCredential.ciphertext`, and never call the MEGA adapter.
  - Worker settings (`megalogin.config.worker`, `PROCESS_ROLE = "worker"`) hold `CREDENTIAL_PRIVATE_KEY`, validate it via `megalogin.mega.E005`, do not require `CREDENTIAL_PUBLIC_KEY`, decrypt the PyNaCl sealed-box envelope, and verify `(owner_id, link_id, credential_version, key_version)` plus `account_identifier == link.normalized_identifier` before calling the adapter.
  - Both roles enforce `MEGA_MODE=simulated` and `MEGA_LIVE_ENABLED` off via `megalogin.mega.E004`.
- **Verification and automation invariants:**
  - Mark `MegaLink.verification_state = "verified"` (recording `verified_at` and `verified_credential_version == current_credential_version`) **only** when **both** sign-in and immediate session closure are confirmed for the current credential version and matched account identity. Enforced in both service code and PostgreSQL 17 `CheckConstraint`s.
  - Keep `MegaLink.automation_state = "disabled"` even after a link is verified (until F-06 schedule and V-03 MEGA policy confirmation exist). `POST /mega/links/<uuid:link_id>/automation/` with `action=enable` continues to return `409 Conflict`.
  - Clearly explain on verified links that verification alone establishes neither unattended feasibility nor inactivity credit, and keep directing the owner to sign in manually through MEGA while automation is disabled.
  - Distinguish invalid credentials, MFA / additional authentication (`Authentication required`, with manual MEGA sign-in guidance and zero persisted MFA codes/seeds), confirmed sign-in with failed/unconfirmed sign-out (explicit warning that the session may still be open in MEGA and blocking verification), decryption/binding errors, and provider/network/unknown errors.
  - Keep each linked account independent: starting, succeeding, failing, or cancelling verification on Link A never mutates Link B.
- **PostgreSQL 17 concurrency and staleness invariants:**
  - Partial unique constraint `mega_verification_one_active_per_link` allows at most one `queued` or `running` `MegaVerificationAttempt` per `MegaLink`. Competing requests return `409 Conflict` cleanly.
  - Never hold a PostgreSQL transaction open across the adapter call. Claim in Transaction 1 (`select_for_update(skip_locked=True)`), decrypt + execute adapter outside DB transactions, and persist in Transaction 2.
  - Updating credentials on a link cancels any `queued` attempt for that link (`status="cancelled"`, `failure_code="credentials_superseded"`). If an attempt was already `running`, it closes any session it opened, records `stale_credential_result=True` (preserving any unconfirmed sign-out warning), and **never** marks the newer credential version `Verified`.
  - Removing a link cancels any `queued` attempt and deletes the link and ciphertext atomically. If an attempt was already `running`, the adapter still closes any session it opened, and Transaction 2 handles the missing link cleanly without crashing or recreating rows, logging a sanitized event (`ERROR` if sign-out was unconfirmed).
- **Expected behavior by actor class and failure condition:**
  - **Anonymous visitor:** `GET` or `POST` `/mega/links/<uuid:link_id>/verify/` -> `302 /login/` with `Cache-Control: no-store, private` and zero private content.
  - **Authenticated non-owner** (regular user or superuser): `GET` or `POST` `/mega/links/<uuid:link_id>/verify/` -> `403 Forbidden` with `Cache-Control: no-store, private`, plain text `"Access denied."`, and zero private content (including for unknown `link_id`).
  - **CSRF failure:** `POST /mega/links/<uuid:link_id>/verify/` without valid CSRF token -> `403 Forbidden`.
  - **Wrong HTTP method:** `GET /mega/links/<uuid:link_id>/verify/` as owner -> `405 Method Not Allowed` with `Cache-Control: no-store`.
  - **Unknown `link_id` for owner:** `POST /mega/links/<uuid:link_id>/verify/` -> `404 Not Found`.
  - **Active verification already exists for link:** `POST /mega/links/<uuid:link_id>/verify/` -> `409 Conflict` rendering `/dashboard/` with an accessible `role="alert"`.
  - **Missing/invalid worker `CREDENTIAL_PRIVATE_KEY`:** Worker startup/command fails closed (`megalogin.mega.E005` / `CredentialEncryptionConfigError`) before claiming any attempts, echoing zero key material.
  - **Per-row ciphertext corruption or envelope binding mismatch:** Worker marks only that attempt `failed` (`credential_decryption_failed` / `credential_binding_mismatch`), leaves the link unverified, emits a sanitized `ERROR` log without secrets/ciphertext/keys, and leaves other links unaffected.
  - **Secret-canary non-leakage:** Synthetic MEGA passwords, owner passwords, `CREDENTIAL_PRIVATE_KEY`, raw ciphertext, simulated session handles, and MEGA emails never appear in logs, redirect `Location` headers, URLs, failure codes, or error messages; passwords/keys/session handles never appear in HTML, database `MegaVerificationAttempt` rows, `localStorage`/`sessionStorage`, or CI artifacts.
- **Disposable PostgreSQL 17, synthetic data, and open Phase 4 gates:** All local and CI checks use disposable PostgreSQL 17, ephemeral X25519 keypairs, and synthetic MEGA accounts. Cloud provisioning and deployment remain outside this plan (V-01 through V-03 remain open).

## Dependencies and blockers

- **Merged baseline on `main` (`7a692f6`, PR #4 at `38ed3fc`).** Clean working tree synced with `origin/main`; 137 passing tests and green hosted `PR baseline`.
- **Confirmed owner decisions (2026-12-07):**
  1. **Web-to-worker verification trigger:** `POST /mega/links/<uuid:link_id>/verify/` queues a `MegaVerificationAttempt` in PostgreSQL (`302 /dashboard/?mega=verification_queued`) and the separate worker command (`python manage.py run_mega_verification --settings=megalogin.config.worker`) claims, decrypts, executes `SimulatedMegaAdapter`, and persists outcomes (matching `TECH.md` §2 Cloud Run Job separation).
  2. **Verification attempt model placement:** Add `MegaVerificationAttempt` in `megalogin.mega.models` (keeping F-03 self-contained without speculative F-04/F-06 scheduling columns).
  3. **Deterministic simulated scenario selection:** Support programmatic scenario maps in tests, an explicit `--scenario` flag on `run_mega_verification` (allowed only when `MEGA_MODE=simulated`), and optional synthetic email local-part tags (`+sim-invalid`, `+sim-mfa`, `+sim-signout-failed`, `+sim-signout-unconfirmed`, `+sim-provider-error`, `+sim-network-error`, `+sim-unknown-error`, `+sim-mismatch`), defaulting to `confirmed`—never matching on passwords.
  4. **Reauthentication on Verify/Reverify:** Rely on the active 30-minute-idle owner session + CSRF for `POST /mega/links/<uuid:link_id>/verify/` (reserving MegaLogin password re-entry for credential updates and link removal).
  5. **Execution approach:** Subagent-driven development (`superpowers:subagent-driven-development`) on a short-lived feature branch off `main`.

## Existing F-01 / F-02 dashboard and Chromium assertions: changes vs preserved checks

### Assertions and scripts that change or expand

| Location | Current behavior | Updated F-03 behavior |
| --- | --- | --- |
| `scripts/ci/image.sh` | Verifies web `manage.py migrate --noinput` and `manage.py check` inside the Alpine container with `CREDENTIAL_PUBLIC_KEY` and `CREDENTIAL_KEY_VERSION`. | Keeps all existing web container checks and **adds** two isolated Alpine container role checks: (1) `manage.py check --settings=megalogin.config.worker` passes with an ephemeral `CREDENTIAL_PRIVATE_KEY` (and without `CREDENTIAL_PUBLIC_KEY`), and (2) web `manage.py check` exits non-zero (`E003`) if `CREDENTIAL_PRIVATE_KEY` is present in its env. |
| `scripts/ci/qa.sh` | Runs web `manage.py check` and `check --deploy` alongside `pytest`, `ruff`, `mypy`, and migrations. | Keeps all existing commands and **adds** a worker-role system check (`CREDENTIAL_PRIVATE_KEY=<ephemeral> uv run --locked python manage.py check --settings=megalogin.config.worker` scoped strictly to that command, never exported to the web/pytest environment). |
| `README.md` | Documents local web startup shell env vars and commands. | Keeps existing web startup steps unchanged and **adds** a short subsection showing how to run the separate local worker shell (`CREDENTIAL_PRIVATE_KEY` + `python manage.py run_mega_verification --settings=megalogin.config.worker`) for F-03 simulated verification. |

### Existing F-01, F-02, scaffold, and Chromium assertions that MUST continue to pass unchanged

- **Zero breaking edits to existing test assertions in F-01, F-02, or scaffold suites:**
  - `tests/test_scaffold.py`: `test_public_page`, `test_bootstrap_is_vendored`, `test_private_dashboard_is_closed`, `test_no_registration`, `test_postgres_major_version`, and `test_missing_configuration` (`MEGA_MODE` defaults to `"simulated"` when unset so existing four-var checks stay green).
  - `tests/test_owner_setup.py`, `tests/test_owner_access.py`, `tests/test_owner_sessions.py`: All F-01 tests pass unmodified (dashboard preserves `OWNER_USERNAME`, `"Signed in"`, `"Live automation is disabled. For now, sign in to MEGA manually."`, `href="/password/change/"`, `action="/logout/"`).
  - `tests/test_mega_crypto.py`, `tests/test_mega_models_services.py`, `tests/test_mega_views.py`: All F-02 tests pass unmodified (including `_assert_no_ciphertext_query` on `/dashboard/`, `"Automation is unavailable"` on `409`, and all existing routes/status codes).
  - `tests/browser/test_public_scaffold.py`, `tests/browser/test_owner_journey.py`, `tests/browser/test_mega_link_journey.py`: All three existing Playwright Chromium suites pass unmodified! To preserve Playwright strict-mode locators in `test_mega_link_journey.py` (`first_card.get_by_text("Pending verification")`, `first_card.get_by_text("Disabled", exact=False)`, and `"Automation is unavailable until account verification (F-03)"`), unverified link cards keep that exact automation copy and never duplicate `"Pending verification"` or `"Disabled"` text inside `article.card`.

## Files and responsibilities

| Path | Change | Responsibility |
| --- | --- | --- |
| `src/megalogin/config/settings.py` | Modify | Define hardcoded `PROCESS_ROLE = "web"`, `MEGA_MODE` (default `"simulated"`), and `MEGA_LIVE_ENABLED` (never reading `CREDENTIAL_PRIVATE_KEY`). |
| `src/megalogin/config/worker.py` | Create | Worker settings module setting `PROCESS_ROLE = "worker"` and reading `CREDENTIAL_PRIVATE_KEY` for worker-only decryption. |
| `src/megalogin/mega/crypto.py` | Modify | Add `validate_private_key_config(private_key_b64: str) -> PrivateKey` and optional `expected_account_identifier` verification in `decrypt_credential_envelope`. |
| `src/megalogin/mega/checks.py` | Modify | Role-aware checks: web enforces `E001`/`E002`/`E003`/`E004`; worker enforces `E004`/`E005` without requiring `CREDENTIAL_PUBLIC_KEY`; unknown role fails closed (`E006`). |
| `src/megalogin/mega/provider.py` | Create | Worker-owned `MegaProviderAdapter` protocol, outcome enums/dataclasses, `SimulatedMegaAdapter`, and `get_mega_provider_adapter` fail-closed mode guard. |
| `src/megalogin/mega/models.py`, `src/megalogin/mega/migrations/0002_mega_verification.py` | Modify / Create | Add `mega_link_verified_requires_timestamp_and_current_version` constraint on `MegaLink`; add `MegaVerificationAttempt` with partial unique active-per-link constraint and stage-outcome check constraint. |
| `src/megalogin/mega/services.py` | Modify | Add `VerificationAlreadyInProgressError`, `request_mega_link_verification`, and latest-attempt attachment for dashboard reads (never reading ciphertext); update `update_mega_link_credentials` and `remove_mega_link` to cancel queued attempts; update `AutomationUnavailableError` message for verified links. |
| `src/megalogin/mega/worker_service.py` | Create | Atomic worker claim (`select_for_update(skip_locked=True)`), decrypt + binding check, adapter sign-in + guaranteed immediate sign-out, staleness/unlink-safe result persistence, stale-running reconciliation, and sanitized security logging. |
| `src/megalogin/mega/management/__init__.py`, `management/commands/__init__.py`, `management/commands/run_mega_verification.py` | Create | Worker management command (`--link-id`, `--scenario`, `--reconcile-stale-seconds`) enforcing `PROCESS_ROLE == "worker"` and `MEGA_MODE == "simulated"`. |
| `src/megalogin/mega/views.py`, `src/megalogin/mega/urls.py`, `src/megalogin/accounts/views.py`, `src/megalogin/templates/accounts/dashboard.html` | Modify | Add `POST /mega/links/<uuid:link_id>/verify/`, dashboard verification status & separate sign-in/sign-out stage display, failure/action guidance, and `Verify account` / `Reverify account` controls. |
| `tests/test_mega_provider.py`, `tests/test_mega_verification_worker.py`, `tests/test_mega_verification_views.py`, `tests/browser/test_mega_verification_journey.py` | Create | Unit, PostgreSQL 17 concurrency/staleness/migration, worker CLI/process-isolation, view auth/CSRF/secret-canary, and Playwright Chromium suites. |
| `scripts/ci/qa.sh`, `scripts/ci/image.sh`, `README.md`, this plan, `docs/ROADMAP.md` | Modify | Worker check in QA/Alpine image scripts, local worker docs, recorded evidence, and roadmap updates. |

## Review focus

- **Credential update or link removal mid-verification:** An attempt claimed for v1 that finishes *after* v2 credentials are saved must never mark the link `Verified` (and must preserve any unconfirmed sign-out warning on the stale attempt). An attempt whose link is deleted while `running` must still call `sign_out(session_handle)` and complete cleanly without raising `DoesNotExist` or recreating rows.
- **Unconfirmed or failed sign-out after confirmed sign-in:** `signin_outcome="confirmed"` with `signout_outcome="failed"` or `"unconfirmed"` must never set `MegaLink.verification_state = "verified"`, must fail the PostgreSQL `mega_verification_success_requires_signin_and_signout` constraint if `overall_outcome="successful"` were ever attempted, and must render an unmistakable warning that the session may still be open in MEGA.
- **Concurrent verification queueing and concurrent worker claims on PostgreSQL 17:** Two simultaneous `request_mega_link_verification` calls on the same link must leave exactly one active attempt and reject the loser with `VerificationAlreadyInProgressError` (`409`); two concurrent worker claims on the same queued attempt must execute the adapter at most once (`SKIP LOCKED` + `claim_token`).
- **Strict OS-process key separation and fail-closed live guard:** Web process rejects `CREDENTIAL_PRIVATE_KEY` (`E003`) and `MEGA_MODE=live` / `MEGA_LIVE_ENABLED=true` (`E004`); worker rejects missing/malformed `CREDENTIAL_PRIVATE_KEY` (`E005`) before claiming attempts; per-row wrong key / ciphertext tamper / swapped link envelope fails only that attempt without leaking key material, ciphertext, or passwords.
- **MFA non-persistence and secret-canary coverage across DB rows, logs, HTML, URLs, browser storage, and worker stdout:** MFA challenge transitions the link to `Authentication required`, directs the owner to `https://mega.nz/login`, and persists zero MFA code/seed fields; secret canaries (MEGA password, owner password, private key, session handle, ciphertext) never appear in `MegaVerificationAttempt` columns, HTML, URLs, headers, `localStorage`/`sessionStorage`, `megalogin.mega.security` logs, or worker stdout/stderr.

## Tasks

### Task 1 · Role-aware config checks, private-key validation, and simulated MEGA provider adapter

**Files** `src/megalogin/config/settings.py`, `src/megalogin/config/worker.py`, `src/megalogin/mega/crypto.py`, `src/megalogin/mega/checks.py`, `src/megalogin/mega/provider.py`, `tests/test_mega_provider.py`, `tests/test_mega_crypto.py`.

**Interfaces**
- Consumes: `validate_public_key_config`, `decrypt_credential_envelope`, `CredentialEncryptionConfigError`, `CredentialEnvelopeBindingError` (`megalogin.mega.crypto`).
- Produces:
  - `src/megalogin/config/settings.py`: `PROCESS_ROLE: str = "web"`, `MEGA_MODE: str`, `MEGA_LIVE_ENABLED: bool`.
  - `src/megalogin/config/worker.py`: `PROCESS_ROLE: str = "worker"`, `CREDENTIAL_PRIVATE_KEY: str`.
  - `src/megalogin/mega/crypto.py`: `validate_private_key_config(private_key_b64: str) -> PrivateKey`, optional `expected_account_identifier: str | None = None` on `decrypt_credential_envelope`.
  - `src/megalogin/mega/checks.py`: `megalogin.mega.E001`–`E006`.
  - `src/megalogin/mega/provider.py`:
    - `SignInOutcome`, `SignOutOutcome`, `SimulatedScenario` (`StrEnum`)
    - `SignInResult(outcome: SignInOutcome, session_handle: str | None = None, account_identifier: str | None = None, failure_code: str = "")`
    - `SignOutResult(outcome: SignOutOutcome, failure_code: str = "")`
    - `class MegaProviderAdapter(Protocol)` with `sign_in(*, account_identifier: str, secret: str) -> SignInResult` and `sign_out(*, session_handle: str) -> SignOutResult`
    - `class LiveMegaDisabledError(RuntimeError)`
    - `class SimulatedMegaAdapter` (supports `default_scenario: SimulatedScenario | None = None`, `scenarios_by_email: Mapping[str, SimulatedScenario] | None = None`, `open_sessions` inspection for tests)
    - `get_mega_provider_adapter(*, scenario: SimulatedScenario | None = None, scenarios_by_email: Mapping[str, SimulatedScenario] | None = None) -> MegaProviderAdapter`

- [x] Write failing unit tests in `tests/test_mega_provider.py` and extend `tests/test_mega_crypto.py` covering:
  - `validate_private_key_config` accepts valid X25519 private keys and rejects empty, non-base64, wrong-length, and low-order all-zero private keys without echoing key material; `decrypt_credential_envelope` rejects mismatched `expected_account_identifier` without leaking secret.
  - Django system checks: web role (`PROCESS_ROLE="web"`) passes with valid public key + key version + `MEGA_MODE="simulated"` + no private key, raises `E003` when `CREDENTIAL_PRIVATE_KEY` is in `os.environ`, and raises `E004` when `MEGA_MODE="live"` or `MEGA_LIVE_ENABLED="true"`; worker role (`megalogin.config.worker` via subprocess or `override_settings`) passes with valid `CREDENTIAL_PRIVATE_KEY` even without `CREDENTIAL_PUBLIC_KEY`, raises `E005` on missing/invalid `CREDENTIAL_PRIVATE_KEY` without echoing it, and raises `E004` on live mode; unknown `PROCESS_ROLE` raises `E006`.
  - `SimulatedMegaAdapter` deterministically produces all required outcomes (`confirmed`, `invalid_credentials`, `mfa_required`, `signout_failed`, `signout_unconfirmed`, `provider_error`, `network_error`, `unknown_error`, `account_mismatch`) via `scenarios_by_email`, `default_scenario`, and `+sim-*` local-part tags; closes only the exact `session_handle` opened by `sign_in`; rejects unknown/already-closed handles on `sign_out`; exposes zero file/settings methods; makes zero outbound socket/network calls; and `get_mega_provider_adapter()` raises `LiveMegaDisabledError` whenever `MEGA_MODE != "simulated"` or `MEGA_LIVE_ENABLED` is truthy.
- [x] Run `uv run --locked pytest -q tests/test_mega_provider.py tests/test_mega_crypto.py` and confirm failure.
- [x] Implement `settings.py`, `worker.py`, `crypto.py`, `checks.py`, and `provider.py`.
- [x] Run `uv run --locked pytest -q tests/test_mega_provider.py tests/test_mega_crypto.py tests/test_scaffold.py`, `uv run --locked ruff format --check .`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`. Expected: all pass, zero lint/type errors.

**Evidence** 2026-12-07 (`89b1a0b`). TDD RED -> GREEN: 109 passed (`tests/test_mega_provider.py`, `tests/test_mega_crypto.py`, `tests/test_scaffold.py`), 211 passed across non-browser suite; `ruff format --check .`, `ruff check .`, `mypy src manage.py`, and `manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy` passed. Independent task review approved.

### Task 2 · `MegaVerificationAttempt` PostgreSQL 17 model, concurrency/staleness services, and worker management command

**Files** `src/megalogin/mega/models.py`, `src/megalogin/mega/migrations/0002_mega_verification.py`, `src/megalogin/mega/services.py`, `src/megalogin/mega/worker_service.py`, `src/megalogin/mega/management/__init__.py`, `src/megalogin/mega/management/commands/__init__.py`, `src/megalogin/mega/management/commands/run_mega_verification.py`, `tests/test_mega_verification_worker.py`.

**Interfaces**
- Consumes: `MegaLink`, `MegaCredential`, `Owner`, `decrypt_credential_envelope`, `validate_private_key_config`, `MegaProviderAdapter`, `SimulatedMegaAdapter`, `get_mega_provider_adapter`.
- Produces:
  - `MegaVerificationAttempt` model (fields: `id`, `link`, `credential_version`, `status` [`queued`/`running`/`completed`/`cancelled`], `claim_token`, `signin_outcome`, `signout_outcome`, `overall_outcome` [`pending`/`successful`/`partial`/`failed`/`unconfirmed`/`cancelled`], `failure_code`, `stale_credential_result`, `requested_at`, `claimed_at`, `finished_at`) with PostgreSQL 17 constraints `mega_verification_one_active_per_link`, `mega_verification_cred_version_positive`, and `mega_verification_success_requires_signin_and_signout`.
  - `MegaLink` additional constraint `mega_link_verified_requires_timestamp_and_current_version`.
  - `src/megalogin/mega/services.py`:
    - `class VerificationAlreadyInProgressError(MegaLinkError)`
    - `request_mega_link_verification(owner: Owner, *, link_id: uuid.UUID) -> MegaVerificationAttempt`
    - `list_owner_mega_links_with_latest_verification(owner: Owner) -> list[tuple[MegaLink, MegaVerificationAttempt | None]]` (metadata only; never queries `MegaCredential.ciphertext`)
  - `src/megalogin/mega/worker_service.py`:
    - `class WorkerExecutionSummary(TypedDict)` (`processed: int`, `reconciled: int`, `outcomes: list[dict[str, str]]`)
    - `reconcile_stale_verifications(*, max_age_seconds: int = 900) -> int`
    - `process_queued_verifications(*, private_key_b64: str, adapter: MegaProviderAdapter | None = None, link_id: uuid.UUID | None = None, reconcile_stale_seconds: int = 900) -> WorkerExecutionSummary`
  - Management command: `python manage.py run_mega_verification --settings=megalogin.config.worker [--link-id <uuid>] [--scenario <name>] [--reconcile-stale-seconds <int>]`.

- [x] Write failing PostgreSQL 17 integration & concurrency tests in `tests/test_mega_verification_worker.py` covering:
  - DB constraints: `mega_link_verified_requires_timestamp_and_current_version` rejects `verified` without `verified_at` or with mismatched `verified_credential_version`; `mega_verification_success_requires_signin_and_signout` rejects `overall_outcome="successful"` unless both `signin_outcome="confirmed"` and `signout_outcome="confirmed"`; `mega_verification_one_active_per_link` rejects a second `queued`/`running` attempt on the same link while allowing concurrent active attempts on *different* links and allowing a new attempt after a previous attempt is `completed` or `cancelled`.
  - Concurrent `ThreadPoolExecutor` calls to `request_mega_link_verification` on the same link create exactly one attempt and raise `VerificationAlreadyInProgressError` on the loser; concurrent `process_queued_verifications` workers claiming the same queued attempt execute `adapter.sign_in` exactly once.
  - All simulated outcomes through `process_queued_verifications`:
    - `confirmed` -> `MegaLink` becomes `verified` with `verified_at` and `verified_credential_version == current_credential_version`, `automation_state` stays `disabled`, `signin_outcome="confirmed"`, `signout_outcome="confirmed"`, `overall_outcome="successful"`, and `set_mega_automation_enabled(..., enabled=True)` still raises `AutomationUnavailableError`.
    - `invalid_credentials` -> `MegaLink` stays/resets to `pending_verification` (`verified_at=None`, `verified_credential_version=None`), `signin_outcome="rejected"`, `signout_outcome="not_attempted"`, `overall_outcome="failed"`, `failure_code="invalid_credentials"`; updating credentials and re-verifying with `confirmed` then marks v2 `verified`.
    - `mfa_required` -> `MegaLink` becomes `authentication_required`, `verified_at=None`, `signin_outcome="authentication_required"`, `signout_outcome="not_attempted"`, `failure_code="mfa_required"`, zero MFA codes/seeds persisted.
    - `signout_failed` and `signout_unconfirmed` -> `MegaLink` stays/resets to `pending_verification` (`verified_at=None`), `signin_outcome="confirmed"`, `signout_outcome="failed"`/`"unconfirmed"`, `overall_outcome="partial"`/`"unconfirmed"`, never `verified`.
    - `provider_error`, `network_error`, `unknown_error`, and `account_mismatch` (verifies `sign_out` WAS called on mismatch!) -> never `verified`, distinct `failure_code`.
  - Cross-link independence: verifying, failing, or queueing Link A never alters Link B's state, timestamps, or attempts.
  - Mid-flight staleness and unlink safety (using an adapter hook/barrier between claim and completion):
    - Updating credentials while attempt is `queued` cancels it cleanly (`status="cancelled"`, `failure_code="credentials_superseded"`) before worker runs; worker never calls `sign_in`.
    - Updating credentials while attempt is `running` lets `sign_out` finish, records `stale_credential_result=True` (and preserves `signout_outcome="unconfirmed"` if closure failed), and **never** marks the new credential version `verified`.
    - Removing a link while attempt is `queued` deletes it cleanly; removing a link while attempt is `running` still calls `adapter.sign_out(session_handle)`, completes cleanly without error or recreating rows, and emits sanitized `mega_verification_link_removed` log (`ERROR` if sign-out unconfirmed).
  - Worker crypto/config failure modes: missing/invalid `CREDENTIAL_PRIVATE_KEY` fails closed before claiming (queued attempt remains `queued`); wrong private key / tampered ciphertext / swapped Link A ciphertext on Link B marks only that attempt failed (`credential_decryption_failed` / `credential_binding_mismatch`) without leaking secrets, keys, or ciphertext.
  - Real subprocess CLI check: `python manage.py run_mega_verification --settings=megalogin.config.worker` runs cleanly with `CREDENTIAL_PRIVATE_KEY` set (and without `CREDENTIAL_PUBLIC_KEY`), refuses to run under web settings (`PROCESS_ROLE="web"`), and leaks zero secrets/emails/keys to stdout/stderr or `megalogin.mega.security` logs.
  - Stale `running` attempt reconciliation via `reconcile_stale_verifications(max_age_seconds=0)` transitions abandoned `running` attempts to `completed` / `unconfirmed` (`failure_code="worker_interrupted"`) and unlocks the link for a fresh attempt.
- [x] Run `uv run --locked pytest -q tests/test_mega_verification_worker.py` and confirm failure.
- [x] Implement `models.py`, generate `0002_mega_verification.py`, update `services.py`, and implement `worker_service.py` and `run_mega_verification.py`.
- [x] Run `uv run --locked python manage.py migrate --noinput`, rollback/re-apply (`migrate mega 0001 --noinput` then `migrate --noinput`), `uv run --locked python manage.py makemigrations --check --dry-run`, `uv run --locked pytest -q tests/test_mega_verification_worker.py tests/test_mega_models_services.py`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`.

**Evidence** 2026-12-07 (`c819fe1`). PostgreSQL 17 migrations (`migrate --noinput`, `migrate mega 0001 --noinput`, `migrate --noinput`, `makemigrations --check --dry-run`) clean. 140 passed across `test_mega_verification_worker.py`, `test_mega_models_services.py`, `test_mega_provider.py`, and `test_mega_crypto.py` (+ 99 existing F-01/F-02/scaffold tests green); `ruff` and `mypy` clean. Independent task review approved.

### Task 3 · Owner verification route, dashboard stage-outcome UI, and authorization/secret-canary web tests

**Files** `src/megalogin/mega/views.py`, `src/megalogin/mega/urls.py`, `src/megalogin/accounts/views.py`, `src/megalogin/templates/accounts/dashboard.html`, `tests/test_mega_verification_views.py`.

**Interfaces**
- Consumes: `owner_required`, `no_store` (`megalogin.accounts.decorators`); `request_mega_link_verification`, `list_owner_mega_links_with_latest_verification`, `VerificationAlreadyInProgressError`, `MegaLinkNotFoundError` (`megalogin.mega.services`).
- Produces HTTP route:
  - `POST /mega/links/<uuid:link_id>/verify/` (`mega_link_verify`) -> `302 /dashboard/?mega=verification_queued` (or `409 Conflict` when an attempt is already active, `404` for unknown `link_id`, `405` on `GET`).
- Dashboard presentation helper (in `megalogin.mega` or `accounts/views.py`) mapping allowlisted `MegaVerificationAttempt` fields (`status`, `signin_outcome`, `signout_outcome`, `overall_outcome`, `failure_code`, `stale_credential_result`) to plain, accessible owner copy and action guidance—never rendering raw exception strings or reading `MegaCredential.ciphertext`.

- [x] Write failing web tests in `tests/test_mega_verification_views.py` covering:
  - Anonymous `GET`/`POST` to `/mega/links/<uuid>/verify/` (existing and unknown UUID) -> `302 /login/`, `Cache-Control: no-store`, zero private content.
  - Authenticated non-owner (regular user and superuser) `GET`/`POST` -> `403`, `Cache-Control: no-store`, body `"Access denied."`, zero private content.
  - CSRF enforcement on `POST /mega/links/<uuid>/verify/` (`403` without token) and `GET` rejection (`405`, `no-store`) for owner.
  - Unknown `link_id` for owner -> `404`.
  - Owner verification flow: `POST /mega/links/<uuid>/verify/` queues attempt (`302 /dashboard/?mega=verification_queued`, `no-store`), `/dashboard/` renders queued status without querying `ciphertext` (`_assert_no_ciphertext_query`); duplicate `POST` while queued/running returns `409 Conflict` with `role="alert"`.
  - Dashboard renders distinct, accurate stage outcomes and guidance for every F-03 outcome:
    - Confirmed sign-in + confirmed sign-out -> `Verified`, `Sign-in: Confirmed`, `Sign-out: Confirmed`, `Automation: Disabled`, explicit statement that verification alone does not establish unattended feasibility or inactivity credit, `Reverify account` action, and `POST /mega/links/<uuid>/automation/` (`action=enable`) still returns `409 Conflict`.
    - Invalid credentials -> `Pending verification`, `Sign-in: Rejected`, `Sign-out: Not attempted`, guidance to update credentials and retry.
    - MFA challenge -> `Authentication required`, `Sign-in: Authentication required`, `Sign-out: Not attempted`, guidance to sign in manually at `https://mega.nz/login`, explicit statement that MFA codes/seeds are not stored.
    - Confirmed sign-in + failed/unconfirmed sign-out -> `Pending verification` (NOT `Verified`), `Sign-in: Confirmed`, `Sign-out: Failed` / `Unconfirmed`, prominent warning (`role="alert"`) that the session may still be open in MEGA.
    - Provider / network / unknown errors and decryption/binding errors -> distinct understandable guidance, NOT `Verified`.
    - Stale result after credential update -> clearly notes previous check was for an older credential version (while preserving unconfirmed sign-out warning if applicable).
    - Cross-link dashboard independence: Link A verified while Link B shows `Authentication required` or `Pending verification` with independent stage outcomes.
  - Secret-canary test across queueing, worker processing, dashboard rendering for every failure outcome, redirect headers, DB `MegaVerificationAttempt` rows, and `megalogin.mega.security` logs.
- [x] Run `uv run --locked pytest -q tests/test_mega_verification_views.py` and confirm failure.
- [x] Implement `link_verify_view`, URL mount, `dashboard_view`/`build_dashboard_context` updates, and `dashboard.html` verification card updates (preserving all existing F-01 and F-02 elements and strict-mode Playwright locators).
- [x] Run `uv run --locked pytest -q tests/test_mega_verification_views.py tests/test_mega_views.py tests/test_owner_access.py tests/test_owner_sessions.py tests/test_owner_setup.py tests/test_scaffold.py`, `uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`, `uv run --locked ruff check .`, and `uv run --locked mypy src manage.py`.

**Evidence** 2026-12-07 (`ef2bcf2`, fix round 1 `428c3b0`). 126 passed in initial web/owner/verification run (+ Chromium `test_mega_link_journey.py` passed unchanged); fix round 1 added stale-display handling for completed older-version attempts after credential rotation and per-card HTML assertions (74 passed across `test_mega_verification_views.py` and `test_mega_views.py`), `check --deploy`, `ruff`, and `mypy` clean. Scoped re-review approved.

### Task 4 · Playwright Chromium verification journey, CI/Alpine worker checks, and full verification

**Files** `tests/browser/test_mega_verification_journey.py`, `scripts/ci/qa.sh`, `scripts/ci/image.sh`, `README.md`, this plan, `docs/ROADMAP.md`.

**Interfaces** End-to-end Chromium journey exercising the real web `live_server` (no `CREDENTIAL_PRIVATE_KEY`) alongside an isolated worker subprocess (`python manage.py run_mega_verification --settings=megalogin.config.worker` with `CREDENTIAL_PRIVATE_KEY` only in the worker subprocess env) and zero external browser network requests (`restrict_to_server`).

- [x] Write `tests/browser/test_mega_verification_journey.py` exercising in Chromium (`service_workers="block"`, external requests aborted):
  - Owner signs in and links two distinct synthetic MEGA accounts (Link A and Link B).
  - Owner clicks **Verify account** on Link A -> `/dashboard/?mega=verification_queued` shows Link A queued while Link B stays untouched -> test runs the isolated worker subprocess with `--scenario invalid_credentials` -> owner reloads `/dashboard/` and sees `Pending verification`, `Sign-in: Rejected`, `Sign-out: Not attempted`, and update-credentials guidance on Link A.
  - Owner updates Link A's credentials, clicks **Verify account** on Link A -> test runs worker subprocess with `--scenario signout_unconfirmed` -> owner reloads `/dashboard/` and sees `Pending verification`, `Sign-in: Confirmed`, `Sign-out: Unconfirmed`, and the open-session warning on Link A.
  - Owner clicks **Verify account** on Link A again -> test runs worker subprocess with `--scenario confirmed` -> owner reloads `/dashboard/` and sees Link A `Verified`, `Sign-in: Confirmed`, `Sign-out: Confirmed`, `Automation` still `Disabled`, explicit copy that verification alone does not establish unattended feasibility or inactivity credit, and **Reverify account** button — while Link B remains `Pending verification`!
  - Owner clicks **Verify account** on Link B -> test runs worker subprocess with `--scenario mfa_required` -> owner reloads `/dashboard/` and sees Link B `Authentication required` with manual MEGA sign-in guidance (`https://mega.nz/login`), while Link A remains `Verified`.
  - Asserts throughout that zero synthetic MEGA passwords, owner passwords, or `CREDENTIAL_PRIVATE_KEY` appear in DOM text, HTML source, URLs, `window.localStorage`, `window.sessionStorage`, or worker stdout/stderr, and `blocked_requests` is empty.
- [x] Update `scripts/ci/qa.sh`, `scripts/ci/image.sh` (preserving LF line endings), and `README.md` to include the isolated worker-role check and local worker instructions.
- [x] Run the full verification suite against disposable PostgreSQL 17:
  - `uv sync --locked`
  - `uv run --locked ruff format --check .`
  - `uv run --locked ruff check .`
  - `uv run --locked mypy src manage.py`
  - `uv run --locked python manage.py check`
  - Isolated worker check (`CREDENTIAL_PRIVATE_KEY=<ephemeral> python manage.py check --settings=megalogin.config.worker`) and negative web `E003` check
  - `uv run --locked python manage.py makemigrations --check --dry-run`
  - `uv run --locked python manage.py migrate --noinput` and `migrate --check`
  - `uv run --locked python manage.py check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`
  - `uv run --locked pytest -q` (all existing 137 tests + all new F-03 unit, PostgreSQL 17, view, and Playwright Chromium suites)
  - `pip-audit --strict --no-deps --disable-pip` against locked export
  - Gitleaks scan (`scripts/ci/secrets.sh`)
  - Alpine `Dockerfile` build, PostgreSQL 17 web + worker checks, and Trivy scan (`scripts/ci/image.sh`)
- [x] Record all verification results in this plan's **Evidence** sections and **Progress log**, mark completed criteria, and update [ROADMAP.md](../ROADMAP.md).

**Evidence** 2026-12-07 (`ea2045c`). All local QA, security, and Alpine container checks passed on disposable PostgreSQL 17: `ruff format --check .`, `ruff check .`, `mypy src manage.py`, web `manage.py check`, worker `manage.py check --settings=megalogin.config.worker` (without `CREDENTIAL_PUBLIC_KEY`), negative web `E003` check (`rc=1`), `makemigrations --check --dry-run`, `migrate --noinput` & `migrate --check`, `check --deploy --fail-level WARNING --settings=megalogin.config.ci_deploy`, full `pytest -q` (**271 passed**, including all 137 existing F-01/F-02/scaffold tests and all 4 Playwright Chromium suites), `pip-audit --strict --no-deps --disable-pip` (0 vulnerabilities across 57 locked packages), Gitleaks `v8.24.3` (`git 7a692f6..HEAD` 6 commits / 233.76 KB + clean archive `dir` 984.51 KB, 0 leaks), LF-only `.sh` check & `bash -n`, and Alpine `Dockerfile` build (`python:3.13-alpine`) + PostgreSQL 17 `mega.0002_mega_verification` migration + web check + worker check + negative `E003` check + Trivy `0.77.0` scan (0 vulnerabilities). Whole-branch final review found zero code bugs. Hosted GitHub Actions `PR baseline` runs upon opening PR.

## Acceptance criteria

| F-03 criterion | Verification mapping |
| --- | --- |
| Simulated MEGA adapter runs strictly under `MEGA_MODE=simulated` behind a worker-owned contract, makes zero external MEGA calls, never touches stored files or account settings, and deterministically simulates confirmed sign-in/sign-out, invalid credentials, MFA, failed/unconfirmed sign-out, account mismatch, and provider/network/unknown errors. | `tests/test_mega_provider.py`, `tests/test_mega_verification_worker.py`, `tests/browser/test_mega_verification_journey.py` (`restrict_to_server`). |
| Strict web/worker key separation: web holds only `CREDENTIAL_PUBLIC_KEY` and `CREDENTIAL_KEY_VERSION` (rejects `CREDENTIAL_PRIVATE_KEY` via `E003`); worker holds `CREDENTIAL_PRIVATE_KEY` (`megalogin.config.worker`, `E005`), decrypts the sealed box, verifies `(owner_id, link_id, credential_version, key_version)` + `account_identifier` binding, and fails closed on missing/invalid key or binding mismatch. | `tests/test_mega_crypto.py`, `tests/test_mega_provider.py`, `tests/test_mega_verification_worker.py`, `scripts/ci/qa.sh`, `scripts/ci/image.sh`. |
| Confirmed sign-in AND confirmed immediate sign-out mark the current credentials `Verified` (`verified_at` and `verified_credential_version == current_credential_version`); automation remains `Disabled`/unavailable with clear copy stating verification alone does not establish unattended feasibility or inactivity credit. | `tests/test_mega_verification_worker.py` (including DB constraints), `tests/test_mega_verification_views.py`, `tests/browser/test_mega_verification_journey.py`. |
| Invalid credentials, MFA (`Authentication required`, manual MEGA guidance, zero persisted MFA codes/seeds), failed/unconfirmed sign-out (explicit open-session warning, blocks verification), and provider/network/unknown errors produce distinct, understandable results; owner can update credentials and retry; each linked account remains independent. | `tests/test_mega_verification_worker.py`, `tests/test_mega_verification_views.py`, `tests/browser/test_mega_verification_journey.py`. |
| PostgreSQL 17 concurrency and staleness invariants block overlapping active verification attempts per link (`409` + partial unique constraint), prevent stale credentials from ever being marked `Verified`, cancel unstarted work cleanly on credential update or unlink, and still close opened sessions if unlinked/updated mid-run. | `tests/test_mega_verification_worker.py` (including `ThreadPoolExecutor` races and mid-flight barriers), `tests/test_mega_verification_views.py`. |
| Anonymous (`302 /login/`), authenticated non-owner (`403`), CSRF (`403`), wrong method (`405`), unknown `link_id` (`404`), and secret-canary non-leakage across HTML, URLs, DB rows, logs, error messages, browser storage, worker output, and CI artifacts all hold. | `tests/test_mega_verification_views.py`, `tests/test_mega_verification_worker.py`, `tests/browser/test_mega_verification_journey.py`, `scripts/ci/secrets.sh`. |
| All existing F-01, F-02, scaffold, and Chromium tests pass unchanged, plus `ruff`, `mypy`, Django deploy checks, PostgreSQL 17 migrations, `pip-audit`, Gitleaks, and Alpine `Dockerfile` build/migration/Trivy checks. | Full local & hosted PR CI run (`scripts/ci/{qa,secrets,image}.sh` + `pip-audit`). |

- [x] All F-03 acceptance criteria above are verified locally against disposable PostgreSQL 17 and on hosted GitHub Actions `PR baseline` (271 passed, all QA/security/Alpine checks green; merged to `main` via PR #5 at `d491575`).
- [x] All 137 existing F-01, F-02, scaffold, and Chromium tests continue to pass unchanged.
- [x] Live MEGA access remains disabled and Phase 4 gates (V-01 through V-03) remain explicitly open.

## Progress log

| Date | Task or milestone | Outcome and evidence | Next step or blocker |
| --- | --- | --- | --- |
| 2026-12-07 | Plan drafted | Created F-03 implementation plan and linked from Phase 5 in [ROADMAP.md](../ROADMAP.md). Verified `main` is clean and pushed at `7a692f6` (`0 0` vs `origin/main`). | Owner review of plan and open decisions before implementing F-03 on a feature branch. |
| 2026-12-07 | Tasks 1–4 implemented & verified locally | Implemented role-aware checks & simulated provider (`89b1a0b`), `MegaVerificationAttempt` model/concurrency/worker/CLI (`c819fe1`), owner verification route & dashboard stage-outcome UI (`ef2bcf2`, `428c3b0`), and Chromium journey + CI/Alpine worker checks (`ea2045c`). All 271 tests (including 4 Chromium suites), `ruff`, `mypy`, `check --deploy`, worker + negative `E003` checks, `pip-audit`, Gitleaks, and Alpine `Dockerfile` build/PG17 web+worker+E003/Trivy passed locally; whole-branch final review found zero code bugs. | Push `feat/mega-account-verification`, open PR, confirm hosted GitHub Actions `PR baseline` is green, merge to `main`, and mark plan **Done**. |
| 2026-12-07 | Merged to `main` (PR #5) | PR #5 merged to `main` at `d491575` with 271 passing tests and green hosted GitHub Actions `PR baseline`. Plan marked **Done**. | Proceed to Phase 5 monthly schedule ([F-06 plan](2026-12-07-monthly-schedule.md)). Cloud and MEGA gates (Phase 4) remain open. |
