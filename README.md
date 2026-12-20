# MegaLogin

**Paused by the owner on 20 December 2026.** MegaLogin does not sign in to MEGA or protect accounts from inactivity. The website is a simulation. Continue signing in directly and keep independent backups.

To resume, start with the [project handoff](docs/ROADMAP.md#project-on-hold) and [Phase 6 safety review](docs/plans/2026-12-20-phase-6-mega-integration.md#m2--decide-whether-a-safe-design-exists). Any real-account testing requires fresh, explicit owner approval.

MegaLogin is a personal project to help protect the photos and memories I keep in my free MEGA account. I started it because it's easy to forget to sign in, and a long period of inactivity could put those files at risk.

The idea is simple. Once a month, MegaLogin would sign in, immediately sign out, and let me know if I need to step in. The files stay untouched. MEGA permission, inactivity credit and file retention remain unverified. The owner's [7 December 2026 waiver](docs/VALIDATION.md#v-03--mega-permission-and-inactivity-credit) applies to personal use. Live integration still requires separate approval.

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
$env:MEGA_MODE = "simulated"
$env:MEGA_LIVE_ENABLED = "false"
$env:MEGA_SCHEDULING_ENABLED = "false"
$env:NOTICE_MODE = "simulated"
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

Verification and manual tests expire if still unclaimed 15 minutes after submission. A wake retry keeps the same deadline. Refresh the dashboard to see **Request expired before it started** and the timestamp, then submit a new request if needed. The same rule applies to local command processing. Claimed operations follow the separate interruption rules.

To test synthetic links end to end, prepare a separate worker PowerShell window with the same `POSTGRES_PASSWORD` and `DJANGO_SECRET_KEY` as the web shell. Leave `CREDENTIAL_PUBLIC_KEY` and `CREDENTIAL_KEY_VERSION` unset in the worker. Generate an ephemeral X25519 keypair there before starting the web server or linking any synthetic account. The second command prints only the public key.

```powershell
$env:CREDENTIAL_PRIVATE_KEY = (uv run --locked python -c "import base64; from nacl.public import PrivateKey; print(base64.b64encode(bytes(PrivateKey.generate())).decode())")
uv run --locked python -c "import base64, os; from nacl.public import PrivateKey; k = PrivateKey(base64.b64decode(os.environ['CREDENTIAL_PRIVATE_KEY'])); print(base64.b64encode(bytes(k.public_key)).decode())"
```

In the web shell, replace the scaffold's `CREDENTIAL_PUBLIC_KEY` with that output and keep `CREDENTIAL_KEY_VERSION` set. Start the web server with this public key and keep the worker window open for all simulations. After queuing verification on the dashboard, run the following in the worker window.

```powershell
$env:MEGA_MODE = "simulated"
$env:MEGA_LIVE_ENABLED = "false"
$env:MEGA_SCHEDULING_ENABLED = "false"
$env:NOTICE_MODE = "simulated"
uv run --locked python manage.py check --settings=megalogin.config.worker
uv run --locked python manage.py run_mega_verification --settings=megalogin.config.worker
# Optional: simulate a specific outcome (e.g. confirmed, invalid_credentials, mfa_required, signout_unconfirmed)
uv run --locked python manage.py run_mega_verification --settings=megalogin.config.worker --scenario=confirmed
```

### Configure simulated monthly schedules locally

Use synthetic accounts only. On the dashboard, review any individual schedules awaiting conversion. The preview shows each old date and the first eligible shared date. Confirm to record elapsed periods as Missed and adopt the shared calendar. If a schedule has more than 24 elapsed periods, first confirm a bounded reconciliation of up to 24 periods, then review the refreshed preview before adopting the shared calendar. Paused accounts stay paused. Choose participation separately for each verified account.

The batch starts on the **23rd at 01:00 Asia/Manila** (22nd at 17:00 UTC). Existing participants can run one at a time through the end of the Manila day. Enabling at or after the start joins next month. A recorded attempt or Missed period consumes that month. A late check records missed opportunities without replay. A scoped pass cannot close the batch. Run an unscoped pass to finish outstanding work. The [V-03 waiver](docs/VALIDATION.md#v-03--mega-permission-and-inactivity-credit) covers personal use. Permission, inactivity credit and file retention remain unverified.

### Rehearse encrypted backups locally

Set `MEGA_MODE=simulated`, `NOTICE_MODE=simulated`, `MEGA_LIVE_ENABLED=false` and `MEGA_SCHEDULING_ENABLED=false` in each shell. Before creating synthetic records give web and worker the same **separate** ephemeral backup public key. This example discards its private half. These rehearsal copies cannot be restored.

```powershell
$env:BACKUP_PUBLIC_KEY = uv run --locked python -c "from nacl.public import PrivateKey; import base64; print(base64.b64encode(bytes(PrivateKey.generate().public_key)).decode())"
```

Visit **Backups** for the latest request, verified copies and expiry by category. **Back up now** only queues a snapshot. Changes and completed monthly batches also queue snapshots. A missing or invalid public key records a failed request. Export and cleanup use separate local settings. Use the same disposable database and Django secret, omit credential and recovery keys, and point both processes at the same private directory outside the checkout.

```powershell
$env:LOCAL_BACKUP_DIR = Join-Path ([System.IO.Path]::GetTempPath()) ("ml-" + [guid]::NewGuid())
uv run --locked python manage.py export_backups --settings=megalogin.config.backup --wait-seconds 30
uv run --locked python manage.py prune_backups --settings=megalogin.config.cleanup
```

A pass exports at most 25 requests. A failed wake does not discard the saved request. Cleanup retries deletion of an unverified object without changing its failed status. PostgreSQL delivers a wake hint on commit to a waiting exporter. Invoke again for a backlog, lost wake or retries due after 5 and 30 minutes. Run cleanup even while idle. Each category keeps the latest three verified snapshots. Automatic and manual copies expire after 60 days even if physical cleanup is delayed. Monthly copies have no age limit. No timer or cloud service is installed. See the [local validation runbook](infra/validation/runbook.md).

### Run simulated scheduled MEGA cycles locally

From the separate worker PowerShell window (`POSTGRES_PASSWORD`, `DJANGO_SECRET_KEY`, `CREDENTIAL_PRIVATE_KEY`, and `MEGA_MODE="simulated"`, without `CREDENTIAL_PUBLIC_KEY` or `CREDENTIAL_KEY_VERSION`), run due simulated schedules and overdue/stale reconciliation without contacting live MEGA:

```powershell
$env:MEGA_MODE = "simulated"
uv run --locked python manage.py check --settings=megalogin.config.worker
uv run --locked python manage.py run_scheduled_mega_runs --settings=megalogin.config.worker
# Optional: supply an explicit UTC timestamp (--now) or simulated outcome (--scenario)
uv run --locked python manage.py run_scheduled_mega_runs --settings=megalogin.config.worker --now="2026-12-22T17:00:00Z" --scenario=confirmed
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

### Read activity and scheduled issues

Choose **View activity** on an account or **All activity** to filter the last 12 months by account, activity type or scheduled issues. **Current status** shows verification and automation separately. If automation is paused, follow the reason shown before re-enabling it. A historical result can describe earlier credentials.

| Result | What MegaLogin observed in simulation |
| --- | --- |
| Successful | Sign-in to the intended account and sign-out both succeeded. |
| Partial | Sign-in succeeded but closure failed or could not be confirmed. A session may still be open. Review active sessions directly in MEGA. |
| Failed | The attempt failed, for example after a rejection, a challenge or an account mismatch. Read both stages. |
| Missed | The scheduled local day passed without an attempt. Neither stage ran. |
| Unconfirmed | The worker lacks a reliable result, for example after an interruption. |

**Last confirmed sign-in** includes verification, manual tests and scheduled runs, even a partial result. **Last successful scheduled run** advances only after a qualifying scheduled cycle confirms both stages. A miss changes neither date. Queued, running and cancelled work appears separately.

### Capture simulated notices and prune activity

Missed, failed, partial and unconfirmed scheduled runs create attention notices. The scheduled command also checks for due notices. For an independent pass, run these commands from the isolated worker shell above, even with the website closed. Use only synthetic accounts and a disposable local database.

```powershell
$env:NOTICE_MODE = "simulated"
uv run --locked python manage.py deliver_owner_notices --settings=megalogin.config.worker
uv run --locked python manage.py prune_activity_history --settings=megalogin.config.worker
```

- Each capture pass handles up to 25 items. **Pending capture** awaits a worker. **Captured in simulation** records local capture only. No email or other external message is sent, and capture does not resolve the underlying issue.
- For due notices, use `--scenario=rejected` to see **Capture failed**. A later pass can retry after 5 minutes, then 30 minutes after the second rejection, with three attempts total. `--scenario=uncertain` or a claim abandoned for 15 minutes produces **Capture unconfirmed** on processing or recovery. The worker never retries an ambiguous capture or repeats sign-in to deliver a notice. Use `--now` with an offset-aware timestamp to advance simulated time. Nothing retries while workers are stopped.
- Pruning removes up to 100 expired terminal activity records per pass and their notices. It preserves active claims, protected schedule periods and the separate confirmation dates. Run again for larger backlogs. Removing a link deletes its history and notices immediately.

Keep an independent reminder to [sign in directly through MEGA](https://mega.nz/login). Act promptly if a run is missed or uncertain. These observations cannot establish MEGA inactivity credit or file retention. External receipt, timely alerts during worker outages, independent monitoring and hosting costs still need verification before release.

## Rehearse Phase 4B locally

Use Docker with Linux containers, Python 3.13 via uv, Node 24 and npm. The following commands install development dependencies and run isolated rehearsals. They create no provider resources or schedules. No application keys, Neon login or Railway login are needed. The rehearsal generates disposable credentials and exercises only simulated operations.

```powershell
uv sync --locked
npm --prefix infra/neon ci
npm --prefix infra/neon run build
docker pull postgres:17
docker pull node:24-alpine@sha256:0b019592717d952c939500c73f855a8441f7b6d0b9ad4b4cdcaf086c7de477c4
docker build -t megalogin:phase4b .
uv run --locked python infra/validation/local_smoke.py megalogin:phase4b
uv run --locked python infra/validation/hosted_smoke.py megalogin:phase4b
```

The first script checks five database roles, TLS, static files and the private worker. The second uses the Node scheduler and exporter with a local dispatcher, worker, database and bucket substitute. It leaves the website off. Read the [measurements and limits](docs/VALIDATION.md#15-december-2026--phase-4b-synthetic-rehearsal) before interpreting elapsed times. A 202 acknowledges a wake. Verify completion separately in the batch and export records.

For the full test suite use a **fresh disposable PostgreSQL 17 cluster** bound to `127.0.0.1:55432`. The exporter tests create and remove cluster roles on that instance. Never share a cluster across concurrent suites. Keep all [hosted examples](infra/validation/hosted-environment.md) inert. Follow the [validation runbook](infra/validation/runbook.md) for boundaries and future approval gates.

## Verify a pull request

The workflow runs four checks and a summary job on pull requests targeting `main`. Use a clean standalone clone for local reproduction so the secret scanner can read the Git objects inside its read-only checkout mount. On a Linux machine with Docker, Bash, OpenSSL, Node 24, npm and uv 0.13.13, run the following from the clone root. Free loopback port 55432 for QA. The scripts create fresh PostgreSQL 17 containers, generate temporary values, and remove the containers on exit.

```bash
# Install and verify the two Node Functions before Python integration tests
bash scripts/ci/functions.sh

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

For the full suite on Windows, use the local setup above with a disposable PostgreSQL cluster. Run `npm --prefix infra/neon ci` and `uv run --locked playwright install chromium` before `uv run --locked pytest -q`. Pytest starts and stops its own loopback web server.

### Merge checklist

- Check the candidate revision and the four job results: **Scaffold QA**, **Dependency audit**, **Secret scan**, and **Image migration and scan**.
- Require **PR baseline** to pass on that revision. It checks all four results and archives a text summary for seven days. Failed, cancelled and skipped critical jobs block the aggregate check.
- Review changes to workflow permissions and action pins. Resolve scanner findings or document an owner-reviewed exception with the advisory, scope, rationale and expiry. The baseline currently has no exceptions.
- Confirm required-check enforcement on `main` when hosted verification is approved. Until enforcement is confirmed, the owner applies this checklist manually. Private owner access is the first feature queued to use it.
