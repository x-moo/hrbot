"""Only package entrypoints are supported; old launchers stay removed."""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class EntrypointTests(unittest.TestCase):
    def test_obsolete_launchers_are_absent(self):
        paths = ['bot.py', 'leech.py', 'import_dump.py', 'generate_session.py', 'scripts']
        self.assertEqual([name for name in paths if (ROOT / name).exists()], [])

    def test_canonical_help_commands_work_without_credentials(self):
        for module in ('archive.import_dump', 'leech.cli', 'pipeline.sitemap_posts',
                       'pipeline.feed_dump', 'pipeline.scrape_pages',
                       'pipeline.build_dump', 'pipeline.check_links', 'pipeline.by_label'):
            with self.subTest(module=module):
                result = subprocess.run([sys.executable, '-m', module, '--help'],
                                        cwd=ROOT, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('usage:', result.stdout.lower())
