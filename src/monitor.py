import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

import httpx

from checker import NetworkTracer, ServiceChecker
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
    tracer: NetworkTracer = field(default_factory=NetworkTracer)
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
        latency = self.notifier.format_latency(result.latency_ms)
        logger.warning('DOWN %s: %s (%s)', result.service.url, result.error, latency)
        became_down = self.storage.mark_down(result.service.url, result.error or 'unknown error', now)
        if became_down:
            trace = await self.tracer.trace(result.service.url)
            await self._safe_notify_down(replace(result, trace=trace, checked_at=now))

    async def _handle_up(self, result: CheckResult, now: datetime) -> None:
        is_new = self.storage.get_state(result.service.url) is None
        downtime = self.storage.mark_up(result.service.url, now)
        latency = self.notifier.format_latency(result.latency_ms)
        if is_new:
            logger.info('ADDED %s (%s)', result.service.url, latency)
            await self._safe_notify_added(result)
        elif downtime is not None:
            duration = self.notifier.format_duration(downtime)
            logger.info('UP %s (recovered after %s, %s)', result.service.url, duration, latency)
            await self._safe_notify_up(result, downtime)
        else:
            logger.info('OK %s (%s)', result.service.url, latency)

    async def _safe_notify_added(self, result: CheckResult) -> None:
        try:
            await self.notifier.notify_added(result)
        except httpx.HTTPError as exc:
            self._log_notify_error('ADDED', result.service.url, exc)

    async def _safe_notify_down(self, result: CheckResult) -> None:
        try:
            await self.notifier.notify_down(result)
        except httpx.HTTPError as exc:
            self._log_notify_error('DOWN', result.service.url, exc)

    async def _safe_notify_up(self, result: CheckResult, downtime: timedelta) -> None:
        try:
            await self.notifier.notify_up(result, downtime)
        except httpx.HTTPError as exc:
            self._log_notify_error('UP', result.service.url, exc)

    def _log_notify_error(self, kind: str, url: str, exc: httpx.HTTPError) -> None:
        detail = f'HTTP {exc.response.status_code}' if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
        logger.error('Failed to send %s alert for %s: %s', kind, url, detail)

    async def _wait_interval(self, stop_event: asyncio.Event) -> None:
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=self.interval_seconds)
        except TimeoutError:
            return
