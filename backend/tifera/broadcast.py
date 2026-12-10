"""Fan-out of server-pushed events (inventory, presence, metrics) to every
connected console over the /ws/events channel.

Publishers may run in worker threads (K8s watch loops); subscribers are
asyncio WebSocket handlers. publish() is therefore thread-safe.
"""

import asyncio
import logging
import threading

log = logging.getLogger("tifera.broadcast")

# Queued in place of a subscriber's backlog when it overflows; the events
# handler answers it with a full fresh snapshot. Dropping individual deltas
# (a pod delete, a presence change) left the client wrong until the next
# full snapshot.
RESYNC = {"type": "_resync"}


class Broadcaster:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queues: set[asyncio.Queue] = set()
        self._lock = threading.Lock()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        with self._lock:
            self._queues.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._queues.discard(q)

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._queues)

    def publish(self, message: dict) -> None:
        """Thread-safe: usable from watch/poll threads and async handlers."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(self._publish_on_loop, message)

    def _publish_on_loop(self, message: dict) -> None:
        with self._lock:
            queues = list(self._queues)
        for q in queues:
            try:
                q.put_nowait(message)
            except asyncio.QueueFull:
                # Slow consumer: never stall everyone. Discard its backlog and
                # make it resync from a snapshot instead.
                log.warning("events subscriber fell behind - forcing a resync")
                while not q.empty():
                    q.get_nowait()
                q.put_nowait(RESYNC)


broadcaster = Broadcaster()
