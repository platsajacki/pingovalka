import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from models import ServiceState, ServiceStatus

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS service_states (
    url TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    down_since TEXT,
    last_error TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    started_at TEXT NOT NULL,
    resolved_at TEXT,
    duration_seconds REAL,
    error TEXT
);
"""


@dataclass
class StateStorage:
    db_path: Path

    def init(self) -> None:
        with self._connection() as conn:
            conn.executescript(SCHEMA_SQL)

    def get_state(self, url: str) -> ServiceState | None:
        with self._connection() as conn:
            row = conn.execute(
                'SELECT url, status, down_since, last_error FROM service_states WHERE url = ?',
                (url,),
            ).fetchone()
        if row is None:
            return None
        down_since = datetime.fromisoformat(row[2]) if row[2] is not None else None
        return ServiceState(url=row[0], status=ServiceStatus(row[1]), down_since=down_since, last_error=row[3])

    def mark_down(self, url: str, error: str, now: datetime) -> bool:
        current = self.get_state(url)
        now_iso = self._to_utc_iso(now)
        if current is not None and current.status == ServiceStatus.DOWN:
            self._update_down_error(url, error, now_iso)
            return False
        self._insert_down_state(url, error, now_iso)
        return True

    def mark_up(self, url: str, now: datetime) -> timedelta | None:
        current = self.get_state(url)
        now_utc = self._to_utc(now)
        now_iso = now_utc.isoformat()
        self._upsert_up_state(url, now_iso)
        if current is None or current.status != ServiceStatus.DOWN or current.down_since is None:
            return None
        downtime = max(now_utc - self._to_utc(current.down_since), timedelta(0))
        self._close_incident(url, now_iso, downtime.total_seconds())
        return downtime

    @contextmanager
    def _connection(self) -> Generator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _insert_down_state(self, url: str, error: str, now_iso: str) -> None:
        with self._connection() as conn:
            conn.execute(
                'INSERT INTO service_states (url, status, down_since, last_error, updated_at) '
                'VALUES (?, ?, ?, ?, ?) '
                'ON CONFLICT(url) DO UPDATE SET '
                'status = excluded.status, down_since = excluded.down_since, '
                'last_error = excluded.last_error, updated_at = excluded.updated_at',
                (url, ServiceStatus.DOWN.value, now_iso, error, now_iso),
            )
            conn.execute(
                'INSERT INTO incidents (url, started_at, error) VALUES (?, ?, ?)',
                (url, now_iso, error),
            )

    def _update_down_error(self, url: str, error: str, now_iso: str) -> None:
        with self._connection() as conn:
            conn.execute(
                'UPDATE service_states SET last_error = ?, updated_at = ? WHERE url = ?',
                (error, now_iso, url),
            )

    def _upsert_up_state(self, url: str, now_iso: str) -> None:
        with self._connection() as conn:
            conn.execute(
                'INSERT INTO service_states (url, status, down_since, last_error, updated_at) '
                'VALUES (?, ?, NULL, NULL, ?) '
                'ON CONFLICT(url) DO UPDATE SET '
                'status = excluded.status, down_since = NULL, last_error = NULL, updated_at = excluded.updated_at',
                (url, ServiceStatus.UP.value, now_iso),
            )

    def _close_incident(self, url: str, now_iso: str, duration_seconds: float) -> None:
        with self._connection() as conn:
            conn.execute(
                'UPDATE incidents SET resolved_at = ?, duration_seconds = ? '
                'WHERE id = (SELECT id FROM incidents WHERE url = ? AND resolved_at IS NULL ORDER BY id DESC LIMIT 1)',
                (now_iso, duration_seconds, url),
            )

    def _to_utc(self, dt: datetime) -> datetime:
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)

    def _to_utc_iso(self, dt: datetime) -> str:
        return self._to_utc(dt).isoformat()
