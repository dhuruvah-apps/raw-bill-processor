"""The one lock that serialises everything that changes the workspace files.

The data lives in CSV and JSON files that are read, changed and rewritten whole, so two writers at once could overwrite
each other. Requests and background jobs take turns on this lock. It holds within one server process: run the API with
one worker.
"""
import threading
from collections.abc import Iterator
from contextlib import contextmanager

write_lock = threading.RLock()
WAIT_SECONDS = 15  # how long a request waits for a running job before it is told to try again


class Busy(Exception):
    """Another writer (usually a background job) held the lock for longer than a request should wait."""


@contextmanager
def writing(wait: float | None = None) -> Iterator[None]:
    if not write_lock.acquire(timeout=WAIT_SECONDS if wait is None else wait):
        raise Busy
    try:
        yield
    finally:
        write_lock.release()
