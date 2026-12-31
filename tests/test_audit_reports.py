"""Offline regression tests for the report reader, independent of artist data."""
import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from tools.audit_reports import audit_report, main


class ReportAuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "report.csv"

    def write_report(self, *rows):
        with self.path.open("w", encoding="utf-8-sig", newline="") as fp:
            writer = csv.writer(fp, delimiter=";")
            writer.writerow(["Номер", "Название", "Статус", "Найдено через", "Файл", "Примечания"])
            writer.writerows(rows)

    def test_read_only_json(self):
        path = self.folder / "001 - Private.txt"
        path.write_bytes(b"fixture")
        self.write_report(["001", "Private", "Сохранено", "LRCLIB", path.name, "https://example.invalid"])
        before = self.path.read_bytes()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([str(self.path), "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())[0]["sources"], {"LRCLIB": 1})
        for hidden in ("Private", "example.invalid", "fixture", self.folder.name):
            self.assertNotIn(hidden, out.getvalue())
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(path.read_bytes(), b"fixture")

    def test_multiple_diagnostic_signals(self):
        self.write_report(
            ["001", "Demo", "Не найдено", "", "", "getaddrinfo failed | требуется ручная проверка"],
            ["002", "Two", "Не найдено", "", "", "HTTP Error 429 | timed out"],
            ["003", "Three", "Не найдено", "", "", "HTTP Error 403"],
        )
        result = audit_report(self.path)
        self.assertEqual(result["manual_ids"], ["001", "003"])
        self.assertEqual(result["retry_ids"], ["001", "002"])
        self.assertEqual(result["diagnostics"], dict(dns=1, anti_bot=1, http_403=1, http_429=1, timeout=1))

    def test_empty_missing_and_duplicate(self):
        (self.folder / "001 - Demo.txt").touch()
        self.write_report(
            ["001", "Demo", "Уже есть", "", "001 - Demo.txt", ""],
            ["001", "Name", "Сохранено", "LRCLIB", "001 - Name.txt", ""],
        )
        self.assertEqual(set(audit_report(self.path)["issues"]), {"duplicate_id", "empty_file", "missing_file"})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main([str(self.path)]), 1)

    def test_reject_path_components(self):
        self.write_report(["005", "Five", "Сохранено", "Поиск", "../file.txt", ""])
        self.assertEqual(audit_report(self.path)["issues"]["unsafe_filename"], ["005"])

    def test_bad_input_does_not_hide_valid_report(self):
        self.write_report(["001", "Demo", "Не найдено", "", "", ""])
        broken = self.folder / "broken.csv"
        broken.write_text("invalid", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([str(broken), str(self.path), "--json"]), 2)
        first, second = json.loads(out.getvalue())
        self.assertIn("error", first)
        self.assertEqual(second["unresolved"], 1)


if __name__ == "__main__":
    unittest.main()
