import base64
import hashlib
from unittest import TestCase

from bs4 import BeautifulSoup

from lba.models import OUTCOMES
from lba.review import render


def report(**fields):
    track = dict(code="003", title="Song", outcome="needs_review", file_state="absent",
                 reason="uncertain_version", candidate=dict(artist="Example", title="Song (Live)",
                 source="Test", url="https://example.org/a?token=PRIVATE", text="DO_NOT_INCLUDE"))
    track.update(fields)
    return BeautifulSoup(render(dict(artist="Демо", tracks=[track], schema_version=1)), "html.parser")


class ReviewTests(TestCase):
    def test_metadata_only_with_actionable_decisions(self):
        page = report()
        self.assertNotIn("DO_NOT_INCLUDE", str(page))
        self.assertNotIn("PRIVATE", str(page))
        self.assertEqual(page.a["href"], "https://example.org/a")
        self.assertIn("Song (Live)", page.text)
        self.assertIn("--approve 003", page.text)
        self.assertIn("--reject 003", page.text)
        self.assertIn("--attach 003 FILE", page.text)
        self.assertNotIn("--retry", page.text)
        self.assertIn("--retry", report(outcome="rate_limited", candidate=None).text)

    def test_local_file_actions(self):
        local = report(candidate=None, file_state="edited", can_approve=True)
        self.assertIn("--approve 003", local.text)
        self.assertNotIn("--attach", local.text)
        self.assertNotIn("--approve", report(can_approve=False).text)

    def test_untrusted_metadata_cannot_create_markup_or_commands(self):
        bad = '"><script>alert(1)</script><img src=x>'
        page = report(code="003 && echo bad", title=bad, reason=bad, candidate=None,
                      source=bad, url="javascript:alert(1)", attempts=[
                          {"provider": bad, "detail": bad, "outcome": bad}])
        self.assertEqual(len(page.find_all("script")), 1)
        self.assertFalse(page.select("img, a, iframe, form, [onclick], [onerror], [src]"))
        self.assertIn(bad, page.text)
        self.assertNotIn("echo", " ".join(c.text for c in page.find_all("code")))
        policy = page.find("meta", attrs={"http-equiv": "Content-Security-Policy"})["content"]
        digest = base64.b64encode(hashlib.sha256(page.script.string.encode()).digest()).decode()
        self.assertIn(f"'sha256-{digest}'", policy)
        self.assertIn("default-src 'none'", policy)

    def test_all_filters_and_search(self):
        data = dict(artist="Demo", tracks=[dict(code=f"{i:03}", title=f"Test {i}", outcome=s)
                                           for i, s in enumerate(sorted(OUTCOMES))])
        page = BeautifulSoup(render(data), "html.parser")
        self.assertEqual({b["data-filter"] for b in page.select("button")}, OUTCOMES | {""})
        self.assertEqual(len(page.select("tr[data-search]")), len(OUTCOMES))
        self.assertIsNotNone(page.select_one('input[type="search"]'))
        self.assertIn("No tracks", render(dict(artist="Demo", tracks=[])))
