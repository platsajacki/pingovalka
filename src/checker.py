import asyncio
import logging
import shutil
import time
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from models import CheckResult, ServiceConfig

DEFAULT_TRACE_TIMEOUT = 15.0
DEFAULT_RETRY_DELAY = 2.0

logger = logging.getLogger(__name__)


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

    async def check(self, service: ServiceConfig) -> CheckResult:
        result = await self._attempt(service)
        for attempt in range(1, self.retries + 1):
            if result.is_up:
                return result
            logger.warning('Retry %d/%d for %s: %s', attempt, self.retries, service.url, result.error)
            await asyncio.sleep(self.retry_delay)
            result = await self._attempt(service)
        return result

    async def _attempt(self, service: ServiceConfig) -> CheckResult:
        started = time.perf_counter()
        try:
            response = await self.client.get(service.url, timeout=service.timeout)
        except httpx.HTTPError as exc:
            return self._build_error_result(service, started, exc)
        latency_ms = self._elapsed_ms(started)
        if response.status_code == 200:
            return CheckResult(service=service, is_up=True, status_code=200, latency_ms=latency_ms)
        return self._build_bad_status_result(service, response, latency_ms)

    def _build_bad_status_result(
        self,
        service: ServiceConfig,
        response: httpx.Response,
        latency_ms: float,
    ) -> CheckResult:
        return CheckResult(
            service=service,
            is_up=False,
            status_code=response.status_code,
            latency_ms=latency_ms,
            error=f'HTTP {response.status_code}',
            response_body=response.text or None,
        )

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
