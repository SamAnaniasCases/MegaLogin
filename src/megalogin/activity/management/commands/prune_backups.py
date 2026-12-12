from typing import Any

from django.core.management.base import BaseCommand

from megalogin.activity.backup_export import prune

from .export_backups import local_storage


class Command(BaseCommand):
    help = "Expire and rotate local backup objects independently of account work."

    def handle(self, *args: Any, **options: Any) -> None:
        prune(local_storage("cleanup"))
