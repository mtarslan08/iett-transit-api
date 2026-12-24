import asyncio
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta

import httpx

from iett_tracker.provider import ISTANBUL, IettProvider


def test_door_key_normalizes_separators():
    assert IettProvider._door_key(" O-3275 ") == "O3275"
    assert IettProvider._door_key("o3275") == "O3275"


def test_snapshot_normalizes_official_line_fields():
    snapshot = IettProvider()._snapshot([
        {
            "kapino": "O3275",
            "boylam": "29.1669975",
            "enlem": "40.9200226666667",
            "hatkodu": "KM34",
            "guzergahkodu": "KM34_D_D0",
            "yon": "KARTAL METRO",
            "son_konum_zamani": (datetime.now(UTC) + timedelta(seconds=30)).astimezone(ISTANBUL).strftime("%Y-%m-%d %H:%M:%S"),
            "yakinDurakKodu": "227352",
        }
    ], "official")
    vehicle = snapshot.vehicles[0]
    assert vehicle.line == "KM34"
    assert vehicle.door_number == "O3275"
    assert vehicle.route_code == "KM34_D_D0"
    assert vehicle.nearest_stop_id == "227352"
    assert vehicle.recorded_at is not None
    assert vehicle.recorded_at.tzinfo == UTC


def test_clock_only_time_picks_nearest_day_around_midnight():
    now = datetime(2026, 9, 1, 21, 0, 10, tzinfo=UTC)  # İstanbul 00:00:10
    assert IettProvider._parse_time("23:59:50", now) == now - timedelta(seconds=20)
    assert IettProvider._parse_time("00:00:20", now) == now + timedelta(seconds=10)


def test_full_timestamp_keeps_its_own_date():
    assert IettProvider._parse_time("2026-08-30 12:00:00") == datetime(2026, 8, 30, 9, tzinfo=UTC)


def test_old_and_malformed_rows_are_skipped():
    old = (datetime.now(ISTANBUL) - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    snapshot = IettProvider()._snapshot([
        {"kapino": "A1", "boylam": "29.1", "enlem": "40.9", "son_konum_zamani": old},
        {"kapino": "A2", "boylam": "", "enlem": "40.9"},
        {"kapino": "A3", "boylam": "29.1", "enlem": "400"},
        {"kapino": "A4", "boylam": "29.1", "enlem": "40.9"},
    ], "official")
    assert [v.id for v in snapshot.vehicles] == ["A4"]
    assert (snapshot.raw_count, snapshot.expired_count) == (4, 1)


def test_line_code_is_escaped_in_soap_request(monkeypatch):
    sent = {}

    def fake_post(url, content, **kwargs):
        sent["body"] = content.decode()
        body = "<r><GetHatOtoKonum_jsonResult>[]</GetHatOtoKonum_jsonResult></r>"
        return httpx.Response(200, text=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    assert IettProvider()._fetch_line_soap_rows("X</ns1:HatKodu><EVIL/>") == []
    assert "<EVIL/>" not in sent["body"]


def test_html_error_page_becomes_unavailable_snapshot(monkeypatch):
    provider = IettProvider()

    def broken():
        return ET.fromstring("<html><br></html>")

    async def no_sleep(_):
        return None

    monkeypatch.setattr(provider, "_fetch_soap_rows", broken)
    monkeypatch.setattr("iett_tracker.provider.asyncio.sleep", no_sleep)
    snapshot = asyncio.run(provider.fetch())
    assert snapshot.source == "unavailable" and snapshot.stale
    assert provider.status()["last_error"]
