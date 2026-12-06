import base64
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.contrib.staticfiles import finders
from django.db import connection


def test_public_page(client):
    response = client.get("/")
    assert response.status_code == 200
    html = response.content.decode()
    for text in ("MegaLogin", "Signed out", "Live automation is disabled"):
        assert text in html
    assert 'href="/static/vendor/bootstrap/bootstrap.min.css"' in html
    assert "<form" not in html


def test_bootstrap_is_vendored():
    asset = finders.find("vendor/bootstrap/bootstrap.min.css")
    assert asset
    banner = Path(asset).read_text(encoding="utf-8").splitlines()[1].split()
    assert banner[:3] == ["*", "Bootstrap", "v5.3.8"]


def test_private_dashboard_is_closed(client):
    response = client.get("/dashboard/")
    assert response.status_code == 302
    assert response["Location"] == "/login/"
    body = response.content.decode()
    assert "Signed in" not in body
    assert "Change password" not in body


def test_no_registration(client):
    assert client.get("/signup/").status_code == 404


@pytest.mark.django_db
def test_postgres_major_version():
    with connection.cursor() as cursor:
        cursor.execute("SHOW server_version_num")
        assert int(cursor.fetchone()[0]) // 10000 == 17


@pytest.mark.parametrize(
    "missing",
    [
        "DJANGO_SECRET_KEY",
        "POSTGRES_PASSWORD",
        "CREDENTIAL_PUBLIC_KEY",
        "CREDENTIAL_KEY_VERSION",
    ],
)
def test_missing_configuration(missing):
    required_values = {
        "DJANGO_SECRET_KEY": "synthetic-marker-for-DJANGO_SECRET_KEY",
        "POSTGRES_PASSWORD": "synthetic-marker-for-POSTGRES_PASSWORD",
        "CREDENTIAL_PUBLIC_KEY": base64.b64encode(b"k" * 32).decode("ascii"),
        "CREDENTIAL_KEY_VERSION": "synthetic-key-v1",
    }
    environment = os.environ.copy()
    environment.pop("CREDENTIAL_PRIVATE_KEY", None)
    environment.update(required_values)
    del environment[missing]
    result = subprocess.run(
        [sys.executable, "manage.py", "check"],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert f"Set {missing}" in result.stderr
    for name in set(required_values) - {missing}:
        assert environment[name] not in result.stderr
        assert environment[name] not in result.stdout
