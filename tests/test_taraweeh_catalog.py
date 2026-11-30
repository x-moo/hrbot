"""Offline source, allowlist, and Archive.org cache tests for Taraweeh."""
import json
import re
import sqlite3
import tempfile
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import unquote, urlsplit

from bot.taraweeh import (
    TARAWEEH_BY_CITY_YEAR,
    TARAWEEH_BY_ID,
    TARAWEEH_ITEMS,
    TaraweehCatalog,
)


SOURCE = (Path(__file__).resolve().parent / "fixtures" / "taraweeh"
          / "haramain-info-sidebar-links.json")
SOURCE_CITIES = {
    "MASJID AN NABAWI TARAWEEH": "madinah",
    "MASJID AL HARAM TARAWEEH": "makkah",
}
ITEM = "MakkahTaraweeh14161"
NOW = 2_000_000_000


def source_entries():
    """Read independent source evidence; identifier digits are never years."""
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    entries = []
    for group in source["groups"]:
        city = SOURCE_CITIES[group["title"]]
        for link in group["links"]:
            year = re.match(r"^Taraweeh ([0-9]{4})(?![0-9])", link["text"])
            if year is None:
                raise AssertionError(f"No year in source link text: {link!r}")
            identifier = urlsplit(link["url"]).path.removeprefix("/details/")
            entries.append((city, int(year[1]), identifier))
    return source, entries


class TaraweehSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source, cls.entries = source_entries()

    def test_fixture_preserves_both_complete_sidebar_groups(self):
        self.assertEqual(self.source["source_url"], "http://www.haramain.info/")
        self.assertEqual(len(self.source["groups"]), 2)
        self.assertEqual(
            {group["title"]: len(group["links"])
             for group in self.source["groups"]},
            {"MASJID AN NABAWI TARAWEEH": 37, "MASJID AL HARAM TARAWEEH": 39},
        )
        self.assertEqual(Counter(city for city, _, _ in self.entries),
                         {"makkah": 39, "madinah": 37})
        self.assertEqual(len(set(self.entries)), 76)
        self.assertEqual(len({(city, year) for city, year, _ in self.entries}), 76)
        self.assertEqual(len({identifier for _, _, identifier in self.entries}), 76)
        for group in self.source["groups"]:
            for link in group["links"]:
                with self.subTest(link=link):
                    self.assertNotEqual(link["text"], "Comments Policy")
                    self.assertIn("صلاة التراويح", link["text"])
                    identifier = urlsplit(link["url"]).path.removeprefix("/details/")
                    self.assertRegex(identifier, r"^[A-Za-z0-9_.-]+$")
                    self.assertEqual(link["url"],
                                     f"https://archive.org/details/{identifier}")

    def test_every_catalog_tuple_and_both_indexes_match_source(self):
        actual = [(item["city"], item["year"], item["identifier"])
                  for item in TARAWEEH_ITEMS]
        # Counter catches duplicates as well as missing or invented collections.
        self.assertEqual(Counter(actual), Counter(self.entries))
        expected_by_year = {(city, year): (city, year, identifier)
                            for city, year, identifier in self.entries}
        expected_by_id = {identifier: (city, year, identifier)
                          for city, year, identifier in self.entries}
        self.assertEqual(
            {key: (item["city"], item["year"], item["identifier"])
             for key, item in TARAWEEH_BY_CITY_YEAR.items()}, expected_by_year)
        self.assertEqual(
            {key: (item["city"], item["year"], item["identifier"])
             for key, item in TARAWEEH_BY_ID.items()}, expected_by_id)

    def test_source_gaps_and_out_of_snapshot_years_are_not_invented(self):
        for city, gaps in (("makkah", {1410, 1411}), ("madinah", {1414})):
            years = {year for row_city, year, _ in self.entries if row_city == city}
            with self.subTest(city=city):
                self.assertEqual(set(range(min(years), max(years) + 1)) - years, gaps)
                self.assertEqual(
                    {year for row_city, year in TARAWEEH_BY_CITY_YEAR if row_city == city},
                    years,
                )
                for year in gaps | {min(years) - 1, max(years) + 1, 14161, 14290}:
                    self.assertNotIn((city, year), TARAWEEH_BY_CITY_YEAR)

    def test_legacy_identifiers_keep_source_spelling_and_link_text_year(self):
        source = {(city, year): identifier for city, year, identifier in self.entries}
        examples = {
            ("makkah", 1416): "MakkahTaraweeh14161",
            ("makkah", 1417): "MakkahTaraweeh1417_201704",
            ("makkah", 1418): "MakkahTaraweeh1418_201704",
            ("makkah", 1425): "MakkahTaraweeh1425_201704",
            ("makkah", 1429): "MakkahTaraweeh14290",
            ("makkah", 1432): "MakkahTaraweeh1432_201704",
            ("makkah", 1439): "MakkahTaraweeeh1439",
            ("makkah", 1441): "MakkahTaraweehTahajjud1441",
            ("madinah", 1438): "MadinahTaraweeh1438",
            ("madinah", 1441): "MadeenahTaraweehTahajjud1441",
        }
        for key, identifier in examples.items():
            with self.subTest(city_year=key):
                self.assertEqual(source[key], identifier)
                self.assertEqual(TARAWEEH_BY_CITY_YEAR[key]["identifier"], identifier)


class TaraweehCatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hrbot-taraweeh-tests-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.cache_path = self.directory / "metadata" / "taraweeh.sqlite3"
        clock = patch("bot.imaams.time.time", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        network = patch("bot.imaams.urllib.request.urlopen",
                        side_effect=AssertionError("offline test attempted network access"))
        self.urlopen = network.start()
        self.addCleanup(network.stop)
        self.addCleanup(self.urlopen.assert_not_called)

    def make_catalog(self, payload=None, *, error=None, path=None):
        fetcher = Mock(return_value=payload, side_effect=error)
        return TaraweehCatalog(path or self.cache_path, fetcher=fetcher), fetcher

    def seed(self, catalog, payload, *, identifier=ITEM, fetched=NOW, raw=False):
        encoded = payload if raw else json.dumps(payload, ensure_ascii=False)
        with closing(sqlite3.connect(catalog.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES (?, ?, ?)",
                       (identifier, encoded, fetched))

    def rows(self, catalog, query):
        with closing(sqlite3.connect(catalog.path)) as db:
            return db.execute(query).fetchall()

    def test_catalog_accepts_exactly_all_source_identifiers(self):
        _, entries = source_entries()
        identifiers = [identifier for _, _, identifier in entries]
        catalog, fetcher = self.make_catalog({"files": []})
        self.assertEqual(catalog.identifiers, frozenset(identifiers))
        for identifier in identifiers:
            with self.subTest(identifier=identifier):
                self.assertIsNone(catalog.cached_files(identifier))
                self.assertEqual(catalog.files(identifier), [])
                self.assertEqual(catalog.cached_files(identifier), [])
        self.assertEqual([call.args[0] for call in fetcher.call_args_list], identifiers)

    def test_fresh_disk_cache_parses_track_order_and_title_fallbacks(self):
        payload = {"files": [
            {"name": "02 mislabeled.mp3", "source": "original", "track": "10/40",
             "title": "  Tenth prayer  "},
            {"name": "Night 99.MP3", "source": "original", "track": " 2/40 ",
             "title": "   "},
            {"name": "Night 03.m4a", "source": "original", "track": "0", "title": None},
            {"name": "Night 04.ogg", "source": "original", "track": "00000000001",
             "title": ["bad metadata"]},
            {"name": "Night 05.WAV", "source": "original", "track": "٢"},
            {"name": "Witr finale.mp3", "source": "original", "track": "unknown"},
        ]}
        catalog, fetcher = self.make_catalog(error=AssertionError("cache should be used"))
        self.seed(catalog, payload)
        tracks = catalog.cached_files(ITEM)
        self.assertEqual([track["name"] for track in tracks], [
            "Night 99.MP3", "Night 03.m4a", "Night 04.ogg", "Night 05.WAV",
            "02 mislabeled.mp3", "Witr finale.mp3",
        ])
        self.assertEqual([track["title"] for track in tracks], [
            "Night 99", "Night 03", "Night 04", "Night 05", "Tenth prayer", "Witr finale",
        ])
        self.assertEqual(catalog.files(ITEM), tracks)
        self.assertEqual(catalog.metadata(ITEM), payload)
        fetcher.assert_not_called()

    def test_cached_tracks_include_only_original_supported_audio(self):
        originals = ["01.MP3", "02.m4a", "03.ogg", "04.wav"]
        payload = {"files": [
            *({"name": name, "source": "original"} for name in originals),
            *({"name": "derived-" + name, "source": "derivative"} for name in originals),
            {"name": "missing-source.mp3"},
            {"name": "wrong-source.mp3", "source": "Original"},
            *({"name": name, "source": "original"} for name in
              ("cover.jpg", "metadata.xml", "video.mp4", "lossless.flac", "audio.mp3.png")),
            {"name": None, "source": "original"},
            {"name": 123, "source": "original"},
            None, [], "not a file object", 123,
        ]}
        catalog, fetcher = self.make_catalog()
        self.seed(catalog, payload)
        tracks = catalog.cached_files(ITEM)
        self.assertEqual([track["name"] for track in tracks], originals)
        self.assertTrue(all(track["source"] == "original" for track in tracks))
        fetcher.assert_not_called()

    def test_irregular_filenames_produce_encoded_round_trippable_urls(self):
        names = ["recordings/01 Night #1 & dua?.MP3", "ليلة 02/دعاء + وتر.m4a",
                 "03 - 100% complete.ogg", "04 - Witr's (final)..wav"]
        catalog, fetcher = self.make_catalog()
        self.seed(catalog, {"files": [
            {"name": name, "source": "original", "track": index}
            for index, name in enumerate(names, 1)
        ]})
        tracks = catalog.cached_files(ITEM)
        self.assertEqual([track["name"] for track in tracks], names)
        self.assertEqual(
            tracks[0]["url"],
            "https://archive.org/download/MakkahTaraweeh14161/"
            "recordings/01%20Night%20%231%20%26%20dua%3F.MP3",
        )
        self.assertIn("100%25%20complete.ogg", tracks[2]["url"])
        for track in tracks:
            with self.subTest(name=track["name"]):
                url = urlsplit(track["url"])
                self.assertEqual((url.scheme, url.netloc, url.query, url.fragment),
                                 ("https", "archive.org", "", ""))
                self.assertEqual(unquote(url.path), f"/download/{ITEM}/{track['name']}")
                self.assertTrue(track["url"].isascii())
                self.assertNotIn(" ", track["url"])
        fetcher.assert_not_called()

    def test_unsafe_original_filenames_are_discarded(self):
        unsafe = ["../secret.mp3", "audio/../secret.mp3", "/absolute.mp3",
                  "audio//empty.mp3", "audio/./dot.mp3", "audio\\backslash.mp3",
                  "bad\x00name.mp3", "bad\nname.mp3", "bad\tname.mp3", "bad\x7fname.mp3",
                  "audio/%2e%2E/secret.mp3", "audio%2Fsecret.mp3", "audio%5csecret.mp3",
                  "audio/%252e%252e/secret.mp3", "audio/%00secret.mp3"]
        catalog, fetcher = self.make_catalog()
        self.seed(catalog, {"files": [
            {"name": name, "source": "original"} for name in [*unsafe, "01 safe.mp3"]
        ]})
        self.assertEqual([track["name"] for track in catalog.cached_files(ITEM)],
                         ["01 safe.mp3"])
        fetcher.assert_not_called()

    def test_cached_numeric_fields_keep_finite_nonnegative_values_only(self):
        valid = [0, "0", 12, 12.5, "12.50"]
        invalid = [None, True, False, [], {}, "", "not numeric", "NaN", "Infinity",
                   "-Infinity", "1e10000", -1, "-0.1", 10 ** 400]
        catalog, fetcher = self.make_catalog()
        self.seed(catalog, {"files": [
            {"name": f"{index:02}.mp3", "source": "original", "length": value, "size": value}
            for index, value in enumerate(valid + invalid)
        ]})
        tracks = catalog.cached_files(ITEM)
        self.assertEqual(len(tracks), len(valid) + len(invalid))
        for track, value in zip(tracks, valid + invalid):
            with self.subTest(name=track["name"], value=value):
                if int(Path(track["name"]).stem) < len(valid):
                    self.assertEqual(track["length"], value)
                    self.assertEqual(track["size"], value)
                else:
                    self.assertNotIn("length", track)
                    self.assertNotIn("size", track)
        fetcher.assert_not_called()

    def test_fetch_persists_metadata_and_new_catalog_reuses_disk_cache(self):
        payload = {"metadata": {"title": "Synthetic Taraweeh item"}, "files": [
            {"name": "01 Night.mp3", "source": "original", "title": "  Night one  "},
        ]}
        catalog, fetcher = self.make_catalog(payload)
        self.assertIsNone(catalog.cached_files(ITEM))
        fetcher.assert_not_called()
        first = catalog.files(ITEM)
        self.assertEqual(first[0]["title"], "Night one")
        fetcher.assert_called_once_with(ITEM)
        saved, fetched = self.rows(catalog, "SELECT payload, fetched FROM metadata")[0]
        self.assertEqual(json.loads(saved), payload)
        self.assertEqual(fetched, NOW)
        self.assertNotIn("url", payload["files"][0])
        reopened, unused = self.make_catalog(error=AssertionError("cache should persist"))
        self.assertEqual(reopened.cached_files(ITEM), first)
        self.assertEqual(reopened.files(ITEM), first)
        self.assertEqual(reopened.metadata(ITEM), payload)
        self.assertEqual(self.rows(reopened, "SELECT * FROM retries"), [])
        unused.assert_not_called()

    def test_cached_files_honors_age_boundary_without_fetching(self):
        catalog, fetcher = self.make_catalog()
        self.assertIsNone(catalog.cached_files(ITEM, max_age=60))
        self.seed(catalog, {"files": [{"name": "01.mp3", "source": "original"}]},
                  fetched=NOW - 60)
        self.assertEqual(len(catalog.cached_files(ITEM, max_age=61)), 1)
        self.assertIsNone(catalog.cached_files(ITEM, max_age=60))
        self.assertIsNone(catalog.cached_files(ITEM, max_age=59))
        fetcher.assert_not_called()

    def test_stale_tracks_survive_failure_cooldown_and_recover_after_retry(self):
        payload = {"files": [{"name": "01 stale.mp3", "source": "original"}]}
        catalog, failing = self.make_catalog(error=OSError("offline"))
        self.seed(catalog, payload, fetched=0)
        self.assertIsNone(catalog.cached_files(ITEM))
        stale = catalog.files(ITEM)
        self.assertEqual([track["name"] for track in stale], ["01 stale.mp3"])
        failing.assert_called_once_with(ITEM)
        self.assertIsNone(catalog.cached_files(ITEM))
        retry_after = self.rows(catalog, "SELECT retry_after FROM retries")[0][0]
        self.assertGreater(retry_after, NOW)
        reopened, unused = self.make_catalog(error=AssertionError("retry is cooling down"))
        with patch("bot.imaams.time.time", return_value=retry_after - 1):
            self.assertEqual(reopened.files(ITEM), stale)
            self.assertEqual(reopened.metadata(ITEM), payload)
        unused.assert_not_called()
        self.assertEqual(self.rows(catalog, "SELECT fetched FROM metadata"), [(0,)])
        replacement = {"files": [{"name": "02 refreshed.ogg", "source": "original"}]}
        recovered, fetcher = self.make_catalog(replacement)
        with patch("bot.imaams.time.time", return_value=retry_after + 1):
            fresh = recovered.files(ITEM)
            self.assertEqual([track["name"] for track in fresh], ["02 refreshed.ogg"])
            self.assertEqual(recovered.cached_files(ITEM), fresh)
        fetcher.assert_called_once_with(ITEM)
        self.assertEqual(self.rows(recovered, "SELECT * FROM retries"), [])
        self.assertEqual(json.loads(self.rows(recovered, "SELECT payload FROM metadata")[0][0]),
                         replacement)

    def test_invalid_refresh_cannot_replace_valid_stale_metadata(self):
        stale = {"files": [{"name": "01 stale.mp3", "source": "original"}]}
        invalid = [None, {"files": {}}, {"error": "item unavailable", "files": []},
                   {"is_dark": True, "files": []}]
        for index, payload in enumerate(invalid):
            with self.subTest(payload=payload):
                catalog, fetcher = self.make_catalog(payload, path=self.directory / f"stale-{index}.db")
                self.seed(catalog, stale, fetched=0)
                self.assertEqual([track["name"] for track in catalog.files(ITEM)], ["01 stale.mp3"])
                self.assertEqual(catalog.metadata(ITEM), stale)
                fetcher.assert_called_once_with(ITEM)
                saved, fetched = self.rows(catalog, "SELECT payload, fetched FROM metadata")[0]
                self.assertEqual((json.loads(saved), fetched), (stale, 0))
                self.assertIsNone(catalog.cached_files(ITEM))

    def test_cold_cache_failure_is_reported_and_cooldown_does_not_fake_empty_tracks(self):
        catalog, fetcher = self.make_catalog(error=OSError("offline"))
        with self.assertRaisesRegex(OSError, "offline"):
            catalog.files(ITEM)
        self.assertIsNone(catalog.cached_files(ITEM))
        fetcher.assert_called_once_with(ITEM)
        reopened, unused = self.make_catalog({"files": []})
        with self.assertRaisesRegex(RuntimeError, "retry later"):
            reopened.files(ITEM)
        self.assertIsNone(reopened.cached_files(ITEM))
        self.assertEqual(self.rows(reopened, "SELECT * FROM metadata"), [])
        unused.assert_not_called()

    def test_malformed_or_unavailable_disk_cache_is_refetched(self):
        invalid = ["{not json", "[]", "null", '{"files": {}}',
                   '{"is_dark": true, "files": []}', '{"error": "missing", "files": []}']
        replacement = {"files": [{"name": "01 fresh.mp3", "source": "original"}]}
        for index, encoded in enumerate(invalid):
            with self.subTest(encoded=encoded):
                catalog, fetcher = self.make_catalog(replacement,
                                                     path=self.directory / f"corrupt-{index}.db")
                self.seed(catalog, encoded, raw=True)
                self.assertIsNone(catalog.cached_files(ITEM))
                self.assertEqual([track["name"] for track in catalog.files(ITEM)], ["01 fresh.mp3"])
                self.assertEqual(len(catalog.cached_files(ITEM)), 1)
                fetcher.assert_called_once_with(ITEM)
                saved = self.rows(catalog, "SELECT payload FROM metadata")[0][0]
                self.assertEqual(json.loads(saved), replacement)

    def test_unlisted_items_are_rejected_even_when_present_in_disk_cache(self):
        catalog, fetcher = self.make_catalog({"files": []})
        unlisted = ["MakkahTaraweeh1410", "MakkahTaraweeh1411", "MadeenahTaraweeh1414",
                    "MakkahTaraweeh1416", "MakkahTaraweeh1429", "MakkahTaraweeh1439",
                    "MadeenahTaraweeh1438", "MakkahTaraweeh1441", "MadeenahTaraweeh1441",
                    "MakkahTaraweeh1448", "HaramainQuraafi", "../secret", "", None, 42,
                    f"https://archive.org/details/{ITEM}"]
        for identifier in unlisted:
            if isinstance(identifier, str):
                self.seed(catalog, {"files": [{"name": "01.mp3", "source": "original"}]},
                          identifier=identifier)
            for method in (catalog.metadata, catalog.files, catalog.cached_files):
                with self.subTest(identifier=identifier, method=method.__name__):
                    with self.assertRaisesRegex(ValueError, "unknown Archive.org item"):
                        method(identifier)
        fetcher.assert_not_called()
        self.assertEqual(self.rows(catalog, "SELECT * FROM retries"), [])


if __name__ == "__main__":
    unittest.main()
