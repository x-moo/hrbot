"""Offline Taraweeh navigation, downloads, and metadata worker integration."""
import threading
import unicodedata
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from bot import app, taraweeh_ui
from bot.commands import command_list
from bot.i18n import language


class ImmediateExecutor:
    def submit(self, function, *args):
        function(*args)


class TaraweehUiTests(unittest.TestCase):
    def setUp(self):
        context = language.set('en')
        self.addCleanup(language.reset, context)
        for name, value in (
            ('_DOWNLOADS', {}), ('_IMAAMS_GENERATIONS', {}),
            ('_IMAAMS_SLOTS', threading.BoundedSemaphore(4)),
        ):
            patcher = patch.object(app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.catalog = Mock()
        self.files = [
            {'name': f'{number:03}-51.mp3', 'title': f'Surat {number}',
             'url': f'https://archive.org/download/MadeenahTaraweeh1410/{number:03}-51.mp3'}
            for number in range(1, 13)
        ]
        self.catalog.files.return_value = self.files
        patcher = patch.object(app, 'taraweeh_catalog', self.catalog)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def callback(data, chat=2, message_id=4):
        return {'id': 'cb', 'data': data, 'message': {
            'message_id': message_id, 'chat': {'id': chat, 'type': 'private'},
        }}

    @staticmethod
    def buttons(markup):
        return [button for row in markup['inline_keyboard'] for button in row]

    def dispatch(self, data):
        with patch.object(app, '_IMAAMS_EXECUTOR', ImmediateExecutor()), \
             patch.object(app, 'tg_call', return_value=True), patch.object(app, '_push') as push:
            app._handle_callback(self.callback(data), Mock(), 'token')
        self.assertTrue(push.called)
        self.assertEqual(push.call_args.kwargs, {'edit_of': 4, 'plain': True})
        return push.call_args.args[2:4]

    def test_command_menu_help_and_inline_entry_reach_mosque_selection(self):
        for code in ('en', 'id'):
            commands = command_list(code)
            self.assertEqual(sum(command['command'] == 'taraweeh' for command in commands), 1)
        self.assertIn('/taraweeh', app.help_text())
        entry = next(button for button in self.buttons(app.menu_markup())
                     if button.get('callback_data') == 'tw:home')
        self.assertEqual(entry['text'], '🌙 Taraweeh')
        with patch.object(app, '_push') as push:
            app._handle_update({'message': {
                'text': '/taraweeh@hrbot', 'chat': {'id': 2},
            }}, Mock(), 'token')
        command_screen = push.call_args.args[2:4]
        callback_screen = self.dispatch('tw:home')
        self.assertEqual(command_screen, callback_screen)
        self.assertIn('Choose a mosque:', command_screen[0])
        self.assertEqual(
            [button['callback_data'] for button in self.buttons(command_screen[1])
             if button.get('callback_data')],
            ['tw:y:makkah:1', 'tw:y:madinah:1', 'c:menu'],
        )
        self.catalog.files.assert_not_called()

    def test_mosque_and_year_screens_never_initialize_or_fetch_metadata(self):
        with patch.object(app, 'taraweeh_catalog', None), \
             patch.object(app, 'TaraweehCatalog') as constructor:
            for data in ('tw:home', 'tw:y:makkah:1', 'tw:y:madinah:4'):
                self.dispatch(data)
        constructor.assert_not_called()

    def test_years_are_newest_first_paginated_and_clamped(self):
        for city, count, absent, first in (
            ('makkah', 39, {1410, 1411}, 1407),
            ('madinah', 37, {1414}, 1410),
        ):
            years = []
            for page in range(1, 5):
                text, markup = self.dispatch(f'tw:y:{city}:{page}')
                self.assertIn(f'{count} Hijri years · Page {page}/4', text)
                selections = [button for button in self.buttons(markup)
                              if button.get('callback_data', '').startswith('tw:f:')]
                self.assertLessEqual(len(selections), 10)
                years.extend(int(button['callback_data'].split(':')[3]) for button in selections)
                self.assertEqual(markup['inline_keyboard'][-1][-1]['callback_data'], 'c:menu')
            self.assertEqual(years, [year for year in range(1447, first - 1, -1)
                                     if year not in absent])
            self.assertIn('Page 4/4', self.dispatch(f'tw:y:{city}:999')[0])
            self.assertIn('Page 1/4', self.dispatch(f'tw:y:{city}:-1')[0])
        self.catalog.files.assert_not_called()

    def test_track_pages_return_to_the_selected_year_page(self):
        text, markup = self.dispatch('tw:f:madinah:1410:2')
        self.catalog.files.assert_called_once_with('MadeenahTaraweeh1410')
        self.assertIn('Madinah · 1410 H', text)
        self.assertIn('12 audio tracks · Page 2/3', text)
        self.assertNotIn('Surat', text)
        rows = [row for row in markup['inline_keyboard']
                if row[0].get('url', '').startswith('https://archive.org/download/')]
        self.assertEqual([row[0]['text'] for row in rows], [f'Surat {n}' for n in range(6, 11)])
        buttons = self.buttons(markup)
        self.assertIn('tw:f:madinah:1410:1', str(buttons))
        self.assertIn('tw:f:madinah:1410:3', str(buttons))
        self.assertEqual([button['callback_data'] for button in markup['inline_keyboard'][-1]],
                         ['tw:y:madinah:4', 'c:menu'])
        self.assertIn('https://archive.org/details/MadeenahTaraweeh1410', str(buttons))
        self.assertIn('Page 4/4', self.dispatch('tw:y:madinah:4')[0])
        self.catalog.files.reset_mock()
        self.dispatch('tw:f:makkah:1437:1')
        self.catalog.files.assert_called_once_with('MakkahTaraweeh1437')

    def test_combined_1441_collection_is_named_and_uses_the_linked_identifier(self):
        for city, identifier in (
            ('makkah', 'MakkahTaraweehTahajjud1441'),
            ('madinah', 'MadeenahTaraweehTahajjud1441'),
        ):
            self.catalog.files.reset_mock()
            _, markup = self.dispatch(f'tw:y:{city}:1')
            entry = next(button for button in self.buttons(markup)
                         if button.get('callback_data') == f'tw:f:{city}:1441:1')
            self.assertIn('Taraweeh + Tahajjud', entry['text'])
            text, _ = self.dispatch(entry['callback_data'])
            self.assertIn('Taraweeh + Tahajjud', text)
            self.catalog.files.assert_called_once_with(identifier)

    def test_collection_keeps_extra_dua_track_and_uses_actual_track_count(self):
        self.catalog.files.return_value = [
            {'name': f'{n:03}-51.mp3', 'title': 'Dua E Qunoot' if n == 115 else f'Surat {n}',
             'url': f'https://archive.org/download/MadeenahTaraweeh1410/{n:03}-51.mp3'}
            for n in range(1, 116)
        ]
        text, markup = self.dispatch('tw:f:madinah:1410:999')
        self.assertIn('115 audio tracks · Page 23/23', text)
        self.assertIn('Dua E Qunoot', str(markup))
        self.assertIn('tw:f:madinah:1410:22', str(markup))
        self.assertNotIn('tw:f:madinah:1410:24', str(markup))

    def test_download_uses_the_displayed_irregular_url_in_the_same_chat(self):
        _, markup = self.dispatch('tw:f:madinah:1410:2')
        data = markup['inline_keyboard'][0][1]['callback_data']
        self.assertTrue(data.startswith('get:'))
        self.assertLessEqual(len(data.encode()), 64)
        self.catalog.files.return_value = []
        self.catalog.files.reset_mock()
        service = Mock()
        service.start.return_value = ('started', True)
        with patch.object(app, 'tg_call', return_value=True), \
             patch.object(app, '_download_service', return_value=service):
            app._handle_callback(self.callback(data), Mock(), 'token')
        self.assertEqual(service.start.call_args.args[:3], ('token', 2, self.files[5]['url']))
        self.assertFalse(service.start.call_args.kwargs['to_self'])
        self.catalog.files.assert_not_called()

    def test_download_rejects_another_chat_and_expired_buttons(self):
        _, markup = self.dispatch('tw:f:madinah:1410:1')
        data = markup['inline_keyboard'][0][1]['callback_data']
        service = Mock()
        with patch.object(app, 'tg_call', return_value=True) as api, \
             patch.object(app, '_download_service', return_value=service):
            app._handle_callback(self.callback(data, chat=3), Mock(), 'token')
            self.assertTrue(api.call_args.args[2]['show_alert'])
            app._DOWNLOADS[data[4:]]['expires'] = 0
            app._handle_callback(self.callback(data), Mock(), 'token')
            self.assertTrue(api.call_args.args[2]['show_alert'])
        service.start.assert_not_called()

    def test_localized_screens_preserve_literal_titles_and_bound_button_labels(self):
        self.catalog.files.return_value = [{
            'name': '001-51.mp3', 'title': 'Latest\x00 May\nDownload 😀' * 100,
            'size': 2 * 1024 * 1024, 'url': self.files[0]['url'],
        }]
        for code, title, years, download in (
            ('en', 'Taraweeh', '⬅️ Years', '⬇️ Download'),
            ('id', 'Tarawih', '⬅️ Daftar tahun', '⬇️ Unduh'),
        ):
            with self.subTest(language=code):
                context = language.set(code)
                try:
                    with patch.object(app, 'tg_call', return_value={'message_id': 4}) as api:
                        app._send_taraweeh('token', 2, 'tw:f:madinah:1410:1', edit_of=4)
                    payload = api.call_args.args[2]
                    self.assertNotIn('parse_mode', payload)
                    self.assertIn(title, payload['text'])
                    self.assertLess(len(payload['text']), 4096)
                    rows = payload['reply_markup']['inline_keyboard']
                    self.assertTrue(rows[0][0]['text'].startswith('Latest'))
                    self.assertIn('May', rows[0][0]['text'])
                    self.assertTrue(rows[0][0]['text'].endswith(' · 2.0 MB'))
                    self.assertEqual(rows[0][1]['text'], download)
                    self.assertEqual(rows[-1][0]['text'], years)
                    for button in self.buttons(payload['reply_markup']):
                        self.assertLessEqual(len(button['text'].encode('utf-16-le')) // 2, 60)
                        self.assertFalse(any(unicodedata.category(char) == 'Cc'
                                             for char in button['text']))
                        if button.get('callback_data'):
                            self.assertLessEqual(len(button['callback_data'].encode()), 64)
                finally:
                    language.reset(context)

    def test_empty_collection_and_error_offer_the_right_return_and_retry(self):
        self.catalog.files.return_value = []
        text, markup = self.dispatch('tw:f:madinah:1410:3')
        self.assertIn('0 audio tracks · Page 1/1', text)
        self.assertIn('No audio is available', text)
        self.assertIn('tw:y:madinah:4', str(markup))
        self.assertFalse(any(button.get('callback_data', '').startswith('get:')
                             for button in self.buttons(markup)))
        self.catalog.files.side_effect = OSError('offline')
        text, markup = self.dispatch('tw:f:madinah:1410:3')
        self.assertIn('temporarily unavailable', text)
        self.assertEqual([[button['callback_data'] for button in row]
                          for row in markup['inline_keyboard']],
                         [['tw:f:madinah:1410:3'], ['tw:y:madinah:4', 'c:menu']])

    def test_slow_fetch_does_not_block_polling_and_retains_the_chat_language(self):
        entered, release = threading.Event(), threading.Event()
        futures = []

        def fetch(_):
            entered.set()
            release.wait(3)
            return []

        self.catalog.files.side_effect = fetch
        with ThreadPoolExecutor(max_workers=1) as executor:
            submit = executor.submit
            with patch.object(executor, 'submit', side_effect=lambda *args: futures.append(submit(*args))), \
                 patch.object(app, '_IMAAMS_EXECUTOR', executor), \
                 patch.object(app, 'tg_call', return_value=True) as api, \
                 patch.object(app, '_push') as push:
                context = language.set('id')
                try:
                    app._handle_callback(self.callback('tw:f:madinah:1410:1'), Mock(), 'token')
                    self.assertTrue(entered.wait(1))
                    self.assertFalse(push.called)
                    self.assertEqual(api.call_args.args[1], 'answerCallbackQuery')
                finally:
                    language.reset(context)
                    release.set()
                futures[0].result(timeout=2)
                self.assertIn('Belum ada audio', push.call_args.args[2])
                self.assertIn('Tarawih', push.call_args.args[2])

    def test_navigation_discards_queued_results_across_both_catalogs(self):
        db = Mock()
        db.stats.return_value = ((1, 1, 2026, 2026), {})
        for target in ('tw:home', 'tw:y:madinah:4', 'c:menu', 'c:help', 'im:list:1', 'lang:id'):
            with self.subTest(target=target):
                pending = []
                executor = Mock()
                executor.submit.side_effect = lambda *args: pending.append(args)
                with patch.object(app, '_IMAAMS_EXECUTOR', executor), \
                     patch.object(app, 'tg_call', return_value=True), \
                     patch.object(app, '_configure_menu'), patch.object(app, 'preferences'), \
                     patch.object(app, '_push') as push:
                    app._handle_callback(self.callback('tw:f:madinah:1410:2'), db, 'token')
                    self.assertEqual(len(pending), 1)
                    app._handle_callback(self.callback(target), db, 'token')
                    self.assertEqual(push.call_count, 1)
                    pending[0][0](*pending[0][1:])
                    self.assertEqual(push.call_count, 1)
        self.catalog.files.assert_not_called()

    def test_in_flight_fetch_cannot_overwrite_the_newer_year_screen(self):
        entered, release = threading.Event(), threading.Event()
        futures = []

        def fetch(_):
            entered.set()
            release.wait(3)
            return self.files

        self.catalog.files.side_effect = fetch
        with ThreadPoolExecutor(max_workers=1) as executor:
            submit = executor.submit
            with patch.object(executor, 'submit', side_effect=lambda *args: futures.append(submit(*args))), \
                 patch.object(app, '_IMAAMS_EXECUTOR', executor), \
                 patch.object(app, 'tg_call', return_value=True), patch.object(app, '_push') as push:
                try:
                    app._handle_callback(self.callback('tw:f:madinah:1410:1'), Mock(), 'token')
                    self.assertTrue(entered.wait(1))
                    app._handle_callback(self.callback('tw:y:madinah:4'), Mock(), 'token')
                    self.assertIn('Choose a Hijri year', push.call_args.args[2])
                finally:
                    release.set()
                futures[0].result(timeout=2)
                self.assertEqual(push.call_count, 1)

    def test_queue_capacity_is_shared_and_busy_screen_preserves_selection(self):
        pending = []
        executor = Mock()
        executor.submit.side_effect = lambda *args: pending.append(args)
        slots = threading.BoundedSemaphore(1)
        with patch.object(app, '_IMAAMS_EXECUTOR', executor), \
             patch.object(app, '_IMAAMS_SLOTS', slots), \
             patch.object(app, '_send_imaams') as send_imaams, patch.object(app, '_push') as push:
            app._queue_imaams('token', 2, 'im:r:0:1', 5)
            app._queue_taraweeh('token', 2, 'tw:f:madinah:1410:2', 4)
            self.assertEqual(len(pending), 1)
            self.assertIn('busy', push.call_args.args[2])
            self.assertIn('tw:f:madinah:1410:2', str(push.call_args))
            self.assertIn('tw:y:madinah:4', str(push.call_args))
            pending[0][0](*pending[0][1:])
            send_imaams.assert_called_once()
            self.assertTrue(slots.acquire(blocking=False))
            slots.release()

    def test_submit_and_worker_failures_release_the_shared_slot(self):
        for submit_error in (False, True):
            with self.subTest(submit_error=submit_error):
                executor = Mock() if submit_error else ImmediateExecutor()
                if submit_error:
                    executor.submit.side_effect = RuntimeError('executor closed')
                slots = threading.BoundedSemaphore(1)
                with patch.object(app, '_IMAAMS_EXECUTOR', executor), \
                     patch.object(app, '_IMAAMS_SLOTS', slots), patch.object(app, '_push'), \
                     patch.object(app, '_send_taraweeh', side_effect=RuntimeError('send failed')):
                    app._queue_taraweeh('token', 2, 'tw:f:madinah:1410:1', 4)
                self.assertTrue(slots.acquire(blocking=False))
                slots.release()

    def test_malformed_missing_and_noop_selections_never_fetch_metadata(self):
        with patch.object(app, '_IMAAMS_EXECUTOR', ImmediateExecutor()), \
             patch.object(app, 'tg_call', return_value=True), patch.object(app, '_push'):
            for data in ('tw:f:makkah:1410:1', 'tw:f:madinah:1414:1', 'tw:f:other:1447:1',
                         'tw:f:makkah:x:y', 'tw:y:other:1', 'tw:y:makkah:bad',
                         'tw:unknown', 'tw:x'):
                app._handle_callback(self.callback(data), Mock(), 'token')
        self.catalog.files.assert_not_called()


if __name__ == '__main__':
    unittest.main()
