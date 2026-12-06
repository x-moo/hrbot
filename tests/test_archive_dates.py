"""Recording dates must not be assembled from different publication dates."""

import csv
import tempfile
import unittest
from pathlib import Path

from archive.import_dump import import_catalog, parse_post
from archive.repository import Archive

ROOT = Path(__file__).resolve().parents[1]


class RecordingDateTests(unittest.TestCase):
    def test_complete_gregorian_date_stays_together(self):
        cases = [
            ("2026/12", "makkah-maghrib-30th-november-2026", (2026, 11, 30)),
            ("2023/01", "makkah-isha-31st-december-2022", (2022, 12, 31)),
            ("2026/12", "makkah-maghrib-30th-november-2026_123", (2026, 11, 30)),
            ("2012/01", "6th-safar-1433-31st-december-2011", (2011, 12, 31)),
            ("2024/03", "fajr-29th-february-2024", (2024, 2, 29)),
            ("2026/12", "fajr-5-DECEMBER-2026", (2026, 12, 5)),
        ]
        for path, slug, expected in cases:
            with self.subTest(slug=slug):
                self.assertEqual(parse_post(f"https://site.example/{path}/{slug}.html"),
                                 (*expected, slug))

    def test_posts_without_complete_gregorian_dates_keep_available_fields(self):
        cases = [
            ("2026/10", "fajr-7th-october", (2026, 10, 7)),
            ("2026/11", "fajr-24th", (2026, 11, 24)),
            ("2026/11", "quran-recitation", (2026, 11, None)),
            ("2008/03", "1st-march-1429-23rd-safar-2008", (2008, 3, 1)),
        ]
        for path, slug, expected in cases:
            with self.subTest(slug=slug):
                self.assertEqual(parse_post(f"https://site.example/{path}/{slug}.html"),
                                 (*expected, slug))
        self.assertEqual(parse_post("https://site.example/not-a-post"),
                         (None, None, None, ""))

    def test_unicode_month_variants_keep_available_fields(self):
        slugs = [
            "fajr-5th-apr\u0131l-2026",
            "fajr-5th-APR\u0130L-2026",
            "fajr-5th-\u017feptember-2026",
        ]
        for slug in slugs:
            with self.subTest(slug=slug):
                self.assertEqual(parse_post(f"https://site.example/2026/12/{slug}.html"),
                                 (2026, 12, 5, slug))

    def test_invalid_gregorian_date_does_not_become_a_different_recording_date(self):
        cases = [
            ("2020/05", "8th-ramadan-1441-31st-april-2020"),
            ("2022/03", "28th-rajjab-1443-29th-february-2022"),
            ("2009/05", "0th-may-2009-13th-jumada-al-ula-1430"),
        ]
        for path, slug in cases:
            with self.subTest(slug=slug):
                year, month = map(int, path.split("/"))
                self.assertEqual(parse_post(f"https://site.example/{path}/{slug}.html"),
                                 (year, month, None, slug))

    def test_latest_uses_recording_month_instead_of_publication_month(self):
        new_file = "sheikhshamsaan_maghrib-2026-12-05.mp3"
        old_file = "sheikhshamsaan_maghrib-2026-11-30.mp3"
        new_post = "http://www.haramain.info/2026/12/makkah-maghrib-05th-december-2026.html"
        old_post = "http://www.haramain.info/2026/12/makkah-maghrib-30th-november-2026.html"
        with tempfile.TemporaryDirectory(dir=ROOT / ".cache") as directory:
            root = Path(directory)
            (root / "csv").mkdir()
            (root / "csv/videos.csv").write_text("source_post,video_url\n")
            with (root / "csv/catalog.csv").open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["year", "type", "url", "host", "source_post"])
                # Import the older recording last so insertion ID cannot hide the bug.
                for filename, post in ((new_file, new_post), (old_file, old_post)):
                    writer.writerow([2026, "audio", "https://media.example/" + filename,
                                     "media.example", post])
            database = root / "archive.db"
            import_catalog(root, database)
            archive = Archive(database)
            try:
                self.assertEqual([row["fname"] for row in archive.latest(2)],
                                 [new_file, old_file])
                november, total = archive.by_date_page(2026, 11, 30)
                self.assertEqual(total, 1)
                self.assertEqual(november[0]["post"], old_post)
                self.assertEqual(november[0]["url"], "https://media.example/" + old_file)
                self.assertEqual(archive.by_date_page(2026, 12, 30)[1], 0)
            finally:
                archive.db.close()


if __name__ == "__main__":
    unittest.main()
