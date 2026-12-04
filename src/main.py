import asyncio
import logging
import signal
from pathlib import Path

import httpx

from checker import ServiceChecker
from config import ConfigLoader
from models import AppConfig
from monitor import Monitor
from notifier import TelegramNotifier
from storage import StateStorage

logger = logging.getLogger(__name__)


class AppRunner:
    def run(self) -> None:
        logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
        logging.getLogger('httpx').setLevel(logging.WARNING)
        config = ConfigLoader().load()
        asyncio.run(self._run_async(config))

    async def _run_async(self, config: AppConfig) -> None:
        storage = StateStorage(db_path=Path(config.db_path))
        storage.init()
        stop_event = asyncio.Event()
        self._register_signals(stop_event)
        async with httpx.AsyncClient(follow_redirects=True) as client:
            monitor = self._build_monitor(config, client, storage)
            logger.info('Monitoring %d services every %ds', len(config.services), config.check_interval_seconds)
            await monitor.run_forever(stop_event)

    def _build_monitor(self, config: AppConfig, client: httpx.AsyncClient, storage: StateStorage) -> Monitor:
        checker = ServiceChecker(client=client, retries=config.request_retries)
        notifier = TelegramNotifier(client=client, bot_token=config.telegram_bot_token, chat_id=config.telegram_chat_id)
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
