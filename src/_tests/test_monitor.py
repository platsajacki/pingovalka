import pytest

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx

from _tests.fixtures.checker import StubTracer
from _tests.fixtures.monitor import ScriptedChecker, SpyNotifier, StepClock
from models import CheckResult, ServiceConfig, ServiceStatus
from monitor import Monitor
from storage import StateStorage


class TestMonitor:
    async def test_initial_up_sends_added_once(
        self,
        sample_service: ServiceConfig,
        up_result: CheckResult,
        storage: StateStorage,
        spy_notifier: SpyNotifier,
        stub_tracer: StubTracer,
    ) -> None:
        checker = ScriptedChecker(client=httpx.AsyncClient(), responses={sample_service.url: [up_result, up_result]})
        clock = StepClock([
            datetime(2026, 12, 4, 12, 0, tzinfo=UTC),
            datetime(2026, 12, 4, 12, 1, tzinfo=UTC),
        ])
        monitor = Monitor((sample_service,), checker, storage, spy_notifier, 60, tracer=stub_tracer, clock=clock)
        await monitor.run_once()
        await monitor.run_once()
        assert spy_notifier.added_calls == [up_result]
        assert spy_notifier.down_calls == []
        assert spy_notifier.up_calls == []
        assert stub_tracer.calls == []

    async def test_down_alerts_and_traces_once_and_up_reports_downtime(
        self,
        sample_service: ServiceConfig,
        down_result: CheckResult,
        up_result: CheckResult,
        storage: StateStorage,
        spy_notifier: SpyNotifier,
        stub_tracer: StubTracer,
    ) -> None:
        t1 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        t2 = datetime(2026, 12, 4, 12, 1, tzinfo=UTC)
        t3 = datetime(2026, 12, 4, 12, 5, 30, tzinfo=UTC)
        checker = ScriptedChecker(
            client=httpx.AsyncClient(),
            responses={sample_service.url: [down_result, down_result, up_result]},
        )
        clock = StepClock([t1, t2, t3])
        monitor = Monitor((sample_service,), checker, storage, spy_notifier, 60, tracer=stub_tracer, clock=clock)
        await monitor.run_once()
        await monitor.run_once()
        await monitor.run_once()
        assert len(spy_notifier.down_calls) == 1
        assert spy_notifier.down_calls[0].trace == stub_tracer.output
        assert spy_notifier.down_calls[0].checked_at == t1
        assert stub_tracer.calls == [sample_service.url]
        assert spy_notifier.up_calls == [(up_result, timedelta(minutes=5, seconds=30))]

    async def test_isolates_telegram_errors_without_crashing(
        self,
        sample_service: ServiceConfig,
        down_result: CheckResult,
        storage: StateStorage,
        spy_notifier: SpyNotifier,
        stub_tracer: StubTracer,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        request = httpx.Request('POST', 'https://api.telegram.org/botsecret-token/sendDocument')
        response = httpx.Response(401, request=request)
        spy_notifier.fail_with = httpx.HTTPStatusError('401', request=request, response=response)
        checker = ScriptedChecker(client=httpx.AsyncClient(), responses={sample_service.url: [down_result]})
        clock = StepClock([datetime(2026, 12, 4, 12, 0, tzinfo=UTC)])
        monitor = Monitor((sample_service,), checker, storage, spy_notifier, 60, tracer=stub_tracer, clock=clock)
        with caplog.at_level(logging.WARNING):
            await monitor.run_once()
        state = storage.get_state(sample_service.url)
        assert state is not None
        assert state.status == ServiceStatus.DOWN
        assert 'DOWN https://api.example.com/health: HTTP 502' in caplog.text
        assert 'HTTP 401' in caplog.text
        assert 'secret-token' not in caplog.text

    async def test_isolates_unexpected_service_exception(
        self,
        sample_service: ServiceConfig,
        down_result: CheckResult,
        storage: StateStorage,
        spy_notifier: SpyNotifier,
        stub_tracer: StubTracer,
    ) -> None:
        broken = ServiceConfig(name='Broken', url='https://broken.example', timeout=5.0)
        checker = ScriptedChecker(
            client=httpx.AsyncClient(),
            responses={broken.url: [RuntimeError('boom')], sample_service.url: [down_result]},
        )
        clock = StepClock([datetime(2026, 12, 4, 12, 0, tzinfo=UTC)])
        monitor = Monitor((broken, sample_service), checker, storage, spy_notifier, 60, tracer=stub_tracer, clock=clock)
        await monitor.run_once()
        assert len(spy_notifier.down_calls) == 1
        assert spy_notifier.down_calls[0].service == sample_service

    async def test_run_forever_stops_on_event(
        self,
        sample_service: ServiceConfig,
        up_result: CheckResult,
        storage: StateStorage,
        spy_notifier: SpyNotifier,
        stub_tracer: StubTracer,
    ) -> None:
        stop_event = asyncio.Event()
        checker = ScriptedChecker(client=httpx.AsyncClient(), responses={sample_service.url: [up_result]})
        def tick_and_stop() -> datetime:
            stop_event.set()
            return datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        monitor = Monitor(
            (sample_service,), checker, storage, spy_notifier, 60, tracer=stub_tracer, clock=tick_and_stop,
        )
        await monitor.run_forever(stop_event)
        state = storage.get_state(sample_service.url)
        assert state is not None
        assert state.status == ServiceStatus.UP
