import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable
from typing import Any


class UpstreamError(Exception):
    """İETT kaynağı yanıt vermedi veya beklenmeyen bir yanıt döndürdü."""


class _Entry:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.has_value = False
        self.value: Any = None
        self.loaded_at = 0.0
        self.expires_at = 0.0
        self.retry_at = 0.0


class AsyncTTLCache:
    """Anahtar başına kilitli, boyutu sınırlı TTL cache.

    Kaynak hata verirse `max_stale` süresi dolmamış son değeri `stale=True` ile
    döndürür. Hatadan sonra `retry_after` saniye boyunca kaynağa tekrar gidilmez.
    """

    def __init__(self, max_entries: int = 512, max_stale: float = float("inf"), retry_after: float = 5) -> None:
        self.max_entries = max_entries
        self.max_stale = max_stale
        self.retry_after = retry_after
        self._entries: OrderedDict[Hashable, _Entry] = OrderedDict()

    async def get(
        self,
        key: Hashable,
        load: Callable[[], Awaitable[Any]],
        ttl: float | Callable[[Any], float],
    ) -> tuple[Any, bool]:
        """`(değer, stale)` döndürür; kullanılabilir değer yoksa UpstreamError yükseltir."""
        entry = self._entries.get(key)
        if entry is None:
            entry = self._entries[key] = _Entry()
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
        else:
            self._entries.move_to_end(key)

        async with entry.lock:
            now = time.monotonic()
            if entry.has_value and now < entry.expires_at:
                return entry.value, False
            if now < entry.retry_at:
                return self._stale_value(entry), True
            try:
                value = await load()
            except UpstreamError:
                entry.retry_at = time.monotonic() + self.retry_after
                return self._stale_value(entry), True
            now = time.monotonic()
            entry.has_value = True
            entry.value = value
            entry.loaded_at = now
            entry.expires_at = now + (ttl(value) if callable(ttl) else ttl)
            entry.retry_at = 0.0
            return value, False

    def _stale_value(self, entry: _Entry) -> Any:
        if entry.has_value and time.monotonic() - entry.loaded_at <= self.max_stale:
            return entry.value
        raise UpstreamError("İETT kaynağına şu anda ulaşılamıyor")
