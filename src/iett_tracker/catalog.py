import asyncio
import re

from .cache import AsyncTTLCache, UpstreamError
from .config import settings
from .eta import Stop, distance_km
from .soap import SOURCE_ERRORS, call_soap

# Tüm şehrin durakları tek yanıtta gelir; canlı konumlardan uzun sürebilir.
CATALOG_TIMEOUT_SECONDS = 40


class StopCatalog:
    def __init__(self) -> None:
        self._cache = AsyncTTLCache(max_entries=1, retry_after=30)

    async def fetch(self) -> list[Stop]:
        stops, _ = await self._cache.get("stops", self._load, ttl=lambda stops: 86400 if stops else 300)
        return stops

    async def _load(self) -> list[Stop]:
        try:
            return await asyncio.to_thread(self._fetch_soap)
        except SOURCE_ERRORS as error:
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
        rows = call_soap(
            settings.iett_stops_wsdl_url, "GetDurak_json",
            "<SOAP-ENV:Body><ns1:GetDurak_json><ns1:DurakKodu></ns1:DurakKodu></ns1:GetDurak_json></SOAP-ENV:Body>",
            CATALOG_TIMEOUT_SECONDS,
        )
        stops = self._parse(rows)
        if rows and not stops:
            raise ValueError("İETT durak kayıtlarının biçimi tanınmadı")
        return stops

    @staticmethod
    def _parse(rows: list[dict]) -> list[Stop]:
        """Koordinat kaynakta "POINT (boylam enlem)" metni olarak gelir."""
        stops: list[Stop] = []
        for row in rows:
            point = re.search(r"POINT\s*\(\s*([\d.]+)\s+([\d.]+)\s*\)", str(row.get("KOORDINAT")))
            stop_id = row.get("SDURAKKODU")
            if not point or stop_id is None:
                continue
            try:
                stops.append(Stop(
                    id=str(stop_id), name=str(row.get("SDURAKADI") or stop_id).strip(),
                    latitude=float(point[2]), longitude=float(point[1]),
                ))
            except ValueError:
                continue  # Tek bozuk kayıt tüm kataloğu düşürmesin.
        return stops
