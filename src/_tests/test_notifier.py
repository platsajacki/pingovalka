import pytest

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx

from models import CheckResult, ServiceConfig
from notifier import TelegramNotifier


class TestTelegramNotifier:
    async def test_notify_down_sends_document_with_caption_and_trace(
        self,
        down_result: CheckResult,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
    ) -> None:
        captured: list[httpx.Request] = []
        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={'ok': True})
        async with make_async_client(handler) as client:
            notifier = TelegramNotifier(client=client, bot_token='tok', chat_id='42')
            await notifier.notify_down(down_result)
        assert len(captured) == 1
        assert str(captured[0].url) == 'https://api.telegram.org/bottok/sendDocument'
        body = captured[0].content.decode('utf-8', errors='replace')
        assert 'trace_api.txt' in body
        assert 'DOWN: API' in body
        assert '=== TRACE ===' in body
        assert '1.|-- 1.1.1.1 0.0% 3 1.0' in body
        assert '<html>Bad Gateway</html>' in body

    async def test_notify_up_sends_message_with_downtime(
        self,
        up_result: CheckResult,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
    ) -> None:
        captured: list[httpx.Request] = []
        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={'ok': True})
        async with make_async_client(handler) as client:
            notifier = TelegramNotifier(client=client, bot_token='tok', chat_id='42')
            await notifier.notify_up(up_result, timedelta(hours=1, minutes=5, seconds=3))
        assert len(captured) == 1
        assert str(captured[0].url) == 'https://api.telegram.org/bottok/sendMessage'
        payload = json.loads(captured[0].content)
        assert payload['chat_id'] == '42'
        assert payload['parse_mode'] == 'HTML'
        assert payload['disable_web_page_preview'] is True
        assert 'UP: API' in payload['text']
        assert 'Лежал: 1ч 5м 3с' in payload['text']

    async def test_notify_added_sends_message(
        self,
        up_result: CheckResult,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
    ) -> None:
        captured: list[httpx.Request] = []
        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, json={'ok': True})
        async with make_async_client(handler) as client:
            notifier = TelegramNotifier(client=client, bot_token='tok', chat_id='42')
            await notifier.notify_added(up_result)
        assert len(captured) == 1
        assert str(captured[0].url) == 'https://api.telegram.org/bottok/sendMessage'
        payload = json.loads(captured[0].content)
        assert 'Добавлен: API' in payload['text']
        assert '42 ms' in payload['text']

    def test_build_trace_file_includes_timestamp_and_formatted_latency(self, sample_service: ServiceConfig) -> None:
        checked_at = datetime(2026, 12, 4, 16, 49, tzinfo=UTC)
        result = CheckResult(
            service=sample_service,
            is_up=False,
            status_code=502,
            latency_ms=10012.6,
            error='HTTP 502',
            response_headers=(('server', 'nginx'), ('cf-ray', '123')),
            redirects=('301 https://api.example.com/old',),
            request_trace=('+0.0 ms connection.connect_tcp.started (api.example.com:443)',),
            attempts=('#1: HTTP 502 (500 ms)', '#2: HTTP 502 (10013 ms)'),
            dns_records=('A 158.160.215.66',),
            trace='hop 1',
            checked_at=checked_at,
        )
        notifier = TelegramNotifier(client=httpx.AsyncClient(), bot_token='t', chat_id='1')
        report = notifier.build_trace_file(result)
        assert f'Timestamp: {checked_at.isoformat()}' in report
        assert 'Latency: 10.0 с' in report
        assert '=== ATTEMPTS ===\n#1: HTTP 502 (500 ms)\n#2: HTTP 502 (10013 ms)' in report
        assert '=== DNS ===\nA 158.160.215.66' in report
        assert '=== REQUEST TRACE ===\n+0.0 ms connection.connect_tcp.started (api.example.com:443)' in report
        assert '=== REDIRECTS ===\n301 https://api.example.com/old' in report
        assert '=== RESPONSE HEADERS ===\nserver: nginx\ncf-ray: 123' in report

    def test_caption_truncation_preserves_valid_html_under_telegram_limit(self) -> None:
        service = ServiceConfig(name='<' * 200, url='https://a.test/' + ('&' * 400), timeout=5.0)
        result = CheckResult(service=service, is_up=False, status_code=500, latency_ms=10.0, error='>' * 500)
        notifier = TelegramNotifier(client=httpx.AsyncClient(), bot_token='t', chat_id='1')
        caption = notifier.format_down_caption(result)
        assert len(caption) <= 1024
        assert caption.count('<b>') == 1
        assert caption.count('</b>') == 1
        assert '&lt;...' in caption
        assert '&gt;...' in caption

    @pytest.mark.parametrize(
        ('latency_ms', 'expected'),
        [
            (42.5, '42 ms'),
            (530.8, '531 ms'),
            (1000.0, '1.0 с'),
            (10012.6, '10.0 с'),
        ],
    )
    def test_format_latency(self, latency_ms: float, expected: str) -> None:
        notifier = TelegramNotifier(client=httpx.AsyncClient(), bot_token='t', chat_id='1')
        assert notifier.format_latency(latency_ms) == expected

    def test_escapes_html_in_caption(self) -> None:
        service = ServiceConfig(name='<Prod & API>', url='https://a.test/?a=1&b=2', timeout=5.0)
        result = CheckResult(service=service, is_up=False, status_code=500, latency_ms=10.0, error='<err>')
        notifier = TelegramNotifier(client=httpx.AsyncClient(), bot_token='t', chat_id='1')
        caption = notifier.format_down_caption(result)
        assert '&lt;Prod &amp; API&gt;' in caption
        assert '&lt;err&gt;' in caption

    @pytest.mark.parametrize(
        ('duration', 'expected'),
        [
            (timedelta(seconds=0), '0с'),
            (timedelta(seconds=45), '45с'),
            (timedelta(minutes=7, seconds=30), '7м 30с'),
            (timedelta(days=1, hours=2, seconds=5), '1д 2ч 5с'),
        ],
    )
    def test_format_duration(self, duration: timedelta, expected: str) -> None:
        notifier = TelegramNotifier(client=httpx.AsyncClient(), bot_token='t', chat_id='1')
        assert notifier.format_duration(duration) == expected

    async def test_raises_on_telegram_http_error(
        self,
        up_result: CheckResult,
        make_async_client: Callable[[Callable[[httpx.Request], httpx.Response]], httpx.AsyncClient],
    ) -> None:
        async with make_async_client(lambda _: httpx.Response(401, text='Unauthorized')) as client:
            notifier = TelegramNotifier(client=client, bot_token='bad', chat_id='42')
            with pytest.raises(httpx.HTTPStatusError):
                await notifier.notify_up(up_result, timedelta(seconds=10))
