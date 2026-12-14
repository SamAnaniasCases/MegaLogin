"""Explicit hosted launcher. Never run migrations on a serving process."""

import os

import django
from django.conf import settings
from django.core.management import call_command


def main() -> None:
    os.environ["DJANGO_SETTINGS_MODULE"] = "megalogin.config.hosted"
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
            f"0.0.0.0:{settings.PORT}",
            # Only trusted_ingress may interpret forwarded scheme information.
            "--forwarded-allow-ips=",
            # Parser failures can include raw request data. Access logging stays off.
            "--error-logfile",
            os.devnull,
            "megalogin.config.wsgi:application",
        ],
    )


if __name__ == "__main__":
    main()
