"""Offline paired experiment. Run python tools/compare_order.py [--json].

Each case is an independent cold start. Costs are fixed assumptions per call,
excluding caching, throttling, parsing, retries and all real network activity.
"""
import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lba.models import Track
from lba.network import Network, NetworkError
from lba.providers import API, Finder


URL = "https://fixture.test/item"
TRACK = Track("001", "Sample", (URL,), "Fixture")
EXPECTED = "\n".join(f"Synthetic test paragraph number {i}, expected sample." for i in range(10))
OTHER = EXPECTED.replace("expected", "different")


@dataclass(frozen=True)
class Case:
    name: str
    html: str
    api: str
    expected: str = "matched"


# The two misleading cases deliberately give a source correct metadata but
# an incorrect body. Checking only the final status would hide these errors.
CASES = (
    Case("both_exact", "exact", "exact"),
    Case("html_only", "exact", "empty"),
    Case("api_only", "empty", "exact"),
    Case("api_after_conflict", "conflict", "exact"),
    Case("api_after_preview", "preview", "exact"),
    Case("api_after_timeout", "timeout", "exact"),
    Case("html_after_block", "exact", "blocked"),
    Case("api_after_unknown", "unknown", "exact"),
    Case("html_after_ambiguity", "exact", "ambiguous"),
    Case("misleading_html", "misleading", "exact"),
    Case("misleading_api", "exact", "misleading"),
    Case("both_empty", "empty", "empty", "no_match"),
    Case("both_conflict", "conflict", "conflict", "no_match"),
    Case("unknown_artist", "unknown", "empty", "needs_review"),
    Case("ambiguous_record", "empty", "ambiguous", "needs_review"),
    Case("source_blocked", "blocked", "empty", "blocked"),
    Case("api_timeout", "empty", "timeout", "network_error"),
)


class Fixtures:
    offline = False

    def __init__(self, case):
        self.case = case
        self.allows = Network(1, ("fixture.test",)).allows
        self.calls = []

    def _body(self, provider, kind):
        self.calls.append(provider)
        if kind == "blocked":
            raise NetworkError("blocked")
        if kind == "timeout":
            raise TimeoutError()
        if kind == "preview":
            return EXPECTED[:50]
        return OTHER if kind == "misleading" else EXPECTED

    def page(self, url):
        if url != URL:
            raise AssertionError("Unexpected HTML request")
        kind = self.case.html
        text = self._body("html", kind)
        title = {"unknown": "", "conflict": "Other — Different"}.get(kind, "Fixture — Sample")
        page = "" if kind == "empty" else f'<title>{title}</title><div class="lyrics">{text}</div>'
        return BeautifulSoup(page, "html.parser")

    def get(self, url):
        if not url.startswith(API):
            raise AssertionError("Unexpected API request")
        kind = self.case.api
        text = self._body("api", kind)
        artist = {"ambiguous": "Fixture Plus", "conflict": "Other"}.get(kind, "Fixture")
        return json.dumps([] if kind == "empty" else [
            dict(id=1, artistName=artist, trackName="Sample", plainLyrics=text)])


class ApiFirst(Finder):
    """Move just the API attempt. Finder still owns validation and final decisions."""
    def _attempt(self, track, url, *, api=False, album=False):
        if not api and not self.attempts:
            query = urlencode({"track_name": track.title, "artist_name": track.artist})
            super()._attempt(track, API + query, api=True)
            if self.outcome == "matched":
                return
        # Finder records visited URLs and skips the API fallback if attempted already.
        super()._attempt(track, url, api=api, album=album)


def evaluate(finder_type, costs):
    results = []
    for case in CASES:
        transport = Fixtures(case)
        finder = finder_type(transport)
        body, _, _ = finder.find(TRACK)
        correct = finder.outcome == case.expected and body == (EXPECTED if case.expected == "matched" else "")
        results.append(dict(case=case.name, expected=case.expected, outcome=finder.outcome,
                            correct=correct, calls=transport.calls,
                            modeled_ms=sum(costs[p] for p in transport.calls)))
    correct = sum(r["correct"] for r in results)
    matched = [r for r in results if r["outcome"] == "matched"]
    total_ms = sum(r["modeled_ms"] for r in results)
    return dict(
        cases=len(results), correct=correct, errors=len(results) - correct,
        correct_matches=sum(r["correct"] for r in matched),
        wrong_matches=sum(not r["correct"] for r in matched),
        needs_review=sum(r["outcome"] == "needs_review" for r in results),
        calls=sum(len(r["calls"]) for r in results),
        calls_by_source={p: sum(r["calls"].count(p) for r in results) for p in costs},
        modeled_ms=total_ms, modeled_ms_per_case=round(total_ms / len(results), 2),
        results=results,
    )


def compare(html_ms=400, api_ms=200):
    costs = {"html": html_ms, "api": api_ms}
    return dict(synthetic=True, assumed_ms_per_call=costs,
                html_first=evaluate(Finder, costs), api_first=evaluate(ApiFirst, costs))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--html-ms", type=int, default=400)
    parser.add_argument("--api-ms", type=int, default=200)
    args = parser.parse_args(argv)
    if min(args.html_ms, args.api_ms) < 0:
        parser.error("Call costs cannot be negative")
    report = compare(args.html_ms, args.api_ms)
    if args.json:
        print(json.dumps(report, indent=2))
        return
    print(f"Synthetic cases only. Assumed ms/call | HTML {args.html_ms} | API {args.api_ms}")
    print("Order       Cases  Correct  Errors  Good hits  Bad hits  Review  Calls  Model ms/case")
    for name in ("html_first", "api_first"):
        result = report[name]
        print((f"{name:<11}" + "{cases:6} {correct:8} {errors:7} {correct_matches:10} "
               "{wrong_matches:9} {needs_review:7} {calls:6} {modeled_ms_per_case:14.2f}").format(**result))
        print("  Failed cases |", ", ".join(r["case"] for r in result["results"] if not r["correct"]) or "none")
    print("Cold starts, fixed cost even for failures. No real latency or coverage measured.")


if __name__ == "__main__":
    main()
