"""Paginated mosque, Hijri-year, and audio screens for Taraweeh archives."""
from bot.i18n import translate
from bot.taraweeh import TARAWEEH_BY_CITY_YEAR, TARAWEEH_ITEMS
from bot.ui import HOME, compact_text

PAGE_SIZE = 5
YEAR_PAGE_SIZE = 10
CITIES = {"makkah": "Makkah", "madinah": "Madinah"}


def _years(city):
    if city not in CITIES:
        raise ValueError("unknown Taraweeh mosque")
    return sorted(
        (item["year"] for item in TARAWEEH_ITEMS if item["city"] == city),
        reverse=True,
    )


def _page(total, requested, size):
    pages = max(1, (total + size - 1) // size)
    page = min(max(requested, 1), pages)
    return page, pages, (page - 1) * size


def _navigation(page, pages, callback):
    buttons = []
    if page > 1:
        buttons.append({"text": translate("⬅️ Back"), "callback_data": callback(page - 1)})
    buttons.append({"text": f"📄 {page}/{pages}", "callback_data": "tw:x"})
    if page < pages:
        buttons.append({"text": translate("Next ➡️"), "callback_data": callback(page + 1)})
    return buttons


def mosque_page():
    rows = [
        [{"text": "🕋 Makkah · Masjid Al Haram", "callback_data": "tw:y:makkah:1"}],
        [{"text": "🕌 Madinah · Masjid An Nabawi", "callback_data": "tw:y:madinah:1"}],
        [{"text": "🔗 Haramain.info", "url": "http://www.haramain.info/"}],
        [HOME],
    ]
    return (
        f"{translate('🌙 Taraweeh')}\n\n{translate('Choose a mosque:')}",
        {"inline_keyboard": rows},
    )


def year_page(city, requested):
    years = _years(city)
    page, pages, start = _page(len(years), requested, YEAR_PAGE_SIZE)
    visible = years[start:start + YEAR_PAGE_SIZE]
    buttons = []
    for year in visible:
        suffix = " · " + translate("Taraweeh + Tahajjud") if year == 1441 else ""
        buttons.append({"text": f"{year} H{suffix}",
                        "callback_data": f"tw:f:{city}:{year}:1"})
    rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
    rows.append(_navigation(page, pages, lambda next_page: f"tw:y:{city}:{next_page}"))
    rows.append([{"text": translate("⬅️ Mosques"), "callback_data": "tw:home"}, HOME])
    position = translate("Page {page}/{pages}").format(page=page, pages=pages)
    return (
        f"{translate('🌙 Taraweeh')} · {CITIES[city]}\n"
        f"{len(years)} {translate('Hijri years')} · {position}\n\n"
        f"{translate('Choose a Hijri year:')}",
        {"inline_keyboard": rows},
    )


def files_page(city, year, requested, catalog, remember_downloads):
    item = TARAWEEH_BY_CITY_YEAR.get((city, year))
    if item is None:
        raise ValueError("unknown Taraweeh year")
    year_page_number = _years(city).index(year) // YEAR_PAGE_SIZE + 1
    files = catalog.files(item["identifier"])
    page, pages, start = _page(len(files), requested, PAGE_SIZE)
    visible = files[start:start + PAGE_SIZE]
    keys = remember_downloads([{"url": file["url"]} for file in visible])
    rows = []
    for file, key in zip(visible, keys):
        try:
            size = max(0, int(file.get("size") or 0))
        except (ValueError, TypeError, OverflowError):
            size = 0
        size_text = f" · {size / 1024 / 1024:.1f} MB" if size else ""
        label = compact_text(
            file.get("title") or file.get("name"),
            limit=60 - len(size_text),
            fallback=translate("Recording"),
        )
        buttons = [{"text": label + size_text, "url": file["url"]}]
        if key:
            buttons.append({"text": "⬇️ Download", "callback_data": "get:" + key})
        rows.append(buttons)
    rows.append(_navigation(
        page, pages, lambda next_page: f"tw:f:{city}:{year}:{next_page}",
    ))
    rows.append([{"text": translate("🔗 Source"),
                  "url": f"https://archive.org/details/{item['identifier']}"}])
    rows.append([
        {"text": translate("⬅️ Years"), "callback_data": f"tw:y:{city}:{year_page_number}"},
        HOME,
    ])
    position = translate("Page {page}/{pages}").format(page=page, pages=pages)
    instruction = translate("Choose a recording:" if files else
                            "No audio is available for this collection yet.")
    label = "🌙 Taraweeh + Tahajjud" if year == 1441 else "🌙 Taraweeh"
    title = f"{translate(label)} · {CITIES[city]} · {year} H"
    return (
        f"{title}\n{len(files)} {translate('audio tracks')} · {position}\n\n{instruction}",
        {"inline_keyboard": rows},
    )


def render(data, catalog, remember_downloads):
    if data == "tw:home":
        return mosque_page()
    parts = data.split(":")
    if len(parts) == 4 and parts[:2] == ["tw", "y"]:
        return year_page(parts[2], int(parts[3]))
    if len(parts) == 5 and parts[:2] == ["tw", "f"]:
        return files_page(parts[2], int(parts[3]), int(parts[4]), catalog, remember_downloads)
    return None


def unavailable(data=None, *, busy=False):
    retry = origin = "tw:home"
    back = "⬅️ Mosques"
    parts = (data or "").split(":")
    if len(parts) == 5 and parts[:2] == ["tw", "f"]:
        try:
            city, year, page = parts[2], int(parts[3]), int(parts[4])
            if (city, year) in TARAWEEH_BY_CITY_YEAR and page > 0:
                retry = f"tw:f:{city}:{year}:{page}"
                origin = f"tw:y:{city}:{_years(city).index(year) // YEAR_PAGE_SIZE + 1}"
                back = "⬅️ Years"
        except ValueError:
            pass
    message = (
        "Taraweeh catalog is busy. Please try again shortly." if busy else
        "Taraweeh catalog is temporarily unavailable. Try again later."
    )
    return translate(message), {"inline_keyboard": [
        [{"text": translate("🔄 Try again"), "callback_data": retry}],
        [{"text": translate(back), "callback_data": origin}, HOME],
    ]}
