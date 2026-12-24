from datetime import UTC, datetime, timedelta

from iett_tracker.history import VehicleHistory
from iett_tracker.models import Vehicle


def test_same_snapshot_is_saved_once_and_old_rows_are_pruned(tmp_path):
    history = VehicleHistory(str(tmp_path / "db.sqlite3"), retention_hours=1)
    vehicle = Vehicle(id="A1", latitude=41, longitude=29)
    start = datetime(2026, 9, 1, tzinfo=UTC)
    history.save([vehicle], start)
    history.save([vehicle], start)
    assert len(history.recent("A1")) == 1
    history.save([vehicle], start + timedelta(hours=2))
    assert [row["fetched_at"] for row in history.recent("A1")] == [(start + timedelta(hours=2)).isoformat()]
