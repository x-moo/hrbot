"""Curated Taraweeh Archive.org items linked from haramain.info."""
from bot.imaams import ArchiveAudioCatalog

# Snapshot of the "MASJID AN NABAWI TARAWEEH" and
# "MASJID AL HARAM TARAWEEH" link groups on http://www.haramain.info/.
# Keep linked identifiers verbatim; several legacy entries use suffixes or
# spelling variants that do not follow the usual city/year pattern.
_MAKKAH_OVERRIDES = {
    1416: "MakkahTaraweeh14161",
    1417: "MakkahTaraweeh1417_201704",
    1418: "MakkahTaraweeh1418_201704",
    1425: "MakkahTaraweeh1425_201704",
    1429: "MakkahTaraweeh14290",
    1432: "MakkahTaraweeh1432_201704",
    1439: "MakkahTaraweeeh1439",
    1441: "MakkahTaraweehTahajjud1441",
}
_MADINAH_OVERRIDES = {
    1438: "MadinahTaraweeh1438",
    1441: "MadeenahTaraweehTahajjud1441",
}


def _collections(city, years, default_prefix, overrides):
    return [
        {
            "city": city,
            "year": year,
            "identifier": overrides.get(year, f"{default_prefix}{year}"),
        }
        for year in years
    ]


TARAWEEH_ITEMS = tuple(
    _collections(
        "makkah",
        (year for year in range(1407, 1448) if year not in (1410, 1411)),
        "MakkahTaraweeh",
        _MAKKAH_OVERRIDES,
    )
    + _collections(
        "madinah",
        (year for year in range(1410, 1448) if year != 1414),
        "MadeenahTaraweeh",
        _MADINAH_OVERRIDES,
    )
)
TARAWEEH_BY_CITY_YEAR = {
    (item["city"], item["year"]): item for item in TARAWEEH_ITEMS
}
TARAWEEH_BY_ID = {item["identifier"]: item for item in TARAWEEH_ITEMS}


class TaraweehCatalog(ArchiveAudioCatalog):
    """Read allowed Taraweeh tracks from Archive.org with a local metadata cache."""

    def __init__(self, cache_path, fetcher=None):
        super().__init__(cache_path, TARAWEEH_BY_ID, fetcher=fetcher)
