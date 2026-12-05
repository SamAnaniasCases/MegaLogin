import os
from pathlib import Path
import sys

from django.core.management import execute_from_command_line


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "megalogin.config.settings")
    execute_from_command_line(sys.argv)
