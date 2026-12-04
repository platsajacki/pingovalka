import pytest

from pathlib import Path

ENV_KEYS = (
    'TELEGRAM_BOT_TOKEN',
    'TELEGRAM_CHAT_ID',
    'TELEGRAM_PROXY',
    'CHECK_INTERVAL_SECONDS',
    'REQUEST_TIMEOUT_SECONDS',
    'REQUEST_RETRIES',
    'DB_PATH',
    'SERVICES_CONFIG_PATH',
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def services_toml_path(tmp_path: Path) -> Path:
    path = tmp_path / 'services.toml'
    path.write_text(
        '[[services]]\n'
        'name = "API"\n'
        'url = "https://api.example.com/health"\n'
        '\n'
        '[[services]]\n'
        'name = "Web"\n'
        'url = "https://example.com"\n'
        'timeout = 3.5\n',
        encoding='utf-8',
    )
    return path


@pytest.fixture
def env_file_path(tmp_path: Path, services_toml_path: Path) -> Path:
    path = tmp_path / '.env'
    path.write_text(
        '# comment\n'
        'TELEGRAM_BOT_TOKEN="bot-token"\n'
        'TELEGRAM_CHAT_ID=123456\n'
        'CHECK_INTERVAL_SECONDS=30\n'
        'REQUEST_TIMEOUT_SECONDS=8\n'
        'REQUEST_RETRIES=3\n'
        'DB_PATH=state.db\n'
        f'SERVICES_CONFIG_PATH={services_toml_path}\n',
        encoding='utf-8',
    )
    return path
