import pytest

import asyncio
import shutil
from collections.abc import Callable
from typing import Any

import httpx

from _tests.fixtures.checker import FakeProcess, StubTracer
from checker import NetworkTracer, ServiceChecker
from models import ServiceConfig


class TestNetworkTracer:
    async def test_returns_message_when_host_missing(self) -> None:
        result = await NetworkTracer().trace('not-a-url')
        assert result == 'cannot resolve host from url'

    async def test_returns_message_when_tools_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(shutil, 'which', lambda _: None)
        result = await NetworkTracer().trace('https://example.com')
        assert result == 'mtr/traceroute not installed'

    async def test_uses_mtr_when_available(self, monkeypatch: pytest.MonkeyPatch) -> None:
        captured: list[str] = []
        async def fake_exec(*args: Any, **kwargs: Any) -> FakeProcess:
            captured.extend(str(arg) for arg in args)
            return FakeProcess(stdout=b'hop 1 ok\n')
        monkeypatch.setattr(shutil, 'which', lambda cmd: '/usr/bin/mtr' if cmd == 'mtr' else None)
        monkeypatch.setattr(asyncio, 'create_subprocess_exec', fake_exec)
        result = await NetworkTracer().trace('https://example.com/path')
        assert result == 'hop 1 ok'
        assert captured == ['mtr', '-r', '-w', '-c', '3', '-n', 'example.com']

    async def test_falls_back_to_traceroute(self, monkeypatch: pytest.MonkeyPatch) -> None:
        captured: list[str] = []
        async def fake_exec(*args: Any, **kwargs: Any) -> FakeProcess:
            captured.extend(str(arg) for arg in args)
            return FakeProcess(stdout=b'1 10.0.0.1 1ms\n')
        monkeypatch.setattr(shutil, 'which', lambda cmd: '/usr/bin/traceroute' if cmd == 'traceroute' else None)
        monkeypatch.setattr(asyncio, 'create_subprocess_exec', fake_exec)
        result = await NetworkTracer().trace('https://example.com')
        assert result == '1 10.0.0.1 1ms'
        assert captured == ['traceroute', '-n', '-w', '2', '-q', '1', 'example.com']

    async def test_kills_process_on_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        proc = FakeProcess(should_timeout=True)
        async def fake_exec(*args: Any, **kwargs: Any) -> FakeProcess:
            return proc
        monkeypatch.setattr(shutil, 'which', lambda cmd: '/usr/bin/mtr' if cmd == 'mtr' else None)
        monkeypatch.setattr(asyncio, 'create_subprocess_exec', fake_exec)
        result = await NetworkTracer(timeout=2.0).trace('https://example.com')
        assert proc.killed is True
        assert result == 'trace timed out after 2s'

    async def test_preserves_full_trace_output(self, monkeypatch: pytest.MonkeyPatch) -> None:
        long_output = 'x' * 5000
        async def fake_exec(*args: Any, **kwargs: Any) -> FakeProcess:
            return FakeProcess(stdout=long_output.encode('utf-8'))
        monkeypatch.setattr(shutil, 'which', lambda cmd: '/usr/bin/mtr' if cmd == 'mtr' else None)
        monkeypatch.setattr(asyncio, 'create_subprocess_exec', fake_exec)
        result = await NetworkTracer().trace('https://example.com')
        assert result == long_output


class TestServiceChecker:
    async def test_returns_up_on_200_without_trace(
        self,
        sample_service: ServiceConfig,
        stub_tracer: StubTracer,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
    ) -> None:
        async with make_async_client(lambda _: httpx.Response(200, text='ok')) as client:
            result = await ServiceChecker(client=client, tracer=stub_tracer).check(sample_service)
        assert result.is_up is True
        assert result.status_code == 200
        assert result.trace is None
        assert stub_tracer.calls == []

    async def test_returns_down_with_full_body_and_trace_on_non_200(
        self,
        sample_service: ServiceConfig,
        stub_tracer: StubTracer,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
    ) -> None:
        body = '<html>502 Bad Gateway</html>' + ('a' * 1000)
        async with make_async_client(lambda _: httpx.Response(502, text=body)) as client:
            result = await ServiceChecker(client=client, tracer=stub_tracer).check(sample_service)
        assert result.is_up is False
        assert result.status_code == 502
        assert result.error == 'HTTP 502'
        assert result.response_body == body
        assert result.trace == stub_tracer.output
        assert stub_tracer.calls == [sample_service.url]

    async def test_returns_down_with_trace_on_http_error(
        self,
        sample_service: ServiceConfig,
        stub_tracer: StubTracer,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
    ) -> None:
        def raise_timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout('timed out', request=request)
        async with make_async_client(raise_timeout) as client:
            result = await ServiceChecker(client=client, tracer=stub_tracer).check(sample_service)
        assert result.is_up is False
        assert result.status_code is None
        assert result.error == 'ConnectTimeout: timed out'
        assert result.trace == stub_tracer.output
        assert stub_tracer.calls == [sample_service.url]
