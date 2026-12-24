import asyncio
import json

import httpx
import pytest

from iett_tracker.cache import UpstreamError
from iett_tracker.catalog import StopCatalog


def respond(monkeypatch, status, rows):
    def post(url, content, **kwargs):
        text = f"<r><GetDurak_jsonResult>{json.dumps(rows)}</GetDurak_jsonResult></r>"
        return httpx.Response(status, text=text, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)


def test_official_stop_rows_are_parsed(monkeypatch):
    respond(monkeypatch, 200, [
        {"SDURAKKODU": 113333, "SDURAKADI": "FABRİKALAR", "KOORDINAT": "POINT (29.011637 41.080794)"},
        {"SDURAKKODU": 1, "SDURAKADI": "KONUMSUZ", "KOORDINAT": None},
        {"SDURAKKODU": 2, "SDURAKADI": "BOZUK", "KOORDINAT": "POINT (29.0 410.0)"},
    ])
    stop, = asyncio.run(StopCatalog().fetch())
    assert (stop.id, stop.name, stop.latitude, stop.longitude) == ("113333", "FABRİKALAR", 41.080794, 29.011637)


@pytest.mark.parametrize("status, rows", [(500, []), (200, [{"BASKA": 1}])])
def test_failed_or_unknown_response_is_an_upstream_error(monkeypatch, status, rows):
    respond(monkeypatch, status, rows)
    with pytest.raises(UpstreamError):
        asyncio.run(StopCatalog().fetch())
