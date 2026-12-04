import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

import httpx

from checker import NetworkTracer, ServiceChecker, utc_now
from models import CheckResult, ServiceConfig, ServiceState, ServiceStatus
from notifier import TelegramNotifier
from storage import StateStorage

logger = logging.getLogger(__name__)


@dataclass
class Monitor:
    services: tuple[ServiceConfig, ...]
    checker: ServiceChecker
    storage: StateStorage
    notifier: TelegramNotifier
    interval_seconds: int
    tracer: NetworkTracer = field(default_factory=NetworkTracer)
    clock: Callable[[], datetime] = field(default=utc_now)
    monotonic: Callable[[], float] = field(default=time.monotonic)

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        step = self.interval_seconds / len(self.services) if self.services else 0.0
        tasks = [
            self._run_service_loop(service, index * step, stop_event) for index, service in enumerate(self.services)
        ]
        await asyncio.gather(*tasks)

    async def _run_service_loop(
        self,
        service: ServiceConfig,
        initial_delay: float,
        stop_event: asyncio.Event,
    ) -> None:
        await self._wait_interval(stop_event, initial_delay)
        step = self.interval_seconds / len(self.services) if self.services else 0.0
        tasks = [
            self._run_service_loop(service, index * step, stop_event)
            for index, service in enumerate(self.services)
        ]
        await asyncio.gather(*tasks)

    async def _run_service_loop(
        self,
        service: ServiceConfig,
        initial_delay: float,
        stop_event: asyncio.Event,
    ) -> None:
        await self._wait_interval(stop_event, initial_delay)
        while not stop_event.is_set():
            started = self.monotonic()
            await self._check_service(service)
            remaining = max(0.0, self.interval_seconds - (self.monotonic() - started))
            await self._wait_interval(stop_event, remaining)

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
        if result.is_up:
            await self._handle_up(result, self.clock())
            return
        await self._handle_down(result, result.checked_at or self.clock())

    async def _handle_down(self, result: CheckResult, failed_at: datetime) -> None:
        latency = self.notifier.format_latency(result.latency_ms)
        logger.warning('DOWN %s: %s (%s)', result.service.url, result.error, latency)
        should_alert = self.storage.mark_down(result.service.url, result.error or 'unknown error', failed_at)
        if not should_alert:
            return
        trace = await self.tracer.trace(result.service.url)
        if await self._safe_notify_down(replace(result, trace=trace, checked_at=failed_at)):
            self.storage.mark_alert_sent(result.service.url)
            logger.warning('DOWN alert sent for %s', result.service.url)

    async def _handle_up(self, result: CheckResult, now: datetime) -> None:
        state = self.storage.get_state(result.service.url)
        latency = self.notifier.format_latency(result.latency_ms)
        if state is None:
            logger.info('ADDED %s (%s)', result.service.url, latency)
            if await self._safe_notify_added(result):
                self.storage.mark_up(result.service.url, now)
            return
        if state.status == ServiceStatus.DOWN:
            await self._handle_recovery(result, state, now, latency)
            return
        self.storage.mark_up(result.service.url, now)
        logger.info('OK %s (%s)', result.service.url, latency)

    async def _handle_recovery(self, result: CheckResult, state: ServiceState, now: datetime, latency: str) -> None:
        if not state.alert_sent or state.down_since is None:
            self.storage.mark_up(result.service.url, now)
            logger.info('OK %s (recovered before alert, %s)', result.service.url, latency)
            return
        downtime = self.storage.calculate_downtime(state.down_since, now)
        duration = self.notifier.format_duration(downtime)
        logger.info('UP %s (recovered after %s, %s)', result.service.url, duration, latency)
        if await self._safe_notify_up(result, downtime):
            self.storage.mark_up(result.service.url, now)

    async def _safe_notify_added(self, result: CheckResult) -> bool:
        try:
            await self.notifier.notify_added(result)
        except httpx.HTTPError as exc:
            self._log_notify_error('ADDED', result.service.url, exc)
            return False
        return True

    async def _safe_notify_down(self, result: CheckResult) -> bool:
        try:
            await self.notifier.notify_down(result)
        except httpx.HTTPError as exc:
            self._log_notify_error('DOWN', result.service.url, exc)
            return False
        return True

    async def _safe_notify_up(self, result: CheckResult, downtime: timedelta) -> bool:
        try:
            await self.notifier.notify_up(result, downtime)
        except httpx.HTTPError as exc:
            self._log_notify_error('UP', result.service.url, exc)
            return False
        return True

    def _log_notify_error(self, kind: str, url: str, exc: httpx.HTTPError) -> None:
        detail = f'HTTP {exc.response.status_code}' if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
        logger.error('Failed to send %s alert for %s: %s', kind, url, detail)

    async def _wait_interval(self, stop_event: asyncio.Event, timeout: float) -> None:
        if timeout <= 0:
            return
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=timeout)
        except TimeoutError:
            return
