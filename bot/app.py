#!/usr/bin/env python3
"""Telegram bot for the haramain.info media archive (stdlib + requests).

Commands:
    /start /help         command list
    /latest [n]          most recent media (default 5, max 10)
    /date YYYY-MM-DD     media from one date
    /search <word...>    search file names/slugs
    /year <yyyy>         per-year summary
    /stat                archive statistics
    /taraweeh            Makkah and Madinah Taraweeh audio by Hijri year
    Archive results include download buttons.

`/date` and `/search` results are paged (PAGE_SIZE per message) with inline
⬅️ Back / Next ➡️ buttons that re-render the message in place.

Config (.env next to the script, or env vars):
    BOT_TOKEN       token from @BotFather   (required)
    DB_PATH         path to archive.db      (default: next to this script)
    POLL_SEC        poll interval           (default: 3)
    LONGPOLL_SEC    long-poll timeout       (default: 25)
    POLL_BACKOFF_MAX_SEC maximum network-error retry wait (default: 300)
    DB_UPDATE_TIME daily database update time in UTC (default: disabled)
"""

import itertools
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context, ContextVar
import secrets
import os
import re
from archive.repository import Archive, PAGE_SIZE, database_usable
import sys
import threading
import time
from pathlib import Path
from config import load_env

from bot.telegram import NO_PREVIEW, TgError, tg_call, send, send_long
from bot.i18n import Preferences, language, translate, localize_markup
from bot.commands import configure_menu
from bot.ui import HOME, compact_text
from bot.imaams import ImaamsCatalog
from bot.taraweeh import TaraweehCatalog
from bot import imaams_ui, taraweeh_ui
from bot.update import refresh_if_stale, run_update

preferences = Preferences()
current_chat = ContextVar("current_chat", default=None)
_DOWNLOADS = {}
_DOWNLOAD_LOCK = threading.Lock()


def _remember_downloads(rows, chat):
    """Store opaque, expiring URL snapshots and return their keys in order."""
    keys = []
    with _DOWNLOAD_LOCK:
        now = time.time()
        for key in [k for k, value in _DOWNLOADS.items() if value["expires"] < now]:
            del _DOWNLOADS[key]
        for row in rows:
            if not row["url"].lower().startswith(("http://", "https://")):
                keys.append(None)
                continue
            key = secrets.token_urlsafe(12)
            _DOWNLOADS[key] = {
                "chat": chat,
                "url": row["url"],
                "row": dict(row),
                "expires": now + VIEW_TTL,
            }
            keys.append(key)
    return keys


def _download_rows(rows, chat):
    rows = list(rows)
    return [
        [{"text": compact_text(row["fname"], fallback=translate("Recording")),
          "callback_data": "item:" + key}]
        for row, key in zip(rows, _remember_downloads(rows, chat))
        if key
    ]


_MENU_CACHE = {}


def _configure_menu(token, **options):
    """Menu setup failure must not prevent normal bot operation."""
    key = (
        token,
        options.get("chat"),
        options.get("code", "id"),
        options.get("private", False),
    )
    if _MENU_CACHE.get(key, 0) > time.monotonic():
        return
    try:
        configure_menu(token, tg_call, **options)
        for cached in list(_MENU_CACHE):
            if cached[:2] == key[:2]:
                del _MENU_CACHE[cached]
        _MENU_CACHE[key] = time.monotonic() + 3600
    except (TgError, RuntimeError) as error:
        print(f"command menu setup failed: {error}", flush=True)


HERE = Path(__file__).resolve().parents[1]
VIEW_TTL = 900  # seconds a result message's buttons keep working
_LEECH_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="leech")
# Both Archive.org catalogs share a bounded worker and per-message generations.
# Slow metadata requests must never block polling or overwrite a newer screen.
imaams_catalog = None
taraweeh_catalog = None
_IMAAMS_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="imaams")
_IMAAMS_SLOTS = threading.BoundedSemaphore(4)
_IMAAMS_GENERATIONS = {}
_IMAAMS_GENERATION_LOCK = threading.Lock()
_IMAAMS_GENERATION_IDS = itertools.count(1)


def _imaams_generation(chat, message_id):
    key = (chat, message_id)
    with _IMAAMS_GENERATION_LOCK:
        return _IMAAMS_GENERATIONS.get(key, 0)


def _invalidate_imaams(chat, message_id):
    key = (chat, message_id)
    with _IMAAMS_GENERATION_LOCK:
        generation = next(_IMAAMS_GENERATION_IDS)
        _IMAAMS_GENERATIONS[key] = generation
        if len(_IMAAMS_GENERATIONS) > 1000:
            oldest = next(iter(_IMAAMS_GENERATIONS))
            if oldest != key:
                del _IMAAMS_GENERATIONS[oldest]
        return generation


def _catalog_database_path():
    """Share the configured archive database and migrate older cache files."""
    from config import Settings, load_env
    from bot.imaams import RECITER_BY_ID, migrate_legacy_caches
    from bot.taraweeh import TARAWEEH_BY_ID

    load_env(HERE)
    database = Settings.from_env(root=HERE).db_path
    migrate_legacy_caches(database, (
        (HERE / "imaams-cache.db", RECITER_BY_ID),
        (HERE / "taraweeh-cache.db", TARAWEEH_BY_ID),
    ))
    return database


def _send_imaams(token, chat, data, edit_of=None, generation=None):
    if generation is not None and _imaams_generation(chat, edit_of) != generation:
        return
    global imaams_catalog
    try:
        if data.startswith("im:r:") and imaams_catalog is None:
            imaams_catalog = ImaamsCatalog(_catalog_database_path())
        rendered = imaams_ui.render(
            data, imaams_catalog, lambda rows: _remember_downloads(rows, chat)
        )
    except Exception as exc:
        print(f"imaams catalog error: {type(exc).__name__}", flush=True)
        rendered = imaams_ui.unavailable(data)
    if rendered is not None:
        if generation is not None and _imaams_generation(chat, edit_of) != generation:
            return
        text, markup = rendered
        _push(token, chat, text, markup, edit_of=edit_of, plain=True)


def _send_taraweeh(token, chat, data, edit_of=None, generation=None):
    if generation is not None and _imaams_generation(chat, edit_of) != generation:
        return
    global taraweeh_catalog
    try:
        if data.startswith("tw:f:") and taraweeh_catalog is None:
            taraweeh_catalog = TaraweehCatalog(_catalog_database_path())
        rendered = taraweeh_ui.render(
            data, taraweeh_catalog, lambda rows: _remember_downloads(rows, chat)
        )
    except Exception as exc:
        print(f"taraweeh catalog error: {type(exc).__name__}", flush=True)
        rendered = taraweeh_ui.unavailable(data)
    if rendered is not None:
        if generation is not None and _imaams_generation(chat, edit_of) != generation:
            return
        text, markup = rendered
        _push(token, chat, text, markup, edit_of=edit_of, plain=True)


def _queue_catalog(token, chat, data, edit_of, sender, ui):
    generation = _invalidate_imaams(chat, edit_of)
    if not _IMAAMS_SLOTS.acquire(blocking=False):
        text, markup = ui.unavailable(data, busy=True)
        _push(token, chat, text, markup, edit_of=edit_of, plain=True)
        return

    def work():
        try:
            sender(token, chat, data, edit_of, generation)
        except Exception as exc:
            print(f"archive catalog send error: {type(exc).__name__}", flush=True)
        finally:
            _IMAAMS_SLOTS.release()

    try:
        _IMAAMS_EXECUTOR.submit(copy_context().run, work)
    except Exception:
        _IMAAMS_SLOTS.release()
        text, markup = ui.unavailable(data)
        _push(token, chat, text, markup, edit_of=edit_of, plain=True)


def _queue_imaams(token, chat, data, edit_of):
    _queue_catalog(token, chat, data, edit_of, _send_imaams, imaams_ui)


def _queue_taraweeh(token, chat, data, edit_of):
    _queue_catalog(token, chat, data, edit_of, _send_taraweeh, taraweeh_ui)


def fmt_count(n):
    """Compact count for a button label: 947, 1.2k, 12k."""
    if n < 1000:
        return str(n)
    if n < 10000:
        return f"{n / 1000:.1f}k".replace(".0k", "k")
    return f"{n // 1000}k"


# --- paged result views (Next/Back inline buttons) ----------------------------
_VIEWS = {}  # (chat_id, message_id) -> {"spec": ..., "expires": t}
_VIEW_LOCK = threading.Lock()


def _remember(chat, message_id, spec):
    with _VIEW_LOCK:
        now = time.time()
        for k in [k for k, v in _VIEWS.items() if v["expires"] < now]:
            _VIEWS.pop(k, None)  # expired views are dropped lazily
        _VIEWS[(chat, message_id)] = {"spec": spec, "expires": now + VIEW_TTL}


def _recall(chat, message_id):
    with _VIEW_LOCK:
        v = _VIEWS.get((chat, message_id))
        if not v or v["expires"] < time.time():
            return None
        return v["spec"]


def _mk(rows):
    """Inline keyboard from rows, dropping empty ones."""
    return {"inline_keyboard": [r for r in rows if r]}


def _pager_rows(page, pages, prev_data, next_data, extra=()):
    """Back · counter · Next row (only the buttons that apply) + extra rows."""
    if pages <= 1:
        return _mk(list(extra)) if extra else None
    row = []
    if page > 1:
        row.append({"text": "⬅️ Back", "callback_data": prev_data})
    row.append({"text": f"📄 {page}/{pages}", "callback_data": "c:x"})
    if page < pages:
        row.append({"text": "Next ➡️", "callback_data": next_data})
    return _mk([row, *extra])


def _grid(items, per_row=3, extra=()):
    """Lay [{text, callback_data}] out in rows of `per_row`."""
    rows = [items[i : i + per_row] for i in range(0, len(items), per_row)]
    return _mk([*rows, *extra])


def menu_markup():
    """Show the primary actions and a direct entry to the Taraweeh archive."""
    return _mk(
        [
            [
                {"text": "🆕 Latest", "callback_data": "c:latest"},
                {"text": "🔎 Search", "callback_data": "c:search"},
            ],
            [
                {"text": "❓ Help", "callback_data": "c:help"},
                {"text": "🌐 Language", "callback_data": "c:language"},
            ],
            [{"text": "🌙 Taraweeh", "callback_data": "tw:home"}],
        ]
    )


def years_markup(db, more_rows=()):
    """One button per year (newest first), 3 per row."""
    items = [
        {"text": f"{y} ({fmt_count(n)})", "callback_data": f"c:y:{y}"}
        for y, n in db.years()
    ]
    return _grid(items, 3, (*more_rows, [HOME]))


def months_markup(db, y, extra=()):
    """One button per month of `y`, 3 per row."""
    names = (
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "May",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Oct",
        "Nov",
        "Dec",
    )
    items = [
        {"text": f"{names[m - 1]} ({fmt_count(n)})", "callback_data": f"c:m:{y}:{m}"}
        for m, n in db.months_of(y)
    ]
    return _grid(
        items, 3, (*extra, [{"text": "⬅️ Years", "callback_data": "c:years"}, HOME])
    )


def _render(spec, page, db):
    """-> (markdown text, reply_markup or None) for one page of a stored view."""
    kind = spec["kind"]
    if kind == "search":
        fetch = lambda p: db.search_page(spec["terms"], p)
        title = (
            "🔎 `"
            + " ".join(spec["terms"]).replace("`", "").replace("\\", "")[:300]
            + "`"
        )
        back = [HOME]
        prev_data, next_data = f"v:{page - 1}", f"v:{page + 1}"
    elif kind == "month":  # a whole year-month window
        y, m = spec["y"], spec["m"]
        fetch = lambda p: db.by_date_page(y, m, None, p)
        title = f"🗓 {y}-{m:02d}"
        back = [{"text": "⬅️ Months", "callback_data": f"c:y:{y}"}, HOME]
        prev_data, next_data = f"m:{y}:{m}:{page - 1}", f"m:{y}:{m}:{page + 1}"
    else:  # "date": one exact day
        y, m, d = spec["y"], spec["m"], spec.get("d")
        fetch = lambda p: db.by_date_page(y, m, d, p)
        title = f"📅 {y}-{m:02d}" + (f"-{d:02d}" if d else "")
        back = [{"text": "⬅️ Date", "callback_data": "c:date"}, HOME]
        prev_data, next_data = (
            f"d:{y}:{m}:{d or 0}:{page - 1}",
            f"d:{y}:{m}:{d or 0}:{page + 1}",
        )

    rows, total = fetch(page)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    if not 1 <= page <= pages:  # stale button after a re-import
        page = min(max(page, 1), pages)
        prev_data = prev_data.rsplit(":", 1)[0] + ":" + str(page - 1)
        next_data = next_data.rsplit(":", 1)[0] + ":" + str(page + 1)
        rows, total = fetch(page)

    result_word = "result" if total == 1 else "results"
    text = f"{title}\n\n{total:,} {result_word} · page {page}/{pages}"
    if not total:
        text += "\n\nNo recordings found."
    return text, _pager_rows(
        page,
        pages,
        prev_data,
        next_data,
        extra=(*_download_rows(rows, current_chat.get()), back),
    )


def _push(token, chat, text, markup=None, edit_of=None, plain=False):
    """Send a screen, or edit it in place. Falls back to plain text on parse errors."""
    if markup:
        with _DOWNLOAD_LOCK:
            for row in markup["inline_keyboard"]:
                for button in row:
                    data = button.get("callback_data", "")
                    if data.startswith("item:") and data[5:] in _DOWNLOADS:
                        _DOWNLOADS[data[5:]]["parent"] = (text, markup)
    payload = {
        "chat_id": chat,
        "text": text if plain else translate(text),
        **NO_PREVIEW,
    }
    if not plain:
        payload["parse_mode"] = "Markdown"
    if markup:
        payload["reply_markup"] = localize_markup(markup)

    if edit_of is not None:
        try:
            tg_call(
                token, "editMessageText", {**payload, "message_id": edit_of}, timeout=15
            )
            return edit_of
        except TgError as e:
            if "not modified" in e.description.lower():
                return edit_of
            # too old to edit / message gone -> fall through and send a new one
            print(f"edit failed ({e.description}) — resending", flush=True)

    try:
        sent = tg_call(token, "sendMessage", payload, timeout=15, tries=3)
    except TgError as e:
        if "parse" in e.description.lower():  # markdown fallback
            payload.pop("parse_mode", None)
            sent = tg_call(token, "sendMessage", payload, timeout=15, tries=3)
        else:
            raise
    return sent["message_id"]


def _send_view(token, chat, spec, page, db, edit_of=None):
    """Render one page of a stored spec and remember it for its buttons."""
    text, markup = _render(spec, page, db)
    message_id = _push(token, chat, text, markup, edit_of)
    _remember(chat, message_id, spec)
    return message_id


def _screen_menu(db):
    (_, uniq, y0, y1), _ = db.stats()
    head = f"{uniq:,} unique URLs" + (f" · {y0}–{y1}" if y0 else "")
    return (
        "🕌 *Haramain media archive*\n"
        f"{head}\n\n"
        "Choose a menu below, or use commands directly.\n"
        "More options are available in Telegram's command menu.",
        menu_markup(),
    )


def _screen_language():
    return (
        "🌐 *Language*\n\nChoose your language.",
        _mk(
            [
                [
                    {"text": "🇬🇧 English" + (" ✓" if language.get() == "en" else ""),
                     "callback_data": "lang:en"},
                    {"text": "🇮🇩 Indonesia" + (" ✓" if language.get() == "id" else ""),
                     "callback_data": "lang:id"},
                ],
                [HOME],
            ]
        ),
    )


def _screen_help():
    return help_text(), _mk([[HOME]])


def _screen_stat(db):
    (total, uniq, y0, y1), kinds = db.stats()
    names = {"audio": "🎵 audio", "video": "🎥 video"}
    lines = [
        "📊 *Archive statistics*",
        f"• total rows: {total:,}",
        f"• unique URLs: {uniq:,}",
    ]
    lines += [f"• {names.get(k, k)}: {c:,}" for k, c in sorted(kinds.items())]
    if y0:
        lines.append(f"• period: {y0}–{y1}")
    built = db.built() if hasattr(db, "built") else None
    if isinstance(built, str) and built:
        lines.append(f"• updated: {built[:16].replace('T', ' ')} UTC")
    return "\n".join(lines), _mk([[HOME]])


def _screen_latest(db, n=5):
    rows = db.latest(n)
    text = "🆕 Latest\n\n" + (
        "Choose a recording:"
        if rows
        else "The archive is empty. Please try again later."
    )
    return text, _mk([*_download_rows(rows, current_chat.get()), [HOME]])


def _screen_search():
    return (
        "🔎 *Search*\n\n"
        "Send: `/search sudais fajr`\n"
        "Search results show 5 per page — use ⬅️ Back / Next ➡️.",
        _mk([[HOME]]),
    )


def _screen_date():
    return (
        "📅 *By date*\n\n"
        "Send: `/date YYYY-MM-DD`\n"
        "e.g. `/date 2026-10-28`\n"
        "For a full month: `/date YYYY-MM`\n\n"
        "Or browse by month using 🗓 Year.",
        _mk([[{"text": "🗓 Year", "callback_data": "c:years"}, HOME]]),
    )


def _screen_years(db):
    years = db.years()
    if not years:
        return "The archive is empty. Please try again later.", _mk([[HOME]])
    (_, uniq, _, _), _ = db.stats()
    year_word = "year" if len(years) == 1 else "years"
    text = (
        f"🗓 *Year*\n\n{uniq:,} URLs across {len(years)} {year_word} "
        f"({years[-1][0]}–{years[0][0]}).\nChoose a year:"
    )
    return text, years_markup(db)


def _screen_year(db, y):
    """Months of one year, with that year's audio/video totals as the header."""
    months = db.months_of(y)
    if not months:
        return f"No data for {y}.", years_markup(db)
    names = {"audio": "🎵 audio", "video": "🎥 video"}
    per = " · ".join(
        f"{names.get(k, k)}: {c:,}"
        for k, c in sorted(db.year_stats(y), key=lambda row: row[0] or "")
    )
    total = sum(n for _, n in months)
    return (f"🗓 *{y}* — {total:,} URLs\n{per}\nChoose a month:", months_markup(db, y))


def _handle_callback(cb, db, token):
    """Every inline tap: menu screens, year/month drill-down, result paging."""
    data = cb.get("data") or ""
    msg = cb.get("message") or {}
    chat = (msg.get("chat") or {}).get("id")
    message_id = msg.get("message_id")

    def answer(text=None, alert=False):
        payload = {"callback_query_id": cb.get("id")}
        if text:
            payload.update({"text": translate(text), "show_alert": alert})
        try:
            tg_call(token, "answerCallbackQuery", payload)
        except TgError as e:
            print(f"answerCallbackQuery: {e}", flush=True)

    def screen():
        """(text, markup) for a c: tap, or None when it is a no-op."""
        if data == "c:language":
            return _screen_language()
        if data == "c:menu":
            return _screen_menu(db)
        if data == "c:help":
            return _screen_help()
        if data == "c:stat":
            return _screen_stat(db)
        if data in ("c:latest", "c:latest:refresh"):
            return _screen_latest(db)
        if data == "c:search":
            return _screen_search()
        if data == "c:date":
            return _screen_date()
        if data == "c:years":
            return _screen_years(db)
        if data.startswith("c:y:"):
            return _screen_year(db, int(data.rsplit(":", 1)[1]))
        return None

    if chat is None or message_id is None:
        answer()
        return

    if data.startswith(("cancel:", "status:")):
        action, job_id = data.split(":", 1)
        text = _download_service().control(action, chat, job_id)
        try:
            tg_call(
                token,
                "answerCallbackQuery",
                {"callback_query_id": cb.get("id"), "text": text},
                tries=0,
            )
        except TgError:
            pass
        return

    if data.startswith("tw:"):
        if data == "tw:x":
            answer()
            return
        answer()
        if data.startswith("tw:f:"):
            _queue_taraweeh(token, chat, data, edit_of=message_id)
        else:
            _invalidate_imaams(chat, message_id)
            _send_taraweeh(token, chat, data, edit_of=message_id)
        return

    if data.startswith("im:"):
        if data == "im:x":
            answer()
            return
        answer()
        if data.startswith("im:r:"):
            _queue_imaams(token, chat, data, edit_of=message_id)
        else:
            _invalidate_imaams(chat, message_id)
            _send_imaams(token, chat, data, edit_of=message_id)
        return

    if data.startswith(("item:", "detail:", "list:")):
        key = data.split(":", 1)[1]
        with _DOWNLOAD_LOCK:
            item = _DOWNLOADS.get(key)
            valid = item and item["chat"] == chat and item["expires"] >= time.time()
        if not valid:
            answer("Results have expired — run the command again.", alert=True)
            return
        answer()
        if data.startswith("list:"):
            parent = item.get("parent")
            if parent:
                _push(token, chat, *parent, edit_of=message_id)
            return
        record = item["row"]
        links = []
        if record.get("post", "").lower().startswith(("http://", "https://")):
            links.append({"text": translate("🔗 Source"), "url": record["post"]})
        videos = db.videos_for(record.get("post", "")) if record.get("post") else []
        for index, url in enumerate(videos[:2], 1):
            label = "▶️ YouTube" if len(videos) == 1 else f"▶️ YouTube {index}"
            links.append({"text": label, "url": url})
        rows = [[{"text": "⬇️ Download", "callback_data": "get:" + key}]]
        rows.extend(links[index:index + 2] for index in range(0, len(links), 2))
        if len(videos) > 2:
            rows.append([{"text": f"▶️ All YouTube ({len(videos)})",
                          "callback_data": "yt:" + key}])
        back = ([{"text": "⬅️ Back", "callback_data": "list:" + key}]
                if item.get("parent") else [])
        rows.append([*back, HOME])
        name = compact_text(record.get("fname") or record.get("slug"), limit=2000,
                            fallback=translate("Recording"))
        _push(token, chat, name, _mk(rows), edit_of=message_id, plain=True)
        return

    if data.startswith("yt:"):
        key = data[3:]
        with _DOWNLOAD_LOCK:
            item = _DOWNLOADS.get(key)
            valid = item and item["chat"] == chat and item["expires"] >= time.time()
        if not valid:
            answer(translate("Results have expired — run the command again."), alert=True)
            return
        answer()
        record = item["row"]
        videos = db.videos_for(record.get("post", "")) if record.get("post") else []
        text = (f"▶️ YouTube · {len(videos)}\n\n" + translate("Open a video on YouTube.")
                if videos else translate("No YouTube links for this recording."))
        rows = [[{"text": f"▶️ YouTube {index}", "url": url}]
                for index, url in enumerate(videos, 1)]
        rows.append([{"text": "⬅️ Back", "callback_data": "detail:" + key}, HOME])
        _push(token, chat, text, _mk(rows), edit_of=message_id, plain=True)
        return

    if data.startswith("get:"):
        with _DOWNLOAD_LOCK:
            item = _DOWNLOADS.get(data[4:])
            valid = item and item["chat"] == chat and item["expires"] >= time.time()
        if not valid:
            answer(
                translate("Results have expired — run the command again."), alert=True
            )
            return
        answer()
        note, started = start_leech(
            token,
            chat,
            item["url"],
            None,
            os.environ.get("LEECH_SPLIT_SIZE"),
            os.environ.get("THUMB_PATH") or None,
            False,
            to_self=False,
        )
        if not started:
            # The service already posted the status message when it started.
            send(token, chat, note)
        return

    if data in ("lang:en", "lang:id"):
        _invalidate_imaams(chat, message_id)
        code = data.split(":")[1]
        preferences.set(chat, code)
        language.set(code)
        answer()
        _configure_menu(
            token,
            chat=chat,
            code=code,
            private=(msg.get("chat") or {}).get("type") == "private",
        )
        text, markup = _screen_menu(db)
        _push(token, chat, text, markup, edit_of=message_id)
        return

    if data.startswith("c:"):
        if data == "c:x":  # the page-counter button
            answer()
            return
        _invalidate_imaams(chat, message_id)
        if data.startswith("c:m:"):  # c:m:Y:M -> first page of a month
            _, _, y, m = data.split(":")
            answer()
            spec = {"kind": "month", "y": int(y), "m": int(m)}
            try:
                _send_view(token, chat, spec, 1, db, edit_of=message_id)
            except TgError as e:
                print(f"month error: {e}", flush=True)
            return
        out = screen()
        answer()
        if out is not None:
            try:
                _push(token, chat, out[0], out[1], edit_of=message_id)
            except TgError as e:
                print(f"menu error: {e}", flush=True)
        return

    # Paging taps carry (year, month, exact-day) inline, so a month view can
    # move straight between "the month" and "one day of it" with no lookup.
    try:
        if data.startswith("m:"):  # m:Y:M:page
            _, y, m, page = data.split(":")
            spec = {"kind": "month", "y": int(y), "m": int(m)}
        elif data.startswith("d:"):  # d:Y:M:D:page  (D=0 -> none)
            _, y, m, d, page = data.split(":")
            spec = {"kind": "date", "y": int(y), "m": int(m), "d": int(d) or None}
        elif data.startswith("v:"):  # v:page — search results
            _, page = data.split(":")
            spec = _recall(chat, message_id)
        else:
            answer()
            return
    except ValueError:
        answer()
        return
    if not str(page).isdigit():  # legacy/unknown tap -> just stop spinner
        answer()
        return

    if spec is None:
        answer("Results have expired — run the command again.", alert=True)
        return
    answer()
    try:
        _send_view(token, chat, spec, int(page), db, edit_of=message_id)
    except TgError as e:
        print(f"view error: {e}", flush=True)


# --- background archive downloads (compatibility entry points) ---------------
_DL_POOL = {}
_DL_POOL_LOCK = threading.RLock()
_DOWNLOAD_SERVICE = None


def _download_service():
    global _DOWNLOAD_SERVICE
    if _DOWNLOAD_SERVICE is None or _DOWNLOAD_SERVICE.registry.jobs is not _DL_POOL:
        from bot.downloads import DownloadService, escape_markdown
        from bot.jobs import JobRegistry

        _DOWNLOAD_SERVICE = DownloadService(
            registry=JobRegistry(jobs=_DL_POOL, lock=_DL_POOL_LOCK),
            executor=lambda: _LEECH_EXECUTOR,
            api=lambda *args, **kwargs: tg_call(*args, **kwargs),
            notify=lambda token, chat, lines: send_long(
                token, chat, [escape_markdown(line) for line in lines], localize=False
            ),
            card=lambda token, chat, text: send(token, chat, text, localize=False),
            root=lambda: HERE,
        )
    return _DOWNLOAD_SERVICE


def mask_url(url):
    from bot.downloads import mask_url as label

    return label(url)


def prune_downloads():
    from bot.downloads import prune_downloads as prune

    prune(HERE)


def _run_leech(job, url, chat, name, split_size, thumb, as_doc, to_self):
    return _download_service().run(
        job, url, chat, name, split_size, thumb, as_doc, to_self, finish=_dl_finish
    )


def _dl_finish(job):
    return _download_service().finish(job)


def start_leech(token, chat, url, name, split_size, thumb, as_doc, to_self):
    return _download_service().start(
        token, chat, url, name, split_size, thumb, as_doc, to_self, runner=_run_leech
    )


def help_text():
    query = "kata" if language.get() == "id" else "words"
    return (
        "❓ *Help*\n\n"
        "Use /start for the main menu. Other commands are available in Telegram's command menu.\n\n"
        "*Browse the archive*\n"
        "• `/latest [n]` — latest recordings\n"
        f"• `/search <{query}>` — search recordings\n"
        "• `/date YYYY-MM-DD` — recordings for a date\n"
        "• `/year [yyyy]` — browse years and months\n"
        "• `/stat` — archive statistics\n\n"
        "*Quran recitations*\n"
        "• `/imaams` — browse reciters and audio\n"
        "• `/taraweeh` — browse Taraweeh audio by mosque and Hijri year\n\n"
        "*Downloads*\n"
        "Select a recording, then tap Download to receive it in this chat.\n"
        "• `/status [id]` — view downloads in this chat\n"
        "• `/cancel <id>` — cancel a download\n\n"
        "*Preferences*\n"
        "• `/language` — choose language\n"
        "• `/start` — open the main menu\n\n"
        "Search results show 5 per page — use ⬅️ Back / Next ➡️."
    )


def handle_update(upd, db, token):
    """Scope localization to this update, keeping chats independent."""
    msg = (
        (upd.get("callback_query") or {}).get("message")
        or upd.get("message")
        or upd.get("edited_message")
        or {}
    )
    chat = (msg.get("chat") or {}).get("id")
    context = language.set(preferences.get(chat) if chat is not None else "id")
    chat_context = current_chat.set(chat)
    try:
        return _handle_update(upd, db, token)
    finally:
        language.reset(context)
        current_chat.reset(chat_context)


def _handle_update(upd, db, token):
    if upd.get("callback_query"):
        _handle_callback(upd["callback_query"], db, token)
        return

    msg = upd.get("message") or upd.get("edited_message") or {}
    text = (msg.get("text") or "").strip()
    chat = msg.get("chat", {}).get("id")
    if not text or chat is None:
        return

    parts = text.split()
    cmd = parts[0].split("@")[0].lower()  # /search@Botname -> /search
    args = parts[1:]

    if cmd in ("/cancel", "/status"):
        _download_service().command(token, chat, cmd[1:], args)
    elif cmd in ("/language", "/lang"):
        text, markup = _screen_language()
        _push(token, chat, text, markup)
    elif cmd in ("/start", "/help"):
        if cmd == "/start":
            _configure_menu(
                token,
                chat=chat,
                code=language.get(),
                private=msg.get("chat", {}).get("type") == "private",
            )
        out = _screen_menu(db) if cmd == "/start" else _screen_help()
        _push(token, chat, out[0], out[1])
    elif cmd == "/latest":
        n = min(int(args[0]) if args and args[0].isdigit() else 5, 10)
        out = _screen_latest(db, n)
        _push(token, chat, out[0], out[1])
    elif cmd == "/date":
        m = re.fullmatch(r"([0-9]{4})-([0-9]{2})(?:-([0-9]{2}))?",
                         args[0] if len(args) == 1 else "")
        if m:
            try:
                datetime(int(m[1]), int(m[2]), int(m[3]) if m[3] else 1)
            except ValueError:
                m = None
        if not m:
            text, markup = _screen_date()
            if args:
                text = "Please enter a valid date.\n\n" + text
            _push(token, chat, text, markup)
            return
        spec = {
            "kind": "date",
            "y": int(m[1]),
            "m": int(m[2]),
            "d": int(m[3]) if m[3] else None,
        }
        if not db.by_date_page(spec["y"], spec["m"], spec["d"])[1]:
            _push(token, chat, f"No media found for {m[0]}.", _mk([
                [{"text": "📅 By date", "callback_data": "c:date"},
                 {"text": "🗓 Year", "callback_data": "c:years"}],
                [HOME],
            ]))
            return
        _send_view(token, chat, spec, 1, db)
    elif cmd == "/search":
        if not args:
            out = _screen_search()
            _push(token, chat, out[0], out[1])
            return
        spec = {"kind": "search", "terms": [a.lower() for a in args]}
        if not db.search_page(spec["terms"])[1]:
            _push(token, chat, "No results. Try other keywords.", _mk([
                [{"text": "🔎 Search again", "callback_data": "c:search"}, HOME],
            ]))
            return
        _send_view(token, chat, spec, 1, db)
    elif cmd == "/year":
        y = int(args[0]) if args and args[0].isdigit() else None
        out = _screen_year(db, y) if y else _screen_years(db)
        _push(token, chat, out[0], out[1])
    elif cmd == "/stat":
        out = _screen_stat(db)
        _push(token, chat, out[0], out[1])
    elif cmd == "/imaams":
        _send_imaams(token, chat, "imaams")
    elif cmd == "/taraweeh":
        _send_taraweeh(token, chat, "tw:home")
    else:
        send(token, chat, "Unknown command. Use /help for the list.")


def poll_retry_delay(failures, poll, maximum=300):
    """Exponential backoff for consecutive polling transport failures."""
    return min(maximum, poll * (2 ** max(0, failures - 1)))


def main():
    from config import Settings

    try:
        load_env()
        settings = Settings.from_env()
    except ValueError as exc:
        sys.exit(f"invalid configuration: {exc}")
    token = settings.bot_token
    db_path = str(settings.db_path)
    poll = settings.poll_sec
    lp_timeout = settings.longpoll_sec
    backoff_max = settings.poll_backoff_max_sec
    if not token:
        sys.exit("BOT_TOKEN missing. Fill in .env or export BOT_TOKEN=...")
    if not os.path.exists(db_path):
        sys.exit(
            f"DB not found: {db_path}\nRun bash start.sh to bootstrap the catalog."
        )

    # Publish normalized paths once so manual/scheduled child processes agree.
    os.environ.update(
        DB_PATH=db_path,
        DUMP=str(settings.dump_path),
        OUT=str(settings.dump_path),
        WORK=str(settings.work_path),
        DOWNLOAD_DIR=str(settings.download_dir),
        DB_UPDATE_TIME=settings.update_time,
    )
    if not database_usable(db_path):
        if not settings.update_time:
            sys.exit(
                f"DB schema is unusable: {db_path}\nRun python3 -m bot.update to repair it."
            )
        print(
            "database schema is missing or unusable — rebuilding before polling",
            flush=True,
        )
        try:
            run_update()
        except Exception as exc:
            sys.exit(f"database repair failed: {type(exc).__name__}")
        if not database_usable(db_path):
            sys.exit("database repair did not produce a queryable archive")
    db = Archive(db_path)
    worker = None
    try:
        if settings.update_time:
            from bot.scheduler import next_daily_run, start_daily_worker

            next_run = next_daily_run(datetime.now(timezone.utc), settings.update_time)
            worker = start_daily_worker(
                settings.update_time,
                run_update,
                startup_callback=lambda: refresh_if_stale(db_path),
                retry_seconds=settings.update_retry_seconds,
                logger=lambda message: print(message, flush=True),
            )
            print(
                f"daily database update scheduled at {settings.update_time} UTC "
                f"(next: {next_run:%Y-%m-%d %H:%M} UTC); startup catch-up enabled",
                flush=True,
            )
        else:
            print(
                "daily database update disabled (DB_UPDATE_TIME is empty)", flush=True
            )
        poll_updates(db, token, poll, lp_timeout, backoff_max)
    finally:
        if worker is not None:
            worker.stop()
        db.db.close()


def poll_updates(db, token, poll, lp_timeout, backoff_max):
    """Run foreground polling separately from configuration and worker setup."""
    (total, uniq, y0, y1), _ = db.stats()
    print(f"db: {total} rows, {uniq} unique, years {y0}-{y1}")
    prune_downloads()
    _configure_menu(token)

    offset = 0  # next getUpdates offset; updates below it are confirmed
    failures = 0
    print("polling...")
    while True:
        try:
            # requests timeout must exceed the server-side long-poll wait
            updates = tg_call(
                token,
                "getUpdates",
                {
                    "offset": offset,
                    "timeout": lp_timeout,
                    "allowed_updates": ["message", "callback_query"],
                },
                timeout=lp_timeout + 15,
            )
        except KeyboardInterrupt:
            print("bye")
            return
        except TgError as e:
            if e.error_code == 401:
                sys.exit(f"unauthorized: {e.description}")
            if e.error_code:
                failures = 0
                wait = max(e.retry_after, poll) if e.retry_after is not None else poll
            else:
                failures += 1
                wait = poll_retry_delay(failures, poll, backoff_max)
            print(f"poll error: {e} — retry in {wait:.0f}s", flush=True)
            time.sleep(wait)
            continue
        except Exception as e:
            failures += 1
            wait = poll_retry_delay(failures, poll, backoff_max)
            print(f"poll error: {e} — retry in {wait:.0f}s", flush=True)
            time.sleep(wait)
            continue

        failures = 0
        for up in updates:
            # confirm the update BEFORE handling: a crash mid-handle must not
            # replay it forever
            offset = up["update_id"] + 1
            try:
                handle_update(up, db, token)
            except KeyboardInterrupt:
                print("bye")
                return
            except TgError as e:
                if e.migrate_chat_id:
                    print(f"chat migrated -> {e.migrate_chat_id}", flush=True)
                else:
                    print(f"send error (update {up['update_id']}): {e}", flush=True)
            except Exception as e:
                print(f"handle error: {e}", flush=True)


if __name__ == "__main__":
    main()
