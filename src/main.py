import asyncio
import logging
import signal
from pathlib import Path
from urllib.parse import urlparse

import httpx

from checker import ServiceChecker
from config import ConfigLoader
from models import AppConfig
from monitor import Monitor
from notifier import TelegramNotifier
from storage import StateStorage

LOG_FORMAT = '%(asctime)s %(levelname)s %(name)s: %(message)s'

logger = logging.getLogger(__name__)


class TokenMaskingFormatter(logging.Formatter):
    def __init__(self, fmt: str, secrets: tuple[str, ...]) -> None:
        super().__init__(fmt)
        self._secrets = tuple(secret for secret in secrets if secret)

    def format(self, record: logging.LogRecord) -> str:
        rendered = super().format(record)
        for secret in self._secrets:
            rendered = rendered.replace(secret, '***')
        return rendered


class AppRunner:
    def run(self) -> None:
        config = ConfigLoader().load()
        self._configure_logging(self._collect_secrets(config))
        asyncio.run(self._run_async(config))

    def _collect_secrets(self, config: AppConfig) -> tuple[str, ...]:
        secrets = [config.telegram_bot_token]
        if config.telegram_proxy:
            secrets.append(config.telegram_proxy)
            password = urlparse(config.telegram_proxy).password
            if password:
                secrets.append(password)
        return tuple(secrets)

    def _configure_logging(self, secrets: tuple[str, ...]) -> None:
        handler = logging.StreamHandler()
        handler.setFormatter(TokenMaskingFormatter(LOG_FORMAT, secrets))
        root = logging.getLogger()
        root.handlers.clear()
        root.addHandler(handler)
        root.setLevel(logging.INFO)
        logging.getLogger('httpx').setLevel(logging.WARNING)

    async def _run_async(self, config: AppConfig) -> None:
        storage = StateStorage(db_path=Path(config.db_path))
        storage.init()
        stop_event = asyncio.Event()
        self._register_signals(stop_event)
        async with (
            httpx.AsyncClient(follow_redirects=True) as check_client,
            httpx.AsyncClient(proxy=config.telegram_proxy) as telegram_client,
        ):
            monitor = self._build_monitor(config, check_client, telegram_client, storage)
            logger.info('Monitoring %d services every %ds', len(config.services), config.check_interval_seconds)
            await monitor.run_forever(stop_event)

    def _build_monitor(
        self,
        config: AppConfig,
        check_client: httpx.AsyncClient,
        telegram_client: httpx.AsyncClient,
        storage: StateStorage,
    ) -> Monitor:
        checker = ServiceChecker(client=check_client, retries=config.request_retries)
        notifier = TelegramNotifier(
            client=telegram_client,
            bot_token=config.telegram_bot_token,
            chat_id=config.telegram_chat_id,
        )
        return Monitor(
            services=config.services,
            checker=checker,
            storage=storage,
            notifier=notifier,
            interval_seconds=config.check_interval_seconds,
        )

    def _register_signals(self, stop_event: asyncio.Event) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop_event.set)


if __name__ == '__main__':
    AppRunner().run()
