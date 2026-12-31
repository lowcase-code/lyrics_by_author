"""Tests for the paired source-order experiment."""
import contextlib
import io
import json
import unittest
from unittest.mock import patch

from tools import compare_order as experiment


class OrderTests(unittest.TestCase):
    def test_paired_cases_no_network_no_duplicate_calls(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError("DNS")), \
                patch("socket.create_connection", side_effect=AssertionError("Network")):
            report = experiment.compare()
        left, right = report["html_first"], report["api_first"]
        self.assertEqual([r["case"] for r in left["results"]], [r["case"] for r in right["results"]])
        for result, source in ((left, "html"), (right, "api")):
            for row in result["results"]:
                self.assertEqual(row["calls"][0], source)
                self.assertEqual(len(row["calls"]), len(set(row["calls"])))
            self.assertEqual(result["correct"] + result["errors"], len(experiment.CASES))
            self.assertEqual(result["needs_review"], 2)
            self.assertEqual(result["wrong_matches"], 1)
            self.assertEqual([r["case"] for r in result["results"] if not r["correct"]],
                             ["misleading_" + source])
            self.assertEqual(result["calls"], sum(result["calls_by_source"].values()))

    def test_costs_are_assumptions_and_do_not_affect_decisions(self):
        normal = experiment.compare()
        changed = experiment.compare(html_ms=1, api_ms=1000)
        for order in ("html_first", "api_first"):
            result = changed[order]
            self.assertEqual(result["modeled_ms"], result["calls_by_source"]["html"]
                             + 1000 * result["calls_by_source"]["api"])
            self.assertEqual(result["correct"], normal[order]["correct"])
            self.assertEqual(result["calls"], normal[order]["calls"])
        self.assertLess(normal["api_first"]["modeled_ms"], normal["html_first"]["modeled_ms"])
        self.assertGreater(changed["api_first"]["modeled_ms"], changed["html_first"]["modeled_ms"])

    def test_repeatable_cli_json_with_no_text(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            experiment.main(["--json"])
        self.assertEqual(json.loads(stdout.getvalue()), experiment.compare())
        self.assertNotIn("Synthetic test paragraph", stdout.getvalue())
