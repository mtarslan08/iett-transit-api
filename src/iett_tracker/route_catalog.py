import re
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel

from .cache import AsyncTTLCache, UpstreamError
from .site import ROUTE_STATION_URL, search_items


class RouteStop(BaseModel):
    stop_id: str
    name: str | None = None
    sequence: int | None = None
    latitude: float | None = None
    longitude: float | None = None


class RouteDirection(BaseModel):
    line: str
    direction: int
    stops: list[RouteStop]


class RouteCatalog:
    def __init__(self) -> None:
        self._cache = AsyncTTLCache()

    async def fetch(self, line_code: str) -> list[RouteDirection]:
        key = line_code.strip().upper()
        try:
            # Boş sonuç geçici olabilir; bir gün boyunca saklanmaz.
            routes, _ = await self._cache.get(key, lambda: self._fetch_directions(key), ttl=lambda routes: 86400 if routes else 300)
        except UpstreamError:
            return []
        return routes

    async def _fetch_directions(self, line_code: str) -> list[RouteDirection]:
        items = await search_items(line_code)
        name = next((item.get("Name") for item in items if item["Code"].upper() == line_code), None)
        if not name:
            return []
        # Kaynakta ayraç hem "A - B" hem "A-B" biçiminde gelebiliyor.
        start, _, end = (part.strip() for part in name.partition(" - " if " - " in name else "-"))
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(
                    f"{ROUTE_STATION_URL}/GetStationForRoute",
                    params={"hatkod": line_code, "hatstart": start, "hatend": end, "langid": 1},
                )
                response.raise_for_status()
        except httpx.HTTPError as error:
            raise UpstreamError("İETT hat durakları alınamadı") from error
        soup = BeautifulSoup(response.text, "html.parser")
        results: list[RouteDirection] = []
        for direction, block in enumerate(soup.select(".line-pass-body"), start=1):
            stops = []
            for index, anchor in enumerate(block.select("a[href*='StationDetail']"), start=1):
                href = anchor.get("href", "")
                match = re.search(r"dkod=([^&]+)", href)
                if not match:
                    continue
                query = parse_qs(urlparse(href).query)
                label = unquote(query.get("stationname", [anchor.get_text(" ", strip=True)])[0]).split("-", 1)[0].strip()
                stops.append(RouteStop(stop_id=match.group(1), name=label, sequence=index))
            if stops:
                results.append(RouteDirection(line=line_code, direction=direction, stops=stops))
        return results
