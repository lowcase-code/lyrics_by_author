"""Import and diagnostic tests. All examples are local and synthetic."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from lba.discography import artist_name, output_name, tracks


class ManifestTests(TestCase):
    def write(self, text, suffix=".md"):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        path = Path(work.name) / ("input" + suffix)
        path.write_text(text, encoding="utf-8-sig")
        return path

    def test_languages_empty_source_and_reordered_columns(self):
        for heading, title, source in (
            ("Дискографія", "Назва", "Джерело"),
            ("Дискография", "Название", "Источник"),
            ("Discography", "Title", "Source"),
        ):
            with self.subTest(heading=heading):
                path = self.write(f"# Зразок · {heading}\n| {title} | № | {source} |\n"
                                  "|---|---|---|\n| A \\| B | 8 ||\n| C | 23 | — |")
                first, second = tracks(path)
                self.assertEqual((first.code, first.title, first.urls), ("008", "A | B", ()))
                self.assertEqual(second.code, "023")
                self.assertEqual(artist_name(path), "Зразок")
                self.assertEqual(output_name("A / Duo"), "A _ Duo_lyrics")

    def test_fail_before_returning_any_rows(self):
        header = "# Demo · Discography\n|ID|Title|Source|\n|--|--|--|\n|1|A||\n"
        for row in ("|001|Other||", "|2|B|", "|2||-|", "|abc|B||", "|2|B|[x](file:///test)|",
                    "|2|B|invalid|", "|2|B|[x](https://broken|", "2|B|—|"):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "Line 5"):
                tracks(self.write(header + row))

    def test_duplicate_alias_headers(self):
        with self.assertRaisesRegex(ValueError, "Line 2"):
            tracks(self.write("# Demo · Discography\n| ID | № | Title |\n| 1 | 2 | X |"))

    def test_versions_and_supplementary_tables(self):
        path = self.write("""# Demo · Discography
## Albums
### Demo EP
[Album](https://example.org/EP_(1))
[See notes](#notes)
|Title|ID|
|---|---|
|Test|1|
## Versions
|Version|Original ID|
|---|---|
|Test Live|1|
|Test Remix|001|
## Unverified
|Title|Notes|
|---|---|
|Unknown|TBC|
## Notes
|№ песни|Название|
|---|---|
|001|Test|
""")
        first, = tracks(path)
        self.assertTrue(first.album)
        self.assertEqual(first.album_name, "Demo EP")
        self.assertEqual(first.urls, ("https://example.org/EP_(1)",))
        self.assertEqual([t.code for t in tracks(path, True)], ["001", "001-v1", "001-v2", "check-01"])

    def test_csv_quoting_and_metadata(self):
        path = self.write('Artist,ID,Title,Aliases,Album,Duration,Source\n'
                          'Demo,8,"Example, A",Alt; Демо,Single,3:15,https://example.org/a\n'
                          'Demo,9,Example,Alt,,121,', ".CSV")
        first, second = tracks(path)
        self.assertEqual(artist_name(path), "Demo")
        self.assertEqual(first.title, "Example, A")
        self.assertEqual(first.aliases, ("Alt", "Демо"))
        self.assertEqual((first.album_name, first.duration, second.duration), ("Single", 195, 121))
        self.assertFalse(first.album)
        self.assertEqual(first.urls, ("https://example.org/a",))

    def test_csv_semicolon_and_override(self):
        path = self.write("№;Назва;Джерело\n1;Demo;", ".csv")
        with self.assertRaisesRegex(ValueError, "Line 2"):
            tracks(path)
        self.assertEqual(next(tracks(path, artist="Demo")).code, "001")

    def test_csv_invalid_values(self):
        for row in ("Other,2,B,4", "Demo,1,B,2", "Demo,2,B,1:78", "Demo,2,B", 'Demo,2,"B,10'):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "Line 3"):
                tracks(self.write("Artist,ID,Title,Duration\nDemo,1,A,1\n" + row, ".csv"))
