from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class ServiceStatus(StrEnum):
    UP = 'up'
    DOWN = 'down'


@dataclass(frozen=True)
class ServiceConfig:
    name: str
    url: str
    timeout: float


@dataclass(frozen=True)
class AppConfig:
    telegram_bot_token: str
    telegram_chat_id: str
    check_interval_seconds: int
    request_timeout_seconds: float
    request_retries: int
    db_path: str
    services_config_path: str
    services: tuple[ServiceConfig, ...]
    telegram_proxy: str | None = None


@dataclass(frozen=True)
class CheckResult:
    service: ServiceConfig
    is_up: bool
    status_code: int | None
    latency_ms: float
    error: str | None = None
    response_body: str | None = None
    response_headers: tuple[tuple[str, str], ...] = ()
    redirects: tuple[str, ...] = ()
    request_trace: tuple[str, ...] = ()
    attempts: tuple[str, ...] = ()
    dns_records: tuple[str, ...] = ()
    trace: str | None = None
    checked_at: datetime | None = None


@dataclass(frozen=True)
class ServiceState:
    url: str
    status: ServiceStatus
    down_since: datetime | None
    last_error: str | None
    alert_sent: bool = False
