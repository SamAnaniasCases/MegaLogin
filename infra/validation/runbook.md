# Phase 4 rehearsal and decision record

Use disposable synthetic data only. This is a local rehearsal. Do not provision a service or install a schedule. [V-01 and V-02](../../docs/VALIDATION.md) remain open. The 7 December 2026 personal V-03 waiver leaves MEGA permission, inactivity credit and file retention unverified.

## Local evidence

From the checkout with Docker available, build and exercise the Linux runtime.

```sh
docker build -t megalogin:rehearsal .
uv run --locked python infra/validation/local_smoke.py megalogin:rehearsal
```

The script creates an isolated PG17 container, no published ports and disposable role passwords. It creates a one-day local certificate, enforces verify-full, migrates the schema and applies [restricted grants](grants.sql). It probes web login, static assets before and after migration, invalid hosts, credential replacement, role denials, independent commands, stored ciphertext, wrong hostname, invalid CA and idle connections. Each app container has 1 vCPU and 500 MiB. The hosted web probe uses `python -m megalogin.config.start_hosted_web` with an unprivileged PORT in the isolated namespace and trusts forwarded HTTPS only from the configured loopback peer. The original loopback launcher remains available. Each role exits after the probe. No durable object store is involved. Test retention on the shared local directory described in the [README](../../README.md), using synthetic records only.

Run `uv run --locked pytest -q tests/test_validation_scenarios.py tests/test_activity_batch.py` in the isolated development environment. In a fresh shell with simulated flags and the worker settings, run the scheduled command without a browser. For a December fixture enabled before the start, the first due time is 22 December 2026 at 17:00 UTC. Duplicate commands must never repeat an attempt. Check the committed batch and then the separate export. With a lost wake the read-only observer expects a batch by 01:15 and a verified monthly copy by 02:00 Manila. Other requests have a one-hour observation threshold. These are synthetic checkpoints. A failed observation is a separate signal. No real alert is sent.

## Evidence required before operational use

The owner selected the [hosting layout](../../docs/superpowers/specs/2026-12-14-hosting-architecture-design.md) on 14 December 2026. This runbook authorizes local rehearsal only.

Refer to the [Railway Free review](../../docs/hosting-sandbox-research.md) for sources. Confirm the continuing Free plan, no payment method, no trial-only allowance, no paid upgrade, zero charge exposure and hard stops before any proposed experiment. If a condition fails, stop. GitHub Actions remains CI only.

| Question | Evidence to collect after approval | Decision owner |
| --- | --- | --- |
| Three service slots | Railway Free runs the dashboard, restricted dispatcher and private worker. Demonstrate a scheduled wake with the dashboard asleep. Keep the worker private. | Layout approved, verify wake path |
| Scheduler and database | Neon Free PG17 and a Scheduled Function in Singapore. Verify the actual Railway regions, outbound connectivity, TLS and direct sessions for locks. Prove the scheduler holds no application DB credentials. | Providers selected, measure paths |
| On-demand work | Simulate a lost wake for manual testing and verification. Check that a request still queued at 15 minutes expires visibly and stops blocking the link. Require a fresh owner action. Running work follows existing interruption rules. | Owner approved deadline, local implementation pending |
| Late or lost signals | Simulate a cold 502 and lost acknowledgement. Retry only a bounded due check. Reconcile durable claims and the batch before deciding what remains. After midnight mark elapsed opportunities Missed. Test independent observation of no start, outage and last-account failure. | Owner approves independent monitoring and any email separately |
| Backups | Separate Neon Function to a private Railway bucket. Verify restricted database access, readback, failed writes, expiry and cleanup across access suspension. Check the actual monthly transfer and storage limits. | Provider selected, recovery deferred |
| Cost and rollback | Measure web, worker, dispatcher/export, builds, network egress, storage and database use across a complete credit cycle. Reconcile shared monthly credits against actual usage and suspension. Record regions, time, units and remaining margin. Stop triggers first, drain or reconcile claims, disable work, preserve evidence, revoke test access, remove temporary services and verify no ongoing usage. | Owner accepts measured V-01/V-02 evidence |

**Recovery questions skipped for Phase 4** include independent storage, offline encrypted downloads, access during suspension or outage, custody of keys, acceptable recovery time and data loss, final restore and disaster recovery procedures. No restoration is authorized by this checklist. Hosted testing, external delivery and Phase 6 each require a separate decision.
