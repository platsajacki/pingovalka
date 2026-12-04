import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from models import ServiceStatus
from storage import StateStorage


class TestStateStorage:
    def test_returns_none_for_unknown_url(self, storage: StateStorage) -> None:
        assert storage.get_state('https://unknown.example') is None

    def test_mark_up_on_new_service_returns_none_and_saves_up(self, storage: StateStorage) -> None:
        now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        downtime = storage.mark_up('https://api.example', now)
        state = storage.get_state('https://api.example')
        assert downtime is None
        assert state is not None
        assert state.status == ServiceStatus.UP
        assert state.down_since is None
        assert state.last_error is None

    def test_mark_down_retries_alert_until_marked_sent_and_preserves_down_since(self, storage: StateStorage) -> None:
        t1 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        t2 = datetime(2026, 12, 4, 12, 1, tzinfo=UTC)
        t3 = datetime(2026, 12, 4, 12, 5, tzinfo=UTC)
        first = storage.mark_down('https://api.example', 'HTTP 502', t1)
        retry = storage.mark_down('https://api.example', 'HTTP 503', t2)
        storage.mark_alert_sent('https://api.example')
        suppressed = storage.mark_down('https://api.example', 'HTTP 504', t3)
        state = storage.get_state('https://api.example')
        assert first is True
        assert retry is True
        assert suppressed is False
        assert state is not None
        assert state.status == ServiceStatus.DOWN
        assert state.down_since == t1
        assert state.last_error == 'HTTP 504'
        assert state.alert_sent is True

    def test_mark_up_after_down_returns_downtime_and_closes_incident(
        self,
        storage: StateStorage,
        db_path: Path,
    ) -> None:
        t1 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        t2 = datetime(2026, 12, 4, 12, 7, 30, tzinfo=UTC)
        storage.mark_down('https://api.example', 'Timeout', t1)
        downtime = storage.mark_up('https://api.example', t2)
        state = storage.get_state('https://api.example')
        assert downtime == timedelta(minutes=7, seconds=30)
        assert state is not None
        assert state.status == ServiceStatus.UP
        assert state.down_since is None
        conn = sqlite3.connect(db_path)
        rows = conn.execute('SELECT started_at, resolved_at, duration_seconds, error FROM incidents').fetchall()
        conn.close()
        assert rows == [(t1.isoformat(), t2.isoformat(), 450.0, 'Timeout')]

    def test_persists_state_across_instances(self, db_path: Path) -> None:
        t1 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        t2 = datetime(2026, 12, 4, 12, 2, tzinfo=UTC)
        first_store = StateStorage(db_path=db_path)
        first_store.init()
        first_store.mark_down('https://api.example', 'HTTP 500', t1)
        second_store = StateStorage(db_path=db_path)
        second_store.init()
        downtime = second_store.mark_up('https://api.example', t2)
        assert downtime == timedelta(minutes=2)

    def test_migrates_legacy_table_without_alert_sent(self, db_path: Path) -> None:
        conn = sqlite3.connect(db_path)
        with conn:
            conn.execute(
                'CREATE TABLE service_states ('
                'url TEXT PRIMARY KEY, status TEXT NOT NULL, down_since TEXT, '
                'last_error TEXT, updated_at TEXT NOT NULL)',
            )
            conn.execute(
                "INSERT INTO service_states VALUES ('https://a.test', 'down', '2026-12-04T12:00:00+00:00', 'err', 'x')",
            )
        conn.close()
        store = StateStorage(db_path=db_path)
        store.init()
        state = store.get_state('https://a.test')
        assert state is not None
        assert state.alert_sent is True

    def test_clamps_negative_downtime_to_zero(self, storage: StateStorage) -> None:
        t1 = datetime(2026, 12, 4, 12, 5, tzinfo=UTC)
        t2 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        storage.mark_down('https://api.example', 'HTTP 500', t1)
        downtime = storage.mark_up('https://api.example', t2)
        assert downtime == timedelta(0)
