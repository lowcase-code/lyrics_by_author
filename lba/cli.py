"""Public CLI for version 0.2."""
import argparse
import csv
import json
import sqlite3
import sys
from pathlib import Path

from . import __version__
from .demo import demonstrate
from .discography import output_name, tracks
from .network import Network, NetworkError
from .providers import Finder
from .runner import exit_code, export, run
from .storage import Catalog, DB, legacy_preview

TEMPLATE = """# Example Artist · Discography

## Tracks

| ID | Title | Source |
|---:|---|---|
| 001 | North Window | — |
| 002 | Blue Station | — |
"""


def parser():
    p = argparse.ArgumentParser(prog="lba", description="Check one artist's catalog and review uncertain results.")
    p.add_argument("file", nargs="?", type=Path, help="Markdown or CSV discography")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--out", type=Path, help="dedicated local folder for this list")
    p.add_argument("--artist", help="override artist name")
    p.add_argument("--all", action="store_true", help="include extra versions and unconfirmed rows")
    p.add_argument("--only", help="comma-separated IDs to process")
    p.add_argument("--timeout", type=int, default=12)
    p.add_argument("--allow-host", action="append", default=[], help="permit HTML from this exact source host")
    p.add_argument("--draft", type=Path, help="output CSV for --mbid")
    options = p.add_mutually_exclusive_group()
    options.add_argument("--retry", action="store_true", help="recheck temporary failures only")
    options.add_argument("--refresh", action="store_true", help="also revisit no matches and provider errors")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="validate and list the input offline")
    mode.add_argument("--demo", action="store_true", help="offline six-track tutorial")
    mode.add_argument("--template", type=Path, metavar="FILE", help="create a new sample Markdown file")
    mode.add_argument("--legacy-preview", action="store_true", help="check report.csv against the input offline")
    mode.add_argument("--import-legacy", action="store_true", help="import previous results as unverified")
    mode.add_argument("--report", action="store_true", help="rebuild local reports without network access")
    mode.add_argument("--approve", metavar="ID", help="accept the current local file or a pending candidate")
    mode.add_argument("--reject", metavar="ID", help="reject and preserve any existing file")
    mode.add_argument("--attach", nargs=2, metavar=("ID", "FILE"), help="attach your UTF-8 TXT to a missing entry")
    mode.add_argument("--search-artist", metavar="NAME", help="search MusicBrainz metadata")
    mode.add_argument("--mbid", help="create or update an experimental MusicBrainz CSV using --draft")
    return p


def _execute(a, default):
    if a.timeout < 1:
        raise ValueError("--timeout must be positive")
    if bool(a.mbid) != bool(a.draft):
        raise ValueError("Use --mbid ID and --draft PATH.csv together")
    actions = [key for key in ("approve", "reject", "attach", "report") if getattr(a, key) is not None
               and getattr(a, key) is not False]
    special = actions or a.demo or a.template or a.search_artist or a.mbid
    if special and (a.file or a.only is not None or a.all or a.artist is not None):
        raise ValueError("This command does not take an input list or ID filters")
    if (a.retry or a.refresh) and (actions or a.list or a.legacy_preview or a.import_legacy
                                   or a.template or a.search_artist or a.mbid):
        raise ValueError("Use --retry or --refresh only for a catalog run")
    if a.template:
        with a.template.open("x", encoding="utf-8") as stream:
            stream.write(TEMPLATE)
        return 0
    if a.demo:
        demonstrate(a.out or Path("lba-demo"), a.retry)
        return 0
    if actions:
        if not a.out:
            raise ValueError("Specify --out DIR")
        action = actions[0]
        with Catalog(a.out) as store:
            changed = set()
            if action != "report":
                code = (a.attach[0] if a.attach else getattr(a, action)).zfill(3)
                store.review(code, action, Path(a.attach[1]) if a.attach else None)
                changed.add(code)
            export(store, changed)
            print(a.out / "catalog.html")
        return 0
    if a.search_artist or a.mbid:
        from .musicbrainz import search_artists, update_draft
        net = Network(a.timeout, ["musicbrainz.org"])
        if a.search_artist:
            print(json.dumps(search_artists(a.search_artist, net), indent=2, ensure_ascii=False))
        else:
            artist, added, total = update_draft(a.mbid, a.draft, net)
            print(f"{artist} · {added} added · {total} total · {a.draft}")
        return 0

    path = a.file or default or Path("REBUS_discography.md")
    if not path.is_file():
        raise ValueError("Provide a list, or create one with --template my.md. Try --demo for an offline run.")
    items = list(tracks(path, a.all, a.artist))
    artist = items[0].artist
    out = a.out or path.resolve().parent / output_name(artist)
    if a.only is not None:
        if a.import_legacy or a.legacy_preview:
            raise ValueError("Review all legacy rows before filtering")
        parts = [part.strip() for part in a.only.split(",")]
        if not all(parts):
            raise ValueError("Empty ID in --only")
        codes = {part.zfill(3) for part in parts}
        missing = codes.difference(t.code for t in items)
        if missing:
            raise ValueError("Unknown IDs: " + ", ".join(sorted(missing)))
        items = [t for t in items if t.code in codes]
    print(f"{path.name} — {artist} — {len(items)}")
    if a.list:
        for track in items:
            print(track.code, track.title, f"({len(track.urls)} links)" if track.urls else "search")
        return 0
    identity = path.name
    if a.legacy_preview or a.import_legacy:
        records = legacy_preview(out, items)
        missing = sorted(code for code, (_, _, url) in records.items() if url is None)
        print(f"Legacy records: {len(records) - len(missing)}, "
              f"local files: {sum(bool(r[1]) for r in records.values())}")
        if missing:
            print(f"Missing from report ({len(missing)}): {', '.join(missing)}")
            print("Existing files will need review. Other missing IDs will be deferred.")
        if a.import_legacy:
            with Catalog(out, artist, identity, legacy=records) as store:
                export(store, set(records))
        return 0
    if a.retry and not (out / DB).is_file():
        raise ValueError("No previous run to retry")
    counts = run(items, out, Finder(Network(a.timeout, a.allow_host)), catalog_id=identity,
                 retry=a.retry, refresh=a.refresh)
    print("  ".join(f"{status}={count}" for status, count in sorted(counts.items())))
    return exit_code(counts)


def main(argv=None, *, default=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = parser()
    args = p.parse_args(argv)
    try:
        return _execute(args, default)
    except KeyboardInterrupt:
        print("Stopped. Rerun the same command to resume.", file=sys.stderr)
        return 130
    except (ValueError, csv.Error) as exc:
        print(f"Input error: {exc}", file=sys.stderr)
        return 2
    except NetworkError as exc:
        print(f"Service unavailable: {exc.kind}", file=sys.stderr)
        return 3
    except (OSError, sqlite3.Error) as exc:
        print(f"Storage error: {exc}", file=sys.stderr)
        return 4

