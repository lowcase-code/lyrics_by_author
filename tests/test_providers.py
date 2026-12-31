"""Synthetic fixtures only. The transport never connects to a host."""
from dataclasses import replace
import json
import socket
import unittest
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from lba.matching import assess, assess_pair, matches, norm
from lba.models import Track
from lba.network import Network, NetworkError
from lba.providers import Finder

TRACK = Track("001", "Test", (), "Brand")
TEXT = "\n".join(f"Synthetic fixture, row number {n}, enough words." for n in range(12))
URL = "https://example.org/single"
ALBUM = "https://example.org/album"


def record(key=1, **data):
    return dict(id=key, artistName="Brand", trackName="Test", plainLyrics=TEXT) | data


def page(label):
    return f'<title>{label}</title><div class="lyrics">{TEXT}</div>'


class OfflineFixtures:
    """Use the real host policy, with an in-memory replacement for every request."""
    def __init__(self, records=(), pages=None, hosts=()):
        self.offline = False
        self.allows = Network(5, allowed_hosts=hosts).allows
        self.records = records
        self.pages = pages or {}
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        if not url.startswith("https://lrclib.net/api/search?"):
            raise AssertionError(url)
        if isinstance(self.records, Exception):
            raise self.records
        return json.dumps(self.records)

    def page(self, url):
        self.calls.append(url)
        value = self.pages[url]
        if isinstance(value, Exception):
            raise value
        return BeautifulSoup(value, "html.parser")


class MatchingTests(unittest.TestCase):
    def test_alias_and_collaboration(self):
        track = replace(TRACK, aliases=("Брэнд",))
        for label in ("БРЭНД — Test", "Brand feat. Guest — Test", "Test — Brand & Guest",
                      "Brand — Test (feat. Guest)", "Brand Test Lyrics"):
            with self.subTest(label=label):
                self.assertEqual(assess(track, label), "match")
        self.assertTrue(track.artist_matches("Брэнд"))
        self.assertFalse(track.artist_matches("Brand New"))
        self.assertEqual(norm(" ЁЖ / ї "), "еж ї")

    def test_versions(self):
        live = replace(TRACK, title="Test (Live)")
        self.assertEqual(assess(live, "Brand — Test Live"), "match")
        self.assertTrue(matches("Test (Live)", "Test Live"))
        for label in ("Brand — Test Live", "Brand — Test (feat. Guest) Remix", "Brand — Test\nTest Live",
                      "Brand — Test — Live", "Brand — Test\nBrand — Test (Acoustic)"):
            with self.subTest(label=label):
                self.assertNotEqual(assess(TRACK, label), "match")
        self.assertNotEqual(assess(live, "Brand — Test"), "match")

    def test_conflicts_and_missing_metadata(self):
        self.assertEqual(assess(TRACK, ""), "unknown")
        self.assertEqual(assess(TRACK, "Other — Something else"), "conflict")
        self.assertEqual(assess_pair(TRACK, "Brand New", "Test"), "ambiguous")
        self.assertNotEqual(assess(TRACK, "Brand\nTest"), "match")
        self.assertNotEqual(assess(TRACK, "Other — Test\nBrand — Test"), "match")


class ProviderTests(unittest.TestCase):
    def test_default_contacts_only_api(self):
        net = OfflineFixtures([record()])
        finder = Finder(net)
        value, url, via = finder.find(replace(TRACK, urls=(URL,)))
        self.assertEqual((value, via), (TEXT, "LRCLIB"))
        self.assertTrue(url.endswith("/1"))
        self.assertEqual(len(net.calls), 1)
        self.assertEqual(parse_qs(urlsplit(net.calls[0]).query), {"track_name": ["Test"], "artist_name": ["Brand"]})
        self.assertEqual([a.outcome for a in finder.attempts], ["manual", "matched"])

    def test_manual_sources_never_fetched(self):
        hosts = ("www.youtube.com", "html.duckduckgo.com", "youtu.be")
        net = OfflineFixtures(hosts=hosts)
        finder = Finder(net)
        finder.find(replace(TRACK, urls=tuple(f"https://{host}/watch" for host in hosts)))
        self.assertEqual(len(net.calls), 1)
        self.assertEqual(finder.outcome, "no_match")
        self.assertEqual(sum(a.outcome == "manual" for a in finder.attempts), 3)

    def test_direct_pages(self):
        for label, expected in (("Brand — Test", "matched"), ("Other — Another", "no_match"),
                                ("Brand New — Test", "needs_review"), ("", "needs_review")):
            with self.subTest(label=label):
                link = URL + "?token=secret"
                net = OfflineFixtures(pages={link: page(label)}, hosts=("example.org",))
                finder = Finder(net)
                text, url, _ = finder.find(replace(TRACK, urls=(link,)))
                self.assertEqual(finder.outcome, expected)
                self.assertEqual(bool(text), expected == "matched")
                self.assertEqual(net.calls[0], link)
                self.assertNotIn("secret", repr((url, finder.notes, finder.attempts, finder.candidate)))

    def test_album_links_same_host_and_row_only(self):
        index = f'<div class="lyrics">{TEXT}</div><a href="https://other.org/test">Test</a>'
        pages = {ALBUM: index + '<a href="/single">Test</a>', URL: page("Brand — Test")}
        net = OfflineFixtures(pages=pages, hosts=("example.org", "other.org"))
        result = Finder(net).find(replace(TRACK, urls=(ALBUM,), album=True))
        self.assertEqual(result, (TEXT, URL, "Markdown"))
        self.assertEqual(net.calls, [ALBUM, URL])

    def test_inline_album_row(self):
        row = f'<li data-track-name="Test"><b class="track-artist">Brand</b><div class="lyrics">{TEXT}</div></li>'
        net = OfflineFixtures(pages={ALBUM: row}, hosts=("example.org",))
        self.assertEqual(Finder(net).find(replace(TRACK, urls=(ALBUM,), album=True)), (TEXT, ALBUM, "Markdown"))

    def test_album_does_not_borrow_credit_or_title_from_other_rows(self):
        rows = ('<li data-track-name="Other"><b itemprop="byArtist">Brand</b>'
                f'<a>Test</a><div class="lyrics">{TEXT}</div></li>'
                f'<li data-track-name="Test"><div class="lyrics">{TEXT}</div></li>')
        net = OfflineFixtures(pages={ALBUM: rows}, hosts=("example.org",))
        finder = Finder(net)
        self.assertFalse(finder.find(replace(TRACK, urls=(ALBUM,), album=True))[0])
        self.assertEqual(finder.outcome, "needs_review")

    def test_ambiguous_candidate_then_exact_match(self):
        net = OfflineFixtures([record(artistName="Brand New")])
        finder = Finder(net)
        self.assertFalse(finder.find(TRACK)[0])
        self.assertEqual(finder.outcome, "needs_review")
        self.assertEqual(finder.candidate.artist, "Brand New")
        net.records.append(record(2))
        self.assertTrue(finder.find(TRACK)[1].endswith("/2"))
        self.assertEqual(finder.outcome, "matched")
        self.assertEqual(len(finder.attempts), 1)

    def test_multiple_independent_html_bodies_require_review(self):
        markup = page("Brand — Test") + f'<div class="lyrics">{TEXT} other</div>'
        finder = Finder(OfflineFixtures(pages={URL: markup}, hosts=("example.org",)))
        self.assertFalse(finder.find(replace(TRACK, urls=(URL,)))[0])
        self.assertEqual((finder.outcome, finder.reason), ("needs_review", "multiple_text_blocks"))
        self.assertFalse(finder.candidate.text)

    def test_blank_plain_falls_back_to_synced_and_invalid_flags_are_errors(self):
        synced = "\n".join("[00:00.10]" + line for line in TEXT.splitlines())
        for blank in (None, "  \n", "\u200b"):
            finder = Finder(OfflineFixtures([record(plainLyrics=blank, syncedLyrics=synced)]))
            self.assertEqual(finder.find(TRACK)[0], TEXT)
        for item in (record(instrumental="false"), record(plainLyrics=0, syncedLyrics=synced)):
            finder = Finder(OfflineFixtures([item]))
            self.assertFalse(finder.find(TRACK)[0])
            self.assertEqual(finder.outcome, "provider_error")

    def test_version_album_duration_and_multiple_texts(self):
        for track, records, reason in (
            (TRACK, [record(trackName="Test Remix")], "ambiguous_identity"),
            (replace(TRACK, album_name="A"), [record(albumName="B")], "album_mismatch"),
            (replace(TRACK, duration=180), [record(duration=200)], "duration_mismatch"),
            (TRACK, [record(), record(2, plainLyrics=TEXT + " edited")], "multiple_candidates")
        ):
            with self.subTest(reason=reason):
                finder = Finder(OfflineFixtures(records))
                self.assertFalse(finder.find(track)[0])
                self.assertEqual((finder.outcome, finder.reason), ("needs_review", reason))
                self.assertIsNotNone(finder.candidate)
        live = replace(TRACK, title="Test (Live)", duration=180, album_name="Festival")
        finder = Finder(OfflineFixtures([record(trackName="Test Live", duration=181, albumName="Festival")]))
        self.assertEqual(finder.find(live)[0], TEXT)

    def test_errors_are_not_empty_results(self):
        for payload, expected in (
            ([], "no_match"), ({}, "provider_error"), ([{}], "provider_error"),
            (socket.gaierror("secret"), "network_error"), (TimeoutError(), "network_error"),
            (NetworkError("rate_limited", 37), "rate_limited"), (NetworkError("blocked"), "blocked"),
            (NetworkError("deferred"), "deferred")
        ):
            with self.subTest(expected=expected):
                finder = Finder(OfflineFixtures(payload))
                self.assertFalse(finder.find(TRACK)[0])
                self.assertEqual(finder.outcome, expected)
                self.assertNotIn("secret", repr(finder.notes))
                if expected == "rate_limited":
                    self.assertEqual(finder.attempts[0].retry_after, 37)

    def test_success_after_error_and_global_outage(self):
        net = OfflineFixtures([record()], {URL: NetworkError("blocked")}, ("example.org",))
        finder = Finder(net)
        self.assertEqual(finder.find(replace(TRACK, urls=(URL,)))[0], TEXT)
        self.assertEqual([a.outcome for a in finder.attempts], ["blocked", "matched"])
        net.offline = True
        self.assertFalse(finder.find(TRACK)[0])
        self.assertEqual(finder.outcome, "deferred")
        self.assertIsNone(finder.candidate)
        self.assertFalse(finder.attempts)
        self.assertEqual(len(net.calls), 2)


if __name__ == "__main__":
    unittest.main()
