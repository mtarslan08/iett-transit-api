from datetime import UTC, datetime, timedelta, timezone
import asyncio
import json
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

import httpx
from zeep import Client

from .cache import AsyncTTLCache, UpstreamError
from .config import settings
from .models import LiveSnapshot, Vehicle

ISTANBUL = timezone(timedelta(hours=3))
# ET.ParseError bir ValueError değildir; İETT hata sayfası döndürdüğünde oluşur.
SOURCE_ERRORS = (httpx.HTTPError, ValueError, TypeError, AttributeError, ET.ParseError)


class IettProvider:
    """İETT cevabını uygulamanın sabit veri modeline dönüştürür."""

    def __init__(self) -> None:
        self._fleet_cache = AsyncTTLCache(max_entries=1, max_stale=300)
        self._line_cache = AsyncTTLCache(max_entries=256, max_stale=300)
        self._last_snapshot: LiveSnapshot | None = None
        self._last_attempt_at: datetime | None = None
        self._last_error: str | None = None

    async def fetch(self) -> LiveSnapshot:
        try:
            snapshot, stale = await self._fleet_cache.get("fleet", self._load_fleet, settings.live_cache_seconds)
        except UpstreamError:
            return LiveSnapshot(fetched_at=datetime.now(UTC), source="unavailable", vehicles=[], stale=True)
        return snapshot.model_copy(update={"stale": True}) if stale else snapshot

    async def _load_fleet(self) -> LiveSnapshot:
        self._last_attempt_at = datetime.now(UTC)
        try:
            snapshot = await self._with_retry(self._fetch_uncached)
        except UpstreamError:
            self._last_error = "İETT canlı filosu alınamadı"
            raise
        self._last_snapshot = snapshot
        self._last_error = None
        return snapshot

    @staticmethod
    async def _with_retry(load):
        for attempt in range(3):
            try:
                return await load()
            except SOURCE_ERRORS as error:
                if attempt == 2:
                    raise UpstreamError("İETT canlı araç kaynağı alınamadı") from error
                await asyncio.sleep(0.4 * (attempt + 1))

    async def _fetch_uncached(self) -> LiveSnapshot:
        if settings.iett_wsdl_url:
            rows = await asyncio.to_thread(self._fetch_soap_rows)
            return self._snapshot(rows, settings.iett_wsdl_url)
        if not settings.iett_live_url:
            return LiveSnapshot(fetched_at=datetime.now(UTC), source="not-configured", vehicles=[])

        async with httpx.AsyncClient(timeout=settings.iett_request_timeout_seconds) as client:
            response = await client.get(settings.iett_live_url)
            response.raise_for_status()
            payload = response.json()

        # Endpoint formatı doğrulanınca bu normalize edici alan eşleştirmesi genişletilecek.
        rows = payload if isinstance(payload, list) else payload.get("features", [])
        return self._snapshot(rows, settings.iett_live_url)

    async def fetch_line(self, line_code: str) -> LiveSnapshot | None:
        """Resmi İETT hat bazlı SOAP akışı; HatKodu ve AuthHeader kullanır."""
        if not settings.iett_wsdl_url:
            return None
        code = line_code.strip().upper()

        async def fetch_rows() -> LiveSnapshot:
            rows = await asyncio.to_thread(self._fetch_line_soap_rows, code)
            return self._snapshot(rows, f"{settings.iett_wsdl_url}#GetHatOtoKonum_json")

        try:
            line_snapshot, stale = await self._line_cache.get(
                code, lambda: self._with_retry(fetch_rows), settings.live_cache_seconds
            )
        except UpstreamError:
            return None
        fleet_snapshot = await self.fetch()
        fleet_by_door = {self._door_key(v.door_number): v for v in fleet_snapshot.vehicles if v.door_number}
        merged = []
        for vehicle in line_snapshot.vehicles:
            fleet_vehicle = fleet_by_door.get(self._door_key(vehicle.door_number))
            if fleet_vehicle:
                vehicle = vehicle.model_copy(update={
                    "plate": fleet_vehicle.plate,
                    "garage": fleet_vehicle.garage,
                    "speed_kmh": fleet_vehicle.speed_kmh,
                })
            merged.append(vehicle)
        return line_snapshot.model_copy(update={"vehicles": merged, "stale": stale})

    def _fetch_soap_rows(self) -> list[dict]:
        try:
            client = Client(wsdl=settings.iett_wsdl_url)
            payload = client.service.GetFiloAracKonum_json()
            return json.loads(payload) if isinstance(payload, str) else payload
        except Exception:
            # WSDL'deki bozuk AuthHeader tanımını atlayıp ASMX metodunu doğrudan çağır.
            endpoint = settings.iett_wsdl_url.split("?", 1)[0]
            envelope = '''<?xml version="1.0" encoding="UTF-8"?>
<SOAP-ENV:Envelope xmlns:SOAP-ENV="http://schemas.xmlsoap.org/soap/envelope/" xmlns:ns1="http://tempuri.org/">
  <SOAP-ENV:Body><ns1:GetFiloAracKonum_json /></SOAP-ENV:Body>
</SOAP-ENV:Envelope>'''
            response = httpx.post(endpoint, content=envelope, headers={
                "Content-Type": "text/xml; charset=utf-8",
                "SOAPAction": '"http://tempuri.org/GetFiloAracKonum_json"',
            }, timeout=settings.iett_request_timeout_seconds)
            response.raise_for_status()
            root = ET.fromstring(response.content)
            result = next((node.text for node in root.iter() if node.tag.endswith("Result") and node.text), None)
            if not result:
                raise ValueError("İETT SOAP yanıtında araç sonucu bulunamadı")
            return json.loads(result)

    def _fetch_line_soap_rows(self, line_code: str) -> list[dict]:
        endpoint = settings.iett_wsdl_url.split("?", 1)[0]
        username = escape(settings.iett_api_username or "")
        password = escape(settings.iett_api_password or "")
        envelope = f'''<?xml version="1.0" encoding="UTF-8"?>
<SOAP-ENV:Envelope xmlns:SOAP-ENV="http://schemas.xmlsoap.org/soap/envelope/" xmlns:ns1="http://tempuri.org/">
  <SOAP-ENV:Header><ns1:AuthHeader><ns1:Username>{username}</ns1:Username><ns1:Password>{password}</ns1:Password></ns1:AuthHeader></SOAP-ENV:Header>
  <SOAP-ENV:Body><ns1:GetHatOtoKonum_json><ns1:HatKodu>{escape(line_code)}</ns1:HatKodu></ns1:GetHatOtoKonum_json></SOAP-ENV:Body>
</SOAP-ENV:Envelope>'''
        response = httpx.post(endpoint, content=envelope.encode(), headers={
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPAction": '"http://tempuri.org/GetHatOtoKonum_json"',
        }, timeout=settings.iett_request_timeout_seconds)
        response.raise_for_status()
        root = ET.fromstring(response.content)
        result = next((node.text for node in root.iter() if node.tag.endswith("Result") and node.text), None)
        if not result:
            raise ValueError("İETT hat SOAP yanıtında araç sonucu bulunamadı")
        return json.loads(result)

    def _snapshot(self, rows: list[dict], source: str) -> LiveSnapshot:
        vehicles: list[Vehicle] = []
        now = datetime.now(UTC)
        expired = 0
        for row in rows:
            props = row.get("properties", row)
            geometry = row.get("geometry", {})
            coords = geometry.get("coordinates", [props.get("longitude", props.get("boylam")), props.get("latitude", props.get("enlem"))])
            if props.get("Enlem") is not None and props.get("Boylam") is not None:
                coords = [props.get("Boylam"), props.get("Enlem")]
            if props.get("enlem") is not None and props.get("boylam") is not None:
                coords = [props.get("boylam"), props.get("enlem")]
            if len(coords) < 2 or coords[0] is None or coords[1] is None:
                continue
            recorded_at = self._parse_time(props.get("Saat", props.get("son_konum_zamani")))
            if recorded_at and (now - recorded_at).total_seconds() > settings.max_vehicle_age_seconds:
                expired += 1
                continue
            try:
                vehicles.append(Vehicle(
                    id=str(props.get("id", props.get("vehicle_id", props.get("KapiNo", props.get("kapino", props.get("plate", "unknown")))))),
                    line=props.get("line", props.get("route", props.get("hatkodu"))),
                    plate=props.get("plate", props.get("Plaka")),
                    door_number=props.get("door_number", props.get("KapiNo", props.get("kapino"))),
                    garage=props.get("garage", props.get("Garaj")),
                    speed_kmh=props.get("speed_kmh", props.get("Hiz")),
                    longitude=float(coords[0]), latitude=float(coords[1]),
                    bearing=props.get("bearing"),
                    direction=props.get("direction", props.get("yon")),
                    route_code=props.get("route_code", props.get("guzergahkodu")),
                    nearest_stop_id=str(props.get("nearest_stop_id", props.get("yakinDurakKodu"))) if props.get("yakinDurakKodu") is not None else None,
                    recorded_at=recorded_at,
                ))
            except (ValueError, TypeError):
                continue  # Tek bozuk kayıt tüm filoyu düşürmesin.
        return LiveSnapshot(fetched_at=now, source=source, vehicles=vehicles, raw_count=len(rows), expired_count=expired)

    @staticmethod
    def _door_key(value: str | None) -> str:
        return "".join(str(value or "").upper().split()).replace("-", "")

    def status(self) -> dict:
        snapshot = self._last_snapshot
        return {
            "source": snapshot.source if snapshot else ("not-fetched"),
            "last_attempt_at": self._last_attempt_at,
            "last_success_at": snapshot.fetched_at if snapshot else None,
            "fetched_at": snapshot.fetched_at if snapshot else None,
            "raw_vehicle_count": snapshot.raw_count if snapshot else 0,
            "fresh_vehicle_count": len(snapshot.vehicles) if snapshot else 0,
            "stale_vehicle_count": snapshot.expired_count if snapshot else 0,
            "line_assignment_available": any(v.line for v in snapshot.vehicles) if snapshot else False,
            "last_error": self._last_error,
        }

    @staticmethod
    def _parse_time(value: object, now: datetime | None = None) -> datetime | None:
        """İstanbul saatini UTC'ye çevirir; tarihsiz saatler için şu ana en yakın günü seçer."""
        if not value:
            return None
        text = str(value)
        try:
            if len(text) > 8:
                return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ISTANBUL).astimezone(UTC)
            clock = datetime.strptime(text, "%H:%M:%S").time()
        except ValueError:
            return None
        now = now or datetime.now(UTC)
        today = datetime.combine(now.astimezone(ISTANBUL).date(), clock, tzinfo=ISTANBUL)
        candidates = (today + timedelta(days=offset) for offset in (-1, 0, 1))
        return min(candidates, key=lambda candidate: abs(candidate - now)).astimezone(UTC)
