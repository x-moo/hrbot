"""Chat ownership, expiration and immutable download snapshots."""
import unittest
from unittest.mock import Mock, patch

from bot import app
from bot.i18n import language


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(app, '_DOWNLOADS', {}))
        context = language.set('en')
        self.addCleanup(language.reset, context)
        self.row = {'url': 'https://media.example/original.mp3', 'fname': 'original.mp3',
                    'post': 'https://archive.example/post'}

    def test_snapshot_has_one_url_and_does_not_follow_caller_mutation(self):
        key = app._remember_downloads([self.row], 7)[0]
        self.row['url'] = 'https://media.example/changed.mp3'
        self.assertNotIn('url', app._DOWNLOADS[key])
        self.assertEqual(app._DOWNLOADS[key]['row']['url'],
                         'https://media.example/original.mp3')

    def test_all_snapshot_callbacks_enforce_chat_and_expiry(self):
        for prefix in ('item:', 'detail:', 'list:', 'yt:', 'get:'):
            for chat, expired in ((8, False), (7, True)):
                with self.subTest(prefix=prefix, chat=chat, expired=expired):
                    key = app._remember_downloads([self.row], 7)[0]
                    if expired:
                        app._DOWNLOADS[key]['expires'] = 0
                    service = Mock()
                    with patch.object(app, '_download_service', return_value=service), \
                            patch.object(app, 'tg_call') as api, patch.object(app, '_push') as push:
                        app._handle_callback({'id': 'tap', 'data': prefix + key,
                            'message': {'message_id': 3, 'chat': {'id': chat}}}, Mock(), 'test')
                    service.start.assert_not_called()
                    push.assert_not_called()
                    payload = api.call_args.args[2]
                    self.assertTrue(payload['show_alert'])
                    self.assertIn('expired', payload['text'])

    def test_retired_latest_callback_is_not_an_alias(self):
        with patch.object(app, '_screen_latest') as latest, patch.object(app, 'tg_call'):
            app._handle_callback({'id': 'tap', 'data': 'c:latest:refresh',
                'message': {'message_id': 3, 'chat': {'id': 7}}}, Mock(), 'test')
        latest.assert_not_called()
