import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx

from checker import ServiceChecker
from models import CheckResult, ServiceConfig
from notifier import TelegramNotifier
from storage import StateStorage

logger = logging.getLogger(__name__)


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Monitor:
    services: tuple[ServiceConfig, ...]
    checker: ServiceChecker
    storage: StateStorage
    notifier: TelegramNotifier
    interval_seconds: int
    clock: Callable[[], datetime] = field(default=utc_now)

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            await self.run_once()
            await self._wait_interval(stop_event)

    async def run_once(self) -> None:
        tasks = [self._check_service(service) for service in self.services]
        await asyncio.gather(*tasks)

    async def _check_service(self, service: ServiceConfig) -> None:
        try:
            result = await self.checker.check(service)
            await self._handle_result(result)
        except Exception:
            logger.exception('Unexpected error while checking %s', service.url)

    async def _handle_result(self, result: CheckResult) -> None:
        now = self.clock()
        if result.is_up:
            await self._handle_up(result, now)
            return
        became_down = self.storage.mark_down(result.service.url, result.error or 'unknown error', now)
        if became_down:
            await self._safe_notify_down(result)

    async def _handle_up(self, result: CheckResult, now: datetime) -> None:
        is_new = self.storage.get_state(result.service.url) is None
        downtime = self.storage.mark_up(result.service.url, now)
        if is_new:
            await self._safe_notify_added(result)
        elif downtime is not None:
            await self._safe_notify_up(result, downtime)

    async def _safe_notify_added(self, result: CheckResult) -> None:
        try:
            await self.notifier.notify_added(result)
        except httpx.HTTPError:
            logger.exception('Failed to send ADDED alert for %s', result.service.url)

    async def _safe_notify_down(self, result: CheckResult) -> None:
        try:
            await self.notifier.notify_down(result)
        except httpx.HTTPError:
            logger.exception('Failed to send DOWN alert for %s', result.service.url)

    async def _safe_notify_up(self, result: CheckResult, downtime: timedelta) -> None:
        try:
            await self.notifier.notify_up(result, downtime)
        except httpx.HTTPError:
            logger.exception('Failed to send UP alert for %s', result.service.url)

    async def _wait_interval(self, stop_event: asyncio.Event) -> None:
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=self.interval_seconds)
        except TimeoutError:
            return
