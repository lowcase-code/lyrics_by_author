# Lyrics by Author

[English quick start](docs/Guide.en.md) · [Українська](docs/Guide.uk.md) · [Русский](README.ru.md)

Check a discography without audio files. Find candidate lyrics by performer and track, inspect uncertain matches, and keep a local archive with sources and review decisions. No AI account required. “Artist” refers to the performer, not necessarily the songwriter.

**0.2.0b2 · beta.** Search can still return the wrong text when the source metadata is misleading. Review the source before using a match.

## See the workflow offline

Python 3.10+ is required. From this checkout, install once and run the six-track example.

```sh
python -m pip install .
lba --demo --out demo
```

Open **demo/catalog.html**. Filter by *Needs review* to compare the requested studio recording with a live album. The network failure is simulated. The demo uses synthetic data.

```sh
lba --out demo --reject 002
lba --demo --out demo --retry
lba --out demo --report
```

For source-only use, install `python -m pip install -r requirements.txt` and replace `lba` with `python lyrics_by_author.py`. The original script defaults to the bundled REBUS list. Use `--list` to prevent network access.

## Work with your own catalog

```sh
lba --template songs.md
lba songs.md --list
```

Edit [the template](discography.template.md) before searching. A Markdown heading such as `# Example Artist · Discography` supplies the artist. The [extended example](REBUS_discography.md) includes 73 tracks or 83 with `--all`. CSV also works with ID, Title and Artist or an explicit `--artist`. Source, Album, Aliases and Duration are optional. Use seconds or M:SS for Duration. Keep IDs, input filename and the archive folder stable.

```sh
lba songs.md --only 001,002 --out archive
lba songs.md --out archive
lba songs.md --out archive --retry
```

An online run sends artist and song names to LRCLIB. The program checks explicitly permitted source links first. Add `--allow-host example.org` only for a trusted host whose terms permit automation. Exact hostnames only. YouTube and DuckDuckGo remain manual. No proxy configuration is read. Timeout defaults to 12 seconds per socket operation. You may set `--timeout 20`. Never use a list with private links from an untrusted source.

| Action | Command |
|---|---|
| Accept the current local file or a pending text | `lba --out archive --approve 002` |
| Reject a candidate and retain existing files | `lba --out archive --reject 002` |
| Fill a missing file with your own UTF-8 text | `lba --out archive --attach 003 song.txt` |
| Revisit temporary failures, empty results and provider errors | `lba songs.md --out archive --refresh` |
| Rebuild exports without searching | `lba --out archive --report` |

Keep **catalog.sqlite3** with your TXT files. The database contains decision history and may include pending text. HTML, CSV and JSON contain metadata only. Preserve the original input to inspect manual links, since URL parameters are removed from reports.

Use **Changed** in the read-only HTML report to compare results with the preceding catalog run, import or review action. The first run marks all entries as new. JSON and CSV include `previous_outcome`, `previous_reason` and `previous_file_state`. Rebuilding with `--report` preserves the comparison and checks for local edits again. This also works after an export failed because the CSV was open. Existing 0.2.0b1 catalogs use their state at upgrade as the baseline.

### Import an existing archive

Back it up first. The two offline commands below validate the old report and then create a new database. A legacy file starts as unverified. Missing results start as deferred. Include `--all` if the original report includes versions.

If an interrupted run omitted IDs from the old report, the preview lists them. Import keeps each ID, queues any existing file for review and defers entries without files. Correct malformed rows or duplicate headers before importing.

```sh
lba songs.md --out old-archive --legacy-preview
lba songs.md --out old-archive --import-legacy
```

### Experimental MusicBrainz drafts

Use metadata search to choose the correct performer. Replace ARTIST-MBID with the returned UUID. Check the draft before searching. Repeating the import appends previously unseen recording IDs and preserves old rows. A catalog may include collaborations, versions and gaps. Observe [MusicBrainz usage conditions](https://musicbrainz.org/doc/MusicBrainz_API).

```sh
lba --search-artist "Example Artist"
lba --mbid ARTIST-MBID --draft songs.csv
lba songs.csv --list
```

### Diagnostics and development

Search exit codes are 0 for completed decisions, 1 for unresolved tracks, 2 for invalid input, 3 for service failures across the run, 4 for storage errors and 130 for an interruption. Demo mode returns 0 when it successfully illustrates unresolved cases.

```sh
python -m unittest discover -s tests -v
python tools/check_readiness.py
python tools/compare_order.py
```

The tests use synthetic responses. The order comparison models costs and does not measure live provider speed or accuracy. Include only invented data when reporting a bug.

## License and use

The original software and documentation in this repository are released under the [MIT License](LICENSE). You are free to use, modify, share, and sell the software, including in commercial and closed-source projects. Keep the copyright notice (including the author's GitHub URL) and the MIT permission notice in copies or substantial portions of the software.

**Original author:** [lowcase-code](https://github.com/lowcase-code). If you include this project in your own work, a credit in your README or credits page is appreciated.

Suggested credit: `Lyrics by Author — lowcase-code (https://github.com/lowcase-code)`.

This license applies only to material the project author has the right to license. Third-party lyrics, recordings, artwork, catalog content, and dependencies are not relicensed by this project. Respect the applicable rights, licenses, and source websites' terms when obtaining or using such material. Lyrics obtained with the tool are not granted an MIT license.
