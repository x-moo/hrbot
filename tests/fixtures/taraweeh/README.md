# Taraweeh source fixture

[haramain-info-sidebar-links.json](<haramain-info-sidebar-links.json>) retains the
two Taraweeh sidebar groups from the stored export of http://www.haramain.info/.
It was extracted from `/tmp/hrbot-taraweeh-swf1lobi/source-links.json`, lines
38–355, without fetching the homepage or Archive.org. The export reports HTTP
200, 2,504,669 homepage bytes, and page SHA-256
`3fa15cd2a1c9faecfadae57d16d1d0c219feaed2c25625b1ec9fd96c6e679c7d`.
That hash identifies the source page as reported by the export, not this fixture.
No capture timestamp was supplied in that export's provenance fields.

The fixture keeps the group titles, link order, complete link text (including
Arabic and spacing), and exact URLs. JSON whitespace and Unicode escaping were
changed for compactness. Only the unrelated Comments Policy link was omitted.
There are 39 Makkah links and 37 Madinah links. The test maps the group titles to
cities and reads each four-digit year from **link text**; it never derives the
year from an Archive.org identifier or imports production catalog generation
helpers to build the expected entries.

In particular, `MakkahTaraweeh14161` labels year 1416 and
`MakkahTaraweeh14290` labels year 1429. Suffixes such as `_201704`,
`MakkahTaraweeeh1439`, `MadinahTaraweeh1438`, and the two `Tahajjud1441`
identifiers are intentional source spellings. Makkah 1410/1411 and Madinah 1414
have no links in this snapshot. Adding a year or normalizing an identifier must
be backed by an explicit source update, not extrapolation.

Archive metadata in the test module is synthetic and exercises parser and cache
behavior; it is not represented as a captured Archive.org response. All cache
databases live in system temporary directories, all fetchers are injected, and
URL opening is blocked. The test module needs only these checked-in links and
the Python standard library; it does not need the original temporary export,
Telegram, network access, audio downloads, or repository-root state files.

Run from the repository root:

```console
.cache/venv/bin/python -m unittest discover -s tests -p test_taraweeh_catalog.py -v
```
