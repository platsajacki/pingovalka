import asyncio
import logging
import shutil
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx

from models import CheckResult, ServiceConfig

DEFAULT_TRACE_TIMEOUT = 15.0
DEFAULT_RETRY_DELAY = 2.0
MAX_BODY_BYTES = 1_048_576

logger = logging.getLogger(__name__)


def utc_now() -> datetime:
    return datetime.now(UTC)


class ExceptionFormatter:
    def format(self, exc: BaseException) -> str:
        leaves = self._collect_leaves(exc)
        top_name = type(exc).__name__
        details = '; '.join(dict.fromkeys(self._format_single(leaf) for leaf in leaves))
        if len(leaves) == 1 and type(leaves[0]).__name__ == top_name:
            return details
        return f'{top_name}: {details}'

    def _collect_leaves(self, exc: BaseException) -> list[BaseException]:
        if isinstance(exc, BaseExceptionGroup):
            result: list[BaseException] = []
            for sub in exc.exceptions:
                result.extend(self._collect_leaves(sub))
            return result
        next_exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
        if next_exc is not None and next_exc is not exc:
            return self._collect_leaves(next_exc)
        return [exc]

    def _format_single(self, exc: BaseException) -> str:
        detail = str(exc).strip()
        name = type(exc).__name__
        return f'{name}: {detail}' if detail else name


@dataclass
class RequestTraceRecorder:
    formatter: ExceptionFormatter = field(default_factory=ExceptionFormatter)
    started: float = field(default_factory=time.perf_counter)
    events: list[str] = field(default_factory=list)

    async def record(self, name: str, info: dict[str, Any]) -> None:
        elapsed_ms = (time.perf_counter() - self.started) * 1000
        detail = self._format_info(info)
        suffix = f' ({detail})' if detail else ''
        self.events.append(f'+{elapsed_ms:.1f} ms {name}{suffix}')

    def _format_info(self, info: dict[str, Any]) -> str:
        if 'exception' in info:
            return self.formatter.format(info['exception'])
        if 'host' in info and 'port' in info:
            return f"{info['host']}:{info['port']}"
        if 'return_value' in info and info['return_value'] is not None:
            return self._format_return_value(info['return_value'])
        return ''

    def _format_return_value(self, value: Any) -> str:
        if isinstance(value, tuple) and len(value) >= 2 and isinstance(value[0], bytes):
            return f'HTTP {value[1]}'
        if hasattr(value, 'get_extra_info'):
            addr = value.get_extra_info('server_addr')
            if addr:
                return f'peer={addr}'
        return ''


@dataclass
class NetworkTracer:
    timeout: float = DEFAULT_TRACE_TIMEOUT

    async def trace(self, url: str) -> str:
        host = urlparse(url).hostname
        if not host:
            return 'cannot resolve host from url'
        command = self._build_command(host, self._resolve_port(url))
        if command is None:
            return 'mtr/traceroute not installed'
        return await self._run_command(command)

    async def resolve_dns(self, url: str) -> tuple[str, ...]:
        host = urlparse(url).hostname
        if not host:
            return ()
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(host, self._resolve_port(url), type=socket.SOCK_STREAM)
        except OSError as exc:
            return (f'DNS error: {exc}',)
        records = [f'{"AAAA" if info[0] == socket.AF_INET6 else "A"} {info[4][0]}' for info in infos]
        return tuple(dict.fromkeys(records))

    def _resolve_port(self, url: str) -> int:
        parsed = urlparse(url)
        if parsed.port is not None:
            return parsed.port
        return 443 if parsed.scheme == 'https' else 80

    def _build_command(self, host: str, port: int) -> list[str] | None:
        if shutil.which('mtr'):
            return ['mtr', '-T', '-P', str(port), '-r', '-w', '-c', '3', '-n', host]
        if shutil.which('traceroute'):
            return ['traceroute', '-T', '-p', str(port), '-n', '-w', '2', '-q', '1', host]
        return None

    async def _run_command(self, command: list[str]) -> str:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=self.timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return f'trace timed out after {self.timeout:.0f}s'
        return stdout.decode('utf-8', errors='replace').strip() or 'empty trace output'


@dataclass
class ServiceChecker:
    client: httpx.AsyncClient
    retries: int = 0
    retry_delay: float = DEFAULT_RETRY_DELAY
    max_body_bytes: int = MAX_BODY_BYTES
    clock: Callable[[], datetime] = field(default=utc_now)
    formatter: ExceptionFormatter = field(default_factory=ExceptionFormatter)

    async def check(self, service: ServiceConfig) -> CheckResult:
        started_at = self.clock()
        attempts: list[str] = []
        result = await self._attempt(service)
        attempts.append(self._format_attempt(1, result))
        for attempt in range(1, self.retries + 1):
            if result.is_up:
                return result
            logger.warning('Retry %d/%d for %s: %s', attempt, self.retries, service.url, result.error)
            await asyncio.sleep(self.retry_delay)
            result = await self._attempt(service)
            attempts.append(self._format_attempt(attempt + 1, result))
        if not result.is_up:
            return replace(result, checked_at=started_at, attempts=tuple(attempts))
        return result

    async def _attempt(self, service: ServiceConfig) -> CheckResult:
        started = time.perf_counter()
        recorder = RequestTraceRecorder(formatter=self.formatter, started=started)
        try:
            async with self.client.stream(
                'GET', service.url, timeout=service.timeout, extensions={'trace': recorder.record},
            ) as response:
                latency_ms = self._elapsed_ms(started)
                if response.status_code == 200:
                    return CheckResult(service=service, is_up=True, status_code=200, latency_ms=latency_ms)
                return await self._build_bad_status_result(service, response, latency_ms, tuple(recorder.events))
        except httpx.HTTPError as exc:
            return self._build_error_result(service, started, exc, tuple(recorder.events))

    async def _build_bad_status_result(
        self,
        service: ServiceConfig,
        response: httpx.Response,
        latency_ms: float,
        request_trace: tuple[str, ...],
    ) -> CheckResult:
        body = await self._read_limited_body(response)
        headers = tuple(response.headers.items())
        redirects = tuple(f'{item.status_code} {item.url}' for item in response.history)
        return CheckResult(
            service=service,
            is_up=False,
            status_code=response.status_code,
            latency_ms=latency_ms,
            error=f'HTTP {response.status_code}',
            response_body=body,
            response_headers=headers,
            redirects=redirects,
            request_trace=request_trace,
        )

    async def _read_limited_body(self, response: httpx.Response) -> str | None:
        raw, truncated = await self._collect_bytes(response)
        if not raw:
            return None
        text = raw.decode(response.encoding or 'utf-8', errors='replace')
        if truncated:
            return f'{text}\n... [truncated at {self.max_body_bytes} bytes]'
        return text

    async def _collect_bytes(self, response: httpx.Response) -> tuple[bytes, bool]:
        buf = bytearray()
        async for chunk in response.aiter_bytes():
            if len(buf) + len(chunk) > self.max_body_bytes:
                buf.extend(chunk[: self.max_body_bytes - len(buf)])
                return bytes(buf), True
            buf.extend(chunk)
        return bytes(buf), False

    def _build_error_result(
        self,
        service: ServiceConfig,
        started: float,
        exc: httpx.HTTPError,
        request_trace: tuple[str, ...],
    ) -> CheckResult:
        return CheckResult(
            service=service,
            is_up=False,
            status_code=None,
            latency_ms=self._elapsed_ms(started),
            error=self.formatter.format(exc),
            request_trace=request_trace,
        )

    def _format_attempt(self, number: int, result: CheckResult) -> str:
        status = f'OK ({result.status_code})' if result.is_up else (result.error or 'unknown error')
        return f'#{number}: {status} ({result.latency_ms:.0f} ms)'

    def _elapsed_ms(self, started: float) -> float:
        return round((time.perf_counter() - started) * 1000, 1)
