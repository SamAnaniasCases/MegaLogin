"""Explicit local container command. No development server or hosted listener."""

import os

import django
from django.core.management import call_command


def main() -> None:
    os.environ["DJANGO_SETTINGS_MODULE"] = "megalogin.config.validation"
    port = int(os.environ["PORT"])
    if not 1024 <= port <= 65535:
        raise ValueError("Invalid local PORT.")
    django.setup()
    call_command("check", deploy=True, fail_level="WARNING")
    os.execvp(
        "gunicorn",
        [
            "gunicorn",
            "--no-control-socket",
            "--workers",
            "1",
            "--bind",
            f"127.0.0.1:{port}",
            "megalogin.config.wsgi:application",
        ],
    )


if __name__ == "__main__":
    main()
