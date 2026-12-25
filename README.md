# Lyrics by Author

[Русская инструкция](README.ru.md) · [Blank discography format](discography.template.md) · [REBUS example](REBUS_discography.md)

A Python command-line tool that reads a Markdown discography, checks each track's sources and searches for missing lyrics. It writes one UTF-8 text file per match and records the source in a CSV report.

**Change artists by changing the Markdown file.** The first heading supplies the artist name. You can write the list yourself or use the prompt below with an AI assistant. The script runs without an AI account or API key.

## Quick start

Use Python 3.10 or newer. Run these commands from a terminal.

```sh
git clone https://github.com/lowcase-code/lyrics_by_author.git
cd lyrics_by_author
python -m pip install -r requirements.txt
python lyrics_by_author.py --list
```

The last command previews the bundled REBUS discography offline. Start with two tracks, then run the whole list. A second run skips existing nonempty files.

```sh
python lyrics_by_author.py --only 003,042
python lyrics_by_author.py
```

The example has 73 main tracks. Add `--all` to include four alternate versions and six unverified titles. These counts describe the input, not the number of lyrics available online.

## Prepare another artist's discography with AI

Give a web-enabled AI assistant [the template](discography.template.md) or [the full REBUS example](REBUS_discography.md). Replace `[ARTIST]` below with the exact stage name. An official profile link helps distinguish artists with similar names.

```text
Rewrite the attached Markdown discography for [ARTIST]. Use the attachment
as a format reference. Remove all example tracks and links.
Check official releases, the artist's channel and public music catalogs.
Return only a UTF-8 Markdown document, without an outer code fence.
Use the actual artist name in the first heading and keep the centered dot.

# [ARTIST] · Discography

## Tracks

| ID | Title | Source |
|---:|---|---|

Use one row per verified song. Assign unique IDs starting at 001.
Keep original spellings. Merge duplicate releases of the same recording.
Use [Track page](URL) for a verified song-specific link, or — if none
is available. Do not invent titles or links. Do not include lyrics.
Omit uncertain matches. Keep the ID, Title and Source headers unchanged.
```

Save the result as `my_discography.md`. Review the artist, track count and links before running the search. The file name can be anything.

```sh
python lyrics_by_author.py my_discography.md --list
python lyrics_by_author.py my_discography.md --only 001
python lyrics_by_author.py my_discography.md
```

For example, the heading `# Example Artist · Discography` selects **Example Artist** and writes to `Example Artist_lyrics/` beside the input. A dash in the Source column starts the fallback search immediately. The template's example.org URL is only a placeholder.

## Search and results

1. Check links in the row first. For the bundled album tables, follow the matching track on the album page. YouTube checks the public description only.
2. Try the dedicated Lirik catalog for REBUS, then LRCLIB and DuckDuckGo. Other artists go straight from the supplied sources to LRCLIB and DuckDuckGo.
3. Save a match as a numbered TXT and update `report.csv` after each track. The report includes the source URL, a manual search link and diagnostic notes.

The CLI's progress messages and CSV fields are in Russian. **Сохранено** means saved, **Уже есть** means skipped because the file exists, and **Не найдено** means the run could not verify a match. Inspect the notes for connection failures or blocked pages. Exit code `1` indicates at least one unresolved track.

| Option | Purpose |
|---|---|
| `--list` | Preview the parsed tracks without network requests or output files. |
| `--only 001,007` | Process selected IDs. Keep IDs stable between runs. |
| `--all` | Include the extra sections in the REBUS example. |
| `--artist "Stage Name"` | Override the heading for lookup. The input links stay unchanged. |
| `--out "results/artist"` | Choose a separate folder for this artist. |
| `--timeout 20` | Set the network timeout in seconds. Default is 12. |

Search depends on page markup and availability. Short texts may be skipped, and matches can be incomplete. Check the cited page before relying on a result. Only process material you have permission to use and follow each site's terms. Generated lyrics and reports are excluded from Git by default.

## Offline tests

```sh
python -m unittest discover -s tests -v
```

## License and use

The original software and documentation in this repository are released under the [MIT License](LICENSE). You are free to use, modify, share, and sell the software, including in commercial and closed-source projects. Keep the copyright notice (including the author's GitHub URL) and the MIT permission notice in copies or substantial portions of the software.

**Original author:** [lowcase-code](https://github.com/lowcase-code). If you include this project in your own work, a credit in your README or credits page is appreciated.

Suggested credit: `Lyrics by Author — lowcase-code (https://github.com/lowcase-code)`.

This license applies only to material the project author has the right to license. Third-party lyrics, recordings, artwork, catalog content, and dependencies are not relicensed by this project. Respect the applicable rights, licenses, and source websites' terms when obtaining or using such material. Lyrics obtained with the tool are not granted an MIT license.
