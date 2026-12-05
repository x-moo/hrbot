"""Import-time aggregates keep /stat and the year menu at O(1)."""

import csv
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from archive import import_dump
from archive.repository import Archive, database_usable

ROOT = Path(__file__).resolve().parents[1]


class PrecomputedAggregateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT / ".cache")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        dump = self.root / "dump"
        (dump / "csv").mkdir(parents=True)
        (dump / "csv" / "videos.csv").write_text("source_post,video_url\n")
        with (dump / "csv" / "catalog.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(["year", "type", "url", "host", "source_post"])
            for year, kind, name in (
                (2025, "audio", "a.mp3"),
                (2026, "video", "b.mp4"),
                (2026, "audio", "c.mp3"),
            ):
                writer.writerow([
                    year, kind, f"https://media.example/{name}", "media.example",
                    f"https://site.example/{year}/11/{name[:-4]}.html",
                ])
        self.db_path = self.root / "archive.db"
        import_dump.import_catalog(dump, self.db_path)
        self.archive = Archive(self.db_path)
        self.addCleanup(self.archive.db.close)

    def test_import_stores_aggregates_matching_the_catalog(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            row = db.execute("SELECT v FROM meta WHERE k='stats'").fetchone()
        payload = json.loads(row[0])
        self.assertEqual(payload["total"], 3)
        self.assertEqual(payload["unique"], 3)
        self.assertEqual(payload["min_year"], 2025)
        self.assertEqual(payload["max_year"], 2026)
        self.assertEqual(payload["kinds"], {"audio": 2, "video": 1})
        self.assertEqual(payload["years"], [[2026, 2], [2025, 1]])

    def test_stats_and_years_read_the_precomputed_payload(self):
        statements = []
        self.archive.db.set_trace_callback(statements.append)
        self.archive.stats()
        self.assertEqual(self.archive.years(), [(2026, 2), (2025, 1)])
        self.assertFalse(
            [sql for sql in statements if "COUNT(" in sql.upper()],
            "aggregates must not be recomputed when the importer stored them",
        )

    def test_preflight_requires_complete_current_schema_and_metadata(self):
        self.assertTrue(database_usable(self.db_path))
        with closing(sqlite3.connect(self.db_path)) as db:
            payload = json.loads(db.execute("SELECT v FROM meta WHERE k='stats'").fetchone()[0])
        mutations = [
            ("missing id", "ALTER TABLE media RENAME COLUMN id TO old_id", None),
            ("missing video", "DROP TABLE video", None),
            ("missing video url", "ALTER TABLE video RENAME COLUMN url TO old_url", None),
            ("missing meta", "DROP TABLE meta", None),
            ("missing rows", "DELETE FROM meta WHERE k='rows'", None),
            ("missing built", "DELETE FROM meta WHERE k='built'", None),
            ("missing stats", "DELETE FROM meta WHERE k='stats'", None),
            ("invalid built", "UPDATE meta SET v=? WHERE k='built'", "not a timestamp"),
            ("naive built", "UPDATE meta SET v=? WHERE k='built'", "2026-11-24T12:00:00"),
            ("invalid rows", "UPDATE meta SET v=? WHERE k='rows'", "not a count"),
            ("inconsistent rows", "UPDATE meta SET v=? WHERE k='rows'", "4"),
            ("invalid stats", "UPDATE meta SET v=? WHERE k='stats'", "not json"),
            ("non-object stats", "UPDATE meta SET v=? WHERE k='stats'", "[]"),
        ]
        for key in payload:
            incomplete = dict(payload)
            incomplete.pop(key)
            mutations.append((f"missing {key}", "UPDATE meta SET v=? WHERE k='stats'", json.dumps(incomplete)))
        for key, invalid in (
            ("total", -1), ("unique", "3"), ("unique", 4),
            ("kinds", []), ("kinds", {}), ("kinds", {"audio": -1}),
            ("kinds", {"audio": 4}), ("years", {}), ("years", []),
            ("years", [[2026]]), ("years", [[2026, -1]]),
            ("years", [[2026, 1], [2026, 1]]), ("years", [[2025, 1], [2026, 2]]),
            ("min_year", "2025"), ("max_year", False), ("max_year", 2024),
        ):
            malformed = {**payload, key: invalid}
            mutations.append((f"invalid {key}", "UPDATE meta SET v=? WHERE k='stats'", json.dumps(malformed)))
        for index, (label, sql, value) in enumerate(mutations):
            with self.subTest(label=label):
                path = self.root / f"invalid-{index}.db"
                with closing(sqlite3.connect(self.db_path)) as source, closing(sqlite3.connect(path)) as target:
                    source.backup(target)
                    target.execute(sql, () if value is None else (value,))
                    target.commit()
                self.assertFalse(database_usable(path))

    def test_invalid_metadata_is_rejected_without_aggregate_fallbacks(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            original = db.execute("SELECT v FROM meta WHERE k='stats'").fetchone()[0]
        for value in (None, "not json", "{}"):
            with self.subTest(value=value):
                with closing(sqlite3.connect(self.db_path)) as db, db:
                    if value is None:
                        db.execute("DELETE FROM meta WHERE k='stats'")
                    else:
                        db.execute("INSERT OR REPLACE INTO meta VALUES ('stats', ?)", (value,))
                statements = []
                self.archive.db.set_trace_callback(statements.append)
                for read in (self.archive.stats, self.archive.years, self.archive.built):
                    with self.assertRaises(ValueError):
                        read()
                self.assertFalse([sql for sql in statements if "COUNT(" in sql.upper()])
                self.assertFalse(self.archive.db.in_transaction)
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("UPDATE meta SET v=? WHERE k='stats'", (original,))
        self.assertEqual(tuple(self.archive.stats()[0]), (3, 3, 2025, 2026))
        self.assertEqual(self.archive.years(), [(2026, 2), (2025, 1)])

    def test_old_database_without_meta_table_is_rejected(self):
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("DROP TABLE meta")
        self.assertFalse(database_usable(self.db_path))
        for read in (self.archive.stats, self.archive.years, self.archive.built):
            with self.assertRaisesRegex(sqlite3.OperationalError, "no such table: meta"):
                read()

    def test_current_import_without_dated_posts_keeps_valid_empty_year_aggregates(self):
        dump = self.root / "undated"
        (dump / "csv").mkdir(parents=True)
        (dump / "csv" / "catalog.csv").write_text(
            "year,type,url,host,source_post\n"
            ",audio,https://media.example/shared,media.example,\n"
            ",video,https://media.example/shared,media.example,\n"
        )
        (dump / "csv" / "videos.csv").write_text("source_post,video_url\n")
        path = self.root / "undated.db"
        import_dump.import_catalog(dump, path)
        self.assertTrue(database_usable(path))
        archive = Archive(path)
        with closing(archive.db):
            self.assertEqual(archive.stats(), ((2, 1, None, None), {"audio": 1, "video": 1}))
            self.assertEqual(archive.years(), [])

    def test_built_timestamp_and_stat_screen_expose_the_import_time(self):
        self.assertTrue(self.archive.built().endswith("+00:00"))
        from bot import app

        text, _ = app._screen_stat(self.archive)
        self.assertIn("• updated: ", text)
        self.assertIn(" UTC", text)


if __name__ == "__main__":
    unittest.main()
