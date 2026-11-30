"""Keep core start actions and expose the Taraweeh archive."""
import unittest
from bot.app import menu_markup


class StartMenuTests(unittest.TestCase):
    def test_core_actions_and_taraweeh_entry(self):
        rows = menu_markup()['inline_keyboard']
        self.assertEqual([len(row) for row in rows], [2, 2, 1])
        self.assertEqual([button['callback_data'] for row in rows for button in row],
                         ['c:latest', 'c:search', 'c:help', 'c:language', 'tw:home'])
