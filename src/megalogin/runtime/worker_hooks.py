"""Gunicorn configuration for the single private process. Load Django after fork."""

import os
from typing import Any

bind = "[::]:8000"
workers = 1
control_socket_disable = True
preload_app = False
forwarded_allow_ips = ""
errorlog = os.devnull
accesslog = None
os.environ["DJANGO_SETTINGS_MODULE"] = "megalogin.config.hosted_worker"


def post_worker_init(worker: Any) -> None:
    from . import worker as listener

    listener.supervisor = listener.Supervisor(lambda: worker.alive)
    listener.supervisor.wake()


def worker_exit(server: Any, worker: Any) -> None:
    if worker.booted:
        from . import worker as listener

        worker.alive = False
        listener.supervisor.join(5)
