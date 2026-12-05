import pytest

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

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
        caplog: pytest.LogCaptureFixture,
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
        with caplog.at_level(logging.WARNING):
            await monitor.run_once()
            await monitor.run_once()
        await monitor.run_once()
        assert len(spy_notifier.down_calls) == 1
        assert caplog.text.count('DOWN alert sent') == 1
        assert spy_notifier.down_calls[0].trace == stub_tracer.output
        assert spy_notifier.down_calls[0].dns_records == stub_tracer.dns_output
        assert spy_notifier.down_calls[0].checked_at == t1
        assert stub_tracer.calls == [sample_service.url]
        assert spy_notifier.up_calls == [(up_result, timedelta(minutes=5, seconds=30))]

    async def test_retries_down_alert_after_telegram_failure(
        self,
        sample_service: ServiceConfig,
        down_result: CheckResult,
        storage: StateStorage,
        spy_notifier: SpyNotifier,
        stub_tracer: StubTracer,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        t1 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        t2 = datetime(2026, 12, 4, 12, 1, tzinfo=UTC)
        req = httpx.Request('POST', 'https://api.telegram.org/botsecret-token/sendDocument')
        spy_notifier.fail_with = httpx.HTTPStatusError('401', request=req, response=httpx.Response(401, request=req))
        responses: dict[str, list[CheckResult | Exception]] = {sample_service.url: [down_result, down_result]}
        checker = ScriptedChecker(client=httpx.AsyncClient(), responses=responses)
        monitor = Monitor((sample_service,), checker, storage, spy_notifier, 60, stub_tracer, StepClock([t1, t2]))
        with caplog.at_level(logging.WARNING):
            await monitor.run_once()
        state = storage.get_state(sample_service.url)
        assert state is not None and state.alert_sent is False
        assert 'secret-token' not in caplog.text
        spy_notifier.fail_with = None
        await monitor.run_once()
        assert len(spy_notifier.down_calls) == 1

    async def test_retries_up_alert_after_telegram_failure(
        self,
        sample_service: ServiceConfig,
        down_result: CheckResult,
        up_result: CheckResult,
        storage: StateStorage,
        spy_notifier: SpyNotifier,
        stub_tracer: StubTracer,
    ) -> None:
        times = [
            datetime(2026, 12, 4, 12, 0, tzinfo=UTC),
            datetime(2026, 12, 4, 12, 3, tzinfo=UTC),
            datetime(2026, 12, 4, 12, 4, tzinfo=UTC),
        ]
        checker = ScriptedChecker(
            client=httpx.AsyncClient(),
            responses={sample_service.url: [down_result, up_result, up_result]},
        )
        monitor = Monitor((sample_service,), checker, storage, spy_notifier, 60, stub_tracer, StepClock(times))
        await monitor.run_once()
        spy_notifier.fail_with = httpx.ConnectError('tg down')
        await monitor.run_once()
        assert spy_notifier.up_calls == []
        spy_notifier.fail_with = None
        await monitor.run_once()
        assert spy_notifier.up_calls == [(up_result, timedelta(minutes=4))]

    async def test_skips_orphan_up_alert_when_down_alert_never_sent(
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
        checker = ScriptedChecker(client=httpx.AsyncClient(), responses={sample_service.url: [down_result, up_result]})
        monitor = Monitor((sample_service,), checker, storage, spy_notifier, 60, stub_tracer, StepClock([t1, t2]))
        spy_notifier.fail_with = httpx.ConnectError('no internet')
        await monitor.run_once()
        spy_notifier.fail_with = None
        await monitor.run_once()
        state = storage.get_state(sample_service.url)
        assert state is not None and state.status == ServiceStatus.UP
        assert spy_notifier.down_calls == []
        assert spy_notifier.up_calls == []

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
        monitor = Monitor((broken, sample_service), checker, storage, spy_notifier, 60, stub_tracer, clock)
        await monitor.run_once()
        assert len(spy_notifier.down_calls) == 1
        assert spy_notifier.down_calls[0].service == sample_service

    async def test_run_forever_compensates_interval_drift(
        self,
        sample_service: ServiceConfig,
        up_result: CheckResult,
        storage: StateStorage,
        spy_notifier: SpyNotifier,
        stub_tracer: StubTracer,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stop_event = asyncio.Event()
        waited: list[float] = []
        ticks = iter([100.0, 125.0])
        async def fake_wait_for(awaitable: Any, timeout: float) -> None:
            awaitable.close()
            waited.append(timeout)
            stop_event.set()
        monkeypatch.setattr(asyncio, 'wait_for', fake_wait_for)
        checker = ScriptedChecker(client=httpx.AsyncClient(), responses={sample_service.url: [up_result]})
        clock = StepClock([datetime(2026, 12, 4, 12, 0, tzinfo=UTC)])
        monitor = Monitor(
            (sample_service,), checker, storage, spy_notifier, 60, stub_tracer, clock, monotonic=lambda: next(ticks),
        )
        await monitor.run_forever(stop_event)
        assert waited == [35.0]

    async def test_run_forever_staggers_service_loops(
        self,
        sample_service: ServiceConfig,
        up_result: CheckResult,
        storage: StateStorage,
        spy_notifier: SpyNotifier,
        stub_tracer: StubTracer,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        second = ServiceConfig(name='Web', url='https://web.example.com', timeout=5.0)
        second_up = CheckResult(service=second, is_up=True, status_code=200, latency_ms=10.0)
        stop_event = asyncio.Event()
        waited: list[float] = []
        async def fake_wait_for(awaitable: Any, timeout: float) -> None:
            awaitable.close()
            waited.append(timeout)
            stop_event.set()
        monkeypatch.setattr(asyncio, 'wait_for', fake_wait_for)
        checker = ScriptedChecker(
            client=httpx.AsyncClient(),
            responses={sample_service.url: [up_result], second.url: [second_up]},
        )
        clock = StepClock([datetime(2026, 12, 4, 12, 0, tzinfo=UTC)])
        monitor = Monitor(
            (sample_service, second), checker, storage, spy_notifier, 60, stub_tracer, clock, monotonic=lambda: 100.0,
        )
        await monitor.run_forever(stop_event)
        assert sorted(waited) == [30.0, 60.0]
