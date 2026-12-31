"""Artist lookup and atomic draft updates using synthetic MusicBrainz responses."""
import codecs
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from lba.discography import tracks
from lba.musicbrainz import search_artists, update_draft


def uid(n):
    return str(UUID(int=n))


MBID = uid(100)
ARTIST = {"id": MBID, "name": "Приклад"}
FIRST = {"id": uid(1), "title": "First", "length": 211500}
LIVE = {"id": uid(2), "title": "First", "length": 256000, "disambiguation": "Live"}
OTHER = {"id": uid(3), "title": "Third (Demo)"}


def page(*items, offset=0, count=None):
    return {"recording-count": len(items) if count is None else count,
            "recording-offset": offset, "recordings": list(items)}


class Fixture:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def get(self, url):
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname != "musicbrainz.org":
            raise AssertionError(url)
        self.calls.append((parts.path, parse_qs(parts.query)))
        item = next(self.responses)
        if isinstance(item, BaseException):
            raise item
        return json.dumps(item)


class MusicBrainzTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "draft.csv"

    def rows(self):
        return list(csv.DictReader(io.StringIO(self.path.read_text(encoding="utf-8-sig"))))

    def create(self):
        return update_draft(MBID, self.path, Fixture(ARTIST, page(FIRST)))

    def test_search_preserves_homonyms_and_quotes(self):
        net = Fixture({"artists": [ARTIST, ARTIST, dict(ARTIST, id=uid(200), country="UA",
                                                      disambiguation="local group")]})
        result = search_artists('Example "A" & B', net)
        self.assertEqual([item["id"] for item in result], [MBID, uid(200)])
        self.assertEqual(result[0]["country"], "")
        self.assertEqual(result[1]["disambiguation"], "local group")
        endpoint, query = net.calls[0]
        self.assertEqual(endpoint, "/ws/2/artist")
        self.assertEqual(query["query"], [r'artist:"Example \"A\" & B"'])
        self.assertEqual(query["fmt"], ["json"])

    def test_pages_use_returned_offset_deduplicate_by_recording(self):
        net = Fixture(ARTIST, page(FIRST, LIVE, count=4), page(LIVE, OTHER, offset=2, count=4))
        self.assertEqual(update_draft(MBID, self.path, net), ("Приклад", 3, 3))
        self.assertEqual([args["offset"] for _, args in net.calls[1:]], [["0"], ["2"]])
        self.assertTrue(self.path.read_bytes().startswith(codecs.BOM_UTF8))
        parsed = list(tracks(self.path))
        self.assertEqual([t.code for t in parsed], ["001", "002", "003"])
        self.assertEqual([t.duration for t in parsed], [212, 256, None])
        self.assertEqual([t.title for t in parsed], ["First", "First", "Third (Demo)"])
        self.assertEqual(self.rows()[1]["Recording note"], "Live")
        self.assertTrue(all(not t.urls for t in parsed))

    def test_append_keeps_edits_recordings_and_stable_ids(self):
        self.create()
        old = self.path.read_bytes().replace(b"001,", b"018,", 1)
        old = old.replace(b"First,,", b"Corrected,https://example.org/,")
        self.path.write_bytes(old.rstrip())
        net = Fixture(ARTIST, page(OTHER, dict(FIRST, title="New metadata")))
        self.assertEqual(update_draft(MBID, self.path, net)[1:], (1, 2))
        after = self.path.read_bytes()
        self.assertTrue(after.startswith(old.rstrip()))
        self.assertEqual([t.code for t in tracks(self.path)], ["018", "019"])
        self.assertEqual(self.rows()[0]["Title"], "Corrected")
        self.assertEqual(self.rows()[0]["Source"], "https://example.org/")
        self.assertEqual(update_draft(MBID, self.path, Fixture(ARTIST, page(OTHER)))[1:], (0, 2))
        self.assertEqual(self.path.read_bytes(), after)

    def test_rejects_unrelated_csv_artist_or_changed_header_before_network(self):
        self.create()
        old = self.path.read_bytes()
        for data in (b"ID,Artist,Title\n1,Other,Title", old.replace(b"Title", b"Name"),
                     old.replace(MBID.encode(), uid(77).encode()), old + old.splitlines(True)[-1]):
            with self.subTest(data=data[:16]):
                self.path.write_bytes(data)
                net = Fixture()
                with self.assertRaises(ValueError):
                    update_draft(MBID, self.path, net)
                self.assertFalse(net.calls)
                self.assertEqual(self.path.read_bytes(), data)

    def test_incomplete_pages_interruptions_and_identity_mismatch_leave_prior_bytes(self):
        self.create()
        old = self.path.read_bytes()
        for net in (Fixture(dict(ARTIST, id=uid(500))), Fixture(dict(ARTIST, name="Other")),
                    Fixture(ARTIST, page(LIVE, count=2), KeyboardInterrupt()),
                    Fixture(ARTIST, page(LIVE, count=2), page(count=2, offset=1)),
                    Fixture(ARTIST, page(LIVE, count=2), page(OTHER, count=3, offset=1)),
                    Fixture(ARTIST, page(LIVE, {"id": "invalid"}))):
            with self.subTest(net=net):
                with self.assertRaises((ValueError, KeyboardInterrupt)):
                    update_draft(MBID, self.path, net)
                self.assertEqual(self.path.read_bytes(), old)

    def test_interrupted_replace_cleans_up(self):
        self.create()
        old = self.path.read_bytes()
        with patch.object(Path, "replace", side_effect=PermissionError("open elsewhere")):
            with self.assertRaises(PermissionError):
                update_draft(MBID, self.path, Fixture(ARTIST, page(LIVE)))
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_detects_concurrent_user_edit(self):
        self.create()
        changed = self.path.read_bytes().replace(b"First,", b"Edited,")
        net = Fixture(ARTIST, page(LIVE))
        get = net.get

        def edit(url):
            self.path.write_bytes(changed)
            return get(url)

        net.get = edit
        with self.assertRaisesRegex(ValueError, "edited"):
            update_draft(MBID, self.path, net)
        self.assertEqual(self.path.read_bytes(), changed)

    def test_new_empty_or_invalid_input_never_creates_a_file(self):
        for key, net in (("not-an-id", Fixture()), (MBID, Fixture(ARTIST, page())),
                         (MBID, Fixture(ARTIST, page(dict(FIRST, title=""))))):
            with self.assertRaises(ValueError):
                update_draft(key, self.path, net)
            self.assertFalse(self.path.exists())

    def test_formula_prefixes_are_neutralized(self):
        net = Fixture(ARTIST, page(dict(FIRST, title="=1+1", disambiguation="@tag")))
        update_draft(MBID, self.path, net)
        row = self.rows()[0]
        self.assertEqual(row["Title"], "'=1+1")
        self.assertEqual(row["Recording note"], "'@tag")
