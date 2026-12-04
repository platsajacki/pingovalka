import pytest

from pathlib import Path

from config import ConfigError, ConfigLoader
from models import ServiceConfig


class TestConfigLoader:
    def test_loads_from_env_file_and_services_toml(
        self,
        clean_env: None,
        env_file_path: Path,
        services_toml_path: Path,
    ) -> None:
        config = ConfigLoader(env_path=env_file_path).load()
        assert config.telegram_bot_token == 'bot-token'
        assert config.telegram_chat_id == '123456'
        assert config.telegram_proxy is None
        assert config.check_interval_seconds == 30
        assert config.request_timeout_seconds == 8.0
        assert config.request_retries == 3
        assert config.db_path == 'state.db'
        assert config.services_config_path == str(services_toml_path)
        assert config.services == (
            ServiceConfig(name='API', url='https://api.example.com/health', timeout=8.0),
            ServiceConfig(name='Web', url='https://example.com', timeout=3.5),
        )

    def test_os_environ_overrides_env_file(
        self,
        clean_env: None,
        env_file_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv('TELEGRAM_CHAT_ID', '999')
        monkeypatch.setenv('TELEGRAM_PROXY', 'socks5h://user:pass@proxy.test:1080')
        monkeypatch.setenv('CHECK_INTERVAL_SECONDS', '15')
        config = ConfigLoader(env_path=env_file_path).load()
        assert config.telegram_chat_id == '999'
        assert config.telegram_proxy == 'socks5h://user:pass@proxy.test:1080'
        assert config.check_interval_seconds == 15

    def test_uses_defaults_when_optional_vars_missing(
        self,
        clean_env: None,
        tmp_path: Path,
        services_toml_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv('TELEGRAM_BOT_TOKEN', 'tok')
        monkeypatch.setenv('TELEGRAM_CHAT_ID', '42')
        monkeypatch.setenv('SERVICES_CONFIG_PATH', str(services_toml_path))
        config = ConfigLoader(env_path=tmp_path / 'missing.env').load()
        assert config.check_interval_seconds == 60
        assert config.request_timeout_seconds == 10.0
        assert config.request_retries == 1
        assert config.db_path == 'pingovalka.db'

    def test_raises_when_required_env_missing(
        self,
        clean_env: None,
        tmp_path: Path,
        services_toml_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv('SERVICES_CONFIG_PATH', str(services_toml_path))
        with pytest.raises(ConfigError, match='TELEGRAM_BOT_TOKEN'):
            ConfigLoader(env_path=tmp_path / 'missing.env').load()

    @pytest.mark.parametrize(
        ('key', 'value'),
        [
            ('CHECK_INTERVAL_SECONDS', 'abc'),
            ('CHECK_INTERVAL_SECONDS', '0'),
            ('REQUEST_TIMEOUT_SECONDS', 'bad'),
            ('REQUEST_TIMEOUT_SECONDS', '-1'),
            ('REQUEST_RETRIES', '-1'),
            ('REQUEST_RETRIES', 'bad'),
        ],
    )
    def test_raises_on_invalid_numeric_env(
        self,
        clean_env: None,
        env_file_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        key: str,
        value: str,
    ) -> None:
        monkeypatch.setenv(key, value)
        with pytest.raises(ConfigError):
            ConfigLoader(env_path=env_file_path).load()

    def test_raises_when_services_file_missing(
        self,
        clean_env: None,
        env_file_path: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv('SERVICES_CONFIG_PATH', str(tmp_path / 'absent.toml'))
        with pytest.raises(ConfigError, match='Services config not found'):
            ConfigLoader(env_path=env_file_path).load()

    @pytest.mark.parametrize(
        'content',
        [
            '',
            'services = []\n',
            '[[services]]\nname = "OnlyName"\n',
            '[[services]]\nname = "BadTimeout"\nurl = "https://a.test"\ntimeout = 0\n',
            '[[services]]\nname = "BoolTimeout"\nurl = "https://a.test"\ntimeout = true\n',
            '[[services]]\nname = "A"\nurl = "https://dup.test"\n[[services]]\nname = "B"\nurl = "https://dup.test"\n',
        ],
    )
    def test_raises_on_invalid_services_toml(
        self,
        clean_env: None,
        env_file_path: Path,
        services_toml_path: Path,
        content: str,
    ) -> None:
        services_toml_path.write_text(content, encoding='utf-8')
        with pytest.raises(ConfigError):
            ConfigLoader(env_path=env_file_path).load()
