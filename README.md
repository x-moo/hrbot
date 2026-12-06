# Haramain tools

Harvest media links from haramain.info, import the catalog into SQLite, and serve it through a Telegram bot. The optional leech tool streams bounded downloads in Python and uploads them over MTProto. YouTube links found in a post are kept as reference-only buttons in the detail view — they are never downloaded or proxied.

## Repository layout

```text
archive/       SQLite importer and read-only query repository
bot/           Telegram application and Bot API transport
leech/         CLI orchestration, downloader, formatting and session helper
pipeline/      Sitemap, RSS, page scraping, dump building and link checks
deploy/        systemd service template
docs/          Bot, leech and pipeline guides
tests/         Offline integration and unit tests
config.py      Shared .env loader
start.sh       Single-command startup: deps, bootstrap, foreground bot
```

All commands use the package implementations directly; there are no old-path launchers.

## Setup and run

Requires **Python 3.12 or newer** (`itertools.batched` is used by the page
scraper). The offline test suite is verified on Python 3.13.

Run these commands from the repository root:

```bash
python3 -m venv .venv
mkdir -p .cache/tmp
TMPDIR="$PWD/.cache/tmp" .venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
# Edit .env with your bot configuration, then start (foreground):
PYTHON="$PWD/.venv/bin/python" bash start.sh
```

`start.sh` validates configuration, checks/installs dependencies, harvests the
archive if the database is missing, then runs the bot in the foreground with
unbuffered logs. Set `SWEEP=1` to
include the slower page scrape. Logs go to stdout (redirect them if you need a
file). Set `INSTALL_DEPS=0` to skip the dependency check, `BOOTSTRAP=0` to skip
the initial harvest.

Package entry points:

```bash
python3 -m bot.app
python3 -m archive.import_dump --dump haramain --db archive.db
python3 -m leech.cli https://example.com/lecture.mp3 -c @archive
python3 -m leech.generate_session
bash pipeline/run.sh build
```

## Configuration and runtime files

`.env` is read from the repository root, with the current directory as fallback; existing process environment values win. See [.env.example](.env.example).

Default runtime paths: `archive.db`, `downloads/`, `work/`, and `haramain/` live beneath the repository root. They are ignored by Git. Page-fetch and label-export scratch files use the checkout working directory and are cleaned up. Neither pipeline uses `/tmp`.

`WORK` and `DUMP` override pipeline paths; use absolute paths for overrides. `DB_PATH` and `DOWNLOAD_DIR` configure the other runtime locations. The dump builder validates inputs and stages a replacement before publishing it. `DUMP` must be a dedicated dump directory, not an input directory or the checkout. Failed builds keep the previous dump.

Automatic refresh defaults to **03:00 UTC** when `DB_UPDATE_TIME` is absent.
Set `DB_UPDATE_TIME=` explicitly to disable it. On startup the background worker
catches up if the last successful import predates the latest scheduled run **or**
is older than `DB_UPDATE_MAX_AGE_HOURS` (default 24; `0` disables startup catch-up).
Failures retry after `DB_UPDATE_RETRY_SEC` (default 300 seconds) with exponential
backoff capped at one hour. A shared `DB_UPDATE_TIMEOUT_SEC` (default 7200 seconds)
bounds all refresh stages; timeout kills the process group and frees the lock.
`SWEEP=1` includes the slower page scrape. On storage-limited hosts,
`DB_UPDATE_PRUNE=1` deletes the rebuildable `work/` and `haramain/` output after
the import is committed and verified (failed refreshes keep everything).

Every refresh logs stage start/completion and writes `.update-status.json`
atomically. Inspect it without network access:

```bash
python3 -m bot.update --status
```

The database importer commits rows, UTC `meta.built` and precomputed aggregates
(`meta.stats`, so `/stat` and the year menu never rescan the table) together; a
failed import rolls back, and existing read-only bot connections see the next
successful commit.
Manual refresh uses `python3 -m bot.update` with the same cross-process lock.
See [Botkeep deployment](docs/BOTKEEP.md) and [architecture](docs/ARCHITECTURE.md).

`/latest`, `/date`, and the year/month browser use the complete Gregorian
recording date in a post's slug when available, not Blogger's publication
month in the URL path. An invalid complete date leaves the day unknown; posts
without a recognized complete date retain their available URL/slug fields.
After a date-parser change, reimport an existing dump to rebuild stored dates:

```bash
python3 -m archive.import_dump --dump haramain --db archive.db
```

Use your configured `DUMP` and `DB_PATH` paths if different, and do not run this
alongside a scheduled/manual refresh. A full `python3 -m bot.update` also
rebuilds the dates while refreshing the sources.

## Quran reciters

Use `/imaams` to browse the dedicated Quran recitation catalog: imam → paged
audio tracks. Open the original on Archive.org or tap **Download** to receive
the selected track in the same Telegram chat. `/imaams` is in Telegram's
command menu, not the `/start` screen. Metadata is cached in dedicated tables inside
`archive.db` (or the configured `DB_PATH`); no Archive.org API key or new environment
variable is needed. Separate cache files are not imported or modified.
See [the bot guide](docs/BOT.md#quran-recitations-imaams) for cache and navigation details.

## Taraweeh archives

Use **🌙 Taraweeh** (**Tarawih** in Indonesian) from `/start`, or `/taraweeh`,
then choose Makkah or Madinah → Hijri year → audio track. The curated list
contains 39 Makkah collections (1407–1447 H, excluding 1410–1411) and 37 Madinah
collections (1410–1447 H, excluding 1414), matching the links on
[Haramain.info](http://www.haramain.info/). The 1441 H collections include
Taraweeh and Tahajjud. Track titles, filenames, and counts come from Archive.org;
legacy collections can include extra recordings such as Dua E Qunoot.

Audio pages have five tracks with original links and **Download** buttons using
the existing download queue. Metadata is loaded on demand in a bounded worker and
cached for six hours in dedicated tables inside `archive.db`; cached data remains usable during
Archive.org outages. No additional configuration or API key is needed.
See [the bot guide](docs/BOT.md#taraweeh--taraweeh) for navigation details.

## Development

```bash
mkdir -p .cache/tmp
python3 -m unittest discover -s tests -v
python3 -m compileall -q archive bot leech pipeline config.py
bash -n start.sh pipeline/*.sh
```

Tests use local fixtures and keep temporary directories in `.cache/` beneath this checkout. No Telegram credentials or live archive are required. Install `requirements.txt` first.

## Guides

- [Bot commands and operation](docs/BOT.md)
- [Leech configuration and CLI](docs/LEECH.md)
- [Harvest pipeline](docs/pipeline.md)
- [systemd template](deploy/haramain-bot.service)

The service template must be edited for your checkout and Python interpreter. Live scraping, Telegram polling, and uploads require network access and appropriate configuration; they are not part of the offline test suite.
