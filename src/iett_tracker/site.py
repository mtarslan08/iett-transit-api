"""iett.istanbul sitesinin JSON uçları."""
import asyncio
import re

import httpx

from .cache import AsyncTTLCache, UpstreamError

ROUTE_STATION_URL = "https://iett.istanbul/tr/RouteStation"

_search_cache = AsyncTTLCache()
_map_cache = AsyncTTLCache(max_entries=128)


async def _get_json(path: str, params: dict):
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(f"{ROUTE_STATION_URL}/{path}", params=params)
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise UpstreamError(f"iett.istanbul {path} yanıtı alınamadı") from error


async def search_items(query: str) -> list[dict]:
    async def load() -> list[dict]:
        payload = await _get_json("GetSearchItems", {"key": query, "langid": 1})
        items = payload.get("list") if isinstance(payload, dict) else None
        return [item for item in items or [] if item.get("Code")]

    items, _ = await _search_cache.get(query.upper(), load, ttl=3600)
    return items


def _line_points(geometry: object) -> list[list[float]]:
    """LINESTRING metnini [enlem, boylam] listesine çevirir."""
    return [[float(lat), float(lon)] for lon, lat in re.findall(r"(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)", str(geometry or ""))]


async def route_pins(line_code: str) -> list[dict]:
    """Hattın gidiş (G) ve dönüş (D) güzergâhları."""
    code = line_code.strip().upper()

    async def load() -> list[dict]:
        payloads = await asyncio.gather(*(_get_json("GetRoutePinV2", {"q": f"{code}_{way}_D0"}) for way in "GD"))
        return [
            {**row, "direction": way, "path": _line_points(row.get("line"))}
            for way, payload in zip("GD", payloads) if isinstance(payload, list)
            for row in payload
        ]

    rows, _ = await _map_cache.get(code, load, ttl=lambda rows: 86400 if rows else 300)
    return rows
