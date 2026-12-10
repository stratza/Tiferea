"""Server-side accounting for chunked uploads.

The browser slices a file into chunks (append=1 after the first). The size
limit used to be checked only against the client-supplied `total`, so a
client that omitted it could append without bound. The tracker counts the
bytes actually received per (user, target, path); if it has no record of an
append (e.g. after a backend restart) the caller supplies the file's current
size from the container instead.
"""

import threading
import time

_TTL = 3600   # forget uploads idle for an hour


class UploadTooLarge(ValueError):
    pass


class UploadTracker:
    def __init__(self) -> None:
        self._sizes: dict[tuple, tuple[int, float]] = {}   # key -> (bytes, last touch)
        self._lock = threading.Lock()

    def known(self, key: tuple) -> int | None:
        with self._lock:
            entry = self._sizes.get(key)
            return entry[0] if entry else None

    def add(self, key: tuple, received: int, *, append: bool, limit: int,
            current_size: int | None = None) -> int:
        """Account for a chunk before it is written; returns the new total.
        Raises UploadTooLarge (and forgets the upload) past `limit`."""
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            if append:
                entry = self._sizes.get(key)
                base = entry[0] if entry else (current_size or 0)
            else:
                base = 0
            total = base + received
            if total > limit:
                self._sizes.pop(key, None)
                raise UploadTooLarge(f"file exceeds the configured upload limit "
                                     f"({limit} bytes)")
            self._sizes[key] = (total, now)
            return total

    def finish(self, key: tuple) -> None:
        with self._lock:
            self._sizes.pop(key, None)

    def _prune(self, now: float) -> None:
        stale = [k for k, (_, t) in self._sizes.items() if now - t > _TTL]
        for k in stale:
            del self._sizes[k]


uploads = UploadTracker()
