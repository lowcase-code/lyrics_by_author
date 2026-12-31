"""Offline release checks. Run from the project root: python -B tools/check_readiness.py

Exit 0 = all checks pass, 1 = known issues reproduced, 2 = unexpected error.
Uses only synthetic inputs and disposable output folders. No network access.
"""
from __future__ import annotations

import contextlib
import io
import json
import socket
import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
URL = "https://example.invalid/test"
TEXT = "\n".join(f"Synthetic fixture row {i} with enough letters for validation." for i in range(10))


class NetworkAttempt(BaseException):
    """Escape even the application's catch-all Exception handlers."""


def deny_network(event, args):
    if event in {"socket.getaddrinfo", "socket.connect", "urllib.Request"}:
        raise NetworkAttempt(event)


def empty_network(app):
    net = Mock(offline=False)
    net.allows.return_value = True
    net.get.return_value = "[]"
    net.page.return_value = app.BeautifulSoup("", "html.parser")
    return net


def direct_conflict(app):
    net = empty_network(app)
    page = app.BeautifulSoup(
        f'<title>Other Artist — Unrelated</title><div class="lyrics">{TEXT}</div>',
        "html.parser",
    )
    empty = net.page.return_value
    net.page.side_effect = lambda url: page if url == URL else empty
    track = app.Track("001", "Test", (URL,), "Brand")
    value, _, _ = app.Finder(net).find(track)
    net.page.assert_called_once_with(URL)
    return not value


def ambiguous_artist(app):
    net = empty_network(app)
    net.get.return_value = json.dumps([
        dict(id=42, artistName="Brand New", trackName="Test", plainLyrics=TEXT)
    ])
    track = app.Track("001", "Test", (), "Brand")
    finder = app.Finder(net)
    value, _, _ = finder.find(track)
    net.get.assert_called_once()
    return not value and finder.outcome == "needs_review"


def wrong_version(app):
    track = app.Track("001", "Test", (), "Brand")
    page = app.BeautifulSoup(
        f'<title>Brand — Test Live Remix</title><div class="lyrics">{TEXT}</div>',
        "html.parser",
    )
    return not app.extract(page, URL, track, searched=True)


def empty_last_cell(app):
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "input.md"
        source.write_text(
            "# Brand · Discography\n| ID | Title | Source |\n|---|---|---|\n"
            "| 1 | First | — |\n| 2 | Second ||\n", encoding="utf-8"
        )
        return [(t.code, t.title) for t in app.tracks(source)] == [
            ("001", "First"), ("002", "Second")
        ]


def run_one(app, out, track, finder):
    with contextlib.redirect_stdout(io.StringIO()):
        counts = app.run([track], out, finder)
    if sum(counts.values()) != 1:
        raise RuntimeError(f"Expected one track outcome, got {counts!r}")
    return next(status for status, count in counts.items() if count)


def dns_vs_missing(app):
    track = app.Track("001", "Test", (), "Brand")
    offline = empty_network(app)
    offline.get.side_effect = socket.gaierror("Synthetic DNS failure")
    offline.page.side_effect = socket.gaierror("Synthetic DNS failure")
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder)
        missing = run_one(app, out / "empty", track, app.Finder(empty_network(app)))
        failed = run_one(app, out / "dns", track, app.Finder(offline))
        return missing != failed


def resume_collision(app):
    first = app.Track("001", "Test", (), "Brand")
    second = app.Track("001", "Test", (), "Other Artist")
    finder = Mock(attempts=[], outcome="matched", reason="fixture", candidate=None)
    finder.find.return_value = (TEXT, URL, "fixture")
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder)
        run_one(app, out, first, finder)
        original = out / first.filename
        before = original.read_bytes()
        same = run_one(app, out, first, finder)
        finder.find.return_value = ("Different synthetic fixture", URL + "-2", "fixture")
        try:
            run_one(app, out, second, finder)
        except ValueError as exc:
            return ("another artist" in str(exc) and same == "matched" and
                    original.read_bytes() == before and finder.find.call_count == 1)
        return False


CHECKS = (
    ("direct_conflict", direct_conflict, "Direct link accepted a different artist and title"),
    ("ambiguous_artist", ambiguous_artist, "Brand matched Brand New"),
    ("wrong_version", wrong_version, "Test matched Test Live Remix"),
    ("empty_last_cell", empty_last_cell, "Markdown row with an empty Source cell was lost"),
    ("dns_vs_missing", dns_vs_missing, "DNS failure and empty search had the same status"),
    ("resume_collision", resume_collision, "Resume reused another artist's result or overwrote it"),
)


def main():
    sys.addaudithook(deny_network)
    sys.path.insert(0, str(ROOT))
    try:
        import lyrics_by_author as app
    except (Exception, SystemExit, NetworkAttempt) as exc:
        print(f"ERROR import: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    issues = errors = 0
    for name, check, message in CHECKS:
        try:
            if check(app):
                print(f"PASS  {name}")
            else:
                issues += 1
                print(f"ISSUE {name}: {message}")
        except (Exception, SystemExit, NetworkAttempt) as exc:
            errors += 1
            print(f"ERROR {name}: {type(exc).__name__}: {exc}", file=sys.stderr)
    print(f"Checks: {len(CHECKS)}, issues: {issues}, errors: {errors}")
    return 2 if errors else int(issues > 0)


if __name__ == "__main__":
    sys.exit(main())
