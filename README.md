# Pi Sync Check

A read-only Calibre plugin that compares two copies of a library, such as one on a Mac and one on a Raspberry Pi running calibre-web.

**It never changes either library.** It copies each `metadata.db` to a temporary folder, reads the copy, and only lists the names and sizes of the book files.

## What it checks

| Group | What it finds |
|---|---|
| Only on one side | Books with no match in the other library |
| Extra copies | A second copy of a book the other library already has |
| Formats on one side only | An EPUB here, but no KFX there |
| Book files missing from disk | Calibre lists a format but the file is gone. Suggests the folder when it was renamed. |
| Metadata differs | Title, authors, series, publisher, date, tags, rating, languages, identifiers, description and custom columns, with the side edited more recently |
| Covers differ | A missing cover, or cover files of different sizes |
| Matched by similar title | Pairs the plugin is less sure about |

Books are matched by Calibre's internal ID, then ISBN and other store IDs, then title and author, ignoring case, accents and punctuation.

## Limits

- Covers and book files are compared by size or presence, not content. The same picture saved twice can show up as different.
- `ORIGINAL_` formats (Calibre's backups from converting) are ignored unless you tick the box.
- It reports differences. It doesn't copy or fix anything.

## Install

1. Download `pi-sync-check.zip` from the [latest release](https://github.com/philnewman/calibre-pi-sync-check/releases/latest). Don't unzip it.
2. In Calibre, open Preferences → Plugins → Load plugin from file, and choose the zip.
3. Restart Calibre. If there's no Pi Sync Check button, add it in Preferences → Toolbars & menus.

Made for Calibre 6 or later; tested on 9.21 on macOS.

## Build

`./build.sh` makes `pi-sync-check.zip` from the source.

## Test

```bash
python3 -m unittest discover tests
```

`plugin/engine.py` does the comparing and doesn't need Calibre. `plugin/ui.py` is the window.

## License

GPL-3.0, like Calibre.
