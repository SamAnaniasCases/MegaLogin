"""Python seals. Node drains real restricted PG17 logins to a loopback S3 substitute."""

import hashlib
import json
import os
import secrets
import subprocess
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from nacl.exceptions import CryptoError
from nacl.public import PrivateKey, SealedBox
from psycopg import sql
from test_activity_batch import run
from test_activity_execution_worker import (
    _create_link,
    _create_owner,
    _generate_keypair_b64,
    _setup_scheduled_link,
)
from test_backup_requests import backup_key as backup_key

from infra.validation.bucket_stub import BucketStub
from megalogin.activity import backup_requests
from megalogin.activity.backup_requests import request_manual
from megalogin.activity.models import BackupRequest, Execution
from megalogin.mega.provider import SimulatedMegaAdapter, SimulatedScenario
from megalogin.runtime import wake

pytestmark = pytest.mark.django_db(transaction=True)

NODE = """
import {readFileSync} from "node:fs";
import {Client} from "pg";
import {S3Client} from "@aws-sdk/client-s3";
import {exporter,database} from "./exporter/index.ts";
import {Queue} from "./exporter/queue.ts";
import {Bucket,storage} from "./exporter/bucket.ts";
const {env,port,db,headers,slow}=JSON.parse(readFileSync(0,"utf8"));
const pg = role=>new Client({...database(env,role),database:db,host:"127.0.0.1",port:55432,ssl:false});
let count = -1;
const handler=exporter(env,async()=>{
  const s3=new S3Client({...storage(env),endpoint:"http://127.0.0.1:"+port,forcePathStyle:true});
  try {
    let elapsed=0;
    class TimedBucket extends Bucket{
      async read(key){
        const result=await super.read(key);
        elapsed+=600_000;
        return result;
      }
    }
    const bucket=slow?new TimedBucket(s3,env.EXPORT_BUCKET):new Bucket(s3,env.EXPORT_BUCKET);
    return count=await new Queue(pg("backup"),pg("cleanup"),bucket,slow?()=>elapsed:undefined).drain();
  } finally {s3.destroy()}
});
const req=()=>new Request("https://function.invalid/v1/drain",{method:"POST",headers});
for (const change of [{"X-Wake-Sender":"dispatcher"},{"Content-Length":"1"},{"X-Wake-Signature":"bad"},{"X-Wake-Audience":"worker"},{"X-Wake-Extra":"extra"}]){
  const forged=req();
  for (const [k,v] of Object.entries(change)) forged.headers.set(k,v);
  if ((await handler.fetch(forged)).status!==403) process.exit(1);
}
const response = await handler.fetch(req());
if ((await response.text()) || (await handler.fetch(req())).status!==403) process.exit(2);
console.log(JSON.stringify([response.status,count]));
"""


@pytest.fixture
def store():
    return BucketStub()


@pytest.fixture
def export_roles():
    db = connection.settings_dict
    assert (
        db["HOST"] == "127.0.0.1"
        and str(db["PORT"]) == "55432"
        and db["NAME"].startswith("test_")
    )
    passwords = {
        "phase4_backup": secrets.token_hex(32),
        "phase4_cleanup": secrets.token_hex(32),
    }
    roles = [*passwords, "phase4_worker", "phase4_web"]
    with transaction.atomic(), connection.cursor() as cur:
        for role in roles:
            password = passwords.get(role)
            cur.execute(
                sql.SQL("CREATE ROLE {} {}").format(
                    sql.Identifier(role),
                    sql.SQL("LOGIN PASSWORD {}").format(sql.Literal(password))
                    if password
                    else sql.SQL("NOLOGIN"),
                )
            )
        cur.execute(Path("infra/validation/grants.sql").read_text())
    try:
        yield passwords
    finally:
        with transaction.atomic(), connection.cursor() as cur:
            for role in roles:
                cur.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                cur.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@pytest.fixture
def drain(backup_key, store, monkeypatch, export_roles):
    env = {
        "EXPORT_HOST": "ep-local.a1.ap-southeast-1.aws.neon.tech",
        "EXPORT_DATABASE": "megalogin",
        "EXPORT_BUCKET": "synthetic-bucket",
        "SWEEP_TRIGGER_ID": "trigger-" + str(uuid4()),
        "EXPORT_PASSWORD": export_roles["phase4_backup"],
        "CLEANUP_PASSWORD": export_roles["phase4_cleanup"],
        **{
            key: secrets.token_hex(32)
            for key in (
                "EXPORT_ACCESS_ID",
                "EXPORT_ACCESS_SECRET",
                "WAKE_EXPORT_WEB_KEY",
                "WAKE_EXPORT_WORKER_KEY",
            )
        },
    }
    for key in ("WAKE_EXPORT_WEB_KEY", "WAKE_EXPORT_WORKER_KEY"):
        monkeypatch.setenv(key, env[key])
    db = connection.settings_dict
    with store.serve() as port:

        def invoke(headers=None, *, expected=202, slow=False):
            headers = headers or wake.signed_headers(wake.Hop.EXPORT_WEB, uuid4().hex)
            result = subprocess.run(
                ["node", "--input-type=module", "-e", NODE],
                cwd="infra/neon",
                capture_output=True,
                text=True,
                timeout=30,
                env={
                    k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ
                },
                input=json.dumps(
                    dict(
                        env=env,
                        db=db["NAME"],
                        port=port,
                        slow=slow,
                        headers={"Content-Length": "0", **headers},
                    )
                ),
            )
            if result.returncode or result.stderr:
                pytest.fail("Node export contract failed")
            status, count = json.loads(result.stdout)
            assert status == expected
            with connection.cursor() as cur:
                cur.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE usename IN ('phase4_backup','phase4_cleanup')"
                )
                assert cur.fetchone() == (0,)
            return count

        yield invoke


@pytest.fixture
def cleanup(export_roles):
    db = connection.settings_dict
    with psycopg.connect(
        host=db["HOST"],
        port=db["PORT"],
        dbname=db["NAME"],
        user="phase4_cleanup",
        password=export_roles["phase4_cleanup"],
        autocommit=True,
    ) as client:
        assert client.info.server_version // 10000 == 17
        assert client.execute("SELECT current_user, session_user").fetchone() == (
            "phase4_cleanup",
            "phase4_cleanup",
        )
        yield client


@pytest.mark.parametrize("retired", ["deleting", "expired"])
def test_retirement_applies_even_to_table_owner(retired):
    now = timezone.now()
    row = BackupRequest.objects.create(
        category="manual",
        source="old",
        requested_at=now,
        verified_at=now,
        status=retired,
    )
    with pytest.raises(IntegrityError):
        BackupRequest.objects.filter(pk=row.pk).update(status="verified")


@pytest.mark.parametrize("retired", ["deleting", "expired"])
def test_cleanup_cannot_reactivate_retired_backup(cleanup, retired):
    now = timezone.now()
    row = BackupRequest.objects.create(
        category="manual",
        source="old",
        requested_at=now - timedelta(days=61),
        verified_at=now - timedelta(days=60),
        status="verified",
    )
    change = "UPDATE activity_backuprequest SET status=%s WHERE id=%s"
    assert cleanup.execute(change, ("deleting", row.pk)).rowcount == 1
    if retired == "expired":
        assert cleanup.execute(change, ("expired", row.pk)).rowcount == 1
    for target in ["verified", "pending", "running", "retry", "failed", "deleting"]:
        if target != retired:
            with pytest.raises(psycopg.errors.CheckViolation):
                cleanup.execute(change, (target, row.pk))
    row.refresh_from_db()
    assert row.status == retired and row.verified_at == now - timedelta(days=60)


def test_cleanup_can_retire_but_cannot_run_or_verify_exports(cleanup):
    row = BackupRequest.objects.create(
        category="automatic",
        source="stale",
        requested_at=timezone.now() - timedelta(days=60),
        payload=b"sealed",
    )
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        cleanup.execute("UPDATE activity_backuprequest SET verified_at=now()")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        cleanup.execute("SELECT payload FROM activity_backuprequest")
    for target in ["running", "retry", "failed", "expired"]:
        with pytest.raises(psycopg.errors.CheckViolation):
            cleanup.execute("UPDATE activity_backuprequest SET status=%s", (target,))
    cleanup.execute("UPDATE activity_backuprequest SET status='deleting', payload=NULL")
    cleanup.execute("UPDATE activity_backuprequest SET next_attempt_at=now()")
    row.refresh_from_db()
    assert row.status == "deleting" and row.payload is None and row.next_attempt_at
    cleanup.execute(
        "UPDATE activity_backuprequest SET status='expired', next_attempt_at=NULL"
    )
    row.refresh_from_db()
    assert row.status == "expired" and row.verified_at is row.next_attempt_at is None


@pytest.mark.parametrize("role", ["web", "worker"])
def test_signed_empty_hint_only_after_commit(role, settings, monkeypatch, drain):
    settings.HOSTED_WAKES = True
    settings.PROCESS_ROLE = role
    origin = "https://br-local-exporter.compute.cell.ap-southeast-1.aws.neon.tech"
    monkeypatch.setenv("WAKE_EXPORT_URL", origin)
    calls = []

    class Transport:
        sock = None

        def __init__(self, host, timeout):
            self.host = host

        def connect(self):
            pass

        def request(self, method, path, body, headers):
            calls.append((self.host, method, path, body, headers))
            raise ConnectionResetError

        def close(self):
            pass

    monkeypatch.setattr(wake, "HTTPSConnection", Transport, raising=False)
    action = uuid4()
    with transaction.atomic():
        request_manual(action)
        transaction.set_rollback(True)
    with transaction.atomic():
        row = request_manual(action)
        request_manual(action)
        assert not calls
    assert len(calls) == 1 and calls[0][:4] == (origin[8:], "POST", "/v1/drain", b"")
    assert calls[0][4]["X-Wake-Sender"] == role
    assert drain(calls[0][4]) == 1
    row.refresh_from_db()
    assert row.status == "verified" and row.payload is None and row.attempts == 1


def test_exact_limit_sealed_once_and_one_over(backup_key, drain, store, monkeypatch):
    size = 20_000_000

    def dumps(*args, **kwargs):
        # JSON permits trailing whitespace. Preserve the real format 1 document.
        return json.dumps(*args, **kwargs).ljust(size)

    monkeypatch.setattr(backup_requests, "json", SimpleNamespace(dumps=dumps))
    row = request_manual(uuid4())
    size += 1
    assert request_manual(uuid4()).status == "failed"
    assert drain() == 1
    payload = store.objects[row.object_name.hex]
    assert len(payload) == 20_000_048 and payload == row.payload
    assert hashlib.sha256(payload).hexdigest() == row.digest
    encoded = SealedBox(backup_key).decrypt(payload)
    assert len(encoded) == 20_000_000 and json.loads(encoded)["format"] == 1
    with pytest.raises(CryptoError):
        SealedBox(PrivateKey.generate()).decrypt(payload)


def test_final_failed_and_skipped_items_one_monthly_object(backup_key, drain, store):
    public, private = _generate_keypair_b64()
    owner = _create_owner()
    _create_link(owner, public, email="off@example.invalid")
    _setup_scheduled_link(owner, public, private, email="canary@example.invalid")
    adapter = SimulatedMegaAdapter(
        default_scenario=SimulatedScenario.INVALID_CREDENTIALS
    )
    assert run(private, adapter=adapter)["processed"] == 1
    assert run(private)["processed"] == 0
    row = BackupRequest.objects.get(category="monthly")
    assert drain() == 5
    payload = store.objects[row.object_name.hex]
    assert payload == row.payload
    plain = SealedBox(backup_key).decrypt(payload)
    for canary in (b"canary", b"password", b"session", b"ciphertext", b"identifier"):
        assert canary not in plain
    data = json.loads(plain)
    assert set(data) == {
        "format",
        "category",
        "object",
        "created",
        "counts",
        "history",
        "items",
        "links",
    }
    assert data["format"] == 1 and data["object"] == str(row.object_name)
    assert data["counts"] == {"links": 2, "history": 2, "items": 2}
    assert sorted(i["disposition"] for i in data["items"]) == ["failed", "skipped"]


def test_denied_columns_and_unrelated_access_block_before_storage(drain, store):
    with connection.cursor() as cur:
        for role in ("phase4_backup", "phase4_cleanup"):
            cur.execute(
                """SELECT has_column_privilege(%s,'activity_backuprequest','digest','update'),
                has_column_privilege(%s,'activity_backuprequest','object_name','update'),
                has_column_privilege(%s,'activity_backuprequest','source','select'),
                has_column_privilege(%s,'activity_backuprequest','payload','select'),
                has_any_column_privilege(%s,'mega_megalink','select'),
                has_any_column_privilege(%s,'mega_megacredential','select')""",
                [role] * 6,
            )
            assert cur.fetchone() == (
                False,
                False,
                False,
                role == "phase4_backup",
                False,
                False,
            )
        cur.execute("GRANT SELECT(id) ON mega_megalink TO phase4_cleanup")
    request_manual(uuid4())
    assert drain(expected=503) == -1 and not store.calls


@pytest.mark.parametrize("role", ["phase4_cleanup", "phase4_backup"])
def test_unrelated_sequence_access_blocks_before_storage(role, drain, store):
    with connection.cursor() as cur:
        cur.execute(
            sql.SQL(
                "GRANT USAGE, UPDATE ON ALL SEQUENCES IN SCHEMA public TO {}"
            ).format(sql.Identifier(role))
        )
    row = request_manual(uuid4())
    assert drain(expected=503) == -1 and not store.calls
    row.refresh_from_db()
    assert row.status == "pending" and row.attempts == 0


def test_retries_and_resumed_failed_object_cleanup(drain, store):
    row = request_manual(uuid4())
    store.corrupt = lambda b: b[:-1]
    for attempt, minutes in enumerate([5, 30, 0], 1):
        start = timezone.now()
        assert drain() == 0
        row.refresh_from_db()
        assert row.attempts == attempt and not row.verified_at
        if minutes:
            delay = timedelta(minutes=minutes)
            assert start + delay <= row.next_attempt_at <= timezone.now() + delay
            assert drain() == 0
            BackupRequest.objects.update(next_attempt_at=timezone.now())
    assert store.calls.count("PUT") == 3 and not Execution.objects.exists()
    assert row.status == "failed" and row.cleanup_pending
    store.corrupt = None
    store.suspended = True
    assert drain() == 0 and store.objects
    store.suspended = False
    assert drain() == 0 and not store.objects
    row.refresh_from_db()
    assert not row.cleanup_pending and row.status == "failed"


def test_lost_put_and_final_stale_claim_use_readback(drain, store):
    row = request_manual(uuid4())
    store.lose_reply = True
    assert drain() == 1
    assert store.calls.count("PUT") == 1
    row = request_manual(uuid4())
    store.objects[row.object_name.hex] = bytes(row.payload)
    request_manual(uuid4())  # Missing on the last attempt must also avoid a fourth PUT.
    BackupRequest.objects.filter(status="pending").update(
        status="running", claim=uuid4(), attempts=3, next_attempt_at=timezone.now()
    )
    assert drain() == 1 and store.calls.count("PUT") == 1
    row.refresh_from_db()
    assert row.status == "verified" and row.attempts == 3
    assert BackupRequest.objects.filter(status="failed", attempts=3).count() == 1
    assert not Execution.objects.exists()


@pytest.mark.parametrize("attempt,lose_reply", [(1, False), (2, True)])
def test_suspension_after_early_put_reconciles_without_rewriting(
    attempt, lose_reply, drain, store
):
    row = request_manual(uuid4())
    payload = bytes(row.payload)
    if attempt == 2:
        BackupRequest.objects.update(status="retry", attempts=1)
    store.lose_reply = lose_reply
    store.after_put = lambda: setattr(store, "suspended", True)
    assert drain() == 0
    for _ in range(2):
        BackupRequest.objects.update(next_attempt_at=timezone.now())
        assert drain() == 0
    row.refresh_from_db()
    assert row.status == "running" and row.attempts == attempt and row.claim
    assert row.next_attempt_at > timezone.now() and not row.cleanup_pending
    store.suspended = False
    BackupRequest.objects.update(next_attempt_at=timezone.now())
    assert drain() == 1
    row.refresh_from_db()
    assert row.status == "verified" and row.attempts == attempt and row.payload is None
    assert store.calls == ["PUT", "GET", "GET", "GET", "GET"]
    assert store.objects == {row.object_name.hex: payload}


@pytest.mark.parametrize("stale", [True, False])
def test_suspended_readback_preserves_final_upload(stale, drain, store):
    row = request_manual(uuid4())
    if stale:
        store.objects[row.object_name.hex] = bytes(row.payload)
        BackupRequest.objects.update(
            status="running", claim=uuid4(), attempts=3, next_attempt_at=timezone.now()
        )
        store.suspended = True
    else:
        BackupRequest.objects.update(status="retry", attempts=2)
        store.after_put = lambda: setattr(store, "suspended", True)
    assert drain() == 0
    row.refresh_from_db()
    assert row.status == "running" and row.attempts == 3 and row.claim
    assert row.next_attempt_at > timezone.now() and not row.cleanup_pending
    store.suspended = False
    BackupRequest.objects.update(next_attempt_at=timezone.now())
    assert drain() == 1
    row.refresh_from_db()
    assert row.status == "verified" and row.attempts == 3 and row.payload is None
    assert store.calls == ([] if stale else ["PUT"]) + ["GET", "GET"]
    assert row.object_name.hex in store.objects


@pytest.mark.parametrize("expired", [False, True])
def test_late_final_put_reconciled_after_lease(expired, drain, store):
    row = request_manual(uuid4())
    BackupRequest.objects.update(attempts=2, status="retry")
    late = {}

    def delay_commit():
        late.update(store.objects)
        store.objects.clear()

    store.after_put = delay_commit
    store.lose_reply = True
    start = timezone.now()
    assert drain() == 0
    row.refresh_from_db()
    assert row.status == "running" and row.attempts == 3 and row.claim
    assert row.next_attempt_at >= start + timedelta(minutes=15)
    if expired:
        BackupRequest.objects.update(requested_at=timezone.now() - timedelta(days=60))
    assert drain() == 0 and store.calls == ["PUT", "GET"]
    store.objects.update(late)
    BackupRequest.objects.update(next_attempt_at=timezone.now())
    assert drain() == (0 if expired else 1)
    row.refresh_from_db()
    assert row.status == ("expired" if expired else "verified")
    assert row.attempts == 3 and row.payload is None and not row.cleanup_pending
    assert store.calls == ["PUT", "GET", "GET"] + (["DELETE"] if expired else [])
    assert (row.object_name.hex in store.objects) is not expired


def test_definitive_final_put_rejection_still_fails(drain, store):
    row = request_manual(uuid4())
    BackupRequest.objects.update(attempts=2, status="retry")
    store.suspended = True
    assert drain() == 0
    row.refresh_from_db()
    assert row.status == "failed" and row.attempts == 3 and row.cleanup_pending
    store.suspended = False
    assert drain() == 0
    row.refresh_from_db()
    assert not row.cleanup_pending and store.calls.count("PUT") == 1


def test_foreign_collision_and_malformed_payload_never_deleted(drain, store):
    row = request_manual(uuid4())
    foreign = secrets.token_bytes(len(row.payload))
    store.objects[row.object_name.hex] = foreign
    BackupRequest.objects.update(attempts=2)
    damaged = request_manual(uuid4())
    BackupRequest.objects.filter(pk=damaged.pk).update(payload=b"corrupt")
    assert drain() == 0 and store.calls.count("PUT") == 1
    row.refresh_from_db()
    assert row.status == "failed" and "DELETE" not in store.calls
    assert store.objects[row.object_name.hex] == foreign


def test_changed_claim_cannot_be_finalized_by_stale_writer(drain, store):
    row = request_manual(uuid4())
    replacement = uuid4()

    def supplant():
        try:
            BackupRequest.objects.filter(pk=row.pk).update(claim=replacement)
        finally:
            connection.close()

    store.after_put = supplant
    assert drain() == 0
    row.refresh_from_db()
    assert row.claim == replacement and row.status == "running"


def test_pass_budget_stops_new_claims_and_deletions(drain, store):
    for _ in range(3):
        request_manual(uuid4())
    assert drain(slow=True) == 1
    assert BackupRequest.objects.filter(status="pending", attempts=0).count() == 2
    assert drain() == 2
    BackupRequest.objects.update(requested_at=timezone.now() - timedelta(days=60))
    assert drain(slow=True) == 0
    assert len(store.objects) == 2
    assert drain() == 0 and not store.objects


def test_poisoned_cleanup_batch_cannot_starve_later_objects(drain, store):
    rows = BackupRequest.objects.bulk_create(
        [
            BackupRequest(
                category="manual",
                source=uuid4().hex,
                status="deleting",
                requested_at=timezone.now(),
                digest="a" * 64,
            )
            for _ in range(101)
        ]
    )
    for row in rows[:-1]:
        store.objects[row.object_name.hex] = b"x" * 80
    assert drain() == 0 and store.calls == ["GET"] * 100
    assert drain() == 0
    rows[-1].refresh_from_db()
    assert rows[-1].status == "expired" and len(store.objects) == 100


def test_retention_by_request_order_and_age_while_idle(drain, store):
    now = timezone.now()
    for days in [62, 31, 0]:
        backup_requests.enqueue("monthly", uuid4().hex, now=now - timedelta(days=days))
    for category in ("manual", "automatic"):
        for _ in range(3):
            backup_requests.enqueue(category, uuid4().hex, now=now)
    assert drain() == 9 and len(store.objects) == 9
    old = backup_requests.enqueue("monthly", uuid4().hex, now=now - timedelta(days=75))
    assert drain() == 1 and old.object_name.hex not in store.objects
    latest = request_manual(uuid4())
    store.suspended = True
    assert drain() == 0 and len(store.objects) == 9
    latest.refresh_from_db()
    assert latest.status == "retry"
    store.suspended = False
    store.fail_delete = True
    BackupRequest.objects.filter(pk=latest.pk).update(next_attempt_at=timezone.now())
    assert drain() == 1 and len(store.objects) == 10
    assert BackupRequest.objects.filter(status="deleting").count() == 1
    BackupRequest.objects.exclude(category="monthly").update(
        requested_at=timezone.now() - timedelta(days=60)
    )
    store.fail_delete = False
    assert drain() == 0 and len(store.objects) == 3
    assert (
        BackupRequest.objects.filter(status="verified", category="monthly").count() == 3
    )


def test_busy_lock_bounds_and_expired_deletion_batches(drain, store):
    for _ in range(26):
        request_manual(uuid4())
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_lock(472302)")
        try:
            assert drain() == 0 and not store.calls
        finally:
            cur.execute("SELECT pg_advisory_unlock(472302)")
    assert drain() == 25 and drain() == 1
    BackupRequest.objects.bulk_create(
        [
            BackupRequest(
                category="manual",
                source=uuid4().hex,
                status="deleting",
                requested_at=timezone.now(),
                digest="a" * 64,
            )
            for _ in range(101)
        ]
    )
    store.calls.clear()
    assert drain() == 0 and store.calls == ["GET"] * 100
    assert BackupRequest.objects.filter(status="deleting").count() == 1


def test_session_loss_stops_and_fences_inflight_writer(drain, store):
    row = request_manual(uuid4())
    observations = []

    def interrupt():
        try:
            with connection.cursor() as cur:
                cur.execute("""SELECT attempts, status, next_attempt_at > now()+interval '14 minutes',
                    (SELECT bool_and(xact_start IS NULL) FROM pg_stat_activity WHERE usename IN ('phase4_backup','phase4_cleanup'))
                    FROM activity_backuprequest""")
                observations.append(cur.fetchone())
                cur.execute(
                    "SELECT pg_terminate_backend(pid,1000) FROM pg_stat_activity WHERE usename='phase4_backup'"
                )
        finally:
            connection.close()

    store.after_put = interrupt
    assert drain(expected=503) == -1
    assert observations == [(1, "running", True, True)]
    assert store.calls == ["PUT"]
    row.refresh_from_db()
    assert row.status == "running" and drain() == 0
    BackupRequest.objects.update(next_attempt_at=timezone.now())
    assert drain() == 1 and store.calls == ["PUT", "GET"]
