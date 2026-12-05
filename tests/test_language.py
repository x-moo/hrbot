"""Language selection persists and changes menu output per chat."""
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
(ROOT / '.cache').mkdir(exist_ok=True)


class LanguageTests(unittest.TestCase):
    def test_translation_protects_links_and_commands(self):
        from bot.i18n import language, translate
        context = language.set('id')
        try:
            self.assertEqual(translate('Latest [Latest.mp3](https://example/Latest.mp3) `/search`'),
                             'Terbaru [Latest.mp3](https://example/Latest.mp3) `/search`')
        finally:
            language.reset(context)

    def test_translation_keeps_spaces_before_numeric_values(self):
        from bot.i18n import language, translate
        context = language.set('id')
        try:
            self.assertEqual(translate('page 1/2'), 'halaman 1/2')
            self.assertEqual(translate('No media found for 2026-11-27.'),
                             'Tidak ada media untuk 2026-11-27.')
            self.assertEqual(translate('No data for 2026.'),
                             'Tidak ada data untuk 2026.')
            self.assertEqual(translate('100 URLs across 1 year'),
                             '100 URL dalam 1 tahun')
        finally:
            language.reset(context)

    def test_connections_close_when_schema_read_write_or_commit_fails(self):
        from bot.i18n import Preferences
        connect = sqlite3.connect
        cases = (
            ('schema', sqlite3.SQLITE_CREATE_TABLE, 'languages', lambda store: store.get(1)),
            ('read', sqlite3.SQLITE_SELECT, None, lambda store: store.get(1)),
            ('write', sqlite3.SQLITE_INSERT, 'languages', lambda store: store.set(1, 'en')),
            ('commit', sqlite3.SQLITE_TRANSACTION, 'COMMIT', lambda store: store.set(1, 'en')),
        )
        with tempfile.TemporaryDirectory(dir=ROOT / '.cache') as directory:
            for name, denied, argument, operation in cases:
                with self.subTest(path=name):
                    connections = []

                    def open_db(path):
                        db = connect(path)
                        connections.append(db)
                        db.set_authorizer(lambda action, arg1, *_:
                                          sqlite3.SQLITE_DENY
                                          if action == denied and arg1 == argument
                                          else sqlite3.SQLITE_OK)
                        return db

                    store = Preferences(Path(directory) / f'{name}.db')
                    with patch('bot.i18n.sqlite3.connect', side_effect=open_db):
                        with self.assertRaises(sqlite3.DatabaseError):
                            operation(store)
                    self.assertEqual(len(connections), 1)
                    try:
                        with self.assertRaisesRegex(sqlite3.ProgrammingError, 'closed'):
                            _ = connections[0].in_transaction
                    finally:
                        connections[0].close()

    def test_connections_close_on_success_and_failed_commits_do_not_persist(self):
        from bot.i18n import Preferences
        connect = sqlite3.connect
        with tempfile.TemporaryDirectory(dir=ROOT / '.cache') as directory:
            store = Preferences(Path(directory) / 'preferences.db')
            store.set(1, 'id')
            connections = []

            def open_db(path):
                db = connect(path)
                connections.append(db)
                return db

            with patch('bot.i18n.sqlite3.connect', side_effect=open_db):
                self.assertEqual(store.get(1), 'id')
                store.set(1, 'en')
            self.assertEqual(len(connections), 2)
            for db in connections:
                with self.assertRaisesRegex(sqlite3.ProgrammingError, 'closed'):
                    db.execute('SELECT 1')

            def reject_commit(path):
                db = open_db(path)
                db.set_authorizer(lambda action, arg1, *_:
                                  sqlite3.SQLITE_DENY
                                  if action == sqlite3.SQLITE_TRANSACTION and arg1 == 'COMMIT'
                                  else sqlite3.SQLITE_OK)
                return db

            with patch('bot.i18n.sqlite3.connect', side_effect=reject_commit):
                with self.assertRaises(sqlite3.DatabaseError):
                    store.set(1, 'id')
            self.assertEqual(Preferences(store.path).get(1), 'en')

    def test_translation_reuses_precomputed_rules_for_both_languages(self):
        from bot import i18n
        original = list(i18n.PHRASES)
        for code, expected in (
                ('id', 'Terbaru · Tarawih + Tahajud · Statistik arsip'),
                ('en', 'Latest · Taraweeh + Tahajjud · Archive statistics')):
            with self.subTest(language=code):
                context = i18n.language.set(code)
                try:
                    with patch.object(i18n, 'PHRASES', (('Latest', 'Terbaru'),)):
                        self.assertEqual(i18n.translate(
                            'Latest · Tarawih + Tahajud · Archive statistics'), expected)
                finally:
                    i18n.language.reset(context)
        self.assertEqual(i18n.PHRASES, original)

    def test_precomputed_rules_are_immutable_and_keep_collision_order(self):
        from bot import i18n
        with self.assertRaises(TypeError):
            i18n._TRANSLATION_RULES['en'] = None
        for code in ('en', 'id'):
            with self.subTest(language=code):
                _, pairs = i18n._TRANSLATION_RULES[code]
                with self.assertRaises(TypeError):
                    pairs['Latest'] = 'changed'
                context = i18n.language.set(code)
                try:
                    self.assertEqual(i18n.translate('hasil tahun Tahun'),
                                     'result(s) years Year' if code == 'en'
                                     else 'hasil tahun Tahun')
                    self.assertEqual(i18n.translate('Taraweeh + Tahajjud Taraweeh yearbook'),
                                     'Taraweeh + Tahajjud Taraweeh yearbook' if code == 'en'
                                     else 'Tarawih + Tahajud Tarawih yearbook')
                finally:
                    i18n.language.reset(context)

    def test_translation_keeps_literal_spans_and_contexts_isolated(self):
        from contextvars import Context
        from concurrent.futures import ThreadPoolExecutor
        from bot.i18n import language, translate
        literal = ('https://example.invalid/Latest?May=Download '
                   '`Latest May Download` [Latest May Download](https://example.invalid/Latest)')

        def translated(code):
            language.set(code)
            return translate('Latest · ' + literal)

        context = language.set('id')
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(Context().run, translated, code) for code in ('en', 'id')]
                self.assertEqual([future.result(timeout=2) for future in futures],
                                 ['Latest · ' + literal, 'Terbaru · ' + literal])
            self.assertEqual(language.get(), 'id')
            self.assertIsNone(translate(None))
        finally:
            language.reset(context)

    def test_download_actions_use_normal_translation_without_composite_labels(self):
        from bot.i18n import language, localize_markup
        markup = {'inline_keyboard': [[
            {'text': 'Status · Download', 'callback_data': 'get:123'},
            {'text': '⬇️ Download', 'callback_data': 'get:456'},
        ]]}
        context = language.set('id')
        try:
            self.assertEqual(localize_markup(markup), {'inline_keyboard': [[
                {'text': 'Lihat status · Unduh', 'callback_data': 'get:123'},
                {'text': '⬇️ Unduh', 'callback_data': 'get:456'},
            ]]})
            self.assertEqual(markup['inline_keyboard'][0][0]['text'], 'Status · Download')
        finally:
            language.reset(context)

    def test_selection_survives_reopening(self):
        from bot.i18n import Preferences
        with tempfile.TemporaryDirectory(dir=ROOT / '.cache') as directory:
            path = Path(directory) / 'preferences.db'
            store = Preferences(path)
            self.assertEqual(store.get(1), 'id')
            store.set(1, 'en')
            self.assertEqual(Preferences(path).get(1), 'en')
            self.assertEqual(store.get(2), 'id')
            with self.assertRaises(ValueError):
                store.set(1, 'xx')

    def test_language_callback_updates_menu(self):
        from bot import app
        from bot.i18n import Preferences
        with tempfile.TemporaryDirectory(dir=ROOT / '.cache') as directory:
            store = Preferences(Path(directory) / 'preferences.db')
            db = unittest.mock.Mock()
            db.stats.return_value = ((1, 1, 2026, 2026), {})
            calls = []
            def call(token, method, payload, **kwargs):
                calls.append((method, payload))
                if method == 'getMyCommands':
                    from bot.commands import command_list
                    return command_list(store.get(1))
                return {'message_id': 5}
            with patch.object(app, 'preferences', store), patch.object(app, 'tg_call', call):
                app.handle_update({'callback_query': {'id': 'cb', 'data': 'lang:en',
                    'message': {'chat': {'id': 1}, 'message_id': 5}}}, db, 'test')
            self.assertEqual(store.get(1), 'en')
            screen = [payload for method, payload in calls if method == 'editMessageText'][-1]
            self.assertIn('Choose a menu', screen['text'])
            self.assertIn('🌐 Language', str(screen['reply_markup']))
            calls.clear()
            with patch.object(app, 'preferences', store), patch.object(app, 'tg_call', call):
                app.handle_update({'callback_query': {'id': 'cb2', 'data': 'lang:id',
                    'message': {'chat': {'id': 1}, 'message_id': 5}}}, db, 'test')
            screen = [payload for method, payload in calls if method == 'editMessageText'][-1]
            self.assertIn('Pilih menu', screen['text'])
            self.assertIn('🌐 Bahasa', str(screen['reply_markup']))
