import html
import re
from dataclasses import dataclass
from datetime import timedelta

import httpx

from models import CheckResult

TELEGRAM_API_BASE = 'https://api.telegram.org'
MAX_CAPTION_LENGTH = 1000
DEFAULT_NOTIFY_TIMEOUT = 10.0


@dataclass
class TelegramNotifier:
    client: httpx.AsyncClient
    bot_token: str
    chat_id: str
    timeout: float = DEFAULT_NOTIFY_TIMEOUT

    async def notify_down(self, result: CheckResult) -> None:
        caption = self.format_down_caption(result)
        report = self.build_trace_file(result)
        filename = self._build_filename(result.service.name)
        await self._send_document(caption, filename, report)

    async def notify_up(self, result: CheckResult, downtime: timedelta) -> None:
        text = self.format_up(result, downtime)
        await self._send_message(text)

    async def notify_added(self, result: CheckResult) -> None:
        text = self.format_added(result)
        await self._send_message(text)

    def format_down_caption(self, result: CheckResult) -> str:
        text = '\n'.join([
            f'🔴 <b>DOWN: {html.escape(result.service.name)}</b>',
            f'URL: {html.escape(result.service.url)}',
            f'Ошибка: {html.escape(result.error or "unknown error")}',
            f'Время ответа: {self.format_latency(result.latency_ms)}',
        ])
        if len(text) <= MAX_CAPTION_LENGTH:
            return text
        return f'{text[:MAX_CAPTION_LENGTH - 3]}...'

    def build_trace_file(self, result: CheckResult) -> str:
        sections = [
            f'Service: {result.service.name}',
            f'URL: {result.service.url}',
            f'Status: {result.status_code}',
            f'Error: {result.error or "unknown error"}',
            f'Latency: {self.format_latency(result.latency_ms)}',
        ]
        if result.checked_at is not None:
            sections.insert(0, f'Timestamp: {result.checked_at.isoformat()}')
        if result.trace:
            sections.append(f'\n=== TRACE ===\n{result.trace}')
        if result.response_body:
            sections.append(f'\n=== RESPONSE BODY ===\n{result.response_body}')
        return '\n'.join(sections)

    def format_up(self, result: CheckResult, downtime: timedelta) -> str:
        duration = self.format_duration(downtime)
        return '\n'.join([
            f'🟢 <b>UP: {html.escape(result.service.name)}</b>',
            f'URL: {html.escape(result.service.url)}',
            f'Время ответа: {self.format_latency(result.latency_ms)}',
            f'Лежал: {duration}',
        ])

    def format_added(self, result: CheckResult) -> str:
        return '\n'.join([
            f'🆕 <b>Добавлен: {html.escape(result.service.name)}</b>',
            f'URL: {html.escape(result.service.url)}',
            f'Время ответа: {self.format_latency(result.latency_ms)}',
        ])

    def format_latency(self, latency_ms: float) -> str:
        if latency_ms >= 1000:
            return f'{latency_ms / 1000:.1f} с'
        return f'{latency_ms:.0f} ms'

    def format_duration(self, duration: timedelta) -> str:
        total_seconds = max(int(duration.total_seconds()), 0)
        days, rem = divmod(total_seconds, 86400)
        hours, rem = divmod(rem, 3600)
        minutes, seconds = divmod(rem, 60)
        parts = [(days, 'д'), (hours, 'ч'), (minutes, 'м'), (seconds, 'с')]
        non_zero = [f'{value}{unit}' for value, unit in parts if value > 0]
        return ' '.join(non_zero) if non_zero else '0с'

    def _build_filename(self, service_name: str) -> str:
        slug = re.sub(r'[^a-zA-Z0-9_-]+', '_', service_name).strip('_').lower()
        return f'trace_{slug or "service"}.txt'

    async def _send_message(self, text: str) -> None:
        url = f'{TELEGRAM_API_BASE}/bot{self.bot_token}/sendMessage'
        payload = {
            'chat_id': self.chat_id,
            'text': text,
            'parse_mode': 'HTML',
            'disable_web_page_preview': True,
        }
        response = await self.client.post(url, json=payload, timeout=self.timeout)
        response.raise_for_status()

    async def _send_document(self, caption: str, filename: str, content: str) -> None:
        url = f'{TELEGRAM_API_BASE}/bot{self.bot_token}/sendDocument'
        data = {'chat_id': self.chat_id, 'caption': caption, 'parse_mode': 'HTML'}
        files = {'document': (filename, content.encode('utf-8'), 'text/plain')}
        response = await self.client.post(url, data=data, files=files, timeout=self.timeout)
        response.raise_for_status()
