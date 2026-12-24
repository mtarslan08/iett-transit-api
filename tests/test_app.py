from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from iett_tracker import app as module
from iett_tracker.arrivals import Arrival
from iett_tracker.cache import UpstreamError
from iett_tracker.eta import Stop
from iett_tracker.models import LiveSnapshot, Vehicle

NOW = datetime(2026, 9, 1, tzinfo=UTC)


@pytest.fixture
def client():
    module._request_log.clear()
    return TestClient(module.app)


def fake(value):
    async def call(*args, **kwargs):
        if isinstance(value, Exception):
            raise value
        return value
    return call


def bus(door):
    return Vehicle(id=door, door_number=door, plate=f"34 {door}", latitude=41, longitude=29, nearest_stop_id="100")


def mock_arrivals(monkeypatch, etas, vehicles):
    items = [Arrival(line="KM34", eta_minutes=eta, raw_text="") for eta in etas]
    monkeypatch.setattr(module.arrival_provider, "fetch", fake({"available": True, "stale": False, "fetched_at": NOW, "source": "t", "arrivals": items}))
    monkeypatch.setattr(module.provider, "fetch_line", fake(LiveSnapshot(fetched_at=NOW, source="t", vehicles=vehicles)))


@pytest.mark.parametrize("etas, vehicles, plates", [
    ([2, 15], [bus("A")], ["34 A", None]),
    ([12, 25], [bus("A")], [None, None]),
    ([1, 3], [bus("A")], [None, None]),
    ([2, 15], [bus("A"), bus("B")], [None, None]),
])
def test_plate_is_attached_only_to_unambiguous_match(client, monkeypatch, etas, vehicles, plates):
    mock_arrivals(monkeypatch, etas, vehicles)
    data = client.get("/api/v1/stops/100/arrivals?line_code=KM34").json()["data"]
    assert [item["plate"] for item in data] == plates


def test_nearby_stops_are_sorted_and_not_shadowed_by_stop_code(client, monkeypatch):
    stops = [
        Stop(id="far", name="Uzak", latitude=41.1, longitude=29),
        Stop(id="b", name="B", latitude=41.002, longitude=29),
        Stop(id="a", name="A", latitude=41.001, longitude=29),
    ]
    monkeypatch.setattr(module.stop_catalog, "fetch", fake(stops))
    body = client.get("/api/v1/stops/nearby?latitude=41&longitude=29").json()
    assert [item["id"] for item in body["data"]] == ["a", "b"]
    assert body["data"][0]["distance_m"] == 111
    assert client.get("/api/v1/stops/nearby?latitude=91&longitude=29").status_code == 422


def test_upstream_failure_returns_503(client, monkeypatch):
    monkeypatch.setattr(module.stop_catalog, "fetch", fake(UpstreamError("kapalı")))
    response = client.get("/api/v1/stops")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_unavailable"


def test_cached_fallback_is_marked_stale(client, monkeypatch):
    snapshot = LiveSnapshot(fetched_at=NOW, source="t", vehicles=[bus("A")], stale=True)
    monkeypatch.setattr(module.provider, "fetch_line", fake(snapshot))
    assert client.get("/api/v1/vehicles/KM34").json()["meta"]["stale"] is True


def test_rate_limit_has_cors_headers_and_forgets_idle_clients(client, monkeypatch):
    monkeypatch.setattr(module.stop_catalog, "fetch", fake([]))
    monkeypatch.setattr(module, "RATE_LIMIT_REQUESTS", 1)
    headers = {"Origin": "https://example.com"}
    assert client.get("/api/v1/stops", headers=headers).status_code == 200
    limited = client.get("/api/v1/stops", headers=headers)
    assert limited.status_code == 429
    assert limited.headers["access-control-allow-origin"] == "*"

    module._request_log.clear()
    module._request_log.update({f"old{i}": module.deque([module.time.monotonic() - 120]) for i in range(1001)})
    client.get("/api/v1/stops")
    assert len(module._request_log) == 1


def test_home_page_is_served(client):
    assert client.get("/").status_code == 200


def test_slow_vehicle_source_does_not_block_arrivals(client, monkeypatch):
    mock_arrivals(monkeypatch, [2], [])

    async def slow(line_code):
        await module.asyncio.sleep(5)

    monkeypatch.setattr(module.provider, "fetch_line", slow)
    monkeypatch.setattr(module, "MATCH_WAIT_SECONDS", 0.01)
    started = module.time.monotonic()
    data = client.get("/api/v1/stops/100/arrivals?line_code=KM34").json()["data"]
    assert data[0]["eta_minutes"] == 2
    assert module.time.monotonic() - started < 2
