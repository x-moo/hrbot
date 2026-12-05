"""Pure catalog presentation boundaries shared by both audio catalogs."""
from copy import deepcopy
import unicodedata
import unittest
from unittest.mock import Mock

from bot import imaams_ui, taraweeh_ui, ui
from bot.i18n import language, localize_markup


class CatalogPresentationTests(unittest.TestCase):
    def test_page_bounds_clamp_empty_first_and_last_pages_at_both_page_sizes(self):
        self.assertTrue(callable(getattr(ui, 'page_bounds', None)))
        cases = (
            (0, 999, 5, (1, 1, 0)),
            (12, -1, 5, (1, 3, 0)),
            (12, 2, 5, (2, 3, 5)),
            (12, 999, 5, (3, 3, 10)),
            (10, 2, 5, (2, 2, 5)),
            (39, -1, 10, (1, 4, 0)),
            (39, 999, 10, (4, 4, 30)),
            (20, 999, 10, (2, 2, 10)),
        )
        for total, requested, size, expected in cases:
            with self.subTest(total=total, requested=requested, size=size):
                self.assertEqual(ui.page_bounds(total, requested, size), expected)

    def test_navigation_keeps_catalog_prefixes_noops_and_localized_edges(self):
        self.assertTrue(callable(getattr(ui, 'page_navigation', None)))
        for code, back, next_ in (('en', '⬅️ Back', 'Next ➡️'),
                                  ('id', '⬅️ Kembali', 'Lanjut ➡️')):
            context = language.set(code)
            try:
                for prefix, noop in (('im:list', 'im:x'), ('im:r:7', 'im:x'),
                                     ('tw:y:madinah', 'tw:x'),
                                     ('tw:f:madinah:1410', 'tw:x')):
                    for page, pages in ((1, 1), (1, 3), (2, 3), (3, 3)):
                        with self.subTest(language=code, prefix=prefix, page=page, pages=pages):
                            expected = []
                            if page > 1:
                                expected.append({'text': back, 'callback_data': f'{prefix}:{page - 1}'})
                            expected.append({'text': f'📄 {page}/{pages}', 'callback_data': noop})
                            if page < pages:
                                expected.append({'text': next_, 'callback_data': f'{prefix}:{page + 1}'})
                            self.assertEqual(ui.page_navigation(page, pages, prefix, noop), expected)
            finally:
                language.reset(context)

    def test_audio_rows_keep_literal_titles_urls_and_optional_download_buttons(self):
        self.assertTrue(callable(getattr(ui, 'audio_track_rows', None)))
        files = [
            {'title': 'Latest\x00 May\nDownload 😀' * 100, 'size': 2 * 1024 * 1024,
             'url': 'https://example.invalid/Latest.mp3'},
            {'name': 'Latest May Download.mp3', 'size': 'unknown',
             'url': 'https://example.invalid/May.mp3'},
            {'title': '\x00\t\n', 'size': None, 'url': 'https://example.invalid/empty.mp3'},
        ]
        original = deepcopy(files)
        remember = Mock(return_value=['abc123', None, ''])
        context = language.set('id')
        try:
            rows = ui.audio_track_rows(files, remember)
        finally:
            language.reset(context)
        remember.assert_called_once_with([{'url': file['url']} for file in files])
        self.assertEqual(files, original)
        self.assertEqual([len(row) for row in rows], [2, 1, 1])
        self.assertEqual([row[0]['url'] for row in rows], [file['url'] for file in files])
        self.assertTrue(rows[0][0]['text'].startswith('Latest May Download 😀'))
        self.assertTrue(rows[0][0]['text'].endswith(' · 2.0 MB'))
        self.assertEqual(rows[1][0]['text'], 'Latest May Download.mp3')
        self.assertEqual(rows[2][0]['text'], 'Rekaman')
        self.assertEqual(rows[0][1], {'text': '⬇️ Download', 'callback_data': 'get:abc123'})
        for row in rows:
            label = row[0]['text']
            self.assertLessEqual(len(label.encode('utf-16-le')) // 2, 60)
            self.assertFalse(any(unicodedata.category(char) == 'Cc' for char in label))
            self.assertNotIn('\ufffd', label)

    def test_audio_rows_ignore_invalid_or_unrenderable_sizes(self):
        for size in (None, '', 'unknown', '1.5', -100, 0, [], {},
                     float('inf'), float('-inf'), float('nan'), 10 ** 400, 10 ** 80):
            with self.subTest(size=size):
                rows = ui.audio_track_rows([
                    {'title': 'Latest May Download.mp3', 'size': size,
                     'url': 'https://example.invalid/literal.mp3'},
                ], lambda _: [None])
                self.assertEqual(rows, [[{'text': 'Latest May Download.mp3',
                                          'url': 'https://example.invalid/literal.mp3'}]])

    def test_both_catalogs_slice_only_visible_tracks_and_keep_return_destinations(self):
        files = [{'title': 'Latest May Download 😀', 'size': float('inf'),
                  'url': f'https://example.invalid/{index}.mp3'} for index in range(12)]
        for code, back, next_, reciters, years in (
                ('en', '⬅️ Back', 'Next ➡️', '⬅️ Reciters', '⬅️ Years'),
                ('id', '⬅️ Kembali', 'Lanjut ➡️', '⬅️ Daftar imam', '⬅️ Daftar tahun')):
            context = language.set(code)
            try:
                for renderer, selection, identifier, prefix, noop, return_data, return_label in (
                        (imaams_ui.files_page, (7,), imaams_ui.RECITERS[7]['identifier'],
                         'im:r:7', 'im:x', 'im:rlist:2', reciters),
                        (taraweeh_ui.files_page, ('madinah', 1410), 'MadeenahTaraweeh1410',
                         'tw:f:madinah:1410', 'tw:x', 'tw:y:madinah:4', years)):
                    with self.subTest(language=code, prefix=prefix):
                        catalog = Mock()
                        catalog.files.return_value = files
                        remember = Mock(return_value=['first', None, 'third', '', 'fifth'])
                        _, markup = renderer(*selection, 2, catalog, remember)
                        rows = localize_markup(markup)['inline_keyboard']
                        catalog.files.assert_called_once_with(identifier)
                        remember.assert_called_once_with([{'url': file['url']} for file in files[5:10]])
                        self.assertEqual([row[0]['url'] for row in rows[:5]],
                                         [file['url'] for file in files[5:10]])
                        self.assertEqual([row[0]['text'] for row in rows[:5]],
                                         ['Latest May Download 😀'] * 5)
                        self.assertEqual([len(row) for row in rows[:5]], [2, 1, 2, 1, 2])
                        self.assertEqual(rows[5], [
                            {'text': back, 'callback_data': f'{prefix}:1'},
                            {'text': '📄 2/3', 'callback_data': noop},
                            {'text': next_, 'callback_data': f'{prefix}:3'},
                        ])
                        self.assertEqual(rows[-1], [
                            {'text': return_label, 'callback_data': return_data}, ui.HOME,
                        ])
                        if prefix.startswith('tw:'):
                            self.assertEqual(rows[6][0]['url'],
                                             'https://archive.org/details/MadeenahTaraweeh1410')
            finally:
                language.reset(context)


if __name__ == '__main__':
    unittest.main()
