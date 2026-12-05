"""Transactional import tests against a real SQLite reader and CSV input."""

import csv
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from archive import import_dump
from archive.repository import Archive

ROOT = Path(__file__).resolve().parents[1]


class ImportTransactionTests(unittest.TestCase):
    def test_tsv_only_dump_is_rejected_without_creating_database(self):
        with tempfile.TemporaryDirectory(dir=ROOT / ".cache") as directory:
            root = Path(directory)
            dump = root / "dump"
            (dump / "years" / "2026").mkdir(parents=True)
            (dump / "csv").mkdir()
            (dump / "csv" / "videos.csv").write_text("source_post,video_url\n")
            (dump / "years" / "2026" / "audio_with_source.tsv").write_text(
                "https://media.example/old.mp3\t"
                "https://site.example/2026/11/fajr-24th.html\n"
            )
            database = root / "archive.db"
            with self.assertRaises(FileNotFoundError):
                import_dump.import_catalog(dump, database)
            self.assertFalse(database.exists())

    def test_short_catalog_rows_are_rejected_without_creating_database(self):
        with tempfile.TemporaryDirectory(dir=ROOT / ".cache") as directory:
            root = Path(directory)
            (root / "csv").mkdir()
            (root / "csv" / "videos.csv").write_text("source_post,video_url\n")
            (root / "csv" / "catalog.csv").write_text(
                "year,type,url\n2026,audio,https://media.example/old.mp3\n"
            )
            database = root / "archive.db"
            with self.assertRaisesRegex(ValueError, "catalog.csv"):
                import_dump.import_catalog(root, database)
            self.assertFalse(database.exists())

    def test_failed_replacement_rolls_back_and_reader_sees_only_committed_import(self):
        importer = import_dump.import_catalog
        with tempfile.TemporaryDirectory(dir=ROOT / ".cache") as directory:
            root = Path(directory)
            dump = root / "dump"
            (dump / "csv").mkdir(parents=True)
            csv_path = dump / "csv/catalog.csv"
            (dump / "csv" / "videos.csv").write_text("source_post,video_url\n")

            def catalog(name):
                with csv_path.open("w", newline="", encoding="utf-8") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(["year", "type", "url", "host", "source_post"])
                    writer.writerow(
                        [
                            2026,
                            "audio",
                            "https://media.example/" + name,
                            "media.example",
                            "https://site.example/2026/11/fajr-24th.html",
                        ]
                    )

            database = root / "data/catalog #1?.db"
            catalog("old.mp3")
            importer(dump, database)
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("CREATE TABLE metadata (id TEXT PRIMARY KEY, payload TEXT, fetched REAL)")
                db.execute("CREATE TABLE retries (id TEXT PRIMARY KEY, attempted REAL)")
                db.execute("INSERT INTO metadata VALUES ('catalog-cache', 'cached', 123)")
                db.execute("INSERT INTO retries VALUES ('catalog-retry', 456)")
                original_metadata = db.execute("SELECT * FROM meta ORDER BY k").fetchall()
            original_inode = database.stat().st_ino
            reader = Archive(database)
            try:
                old_stats = reader.stats()
                old_years = reader.years()
                old_built = reader.built()
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute(
                        "CREATE TRIGGER fail_insert BEFORE INSERT ON media "
                        "BEGIN SELECT RAISE(ABORT, 'test failure'); END"
                    )
                catalog("new.mp3")
                with self.assertRaises(sqlite3.IntegrityError):
                    importer(dump, database)
                self.assertTrue(reader.latest(1)[0]["url"].endswith("old.mp3"))
                self.assertEqual(reader.stats(), old_stats)
                self.assertEqual(reader.years(), old_years)
                self.assertEqual(reader.built(), old_built)
                with closing(sqlite3.connect(database)) as db:
                    self.assertEqual(db.execute("SELECT * FROM meta ORDER BY k").fetchall(), original_metadata)
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute("DROP TRIGGER fail_insert")
                (dump / "csv" / "videos.csv").unlink()
                with self.assertRaises(FileNotFoundError):
                    importer(dump, database)
                self.assertTrue(reader.latest(1)[0]["url"].endswith("old.mp3"))
                self.assertEqual(reader.stats(), old_stats)
                self.assertEqual(reader.years(), old_years)
                self.assertEqual(reader.built(), old_built)
                (dump / "csv" / "videos.csv").write_text("source_post,video_url\n")
                importer(dump, database)
                self.assertTrue(reader.latest(1)[0]["url"].endswith("new.mp3"))
                self.assertEqual(database.stat().st_ino, original_inode)
                with closing(sqlite3.connect(database)) as db:
                    self.assertEqual(db.execute("SELECT * FROM metadata").fetchall(), [("catalog-cache", "cached", 123)])
                    self.assertEqual(db.execute("SELECT * FROM retries").fetchall(), [("catalog-retry", 456)])
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    built = db.execute("SELECT v FROM meta WHERE k='built'").fetchone()[
                        0
                    ]
                self.assertTrue(
                    built.endswith("+00:00"),
                    "new imports must have explicit UTC timestamps",
                )
            finally:
                reader.db.close()


if __name__ == "__main__":
    unittest.main()
