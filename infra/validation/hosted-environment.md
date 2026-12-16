# Hosted environment review

**Local proposal only.** No account, provisioning, deployment, trigger registration, external signal or live access is authorized. The [runbook](runbook.md#hosted-rehearsal-gates) covers approvals, witnessed tests and teardown. Keep V-01 and V-02 open.

## Manual website first

Use the web and worker inventories only, with the four modes below. On each service **remove** the names in the manual omit list entirely, even empty assignments. Add only `HOSTED_STAGE=manual`. The services and omit arrays are operator instructions. Both services require the paired queued key, only web gets the private worker URL. Use the unchanged isolated migration process without HOSTED_STAGE. No dispatcher, Functions, bucket, schedule registration or outside monitoring is required for this attended stage. Keep the worker private. Follow the [manual checks and transition](runbook.md#attended-manual-website).

The remaining inventory describes full operation. Stage must be absent in full operation. An empty string or any explicit value other than manual is invalid. Both stages require the same build, placement, proxy and database safeguards. Confirm [edge isolation](../../docs/phase-4c-provider-review.md#railway-edge-verification-at-m6-and-m7) separately.

## Apply and verify after separate approval

The [web](../railway/web.toml), [dispatcher](../railway/dispatcher.toml) and [worker](../railway/worker.toml) files are inert checklists. [Railway excludes new services from legacy Config as Code](https://docs.railway.com/infrastructure-as-code) and ends legacy reads on 1 January 2027. No provider consumes these inventories. Stop if any control below cannot be verified.

1. Confirm [continuing cardless Free](https://docs.railway.com/pricing/free-plan), one project, one environment, three services, one private bucket, assigned regions and a hard stop on shared credit exhaustion. No custom domain, region override, Railway cron, extra service, paid fallback or trial dependency. Keep the repository disconnected and image auto-updates, previews and automatic releases off. GitHub Actions runs checks only.
2. Compare each dashboard source with the same manually reviewed revision and root [Dockerfile](../../Dockerfile). Restrict build inputs per [.dockerignore](../../.dockerignore). Review the effective upload separately. Exclude environment files, repository metadata, tests and rehearsal artifacts. Use no secret build arguments, mounts or service references. [Sealed variables still reach builds](https://docs.railway.com/variables). The [Dockerfile](https://docs.railway.com/builds/dockerfiles) declares no `ARG`. Verify with harmless canaries that build steps, logs, caches, provenance and image layers cannot expose runtime values before supplying any disposable keys. Record resulting image digests and investigate differences. [Private registry credentials require Pro](https://docs.railway.com/builds/private-registries). Do not publish the image or upgrade.
3. Under deployment settings, compare the [start command](https://docs.railway.com/deployments/start-command) literally, without shell expansion. Use one replica, [serverless sleep](https://docs.railway.com/deployments/serverless), [Never restart](https://docs.railway.com/deployments/restart-policy), no pre-deploy hook, no polling or warm-up probes. Verify effective command, process count, restart behavior, service limits and eventual sleep after outbound traffic ceases. Treat a crash as an incident. A worker boot can resume pending receipts.
4. Compare per-service variables and networking with the matrix below before applying any staged change. Verify the effective settings again after a separately approved manual release. Check names and privilege denials without dumping values, IDs or requests. Reject unexpected credentials and access through any alternate ingress. Include provider request logs in the privacy check.

## Who may reach each process

| Process | Ingress and check | Outbound authority |
| --- | --- | --- |
| Web | Railway HTTPS domain to port 8080. Verify exact host, matching HTTPS CSRF origin and a narrow, proven proxy peer CIDR. Reject bypasses and spoofed headers. Require owner login for private operations. | `phase4_web`, public encryption keys, queued worker wakes and export hints |
| Dispatcher | Separate Railway HTTPS domain to port 8080. Accept only signed scheduler POST `/v1/due`. Reject other paths and unsigned input. | One private due POST per accepted request. No Django, database, account or storage credentials |
| Worker | [Private DNS](https://docs.railway.com/networking/private-networking) only, service named `worker`, listener `[::]:8000`. No public domain, TCP proxy or public route. Test signed dispatcher POST `/v1/due` and web POST `/v1/queued` separately and reject swapped senders. | `phase4_worker`, synthetic credential private key, backup public key and export hints |
| Scheduler | Neon edge POST `/schedule` for three reviewed IDs only | HTTPS dispatcher origin under `up.railway.app` only. No application database or bucket |
| Exporter | Neon edge POST `/sweep` for its own ID or signed web or worker POST `/v1/drain` | `phase4_backup` and `phase4_cleanup` with separate logins, one bucket over HTTPS. No worker route, account or decryption access |
| Migration | No listener. One isolated operator process using `megalogin.config.hosted_migration` | `phase4_migration` for schema changes and one authorized synthetic owner bootstrap on an empty installation. Remove access afterward |

## Runtime inventory

Combine `[modes]` with exactly one service's `[env]` or one named process table below. Policy entries are review conditions. Angle brackets denote empty slots, never values to use. Keep the four mode settings literal on all six processes. Live switches do not stop synthetic work.

```toml
[policy]
plan = "cardless-free"
paid_fallback = false
auto_deploy = false
build_secrets = []
application_project_functions = false
function_host_project = "separate-empty-per-function"
teardown = [
  "disable-triggers-and-hints", "stop-claims", "reconcile", "revoke",
  "inventory-objects", "remove-approved-fixtures", "verify-absence-and-cycle-close",
]

[manual]
HOSTED_STAGE = "manual"
services = ["web", "worker"]
omit = ["WAKE_EXPORT_URL", "WAKE_EXPORT_WEB_KEY", "WAKE_EXPORT_WORKER_KEY", "WAKE_DUE_KEY"]

[modes]
MEGA_MODE = "simulated"
MEGA_LIVE_ENABLED = "false"
MEGA_SCHEDULING_ENABLED = "false"
NOTICE_MODE = "simulated"

[migration]
DJANGO_SECRET_KEY = "<migration_DJANGO_SECRET_KEY>"
POSTGRES_HOST = "<POSTGRES_HOST>"
POSTGRES_PORT = "5432"
POSTGRES_DB = "<POSTGRES_DB>"
POSTGRES_USER = "phase4_migration"
POSTGRES_PASSWORD = "<migration_POSTGRES_PASSWORD>"
POSTGRES_SSLMODE = "verify-full"
POSTGRES_SSLROOTCERT = "<POSTGRES_SSLROOTCERT>"

[scheduler]
APP_DB_ENDPOINT_SHA256 = "<APP_DB_ENDPOINT_SHA256>"
FUNCTION_DB_ENDPOINT_ID = "<scheduler_FUNCTION_DB_ENDPOINT_ID>"
WAKE_SCHEDULER_KEY = "<WAKE_SCHEDULER_KEY>"
WAKE_DISPATCHER_URL = "<WAKE_DISPATCHER_URL>"
MONTHLY_TRIGGER_ID = "<MONTHLY_TRIGGER_ID>"
RECONCILE_TRIGGER_ID = "<RECONCILE_TRIGGER_ID>"
MISSED_TRIGGER_ID = "<MISSED_TRIGGER_ID>"

[exporter]
FUNCTION_DB_ENDPOINT_ID = "<exporter_FUNCTION_DB_ENDPOINT_ID>"
EXPORT_HOST = "<EXPORT_HOST>"
EXPORT_DATABASE = "<EXPORT_DATABASE>"
EXPORT_PASSWORD = "<EXPORT_PASSWORD>"
CLEANUP_PASSWORD = "<CLEANUP_PASSWORD>"
EXPORT_BUCKET = "<EXPORT_BUCKET>"
EXPORT_ACCESS_ID = "<EXPORT_ACCESS_ID>"
EXPORT_ACCESS_SECRET = "<EXPORT_ACCESS_SECRET>"
WAKE_EXPORT_WEB_KEY = "<WAKE_EXPORT_WEB_KEY>"
WAKE_EXPORT_WORKER_KEY = "<WAKE_EXPORT_WORKER_KEY>"
SWEEP_TRIGGER_ID = "<SWEEP_TRIGGER_ID>"
```

Use the same direct Singapore PG17 database and verified host for Django and the exporter. Require an absolute trusted CA bundle path for Django, verified Node TLS and [role denial tests](grants.sql). Use unique passwords and Django secrets of at least 50 characters. Generate separate disposable credential and backup key pairs. Only the worker gets the synthetic credential private key. No process gets the backup private key. Give each matching pair of wake endpoints its own random 32-byte lowercase hex key. Use HTTPS origins without paths, including the Singapore exporter Function origin for both hint senders.

## Disabled triggers and stop controls

Review the [scheduler](../neon/scheduler/neon.ts) and [exporter](../neon/exporter/neon.ts) separately. Build the two Node 24 bundles from the locked dependencies without runtime variables. No CI deployment. Follow the [three-project approval gates](../../docs/phase-4c-provider-review.md#permission-checks-before-real-configuration). Use only the application project for Django and EXPORT_HOST. For scheduler compute APP_DB_ENDPOINT_SHA256 offline over the lowercase application endpoint label including `ep-` and excluding `-pooler`, suffix and newline. Use 64 lowercase hex characters. Never supply the application hostname or credentials to scheduler.

Pin each Function to its own distinct isolated project endpoint using FUNCTION_DB_ENDPOINT_ID (direct endpoint label, no pooler suffix). This is required whenever either automatic URL is present. When no host database exists omit the pin and both URLs. Do not configure URL overrides. If Neon injects DATABASE_URL or DATABASE_URL_UNPOOLED, verify the credential belongs exclusively to that empty host project. Reject empty, inconsistent, ambiguous or application endpoint values before use. Accepted forms are deliberately narrow. Require lowercase postgres or postgresql scheme, literal unescaped user and database names (letters, digits, underscore or hyphen), an unreserved password, one Singapore hostname, optional port 5432 and no path beyond the database. Only sslmode=require and channel_binding=require may appear, once each. A single terminal -pooler is allowed on DATABASE_URL only. If both URLs exist, the endpoint, DNS suffix, database and credentials must agree. An unsupported format returns HTTP 503 before any wake or drain. Investigate only field presence and boolean checks. Injected URLs never configure a client. Endpoint and digest equality checks cannot prove project ownership. Revalidate after every change.

Require [Neon CLI 9.3.2+ and config 1.14.0+](https://neon.com/docs/reference/neon-ts#triggers) to honor disabled triggers. Verify all remote and inherited triggers, including any omitted locally. Bind each placeholder only to its unique provider ID. Confirm [edge header stripping](https://neon.com/docs/compute/functions/triggers/overview), exact name, path, invocation and UTC occurrence. Keep all four off.

| Trigger | UTC occurrence | Role |
| --- | --- | --- |
| monthly | 22nd 17:00 | 23rd 01:00 Manila due check |
| reconcile | 22nd 17:20 | Reconcile interrupted work |
| missed | 23rd 16:05 | Mark elapsed opportunities after Manila midnight |
| sweep | Every hour at minutes 15 and 45 | Drain sealed requests and pending cleanup |

Provider retries can arrive out of order for up to 72 hours. A successful delivery ends those retries. The scheduler and queued web sender each allow three attempts at 0, 2 and 6 seconds within eight seconds. An export hint gets one try. A wake receipt never proves completion. Export writes allow three attempts, with 5- and 30-minute retry delays and a 15-minute stale lease. Verify uncertain writes by readback before further action.

On any failed gate, disable triggers, block ingress and hint senders including pending retries, and prevent new worker and exporter claims. Keep restarts off. Follow [abort and teardown](runbook.md#abort-and-teardown) through reconciliation, authorized cleanup and verified absence. Do not restart to replay uncertain activity.
