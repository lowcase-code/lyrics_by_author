"""Offline regression tests. Run from the project root with python -m unittest discover -s tests."""
import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

import lyrics_by_author as app


SAMPLE = app.ROOT / "REBUS_discography.md"
TEMPLATE = app.ROOT / "discography.template.md"
LINES = "\n".join(f"Synthetic test line number {i} with enough words." for i in range(12))


def page(markup):
    return BeautifulSoup(markup, "html.parser")


class DiscographyTests(unittest.TestCase):
    def test_sample_and_versions(self):
        main = list(app.tracks(SAMPLE))
        extra = list(app.tracks(SAMPLE, extra=True))
        self.assertEqual(len(main), 73)
        self.assertEqual(sum(t.album for t in main), 35)
        self.assertEqual(len(main[53].urls), 2)
        self.assertEqual(len(extra), 83)
        self.assertEqual(len({t.filename for t in extra}), 83)
        self.assertEqual(main[7].filename, "008 - 20_01.txt")
        self.assertTrue(main[0].artist_matches("Ребус"))

    def test_artist_from_heading_and_override(self):
        first, second = app.tracks(TEMPLATE)
        self.assertEqual(first.artist, "Example Artist")
        self.assertFalse(second.urls)
        override = next(app.tracks(TEMPLATE, artist="A+B / Duo"))
        self.assertTrue(override.artist_matches("A+B / Duo — First Song"))
        self.assertFalse(override.artist_matches("XA+B / Duo"))
        self.assertEqual(app.output_name(override.artist), "A+B _ Duo_lyrics")

    def test_missing_artist_is_an_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "list.md"
            path.write_text("| ID | Title |\n| --- | --- |\n| 1 | Song |", encoding="utf-8")
            with self.assertRaises(ValueError):
                list(app.tracks(path))
            self.assertEqual(next(app.tracks(path, artist="Another Artist")).title, "Song")

    def test_source_wins_and_resume_preserves_user_edits(self):
        net = Mock()
        net.page.return_value = page('<div class="lyrics">' + LINES.replace("\n", "<br>") + "</div>")
        finder = app.Finder(net)
        track = next(app.tracks(TEMPLATE))
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            out = Path(tmp)
            app.run([track], out, finder)
            dest = out / track.filename
            self.assertEqual(dest.read_text(encoding="utf-8").strip(), LINES)
            dest.write_text("Local notes", encoding="utf-8")
            app.run([track], out, finder)
            self.assertEqual(dest.read_text(encoding="utf-8"), "Local notes")
            net.page.assert_called_once_with(track.urls[0])
            net.get.assert_not_called()
            with (out / "report.csv").open(encoding="utf-8-sig", newline="") as f:
                row = next(csv.DictReader(f, delimiter=";"))
            self.assertEqual(row["URL текста"], track.urls[0])
            self.assertIn("Example Artist", parse_qs(urlsplit(row["Поиск вручную"]).query)["q"][0])

    def test_lrclib_checks_artist_and_skips_rebus_catalog(self):
        net = Mock()
        track = list(app.tracks(TEMPLATE))[1]
        net.get.return_value = json.dumps([
            dict(id=1, trackName=track.title, artistName="REBUS", plainLyrics=LINES),
            dict(id=2, trackName=track.title, artistName=track.artist, plainLyrics=LINES),
        ])
        value, url, source = app.Finder(net).find(track)
        self.assertEqual((value, source), (LINES, "LRCLIB"))
        self.assertTrue(url.endswith("/2"))
        query = parse_qs(urlsplit(net.get.call_args.args[0]).query)
        self.assertEqual(query["artist_name"], [track.artist])
        net.page.assert_not_called()

    def test_search_checks_result_and_destination(self):
        net = Mock()
        track = list(app.tracks(TEMPLATE))[1]
        net.get.side_effect = TimeoutError("offline")
        net.page.side_effect = [
            page('<a class="result__a" href="https://example.org/bad">REBUS Second Song</a>'
                 '<a class="result__a" href="https://example.org/good">Example Artist Second Song</a>'),
            page('<h1>Example Artist — Second Song</h1><div class="lyrics">' + LINES + '</div>'),
        ]
        value, url, _ = app.Finder(net).find(track)
        self.assertEqual((value, url), (LINES, "https://example.org/good"))
        query = parse_qs(urlsplit(net.page.call_args_list[0].args[0]).query)
        self.assertIn(track.artist, query["q"][0])
        wrong = page('<title>REBUS Second Song</title><div class="lyrics">' + LINES + '</div>')
        self.assertFalse(app.extract(wrong, url, track, searched=True))

    def test_album_does_not_reuse_unrelated_text(self):
        net = Mock()
        net.page.return_value = page('<div class="lyrics">' + LINES + '</div>')
        net.get.return_value = "[]"
        value, _, _ = app.Finder(net).find(next(app.tracks(SAMPLE)))
        self.assertFalse(value)


if __name__ == "__main__":
    unittest.main()
