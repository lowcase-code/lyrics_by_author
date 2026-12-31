import json
import unittest

from lba.models import Attempt, Candidate, Decision, OUTCOMES, SCHEMA_VERSION, public_link


class ModelTests(unittest.TestCase):
    def test_all_outcomes_have_serializable_metadata_only(self):
        for status in OUTCOMES:
            with self.subTest(status=status):
                url = "https://example.org/test?secret=123#private"
                demo = Candidate("Demo", "One", url, "demo", "private fixture")
                decision = Decision(status, "example", "demo", url, (Attempt("demo", status),), demo)
                raw = json.dumps(dict(schema_version=SCHEMA_VERSION, **decision.report()))
                self.assertEqual(json.loads(raw)["outcome"], status)
                self.assertNotIn("private", raw)
                self.assertNotIn("secret", raw)

    def test_invalid_state_or_source(self):
        with self.assertRaises(ValueError):
            Decision("missing")
        self.assertFalse(public_link("https://user:pass@example.org/foo"))
        self.assertFalse(public_link("javascript:foo"))

