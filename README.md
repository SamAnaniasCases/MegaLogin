# MegaLogin

MegaLogin is a personal project to help protect the photos and memories I keep in my free MEGA account. I started it because it's easy to forget to sign in, and a long period of inactivity could put those files at risk.

The idea is simple. Once a month, MegaLogin would sign in, immediately sign out, and let me know if I need to step in. The files stay untouched. That plan depends on MEGA confirming that it allows the automated sign-in and counts it as account activity.

Read the [project foundation](docs/PILLAR.md) for more about why MegaLogin exists.

## Run the local scaffold

The entry page shows the signed-out state, and private routes require the bootstrapped owner account. Live MEGA access is disabled.

Use PowerShell on Windows with uv, Docker Compose v2 or later and a running Linux container engine. Free loopback ports 55432 and 8000. From the checkout root, install the locked environment:

```powershell
uv python install 3.13
uv sync --locked
```

On first use with an empty database volume, generate local secrets and an ephemeral credential public key in the startup shell. Keep the database password in your password manager if you intend to reuse the volume. PostgreSQL sets the role password only when it initializes the volume. On subsequent starts, restore that password into the environment. Never set `CREDENTIAL_PRIVATE_KEY` on the web process.

```powershell
$env:POSTGRES_PASSWORD = (uv run --locked python -c "import secrets; print(secrets.token_urlsafe(32))")
$env:DJANGO_SECRET_KEY = (uv run --locked python -c "import secrets; print(secrets.token_urlsafe(64))")
$env:CREDENTIAL_PUBLIC_KEY = (uv run --locked python -c "import base64; from nacl.public import PrivateKey; print(base64.b64encode(bytes(PrivateKey.generate().public_key)).decode())")
$env:CREDENTIAL_KEY_VERSION = "local-v1"
```

Start the database, apply migrations, bootstrap the single owner account (first run on a fresh database), run checks, and start the loopback-only development server. The `--insecure` option lets Django serve local static files with debug disabled.

```powershell
docker compose up --wait -d db
uv run --locked python manage.py migrate --noinput
uv run --locked python manage.py bootstrap_owner
uv run --locked python manage.py check
uv run --locked pytest -q tests/test_scaffold.py
uv run --locked python manage.py runserver 127.0.0.1:8000 --insecure --noreload
```

Open [the local site](http://127.0.0.1:8000/) or check it from a second PowerShell window:

```powershell
$root = 'http://127.0.0.1:8000'
$page = Invoke-WebRequest -UseBasicParsing "$root/"
if ($page.StatusCode -ne 200 -or $page.Content -notmatch 'MegaLogin' -or $page.Content -notmatch 'Signed out') { throw 'Signed-out page check failed' }
$asset = '/static/vendor/bootstrap/bootstrap.min.css'
if (-not $page.Content.Contains($asset)) { throw 'Page is missing its local stylesheet' }
$css = Invoke-WebRequest -UseBasicParsing "$root$asset"
if ($css.StatusCode -ne 200 -or $css.Headers['Content-Type'] -notmatch 'text/css') { throw 'Stylesheet check failed' }
$headers = curl.exe --silent --dump-header - --output NUL "$root/dashboard/"
if (-not ($headers -match 'HTTP/\S+ 302') -or -not ($headers -match '(?im)^Location:\s*/login/\s*$')) { throw "Expected private route to redirect 302 to /login/, got: $headers" }
```

Press Ctrl+C in the startup shell and run `docker compose down` there to stop PostgreSQL and retain its data volume.

Bootstrap 5.3.8 CSS and its MIT license are vendored in `src/megalogin/static/vendor/bootstrap/`. The browser loads the stylesheet from the local server. [Upstream release](https://github.com/twbs/bootstrap/releases/tag/v5.3.8)

### Test simulated MEGA verification locally

To exercise simulated MEGA account verification end to end, generate a matching X25519 keypair once, put only `CREDENTIAL_PUBLIC_KEY` (and `CREDENTIAL_KEY_VERSION`) in the web shell, and keep `CREDENTIAL_PRIVATE_KEY` in a separate worker shell (never set `CREDENTIAL_PRIVATE_KEY` on the web process):

```powershell
# Generate a matching ephemeral keypair (put PUBLIC in the web shell and PRIVATE in the worker shell)
uv run --locked python -c "import base64; from nacl.public import PrivateKey; k = PrivateKey.generate(); print('PUBLIC =', base64.b64encode(bytes(k.public_key)).decode()); print('PRIVATE =', base64.b64encode(bytes(k)).decode())"
```

After queuing verification for a linked account in the dashboard, open a separate PowerShell window with `POSTGRES_PASSWORD`, `DJANGO_SECRET_KEY`, and `CREDENTIAL_PRIVATE_KEY` set (and without `CREDENTIAL_PUBLIC_KEY` or `CREDENTIAL_KEY_VERSION`) and run the simulated verification worker:

```powershell
$env:MEGA_MODE = "simulated"
uv run --locked python manage.py check --settings=megalogin.config.worker
uv run --locked python manage.py run_mega_verification --settings=megalogin.config.worker
# Optional: simulate a specific outcome (e.g. confirmed, invalid_credentials, mfa_required, signout_unconfirmed)
uv run --locked python manage.py run_mega_verification --settings=megalogin.config.worker --scenario=confirmed
```

### Configure simulated monthly schedules locally

Once a linked MEGA account is verified on `/dashboard/`, click **Configure schedule** (or **Edit schedule**) to pick a preferred day of the month (`1–31`) and an IANA time zone (`zoneinfo`, backed by `tzdata`), preview the exact effective next run (local time at `09:00`, UTC equivalent, and any short-month clamping or DST adjustments), and optionally enable the simulated schedule. Live MEGA access and live scheduling remain disabled (`MEGA_MODE=simulated`, `MEGA_LIVE_ENABLED=false`, `MEGA_SCHEDULING_ENABLED=false`, enforced by `megalogin.mega.E004`) while MEGA policy confirmation (V-03) is open.

### Run simulated scheduled MEGA cycles locally

From the separate worker PowerShell window (`POSTGRES_PASSWORD`, `DJANGO_SECRET_KEY`, `CREDENTIAL_PRIVATE_KEY`, and `MEGA_MODE="simulated"`, without `CREDENTIAL_PUBLIC_KEY` or `CREDENTIAL_KEY_VERSION`), run due simulated schedules and overdue/stale reconciliation without contacting live MEGA:

```powershell
$env:MEGA_MODE = "simulated"
uv run --locked python manage.py check --settings=megalogin.config.worker
uv run --locked python manage.py run_scheduled_mega_runs --settings=megalogin.config.worker
# Optional: supply an explicit UTC timestamp (--now) or simulated outcome (--scenario)
uv run --locked python manage.py run_scheduled_mega_runs --settings=megalogin.config.worker --now="2026-12-15T14:00:00Z" --scenario=confirmed
```

`run_scheduled_mega_runs` refuses to run outside `megalogin.config.worker` or if `MEGA_LIVE_ENABLED` or `MEGA_SCHEDULING_ENABLED` is enabled. Simulated success does not prove MEGA inactivity credit, and live MEGA remains disabled throughout Phase 5.

### Run simulated manual MEGA tests locally

For any verified, owner-eligible linked account on `/dashboard/`—even when its monthly schedule is disabled or paused—click **Test now** to queue a one-off simulated sign-in and immediate sign-out test (`POST /mega/links/<uuid:link_id>/test/`). From the separate worker PowerShell window (`POSTGRES_PASSWORD`, `DJANGO_SECRET_KEY`, `CREDENTIAL_PRIVATE_KEY`, and `MEGA_MODE="simulated"`, without `CREDENTIAL_PUBLIC_KEY` or `CREDENTIAL_KEY_VERSION`), process queued manual tests without contacting live MEGA:

```powershell
$env:MEGA_MODE = "simulated"
uv run --locked python manage.py check --settings=megalogin.config.worker
uv run --locked python manage.py run_manual_mega_tests --settings=megalogin.config.worker
# Optional: target a specific link (--link-id) or simulated outcome (--scenario)
uv run --locked python manage.py run_manual_mega_tests --settings=megalogin.config.worker --link-id="<uuid>" --scenario=confirmed
```

`run_manual_mega_tests` leaves the monthly schedule's next planned run (on normal and transient-error runs) and last successful scheduled run unchanged (adverse or interrupted runs safely pause an enabled schedule without touching scheduled history), refuses to run outside `megalogin.config.worker` or when live MEGA or live scheduling is enabled, and keeps live MEGA disabled throughout Phase 5 (simulated success does not prove MEGA inactivity credit).

## Verify a pull request

The workflow runs four jobs on pull requests targeting `main`. Use a clean standalone clone for local reproduction so the secret scanner can read the Git objects inside its read-only checkout mount. On a Linux machine with Docker, Bash, OpenSSL and uv 0.13.13, run the following from the clone root. Free loopback port 55432 for QA. The scripts create fresh PostgreSQL 17 containers, generate temporary values, and remove the containers on exit.

```bash
# Scaffold QA (installs the Chromium runtime and its Linux system dependencies)
bash scripts/ci/qa.sh

# Dependency audit
requirements=$(mktemp)
uv export --locked --no-emit-project --no-hashes -o "$requirements"
uv run --locked pip-audit --strict --no-deps --disable-pip -r "$requirements"
rm "$requirements"

# Secret scan of committed changes and the candidate checkout
export PR_BASE_SHA=$(git rev-parse origin/main)
export PR_HEAD_SHA=$(git rev-parse HEAD)
bash scripts/ci/secrets.sh

# Image migration and scan
bash scripts/ci/image.sh
```

For the browser suite on Windows, use the local setup above with a disposable database. Run `uv run --locked playwright install chromium` once and then `uv run --locked pytest -q`. Pytest starts and stops its own loopback web server.

### Merge checklist

- Check the candidate revision and the four job results: **Scaffold QA**, **Dependency audit**, **Secret scan**, and **Image migration and scan**.
- Require **PR baseline** to pass on that revision. It checks all four results and archives a text summary for seven days. Failed, cancelled and skipped critical jobs block the aggregate check.
- Review changes to workflow permissions and action pins. Resolve scanner findings or document an owner-reviewed exception with the advisory, scope, rationale and expiry. The baseline currently has no exceptions.
- Confirm required-check enforcement on `main` when hosted verification is approved. Until enforcement is confirmed, the owner applies this checklist manually. Private owner access is the first feature queued to use it.
