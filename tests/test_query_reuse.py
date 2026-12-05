"""Keep initial command pages and menu aggregates to one database read."""
import unittest
from unittest.mock import Mock, patch

from bot import app


class QueryReuseTests(unittest.TestCase):
    def test_commands_reuse_the_checked_first_page(self):
        row = {'fname': 'audio.mp3', 'url': 'https://media.example/audio.mp3'}
        for text, method, arguments in (
            ('/search fajr', 'search_page', (['fajr'],)),
            ('/date 2026-01-02', 'by_date_page', (2026, 1, 2)),
        ):
            with self.subTest(text=text):
                db = Mock()
                fetch = getattr(db, method)
                fetch.return_value = ([row], 1)
                with patch.object(app, '_push', return_value=3), \
                        patch.object(app, '_VIEWS', {}):
                    app._handle_update({'message': {'chat': {'id': 7}, 'text': text}}, db, 'test')
                fetch.assert_called_once_with(*arguments)

    def test_year_and_month_menus_reuse_fetched_rows(self):
        db = Mock()
        db.years.return_value = [(2026, 3)]
        db.stats.return_value = ((3, 3, 2026, 2026), {'audio': 3})
        db.months_of.return_value = [(1, 3)]
        db.year_stats.return_value = [('audio', 3)]
        app._screen_years(db)
        db.years.assert_called_once_with()
        app._screen_year(db, 2026)
        db.months_of.assert_called_once_with(2026)
