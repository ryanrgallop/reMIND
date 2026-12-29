import asyncio
import time
import pytest

from app.queue import DecodeQueue, QueueTimeoutError


def test_decode_queue_prioritizes_live_over_backfill_and_preserves_fifo():
    async def _run():
        q = DecodeQueue(max_concurrency=1, live_first=True)
        gate = asyncio.Event()
        order: list[str] = []

        async def _blocker():
            order.append("blocker_start")
            await gate.wait()
            order.append("blocker_end")
            return "blocker"

        async def _job(name: str):
            order.append(name)
            return name

        t0 = asyncio.create_task(q.run("backfill", _blocker))
        await asyncio.sleep(0.02)

        t_bf1 = asyncio.create_task(q.run("backfill", lambda: _job("bf1")))
        t_bf2 = asyncio.create_task(q.run("backfill", lambda: _job("bf2")))
        t_live1 = asyncio.create_task(q.run("live", lambda: _job("live1")))
        t_live2 = asyncio.create_task(q.run("live", lambda: _job("live2")))
        await asyncio.sleep(0.02)

        snap = q.snapshot()
        assert snap["live_pending_requests"] == 2
        assert snap["backfill_pending_requests"] == 2
        assert snap["pending_requests"] == 4

        gate.set()
        results = await asyncio.gather(t0, t_bf1, t_bf2, t_live1, t_live2)
        assert results == ["blocker", "bf1", "bf2", "live1", "live2"]
        assert order == ["blocker_start", "blocker_end", "live1", "live2", "bf1", "bf2"]

    asyncio.run(_run())


def test_decode_queue_raises_queue_timeout_error_and_releases_slot():
    async def _run():
        q = DecodeQueue(max_concurrency=1, live_first=True)
        gate = asyncio.Event()

        async def _blocker():
            await gate.wait()
            return "done"

        async def _fast():
            return "ok"

        t0 = asyncio.create_task(q.run("backfill", _blocker))
        await asyncio.sleep(0.02)

        with pytest.raises(QueueTimeoutError):
            await q.run("live", _fast, queue_deadline=time.monotonic() + 0.03)

        gate.set()
        assert await t0 == "done"
        assert await q.run("live", _fast) == "ok"
        assert q.snapshot()["pending_requests"] == 0

    asyncio.run(_run())
