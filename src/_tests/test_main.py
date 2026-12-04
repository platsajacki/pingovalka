import logging
import sys

from main import LOG_FORMAT, AppRunner, TokenMaskingFormatter
from models import AppConfig, ServiceConfig


class TestTokenMaskingFormatter:
    def test_masks_secret_in_message_and_args(self) -> None:
        formatter = TokenMaskingFormatter(LOG_FORMAT, ('123:SECRET_TOKEN',))
        record = logging.LogRecord(
            name='test',
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg='Failed request to https://api.telegram.org/bot%s/sendMessage',
            args=('123:SECRET_TOKEN',),
            exc_info=None,
        )
        rendered = formatter.format(record)
        assert '123:SECRET_TOKEN' not in rendered
        assert 'bot***/sendMessage' in rendered

    def test_masks_secret_in_exception_traceback(self) -> None:
        formatter = TokenMaskingFormatter(LOG_FORMAT, ('123:SECRET_TOKEN',))
        try:
            raise RuntimeError('POST https://api.telegram.org/bot123:SECRET_TOKEN/sendDocument')
        except RuntimeError:
            exc_info = sys.exc_info()
        record = logging.LogRecord(
            name='test',
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg='boom',
            args=(),
            exc_info=exc_info,
        )
        rendered = formatter.format(record)
        assert '123:SECRET_TOKEN' not in rendered
        assert 'bot***/sendDocument' in rendered

    def test_masks_proxy_url_and_password(self) -> None:
        config = AppConfig(
            telegram_bot_token='123:TOK',
            telegram_chat_id='42',
            telegram_proxy='socks5://alice:s3cr3t@proxy.example:1080',
            check_interval_seconds=60,
            request_timeout_seconds=10.0,
            request_retries=1,
            db_path='test.db',
            services_config_path='services.toml',
            services=(ServiceConfig(name='A', url='https://a.test', timeout=5.0),),
        )
        secrets = AppRunner()._collect_secrets(config)
        formatter = TokenMaskingFormatter(LOG_FORMAT, secrets)
        record = logging.LogRecord(
            name='test',
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg='proxy=socks5://alice:s3cr3t@proxy.example:1080 pwd=s3cr3t',
            args=(),
            exc_info=None,
        )
        rendered = formatter.format(record)
        assert 's3cr3t' not in rendered
        assert 'alice' not in rendered
