# Lyrics by Author · Quick start

[English](Guide.en.md) · [Українська](Guide.uk.md) · [Русский](Guide.ru.md)

From the project root, use Python 3.10+ and run `python -m pip install .`. To run from source, install `python -m pip install -r requirements.txt` and replace `lba` below with `python lyrics_by_author.py`.

## Try six tracks offline

```sh
lba --demo --out demo
```

Start in a fresh folder. Open `demo/catalog.html` and filter by **Needs review**. The example uses synthetic data. Three tracks match immediately. Resolve the others in the terminal.

- **002** belongs to *Live* instead of *Studio*. Keep it with `lba --out demo --approve 002` or decline it with `lba --out demo --reject 002`.
- **003** has no match. Attach your own UTF-8 text with `lba --out demo --attach 003 "my-file.txt"`. Substitute your file path.
- **004** timed out. Run `lba --demo --out demo --retry` to simulate recovery.

Use `lba --out demo --report` to rebuild `catalog.html`, `catalog.csv` and `catalog.json` from `catalog.sqlite3`. Reload the page. Keep the database with the TXT files. It can contain pending text and review history.

After the retry, select **Changed**. Track 004 moved from **Network error** to **Matched**. This filter compares the catalog with the previous run or review action. Rebuilding with `--report` keeps that comparison, even after a locked CSV prevented export. The first run labels every track as new.

## Check your own list

Create a file with `lba --template songs.md`. Replace the example artist and rows. Keep numeric IDs stable and use a separate folder per catalog. `--list` previews input offline. The next command searches two IDs online.

```sh
lba songs.md --list
lba songs.md --only 001,002 --out archive
```

CSV also works with `ID,Title,Artist,Source`. Leave Source blank if needed. `--artist "Name"` supplies or overrides the performer. `--all` includes extra versions and unverified entries in extended Markdown lists.

Online search uses LRCLIB by default. Add `--allow-host example.org` for an authorized source listed in your file. Check YouTube and DuckDuckGo manually. Respect each source’s terms and use material you have permission to process.

Repeat the search command with `--retry` for temporary failures only. Use `--refresh` to revisit `no_match` and `provider_error`. Remove `--only` to include the whole list.

## Import an older archive

Use the original list and the folder containing `report.csv` and its TXT files. Review the preview before importing. Check imported matches manually.

If the report is incomplete, the preview lists missing IDs. Import sends their existing files to review and marks the remaining entries **Deferred**. Approving a local file requires nonempty UTF-8 text.

```sh
lba songs.md --out old-archive --legacy-preview
lba songs.md --out old-archive --import-legacy
```
