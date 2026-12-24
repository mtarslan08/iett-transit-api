import re
import asyncio
import time
from datetime import UTC, datetime

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel

from .cache import AsyncTTLCache, UpstreamError
from .config import settings


class Arrival(BaseModel):
    line: str
    origin: str | None = None
    departure_time: str | None = None
    eta_minutes: int | None = None
    plate: str | None = None
    door_number: str | None = None
    direction: str | None = None
    last_location: str | None = None
    raw_text: str


class IettArrivalProvider:
    url = "https://iett.istanbul/WMyBus"

    def __init__(self) -> None:
        # Dakika bazlı varışlar hızla eskir; bir dakikadan eski veri gösterilmez.
        self._cache = AsyncTTLCache(max_entries=1024, max_stale=60, retry_after=15)
        self.last_error: str | None = None
        self.last_success_at: datetime | None = None

    async def fetch(self, stop_code: str, line_code: str) -> dict:
        key = (stop_code.strip(), line_code.strip().upper())
        try:
            result, stale = await self._cache.get(key, lambda: self._load(*key), ttl=15)
        except UpstreamError:
            return {"available": False, "stale": True, "fetched_at": datetime.now(UTC), "source": self.url, "line": key[1], "arrivals": []}
        return {**result, "stale": stale}

    async def _load(self, stop_code: str, line_code: str) -> dict:
        started = time.monotonic()
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(timeout=settings.iett_request_timeout_seconds, follow_redirects=True) as client:
                    response = await client.get(self.url, params={"dcode": stop_code, "hcode": line_code})
                    response.raise_for_status()
                result = self._parse(response.text, line_code)
                self.last_success_at = result["fetched_at"]
                self.last_error = None
                return result
            except (httpx.HTTPError, ValueError) as error:
                # Yalnızca hızlı hatalar tekrar denenir; yavaş kaynak kullanıcıyı bekletmesin.
                if attempt == 2 or time.monotonic() - started >= settings.iett_request_timeout_seconds / 2:
                    self.last_error = "İETT durak varış kaynağı alınamadı"
                    raise UpstreamError(self.last_error) from error
                await asyncio.sleep(0.35 * (attempt + 1))

    def status(self) -> dict:
        return {"source": self.url, "last_success_at": self.last_success_at, "last_error": self.last_error}

    def _parse(self, html: str, line_code: str) -> dict:
        soup = BeautifulSoup(html, "html.parser")
        arrivals: list[Arrival] = []
        for item in soup.select("#departure .line-item, #depar .line-item"):
            text = " ".join(item.stripped_strings)
            # Başlık satırlarında "dk" yoktur. Hat koduna göre elemek yanlıştır: "34" kodu 13:34 saatinde de geçer.
            time_match = re.search(r"\b(\d{1,2}[:.]\d{2})\b", text)
            eta_match = re.search(r"\b(\d+)\s*dk\b", text, re.IGNORECASE)
            if not eta_match:
                continue
            origin = text.split("(", 1)[0].strip() or None
            arrivals.append(Arrival(
                line=line_code.upper(),
                origin=origin,
                departure_time=time_match.group(1).replace(".", ":") if time_match else None,
                eta_minutes=int(eta_match.group(1)),
                raw_text=text,
            ))
        return {
            "available": True,
            "fetched_at": datetime.now(UTC),
            "source": self.url,
            "line": line_code.upper(),
            "arrivals": arrivals,
        }
