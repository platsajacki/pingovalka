import pytest

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import httpx

from checker import ServiceChecker
from models import CheckResult, ServiceConfig
from notifier import TelegramNotifier


@dataclass
class ScriptedChecker(ServiceChecker):
    responses: dict[str, list[CheckResult | Exception]] = field(default_factory=dict)

    async def check(self, service: ServiceConfig) -> CheckResult:
        item = self.responses[service.url].pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@dataclass
class SpyNotifier(TelegramNotifier):
    added_calls: list[CheckResult] = field(default_factory=list)
    down_calls: list[CheckResult] = field(default_factory=list)
    up_calls: list[tuple[CheckResult, timedelta]] = field(default_factory=list)
    fail_with: httpx.HTTPError | None = None

    async def notify_added(self, result: CheckResult) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.added_calls.append(result)

    async def notify_down(self, result: CheckResult) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.down_calls.append(result)

    async def notify_up(self, result: CheckResult, downtime: timedelta) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.up_calls.append((result, downtime))


@dataclass
class StepClock:
    times: list[datetime]

    def __call__(self) -> datetime:
        return self.times.pop(0)


@pytest.fixture
def spy_notifier() -> SpyNotifier:
    return SpyNotifier(client=httpx.AsyncClient(), bot_token='tok', chat_id='42')
