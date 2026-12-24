import asyncio

import pytest

from iett_tracker.cache import AsyncTTLCache, UpstreamError


class Source:
    def __init__(self):
        self.calls = 0
        self.broken = False

    async def load(self):
        self.calls += 1
        await asyncio.sleep(0)
        if self.broken:
            raise UpstreamError("kapalı")
        return self.calls


def test_concurrent_requests_share_one_load():
    async def run():
        cache, source = AsyncTTLCache(), Source()
        results = await asyncio.gather(*(cache.get("k", source.load, 60) for _ in range(10)))
        assert results == [(1, False)] * 10
        assert source.calls == 1
    asyncio.run(run())


def test_failure_serves_stale_value_and_backs_off():
    async def run():
        cache, source = AsyncTTLCache(), Source()
        await cache.get("k", source.load, 0)
        source.broken = True
        assert await cache.get("k", source.load, 0) == (1, True)
        assert await cache.get("k", source.load, 0) == (1, True)
        assert source.calls == 2
    asyncio.run(run())


def test_too_old_value_is_not_served():
    async def run():
        cache, source = AsyncTTLCache(max_stale=-1), Source()
        await cache.get("k", source.load, 0)
        source.broken = True
        with pytest.raises(UpstreamError):
            await cache.get("k", source.load, 0)
    asyncio.run(run())


def test_entry_count_is_bounded():
    async def run():
        cache, source = AsyncTTLCache(max_entries=2), Source()
        for key in range(5):
            await cache.get(key, source.load, 60)
        assert len(cache._entries) == 2
    asyncio.run(run())
