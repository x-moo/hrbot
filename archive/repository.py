"""Read-only SQLite queries for the media archive."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

PAGE_SIZE = 5


def _read_metadata(db):
    """Read and validate one import's metadata in a single SQLite snapshot."""
    metadata = dict(db.execute("SELECT k, v FROM meta WHERE k IN ('rows', 'built', 'stats')"))
    if metadata.keys() != {"rows", "built", "stats"}:
        raise ValueError("archive metadata requires rows, built and stats")
    built = datetime.fromisoformat(metadata["built"])
    if built.utcoffset() is None:
        raise ValueError("archive built timestamp must be timezone-aware")
    payload = json.loads(metadata["stats"])
    required = {"total", "unique", "min_year", "max_year", "kinds", "years"}
    if not isinstance(payload, dict) or not required <= payload.keys():
        raise ValueError("archive stats are incomplete")
    if any(type(payload[key]) is not int or payload[key] < 0 for key in ("total", "unique")):
        raise ValueError("archive stats counts must be nonnegative integers")
    if int(metadata["rows"]) != payload["total"] or payload["unique"] > payload["total"]:
        raise ValueError("archive row counts are inconsistent")
    if any(payload[key] is not None and type(payload[key]) is not int
           for key in ("min_year", "max_year")):
        raise ValueError("archive year bounds must be integers or null")
    kinds, years = payload["kinds"], payload["years"]
    if not isinstance(kinds, dict) or any(
        type(count) is not int or count < 0 for count in kinds.values()
    ):
        raise ValueError("archive kind counts must be nonnegative integers")
    if not payload["unique"] <= sum(kinds.values()) <= payload["total"] or any(
        count > payload["unique"] for count in kinds.values()
    ):
        raise ValueError("archive kind counts are inconsistent")
    if not isinstance(years, list) or any(
        not isinstance(pair, list) or len(pair) != 2
        or type(pair[0]) is not int or type(pair[1]) is not int or pair[1] < 0
        for pair in years
    ):
        raise ValueError("archive year counts must be integer pairs")
    year_numbers = [year for year, _ in years]
    if year_numbers != sorted(set(year_numbers), reverse=True):
        raise ValueError("archive years must be distinct and newest first")
    bounds = (year_numbers[-1], year_numbers[0]) if years else (None, None)
    if bounds != (payload["min_year"], payload["max_year"]):
        raise ValueError("archive year bounds are inconsistent")
    return payload, metadata["built"]


def database_usable(path):
    """True only for the current schema and complete import metadata."""
    target = Path(path)
    try:
        with closing(
            sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            db.execute("BEGIN")
            for table, required in (
                ("media", {"id", *(name.strip() for name in Archive.COLS.split(","))}),
                ("meta", {"k", "v"}),
                ("video", {"post", "url"}),
            ):
                columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                if not required <= columns:
                    return False
            _read_metadata(db)
        return True
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return False


class Archive:
    """Read-only view over the SQLite dump produced by import_dump.py."""

    COLS = "url, post, kind, year, month, day, slug, fname"

    def __init__(self, path):
        self.db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        self.db.row_factory = sqlite3.Row
        self._metadata_cache = None

    def _metadata(self):
        version = self.db.execute("PRAGMA data_version").fetchone()[0]
        if self._metadata_cache is None or self._metadata_cache[0] != version:
            payload, built = _read_metadata(self.db)
            self._metadata_cache = (version, payload, built)
        return self._metadata_cache[1:]

    def stats(self):
        payload, _ = self._metadata()
        totals = (payload["total"], payload["unique"], payload["min_year"], payload["max_year"])
        return totals, dict(payload["kinds"])

    def built(self):
        """Timezone-aware timestamp of the last committed import."""
        return self._metadata()[1]

    def latest(self, n=5):
        return self.db.execute(
            f"SELECT {self.COLS} FROM media "
            "ORDER BY year DESC, month DESC, day DESC, id DESC LIMIT ?",
            (n,),
        ).fetchall()

    def videos_for(self, post):
        """YouTube references for a post, separate from downloadable media."""
        if not post:
            return []
        rows = self.db.execute(
            "SELECT url FROM video WHERE post=? ORDER BY url", (post,)
        ).fetchall()
        return [row[0] for row in rows]

    # --- paged variants: (rows, total) so a caller can show "page i/n" ---
    def by_date_page(self, y, m, d=None, page=1):
        where, args = "year=? AND month=?", [y, m]
        if d:
            where, args = where + " AND day=?", args + [d]
        total = self.db.execute(
            f"SELECT COUNT(*) FROM media WHERE {where}", args
        ).fetchone()[0]
        rows = self.db.execute(
            f"SELECT {self.COLS} FROM media WHERE {where} ORDER BY id LIMIT ? OFFSET ?",
            args + [PAGE_SIZE, (page - 1) * PAGE_SIZE],
        ).fetchall()
        return rows, total

    def search_page(self, terms, page=1):
        where = ["(slug LIKE ? OR fname LIKE ?)"] * len(terms)
        args = [f"%{t}%" for t in terms for _ in (0, 1)]
        cond = " AND ".join(where)
        total = self.db.execute(
            f"SELECT COUNT(*) FROM media WHERE {cond}", args
        ).fetchone()[0]
        rows = self.db.execute(
            f"SELECT {self.COLS} FROM media WHERE {cond} LIMIT ? OFFSET ?",
            args + [PAGE_SIZE, (page - 1) * PAGE_SIZE],
        ).fetchall()
        return rows, total

    def year_stats(self, y):
        return self.db.execute(
            "SELECT kind, COUNT(DISTINCT url) FROM media WHERE year=? GROUP BY kind",
            (y,),
        ).fetchall()

    # --- year browser: years -> months -> paged items ---
    def years(self):
        """[(year, url count)] newest first."""
        payload, _ = self._metadata()
        return [(year, count) for year, count in payload["years"]]

    def months_of(self, y):
        """[(month, url count)] for one year, oldest first."""
        return self.db.execute(
            "SELECT month, COUNT(DISTINCT url) FROM media "
            "WHERE year=? AND month IS NOT NULL GROUP BY month ORDER BY month",
            (y,),
        ).fetchall()
