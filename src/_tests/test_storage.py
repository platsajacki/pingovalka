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

    def test_mark_down_transitions_once_and_preserves_down_since(self, storage: StateStorage) -> None:
        t1 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        t2 = datetime(2026, 12, 4, 12, 5, tzinfo=UTC)
        first = storage.mark_down('https://api.example', 'HTTP 502', t1)
        second = storage.mark_down('https://api.example', 'HTTP 503', t2)
        state = storage.get_state('https://api.example')
        assert first is True
        assert second is False
        assert state is not None
        assert state.status == ServiceStatus.DOWN
        assert state.down_since == t1
        assert state.last_error == 'HTTP 503'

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

    def test_clamps_negative_downtime_to_zero(self, storage: StateStorage) -> None:
        t1 = datetime(2026, 12, 4, 12, 5, tzinfo=UTC)
        t2 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        storage.mark_down('https://api.example', 'HTTP 500', t1)
        downtime = storage.mark_up('https://api.example', t2)
        assert downtime == timedelta(0)
