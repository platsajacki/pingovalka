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
    alert_sent INTEGER NOT NULL DEFAULT 0,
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
            self._migrate_alert_sent(conn)

    def get_state(self, url: str) -> ServiceState | None:
        with self._connection() as conn:
            return self._fetch_state(conn, url)

    def mark_down(self, url: str, error: str, now: datetime) -> bool:
        now_iso = self._to_utc(now).isoformat()
        with self._connection() as conn:
            current = self._fetch_state(conn, url)
            if current is not None and current.status == ServiceStatus.DOWN:
                self._update_down_error(conn, url, error, now_iso)
                return not current.alert_sent
            self._insert_down_state(conn, url, error, now_iso)
            return True

    def mark_alert_sent(self, url: str) -> None:
        with self._connection() as conn:
            conn.execute('UPDATE service_states SET alert_sent = 1 WHERE url = ?', (url,))

    def mark_up(self, url: str, now: datetime) -> timedelta | None:
        now_utc = self._to_utc(now)
        now_iso = now_utc.isoformat()
        with self._connection() as conn:
            current = self._fetch_state(conn, url)
            self._upsert_up_state(conn, url, now_iso)
            if current is None or current.status != ServiceStatus.DOWN or current.down_since is None:
                return None
            downtime = self.calculate_downtime(current.down_since, now_utc)
            self._close_incident(conn, url, now_iso, downtime.total_seconds())
            return downtime

    def calculate_downtime(self, down_since: datetime, now: datetime) -> timedelta:
        return max(self._to_utc(now) - self._to_utc(down_since), timedelta(0))

    @contextmanager
    def _connection(self) -> Generator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _migrate_alert_sent(self, conn: sqlite3.Connection) -> None:
        columns = {row[1] for row in conn.execute('PRAGMA table_info(service_states)').fetchall()}
        if 'alert_sent' not in columns:
            conn.execute('ALTER TABLE service_states ADD COLUMN alert_sent INTEGER NOT NULL DEFAULT 1')

    def _fetch_state(self, conn: sqlite3.Connection, url: str) -> ServiceState | None:
        row = conn.execute(
            'SELECT url, status, down_since, last_error, alert_sent FROM service_states WHERE url = ?',
            (url,),
        ).fetchone()
        if row is None:
            return None
        down_since = datetime.fromisoformat(row[2]) if row[2] is not None else None
        return ServiceState(
            url=row[0],
            status=ServiceStatus(row[1]),
            down_since=down_since,
            last_error=row[3],
            alert_sent=bool(row[4]),
        )

    def _insert_down_state(self, conn: sqlite3.Connection, url: str, error: str, now_iso: str) -> None:
        conn.execute(
            'INSERT INTO service_states (url, status, down_since, last_error, alert_sent, updated_at) '
            'VALUES (?, ?, ?, ?, 0, ?) '
            'ON CONFLICT(url) DO UPDATE SET '
            'status = excluded.status, down_since = excluded.down_since, '
            'last_error = excluded.last_error, alert_sent = 0, updated_at = excluded.updated_at',
            (url, ServiceStatus.DOWN.value, now_iso, error, now_iso),
        )
        conn.execute(
            'INSERT INTO incidents (url, started_at, error) VALUES (?, ?, ?)',
            (url, now_iso, error),
        )

    def _update_down_error(self, conn: sqlite3.Connection, url: str, error: str, now_iso: str) -> None:
        conn.execute(
            'UPDATE service_states SET last_error = ?, updated_at = ? WHERE url = ?',
            (error, now_iso, url),
        )

    def _upsert_up_state(self, conn: sqlite3.Connection, url: str, now_iso: str) -> None:
        conn.execute(
            'INSERT INTO service_states (url, status, down_since, last_error, alert_sent, updated_at) '
            'VALUES (?, ?, NULL, NULL, 0, ?) '
            'ON CONFLICT(url) DO UPDATE SET '
            'status = excluded.status, down_since = NULL, last_error = NULL, '
            'alert_sent = 0, updated_at = excluded.updated_at',
            (url, ServiceStatus.UP.value, now_iso),
        )

    def _close_incident(self, conn: sqlite3.Connection, url: str, now_iso: str, duration_seconds: float) -> None:
        conn.execute(
            'UPDATE incidents SET resolved_at = ?, duration_seconds = ? '
            'WHERE id = (SELECT id FROM incidents WHERE url = ? AND resolved_at IS NULL ORDER BY id DESC LIMIT 1)',
            (now_iso, duration_seconds, url),
        )

    def _to_utc(self, dt: datetime) -> datetime:
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
