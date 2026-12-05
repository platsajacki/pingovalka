import pytest

import asyncio
import logging
import shutil
import socket
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from _tests.fixtures.checker import FakeProcess
from checker import ExceptionFormatter, NetworkTracer, RequestTraceRecorder, ServiceChecker
from models import ServiceConfig


class TestExceptionFormatter:
    def test_unwraps_single_nested_cause(self) -> None:
        root = ConnectionRefusedError(111, 'Connection refused')
        mid = OSError('All connection attempts failed')
        mid.__cause__ = root
        top = httpx.ConnectError('All connection attempts failed')
        top.__cause__ = mid
        formatted = ExceptionFormatter().format(top)
        assert formatted == 'ConnectError: ConnectionRefusedError: [Errno 111] Connection refused'

    def test_unwraps_exception_group_causes(self) -> None:
        group = ExceptionGroup(
            'multiple connection attempts failed',
            [
                OSError(101, 'Network is unreachable'),
                ConnectionRefusedError(111, 'Connection refused'),
            ],
        )
        top = httpx.ConnectError('All connection attempts failed')
        top.__cause__ = group
        formatted = ExceptionFormatter().format(top)
        assert 'Network is unreachable' in formatted
        assert 'Connection refused' in formatted


class TestRequestTraceRecorder:
    async def test_records_started_complete_and_failed_events(self) -> None:
        recorder = RequestTraceRecorder()
        await recorder.record('connection.connect_tcp.started', {'host': 'a.test', 'port': 443})
        await recorder.record('http11.receive_response_headers.complete', {'return_value': (b'HTTP/1.1', 502)})
        await recorder.record(
            'connection.connect_tcp.failed',
            {'exception': ConnectionRefusedError(111, 'Connection refused')},
        )
        assert 'connection.connect_tcp.started (a.test:443)' in recorder.events[0]
        assert 'http11.receive_response_headers.complete (HTTP 502)' in recorder.events[1]
        assert 'ConnectionRefusedError: [Errno 111] Connection refused' in recorder.events[2]


class TestNetworkTracer:
    async def test_returns_message_when_host_missing(self) -> None:
        result = await NetworkTracer().trace('not-a-url')
        assert result == 'cannot resolve host from url'

    async def test_returns_message_when_tools_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(shutil, 'which', lambda _: None)
        result = await NetworkTracer().trace('https://example.com')
        assert result == 'mtr/traceroute not installed'

    async def test_uses_tcp_mtr_with_https_port(self, monkeypatch: pytest.MonkeyPatch) -> None:
        captured: list[str] = []
        async def fake_exec(*args: Any, **kwargs: Any) -> FakeProcess:
            captured.extend(str(arg) for arg in args)
            return FakeProcess(stdout=b'hop 1 ok\n')
        monkeypatch.setattr(shutil, 'which', lambda cmd: '/usr/bin/mtr' if cmd == 'mtr' else None)
        monkeypatch.setattr(asyncio, 'create_subprocess_exec', fake_exec)
        result = await NetworkTracer().trace('https://example.com/path')
        assert result == 'hop 1 ok'
        assert captured == ['mtr', '-T', '-P', '443', '-r', '-w', '-c', '3', '-n', 'example.com']

    async def test_falls_back_to_tcp_traceroute_with_custom_port(self, monkeypatch: pytest.MonkeyPatch) -> None:
        captured: list[str] = []
        async def fake_exec(*args: Any, **kwargs: Any) -> FakeProcess:
            captured.extend(str(arg) for arg in args)
            return FakeProcess(stdout=b'1 10.0.0.1 1ms\n')
        monkeypatch.setattr(shutil, 'which', lambda cmd: '/usr/bin/traceroute' if cmd == 'traceroute' else None)
        monkeypatch.setattr(asyncio, 'create_subprocess_exec', fake_exec)
        result = await NetworkTracer().trace('http://example.com:8080/ping')
        assert result == '1 10.0.0.1 1ms'
        assert captured == ['traceroute', '-T', '-p', '8080', '-n', '-w', '2', '-q', '1', 'example.com']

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

    async def test_resolve_dns_returns_deduplicated_a_and_aaaa(self, monkeypatch: pytest.MonkeyPatch) -> None:
        loop = asyncio.get_running_loop()
        async def fake_getaddrinfo(*args: Any, **kwargs: Any) -> list[Any]:
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('158.160.215.66', 443)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('158.160.215.66', 443)),
                (socket.AF_INET6, socket.SOCK_STREAM, 6, '', ('2001:db8::1', 443, 0, 0)),
            ]
        monkeypatch.setattr(loop, 'getaddrinfo', fake_getaddrinfo)
        records = await NetworkTracer().resolve_dns('https://example.com')
        assert records == ('A 158.160.215.66', 'AAAA 2001:db8::1')


class TestServiceChecker:
    async def test_returns_up_on_200(
        self,
        sample_service: ServiceConfig,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
    ) -> None:
        async with make_async_client(lambda _: httpx.Response(200, text='ok')) as client:
            result = await ServiceChecker(client=client).check(sample_service)
        assert result.is_up is True
        assert result.status_code == 200
        assert result.trace is None

    async def test_returns_down_with_full_body_on_non_200(
        self,
        sample_service: ServiceConfig,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
    ) -> None:
        body = '<html>502 Bad Gateway</html>' + ('a' * 1000)
        async with make_async_client(lambda _: httpx.Response(502, text=body)) as client:
            result = await ServiceChecker(client=client).check(sample_service)
        assert result.is_up is False
        assert result.status_code == 502
        assert result.error == 'HTTP 502'
        assert result.response_body == body
        assert result.trace is None

    async def test_formats_empty_http_error_without_duplication(
        self,
        sample_service: ServiceConfig,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
    ) -> None:
        def raise_timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout('', request=request)
        async with make_async_client(raise_timeout) as client:
            result = await ServiceChecker(client=client).check(sample_service)
        assert result.is_up is False
        assert result.status_code is None
        assert result.error == 'ConnectTimeout'

    async def test_formats_http_error_with_message(
        self,
        sample_service: ServiceConfig,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
    ) -> None:
        def raise_timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout('timed out', request=request)
        async with make_async_client(raise_timeout) as client:
            result = await ServiceChecker(client=client).check(sample_service)
        assert result.error == 'ConnectTimeout: timed out'

    async def test_retries_and_succeeds_on_later_attempt(
        self,
        sample_service: ServiceConfig,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        attempts = 0
        def flaky(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise httpx.ConnectTimeout('', request=request)
            return httpx.Response(200, text='ok')
        with caplog.at_level(logging.WARNING):
            async with make_async_client(flaky) as client:
                result = await ServiceChecker(client=client, retries=2, retry_delay=0.0).check(sample_service)
        assert attempts == 3
        assert result.is_up is True
        assert result.status_code == 200
        assert 'Retry 1/2' in caplog.text
        assert 'Retry 2/2' in caplog.text

    async def test_records_check_start_timestamp_and_attempts_across_retries(
        self,
        sample_service: ServiceConfig,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
    ) -> None:
        events: list[str] = []
        t1 = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
        def clock() -> datetime:
            events.append('clock')
            return t1
        def handler(_: httpx.Request) -> httpx.Response:
            events.append('request')
            return httpx.Response(503, text='down')
        async with make_async_client(handler) as client:
            checker = ServiceChecker(client=client, retries=1, retry_delay=0.0, clock=clock)
            result = await checker.check(sample_service)
        assert result.is_up is False
        assert result.checked_at == t1
        assert events == ['clock', 'request', 'request']
        assert len(result.attempts) == 2
        assert result.attempts[0].startswith('#1: HTTP 503')
        assert result.attempts[1].startswith('#2: HTTP 503')

    async def test_captures_headers_redirects_and_truncates_huge_body(
        self,
        sample_service: ServiceConfig,
    ) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == sample_service.url:
                return httpx.Response(301, headers={'Location': 'https://api.example.com/final'})
            return httpx.Response(502, headers={'X-Ray': 'abc'}, content=b'x' * 50)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            result = await ServiceChecker(client=client, max_body_bytes=10).check(sample_service)
        assert result.redirects == (f'301 {sample_service.url}',)
        assert ('x-ray', 'abc') in result.response_headers
        assert result.response_body == 'xxxxxxxxxx\n... [truncated at 10 bytes]'
