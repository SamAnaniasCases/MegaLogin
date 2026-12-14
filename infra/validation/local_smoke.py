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
        print(
            [
                line[:140]
                for line in result.stderr.splitlines()
                if line.startswith(
                    (
                        "ERROR:",
                        "django.",
                        "psycopg.",
                        "PermissionError",
                        "ModuleNotFoundError",
                        "ConnectionRefusedError",
                        "TimeoutError",
                        "OSError",
                        "cat:",
                        "AssertionError",
                    )
                )
            ][-3:]
        )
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
        "LOCAL_PG_CA",
    ]
    with tempfile.TemporaryDirectory() as scratch:
        ca = Path(scratch) / "ca.crt"

        def sql(statement):
            return docker(
                "exec",
                "-i",
                database,
                "psql",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "megalogin",
                data=statement,
            )

        def run(role, *command, background=False, success=True):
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
                env=env,
                success=success,
            )

        def manage(role, name, *args, success=True):
            module = "validation" if role == "web" else role
            return run(
                role,
                "python",
                "manage.py",
                name,
                "--settings=megalogin.config." + module,
                *args,
                success=success,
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
                "openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost "
                "-addext subjectAltName=IP:127.0.0.1 -keyout /tmp/server.key -out /tmp/server.crt && chmod 600 /tmp/server.key",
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
            env["POSTGRES_PASSWORD"] = passwords["migration"]
            manage("migration", "migrate", "--noinput")
            sql(Path(__file__).with_name("grants.sql").read_text())
            for role in ("web", "backup", "cleanup"):
                assert "false" in sql(
                    f"SELECT has_column_privilege('phase4_{role}','mega_megacredential','ciphertext','SELECT')::text;"
                )
            env["POSTGRES_PASSWORD"] = passwords["web"]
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
            run("web", "python", "-m", "megalogin.config.start_web", background=True)
            try:
                docker(
                    "exec",
                    web,
                    "python",
                    "-c",
                    """import http.client,time
for _ in range(450):
    try:
        c=http.client.HTTPConnection('127.0.0.1',8080,timeout=2)
        c.connect()
        c.close()
        break
    except OSError:
        time.sleep(0.1)
for path,host,status in [('/login/','localhost',200),('/static/vendor/bootstrap/bootstrap.min.css','localhost',200),('/login/','invalid.example',400)]:
    c=http.client.HTTPConnection('127.0.0.1',8080,timeout=20)
    c.request('GET',path,headers={'Host':host,'X-Forwarded-Proto':'https'})
    actual=c.getresponse().status
    assert actual==status,(path,actual)""",
                )
                print(
                    "Boot plus HTTP probes (s)",
                    round(time.monotonic() - start, 2),
                    "Peak bytes",
                    docker("exec", web, "cat", "/sys/fs/cgroup/memory.peak"),
                )
            except RuntimeError:
                logs = subprocess.run(
                    ["docker", "logs", web], capture_output=True, text=True
                )
                for line in logs.stderr.splitlines():
                    if any(
                        s in line
                        for s in (
                            "[INFO]",
                            "[ERROR]",
                            "Error:",
                            "Exception:",
                            "ImproperlyConfigured",
                        )
                    ):
                        print(line[:135])
                raise
            finally:
                docker("stop", "--time", "35", web)
                print(
                    "web exit",
                    docker("inspect", "--format", "{{.State.ExitCode}}", web),
                )
                docker("rm", web)
            env["POSTGRES_PASSWORD"] = passwords["worker"]
            for name in [
                "run_scheduled_mega_runs",
                "run_manual_mega_tests",
                "deliver_owner_notices",
                "prune_activity_history",
            ]:
                assert "0" in manage("worker", name)
            env["POSTGRES_PASSWORD"] = passwords["backup"]
            assert "Verified 2" in manage("backup", "export_backups")
            env["POSTGRES_PASSWORD"] = passwords["cleanup"]
            manage("cleanup", "prune_backups")
            print("Worker, exporter and cleanup exited successfully")
            ca.write_text("invalid")
            manage("cleanup", "prune_backups", success=False)
            print("Invalid CA rejected")
        finally:
            docker("stop", database)


if __name__ == "__main__":
    main(sys.argv[1])
