import asyncio
import time
from collections import deque
from math import cos, radians
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .arrivals import IettArrivalProvider
from .cache import UpstreamError
from .catalog import StopCatalog
from .config import settings
from .eta import Stop, nearest_vehicle_etas
from .history import VehicleHistory
from .provider import IettProvider
from .route_catalog import RouteCatalog
from .site import route_pins, search_items

# Kaynak ağacından çalışırken cwd'den bağımsızdır; kurulu pakette cwd/static kullanılır.
_source_static = Path(__file__).resolve().parents[2] / "static"
STATIC_DIR = _source_static if _source_static.is_dir() else Path("static")

app = FastAPI(
    title="İETT Transit Data API",
    description="İETT canlı araç, hat, durak ve varış verilerini geliştiriciler için sade REST cevaplarına dönüştürür.",
    version="1.1.0",
    contact={"name": "iett-transit-api", "url": "https://github.com/mtarslan08/iett-transit-api"},
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
provider = IettProvider()
stop_catalog = StopCatalog()
route_catalog = RouteCatalog()
arrival_provider = IettArrivalProvider()
vehicle_history = VehicleHistory(retention_hours=settings.history_retention_hours)
_request_log: dict[str, deque[float]] = {}
_background_tasks: set[asyncio.Task] = set()
RATE_LIMIT_WINDOW = 60
RATE_LIMIT_REQUESTS = 120
# Durağa en yakın araç, ancak varışı bu kadar yakınsa o sefer sayılır.
MATCH_MAX_ETA_MINUTES = 3
# Varışlar, plaka eşleştirmesi için araç kaynağını en fazla bu kadar bekler.
MATCH_WAIT_SECONDS = 3


def api_response(data, *, source: str = "iett", fetched_at=None, stale: bool = False) -> dict:
    return {"data": data, "meta": {"source": source, "fetched_at": fetched_at, "stale": stale}}


@app.middleware("http")
async def public_api_rate_limit(request: Request, call_next):
    if request.url.path.startswith("/api/v1/"):
        client = request.client.host if request.client else "unknown"
        now = time.monotonic()
        bucket = _request_log.setdefault(client, deque())
        while bucket and now - bucket[0] >= RATE_LIMIT_WINDOW:
            bucket.popleft()
        if len(bucket) >= RATE_LIMIT_REQUESTS:
            return JSONResponse({"error": {"code": "rate_limited", "message": "Dakikalık istek limiti aşıldı."}}, status_code=429, headers={"Retry-After": str(max(1, int(RATE_LIMIT_WINDOW - (now - bucket[0])) + 1))})
        bucket.append(now)
        if len(_request_log) > 1000:
            for address in [address for address, values in _request_log.items() if now - values[-1] >= RATE_LIMIT_WINDOW]:
                del _request_log[address]
    return await call_next(request)


# Rate limit katmanından sonra eklenir ki 429 yanıtları da CORS başlığı taşısın.
app.add_middleware(CORSMiddleware, allow_origins=[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()] or ["*"], allow_methods=["GET", "POST"], allow_headers=["*"])


@app.exception_handler(UpstreamError)
async def upstream_error(request: Request, error: UpstreamError):
    return JSONResponse({"error": {"code": "upstream_unavailable", "message": str(error)}}, status_code=503, headers={"Retry-After": "30"})


def _distance_to_route_km(lon: float, lat: float, points: list[list[float]]) -> float:
    if len(points) < 2:
        return 999
    scale_x = 111.32 * cos(radians(lat))
    scale_y = 111.32
    best = 999.0
    for (y1, x1), (y2, x2) in zip(points, points[1:]):
        ax, ay = (lon - x1) * scale_x, (lat - y1) * scale_y
        bx, by = (x2 - x1) * scale_x, (y2 - y1) * scale_y
        length_sq = bx * bx + by * by
        t = max(0.0, min(1.0, (ax * bx + ay * by) / length_sq)) if length_sq else 0
        dx, dy = ax - t * bx, ay - t * by
        best = min(best, (dx * dx + dy * dy) ** 0.5)
    return best


@app.get("/")
async def home():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "provider": provider.status().get("source", "not-fetched")}


@app.get("/health/detailed")
async def detailed_health() -> dict:
    return {"status": "ok", "live": provider.status(), "arrivals": arrival_provider.status()}


@app.get("/api/live/vehicles")
async def live_vehicles():
    snapshot = await provider.fetch()
    if snapshot.vehicles:
        await asyncio.to_thread(vehicle_history.save, snapshot.vehicles, snapshot.fetched_at)
    return {
        "available": snapshot.source not in {"unavailable", "not-configured"},
        "fetched_at": snapshot.fetched_at,
        "source": snapshot.source,
        "stale": snapshot.stale,
        "vehicles": snapshot.vehicles,
    }


@app.get("/api/live/status")
async def live_status():
    """Canlı kaynağın tazelik ve hat eşleştirme kabiliyetini açıkça döndürür."""
    snapshot = await provider.fetch()
    return {
        "available": bool(snapshot.vehicles),
        "matching_note": "İETT tüm-filo SOAP kaydında hat kodu yok; GPS yakınlığı doğrulanmış hat eşleşmesi değildir.",
        **provider.status(),
    }


@app.get("/api/live/vehicles/{vehicle_id}/history")
async def vehicle_history_endpoint(vehicle_id: str, limit: int = 20):
    return {"vehicle_id": vehicle_id, "observations": vehicle_history.recent(vehicle_id, min(max(limit, 1), 100))}


@app.get("/api/stops")
async def stops():
    items = await stop_catalog.fetch()
    return {"count": len(items), "stops": items}


@app.get("/api/routes/{line_code}")
async def route(line_code: str):
    routes = await route_catalog.fetch(line_code)
    return {
        "available": bool(routes),
        "line": line_code.upper(),
        "directions": routes,
        "count": len(routes),
    }


@app.get("/api/route-search")
async def route_search(q: str = ""):
    """Hat kutusu için resmi İETT katalog önerileri."""
    query = q.strip()
    if len(query) < 2:
        return {"items": []}
    items = await search_items(query)
    return {"items": [{"code": item.get("Code"), "name": item.get("Name")} for item in items]}


@app.get("/api/routes/{line_code}/map")
async def route_map(line_code: str):
    return {"line": line_code.upper(), "routes": await route_pins(line_code)}


@app.get("/api/live/vehicles/near-route")
async def vehicles_near_route(line_code: str):
    """Hat bilgisi yokken yalnızca güzergâha yakın canlı araçları döndürür."""
    exact_snapshot = await provider.fetch_line(line_code)
    if exact_snapshot is not None:
        return {
            "available": bool(exact_snapshot.vehicles),
            "source_available": True,
            "line": line_code.upper(),
            "vehicles": exact_snapshot.vehicles,
            "fetched_at": exact_snapshot.fetched_at,
            "stale": exact_snapshot.stale,
            "matching_method": "iett-official-line-soap",
            "line_verified": True,
            "note": "Resmi İETT GetHatOtoKonum_json akışından alındı.",
        }
    route_rows = await route_pins(line_code)
    places = [p for r in route_rows for p in r.get("stationPlaces") or []]
    if not places:
        return {"available": False, "source_available": False, "vehicles": []}
    snapshot = await provider.fetch()
    nearby = [v for v in snapshot.vehicles if any(_distance_to_route_km(v.longitude, v.latitude, row["path"]) <= 0.1 for row in route_rows)]
    return {
        "available": bool(nearby),
        "source_available": snapshot.source not in {"unavailable", "not-configured"},
        "line": line_code.upper(),
        "vehicles": nearby,
        "fetched_at": snapshot.fetched_at,
        "stale": snapshot.stale,
        "matching_method": "route-proximity",
        "line_verified": False,
        "radius_meters": 100,
        "note": "Araçlar seçili hattın güzergâhına yakın; canlı kayıtta hat kodu bulunmadığı için kesin hat eşleşmesi değildir.",
    }


@app.get("/api/live/arrivals")
async def arrivals(stop_code: str, line_code: str):
    # Süre dolarsa görev iptal edilmez; sonucu cache'e yazılır ve sonraki isteğe yetişir.
    vehicle_task = asyncio.create_task(provider.fetch_line(line_code))
    _background_tasks.add(vehicle_task)
    vehicle_task.add_done_callback(_background_tasks.discard)
    result = await arrival_provider.fetch(stop_code, line_code)
    done, _ = await asyncio.wait({vehicle_task}, timeout=MATCH_WAIT_SECONDS)
    exact = vehicle_task.result() if done else None
    # WMyBus ETA kaydında çoğu zaman plaka yok. Plaka yalnızca eşleşme tekse
    # eklenir: durağa en yakın tek araç ve gelmek üzere olan tek sefer.
    candidates = []
    if exact:
        candidates = [v for v in exact.vehicles if v.nearest_stop_id == stop_code.strip() and (v.plate or v.door_number)]
    enriched = [{**item.model_dump(), "match_confidence": "unmatched"} for item in result["arrivals"]]
    imminent = [item for item in enriched if item["eta_minutes"] <= MATCH_MAX_ETA_MINUTES]
    if len(candidates) == 1 and len(imminent) == 1:
        vehicle = candidates[0]
        imminent[0].update({"plate": vehicle.plate, "door_number": vehicle.door_number, "direction": vehicle.direction, "match_confidence": "exact-stop"})
    return {**result, "arrivals": enriched, "vehicle_match_count": len(candidates)}


# Public, versioned developer API. Eski /api endpointleri geriye dönük uyumluluk
# için korunur; yeni entegrasyonlar /api/v1 kullanmalıdır.
@app.get("/api/v1/vehicles", tags=["vehicles"])
async def v1_vehicles():
    result = await live_vehicles()
    return api_response(result["vehicles"], source=result["source"], fetched_at=result["fetched_at"], stale=result["stale"] or not result["available"])


@app.get("/api/v1/vehicles/{line_code}", tags=["vehicles"])
async def v1_line_vehicles(line_code: str):
    result = await vehicles_near_route(line_code)
    return api_response(result["vehicles"], source=result.get("matching_method", "iett"), fetched_at=result.get("fetched_at"), stale=result.get("stale", False) or not result.get("available", False)) | {"line": line_code.upper(), "line_verified": result.get("line_verified", False)}


@app.get("/api/v1/lines/{line_code}", tags=["lines"])
async def v1_line(line_code: str):
    result = await route(line_code)
    return api_response(result["directions"], source="iett-route-catalog") | {"line": result["line"], "count": result["count"]}


@app.get("/api/v1/stops", tags=["stops"])
async def v1_stops():
    result = await stops()
    return api_response(result["stops"], source="iett-stop-catalog") | {"count": result["count"]}


@app.get("/api/v1/stops/nearby", tags=["stops"])
async def v1_nearby_stops(
    latitude: float = Query(ge=-90, le=90),
    longitude: float = Query(ge=-180, le=180),
    radius_m: int = Query(500, ge=1, le=5000),
    limit: int = Query(10, ge=1, le=100),
):
    """Verilen konuma en yakın duraklar; uzaklık kuş uçuşudur."""
    found = await stop_catalog.nearby(latitude, longitude, radius_m, limit)
    data = [{**stop.model_dump(), "distance_m": meters} for stop, meters in found]
    return api_response(data, source="iett-stop-catalog") | {"count": len(data)}


@app.get("/api/v1/stops/{stop_code}", tags=["stops"])
async def v1_stop(stop_code: str):
    items = await stop_catalog.fetch()
    stop_item = next((item for item in items if item.id == stop_code), None)
    if stop_item is None:
        raise HTTPException(status_code=404, detail={"code": "stop_not_found", "message": "Durak bulunamadı."})
    return api_response(stop_item, source="iett-stop-catalog")


@app.get("/api/v1/stops/{stop_code}/arrivals", tags=["arrivals"])
async def v1_stop_arrivals(stop_code: str, line_code: str):
    result = await arrivals(stop_code, line_code)
    return api_response(result["arrivals"], source=result.get("source", "iett"), fetched_at=result.get("fetched_at"), stale=result.get("stale", False) or not result.get("available", False)) | {"stop_code": stop_code, "line": line_code.upper(), "vehicle_match_count": result.get("vehicle_match_count", 0)}


@app.post("/api/eta")
async def eta(stop: Stop, line: str | None = None):
    snapshot = await provider.fetch()
    return {
        "experimental": True,
        "note": "Bu endpoint kuş uçuşu mesafe ve ortalama hız kullanan deneysel tahmindir.",
        "fetched_at": snapshot.fetched_at,
        "stop": stop,
        "etas": nearest_vehicle_etas(snapshot.vehicles, stop, line),
    }
