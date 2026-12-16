"""Disposable Phase 4B rehearsal. Run from repository root with a local Alpine image."""

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from nacl.public import PrivateKey

if __package__:
    from . import usage
    from .local_smoke import docker, encode
else:
    import usage
    from local_smoke import docker, encode

NODE = "node:24-alpine@sha256:0b019592717d952c939500c73f855a8441f7b6d0b9ad4b4cdcaf086c7de477c4"
LAB = Path(__file__).resolve().parent
MODES = dict(
    MEGA_MODE="simulated",
    NOTICE_MODE="simulated",
    MEGA_LIVE_ENABLED="false",
    MEGA_SCHEDULING_ENABLED="false",
)
LOOP = "127.0.0.1"
CA = "/tmp/ca.crt"


def key():
    return secrets.token_hex(32)


def relay(watch, due, signals, *, drop=False):
    for signal in signals:
        if signal not in {
            "trigger",
            "database unavailable",
            "receipt",
            "completed",
            "adverse",
            "exported",
        }:
            raise ValueError("Unexpected monitor signal")
        if drop and signal in {"completed", "adverse", "exported"}:
            continue
        watch.record(due, signal)


def check_bucket(objects, monthly):
    assert set(objects) == {monthly}


@contextmanager
def commit_signals():
    """Instrument disposable tables only. PG delivers NOTIFY on commit, never rollback."""
    from django.db import connection

    events = []

    def notified(message):
        if message.channel == "rehearsal":
            events.append(message.payload)

    with connection.cursor() as c:
        c.execute("""
        CREATE FUNCTION rehearsal_signal() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE signal text := TG_ARGV[0];
        BEGIN
            IF signal='completed' THEN
                IF EXISTS (SELECT FROM activity_batchitem WHERE batch_id=NEW.id
                    AND disposition IN ('partial','unconfirmed','missed','failed')) THEN
                    signal:='adverse';
                END IF;
            END IF;
            PERFORM pg_notify('rehearsal',signal);
            RETURN NULL;
        END $$;
        CREATE TRIGGER committed_receipt AFTER INSERT ON activity_workerwake
            FOR EACH ROW EXECUTE FUNCTION rehearsal_signal('receipt');
        CREATE TRIGGER committed_batch AFTER UPDATE OF completed_at ON activity_monthlybatch
            FOR EACH ROW WHEN (OLD.completed_at IS NULL AND NEW.completed_at IS NOT NULL)
            EXECUTE FUNCTION rehearsal_signal('completed');
        CREATE TRIGGER committed_export AFTER UPDATE OF verified_at ON activity_backuprequest
            FOR EACH ROW WHEN (NEW.category='monthly' AND NEW.status='verified'
                AND OLD.verified_at IS NULL AND NEW.verified_at IS NOT NULL)
            EXECUTE FUNCTION rehearsal_signal('exported');
        LISTEN rehearsal;
        """)
        conn = connection.connection
        conn.add_notify_handler(notified)

        def receive():
            c.execute("SELECT 1")
            received = events.copy()
            events.clear()
            return received

        try:
            yield receive
        finally:
            conn.remove_notify_handler(notified)
            c.execute("UNLISTEN rehearsal; DROP FUNCTION rehearsal_signal() CASCADE;")


def main(image):
    if not re.fullmatch(r"megalogin(?:-ci)?:[a-zA-Z0-9_.-]+", image):
        raise ValueError("Require a local MegaLogin image.")
    if not __debug__:
        raise RuntimeError("Rehearsal requires assertions enabled.")
    sys.path.insert(0, str(LAB.parents[1] / "src"))
    from megalogin.activity.observer import Collector

    now = datetime.now(UTC) - timedelta(days=2)
    expected = now.replace(day=22, hour=17, minute=0, second=0, microsecond=0)
    if expected > now:
        expected = (expected.replace(day=1) - timedelta(days=1)).replace(day=22)
    offline = Collector()
    offline.expect(expected)
    monitors = {n: (Collector(), Collector()) for n in (1, 5, 2)}
    for pair in monitors.values():
        for monitor in pair:
            monitor.expect(expected)
    name = "ml-hosted-" + secrets.token_hex(6)
    passwords = {
        role: key() for role in ["migration", "worker", "web", "backup", "cleanup"]
    }
    with ExitStack() as cleanup:
        ca = Path(cleanup.enter_context(tempfile.TemporaryDirectory())) / "ca.crt"
        docker("image", "inspect", image, "--format", "{{.Os}}")
        docker("volume", "create", name)
        cleanup.callback(docker, "volume", "rm", name)
        # Copy only the Alpine runtime. The installed, locked JS dependencies are read-only.
        docker(
            "run",
            "--rm",
            "--pull=never",
            "--network",
            "none",
            "-v",
            name + ":/node",
            NODE,
            "sh",
            "-ec",
            "cp -L /usr/local/bin/node /usr/lib/libstdc++.so.6 /usr/lib/libgcc_s.so.1 /node/",
        )
        docker(
            "run",
            "--pull=never",
            "-d",
            "--network",
            "none",
            "--name",
            name,
            "--tmpfs",
            "/var/lib/postgresql/data",
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            "POSTGRES_USER=megalogin",
            "postgres:17",
            env=dict(os.environ, POSTGRES_PASSWORD=key()),
        )
        cleanup.callback(docker, "rm", "-f", name)
        docker(
            "exec",
            "-u",
            "postgres",
            name,
            "sh",
            "-ec",
            "until pg_isready -q -U megalogin -h 127.0.0.1; do sleep 0.2; done; "
            "openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=db.invalid "
            "-addext subjectAltName=IP:127.0.0.1,DNS:db.invalid -keyout /tmp/server.key "
            "-out /tmp/server.crt && chmod 600 /tmp/server.key",
        )
        docker("cp", name + ":/tmp/server.crt", str(ca))

        def sql(statement):
            return docker(
                "exec",
                "-i",
                name,
                "psql",
                "-XAt",
                "-U",
                "megalogin",
                "-v",
                "ON_ERROR_STOP=1",
                data=statement,
            )

        sql(
            """ALTER SYSTEM SET ssl_cert_file='/tmp/server.crt';
ALTER SYSTEM SET ssl_key_file='/tmp/server.key';
ALTER SYSTEM SET ssl=on;
SELECT pg_reload_conf();"""
            + "".join(
                f"CREATE ROLE phase4_{role} LOGIN PASSWORD '{value}';"
                for role, value in passwords.items()
            )
            + "GRANT CREATE ON SCHEMA public TO phase4_migration;"
        )
        print("PostgreSQL", sql("SHOW server_version;"), flush=True)
        runtime = ["--network", "container:" + name, "-v", f"{ca}:{CA}:ro"]
        migrate = dict(
            MODES,
            POSTGRES_HOST=LOOP,
            POSTGRES_PORT="5432",
            POSTGRES_DB="megalogin",
            POSTGRES_USER="phase4_migration",
            POSTGRES_PASSWORD=passwords["migration"],
            POSTGRES_SSLROOTCERT=CA,
            DJANGO_SECRET_KEY=key(),
        )
        docker(
            "run",
            "--rm",
            "--pull=never",
            *runtime,
            *[arg for k in migrate for arg in ("-e", k)],
            image,
            "python",
            "manage.py",
            "migrate",
            "--settings=megalogin.config.hosted_migration",
            "--noinput",
            env={**os.environ, **migrate},
        )
        sql((LAB / "grants.sql").read_text())
        runner = name + "-runner"
        cleanup.callback(docker, "rm", "-f", runner)
        result = subprocess.run(
            [
                "docker",
                "run",
                "--name",
                runner,
                "--pull=never",
                "-i",
                *runtime,
                "-v",
                name + ":/node:ro",
                "-v",
                f"{LAB}:/lab:ro",
                "-v",
                f"{LAB.parent / 'neon'}:/functions:ro",
                image,
                "python",
                "-u",
                "/lab/hosted_smoke.py",
                "--inside",
            ],
            input=json.dumps([passwords, expected.isoformat()]),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=240,
        )
        for line in result.stdout.splitlines():
            if line.startswith("monitor "):
                n, signals = json.loads(line.removeprefix("monitor "))
                complete, dropped = monitors[n]
                relay(complete, expected, signals)
                relay(dropped, expected, signals, drop=True)
            else:
                print(line, flush=True)
        if result.returncode:
            raise RuntimeError("Isolated rehearsal failed")
        assert (
            sql("SELECT count(*) FROM pg_stat_activity WHERE usename LIKE 'phase4_%';")
            == "0"
        )
        docker("stop", name)
        for container in (runner, name):
            assert (
                docker("inspect", "--format", "{{.State.ExitCode}}", container) == "0"
            )
    print("Runner and PG exited 0. No remaining application sessions.")
    deadline = expected + timedelta(hours=1)
    for n, (complete, dropped) in monitors.items():
        assert complete.check(expected, deadline) == (
            {"completed adverse"} if n == 2 else set()
        )
        assert dropped.check(expected, deadline) == {"missing commit", "missing export"}
    assert offline.check(expected, deadline) == {"missing trigger", "missing export"}
    assert offline.check(expected, deadline, observing=False) == {"missing observation"}
    print(
        "Host verified committed and dropped signals, missing first signal and monitor outage offline."
    )


def service(role, fault, at):
    from http.client import HTTPConnection
    from threading import Thread
    from wsgiref.simple_server import WSGIRequestHandler, make_server

    from megalogin.runtime import wake

    class Quiet(WSGIRequestHandler):
        def log_message(self, *args):
            pass

    wake.time = at.timestamp
    if role == "dispatcher":
        from megalogin.runtime import dispatcher as target

        wake.HTTPConnection = lambda host, port, timeout: HTTPConnection(
            LOOP, port, timeout=timeout
        )
        port = 8001
    else:
        from django.utils import timezone

        from megalogin.runtime import worker as target

        timezone.now = lambda: at + timedelta(minutes=int(os.environ.get("OFFSET", 0)))

        # The worker entry point initializes Django before importing the models.
        from django.db import OperationalError

        from megalogin.activity import worker_service
        from megalogin.mega.provider import SimulatedMegaAdapter, SimulatedScenario

        port = 8000
        wake.HTTPSConnection = lambda host, timeout: HTTPConnection(
            LOOP, 8002, timeout=timeout
        )
        accept = target._accept

        def measured_accept(environ):
            try:
                return accept(environ)
            except OperationalError:
                print("database unavailable", flush=True)
                raise

        target._accept = measured_accept

        class Counted(SimulatedMegaAdapter):
            def sign_in(self, **kwargs):
                # Only synthetic roster ordinals leave the process.
                print("in", int(kwargs["account_identifier"].split("@")[0]), flush=True)
                return super().sign_in(**kwargs)

            def sign_out(self, **kwargs):
                print("out", flush=True)
                return super().sign_out(**kwargs)

        worker_service.get_mega_provider_adapter = lambda: Counted(
            default_scenario=SimulatedScenario.SIGNOUT_FAILED
            if fault == "after_commit"
            else SimulatedScenario.CONFIRMED
        )
        persist = worker_service._persist_scheduled_result

        def interrupt(*args, **kwargs):
            if fault == "after_commit":
                persist(*args, **kwargs)
            os._exit(42)

        if fault == "before_intent":
            worker_service._claim_next_due_schedule = interrupt
        if fault in ("before_commit", "after_commit"):
            worker_service._persist_scheduled_result = interrupt
    with make_server(LOOP, port, target.application, handler_class=Quiet) as server:
        t = Thread(target=server.serve_forever, args=(0.01,))
        t.start()
        print("ready", flush=True)
        sys.stdin.readline()
        if role == "worker":
            target.supervisor.join(15)
            # Sample while both listeners are still up. Exclude delayed TCP ACKs.
            time.sleep(0.2)
            before = network()
            time.sleep(1)
            print("idle", network() - before, flush=True)
        server.shutdown()
        t.join()


@contextmanager
def listener(role, env, at, stats, fault=""):
    start = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, "-u", __file__, role, fault, at.isoformat()],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env={"PYTHONPATH": "/app/src", **MODES, **env},
    )
    try:
        if proc.stdout.readline().strip() != "ready":
            raise RuntimeError("Listener failed")
        stats["boot_s"].append(round(time.monotonic() - start, 3))
        yield
        if not fault:
            proc.stdin.close()
        _, status, usage = os.wait4(proc.pid, 0)
        proc.returncode = os.waitstatus_to_exitcode(status)
        assert proc.returncode == (42 if fault else 0)
        stats["processes"].append(
            (
                role,
                proc.returncode,
                round(usage.ru_utime + usage.ru_stime, 4),
                usage.ru_maxrss,
            )
        )
        for event in proc.stdout.read().splitlines():
            if event.startswith("idle "):
                stats["listener_idle_bytes_1s"].append(int(event.split()[1]))
            elif event == "database unavailable":
                stats["signals"].append(event)
            else:
                stats["trace"].append(event)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def node(name, env, at, stats, *, crash=False, **params):
    data = dict(
        now=at.timestamp() * 1000,
        env={**MODES, **env},
        name=name,
        crash=crash,
        **params,
    )
    script = (LAB / "rehearse.mjs").read_text()
    start = time.monotonic()
    with subprocess.Popen(
        ["/node/node", "--input-type=module", "-e", script],
        env={"LD_LIBRARY_PATH": "/node"},
        cwd="/functions",
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        proc.stdin.write(json.dumps(data))
        proc.stdin.close()
        _, status, usage = os.wait4(proc.pid, 0)
        proc.returncode = os.waitstatus_to_exitcode(status)
        elapsed = time.monotonic() - start
        assert proc.returncode == (43 if crash else 0)
        cpu = usage.ru_utime + usage.ru_stime
        stats["processes"].append(
            (name, proc.returncode, round(cpu, 4), usage.ru_maxrss)
        )
        stats["function_s"].append(round(elapsed, 4))
        if not crash:
            return json.loads(proc.stdout.read())


def network():
    return int(Path("/sys/class/net/lo/statistics/tx_bytes").read_text())


def seed(count, at):
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.core.management import call_command

    from megalogin.accounts.models import Owner
    from megalogin.activity.models import BackupRequest
    from megalogin.activity.services import save_mega_link_schedule
    from megalogin.mega.services import create_mega_link, request_mega_link_verification
    from megalogin.mega.worker_service import process_queued_verifications

    call_command("flush", interactive=False, verbosity=0)
    private = PrivateKey.generate()
    settings.CREDENTIAL_PUBLIC_KEY = encode(private.public_key)
    settings.CREDENTIAL_KEY_VERSION = "local-v1"
    settings.BACKUP_PUBLIC_KEY = encode(PrivateKey.generate().public_key)
    owner = Owner.objects.create(
        user=get_user_model().objects.create_user(username="local")
    )
    for index in range(count):
        link = create_mega_link(
            owner,
            account_identifier=f"{index}@example.invalid",
            password=key(),
            eligibility_confirmed=True,
        )
        request_mega_link_verification(owner, link_id=link.pk)
        process_queued_verifications(private_key_b64=encode(private))
        save_mega_link_schedule(
            owner,
            link_id=link.pk,
            preferred_day=23,
            time_zone="Asia/Manila",
            enable=True,
            now_utc=at - timedelta(days=1),
        )
    # Keep setup exports out of the scheduled measurement.
    BackupRequest.objects.all().delete()
    return encode(private)


def credentials(passwords, private):
    from django.conf import settings

    scheduler_key, due_key, export_key = key(), key(), key()
    worker = dict(
        MODES,
        DJANGO_SETTINGS_MODULE="megalogin.config.hosted_worker",
        DJANGO_SECRET_KEY=key(),
        POSTGRES_HOST=LOOP,
        POSTGRES_DB="megalogin",
        POSTGRES_PORT="5432",
        POSTGRES_USER="phase4_worker",
        POSTGRES_PASSWORD=passwords["worker"],
        POSTGRES_SSLROOTCERT=CA,
        CREDENTIAL_PRIVATE_KEY=private,
        BACKUP_PUBLIC_KEY=settings.BACKUP_PUBLIC_KEY,
        WAKE_DUE_KEY=due_key,
        WAKE_QUEUED_KEY=key(),
        WAKE_EXPORT_WORKER_KEY=export_key,
        WAKE_EXPORT_URL="https://br-local-exporter.compute.cell.ap-southeast-1.aws.neon.tech",
    )
    dispatcher = dict(
        WAKE_SCHEDULER_KEY=scheduler_key,
        WAKE_DUE_KEY=due_key,
        WAKE_WORKER_URL="http://worker.railway.internal:8000",
    )
    scheduler = dict(
        APP_DB_ENDPOINT_SHA256=hashlib.sha256(b"ep-local").hexdigest(),
        WAKE_SCHEDULER_KEY=scheduler_key,
        WAKE_DISPATCHER_URL="https://local.up.railway.app",
        **{
            name + "_TRIGGER_ID": "trigger-" + str(uuid4())
            for name in ("MONTHLY", "RECONCILE", "MISSED")
        },
    )
    exporter = dict(
        EXPORT_HOST="ep-local.a1.ap-southeast-1.aws.neon.tech",
        EXPORT_DATABASE="megalogin",
        EXPORT_BUCKET="synthetic-bucket",
        SWEEP_TRIGGER_ID="trigger-" + str(uuid4()),
        EXPORT_ACCESS_ID=key(),
        EXPORT_ACCESS_SECRET=key(),
        EXPORT_PASSWORD=passwords["backup"],
        CLEANUP_PASSWORD=passwords["cleanup"],
        WAKE_EXPORT_WEB_KEY=key(),
        WAKE_EXPORT_WORKER_KEY=export_key,
    )
    return worker, dispatcher, scheduler, exporter


@contextmanager
def capture():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    hints, web = [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.server.server_port == 8002 and self.path == "/v1/drain":
                hints.append(dict(self.headers))
            else:
                web.append(True)
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST

    with (
        HTTPServer((LOOP, 8002), Handler) as bridge,
        HTTPServer((LOOP, 8080), Handler) as sentinel,
    ):
        threads = [
            Thread(target=s.serve_forever, args=(0.01,)) for s in (bridge, sentinel)
        ]
        for t in threads:
            t.start()
        try:
            yield hints, web
        finally:
            bridge.shutdown()
            sentinel.shutdown()
            for t in threads:
                t.join()


def sessions():
    from django.db import connection

    with connection.cursor() as c:
        c.execute("""SELECT sessions,(SELECT count(*) FROM pg_stat_activity WHERE
        usename IN ('phase4_worker','phase4_web','phase4_backup','phase4_cleanup'))
        FROM pg_stat_database WHERE datname=current_database()""")
        opened, live = c.fetchone()
        assert live == 0
        return opened


def workload(passwords, due, links, failed=False):
    from bucket_stub import BucketStub

    from megalogin.activity.models import (
        BackupRequest,
        Execution,
        MonthlyBatch,
        WorkerWake,
    )
    from megalogin.activity.observer import Collector, observe

    watch = Collector()
    watch.expect(due)
    deadline = due + timedelta(minutes=15)
    print("Preparing", links, "links, faults", failed, flush=True)
    worker, dispatcher, scheduler, exporter = credentials(passwords, seed(links, due))
    stats = dict(
        links=links,
        failed=failed,
        processes=[],
        boot_s=[],
        function_s=[],
        trace=[],
        signals=[],
        dispatch=[],
        listener_idle_bytes_1s=[],
    )
    store = BucketStub()

    def trigger(mode="", expected=(202,)):
        result = node("scheduler", scheduler, due, stats, failure=mode)
        stats["dispatch"].extend(result["attempts"])
        if result["attempts"]:
            stats["signals"].append("trigger")
            relay(watch, due, stats["signals"])
        assert result["attempts"] == list(expected)
        assert result["status"] == (
            202 if expected[-1] == 202 and mode != "denied" else 503
        )

    with capture() as (hints, web), store.serve() as port, commit_signals() as receive:

        def collect():
            stats["signals"].extend(receive())
            relay(watch, due, stats["signals"])

        opened = sessions()
        before = network()
        start = time.monotonic()
        with listener("dispatcher", dispatcher, due, stats):
            if failed:
                trigger("denied", (403,))
                assert watch.check(due, deadline) == {"failed wake"}
                # No DB listener at this loopback port. Restore the real PG17 port on restart.
                with listener(
                    "worker", {**worker, "POSTGRES_PORT": "5433"}, due, stats
                ):
                    trigger(expected=(503, 503, 503))
                collect()
                assert not WorkerWake.objects.exists()
                assert watch.check(due, deadline) == {"database unavailable"}
            with listener(
                "worker", worker, due, stats, "before_intent" if failed else ""
            ):
                if failed:
                    trigger("cold", (502, 202, 202))
                else:
                    trigger()
                stats["cold_ack_s"] = round(time.monotonic() - start, 4)
                trigger()
            if failed:
                assert (
                    WorkerWake.objects.get().completed_at is None
                    and not Execution.objects.exists()
                )
                collect()
                assert watch.check(due, deadline) == {"missing commit"}
                # Reboot the dispatcher too so its in-memory acceptance cache is gone.
        if failed:
            for fault, offset in (("before_commit", 1), ("after_commit", 20), ("", 21)):
                with (
                    listener("dispatcher", dispatcher, due, stats),
                    listener(
                        "worker", {**worker, "OFFSET": str(offset)}, due, stats, fault
                    ),
                ):
                    trigger()
                if fault == "before_commit":
                    assert Execution.objects.get().status == "running"
                if fault == "after_commit":
                    assert (
                        Execution.objects.filter(overall_outcome="partial").count() == 1
                    )
        stats["to_batch_s"] = round(time.monotonic() - start, 4)
        stats["wake_bytes"] = network() - before
        assert WorkerWake.objects.get().completed_at
        assert MonthlyBatch.objects.get().completed_at
        assert sorted(Execution.objects.values_list("overall_outcome", flat=True)) == (
            ["partial", "unconfirmed"] if failed else ["successful"] * links
        )
        collect()
        assert hints
        # The interrupted batch finished at +21, after the first +15 sweep.
        sweep = due + timedelta(minutes=45)

        def export(hint=None, crash=False):
            nonlocal sweep
            result = node(
                "exporter",
                exporter,
                due if hint else sweep,
                stats,
                hint=hint,
                port=port,
                crash=crash,
            )
            sweep += timedelta(minutes=30)
            if not crash:
                assert result["status"] == 202
                return result["count"]

        before = network()
        if failed:
            # Lose all hints. Let two scheduled passes hit suspended access, then kill
            # the exporter after a real final PUT. Move eligibility, never attempts.
            store.suspended = True
            for i in range(1, 3):
                assert export() == 0
                assert not BackupRequest.objects.exclude(
                    status="retry", attempts=i
                ).exists()
                if i == 1:
                    assert watch.check(due, due + timedelta(hours=1)) == {
                        "completed adverse",
                        "missing export",
                    }
                BackupRequest.objects.update(next_attempt_at=due)
            # The second rejection at +75 takes nonzero time. Skip the +105 tick.
            sweep += timedelta(minutes=30)
            store.suspended = False
            export(crash=True)
            running = BackupRequest.objects.get(status="running", attempts=3)
            assert running.object_name.hex in store.objects
            put = store.calls.count("PUT")
            BackupRequest.objects.filter(pk=running.pk).update(next_attempt_at=due)
            assert export() == BackupRequest.objects.count()
            assert store.calls.count("PUT") == put + BackupRequest.objects.count() - 1
        else:
            assert export(hints[-1]) == BackupRequest.objects.count()
        stats["through_export_s"] = round(time.monotonic() - start, 4)
        monthly = BackupRequest.objects.get(category="monthly")
        assert monthly.verified_at and monthly.object_name.hex in store.objects
        collect()
        check = sweep if failed else due + timedelta(hours=1)
        assert (
            watch.check(due, check)
            == observe(due, check)
            == ({"completed adverse"} if failed else set())
        )
        if failed:
            from megalogin.activity.backup_requests import request_manual

            manual = request_manual(uuid4())
            assert export() == 1
            BackupRequest.objects.filter(pk=manual.pk).update(
                requested_at=datetime.now(UTC) - timedelta(days=61)
            )
            store.fail_delete = True
            assert export() == 0
            manual.refresh_from_db()
            assert (
                manual.status == "deleting" and manual.object_name.hex in store.objects
            )
            store.fail_delete = False
            assert export() == 0
            manual.refresh_from_db()
            assert (
                manual.status == "expired"
                and manual.object_name.hex not in store.objects
            )
            assert monthly.object_name.hex in store.objects
        check_bucket(store.objects, monthly.object_name.hex)
        stats["export_bytes"] = network() - before
        stats["through_cleanup_s"] = round(time.monotonic() - start, 4)
        assert not web
        stats.update(
            web_requests=len(web),
            hints=len(hints),
            objects=len(store.objects),
            stored_bytes=sum(map(len, store.objects.values())),
            puts=store.calls.count("PUT"),
            deletes=store.calls.count("DELETE"),
            gets=store.calls.count("GET"),
        )
        calls = []
        peak = active_calls = 0
        for event in stats.pop("trace"):
            if event.startswith("in "):
                calls.append(int(event.split()[1]))
                active_calls += 1
                peak = max(peak, active_calls)
            else:
                assert event == "out" and active_calls == 1
                active_calls -= 1
        assert sorted(calls) == list(range(links)) and peak == 1 and active_calls == 0
        stats.update(adapter_calls=len(calls), peak_adapters=peak)
        stats["sessions"] = sessions() - opened
        assert stats["listener_idle_bytes_1s"] == ([0, 0] if failed else [0])
        time.sleep(0.2)
        before = network()
        time.sleep(1)
        stats["idle_bytes_1s"] = network() - before
        assert not stats["idle_bytes_1s"] and stats["sessions"] > 0
        print("monitor", json.dumps([links, stats.pop("signals")]), flush=True)
        print(json.dumps(stats), flush=True)


def inside():
    import django
    from django.conf import settings

    assert Path(__file__).resolve() == Path("/lab/hosted_smoke.py")
    assert os.listdir("/sys/class/net") == ["lo"]
    passwords, expected = json.load(sys.stdin)
    due = datetime.fromisoformat(expected)
    os.environ.update(
        MODES,
        DJANGO_SETTINGS_MODULE="megalogin.config.settings",
        DJANGO_SECRET_KEY=key(),
        POSTGRES_PASSWORD=passwords["migration"],
    )
    settings.DATABASES["default"].update(
        USER="phase4_migration",
        PORT="5432",
        OPTIONS={"sslmode": "verify-full", "sslrootcert": CA},
    )
    django.setup()
    workload(passwords, due, 1)
    workload(passwords, due, 5)
    workload(passwords, due, 2, True)
    print(json.dumps(usage.comparisons()))


if __name__ == "__main__":
    if sys.argv[1] in ("worker", "dispatcher"):
        service(sys.argv[1], sys.argv[2], datetime.fromisoformat(sys.argv[3]))
    elif sys.argv[1] == "--inside":
        try:
            inside()
        except Exception as error:
            import traceback

            print(
                type(error).__name__,
                [
                    f.lineno
                    for f in traceback.extract_tb(error.__traceback__)
                    if f.filename == __file__
                ],
            )
            sys.exit(1)
    else:
        main(sys.argv[1])
