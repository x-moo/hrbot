# pipeline/ — haramain.info media-archive pipeline

Stage-by-stage tools for harvesting media URLs from a Blogger archive.
Run package commands from the repository root; shell entrypoints resolve it
automatically. Direct-file Python commands and old `scripts/` launchers are removed.

## Stages

- Sitemap: `python3 -m pipeline.sitemap_posts -o work/posts.txt`.
- RSS: `python3 -m pipeline.feed_dump global -d work/feeds`, then
  `python3 -m pipeline.feed_dump fill -d work/feeds --posts work/posts.txt`.
- Page scraping: `python3 -m pipeline.scrape_pages probe work/posts.txt -n 30`,
  then `sweep`, `residue`, or `one` as needed; inspect each subcommand's `--help`.
- Build: `python3 -m pipeline.build_dump --posts work/posts.txt --feeds work/feeds --out haramain`.
  Add `--page-tsv work/page_media.tsv` when a page sweep exists.
- Link checks: `python3 -m pipeline.check_links haramain --hist` or `-n 120`.
- Label exports: `python3 -m pipeline.by_label` provides `menu`, `show`, `dump`,
  and `summary`; `bash pipeline/dump_all_groups.sh` exports every menu group.
- Orchestration: `bash pipeline/run.sh [sitemap|feed|scrape|sweep|build|check|all]`.
- Shared URL hygiene and classification: `pipeline/common.py`.

Use `python3 -m bot.update` for the locked standard refresh including transactional
SQLite import. It skips page sweeping unless `SWEEP=1`. `pipeline/run.sh all`
includes page sweeping and link checks. Do not run overlapping stages against
the same work and dump directories.

## The order matters

```
sitemap  →  feed  →  reconcile  →  page-sweep  →  build  →  verify
 (ground     (cheap   (sitemap −     (residue     (tree +    (link
  truth)     bulk)     feed = gap)    only)        asserts)    health)
```

1. **Ground truth first.** The feed caps depth and silently omits old
   posts. The sitemap list is the denominator for every coverage claim.
2. **Cheapest structured route.** Global feed pagination, then month-window
   fills (`published-min/max`) for only the months that still miss posts.
3. **Reconcile before scaling.** `set(sitemap) − set(feed)` grouped by
   year-month is the map of what to fetch next.
4. **Gate page scraping on a sample** (`probe -n 30`) first: a broken regex,
   an undecoded body and a genuinely empty post can all produce zero rows.
   A sweep skips posts already represented in its page-media TSV, not all posts
   represented in RSS. An empty TSV can therefore trigger a full sitemap sweep.
   Feed coverage does not prove that every post exposes a downloadable media URL.
5. **Build with assertions, never hand-filtered afterwards.** Excluded
   hosts (youtube/google), glued two-href URLs, and malformed URLs are all
   asserted at build time — the script refuses to finish if any leak.
   YouTube links are the one exception kept on purpose: they are recorded as
   references in `csv/videos.csv` (`source_post,video_url`) and never enter
   the media catalog, because the bot only links to them. Import requires both
   `csv/catalog.csv` (`year,type,url,host,source_post`) and `csv/videos.csv`
   (a header-only videos file is valid); there is no TSV-only import fallback.

## Conventions

- Output of stage 3: TSV rows `media_url <TAB> post_url`, appended and
  resumable (a page already listed in the TSV is skipped, so re-running a
  sweep only retries the pages that yielded nothing).
- Sitemap/feed text requests use urllib; page scraping uses `curl --compressed`.
  Undecoded gzip extracts zero matches, which looks like "no media on this page".
- Parallel fetches use per-task temp files (a shared path races silently).
- Page-fetch scratch files and the label-group scratch list use the checkout
  working directory and are removed after use. Neither uses `/tmp`.
- `WORK` selects raw data (default `work/`); `DUMP` selects the main dump
  (default `haramain/`). Use dedicated, nonoverlapping absolute override paths.
- `work/feeds2` remains an optional supplemental feed directory. The label-export
  script's `OUT` is its separate labels output directory, not an alias for `DUMP`.
- URL hygiene lives in `common.py`: `unglue()` splits jammed hrefs,
  nested players (`?theFile=<url>`) are unwrapped, literal spaces in
  broken `src=` attrs become `%20`.

## Reuse on another site

```bash
SITE=https://example.blogspot.com bash pipeline/run.sh all
```

Only `sitemap_posts.py` and `feed_dump.py` know about Blogger; `scrape_pages.py`
(`probe|sweep|residue|one`), `build_dump.py` and `check_links.py` are
site-agnostic — pass `--posts`, `--feeds`, `--page-tsv`, `--site`.
