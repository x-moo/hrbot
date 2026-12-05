"""IMAAMS screens, separate from the harvested blog archive UI."""
from bot.i18n import translate
from bot.imaams import RECITERS
from bot.ui import HOME, audio_track_rows, compact_text, page_bounds, page_navigation

PAGE_SIZE = 5


def reciter_page(page):
    page, pages, start = page_bounds(len(RECITERS), page, PAGE_SIZE)
    rows = [[{'text': compact_text(reciter['name']), 'callback_data': f'im:r:{index}:1'}]
            for index, reciter in enumerate(RECITERS[start:start+PAGE_SIZE], start)]
    rows.append(page_navigation(page, pages, 'im:list', 'im:x'))
    rows.append([HOME])
    position = translate('Page {page}/{pages}').format(page=page, pages=pages)
    return (f"🎙 IMAAMS · {translate('Quran recitations')}\n"
            f"{len(RECITERS)} {translate('reciters')} · {position}\n\n"
            f"{translate('Choose a reciter:')}", {'inline_keyboard': rows})


def files_page(index, page, catalog, remember_downloads):
    if not 0 <= index < len(RECITERS):
        raise ValueError('unknown reciter')
    reciter = RECITERS[index]
    files = catalog.files(reciter['identifier'])
    page, pages, start = page_bounds(len(files), page, PAGE_SIZE)
    rows = audio_track_rows(files[start:start+PAGE_SIZE], remember_downloads)
    rows.append(page_navigation(page, pages, f'im:r:{index}', 'im:x'))
    rows.append([{'text': '⬅️ Reciters', 'callback_data': f'im:rlist:{index//PAGE_SIZE+1}'}, HOME])
    position = translate('Page {page}/{pages}').format(page=page, pages=pages)
    instruction = translate('Choose a recording:' if files else 'No audio is available for this reciter yet.')
    return (f"🎙 {reciter['name']}\n{len(files)} {translate('audio tracks')} · "
            f"{position}\n\n{instruction}", {'inline_keyboard': rows})


def render(data, catalog, remember_downloads):
    if data == 'imaams':
        return reciter_page(1)
    parts = data.split(':')
    if len(parts) == 3 and parts[:2] in (['im', 'list'], ['im', 'rlist']):
        return reciter_page(int(parts[2]))
    if len(parts) == 4 and parts[:2] == ['im', 'r']:
        return files_page(int(parts[2]), int(parts[3]), catalog, remember_downloads)
    return None


def unavailable(data=None, *, busy=False):
    """Offer a retry and return to the selected reciter's original list page."""
    retry, origin = 'im:list:1', 1
    parts = (data or '').split(':')
    if len(parts) == 4 and parts[:2] == ['im', 'r']:
        try:
            index, page = int(parts[2]), int(parts[3])
            if 0 <= index < len(RECITERS) and page > 0:
                retry, origin = f'im:r:{index}:{page}', index // PAGE_SIZE + 1
        except ValueError:
            pass
    message = ('The reciter catalog is busy. Please try again shortly.' if busy else
               'Reciter catalog is temporarily unavailable. Try again later.')
    return (translate(message), {'inline_keyboard': [
        [{'text': translate('🔄 Try again'), 'callback_data': retry}],
        [{'text': '⬅️ Reciters', 'callback_data': f'im:rlist:{origin}'}, HOME],
    ]})
