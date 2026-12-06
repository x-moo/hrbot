#!/usr/bin/env python3
"""Import a dump tree (built by build_dump.py) into SQLite for the bot.

    python3 -m archive.import_dump --dump haramain --db archive.db

Required inputs: <dump>/csv/catalog.csv  (year,type,url,host,source_post)
                 <dump>/csv/videos.csv   (source_post,video_url)

DB schema: `media` (id, url, post, kind, year, month, day, slug, fname),
`video` references and `meta` (row count, import time, precomputed aggregates).
~100K rows -> a few MB.
"""

import argparse
import csv
import datetime
import itertools
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

YMD_RE = re.compile(r"/(\d{4})/(\d{2})/([^/]+?)\.html?$")
MONTHS = {name: number for number, name in enumerate(
    "january february march april may june july august september october "
    "november december".split(), 1
)}
RECORDING_DATE_RE = re.compile(
    r"(?:^|-)(\d{1,2})(?:st|nd|rd|th)?-(" + "|".join(MONTHS)
    + r")-((?:19|20)\d{2})(?=[_-]|$)", re.I | re.ASCII
)


def parse_post(post_url):
    """Post URL -> (year, month, day, slug); all None/'' if no match.

    Prefer the complete Gregorian recording date in the slug: Blogger's
    year/month path can instead describe a later publication date.
    """
    m = YMD_RE.search(post_url)
    if not m:
        return None, None, None, ""
    slug = m.group(3)
    recorded = RECORDING_DATE_RE.search(slug)
    if recorded:
        try:
            date = datetime.date(int(recorded.group(3)),
                                 MONTHS[recorded.group(2).lower()],
                                 int(recorded.group(1)))
        except ValueError:
            # Do not turn an invalid date or an unrelated Hijri day into a
            # plausible Gregorian recording date.
            return int(m.group(1)), int(m.group(2)), None, slug
        return date.year, date.month, date.day, slug
    dm = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\b", slug)
    day = int(dm.group(1)) if dm else None
    return int(m.group(1)), int(m.group(2)), day, slug


def fname_of(url):
    path = url.split("?", 1)[0].split("#", 1)[0]
    return path.rsplit("/", 1)[-1].lower()


def collect_videos(dump_dir):
    """Yield (post, url) YouTube references from the required videos.csv."""
    videos = os.path.join(dump_dir, "csv", "videos.csv")
    with open(videos, newline="", encoding="utf-8", errors="ignore") as f:
        reader = csv.reader(f)
        if next(reader, None) != ["source_post", "video_url"]:
            raise ValueError("videos.csv requires the source_post,video_url header")
        for row in reader:
            if len(row) < 2:
                continue
            post, url = row[0].strip(), row[1].strip()
            if post.startswith(("http://", "https://")) and url.startswith(
                "https://www.youtube.com/watch?v="
            ):
                yield post, url


def collect_rows(dump_dir):
    """Yield (url, post, kind) from the current catalog.csv."""
    catalog = os.path.join(dump_dir, "csv", "catalog.csv")
    with open(catalog, newline="", encoding="utf-8", errors="ignore") as f:
        for r in csv.reader(f):
            if len(r) != 5:
                raise ValueError("catalog.csv rows must have five columns")
            # header: year,type,url,host,source_post -> skipped via r[1]
            if r[1] in ("audio", "video"):
                yield r[2], r[4], r[1]


def import_catalog(dump_dir, database):
    """Publish rows and metadata in one transaction without replacing the DB inode.

    WAL readers continue seeing the old catalog until commit; exceptions roll
    back DELETE/INSERT/metadata together. Keeping the file (rather than rename)
    also keeps long-lived bot connections attached to the refreshed database.
    """
    rows = iter(collect_rows(dump_dir))
    first = next(rows, None)
    if first is None:
        raise ValueError(f"no media rows found. Check {dump_dir}/csv/catalog.csv")
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database, timeout=30)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS media (
                id INTEGER PRIMARY KEY, url TEXT NOT NULL, post TEXT NOT NULL,
                kind TEXT, year INT, month INT, day INT, slug TEXT, fname TEXT)""")
            db.execute("DELETE FROM media")
            count, batch = 0, []
            for url, post, kind in itertools.chain((first,), rows):
                if not url or not url.lower().startswith(("http://", "https://")):
                    raise ValueError("catalog contains an invalid media URL")
                y, month, day, slug = parse_post(post)
                batch.append((url, post, kind, y, month, day, slug, fname_of(url)))
                count += 1
                if len(batch) >= 5000:
                    db.executemany(
                        "INSERT INTO media VALUES (NULL,?,?,?,?,?,?,?,?)", batch
                    )
                    batch.clear()
            if batch:
                db.executemany("INSERT INTO media VALUES (NULL,?,?,?,?,?,?,?,?)", batch)
            for name, columns in (
                ("slug", "slug"),
                ("ymd", "year, month, day"),
                ("kind", "kind"),
            ):
                db.execute(
                    f"CREATE INDEX IF NOT EXISTS idx_media_{name} ON media({columns})"
                )
            db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
            # YouTube references live apart from media: they are never offered
            # for download, only as source buttons in the detail view.
            db.execute("""CREATE TABLE IF NOT EXISTS video (
                post TEXT NOT NULL, url TEXT NOT NULL, PRIMARY KEY (post, url))""")
            db.execute("DELETE FROM video")
            videos = list(dict.fromkeys(collect_videos(dump_dir)))
            if videos:
                db.executemany("INSERT OR IGNORE INTO video VALUES (?,?)", videos)
            built = datetime.datetime.now(datetime.timezone.utc).isoformat(
                timespec="seconds"
            )
            # Precompute the aggregates the bot reads on every /stat and year
            # menu: COUNT(DISTINCT url) scans the whole table, so doing it once
            # here keeps those screens at O(1) instead of hundreds of ms.
            unique = db.execute("SELECT COUNT(DISTINCT url) FROM media").fetchone()[0]
            summary = {
                "total": count,
                "unique": unique,
                "min_year": db.execute("SELECT MIN(year) FROM media").fetchone()[0],
                "max_year": db.execute("SELECT MAX(year) FROM media").fetchone()[0],
                "kinds": dict(
                    (str(kind), number) for kind, number in db.execute(
                        "SELECT kind, COUNT(DISTINCT url) FROM media GROUP BY kind"
                    )
                ),
                "years": [
                    [int(year), number] for year, number in db.execute(
                        "SELECT year, COUNT(DISTINCT url) FROM media "
                        "WHERE year IS NOT NULL GROUP BY year ORDER BY year DESC"
                    )
                ],
            }
            db.executemany(
                "INSERT OR REPLACE INTO meta VALUES (?,?)",
                [
                    ("rows", str(count)),
                    ("built", built),
                    ("stats", json.dumps(summary, sort_keys=True)),
                ],
            )
            db.commit()
        except BaseException:
            db.rollback()
            raise
        # Do not force WAL truncation while other read transactions are active.
        db.execute("PRAGMA wal_checkpoint(PASSIVE)")
    return {"rows": count, "unique_urls": unique, "videos": len(videos), "built": built}


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--dump", required=True, help="dump dir (from build_dump.py)")
    parser.add_argument("--db", default="archive.db", help="output sqlite path")
    args = parser.parse_args()
    try:
        result = import_catalog(args.dump, args.db)
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f"import failed: {exc}\n")
    print(
        f"import done: {result['rows']} rows ({result['unique_urls']} unique urls,"
        f" {result['videos']} youtube links) -> {args.db}",
        flush=True,
    )


if __name__ == "__main__":
    main()
