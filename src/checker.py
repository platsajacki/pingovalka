import asyncio
import shutil
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

from models import CheckResult, ServiceConfig

DEFAULT_TRACE_TIMEOUT = 15.0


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
    tracer: NetworkTracer = field(default_factory=NetworkTracer)

    async def check(self, service: ServiceConfig) -> CheckResult:
        started = time.perf_counter()
        try:
            response = await self.client.get(service.url, timeout=service.timeout)
        except httpx.HTTPError as exc:
            return await self._build_error_result(service, started, exc)
        latency_ms = self._elapsed_ms(started)
        if response.status_code == 200:
            return CheckResult(service=service, is_up=True, status_code=200, latency_ms=latency_ms)
        return await self._build_bad_status_result(service, response, latency_ms)

    async def _build_bad_status_result(
        self,
        service: ServiceConfig,
        response: httpx.Response,
        latency_ms: float,
    ) -> CheckResult:
        trace = await self.tracer.trace(service.url)
        return CheckResult(
            service=service,
            is_up=False,
            status_code=response.status_code,
            latency_ms=latency_ms,
            error=f'HTTP {response.status_code}',
            response_body=response.text or None,
            trace=trace,
        )

    async def _build_error_result(
        self,
        service: ServiceConfig,
        started: float,
        exc: httpx.HTTPError,
    ) -> CheckResult:
        latency_ms = self._elapsed_ms(started)
        trace = await self.tracer.trace(service.url)
        detail = str(exc) or type(exc).__name__
        return CheckResult(
            service=service,
            is_up=False,
            status_code=None,
            latency_ms=latency_ms,
            error=f'{type(exc).__name__}: {detail}',
            trace=trace,
        )

    def _elapsed_ms(self, started: float) -> float:
        return round((time.perf_counter() - started) * 1000, 1)
