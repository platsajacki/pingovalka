import pytest

from models import CheckResult, ServiceConfig


@pytest.fixture
def down_result(sample_service: ServiceConfig) -> CheckResult:
    return CheckResult(
        service=sample_service,
        is_up=False,
        status_code=502,
        latency_ms=123.4,
        error='HTTP 502',
        response_body='<html>Bad Gateway</html>',
        trace='1.|-- 1.1.1.1 0.0% 3 1.0',
    )


@pytest.fixture
def up_result(sample_service: ServiceConfig) -> CheckResult:
    return CheckResult(
        service=sample_service,
        is_up=True,
        status_code=200,
        latency_ms=42.5,
    )
