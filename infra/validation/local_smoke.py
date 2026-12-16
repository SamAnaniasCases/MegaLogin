"""Run against Docker Desktop/Linux from the repository root. Synthetic, no published ports."""

import base64
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from nacl.public import PrivateKey

STARTUP_PROBE = """
import http.client, secrets, time

def get(path, status, **headers):
    conn = http.client.HTTPConnection("127.0.0.1",8080,timeout=20)
    conn.request("GET",path,headers={"Host":"web.example.invalid","X-Forwarded-Proto":"https"} | headers)
    response = conn.getresponse()
    assert response.status == status
    response.read()
    conn.close()

for _ in range(450):
    try:
        get("/static/vendor/bootstrap/bootstrap.min.css",200)
        break
    except ConnectionRefusedError:
        time.sleep(0.1)
else:
    raise RuntimeError
"""

HTTP_PROBE = """
get("/login/",200,**{"X-Forwarded-Host":"web.example.invalid","X-Forwarded-Port":"443"})
get("/login/",400,**{"X-Forwarded-Host":"other.example.invalid"})
get("/login/",200,Cookie="sessionid=" + secrets.token_hex(16))
get("/login/",400,Host="probe-canary.invalid")
get("/static/vendor/bootstrap/bootstrap.min.css",400,Host="probe-canary.invalid")
get("/login/",400,**{"X-Forwarded-Proto":"https,http"})
get("/probe-canary",404,Authorization="probe-canary")
"""

WORKER_READY = """
import http.client, secrets, time
from megalogin.runtime.wake import Hop, signed_headers

def request(method, path, headers, status, body):
    conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=10)
    try:
        conn.request(method, path, body=b"", headers=headers)
        response = conn.getresponse()
        assert response.status == status and response.read() == body
    finally:
        conn.close()

for _ in range(450):
    try:
        request("GET", "/login/", {}, 403, b"")
        break
    except ConnectionRefusedError:
        time.sleep(0.1)
else:
    raise RuntimeError
"""

WORKER_PROBE = (
    WORKER_READY
    + """
event = secrets.token_hex(16)
for hop in (Hop.QUEUED, Hop.DUE, Hop.DUE):
    request("POST", hop.path, signed_headers(hop, event), 202, b"1")
"""
)

MANUAL_PROBE = """
from http.client import HTTPConnection
from time import monotonic, sleep
from uuid import uuid4
from django.conf import settings
from megalogin.accounts.models import Owner
from megalogin.activity.backup_requests import request_manual
from megalogin.activity.models import BackupRequest
from megalogin.activity.services import request_manual_mega_test
from megalogin.mega.models import MegaLink
from megalogin.mega.services import request_mega_link_verification
from megalogin.runtime import wake

assert settings.HOSTED_MANUAL_STAGE
exports = []
wake.post_export = lambda role: exports.append(role)
wake.HTTPConnection = lambda host, port, timeout: HTTPConnection("127.0.0.1", port, timeout=timeout)
owner = Owner.objects.get()
link = MegaLink.objects.get()
for submit in (request_mega_link_verification, request_manual_mega_test):
    result = submit(owner, link_id=link.pk)
    deadline = monotonic() + 20
    while result.status in ("queued", "running") and monotonic() < deadline:
        sleep(0.1)
        result.refresh_from_db()
    assert result.overall_outcome == "successful"
assert request_manual(uuid4()).status == "pending"
pending = BackupRequest.objects.filter(status="pending", verified_at=None, payload__isnull=False)
assert pending.filter(category="automatic").count() >= 2
assert pending.filter(category="manual").count() == 1
assert not exports
"""

ROLE_PROBE = """
from django.conf import settings
from django.db import connection, DatabaseError
role = settings.PROCESS_ROLE
denied = {
    "web": ["SELECT ciphertext FROM mega_megacredential"],
    "worker": ["SELECT * FROM django_session", "DELETE FROM mega_megacredential WHERE false"],
    "backup": ["SELECT ciphertext FROM mega_megacredential", "SELECT * FROM mega_megalink",
               "UPDATE activity_backuprequest SET digest = digest WHERE false",
               "UPDATE activity_backuprequest SET object_name = object_name WHERE false"],
    "cleanup": ["SELECT ciphertext FROM mega_megacredential", "SELECT payload FROM activity_backuprequest"],
    "migration": ["CREATE ROLE disallowed_role"],
}[role]
if role != "migration":
    if role != "worker":
        denied.extend(["SELECT * FROM activity_workerwake", "DELETE FROM activity_workerwake WHERE false"])
    denied.extend(["CREATE TABLE public.forbidden(id integer)", "SET ROLE phase4_migration"])
with connection.cursor() as cur:
    cur.execute("SELECT current_user, ssl, current_setting('server_version_num')::integer / 10000 FROM pg_stat_ssl WHERE pid = pg_backend_pid()")
    assert cur.fetchone() == ("phase4_" + role, True, 17)
    if role == "worker":
        cur.execute("SELECT ciphertext FROM mega_megacredential LIMIT 0")
        cur.execute("SELECT current_setting('lock_timeout'), current_setting('statement_timeout')")
        assert cur.fetchone() == ("2s", "15s")
        cur.execute("INSERT INTO activity_workerwake(id, scope, event_id, generation, pending_at) VALUES (gen_random_uuid(), 'queued', replace(gen_random_uuid()::text, '-', ''), 1, now())")
        cur.execute("UPDATE activity_workerwake SET generation = generation + 1 WHERE completed_at IS NULL")
        cur.execute("UPDATE activity_workerwake SET completed_at = now() WHERE scope = 'queued'")
        cur.execute("DELETE FROM activity_workerwake WHERE completed_at IS NOT NULL")
        assert cur.rowcount == 1
    for statement in denied:
        try:
            cur.execute(statement)
        except DatabaseError as exc:
            assert exc.__cause__.sqlstate == "42501"
        else:
            raise AssertionError("Unexpected role authority")
"""

CLEANUP_PROBE = """
from django.db import connection, IntegrityError, transaction

# Roll back the probe to keep both verified rows consistent with stored copies.
with transaction.atomic(), connection.cursor() as cur:
    cur.execute("SELECT session_user, current_user")
    assert cur.fetchone() == ("phase4_cleanup", "phase4_cleanup")
    cur.execute("UPDATE activity_backuprequest SET status='deleting' WHERE status='verified'")
    assert cur.rowcount == 2
    cur.execute("UPDATE activity_backuprequest SET status='expired' WHERE status='deleting'")
    assert cur.rowcount == 2
    try:
        with transaction.atomic():
            cur.execute("UPDATE activity_backuprequest SET status='verified' WHERE status='expired'")
    except IntegrityError as exc:
        assert exc.__cause__.sqlstate == "23514"
    else:
        raise AssertionError("Cleanup restored retired backups")
    transaction.set_rollback(True)
"""

TLS_FAILURE = """
from django.db import connection, OperationalError
try:
    connection.ensure_connection()
except OperationalError as exc:
    assert "certificate" in str(exc).lower()
else:
    raise AssertionError("Expected certificate rejection")
"""


def docker(*args, data=None, env=None, success=True):
    result = subprocess.run(
        ["docker", *args],
        input=data,
        capture_output=True,
        text=True,
        timeout=90,
        env=env,
    )
    if success != (result.returncode == 0):
        # Never echo command arguments, SQL, environment or provider diagnostics.
        raise RuntimeError(
            f"Unexpected result from docker {args[0]} ({result.returncode})"
        )
    return result.stdout.strip()


def encode(key):
    return base64.b64encode(bytes(key)).decode()


def main(image):
    database = "ml-local-" + secrets.token_hex(6)
    web = database + "-web"
    password = secrets.token_hex(32)
    worker = PrivateKey.generate()
    env = dict(
        os.environ,
        POSTGRES_PASSWORD=password,
        POSTGRES_DB="megalogin",
        POSTGRES_HOST="127.0.0.1",
        POSTGRES_PORT="5432",
        POSTGRES_SSLROOTCERT="/tmp/ca.crt",
        DJANGO_ALLOWED_HOST="web.example.invalid",
        DJANGO_CSRF_TRUSTED_ORIGIN="https://web.example.invalid",
        TRUSTED_PROXY_CIDR="127.0.0.1/32",
        DJANGO_SECRET_KEY=secrets.token_hex(48),
        MEGA_LIVE_ENABLED="false",
        MEGA_SCHEDULING_ENABLED="false",
        MEGA_MODE="simulated",
        NOTICE_MODE="simulated",
        CREDENTIAL_PUBLIC_KEY=encode(worker.public_key),
        CREDENTIAL_PRIVATE_KEY=encode(worker),
        BACKUP_PUBLIC_KEY=encode(PrivateKey.generate().public_key),
        CREDENTIAL_KEY_VERSION="local-v1",
        LOCAL_PG_CA="/tmp/ca.crt",
        WAKE_QUEUED_KEY=secrets.token_hex(32),
        WAKE_DUE_KEY=secrets.token_hex(32),
        WAKE_EXPORT_WEB_KEY=secrets.token_hex(32),
        WAKE_EXPORT_WORKER_KEY=secrets.token_hex(32),
        WAKE_EXPORT_URL="https://br-local-exporter.compute.cell.ap-southeast-1.aws.neon.tech",
        WAKE_WORKER_URL="http://worker.railway.internal:8000",
        PORT="8080",
        LOCAL_BACKUP_DIR="/copies",
    )
    common = [
        "DJANGO_SECRET_KEY",
        "POSTGRES_PASSWORD",
        "MEGA_LIVE_ENABLED",
        "MEGA_SCHEDULING_ENABLED",
        "MEGA_MODE",
        "NOTICE_MODE",
    ]
    with tempfile.TemporaryDirectory() as scratch:
        ca = Path(scratch) / "ca.crt"

        def sql(statement):
            return docker(
                "exec",
                "-i",
                database,
                "psql",
                "-At",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "megalogin",
                data=statement,
            )

        def run(
            role, *command, background=False, success=True, local=False, manual=False
        ):
            extra = {
                "web": [
                    "CREDENTIAL_PUBLIC_KEY",
                    "CREDENTIAL_KEY_VERSION",
                    "BACKUP_PUBLIC_KEY",
                    "PORT",
                ],
                "worker": ["CREDENTIAL_PRIVATE_KEY", "BACKUP_PUBLIC_KEY"],
                "backup": ["LOCAL_BACKUP_DIR"],
                "cleanup": ["LOCAL_BACKUP_DIR"],
                "migration": [],
            }[role]
            if local or role in {"backup", "cleanup"}:
                extra.append("LOCAL_PG_CA")
            else:
                extra.extend(
                    [
                        "POSTGRES_HOST",
                        "POSTGRES_DB",
                        "POSTGRES_PORT",
                        "POSTGRES_USER",
                        "POSTGRES_SSLROOTCERT",
                    ]
                )
                if role == "worker":
                    extra.extend(["WAKE_DUE_KEY", "WAKE_QUEUED_KEY"])
                if role in ("web", "worker"):
                    extra.extend(["WAKE_EXPORT_URL", f"WAKE_EXPORT_{role.upper()}_KEY"])
                if role == "web":
                    extra.extend(["WAKE_QUEUED_KEY", "WAKE_WORKER_URL"])
                    extra.extend(
                        [
                            "DJANGO_ALLOWED_HOST",
                            "DJANGO_CSRF_TRUSTED_ORIGIN",
                            "TRUSTED_PROXY_CIDR",
                        ]
                    )
            if manual:
                assert role in ("web", "worker") and not local
                extra = [
                    k for k in extra if not k.startswith(("WAKE_DUE_", "WAKE_EXPORT_"))
                ]
                extra.append("HOSTED_STAGE")
            args = ["--name", web, "-d"] if background else ["--rm", "-i"]
            for name in common + extra:
                args.extend(["-e", name])
            return docker(
                "run",
                *args,
                "--network",
                "container:" + database,
                "--memory",
                "500m",
                "--cpus",
                "1",
                "--tmpfs",
                "/copies:rw,mode=0700,uid=65534,gid=65534",
                "-v",
                f"{ca}:/tmp/ca.crt:ro",
                image,
                *command,
                env=dict(
                    env,
                    HOSTED_STAGE="manual",
                    POSTGRES_USER="phase4_" + role,
                    POSTGRES_PASSWORD=passwords[role],
                ),
                success=success,
            )

        def manage(role, name, *args, success=True, local=False, manual=False):
            module = {
                "web": "validation" if local else "hosted",
                "worker": "hosted_worker",
                "migration": "hosted_migration",
            }.get(role, role)
            return run(
                role,
                "python",
                "manage.py",
                name,
                "--settings=megalogin.config." + module,
                *args,
                success=success,
                local=local,
                manual=manual,
            )

        def no_sessions():
            assert (
                sql(
                    "SELECT count(*) FROM pg_stat_activity WHERE usename LIKE 'phase4_%';"
                )
                == "0"
            )

        docker(
            "run",
            "--rm",
            "-d",
            "--network",
            "none",
            "--name",
            database,
            "--tmpfs",
            "/var/lib/postgresql/data",
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            "POSTGRES_USER=megalogin",
            "postgres:17",
            env=env,
        )
        try:
            for _ in range(60):
                if docker(
                    "exec",
                    database,
                    "sh",
                    "-c",
                    "pg_isready -q -h 127.0.0.1 -U megalogin && echo ready || true",
                ):
                    break
                time.sleep(0.5)
            docker(
                "exec",
                "-u",
                "postgres",
                database,
                "sh",
                "-ec",
                "openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=db.invalid "
                "-addext subjectAltName=IP:127.0.0.1,DNS:db.invalid -keyout /tmp/server.key -out /tmp/server.crt && chmod 600 /tmp/server.key",
            )
            docker("cp", database + ":/tmp/server.crt", str(ca))
            sql("""ALTER SYSTEM SET ssl_cert_file='/tmp/server.crt';
ALTER SYSTEM SET ssl_key_file='/tmp/server.key';
ALTER SYSTEM SET ssl=on;
SELECT pg_reload_conf();""")
            passwords = {
                role: secrets.token_hex(32)
                for role in ("web", "migration", "worker", "backup", "cleanup")
            }
            for role, value in passwords.items():
                sql(f"CREATE ROLE phase4_{role} LOGIN PASSWORD '{value}';")
            sql("GRANT CREATE ON SCHEMA public TO phase4_migration;")
            print("Checking hosted startup before migrations", flush=True)
            run(
                "web",
                "python",
                "-m",
                "megalogin.config.start_hosted_web",
                background=True,
            )
            try:
                docker("exec", web, "python", "-c", STARTUP_PROBE)
                assert sql("SELECT to_regclass('django_migrations') IS NULL;") == "t"
                no_sessions()
            finally:
                docker("stop", "--time", "35", web)
                docker("rm", web)
            print(
                "No startup migration or idle session. Applying explicit migrations",
                flush=True,
            )
            manage("migration", "makemigrations", "--check", "--dry-run")
            manage("migration", "migrate", "--noinput")
            manage("migration", "migrate", "--check")
            sql(Path(__file__).with_name("grants.sql").read_text())
            for role in passwords:
                print("Checking TLS and permissions for", role, flush=True)
                manage(role, "shell", "-c", ROLE_PROBE)
            no_sessions()
            manage("web", "check", "--deploy", "--fail-level", "WARNING", local=True)
            manage("web", "check", "--deploy", "--fail-level", "WARNING")
            sql(
                "SET ROLE phase4_migration; INSERT INTO auth_user(password,username,first_name,last_name,email,is_staff,is_active,is_superuser,date_joined) VALUES ('!', 'local','','','',false,true,false,now()); INSERT INTO accounts_owner(id,user_id,created_at,updated_at) VALUES (1,1,now(),now());"
            )
            manage(
                "web",
                "shell",
                "-c",
                """from django.db import connection
from megalogin.accounts.models import Owner
from megalogin.mega.services import create_mega_link,update_mega_link_credentials
from megalogin.activity.models import BackupRequest
from megalogin.runtime import wake
wake.post_export=lambda role: 503
with connection.cursor() as c:
    c.execute("select ssl from pg_stat_ssl where pid=pg_backend_pid()")
    assert c.fetchone()[0]
o=Owner.objects.get()
link=create_mega_link(o,account_identifier='local@example.invalid',password='synthetic',eligibility_confirmed=True)
update_mega_link_credentials(o,link_id=link.pk,new_password='synthetic-replacement')
assert BackupRequest.objects.filter(status='pending').count()==2""",
            )
            print("PG17 TLS verified, replacement and restricted grants passed")
            start = time.monotonic()
            run(
                "web",
                "python",
                "-m",
                "megalogin.config.start_hosted_web",
                background=True,
            )
            try:
                docker(
                    "exec",
                    web,
                    "python",
                    "-c",
                    STARTUP_PROBE + HTTP_PROBE,
                )
                no_sessions()
                logs = subprocess.run(
                    ["docker", "logs", web], capture_output=True, check=True
                )
                if b"probe-canary" in logs.stdout + logs.stderr:
                    raise RuntimeError("Request data appeared in hosted logs")
                print(
                    "Boot plus HTTP probes (s)",
                    round(time.monotonic() - start, 2),
                    "Peak bytes",
                    docker("exec", web, "cat", "/sys/fs/cgroup/memory.peak"),
                )
            finally:
                docker("stop", "--time", "35", web)
                print(
                    "web exit",
                    docker("inspect", "--format", "{{.State.ExitCode}}", web),
                )
                docker("rm", web)
            manage("worker", "check")
            run(
                "worker",
                "gunicorn",
                "--config=python:megalogin.runtime.worker_hooks",
                "megalogin.runtime.worker:application",
                background=True,
            )
            try:
                docker("exec", web, "python", "-c", WORKER_PROBE)
                for _ in range(50):
                    if (
                        sql(
                            "SELECT count(*) = 2 AND count(completed_at) = 2 "
                            "AND NOT EXISTS (SELECT 1 FROM pg_stat_activity WHERE usename='phase4_worker') "
                            "FROM activity_workerwake;"
                        )
                        == "t"
                    ):
                        break
                    time.sleep(0.2)
                else:
                    raise RuntimeError(
                        "Worker did not finish and close its connections"
                    )
                print("Private listener accepted both scopes and coalesced a replay")
            finally:
                docker("stop", "--time", "35", web)
                status = docker("inspect", "--format", "{{.State.ExitCode}}", web)
                docker("rm", web)
                assert status == "0"
            no_sessions()
            for name in [
                "run_scheduled_mega_runs",
                "run_manual_mega_tests",
                "deliver_owner_notices",
                "prune_activity_history",
            ]:
                assert "0" in manage("worker", name)
            assert "Verified 2" in manage("backup", "export_backups")
            manage("cleanup", "prune_backups")
            manage("cleanup", "shell", "-c", CLEANUP_PROBE)
            print("Cleanup status reversal denied")
            no_sessions()
            print("Worker, exporter and cleanup exited successfully")
            print("Checking manual startup with a pending due receipt", flush=True)
            sql("""INSERT INTO activity_workerwake(id, scope, event_id, generation, pending_at)
                VALUES (gen_random_uuid(), 'due', replace(gen_random_uuid()::text, '-', ''), 1, now())""")
            manage("web", "check", "--deploy", "--fail-level", "WARNING", manual=True)
            manage("worker", "run_scheduled_mega_runs", manual=True, success=False)
            run(
                "worker",
                "gunicorn",
                "--config=python:megalogin.runtime.worker_hooks",
                "megalogin.runtime.worker:application",
                background=True,
                manual=True,
            )
            try:
                docker(
                    "exec",
                    web,
                    "python",
                    "-c",
                    WORKER_READY + 'request("POST", "/v1/due", {}, 403, b"")',
                )
                manage("web", "shell", "-c", MANUAL_PROBE, manual=True)
            finally:
                docker("stop", "--time", "35", web)
                docker("rm", web)
            assert (
                sql(
                    "SELECT count(*) FROM activity_workerwake WHERE scope='due' AND completed_at IS NULL AND generation=1"
                )
                == "1"
            )
            assert (
                sql("SELECT count(*) FROM activity_execution WHERE kind='scheduled'")
                == "0"
            )
            no_sessions()
            print(
                "Manual verification, test and sealed pending backups passed. Due receipt untouched."
            )
            env["POSTGRES_HOST"] = "localhost"
            manage("worker", "shell", "-c", TLS_FAILURE)
            print("Wrong hostname rejected")
            env["POSTGRES_HOST"] = "127.0.0.1"
            ca.write_text("invalid")
            manage("worker", "shell", "-c", TLS_FAILURE)
            manage("cleanup", "prune_backups", success=False)
            no_sessions()
            print("Invalid CA rejected. No idle sessions")
        finally:
            docker("stop", database)


if __name__ == "__main__":
    main(sys.argv[1])
