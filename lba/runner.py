"""Orchestrate one single-artist catalog without coupling exports to search."""
from __future__ import annotations

import csv
import io
import json
import time
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile

from .models import Decision, RETRYABLE
from .review import render
from .storage import Catalog, check_file


def write_atomic(path: Path, data: bytes):
    tmp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(data)
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def safe_cell(value):
    text = str(value)
    if text.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")) or text.startswith(("\t","\r","\n")):
        return "'" + text
    return text


def export(store, changed=()):
    data = store.report(changed)
    fields = ["code", "title", "outcome", "reason", "file_state", "source", "url", "filename", "changed"]
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", quoting=csv.QUOTE_ALL)
    writer.writerow(fields)
    for row in data["tracks"]:
        writer.writerow(safe_cell(row[key]) for key in fields)
    files = {
        "catalog.json": json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"),
        "catalog.html": render(data).encode("utf-8"),
        "catalog.csv": output.getvalue().encode("utf-8-sig"),
    }
    failures = []
    for name, content in files.items():
        try:
            write_atomic(store.folder / name, content)
        except OSError:
            failures.append(name)
    if failures:
        raise OSError("State saved. Close locked files and use --report: " + ", ".join(failures))


def ready(row, retry, refresh):
    if not row:
        return not retry
    if row["file_state"] != "absent" or row["outcome"] in {"needs_review","matched","rejected"}:
        return False
    if row["outcome"] not in RETRYABLE:
        return refresh and row["outcome"] != "blocked" and not retry
    if any(a["outcome"] == "blocked" for a in row["attempts"]):
        return False
    wait = max((a.get("retry_after") or 0 for a in row["attempts"]), default=0)
    return row["updated"] + wait <= time.time()


def run(items, out, finder, *, catalog_id=None, retry=False, refresh=False):
    if not items or len({t.artist for t in items}) != 1 or len({t.code for t in items}) != len(items):
        raise ValueError("Expected distinct track IDs for one artist")
    counts = Counter()
    changed = set()
    with Catalog(out, items[0].artist, catalog_id) as store:
        # Validate every existing ID before making external calls or writing tracks.
        for track in items:
            old = store.state(track.code)
            if old and old["title"] != track.title:
                raise ValueError(f"Changed title for {track.code}. Use a new ID or another --out.")
        for index, track in enumerate(items, 1):
            old = store.state(track.code)
            if retry and (not old or not ready(old, retry, refresh)):
                continue
            if not old and check_file(store.folder / track.filename):
                store.save(track, Decision("needs_review", "unverified_local_file"))
            elif ready(old, retry, refresh):
                text, url, origin = finder.find(track)
                candidate = finder.candidate
                decision = Decision(finder.outcome, finder.reason, origin or (candidate.source if candidate else ""),
                                    url or (candidate.url if candidate else ""), tuple(finder.attempts), candidate)
                store.save(track, decision, text.strip() + "\n" if text else "")
            current = store.state(track.code)
            if any((old or {}).get(k) != current[k] for k in
                   ("outcome", "reason", "file_state", "url", "source", "candidate")):
                changed.add(track.code)
            status = current["outcome"]
            counts[status] += 1
            print(f"[{index}/{len(items)}] {track.code} {status} ({current['reason']})", flush=True)
        export(store, changed)
        print(store.folder / "catalog.html")
    return counts


def exit_code(counts):
    if set(counts) <= {"matched", "rejected"}:
        return 0
    if set(counts) <= {"network_error", "blocked", "rate_limited", "deferred", "provider_error"}:
        return 3
    return 1

