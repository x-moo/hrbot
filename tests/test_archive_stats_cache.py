"""Offline regression tests for archive stats caching and snapshot isolation."""
import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from archive.import_dump import import_catalog
from archive.repository import Archive


class ArchiveStatsCacheTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.dump = self.root / "dump"
        (self.dump / "csv").mkdir(parents=True)
        (self.dump / "csv" / "videos.csv").write_text("source_post,video_url\n")
        self.path = self.root / "archive.db"
        self.rows = [(2024, "audio", "u1"), (2024, "audio", "u1"), (2025, "video", "u2")]
        self.import_rows(self.rows)
        self.writer = sqlite3.connect(self.path)
        self.addCleanup(self.writer.close)
        self.archive = Archive(self.path)
        self.addCleanup(self.archive.db.close)
        self.statements = []
        self.archive.db.set_trace_callback(self.statements.append)

    def import_rows(self, rows):
        with (self.dump / "csv" / "catalog.csv").open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["year", "type", "url", "host", "source_post"])
            for year, kind, name in rows:
                writer.writerow([
                    year, kind, f"https://media.example/{name}", "media.example",
                    f"https://site.example/{year}/11/{name}.html",
                ])
        return import_catalog(self.dump, self.path)

    def assert_stats(self, totals, kinds, *, cached=False):
        self.statements.clear()
        actual_totals, actual_kinds = self.archive.stats()
        self.assertIsInstance(actual_totals, tuple)
        self.assertEqual(actual_totals, totals)
        self.assertEqual(actual_kinds, kinds)
        self.assertFalse([sql for sql in self.statements if "COUNT(" in sql.upper()])
        if cached:
            self.assertFalse([sql for sql in self.statements if "FROM META" in sql.upper()])
        return actual_kinds

    def test_repeated_stats_avoids_aggregate_queries(self):
        self.assert_stats((3, 2, 2024, 2025), {"audio": 1, "video": 1})
        self.assert_stats((3, 2, 2024, 2025), {"audio": 1, "video": 1}, cached=True)

    def test_mutating_returned_dict_does_not_affect_cached_stats(self):
        kinds = self.assert_stats((3, 2, 2024, 2025), {"audio": 1, "video": 1})
        kinds["audio"] = 999
        kinds = self.assert_stats((3, 2, 2024, 2025), {"audio": 1, "video": 1}, cached=True)
        kinds.clear()
        self.assert_stats((3, 2, 2024, 2025), {"audio": 1, "video": 1}, cached=True)

    def test_stats_years_and_built_share_one_cached_metadata_snapshot(self):
        self.archive.stats()
        years = self.archive.years()
        years.clear()
        self.assertEqual(self.archive.years(), [(2025, 1), (2024, 1)])
        self.assertTrue(self.archive.built().endswith("+00:00"))
        self.assertEqual(len([sql for sql in self.statements if "FROM META" in sql.upper()]), 1)

    def test_external_commit_invalidates_cache_even_when_count_is_unchanged(self):
        self.assert_stats((3, 2, 2024, 2025), {"audio": 1, "video": 1})
        self.writer.execute(
            "UPDATE media SET kind='audio', year=2026 WHERE url='https://media.example/u2'"
        )
        payload = json.loads(self.writer.execute("SELECT v FROM meta WHERE k='stats'").fetchone()[0])
        payload.update(max_year=2026, kinds={"audio": 2}, years=[[2026, 1], [2024, 1]])
        self.writer.execute("UPDATE meta SET v=? WHERE k='stats'", (json.dumps(payload),))
        self.writer.execute("UPDATE meta SET v='2026-12-01T00:00:00+00:00' WHERE k='built'")
        self.assert_stats((3, 2, 2024, 2025), {"audio": 1, "video": 1}, cached=True)
        self.writer.commit()
        self.assert_stats((3, 2, 2024, 2026), {"audio": 2})
        self.assertEqual(self.archive.years(), [(2026, 1), (2024, 1)])
        self.assertEqual(self.archive.built(), "2026-12-01T00:00:00+00:00")
        self.assert_stats((3, 2, 2024, 2026), {"audio": 2}, cached=True)

    def test_stats_totals_and_kinds_come_from_one_snapshot(self):
        commits = []

        def commit_after_first_metadata_row(cursor, row):
            if cursor.description[0][0] == "k" and not commits:
                self.import_rows(self.rows + [(2026, "audio", "u3")])
                commits.append(True)
            return sqlite3.Row(cursor, row)

        self.archive.db.row_factory = commit_after_first_metadata_row
        try:
            totals, kinds = self.archive.stats()
        finally:
            self.archive.db.row_factory = sqlite3.Row
        self.assertEqual(commits, [True])
        self.assertEqual(totals, (3, 2, 2024, 2025))
        self.assertEqual(kinds, {"audio": 1, "video": 1})
        self.assert_stats((4, 3, 2024, 2026), {"audio": 2, "video": 1})
        self.assert_stats((4, 3, 2024, 2026), {"audio": 2, "video": 1}, cached=True)

    def test_failed_refresh_does_not_poison_cache(self):
        self.assert_stats((3, 2, 2024, 2025), {"audio": 1, "video": 1})
        self.import_rows([(2024, "audio", "u1"), (2024, "audio", "u1"), (2025, "audio", "u2")])
        db = self.archive.db
        db.set_authorizer(
            lambda action, table, column, *_: sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_READ and table == "meta" and column == "v"
            else sqlite3.SQLITE_OK
        )
        try:
            with self.assertRaisesRegex(sqlite3.DatabaseError, r"meta\.v is prohibited"):
                self.archive.stats()
        finally:
            db.set_authorizer(None)
        self.assertFalse(db.in_transaction)
        self.assert_stats((3, 2, 2024, 2025), {"audio": 2})
        self.assert_stats((3, 2, 2024, 2025), {"audio": 2}, cached=True)

    def test_reader_rollback_releases_snapshot_and_invalidates_old_metadata(self):
        self.archive.db.execute("BEGIN")
        self.archive.latest()
        self.import_rows(self.rows + [(2026, "audio", "u3")])
        try:
            self.assert_stats((3, 2, 2024, 2025), {"audio": 1, "video": 1})
            self.assertEqual(self.archive.years(), [(2025, 1), (2024, 1)])
        finally:
            self.archive.db.rollback()
        self.assert_stats((4, 3, 2024, 2026), {"audio": 2, "video": 1})
        self.assertEqual(self.archive.years(), [(2026, 1), (2025, 1), (2024, 1)])
