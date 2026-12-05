#!/usr/bin/env bash
# End-to-end pipeline for the haramain.info media archive.
# Every stage is independently re-runnable; each step checks its own input.
#
#   ./pipeline/run.sh        # full run into ./haramain
#   ./pipeline/run.sh build  # just rebuild the dump from already-collected data
#   ./pipeline/run.sh check  # just verify the finished dump
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
PY=${PYTHON:-python3}
SITE=${SITE:-http://www.haramain.info}
DUMP=${DUMP:-$ROOT/haramain}
WORK=${WORK:-$ROOT/work}       # collected raw data lives here
FEEDS="$WORK/feeds"            # stage-2 output (global + month fills)
FEEDS_EXTRA="$WORK/feeds2"     # optional second feed dir (month-window fills)
PAGES="$WORK/page_media.tsv"   # stage-3 output
POSTS="$WORK/posts.txt"        # stage-1 output

# build: feed args from whichever dirs exist (bash array, safe splitting)
FEED_ARGS=()
for d in "$FEEDS" "$FEEDS_EXTRA"; do
  [ -d "$d" ] && FEED_ARGS+=(--feeds "$d")
done
[ ${#FEED_ARGS[@]} -eq 0 ] && FEED_ARGS=(--feeds "$FEEDS")

mkdir -p "$WORK"

case "${1:-all}" in
  sitemap)
    "$PY" -m pipeline.sitemap_posts --site "$SITE" -o "$POSTS"
    ;;
  feed)
    # NB: `global` paginates serially (no -j flag exists there); only `fill`
    # takes -j. Passing -j to global aborts the whole stage with argparse error.
    "$PY" -m pipeline.feed_dump global -d "$FEEDS" --site "$SITE"
    "$PY" -m pipeline.feed_dump fill   -d "$FEEDS" --site "$SITE" --posts "$POSTS" -j 4
    ;;
  scrape)
    # gate on a sample first -- a broken regex and a site with no media
    # both look like zero rows at scale (see docs/pipeline.md step 3)
    "$PY" -m pipeline.scrape_pages probe "$POSTS" -n 30
    ;;
  sweep)
    "$PY" -m pipeline.scrape_pages sweep "$POSTS" -o "$PAGES" -j 6
    "$PY" -m pipeline.scrape_pages residue "$POSTS" -o "$PAGES" \
        --empty-out "$WORK/posts_without_media.txt" \
        --unfetchable-out "$WORK/posts_unfetchable.txt"
    ;;
  build)
    PAGE_ARGS=()
    if [ -f "$PAGES" ]; then PAGE_ARGS=(--page-tsv "$PAGES"); fi
    "$PY" -m pipeline.build_dump --posts "$POSTS" "${FEED_ARGS[@]}" \
        "${PAGE_ARGS[@]}" --out "$DUMP" --site "$SITE"
    ;;
  check)
    "$PY" -m pipeline.check_links "$DUMP" --hist
    "$PY" -m pipeline.check_links "$DUMP" -n 120
    ;;
  all)
    bash "$ROOT/pipeline/run.sh" sitemap
    bash "$ROOT/pipeline/run.sh" feed
    bash "$ROOT/pipeline/run.sh" sweep
    bash "$ROOT/pipeline/run.sh" build
    bash "$ROOT/pipeline/run.sh" check
    ;;
  *)
    echo "usage: $0 [sitemap|feed|scrape|sweep|build|check|all]" >&2
    exit 2
    ;;
esac
echo "OK (${1:-all})"
