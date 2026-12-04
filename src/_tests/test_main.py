import logging
import sys

from main import LOG_FORMAT, TokenMaskingFormatter


class TestTokenMaskingFormatter:
    def test_masks_secret_in_message_and_args(self) -> None:
        formatter = TokenMaskingFormatter(LOG_FORMAT, '123:SECRET_TOKEN')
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
        formatter = TokenMaskingFormatter(LOG_FORMAT, '123:SECRET_TOKEN')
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
