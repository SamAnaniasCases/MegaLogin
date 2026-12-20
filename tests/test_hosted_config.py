"""Fresh interpreters keep the hosted settings isolated from pytest's local Django."""

import base64
import os
import secrets
import subprocess
import sys
from pathlib import Path

import pytest
from nacl.public import PrivateKey


def encoded(key):
    return base64.b64encode(bytes(key)).decode()


@pytest.fixture
def hosted(tmp_path):
    roots = tmp_path / "roots.crt"
    roots.touch()
    return {
        **{k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ},
        "PYTHONPATH": str(Path("src").resolve()),
        "DJANGO_SETTINGS_MODULE": "megalogin.config.hosted",
        "DJANGO_SECRET_KEY": secrets.token_hex(48),
        "MEGA_MODE": "simulated",
        "NOTICE_MODE": "simulated",
        "MEGA_LIVE_ENABLED": "false",
        "MEGA_SCHEDULING_ENABLED": "false",
        "POSTGRES_HOST": "db.example.invalid",
        "POSTGRES_PORT": "5432",
        "POSTGRES_USER": "phase4_web",
        "POSTGRES_PASSWORD": secrets.token_hex(32),
        "POSTGRES_DB": "megalogin",
        "POSTGRES_SSLROOTCERT": str(roots),
        "CREDENTIAL_PUBLIC_KEY": encoded(PrivateKey.generate().public_key),
        "CREDENTIAL_KEY_VERSION": "sim-v1",
        "BACKUP_PUBLIC_KEY": encoded(PrivateKey.generate().public_key),
        "WAKE_QUEUED_KEY": secrets.token_hex(32),
        "WAKE_EXPORT_WEB_KEY": secrets.token_hex(32),
        "WAKE_EXPORT_URL": "https://br-local-exporter.compute.cell.ap-southeast-1.aws.neon.tech",
        "WAKE_WORKER_URL": "http://worker.railway.internal:8000",
        "PORT": "8080",
        "DJANGO_ALLOWED_HOST": "site.example.invalid",
        "DJANGO_CSRF_TRUSTED_ORIGIN": "https://site.example.invalid",
        "TRUSTED_PROXY_CIDR": "127.0.0.1/32",
    }


def run_isolated(env, script):
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, timeout=30
    )
    assert result.returncode == 0, "Hosted runtime check failed"
    assert not result.stderr, "Unexpected diagnostic in hosted logs"


@pytest.mark.parametrize("role", ["web", "worker", "migration"])
def test_hosted_stage_is_explicit_and_role_bound(hosted, role):
    if role != "web":
        hosted["DJANGO_SETTINGS_MODULE"] += "_" + role
        hosted["POSTGRES_USER"] = "phase4_" + role
        for name in (
            "CREDENTIAL_PUBLIC_KEY",
            "CREDENTIAL_KEY_VERSION",
            "WAKE_WORKER_URL",
            "WAKE_EXPORT_WEB_KEY",
        ):
            del hosted[name]
    if role == "worker":
        hosted["WAKE_EXPORT_WORKER_KEY"] = secrets.token_hex(32)
        hosted["WAKE_DUE_KEY"] = secrets.token_hex(32)
        hosted["CREDENTIAL_PRIVATE_KEY"] = encoded(PrivateKey.generate())
    elif role == "migration":
        for name in ("BACKUP_PUBLIC_KEY", "WAKE_QUEUED_KEY", "WAKE_EXPORT_URL"):
            del hosted[name]
    run_isolated(
        hosted,
        """
import os, runpy
from django.core.exceptions import ImproperlyConfigured
module = os.environ["DJANGO_SETTINGS_MODULE"]
full = runpy.run_module(module)
for value in ("", "MANUAL", " manual", "manual ", "manual\\n", "full", "manual"):
    os.environ["HOSTED_STAGE"] = value
    try:
        runpy.run_module(module)
    except ImproperlyConfigured:
        pass
    else:
        raise AssertionError("Invalid stage or mixed settings accepted")
assert full["HOSTED_MANUAL_STAGE"] is False
""",
    )


@pytest.mark.parametrize("role", ["web", "worker"])
def test_manual_stage_requires_isolated_queued_wakes(hosted, role):
    hosted["HOSTED_STAGE"] = "manual"
    del hosted["WAKE_EXPORT_URL"], hosted["WAKE_EXPORT_WEB_KEY"]
    if role == "worker":
        hosted["DJANGO_SETTINGS_MODULE"] += "_worker"
        hosted["POSTGRES_USER"] = "phase4_worker"
        del hosted["CREDENTIAL_PUBLIC_KEY"], hosted["CREDENTIAL_KEY_VERSION"]
        del hosted["WAKE_WORKER_URL"]
        hosted["CREDENTIAL_PRIVATE_KEY"] = encoded(PrivateKey.generate())
    run_isolated(
        hosted,
        """
import django, os, runpy, secrets
from django.core.exceptions import ImproperlyConfigured
from unittest.mock import patch
module = os.environ["DJANGO_SETTINGS_MODULE"]
web = module.endswith(".hosted")
cases = [
    ("HOSTED_STAGE", None), ("HOSTED_STAGE", "Manual"), ("HOSTED_STAGE", ""),
    ("WAKE_QUEUED_KEY", None), ("WAKE_QUEUED_KEY", ""),
    ("WAKE_QUEUED_KEY", os.environ["POSTGRES_PASSWORD"]),
    ("POSTGRES_USER", "phase4_worker" if web else "phase4_web"),
    ("POSTGRES_SSLMODE", "require"), ("MEGA_SCHEDULING_ENABLED", "true"),
    ("MEGA_LIVE_ENABLED", "true"), ("NOTICE_MODE", "live"),
    ("BACKUP_PUBLIC_KEY", None), ("BACKUP_PRIVATE_KEY", ""),
    ("CREDENTIAL_PUBLIC_KEY" if web else "CREDENTIAL_PRIVATE_KEY", None),
    ("WAKE_WORKER_URL", None if web else "http://worker.railway.internal:8000"),
    ("WAKE_WORKER_URL", "https://public.invalid"),
]
for name in ("WAKE_DUE_KEY", "WAKE_EXPORT_WORKER_KEY", "WAKE_EXPORT_WEB_KEY"):
    cases.extend([(name, ""), (name, secrets.token_hex(32))])
cases.extend([("WAKE_EXPORT_URL", ""),
    ("WAKE_EXPORT_URL", "https://br-local-exporter.compute.cell.ap-southeast-1.aws.neon.tech")])
for name, value in cases:
    with patch.dict(os.environ):
        if value is None:
            del os.environ[name]
        else:
            os.environ[name] = value
        try:
            runpy.run_module(module)
        except ImproperlyConfigured:
            pass
        else:
            raise AssertionError(name)
django.setup()
from django.conf import settings
assert settings.HOSTED_MANUAL_STAGE is True and settings.HOSTED_WAKES is True
assert settings.DATABASES["default"]["OPTIONS"]["sslmode"] == "verify-full"
""",
    )


def test_hosted_rejects_unsafe_configuration(hosted):
    run_isolated(
        hosted,
        """
import os, runpy
from django.core.exceptions import ImproperlyConfigured
original = dict(os.environ)
for name, value in [
    ("MEGA_MODE", "SIMULATED"), ("NOTICE_MODE", "simulated "),
    ("MEGA_LIVE_ENABLED", "0"), ("MEGA_SCHEDULING_ENABLED", ""),
    ("DJANGO_DEBUG", "true"), ("DEBUG", "1"),
    ("WAKE_QUEUED_KEY", ""), ("WAKE_DUE_KEY", original["WAKE_QUEUED_KEY"]),
    ("WAKE_WORKER_URL", "https://public.invalid"),
    ("WAKE_EXPORT_URL", "http://public.invalid"),
    ("WAKE_EXPORT_URL", original["WAKE_EXPORT_URL"] + "/path"),
    ("WAKE_EXPORT_WEB_KEY", original["WAKE_QUEUED_KEY"]),
    ("WAKE_EXPORT_WORKER_KEY", "probe-canary"),
    ("EXPORT_ACCESS_ID", "probe-canary"), ("EXPORT_BUCKET", "probe-canary"),
    ("PORT", "80"), ("PORT", "65536"), ("PORT", "8_080"),
    ("POSTGRES_HOST", "ep-test-Pooler.example.invalid"),
    ("POSTGRES_HOST", "ep-test-pooler.example.invalid"),
    ("POSTGRES_HOST", "db1,db2"), ("POSTGRES_HOST", "/tmp"),
    ("POSTGRES_PORT", "-1"), ("POSTGRES_USER", "phase4_migration"),
    ("POSTGRES_SSLROOTCERT", "relative.crt"), ("POSTGRES_DB", ""),
    ("PGSSLMODE", "require"), ("PGOPTIONS", "probe-canary"),
    ("POSTGRES_SSLMODE", "disable"), ("DATABASE_URL", "probe-canary"),
    ("DATABASE_URL_UNPOOLED", "probe-canary"), ("LOCAL_PG_CA", "probe-canary"),
    ("MIGRATION_PASSWORD", "probe-canary"), ("AWS_SECRET_ACCESS_KEY", "probe-canary"),
    ("CREDENTIAL_PRIVATE_KEY", "probe-canary"), ("BACKUP_PRIVATE_KEY", "probe-canary"),
    ("BACKUP_PUBLIC_KEY", original["CREDENTIAL_PUBLIC_KEY"]),
    ("CREDENTIAL_KEY_VERSION", ""), ("DJANGO_ALLOWED_HOST", "*"),
    ("DJANGO_ALLOWED_HOST", ".example.invalid"), ("DJANGO_ALLOWED_HOST", "a,b"),
    ("DJANGO_CSRF_TRUSTED_ORIGIN", "http://site.example.invalid"),
    ("DJANGO_CSRF_TRUSTED_ORIGIN", "https://other.example.invalid"),
    ("TRUSTED_PROXY_CIDR", "0.0.0.0/0"), ("TRUSTED_PROXY_CIDR", ""),
    ("TRUSTED_PROXY_CIDR", "::/0"), ("TRUSTED_PROXY_CIDR", "100.64.0.0/33"),
    ("TRUSTED_PROXY_CIDR", "100.64.0.1/10"), ("TRUSTED_PROXY_CIDR", "not-a-network"),
]:
    os.environ[name] = value
    try:
        runpy.run_module("megalogin.config.hosted")
    except ImproperlyConfigured as exc:
        assert "probe-canary" not in str(exc)
    else:
        raise AssertionError(name)
    finally:
        os.environ.clear()
        os.environ.update(original)
""",
    )


def test_hosted_web_proxy_and_static(hosted):
    run_isolated(
        hosted,
        """
import django, logging
django.setup()
from django.conf import settings
from django.test import Client
assert not settings.DEBUG
assert settings.SESSION_COOKIE_SECURE and settings.CSRF_COOKIE_SECURE
assert settings.DATABASES["default"]["CONN_MAX_AGE"] == 0
client = Client(enforce_csrf_checks=True)
headers = dict(HTTP_HOST="site.example.invalid", HTTP_X_FORWARDED_PROTO="https")
path = "/static/vendor/bootstrap/bootstrap.min.css"
assert client.get(path, **headers).status_code == 200
forwarded = dict(HTTP_X_FORWARDED_HOST="site.example.invalid", HTTP_X_FORWARDED_PORT="443")
assert client.get(path, **headers, **forwarded).status_code == 200
assert client.post("/login/", **headers).status_code == 403
for invalid in [
    dict(HTTP_HOST="other.example.invalid"), dict(REMOTE_ADDR="192.0.2.1"),
    dict(HTTP_X_FORWARDED_PROTO="https,http"), dict(HTTP_X_FORWARDED_PROTO=""),
    dict(HTTP_FORWARDED="proto=http"), dict(HTTP_X_FORWARDED_HOST="other.invalid"),
    dict(HTTP_X_FORWARDED_PORT="80"),
    dict(HTTP_X_FORWARDED_HOST="site.example.invalid,site.example.invalid"),
    dict(HTTP_X_FORWARDED_PORT="443,443"),
]:
    assert client.get(path, **(headers | invalid)).status_code == 400
assert client.get("/probe-canary", **headers).status_code == 404
logging.getLogger("django.request").error("probe-canary")
logging.getLogger("psycopg").error("probe-canary")
""",
    )


def test_manual_rename_is_bound_to_one_web_service_and_new_host(hosted):
    for name in ("TRUSTED_PROXY_CIDR", "WAKE_EXPORT_URL", "WAKE_EXPORT_WEB_KEY"):
        del hosted[name]
    hosted.update(
        HOSTED_STAGE="manual",
        TRUST_RAILWAY_ENVIRONMENT="manual",
        RAILWAY_SERVICE_NAME="web",
        RAILWAY_PROJECT_ID="project",
        RAILWAY_ENVIRONMENT_ID="sandbox",
        RAILWAY_SERVICE_ID="service",
        RAILWAY_PUBLIC_DOMAIN="previous.up.railway.app",
        DJANGO_ALLOWED_HOST="current.up.railway.app",
        DJANGO_CSRF_TRUSTED_ORIGIN="https://current.up.railway.app",
    )
    run_isolated(
        hosted,
        """
import django, hashlib, os, runpy
from django.core.exceptions import ImproperlyConfigured
from django.test import Client
from unittest.mock import patch
from megalogin.config import railway_domain
from django.conf import settings
old = os.environ["RAILWAY_PUBLIC_DOMAIN"]
new = os.environ["DJANGO_ALLOWED_HOST"]
railway_domain.RENAME_PIN = hashlib.sha256(f"project|sandbox|service|{old}|{new}".encode()).hexdigest()
for changes in [
    {"RAILWAY_PROJECT_ID":"different"}, {"RAILWAY_ENVIRONMENT_ID":"different"},
    {"RAILWAY_SERVICE_ID":"different"}, {"RAILWAY_SERVICE_NAME":"worker"},
    {"RAILWAY_PUBLIC_DOMAIN":"unrelated.up.railway.app"}, {"RAILWAY_PUBLIC_DOMAIN":""},
    {"DJANGO_ALLOWED_HOST":"different.up.railway.app",
     "DJANGO_CSRF_TRUSTED_ORIGIN":"https://different.up.railway.app"},
    {"DJANGO_CSRF_TRUSTED_ORIGIN":"https://"+old},
]:
    with patch.dict(os.environ, changes):
        try:
            runpy.run_module("megalogin.config.hosted")
        except ImproperlyConfigured:
            continue
        raise AssertionError("unexpected mapping accepted")
django.setup()
assert settings.ALLOWED_HOSTS == [new]
assert settings.CSRF_TRUSTED_ORIGINS == ["https://" + new]
client = Client(enforce_csrf_checks=True)
path = "/static/vendor/bootstrap/bootstrap.min.css"
headers = dict(HTTP_HOST=new, HTTP_X_FORWARDED_PROTO="https", HTTP_X_FORWARDED_HOST=new,
               REMOTE_ADDR="100.64.0.2")
assert client.get(path, **headers).status_code == 200
for key in ("HTTP_HOST", "HTTP_X_FORWARDED_HOST"):
    assert client.get(path, **(headers | {key:old})).status_code == 400
assert client.post("/login/", **headers, HTTP_ORIGIN="https://"+old).status_code == 403
""",
    )


def test_manual_railway_ingress_requires_explicit_service_and_domain(hosted):
    for name in ("TRUSTED_PROXY_CIDR", "WAKE_EXPORT_URL", "WAKE_EXPORT_WEB_KEY"):
        del hosted[name]
    host = "synthetic-web.up.railway.app"
    hosted.update(
        HOSTED_STAGE="manual",
        TRUST_RAILWAY_ENVIRONMENT="manual",
        RAILWAY_SERVICE_NAME="web",
        RAILWAY_PUBLIC_DOMAIN=host,
        DJANGO_ALLOWED_HOST=host,
        DJANGO_CSRF_TRUSTED_ORIGIN="https://" + host,
    )
    run_isolated(
        hosted,
        """
import django, os, runpy
from django.core.exceptions import ImproperlyConfigured
from django.test import Client
from unittest.mock import patch
host = os.environ["DJANGO_ALLOWED_HOST"]
for changes in [
    {"TRUST_RAILWAY_ENVIRONMENT":"true"}, {"TRUSTED_PROXY_CIDR":"127.0.0.1/32"},
    {"RAILWAY_SERVICE_NAME":"worker"}, {"RAILWAY_PUBLIC_DOMAIN":"other.up.railway.app"},
    {"RAILWAY_PUBLIC_DOMAIN":"example.invalid", "DJANGO_ALLOWED_HOST":"example.invalid",
     "DJANGO_CSRF_TRUSTED_ORIGIN":"https://example.invalid"},
    {"WAKE_EXPORT_WEB_KEY":"a"*64, "WAKE_EXPORT_URL":"https://example.invalid"},
]:
    with patch.dict(os.environ,changes):
        try:
            runpy.run_module("megalogin.config.hosted")
        except ImproperlyConfigured:
            continue
        raise AssertionError("invalid accepted")
with patch.dict(os.environ, WAKE_EXPORT_WEB_KEY="a"*64,
                WAKE_EXPORT_URL="https://br-local-exporter.compute.cell.ap-southeast-1.aws.neon.tech"):
    del os.environ["HOSTED_STAGE"]
    try:
        runpy.run_module("megalogin.config.hosted")
    except ImproperlyConfigured:
        pass
    else:
        raise AssertionError("full stage accepted")
django.setup()
client = Client(enforce_csrf_checks=True)
path = "/static/vendor/bootstrap/bootstrap.min.css"
headers = dict(HTTP_HOST=host, HTTP_X_FORWARDED_PROTO="https", HTTP_X_FORWARDED_HOST=host,
               REMOTE_ADDR="100.64.0.2")
assert client.get(path, **headers).status_code == 200
assert client.post("/login/", **headers).status_code == 403
without_forwarded_host = headers.copy()
del without_forwarded_host["HTTP_X_FORWARDED_HOST"]
assert client.get(path, **without_forwarded_host).status_code == 400
for invalid in [dict(REMOTE_ADDR="8.8.8.8"), dict(HTTP_X_FORWARDED_PROTO="http"),
                dict(HTTP_X_FORWARDED_HOST=""), dict(HTTP_HOST="other.invalid"),
                dict(HTTP_X_FORWARDED_HOST="other.invalid"), dict(REMOTE_ADDR=""),
                dict(HTTP_X_FORWARDED_PROTO="https,http"),
                dict(HTTP_X_FORWARDED_PORT="80"), dict(HTTP_FORWARDED="proto=http")]:
    assert client.get(path, **(headers | invalid)).status_code == 400
""",
    )


def test_ingress_matches_both_hosts_case_insensitively(hosted):
    run_isolated(
        hosted,
        """
import django
django.setup()
from django.test import Client
client = Client(HTTP_HOST="Site.Example.INVALID", HTTP_X_FORWARDED_PROTO="https")
path = "/static/vendor/bootstrap/bootstrap.min.css"
assert client.get(path, HTTP_X_FORWARDED_HOST="site.example.invalid").status_code == 200
assert client.get(path, HTTP_X_FORWARDED_HOST="SITE.example.Invalid").status_code == 200
""",
    )


def test_ingress_requires_configured_socket_peer_even_with_client_headers(hosted):
    hosted["TRUSTED_PROXY_CIDR"] = "100.64.0.0/10"
    run_isolated(
        hosted,
        """
import django
django.setup()
from django.test import Client
client = Client(HTTP_HOST="site.example.invalid", HTTP_X_FORWARDED_PROTO="https",
                HTTP_X_FORWARDED_FOR="100.64.0.1", HTTP_X_REAL_IP="100.64.0.1")
path = "/static/vendor/bootstrap/bootstrap.min.css"
assert client.get(path, REMOTE_ADDR="100.127.255.254").status_code == 200
for peer in ("100.63.255.255", "100.128.0.0", "10.0.0.1", "bad-peer", ""):
    assert client.get(path, REMOTE_ADDR=peer).status_code == 400
""",
    )


def test_ingress_rejects_missing_conflicting_or_ambiguous_headers(hosted):
    run_isolated(
        hosted,
        """
import django
django.setup()
from django.test import Client
client = Client(HTTP_HOST="site.example.invalid")
path = "/static/vendor/bootstrap/bootstrap.min.css"
assert client.get(path).status_code == 400
for invalid in [
    dict(HTTP_HOST=""), dict(HTTP_HOST="site.example.invalid,site.example.invalid"),
    dict(HTTP_X_FORWARDED_HOST=""), dict(HTTP_X_FORWARDED_HOST="Site.example.invalid.evil"),
    dict(HTTP_X_FORWARDED_HOST="Site.example.invalid:443"),
    dict(HTTP_X_FORWARDED_PROTO="http"), dict(HTTP_X_FORWARDED_PROTO="https, https"),
    dict(HTTP_X_FORWARDED_PORT=""), dict(HTTP_X_FORWARDED_PORT="443,80"),
    dict(HTTP_FORWARDED="proto=https"), dict(HTTP_X_FORWARDED_SSL="on"),
    dict(HTTP_X_FORWARDED_PROTOCOL="https"),
]:
    headers = dict(HTTP_X_FORWARDED_PROTO="https") | invalid
    assert client.get(path, **headers).status_code == 400
""",
    )


@pytest.mark.parametrize("role", ["worker", "migration"])
def test_isolated_hosted_roles(hosted, role):
    hosted["DJANGO_SETTINGS_MODULE"] += "_" + role
    hosted["POSTGRES_USER"] = "phase4_" + role
    for name in ("CREDENTIAL_PUBLIC_KEY", "CREDENTIAL_KEY_VERSION", "PORT"):
        del hosted[name]
    del hosted["WAKE_WORKER_URL"]
    del hosted["WAKE_EXPORT_WEB_KEY"]
    if role == "worker":
        hosted["WAKE_EXPORT_WORKER_KEY"] = secrets.token_hex(32)
        hosted["WAKE_DUE_KEY"] = secrets.token_hex(32)
        hosted["CREDENTIAL_PRIVATE_KEY"] = encoded(PrivateKey.generate())
    else:
        del hosted["WAKE_EXPORT_URL"]
        del hosted["WAKE_QUEUED_KEY"]
        del hosted["BACKUP_PUBLIC_KEY"]
    run_isolated(
        hosted,
        """
import os, django
django.setup()
from django.conf import settings
db = settings.DATABASES["default"]
assert db["USER"] == "phase4_" + settings.PROCESS_ROLE == os.environ["POSTGRES_USER"]
assert db["HOST"] == "db.example.invalid"
assert db["OPTIONS"]["sslmode"] == "verify-full"
assert db["OPTIONS"]["sslrootcert"] == os.environ["POSTGRES_SSLROOTCERT"]
assert 0 < db["OPTIONS"]["connect_timeout"] <= 5
""",
    )


@pytest.mark.parametrize("role", ["web", "worker"])
def test_serving_roles_reject_alternate_database_credentials(hosted, role):
    if role == "worker":
        hosted["DJANGO_SETTINGS_MODULE"] += "_worker"
        hosted["POSTGRES_USER"] = "phase4_worker"
        del hosted["WAKE_WORKER_URL"]
        hosted["WAKE_EXPORT_WORKER_KEY"] = hosted.pop("WAKE_EXPORT_WEB_KEY")
        hosted["WAKE_DUE_KEY"] = secrets.token_hex(32)
        del hosted["CREDENTIAL_PUBLIC_KEY"]
        hosted["CREDENTIAL_PRIVATE_KEY"] = encoded(PrivateKey.generate())
    run_isolated(
        hosted,
        """
import os, runpy
from django.core.exceptions import ImproperlyConfigured
for name in (
    "DATABASE_PUBLIC_URL", "DATABASE_PRIVATE_URL", "POSTGRES_URL",
    "MIGRATION_DATABASE_URL_UNPOOLED", "MIGRATION_DSN",
):
    os.environ[name] = "probe-canary"
    try:
        runpy.run_module(os.environ["DJANGO_SETTINGS_MODULE"])
    except ImproperlyConfigured as exc:
        assert "probe-canary" not in str(exc)
    else:
        raise AssertionError(name)
    finally:
        del os.environ[name]
""",
    )


def test_worker_rejects_private_material_as_backup_public_key(hosted):
    hosted["POSTGRES_USER"] = "phase4_worker"
    del hosted["CREDENTIAL_PUBLIC_KEY"]
    del hosted["WAKE_WORKER_URL"]
    hosted["WAKE_EXPORT_WORKER_KEY"] = hosted.pop("WAKE_EXPORT_WEB_KEY")
    hosted["WAKE_DUE_KEY"] = secrets.token_hex(32)
    hosted["CREDENTIAL_PRIVATE_KEY"] = hosted["BACKUP_PUBLIC_KEY"] = encoded(
        PrivateKey.generate()
    )
    run_isolated(
        hosted,
        """
from django.core.exceptions import ImproperlyConfigured
try:
    import megalogin.config.hosted_worker
except ImproperlyConfigured:
    pass
else:
    raise AssertionError("Accepted private key as public")
""",
    )
