import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lba.cli import main
from lba.models import Track
from lba.network import NetworkError
from lba.runner import run, safe_cell
from lba.providers import Finder
from lba.storage import Catalog


class FakeNetwork:
    offline = False

    def __init__(self):
        self.calls = []
        self.response = NetworkError("dns")

    def allows(self, url):
        return True

    def get(self, url):
        self.calls.append(url)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.out = self.folder / "output"
        self.file = self.folder / "input.csv"
        self.file.write_text("Artist,Title,ID\nStar,Song,1\n", encoding="utf-8")
        for redirect in (contextlib.redirect_stdout, contextlib.redirect_stderr):
            quiet = redirect(io.StringIO())
            quiet.__enter__()
            self.addCleanup(quiet.__exit__, None, None, None)

    def cmd(self, *args):
        return main(["--out", str(self.out), *map(str, args)])

    def rows(self):
        content = (self.out / "catalog.json").read_text(encoding="utf-8")
        return {r["code"]: r for r in json.loads(content)["tracks"]}

    def test_offline_demo_round_trip(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError("unexpected network")):
            self.assertEqual(self.cmd("--demo"), 0)
            self.assertEqual(len(self.rows()), 6)
            self.assertEqual(self.rows()["002"]["outcome"], "needs_review")
            self.assertEqual(self.cmd("--approve", "2"), 0)
            local = self.folder / "my.txt"
            local.write_bytes(b"my fixture")
            self.assertEqual(self.cmd("--attach", "003", local), 0)
            self.assertEqual(self.cmd("--demo", "--retry"), 0)
            self.assertEqual([k for k, v in self.rows().items() if v["changed"]], ["004"])
            self.assertTrue(all(r["outcome"] == "matched" for r in self.rows().values()))
            self.assertNotIn("my fixture", str(self.rows()))
            self.assertEqual(self.cmd("--reject", "002"), 0)
            self.assertEqual(self.cmd("--demo"), 0)
            self.assertEqual(self.rows()["002"]["outcome"], "rejected")
            self.assertEqual(self.cmd("--report"), 0)
            self.assertIn("Signal Orchard", (self.out / "catalog.html").read_text(encoding="utf-8"))

    def test_cli_checks_whole_file_even_with_filter(self):
        self.file.write_text("Artist,Title,ID\nStar,Song,1\nStar,Bad\n", encoding="utf-8")
        with patch("lba.cli.Network") as net:
            self.assertEqual(self.cmd(self.file, "--only", "001"), 2)
            net.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_template_and_offline_list(self):
        path = self.folder / "example.md"
        self.assertEqual(main(["--template", str(path)]), 0)
        self.assertEqual(self.cmd(path, "--list"), 0)
        self.assertFalse(self.out.exists())
        self.assertEqual(main(["--template", str(path)]), 4)

    def test_failure_codes_retry_and_refresh(self):
        net = FakeNetwork()
        with patch("lba.cli.Network", return_value=net):
            self.assertEqual(self.cmd(self.file), 3)
            self.assertEqual(self.rows()["001"]["reason"], "dns")
            net.response = "[]"
            self.file.write_text("Artist,Title,ID\nStar,Song,1\nStar,New,2\n", encoding="utf-8")
            self.assertEqual(self.cmd(self.file, "--retry"), 1)
            self.assertNotIn("002", self.rows())
            self.assertEqual(self.cmd(self.file, "--retry"), 0)
            self.assertEqual(len(net.calls), 2)
            self.assertEqual(self.cmd(self.file, "--refresh"), 1)
            self.assertEqual(len(net.calls), 4)

    def test_do_not_retry_early_or_when_blocked(self):
        for failure in [NetworkError("rate_limited", 3600), NetworkError("blocked")]:
            net = FakeNetwork()
            net.response = failure
            track = Track("001", "Example", (), "Artist")
            out = self.folder / failure.kind
            run([track], out, Finder(net))
            run([track], out, Finder(net), retry=True)
            self.assertEqual(len(net.calls), 1)

    def test_recover_when_report_locked(self):
        with patch("lba.runner.write_atomic", side_effect=PermissionError):
            self.assertEqual(self.cmd("--demo"), 4)
        with Catalog(self.out) as db:
            self.assertEqual(len(db.report()["tracks"]), 6)
        self.assertEqual(self.cmd("--report"), 0)
        self.assertTrue(all(row["changed"] for row in self.rows().values()))

    def test_saved_comparison_survives_locked_export_and_rebuild(self):
        self.assertEqual(self.cmd("--demo"), 0)
        with patch("lba.runner.write_atomic", side_effect=PermissionError):
            self.assertEqual(self.cmd("--demo", "--retry"), 4)
        for _ in range(2):
            self.assertEqual(self.cmd("--report"), 0)
            rows = self.rows()
            self.assertEqual([k for k, row in rows.items() if row["changed"]], ["004"])
            self.assertEqual(rows["004"]["previous_outcome"], "network_error")
            self.assertEqual(rows["004"]["outcome"], "matched")
            self.assertEqual(rows["004"]["previous_file_state"], "absent")
        with (self.out / "catalog.csv").open(encoding="utf-8-sig", newline="") as stream:
            exported = list(csv.DictReader(stream, delimiter=";"))
        self.assertEqual(exported[3]["previous_reason"], "timeout")
        page = (self.out / "catalog.html").read_text(encoding="utf-8")
        self.assertIn("Previously · Network error · timeout · absent", page)
        self.assertIn("Changed · 1", page)
        self.assertNotIn("synthetic test fixture", page + str(rows) + str(exported))
        self.assertEqual(self.cmd("--demo"), 0)
        self.assertFalse(any(row["changed"] for row in self.rows().values()))

    def test_compare_review_and_external_file_changes(self):
        self.assertEqual(self.cmd("--demo"), 0)
        self.assertEqual(self.cmd("--reject", "002"), 0)
        self.assertEqual(self.rows()["002"]["previous_outcome"], "needs_review")
        local = self.out / self.rows()["001"]["filename"]
        local.write_bytes(b"edited locally")
        self.assertEqual(self.cmd("--report"), 0)
        self.assertEqual(self.rows()["001"]["previous_file_state"], "present")
        self.assertEqual(self.rows()["001"]["file_state"], "edited")
        self.assertTrue(self.rows()["001"]["changed"])
        self.assertTrue(self.rows()["002"]["changed"])
        self.assertEqual(self.cmd("--approve", "001"), 0)
        self.assertFalse(self.rows()["002"]["changed"])
        self.assertEqual(local.read_bytes(), b"edited locally")

    def test_upgrade_uses_existing_records_as_baseline(self):
        self.assertEqual(self.cmd("--demo"), 0)
        with Catalog(self.out) as db:
            db.db.execute("DROP TABLE report_snapshots")
        self.assertEqual(self.cmd("--demo", "--retry"), 0)
        self.assertEqual([k for k,v in self.rows().items() if v["changed"]], ["004"])
        self.assertEqual(self.rows()["004"]["previous_outcome"], "network_error")
        self.assertEqual(len(self.rows()), 6)

    def test_spreadsheet_escaping(self):
        for cell in ("=2+3", "   @name", "+1", "-1", "\tTest", "＝2"):
            self.assertTrue(safe_cell(cell).startswith("'"))
        self.assertEqual(safe_cell("Safe"), "Safe")

