import asyncio
import json

from zeep import Client

from .cache import AsyncTTLCache, UpstreamError
from .config import settings
from .eta import Stop, distance_km


class StopCatalog:
    def __init__(self) -> None:
        self._cache = AsyncTTLCache(max_entries=1, retry_after=30)

    async def fetch(self) -> list[Stop]:
        stops, _ = await self._cache.get("stops", self._load, ttl=lambda stops: 86400 if stops else 300)
        return stops

    async def _load(self) -> list[Stop]:
        try:
            return await asyncio.to_thread(self._fetch_soap)
        except Exception as error:  # zeep/requests/XML hatalarının ortak bir üst sınıfı yok.
            raise UpstreamError("İETT durak kataloğu alınamadı") from error

    async def nearby(self, latitude: float, longitude: float, radius_m: int, limit: int) -> list[tuple[Stop, int]]:
        """Yarıçap içindeki durakları metre cinsinden uzaklığa göre sıralar."""
        found: dict[str, tuple[Stop, int]] = {}
        for stop in await self.fetch():
            meters = round(distance_km(latitude, longitude, stop.latitude, stop.longitude) * 1000)
            if meters <= radius_m and (stop.id not in found or meters < found[stop.id][1]):
                found[stop.id] = (stop, meters)
        return sorted(found.values(), key=lambda pair: pair[1])[:limit]

    def _fetch_soap(self) -> list[Stop]:
        if not settings.iett_stops_wsdl_url:
            return []
        client = Client(wsdl=settings.iett_stops_wsdl_url)
        payload = client.service.GetDurak_json(DurakKodu="")
        rows = json.loads(payload) if isinstance(payload, str) else payload
        stops: list[Stop] = []
        for row in rows:
            lat = row.get("Enlem", row.get("latitude"))
            lon = row.get("Boylam", row.get("longitude"))
            stop_id = row.get("DurakKodu", row.get("id"))
            if lat is None or lon is None or stop_id is None:
                continue
            try:
                stops.append(Stop(
                    id=str(stop_id),
                    name=str(row.get("DurakAdi", row.get("name", stop_id))),
                    latitude=float(lat), longitude=float(lon),
                    line=row.get("HatKodu", row.get("line")),
                ))
            except (ValueError, TypeError):
                continue  # Tek bozuk kayıt tüm kataloğu düşürmesin.
        return stops
