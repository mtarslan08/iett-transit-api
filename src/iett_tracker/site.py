"""iett.istanbul sitesinin JSON uçları."""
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


async def route_pins(line_code: str) -> list[dict]:
    code = line_code.strip().upper()

    async def load() -> list[dict]:
        payload = await _get_json("GetRoutePinV2", {"q": f"{code}_G_D0"})
        return payload if isinstance(payload, list) else []

    rows, _ = await _map_cache.get(code, load, ttl=lambda rows: 86400 if rows else 300)
    return rows
