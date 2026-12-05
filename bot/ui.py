"""Small presentation helpers shared by Telegram screens."""
import unicodedata

from bot.i18n import translate

HOME = {"text": "🏠 Menu", "callback_data": "c:menu"}


def format_bytes(count):
    value = float(count)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if value < 1024 or unit == 'GB':
            return f'{value:.0f} B' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1024


def page_bounds(total, requested, size):
    """Clamp a requested page and return its number, page count, and offset."""
    pages = max(1, (total + size - 1) // size)
    page = min(max(requested, 1), pages)
    return page, pages, (page - 1) * size


def page_navigation(page, pages, prefix, noop):
    """Build catalog pager buttons without changing each catalog's callbacks."""
    buttons = []
    if page > 1:
        buttons.append({'text': translate('⬅️ Back'), 'callback_data': f'{prefix}:{page - 1}'})
    buttons.append({'text': f'📄 {page}/{pages}', 'callback_data': noop})
    if page < pages:
        buttons.append({'text': translate('Next ➡️'), 'callback_data': f'{prefix}:{page + 1}'})
    return buttons


def audio_track_rows(files, remember_downloads):
    """Present literal audio titles beside optional remembered download actions."""
    keys = remember_downloads([{'url': file['url']} for file in files])
    rows = []
    for file, key in zip(files, keys):
        try:
            size = max(0, int(file.get('size') or 0))
            size_text = f' · {size / 1024 / 1024:.1f} MB' if size else ''
            if len(size_text) >= 60:
                size_text = ''
        except (ValueError, TypeError, OverflowError):
            size_text = ''
        label = compact_text(file.get('title') or file.get('name'),
                             limit=60 - len(size_text), fallback=translate('Recording'))
        buttons = [{'text': label + size_text, 'url': file['url']}]
        if key:
            buttons.append({'text': '⬇️ Download', 'callback_data': 'get:' + key})
        rows.append(buttons)
    return rows


def compact_text(value, limit=60, fallback=""):
    """Keep literal titles on one line and truncate at a UTF-16 boundary."""
    text = "".join(" " if unicodedata.category(char) == "Cc" else char
                   for char in str(value or ""))
    text = " ".join(text.split()) or fallback
    encoded = text.encode("utf-16-le", errors="replace")
    if len(encoded) <= limit * 2:
        return text
    return encoded[:max(0, limit - 1) * 2].decode("utf-16-le", errors="ignore").rstrip() + "…"
