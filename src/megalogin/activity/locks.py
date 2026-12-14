from collections.abc import Iterator
from contextlib import contextmanager

from django.db import connection


@contextmanager
def advisory_turn(key: int) -> Iterator[bool]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [key])
        acquired = cursor.fetchone()[0]
    session = connection.connection
    try:
        yield acquired
    finally:
        if acquired and connection.connection is session:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [key])
