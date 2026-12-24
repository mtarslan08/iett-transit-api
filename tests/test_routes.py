import asyncio

import httpx
import pytest

from iett_tracker import route_catalog, site
from iett_tracker.app import _distance_to_route_km


@pytest.mark.parametrize("name, start, end", [
    ("KARTAL METRO-TOPSELVİ/GÜLSUYU METRO", "KARTAL METRO", "TOPSELVİ/GÜLSUYU METRO"),
    ("AVCILAR - SÖĞÜTLÜÇEŞME", "AVCILAR", "SÖĞÜTLÜÇEŞME"),
])
def test_stops_load_for_both_name_formats(monkeypatch, name, start, end):
    sent = {}

    async def search(query):
        return [{"Code": "KM34", "Name": name}]

    def handler(request):
        sent.update(request.url.params)
        return httpx.Response(200, text='<div class="line-pass-body"><a href="/StationDetail?dkod=403061&stationname=YAVUZ%20SEL%C4%B0M-Kartal">1</a></div>')

    client = httpx.AsyncClient
    monkeypatch.setattr(route_catalog, "search_items", search)
    monkeypatch.setattr(route_catalog.httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handler)))
    routes = asyncio.run(route_catalog.RouteCatalog().fetch("km34"))
    assert (sent["hatstart"], sent["hatend"]) == (start, end)
    assert (routes[0].stops[0].stop_id, routes[0].stops[0].name) == ("403061", "YAVUZ SELİM")


def test_route_map_has_both_directions(monkeypatch):
    async def get_json(path, params):
        return [{"line": "LINESTRING (29.1 40.9, 29.2 41)", "stationPlaces": [{"stationName": params["q"]}]}]

    monkeypatch.setattr(site, "_get_json", get_json)
    rows = asyncio.run(site.route_pins("test1"))
    assert [row["direction"] for row in rows] == ["G", "D"]
    assert rows[1]["stationPlaces"][0]["stationName"] == "TEST1_D_D0"
    assert rows[0]["path"] == [[40.9, 29.1], [41.0, 29.2]]
    assert _distance_to_route_km(29.15, 40.95, rows[0]["path"]) < 0.01
    assert _distance_to_route_km(29.5, 40.95, rows[0]["path"]) > 10
