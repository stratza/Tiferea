"""Backpressure/overflow bridge (wsbridge) and upload accounting (uploads)."""

import asyncio
import threading
import time

import pytest

from tifera.uploads import UploadTooLarge, UploadTracker
from tifera.wsbridge import OVERFLOW, Outbox


def test_overflow_mode_signals_once_and_drops():
    async def scenario():
        box = Outbox(asyncio.get_running_loop(), max_bytes=10, block=False)
        producer = threading.Thread(target=lambda: [box.put(b"x" * 6) for _ in range(5)])
        producer.start()
        producer.join()
        await asyncio.sleep(0)
        items = []
        while not box._queue.empty():
            items.append(await box.get())
        return items

    items = asyncio.run(scenario())
    # first chunk fits; the second would exceed 10 bytes -> one OVERFLOW, rest dropped
    assert items == [b"x" * 6, OVERFLOW]


def test_block_mode_applies_backpressure_until_drained():
    async def scenario():
        box = Outbox(asyncio.get_running_loop(), max_bytes=10, block=True)
        done = threading.Event()

        def produce():
            for _ in range(3):
                box.put(b"y" * 6)
            done.set()

        threading.Thread(target=produce, daemon=True).start()
        await asyncio.sleep(0.2)
        assert not done.is_set()           # producer is held back
        received = 0
        while received < 18:
            chunk = await asyncio.wait_for(box.get(), 2)
            received += len(chunk)
            box.done(chunk)
        await asyncio.sleep(0.05)
        return done.is_set(), box.pending

    finished, pending = asyncio.run(scenario())
    assert finished and pending == 0


def test_block_mode_close_releases_producer():
    async def scenario():
        box = Outbox(asyncio.get_running_loop(), max_bytes=4, block=True)
        released = threading.Event()

        def produce():
            box.put(b"aaaa")
            box.put(b"bbbb")       # blocks: nothing drains
            released.set()

        threading.Thread(target=produce, daemon=True).start()
        await asyncio.sleep(0.1)
        assert not released.is_set()
        box.close()
        start = time.monotonic()
        while not released.is_set() and time.monotonic() - start < 2:
            await asyncio.sleep(0.02)
        return released.is_set()

    assert asyncio.run(scenario())


def test_upload_tracker_enforces_limit_without_client_total():
    t = UploadTracker()
    key = ("alice", "ns/p/c", "/tmp/f")
    assert t.add(key, 6, append=False, limit=10) == 6
    with pytest.raises(UploadTooLarge):
        t.add(key, 6, append=True, limit=10)
    assert t.known(key) is None             # forgotten after rejection


def test_upload_tracker_resumes_from_container_size():
    t = UploadTracker()
    key = ("alice", "ns/p/c", "/tmp/f")
    # no record (e.g. backend restarted mid-upload): base on the file's size
    with pytest.raises(UploadTooLarge):
        t.add(key, 5, append=True, limit=10, current_size=8)
    assert t.add(key, 5, append=True, limit=10, current_size=2) == 7
    t.finish(key)
    assert t.known(key) is None
