"""Thread -> event-loop byte pipe with a hard backlog budget.

Exec/PTY/log pump threads produce output as fast as the source allows; a
browser on a slow link drains it far slower. An unbounded queue between them
grows until the pod is OOM-killed. An Outbox caps the bytes in flight per
connection and, when the budget is exhausted, either:

  block=True   makes the producer thread wait (backpressure - the kubelet or
               PTY then slows the source down). For single-consumer streams:
               kubectl consoles and log follow.
  block=False  stops queueing and hands the consumer OVERFLOW once, so it can
               drop the connection. For shared terminal sessions, where one
               slow viewer must not stall the PTY for everyone; the client
               reattaches and gets the (byte-bounded) scrollback replay.

put() is called from worker threads only (a blocking put on the event loop
would deadlock); get()/done() run on the loop.
"""

import asyncio
import logging
import threading

log = logging.getLogger("tifera.wsbridge")

OVERFLOW = object()


class Outbox:
    def __init__(self, loop: asyncio.AbstractEventLoop, *, max_bytes: int,
                 block: bool) -> None:
        self._loop = loop
        self._queue: asyncio.Queue = asyncio.Queue()
        self._max = max(1, max_bytes)
        self._block = block
        self._pending = 0
        self._cond = threading.Condition()
        self._closed = False
        self._overflowed = False

    # -- producer side (worker threads) ------------------------------------

    def put(self, chunk: bytes | None) -> None:
        """Queue a chunk; None signals end of stream."""
        if chunk is None:
            self._deliver(None)
            return
        n = len(chunk)
        with self._cond:
            if self._closed or self._overflowed:
                return
            # A single chunk larger than the budget still passes when nothing
            # else is pending, so progress is always possible.
            if self._pending and self._pending + n > self._max:
                if not self._block:
                    self._overflowed = True
                    self._deliver(OVERFLOW)
                    return
                while (self._pending and self._pending + n > self._max
                       and not self._closed):
                    self._cond.wait(0.5)
                if self._closed:
                    return
            self._pending += n
        self._deliver(chunk)

    def _deliver(self, item) -> None:
        try:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, item)
        except RuntimeError:   # loop closed during shutdown
            pass

    # -- consumer side (event loop) ----------------------------------------

    async def get(self):
        return await self._queue.get()

    def done(self, chunk: bytes) -> None:
        """Mark a chunk as sent, releasing its share of the budget."""
        with self._cond:
            self._pending = max(0, self._pending - len(chunk))
            self._cond.notify_all()

    def close(self) -> None:
        """Consumer is gone: release any blocked producer, drop further data."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    @property
    def pending(self) -> int:
        with self._cond:
            return self._pending
