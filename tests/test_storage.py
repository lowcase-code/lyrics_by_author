import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lba.models import Candidate, Decision, Track
from lba.storage import Catalog, legacy_preview


class StorageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.track = Track("001", "Example", (), "Artist")
        self.dest = self.out / self.track.filename
        self.ok = Decision("matched", "example", "demo", "https://example.org/test")

    def test_interrupted_publication_recovers_origin(self):
        with Catalog(self.out, "Artist") as store:
            with patch("lba.storage.publish_new", side_effect=OSError("disconnected")):
                with self.assertRaises(OSError):
                    store.save(self.track, self.ok, "my fixture")
        self.assertFalse(self.dest.exists())
        with Catalog(self.out) as store:
            self.assertEqual(self.dest.read_text(), "my fixture")
            self.assertEqual(store.state("001")["source"], "demo")
            self.assertEqual(store.raw("001")[1], "")

    def test_identity_and_manual_edit(self):
        with Catalog(self.out, "Artist", "list1") as store:
            store.save(self.track, self.ok, "original")
            self.dest.write_text("edited")
            self.assertEqual(store.state("001")["file_state"], "edited")
            with self.assertRaises(ValueError):
                store.save(self.track, self.ok, "replacement")
            store.review("001", "approve")
            self.assertEqual(store.state("001")["outcome"], "matched")
            self.assertEqual(self.dest.read_text(), "edited")
            with self.assertRaises(ValueError):
                store.save(Track("001", "Different", (), "Artist"), self.ok, "fixture")
        for owner, catalog in [("Other", "list1"), ("Artist", "list2")]:
            with self.assertRaises(ValueError):
                Catalog(self.out, owner, catalog)

    def test_decisions_and_private_candidate(self):
        draft = Candidate("Artist", "Example (live)", "", "demo", "local draft")
        with Catalog(self.out, "Artist") as store:
            store.save(self.track, Decision("needs_review", candidate=draft))
            self.assertFalse(self.dest.exists())
            self.assertNotIn("local draft", str(store.report()))
            store.review("001", "approve")
            self.assertEqual(self.dest.read_text(), "local draft")
            store.review("001", "reject")
        with Catalog(self.out) as store:
            self.assertEqual(store.state("001")["outcome"], "rejected")
            self.assertTrue(self.dest.exists())

    def test_approval_validates_local_files_without_rewriting_them(self):
        with Catalog(self.out, "Artist") as store:
            store.save(self.track, Decision("needs_review"))
            for data in [b"\xff", b" \t\r\n", b"text\x00data", b"\xef\xbb\xbf"]:
                with self.subTest(data=data):
                    self.dest.write_bytes(data)
                    with self.assertRaises(ValueError):
                        store.review("001", "approve")
                    self.assertEqual(store.state("001")["outcome"], "needs_review")
                    self.assertEqual(self.dest.read_bytes(), data)
            good = b"\xef\xbb\xbfLocal fixture\r\n"
            self.dest.write_bytes(good)
            store.review("001", "approve")
            self.assertEqual(store.state("001")["outcome"], "matched")
            self.assertEqual(self.dest.read_bytes(), good)

    def test_legacy_preview_and_import_preserve_originals(self):
        self.dest.write_bytes(b"mine")
        report = self.out / "report.csv"
        with report.open("w", encoding="utf-8-sig", newline="") as fp:
            writer = csv.writer(fp, delimiter=";")
            writer.writerow(["Номер","Название","Статус","Файл"])
            writer.writerow(["001","Example","Сохранено",self.dest.name])
        raw = report.read_bytes()
        with self.assertRaises(ValueError):
            Catalog(self.out, "Artist")
        rows = legacy_preview(self.out, [self.track])
        with Catalog(self.out, "Artist", legacy=rows) as store:
            self.assertEqual(store.state("001")["outcome"], "needs_review")
        self.assertEqual(report.read_bytes(), raw)
        self.assertEqual(self.dest.read_bytes(), b"mine")

    def test_partial_legacy_keeps_missing_ids_and_orphan_files(self):
        report = self.out / "report.csv"
        report.write_text("Номер;Название;Статус;Файл\n001;Example;Не найдено;\n", encoding="utf-8")
        items = [self.track, Track("002", "Second", (), "Artist")]
        items.append(Track("003", "Third", (), "Artist"))
        orphan = self.out / items[-1].filename
        orphan.write_bytes(b"local data")
        records = legacy_preview(self.out, items)
        self.assertFalse((self.out / "catalog.sqlite3").exists())
        with Catalog(self.out, "Artist", legacy=records) as store:
            self.assertEqual(store.state("001")["reason"], "legacy_unverified")
            self.assertEqual(store.state("002")["reason"], "legacy_not_listed")
            self.assertEqual(store.state("002")["outcome"], "deferred")
            self.assertEqual(store.state("003")["outcome"], "needs_review")
            self.assertEqual(store.state("003")["reason"], "legacy_not_listed")
        self.assertEqual(orphan.read_bytes(), b"local data")

    def test_legacy_rejects_duplicate_headers_and_ragged_rows(self):
        report = self.out / "report.csv"
        header = "Номер;Название;Статус;Файл"
        row = "001;Example;Не найдено;"
        for fields, values in [(header + ";Файл", row + ";"), (header, row + ";extra"),
                               (header + ";URL текста", row)]:
            with self.subTest(fields=fields, values=values):
                report.write_text(fields + "\n" + values + "\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "column"):
                    legacy_preview(self.out, [self.track])

