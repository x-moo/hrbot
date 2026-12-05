"""Bot API retry bookkeeping stays private and bounded."""
import inspect
import unittest
from unittest.mock import Mock, call, patch

import requests
from bot import telegram


class TelegramRetryTests(unittest.TestCase):
    @staticmethod
    def flood():
        return Mock(json=Mock(return_value={'ok': False, 'error_code': 429,
            'description': 'retry', 'parameters': {'retry_after': 0}}))

    def test_retry_state_is_not_a_public_argument(self):
        self.assertNotIn('_retried', inspect.signature(telegram.tg_call).parameters)

    def test_success_and_zero_wait_retry_preserve_payload(self):
        success = Mock(json=Mock(return_value={'ok': True, 'result': 42}))
        with patch.object(telegram.requests, 'post', side_effect=[self.flood(), success]) as post, \
                patch.object(telegram.time, 'sleep') as sleep:
            self.assertEqual(telegram.tg_call('test', 'method', {'chat_id': 7}, timeout=15), 42)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0], post.call_args_list[1])
        sleep.assert_called_once_with(0.3)

    def test_retry_exhaustion_and_no_retry_mode(self):
        for retries in (0, 3):
            with self.subTest(retries=retries), \
                    patch.object(telegram.requests, 'post', return_value=self.flood()) as post, \
                    patch.object(telegram.time, 'sleep') as sleep:
                with self.assertRaises(telegram.TgError):
                    telegram.tg_call('test', 'method', tries=retries)
                self.assertEqual(post.call_count, retries + 1)
                self.assertEqual(sleep.call_args_list, [call(0.3)] * retries)

    def test_transport_failure_is_not_generically_retried(self):
        with patch.object(telegram.requests, 'post', side_effect=requests.ConnectionError('offline')) as post, \
                patch.object(telegram.time, 'sleep') as sleep:
            with self.assertRaises(telegram.TgError):
                telegram.tg_call('test', 'method')
        post.assert_called_once()
        sleep.assert_not_called()
