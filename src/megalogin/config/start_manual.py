"""Start one sleeping Railway service from its sealed synthetic profile."""

import json
import os
import sys
from collections.abc import Mapping

_FIXED = {
    "HOSTED_STAGE": "manual",
    "MEGA_MODE": "simulated",
    "NOTICE_MODE": "simulated",
    "MEGA_LIVE_ENABLED": "false",
    "MEGA_SCHEDULING_ENABLED": "false",
    "POSTGRES_PORT": "5432",
    "POSTGRES_SSLMODE": "verify-full",
}
_COMMON = {
    "POSTGRES_HOST",
    "POSTGRES_DB",
    "POSTGRES_PASSWORD",
    "POSTGRES_SSLROOTCERT",
    "DJANGO_SECRET_KEY",
    "BACKUP_PUBLIC_KEY",
    "WAKE_QUEUED_KEY",
}


def launch(environ: Mapping[str, str]) -> tuple[list[str], dict[str, str]]:
    """Unpack the role once. Django still validates all hosted settings."""
    role = environ.get("RAILWAY_SERVICE_NAME")
    if role == "web":
        command = ["python", "-m", "megalogin.config.start_hosted_web"]
        fixed = _FIXED | {"PORT": "8080", "TRUST_RAILWAY_ENVIRONMENT": "manual"}
        fields = {
            "DJANGO_ALLOWED_HOST",
            "DJANGO_CSRF_TRUSTED_ORIGIN",
            "CREDENTIAL_PUBLIC_KEY",
            "CREDENTIAL_KEY_VERSION",
            "WAKE_WORKER_URL",
        }
    elif role == "worker":
        command = [
            "gunicorn",
            "--config=python:megalogin.runtime.worker_hooks",
            "megalogin.runtime.worker:application",
        ]
        fixed = _FIXED.copy()
        fields = {"CREDENTIAL_PRIVATE_KEY"}
    else:
        raise ValueError("Unknown manual service.")

    fixed["POSTGRES_USER"] = f"phase4_{role}"
    key = f"MANUAL_{role.upper()}_PROFILE"
    if {k for k in environ if k.startswith("MANUAL_")} != {key}:
        raise ValueError("Require one sealed profile for this service.")
    env = dict(environ)
    profile = json.loads(env.pop(key))
    if (
        not isinstance(profile, dict)
        or set(profile) != set(fixed) | _COMMON | fields
        or any(profile[name] != value for name, value in fixed.items())
        or any(not isinstance(v, str) or not v.strip() for v in profile.values())
        or (set(profile) & set(env)) - {"PORT"}
    ):
        raise ValueError("Invalid manual service settings.")
    return command, env | profile


if __name__ == "__main__":
    try:
        argv, runtime_env = launch(os.environ)
        os.execvpe(argv[0], argv, runtime_env)
    except (ValueError, OSError):
        sys.exit("Manual service startup failed.")
