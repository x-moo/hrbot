import csv
import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from contextlib import closing
from pathlib import Path
from threading import Event
from unittest.mock import patch

from archive.import_dump import import_catalog
from bot import app
from bot.imaams import ImaamsCatalog
from bot.taraweeh import TaraweehCatalog


class SharedArchiveCacheTests(unittest.TestCase):
    def test_bot_catalogs_use_the_configured_archive_database(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "archive.sqlite3"
            with patch.dict(os.environ, {"DB_PATH": str(db_path)}), \
                    patch.object(app, "imaams_catalog", None), \
                    patch.object(app, "taraweeh_catalog", None), \
                    patch.object(app, "ImaamsCatalog") as imaams_ctor, \
                    patch.object(app, "TaraweehCatalog") as taraweeh_ctor, \
                    patch.object(app.imaams_ui, "render", return_value=("ok", None)), \
                    patch.object(app.taraweeh_ui, "render", return_value=("ok", None)), \
                    patch.object(app, "_push"):
                app.load_env()
                app._send_imaams("token", 1, "im:r:0:1")
                app._send_taraweeh("token", 1, "tw:f:makkah:1407:1")

            imaams_ctor.assert_called_once_with(db_path)
            taraweeh_ctor.assert_called_once_with(db_path)

    def test_old_cache_files_are_not_imported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "archive.sqlite3"
            source = root / "imaams-cache.db"
            ImaamsCatalog(source, fetcher=lambda _: {"files": [{"name": "old.mp3"}]}).metadata(
                "HaramainQuraafi")
            before = source.read_bytes()
            with patch.object(app, "HERE", root), \
                    patch.dict(os.environ, {"DB_PATH": str(target)}):
                self.assertEqual(app._catalog_database_path(), target)
            fresh = {"files": [{"name": "fresh.mp3"}]}
            catalog = ImaamsCatalog(target, fetcher=lambda _: fresh)
            self.assertEqual(catalog.metadata("HaramainQuraafi"), fresh)
            self.assertEqual(source.read_bytes(), before)

    def test_catalog_initialization_and_writes_wait_for_shared_archive_writer(self):
        payload = {"files": [{"name": "01 fresh.mp3", "source": "original"}]}
        stale = {"files": [{"name": "02 stale.mp3", "source": "original"}]}
        started = {name: Event() for name in ("initialize", "metadata", "retry")}
        connect = sqlite3.connect

        def observed_connect(*args, **kwargs):
            db = connect(*args, **kwargs)

            def trace(statement):
                for prefix, name in (
                    ("CREATE TABLE IF NOT EXISTS metadata", "initialize"),
                    ("INSERT OR REPLACE INTO metadata", "metadata"),
                    ("INSERT OR REPLACE INTO retries", "retry"),
                ):
                    if statement.startswith(prefix):
                        started[name].set()

            db.set_trace_callback(trace)
            return db

        def offline(_):
            raise OSError("offline")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dump = root / "dump"
            (dump / "csv").mkdir(parents=True)
            (dump / "csv" / "videos.csv").write_text("source_post,video_url\n")
            with (dump / "csv" / "catalog.csv").open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["year", "kind", "url", "host", "source_post"])
                writer.writerow([2026, "audio", "https://media.example/harvested.mp3",
                                 "media.example", "https://site.example/2026/01/post.html"])
            initialization_path = root / "initialization.sqlite3"
            cache_path = root / "cache.sqlite3"
            harvested_rows = {}
            import_metadata = {}
            for path in (initialization_path, cache_path):
                import_catalog(dump, path)
                with closing(connect(path)) as db:
                    harvested_rows[path] = db.execute("SELECT * FROM media").fetchall()
                    import_metadata[path] = db.execute("SELECT * FROM meta ORDER BY k").fetchall()
            imaams = ImaamsCatalog(cache_path, fetcher=lambda _: payload)
            taraweeh = TaraweehCatalog(cache_path, fetcher=offline)
            with closing(connect(cache_path)) as db, db:
                db.execute("INSERT INTO metadata VALUES (?, ?, ?)",
                           ("MakkahTaraweeh14161", json.dumps(stale), 0))
                db.execute("INSERT INTO retries VALUES (?, ?)", ("HaramainQuraafi", 0))

            with closing(connect(initialization_path)) as initialization_writer, \
                    closing(connect(cache_path)) as cache_writer, \
                    patch("bot.imaams.sqlite3.connect", side_effect=observed_connect), \
                    ThreadPoolExecutor(max_workers=3) as workers:
                initialization_writer.execute("BEGIN IMMEDIATE")
                cache_writer.execute("BEGIN IMMEDIATE")
                try:
                    initialization = workers.submit(
                        ImaamsCatalog, initialization_path, fetcher=lambda _: payload)
                    metadata = workers.submit(imaams.metadata, "HaramainQuraafi")
                    retry = workers.submit(taraweeh.metadata, "MakkahTaraweeh14161")
                    for name, event in started.items():
                        self.assertTrue(event.wait(timeout=10), f"{name} did not reach SQLite")
                    # Keep the actual writer locks past SQLite's old five-second deadline.
                    with self.assertRaises(FutureTimeoutError):
                        metadata.result(timeout=5.5)
                finally:
                    initialization_writer.rollback()
                    cache_writer.rollback()
                initialized = initialization.result(timeout=10)
                self.assertEqual(metadata.result(timeout=10), payload)
                self.assertEqual(retry.result(timeout=10), stale)

            # Reopen independently: success must mean durable rows, not dropped writes.
            self.assertEqual(initialized.metadata("HaramainQuraafi"), payload)
            for path in (initialization_path, cache_path):
                with closing(connect(path)) as db:
                    self.assertEqual(db.execute("SELECT * FROM media").fetchall(),
                                     harvested_rows[path])
                    self.assertEqual(db.execute("SELECT * FROM meta ORDER BY k").fetchall(),
                                     import_metadata[path])
                    self.assertEqual(json.loads(db.execute(
                        "SELECT payload FROM metadata WHERE identifier=?",
                        ("HaramainQuraafi",)).fetchone()[0]), payload)
            with closing(connect(cache_path)) as db:
                self.assertEqual(db.execute(
                    "SELECT identifier FROM retries").fetchall(), [("MakkahTaraweeh14161",)])
                self.assertGreater(db.execute(
                    "SELECT retry_after FROM retries").fetchone()[0], 0)
                self.assertEqual(db.execute(
                    "SELECT payload, fetched FROM metadata WHERE identifier=?",
                    ("MakkahTaraweeh14161",)).fetchone(), (json.dumps(stale), 0))
            reopened = ImaamsCatalog(
                cache_path, fetcher=lambda _: self.fail("persisted metadata was lost"))
            self.assertEqual(reopened.metadata("HaramainQuraafi"), payload)
            cooldown = TaraweehCatalog(
                cache_path, fetcher=lambda _: self.fail("retry cooldown was lost"))
            self.assertEqual(cooldown.metadata("MakkahTaraweeh14161"), stale)

    def test_all_catalog_connections_use_the_shared_archive_busy_timeout(self):
        connect = sqlite3.connect
        payload = {"files": [{"name": "01.mp3", "source": "original"}]}

        def offline(_):
            raise OSError("offline")

        for catalog_type, identifier in (
            (ImaamsCatalog, "HaramainQuraafi"),
            (TaraweehCatalog, "MakkahTaraweeh14161"),
        ):
            with self.subTest(catalog=catalog_type.__name__), \
                    tempfile.TemporaryDirectory() as directory:
                timeouts = []

                def observed_connect(*args, **kwargs):
                    db = connect(*args, **kwargs)
                    timeouts.append((operation, kwargs.get("timeout"),
                                     db.execute("PRAGMA busy_timeout").fetchone()[0]))
                    return db

                with patch("bot.imaams.sqlite3.connect", side_effect=observed_connect):
                    operation = "initialize"
                    catalog = catalog_type(Path(directory) / "archive.sqlite3",
                                           fetcher=lambda _: payload)
                    operation = "refresh"
                    self.assertEqual(catalog.metadata(identifier), payload)
                    operation = "cache hit"
                    self.assertEqual(catalog.metadata(identifier), payload)
                    operation = "cached files"
                    self.assertEqual(catalog.cached_files(identifier)[0]["name"], "01.mp3")
                    operation = "retry"
                    catalog.fetcher = offline
                    self.assertEqual(catalog.metadata(identifier, max_age=0), payload)
                self.assertEqual(timeouts, [
                    ("initialize", 30, 30000),
                    ("refresh", 30, 30000),
                    ("refresh", 30, 30000),
                    ("cache hit", 30, 30000),
                    ("cached files", 30, 30000),
                    ("retry", 30, 30000),
                    ("retry", 30, 30000),
                ])

    def test_harvest_import_preserves_both_catalog_caches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "archive.sqlite3"
            dump = root / "dump"
            (dump / "csv").mkdir(parents=True)
            (dump / "csv" / "videos.csv").write_text("source_post,video_url\n")
            with (dump / "csv" / "catalog.csv").open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["year", "kind", "url", "host", "source_post"])
                writer.writerow([2026, "audio", "https://media.example/a.mp3",
                                 "media.example", "https://site.example/2026/01/post.html"])

            imaams = ImaamsCatalog(db_path, fetcher=lambda _: {"files": []})
            taraweeh = TaraweehCatalog(db_path, fetcher=lambda _: {"files": []})
            imaams.metadata("HaramainQuraafi")
            taraweeh.metadata("MakkahTaraweeh14161")

            import_catalog(dump, db_path)

            imaams_after = ImaamsCatalog(db_path, fetcher=lambda _: self.fail("IMAAMS cache missed"))
            taraweeh_after = TaraweehCatalog(
                db_path, fetcher=lambda _: self.fail("Taraweeh cache missed"))
            self.assertEqual(imaams_after.metadata("HaramainQuraafi"), {"files": []})
            self.assertEqual(taraweeh_after.metadata("MakkahTaraweeh14161"), {"files": []})

            archive = app.Archive(db_path)
            self.assertEqual(archive.latest(1)[0]["url"], "https://media.example/a.mp3")
            archive.db.close()
