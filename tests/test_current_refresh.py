"""Post-import verification enforces the same schema as bot startup."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from bot import update

ROOT = Path(__file__).resolve().parents[1]


class CurrentRefreshTests(unittest.TestCase):
    def test_post_import_verification_rejects_old_schema(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.cache') as directory:
            path = Path(directory) / 'old.db'
            now = datetime.now(timezone.utc)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('CREATE TABLE media (url TEXT)')
                db.execute("INSERT INTO media VALUES ('https://media.example/audio.mp3')")
                db.execute('CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)')
                db.executemany('INSERT INTO meta VALUES (?, ?)',
                               [('rows', '1'), ('built', now.isoformat())])
            with self.assertRaisesRegex(update.UpdateError, 'verification'):
                update._verify_database(path, now)
