import pytest

from pathlib import Path

from storage import StateStorage


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / 'test.db'


@pytest.fixture
def storage(db_path: Path) -> StateStorage:
    store = StateStorage(db_path=db_path)
    store.init()
    return store
