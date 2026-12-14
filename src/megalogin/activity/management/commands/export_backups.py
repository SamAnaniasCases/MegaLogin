from argparse import ArgumentParser
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from megalogin.activity.backup_export import drain
from megalogin.activity.backup_requests import ensure_simulated
from megalogin.activity.backup_storage import LocalStorage


def local_storage(role: str) -> LocalStorage:
    if settings.PROCESS_ROLE != role:
        raise CommandError("Use the dedicated local settings for this role.")
    try:
        ensure_simulated()
        return LocalStorage(Path(settings.LOCAL_BACKUP_DIR))
    except (ValueError, OSError):
        raise CommandError("Check local simulation and storage settings.") from None


class Command(BaseCommand):
    help = "Export up to 25 committed snapshots per pass."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--wait-seconds", type=int, default=0, choices=range(61))

    def handle(self, *args: Any, **options: Any) -> str:
        store = local_storage("backup")
        wait = options["wait_seconds"]
        if wait:
            with connection.cursor() as cursor:
                cursor.execute("LISTEN megalogin_backup")
        try:
            count = drain(store)
            if wait and not count:
                next(connection.connection.notifies(timeout=wait, stop_after=1), None)
                count = drain(store)
            return f"Verified {count} local copies."
        finally:
            if wait:
                with connection.cursor() as cursor:
                    cursor.execute("UNLISTEN megalogin_backup")
