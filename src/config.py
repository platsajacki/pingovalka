import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from models import AppConfig, ServiceConfig

DEFAULT_CHECK_INTERVAL = 60
DEFAULT_REQUEST_TIMEOUT = 10.0
DEFAULT_REQUEST_RETRIES = 1
DEFAULT_DB_PATH = 'pingovalka.db'
DEFAULT_SERVICES_CONFIG_PATH = 'services.toml'


class ConfigError(ValueError):
    pass


@dataclass
class ConfigLoader:
    env_path: Path = Path('.env')

    def load(self) -> AppConfig:
        env = self._read_env()
        default_timeout = self._read_float(env, 'REQUEST_TIMEOUT_SECONDS', DEFAULT_REQUEST_TIMEOUT)
        services_path = Path(env.get('SERVICES_CONFIG_PATH', DEFAULT_SERVICES_CONFIG_PATH))
        services = self._load_services(services_path, default_timeout)
        return AppConfig(
            telegram_bot_token=self._require(env, 'TELEGRAM_BOT_TOKEN'),
            telegram_chat_id=self._require(env, 'TELEGRAM_CHAT_ID'),
            telegram_proxy=env.get('TELEGRAM_PROXY', '').strip() or None,
            check_interval_seconds=self._read_int(env, 'CHECK_INTERVAL_SECONDS', DEFAULT_CHECK_INTERVAL),
            request_timeout_seconds=default_timeout,
            request_retries=self._read_int(env, 'REQUEST_RETRIES', DEFAULT_REQUEST_RETRIES, min_value=0),
            db_path=env.get('DB_PATH', DEFAULT_DB_PATH),
            services_config_path=str(services_path),
            services=services,
        )

    def _read_env(self) -> dict[str, str]:
        return {**self._read_env_file(), **os.environ}

    def _read_env_file(self) -> dict[str, str]:
        if not self.env_path.is_file():
            return {}
        values: dict[str, str] = {}
        for line in self.env_path.read_text(encoding='utf-8').splitlines():
            pair = self._parse_env_line(line)
            if pair is not None:
                values[pair[0]] = pair[1]
        return values

    def _parse_env_line(self, raw_line: str) -> tuple[str, str] | None:
        line = raw_line.strip()
        if not line or line.startswith('#') or '=' not in line:
            return None
        key, value = line.split('=', 1)
        return key.strip(), value.strip().strip('"').strip("'")

    def _require(self, env: dict[str, str], key: str) -> str:
        value = env.get(key, '').strip()
        if not value:
            raise ConfigError(f'Missing required env variable: {key}')
        return value

    def _read_int(self, env: dict[str, str], key: str, default: int, min_value: int = 1) -> int:
        raw = env.get(key, '').strip()
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError as exc:
            raise ConfigError(f'Invalid integer for {key}: {raw}') from exc
        if value < min_value:
            raise ConfigError(f'{key} must be >= {min_value}')
        return value

    def _read_float(self, env: dict[str, str], key: str, default: float) -> float:
        raw = env.get(key, '').strip()
        if not raw:
            return default
        try:
            value = float(raw)
        except ValueError as exc:
            raise ConfigError(f'Invalid number for {key}: {raw}') from exc
        if value <= 0:
            raise ConfigError(f'{key} must be positive')
        return value

    def _load_services(self, path: Path, default_timeout: float) -> tuple[ServiceConfig, ...]:
        if not path.is_file():
            raise ConfigError(f'Services config not found: {path}')
        raw = tomllib.loads(path.read_text(encoding='utf-8'))
        entries = raw.get('services')
        if not isinstance(entries, list) or not entries:
            raise ConfigError('Services config must define a non-empty [[services]] list')
        services = tuple(self._parse_service(entry, default_timeout) for entry in entries)
        self._ensure_unique_urls(services)
        return services

    def _ensure_unique_urls(self, services: tuple[ServiceConfig, ...]) -> None:
        seen: set[str] = set()
        for service in services:
            if service.url in seen:
                raise ConfigError(f'Duplicate service url: {service.url}')
            seen.add(service.url)

    def _parse_service(self, entry: Any, default_timeout: float) -> ServiceConfig:
        if not isinstance(entry, dict):
            raise ConfigError('Each service entry must be a table')
        name = str(entry.get('name', '')).strip()
        url = str(entry.get('url', '')).strip()
        if not name or not url:
            raise ConfigError('Each service must have non-empty name and url')
        timeout = self._parse_timeout(entry.get('timeout'), default_timeout, name)
        return ServiceConfig(name=name, url=url, timeout=timeout)

    def _parse_timeout(self, raw: Any, default: float, name: str) -> float:
        if raw is None:
            return default
        if isinstance(raw, bool) or not isinstance(raw, int | float) or raw <= 0:
            raise ConfigError(f'Service timeout must be positive number: {name}')
        return float(raw)
