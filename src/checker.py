import asyncio
import logging
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from models import CheckResult, ServiceConfig

DEFAULT_TRACE_TIMEOUT = 15.0
DEFAULT_RETRY_DELAY = 2.0
MAX_BODY_BYTES = 1_048_576

logger = logging.getLogger(__name__)


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class NetworkTracer:
    timeout: float = DEFAULT_TRACE_TIMEOUT

    async def trace(self, url: str) -> str:
        host = urlparse(url).hostname
        if not host:
            return 'cannot resolve host from url'
        command = self._build_command(host)
        if command is None:
            return 'mtr/traceroute not installed'
        return await self._run_command(command)

    def _build_command(self, host: str) -> list[str] | None:
        if shutil.which('mtr'):
            return ['mtr', '-r', '-w', '-c', '3', '-n', host]
        if shutil.which('traceroute'):
            return ['traceroute', '-n', '-w', '2', '-q', '1', host]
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

    async def check(self, service: ServiceConfig) -> CheckResult:
        result = await self._attempt(service)
        first_failed_at = None if result.is_up else self.clock()
        for attempt in range(1, self.retries + 1):
            if result.is_up:
                return result
            logger.warning('Retry %d/%d for %s: %s', attempt, self.retries, service.url, result.error)
            await asyncio.sleep(self.retry_delay)
            result = await self._attempt(service)
        if not result.is_up and first_failed_at is not None:
            return replace(result, checked_at=first_failed_at)
        return result

    async def _attempt(self, service: ServiceConfig) -> CheckResult:
        started = time.perf_counter()
        try:
            async with self.client.stream('GET', service.url, timeout=service.timeout) as response:
                latency_ms = self._elapsed_ms(started)
                if response.status_code == 200:
                    return CheckResult(service=service, is_up=True, status_code=200, latency_ms=latency_ms)
                return await self._build_bad_status_result(service, response, latency_ms)
        except httpx.HTTPError as exc:
            return self._build_error_result(service, started, exc)

    async def _build_bad_status_result(
        self,
        service: ServiceConfig,
        response: httpx.Response,
        latency_ms: float,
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
                buf.extend(chunk[:self.max_body_bytes - len(buf)])
                return bytes(buf), True
            buf.extend(chunk)
        return bytes(buf), False

    def _build_error_result(
        self,
        service: ServiceConfig,
        started: float,
        exc: httpx.HTTPError,
    ) -> CheckResult:
        return CheckResult(
            service=service,
            is_up=False,
            status_code=None,
            latency_ms=self._elapsed_ms(started),
            error=self._format_error(exc),
        )

    def _format_error(self, exc: httpx.HTTPError) -> str:
        detail = str(exc).strip()
        name = type(exc).__name__
        return f'{name}: {detail}' if detail else name

    def _elapsed_ms(self, started: float) -> float:
        return round((time.perf_counter() - started) * 1000, 1)
