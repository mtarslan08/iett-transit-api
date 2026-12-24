import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from .models import Vehicle


class VehicleHistory:
    """Canlı araç gözlemlerini hat atamasından bağımsız saklar."""

    def __init__(self, path: str = "data/vehicles.sqlite3", retention_hours: int = 24) -> None:
        self.retention = timedelta(hours=retention_hours)
        self._last_saved: datetime | None = None
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS vehicle_observations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    vehicle_id TEXT NOT NULL,
                    plate TEXT,
                    door_number TEXT,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    speed_kmh REAL,
                    recorded_at TEXT,
                    fetched_at TEXT NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS ix_vehicle_time ON vehicle_observations(vehicle_id, fetched_at)")
            db.execute("CREATE INDEX IF NOT EXISTS ix_fetched_at ON vehicle_observations(fetched_at)")

    def save(self, vehicles: list[Vehicle], fetched_at: datetime) -> None:
        """Her snapshot'ı bir kez kaydeder ve saklama süresi dolan gözlemleri siler."""
        if self._last_saved is not None and fetched_at <= self._last_saved:
            return
        self._last_saved = fetched_at
        rows = [(v.id, v.plate, v.door_number, v.latitude, v.longitude, v.speed_kmh,
                 v.recorded_at.isoformat() if v.recorded_at else None, fetched_at.isoformat()) for v in vehicles]
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany("""
                INSERT INTO vehicle_observations
                (vehicle_id, plate, door_number, latitude, longitude, speed_kmh, recorded_at, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, rows)
            db.execute("DELETE FROM vehicle_observations WHERE fetched_at < ?", ((fetched_at - self.retention).isoformat(),))

    def recent(self, vehicle_id: str, limit: int = 20) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""
                SELECT vehicle_id, plate, door_number, latitude, longitude, speed_kmh, recorded_at, fetched_at
                FROM vehicle_observations WHERE vehicle_id = ?
                ORDER BY id DESC LIMIT ?
            """, (vehicle_id, limit)).fetchall()
        return [dict(row) for row in rows]
