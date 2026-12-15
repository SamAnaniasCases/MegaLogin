"""Keep hosted tests independent of ambient exporter configuration."""

import os

import pytest


@pytest.fixture(autouse=True)
def guard_export_transport(monkeypatch):
    for name in tuple(os.environ):
        if name.startswith("WAKE_EXPORT_"):
            monkeypatch.delenv(name)

    # Transport tests opt in with their own synthetic settings and replacement.
    calls = []

    def intercept(*args, **kwargs):
        calls.append(True)
        raise ConnectionError

    monkeypatch.setattr("megalogin.runtime.wake.HTTPSConnection", intercept)
    yield
    assert not calls, "unexpected exporter transport"
