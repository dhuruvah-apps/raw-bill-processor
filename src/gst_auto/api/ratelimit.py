"""A small in-memory limit on how often one address may try to sign in. The account lock covers a single user; this
covers someone trying many usernames. Behind a reverse proxy, also limit /auth there."""
import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    def __init__(self, attempts: int, seconds: float) -> None:
        self._attempts = attempts
        self._seconds = seconds
        self._seen: defaultdict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        """Count an attempt by `key`; False when it has made too many in the window."""
        now = time.monotonic()
        with self._lock:
            window = self._seen[key]
            while window and now - window[0] > self._seconds:
                window.popleft()
            if len(window) >= self._attempts:
                return False
            window.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._seen.clear()


login_limiter = RateLimiter(attempts=10, seconds=60)
