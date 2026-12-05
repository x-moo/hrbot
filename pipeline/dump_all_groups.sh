#!/usr/bin/env bash
# Dump every label group from menu.json into <out>/<slug>/
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
MENU=${MENU:-$ROOT/work/menu.json}
OUT=${OUT:-$ROOT/haramain/labels}
FEED1=${FEED1:-$ROOT/work/feeds}
FEED2=${FEED2:-$ROOT/work/feeds2}
PAGE_TSV=${PAGE_TSV:-$ROOT/work/page_media.tsv}

GROUPS_FILE="$PWD/.groups.$$"
trap 'rm -f "$GROUPS_FILE"' EXIT
python3 - "$MENU" > "$GROUPS_FILE" <<'PY'
import json, sys
menu = json.load(open(sys.argv[1], encoding="utf-8"))
for g in menu:
    print(g)
PY

n=0
failed=0
while IFS= read -r g; do
  n=$((n+1))
  echo "=== [$n] $g"
  python3 -m pipeline.by_label dump "$g" --menu "$MENU" \
      --feeds "$FEED1" --feeds "$FEED2" --page-tsv "$PAGE_TSV" \
      --out "$OUT" || { echo "!! FAILED: $g"; failed=$((failed+1)); }
done < "$GROUPS_FILE"

echo "ALL_GROUPS_DONE groups=$n failed=$failed"
(( failed == 0 ))
