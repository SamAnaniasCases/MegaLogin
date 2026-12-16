"""Review inventories are data. No provider access or key material is needed."""

import json
import re
import subprocess
import tomllib
from pathlib import Path

from megalogin.runtime.wake import Hop

RAILWAY = Path("infra/railway")
INVENTORY = Path("infra/validation/hosted-environment.md")


def inventory():
    assert INVENTORY.is_file()
    (block,) = re.findall(r"```toml\n(.*?)\n```", INVENTORY.read_text("utf-8"), re.S)
    return tomllib.loads(block)


def services():
    files = {path.stem: path for path in RAILWAY.glob("*.toml")}
    assert set(files) == {"web", "dispatcher", "worker"}
    return {
        name: tomllib.loads(path.read_text("utf-8")) for name, path in files.items()
    }


def test_only_three_manual_services_from_the_same_unconfigured_image():
    assert not any(Path(name).exists() for name in ("railway.toml", "railway.json"))
    for service in services().values():
        assert set(service) == {
            "dockerfile",
            "auto_deploy",
            "replicas",
            "sleep",
            "restart",
            "start",
            "ingress",
            "env",
        }
        assert service["dockerfile"] == "Dockerfile"
        assert service["auto_deploy"] is False
        assert service["replicas"] == 1
        assert service["sleep"] is True
        assert service["restart"] == "never"


def test_only_web_and_dispatcher_allow_public_ingress():
    apps = services()
    web, dispatcher, worker = apps["web"], apps["dispatcher"], apps["worker"]
    assert web["ingress"] == "public-https"
    assert web["start"] == "python -m megalogin.config.start_hosted_web"
    assert dispatcher["ingress"] == "public-https"
    assert dispatcher["start"] == (
        "gunicorn --workers=1 --bind=0.0.0.0:8080 --no-control-socket "
        "--forwarded-allow-ips= --error-logfile=/dev/null megalogin.runtime.dispatcher:application"
    )
    assert worker["ingress"] == "private"
    assert worker["start"] == (
        "gunicorn --config=python:megalogin.runtime.worker_hooks megalogin.runtime.worker:application"
    )
    for sender in (web, dispatcher):
        assert sender["env"]["WAKE_WORKER_URL"] == "http://worker.railway.internal:8000"
        assert sender["env"]["PORT"] == "8080"


def test_only_cardless_simulation_with_explicit_shutdown_and_cleanup():
    spec = inventory()
    assert set(spec) == {
        "policy",
        "modes",
        "manual",
        "migration",
        "scheduler",
        "exporter",
    }
    assert spec["policy"] == {
        "plan": "cardless-free",
        "paid_fallback": False,
        "auto_deploy": False,
        "build_secrets": [],
        "application_project_functions": False,
        "function_host_project": "separate-empty-per-function",
        "teardown": [
            "disable-triggers-and-hints",
            "stop-claims",
            "reconcile",
            "revoke",
            "inventory-objects",
            "remove-approved-fixtures",
            "verify-absence-and-cycle-close",
        ],
    }
    assert spec["modes"] == {
        "MEGA_MODE": "simulated",
        "MEGA_LIVE_ENABLED": "false",
        "MEGA_SCHEDULING_ENABLED": "false",
        "NOTICE_MODE": "simulated",
    }


def test_manual_inventory_removes_export_and_monthly_authority():
    manual = inventory()["manual"]
    assert manual == {
        "HOSTED_STAGE": "manual",
        "services": ["web", "worker"],
        "omit": [
            "WAKE_EXPORT_URL",
            "WAKE_EXPORT_WEB_KEY",
            "WAKE_EXPORT_WORKER_KEY",
            "WAKE_DUE_KEY",
        ],
    }
    for role in manual["services"]:
        names = set(services()[role]["env"]) - set(manual["omit"])
        wake = {name for name in names if name.startswith("WAKE_")}
        assert wake == (
            {"WAKE_QUEUED_KEY", "WAKE_WORKER_URL"}
            if role == "web"
            else {"WAKE_QUEUED_KEY"}
        )


def test_runtime_placeholders_are_role_scoped_except_for_explicit_peer_pairs():
    spec = inventory()
    envs = {name: item["env"] for name, item in services().items()}
    for name in ("scheduler", "exporter", "migration"):
        envs[name] = spec[name]
    db = {
        "DJANGO_SECRET_KEY",
        "POSTGRES_HOST",
        "POSTGRES_PORT",
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
        "POSTGRES_SSLMODE",
        "POSTGRES_SSLROOTCERT",
    }
    allowed = {
        "migration": db,
        "web": db
        | {
            "PORT",
            "DJANGO_ALLOWED_HOST",
            "DJANGO_CSRF_TRUSTED_ORIGIN",
            "TRUSTED_PROXY_CIDR",
            "CREDENTIAL_PUBLIC_KEY",
            "CREDENTIAL_KEY_VERSION",
            "BACKUP_PUBLIC_KEY",
            "WAKE_WORKER_URL",
            "WAKE_EXPORT_URL",
        },
        "worker": db
        | {"CREDENTIAL_PRIVATE_KEY", "BACKUP_PUBLIC_KEY", "WAKE_EXPORT_URL"},
        "dispatcher": {"PORT", "WAKE_WORKER_URL"},
        "scheduler": {
            "APP_DB_ENDPOINT_SHA256",
            "FUNCTION_DB_ENDPOINT_ID",
            "WAKE_DISPATCHER_URL",
            "MONTHLY_TRIGGER_ID",
            "RECONCILE_TRIGGER_ID",
            "MISSED_TRIGGER_ID",
        },
        "exporter": {
            "FUNCTION_DB_ENDPOINT_ID",
            "EXPORT_HOST",
            "EXPORT_DATABASE",
            "EXPORT_PASSWORD",
            "CLEANUP_PASSWORD",
            "EXPORT_BUCKET",
            "EXPORT_ACCESS_ID",
            "EXPORT_ACCESS_SECRET",
            "SWEEP_TRIGGER_ID",
        },
    }
    for hop in Hop:
        for role in (hop.sender, hop.audience):
            allowed[role].add(hop.key_name)
            assert envs[role][hop.key_name] == f"<{hop.key_name}>"
    for role, env in envs.items():
        assert set(env) == allowed[role]
        if "POSTGRES_USER" in env:
            assert env["POSTGRES_USER"] == f"phase4_{role}"
            assert env["POSTGRES_PORT"] == "5432"
            assert env["POSTGRES_SSLMODE"] == "verify-full"
        for name, value in env.items():
            if name in {
                "PORT",
                "WAKE_WORKER_URL",
                "POSTGRES_USER",
                "POSTGRES_PORT",
                "POSTGRES_SSLMODE",
            }:
                continue
            if name in {
                "DJANGO_SECRET_KEY",
                "POSTGRES_PASSWORD",
                "FUNCTION_DB_ENDPOINT_ID",
            }:
                assert value == f"<{role}_{name}>"
            else:
                assert value == f"<{name}>"


def test_only_reviewed_neon_schedules_exist_and_all_are_disabled():
    spec = inventory()
    assert not list(Path("infra/neon").glob("neon.ts"))
    for role, names in (
        ("scheduler", {"monthly", "reconcile", "missed"}),
        ("exporter", {"sweep"}),
    ):
        result = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                "import config from './neon.ts'; console.log(JSON.stringify(config))",
            ],
            cwd=Path("infra/neon") / role,
            capture_output=True,
            check=True,
            timeout=15,
        )
        config = json.loads(result.stdout)
        assert set(config) == {"functions", "triggers"}
        assert config["functions"] == {
            role: {"name": f"MegaLogin {role}", "source": "./index.ts"}
        }
        assert set(config["triggers"]) == names
        for name, trigger in config["triggers"].items():
            assert trigger["enabled"] is False
            assert trigger["function"] == role
            assert f"{name.upper()}_TRIGGER_ID" in spec[role]
