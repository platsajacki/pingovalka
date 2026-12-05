import pytest

from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

from checker import NetworkTracer
from models import ServiceConfig


@dataclass
class StubTracer(NetworkTracer):
    output: str = '1.|-- 1.1.1.1 0.0% 3 1.0'
    dns_output: tuple[str, ...] = ('A 1.1.1.1',)
    calls: list[str] = field(default_factory=list)

    async def trace(self, url: str) -> str:
        self.calls.append(url)
        return self.output

    async def resolve_dns(self, url: str) -> tuple[str, ...]:
        return self.dns_output


@dataclass
class FakeProcess:
    stdout: bytes = b''
    should_timeout: bool = False
    killed: bool = False

    async def communicate(self) -> tuple[bytes, bytes]:
        if self.should_timeout:
            raise TimeoutError
        return self.stdout, b''

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return 0


@pytest.fixture
def sample_service() -> ServiceConfig:
    return ServiceConfig(name='API', url='https://api.example.com/health', timeout=5.0)


@pytest.fixture
def stub_tracer() -> StubTracer:
    return StubTracer()


@pytest.fixture
def make_async_client() -> Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient]:
    def _factory(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return _factory
