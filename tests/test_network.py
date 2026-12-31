"""Synthetic responses only. No DNS, sockets, files or rate-limit sleeps."""
import json
import socket
import unittest
from email.message import Message
from email.utils import formatdate
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from bs4 import BeautifulSoup

from lba.extraction import clean, extract, plausible
from lba.models import Track
from lba.network import Network, NetworkError, classify

URL = "https://lrclib.net/api/search?track_name=Test"
SOURCE = "https://fixture.test/song"
SAMPLE = "\n".join(f"Synthetic prose for checking the parser, number {i}." for i in range(15))
TRACK = Track("001", "Test", (), "Brand")


def address(ip):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.resolve = self.enter_patch("socket.getaddrinfo", return_value=address("1.1.1.1"))
        self.connect = self.enter_patch("socket.create_connection", side_effect=AssertionError("Unexpected connection"))
        self.enter_patch("time.sleep")
        self.net = Network(4, ["fixture.test", "other.test", "youtube.com", "html.duckduckgo.com"])

    def enter_patch(self, target, **kwargs):
        active = patch("lba.network." + target, **kwargs)
        self.addCleanup(active.stop)
        return active.start()

    def check_failure(self, expected, url=URL):
        with self.assertRaises(NetworkError) as failure:
            self.net.get(url)
        self.assertEqual(expected, classify(failure.exception))
        return failure.exception.retry_after

    def test_allowlist_by_exact_host_and_policy_before_dns(self):
        self.assertTrue(Network(1).allows(URL))
        self.assertFalse(Network(1).allows(SOURCE))
        self.assertTrue(self.net.allows(SOURCE))
        for url in ("https://www.fixture.test", "https://fixture.test.other", "http://lrclib.net",
                    "https://fixture.test:8443", "ftp://fixture.test", "https://user@fixture.test",
                    "https://youtube.com.", "https://html.duckduckgo.com", "file:///dev/null"):
            with self.subTest(url=url):
                self.check_failure("manual", url)
        self.resolve.assert_not_called()

    def test_mixed_private_and_public_records_rejected(self):
        self.resolve.return_value += address("127.0.0.1")
        self.check_failure("blocked")
        self.connect.assert_not_called()

    def test_dns_stops_after_three_distinct_hosts(self):
        self.resolve.side_effect = socket.gaierror("synthetic")
        for url in (URL, URL, SOURCE, "https://other.test"):
            self.assertFalse(self.net.offline)
            self.check_failure("dns", url)
            if self.resolve.call_count == 2:
                self.check_failure("deferred")
        self.assertTrue(self.net.offline)
        self.check_failure("deferred", SOURCE)
        self.assertEqual(4, self.resolve.call_count)

    def test_success_resets_dns_counter_and_pages_are_cached(self):
        self.resolve.side_effect = [socket.gaierror(), address("1.1.1.1"), socket.gaierror(), socket.gaierror()]
        request = self.enter_patch("_request", return_value=(200, {}, "<h1>Offline</h1>"))
        self.check_failure("dns")
        self.assertEqual(self.net.page(SOURCE).h1.text, "Offline")
        self.net.page(SOURCE)
        request.assert_called_once()
        self.check_failure("dns")
        self.check_failure("dns", "https://other.test")
        self.assertFalse(self.net.offline)

    def test_redirect_checks_policy_dns_and_downgrade(self):
        request = self.enter_patch("_request")
        for target in ("https://youtube.com/x", "//external.test/foo", "http://fixture.test"):
            request.return_value = (302, {"Location": target}, "")
            self.check_failure("manual", SOURCE)
        request.return_value = (307, {"Location": URL}, "")
        self.resolve.side_effect = [address("1.1.1.1"), address("::1")]
        self.check_failure("blocked", SOURCE)
        self.assertEqual(4, request.call_count)

    def test_forbidden_and_challenge_stop_only_that_host(self):
        request = self.enter_patch("_request", side_effect=[
            (403, {}, ""), (200, {}, '<form id="challenge-form"></form>'), (200, {}, "[]")])
        for url in (SOURCE, SOURCE, "https://other.test", "https://other.test"):
            self.check_failure("blocked", url)
        self.assertEqual(self.net.get(URL), "[]")
        self.assertEqual(request.call_count, 3)

    def test_retry_after_seconds_date_and_expiry(self):
        self.enter_patch("time.time", return_value=1700000000)
        clock = self.enter_patch("time.monotonic", return_value=10)
        request = self.enter_patch("_request", side_effect=[
            (429, {"Retry-After": "90"}, ""), (200, {}, "[]"),
            (503, {"Retry-After": formatdate(1700000030, usegmt=True)}, ""), (200, {}, "[]")])
        self.assertEqual(90, self.check_failure("rate_limited"))
        self.assertEqual(90, self.check_failure("deferred"))
        self.assertEqual("[]", self.net.get(SOURCE))
        clock.return_value = 100
        self.assertEqual(30, self.check_failure("deferred"))
        clock.return_value = 131
        self.assertEqual("[]", self.net.get(URL))
        self.assertEqual(request.call_count, 4)

    def test_pinned_ip_tls_identity_and_body_size(self):
        self.connect.side_effect = None
        context = self.enter_patch("ssl.create_default_context").return_value
        conn = self.enter_patch("http.client.HTTPConnection").return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status, response.headers, response.length = 200, Message(), 0
        response.headers["Content-Type"] = "application/json"
        response.read.return_value = b"[]"
        self.assertEqual(self.net.get(URL), "[]")
        self.connect.assert_called_once_with(("1.1.1.1", 443), timeout=4)
        context.wrap_socket.assert_called_once_with(self.connect.return_value, server_hostname="lrclib.net")
        with patch("lba.network.MAX_BYTES", 1):
            self.check_failure("provider_error")
        response.read.assert_called_with(2)
        response.headers.replace_header("Content-Type", "image/png")
        self.check_failure("provider_error")

    def test_server_errors_have_per_host_cooldown(self):
        clock = self.enter_patch("time.monotonic", return_value=10)
        request = self.enter_patch("_request", side_effect=[
            (503, {}, ""), (500, {}, ""), (502, {}, ""), (200, {}, "[]")])
        self.assertEqual(self.check_failure("deferred"), 60)
        self.assertEqual(self.check_failure("deferred"), 60)
        self.check_failure("provider_error", SOURCE)
        self.assertEqual(self.check_failure("deferred", SOURCE), 60)
        self.assertEqual(self.check_failure("deferred", SOURCE), 60)
        clock.return_value = 71
        self.assertEqual(self.net.get(URL), "[]")
        self.assertEqual(request.call_count, 4)

    def test_classification_and_timeout_budget(self):
        self.assertEqual(classify(URLError(socket.gaierror())), "dns")
        self.assertEqual(classify(HTTPError(URL, 429, "", {}, None)), "rate_limited")
        self.assertEqual(classify(URLError(TimeoutError())), "timeout")
        self.assertEqual(classify(ConnectionError()), "network_error")
        self.assertEqual(classify(ValueError()), "provider_error")
        self.enter_patch("_request", side_effect=TimeoutError())
        self.check_failure("timeout")
        self.check_failure("timeout")
        self.check_failure("deferred")
        self.assertFalse(self.net.offline)


class ExtractionTests(unittest.TestCase):
    def test_lirik_boundary_is_scoped_and_preserves_hyphens(self):
        expected = SAMPLE + "\n- ordinary hyphenated line"
        raw = expected + "\n- lirik lagu example artist\nother navigation"
        for tag in ("article", "div class='lyrics'"):
            wrapper = f"<{tag}>" + "".join(f"<p>{s}</p>" for s in ("[Verse]", *raw.splitlines()))
            page = BeautifulSoup("<title>Brand — Test</title>" + wrapper, "html.parser")
            self.assertEqual(extract(page, "https://lirik.web.id/x", TRACK), "[Verse]\n" + expected)
            self.assertIn("- lirik lagu", extract(page, SOURCE, TRACK))

    def test_preview_and_timestamps(self):
        self.assertTrue(plausible(SAMPLE))
        for text in (SAMPLE + "…", SAMPLE + "\nRead more", "[Preview]\n" + SAMPLE, SAMPLE[:100]):
            self.assertFalse(plausible(text))
        self.assertEqual(clean("[00:02.3][00:03.23]One\r\n[1:04]Two"), "One\nTwo")

    def test_preview_badge_outside_text_container(self):
        body = f'<div class="lyrics">{SAMPLE}</div>'
        badge = '<div class="preview">Preview</div>'
        for fixture in (badge + body, body + badge, badge + f'<div id="lyrics">{body}</div>'):
            page = BeautifulSoup("<article>[Verse]" + fixture + "</article>", "html.parser")
            self.assertFalse(extract(page, SOURCE, TRACK))

    def test_explicit_sibling_parts_and_independent_songs(self):
        lines = SAMPLE.splitlines()
        part1, part2 = "\n".join(lines[:3]), "\n".join(lines[3:])
        first = f'<div data-lyrics-container="true">{part1}</div>'
        second = f'<div data-lyrics-container="true">{part2}</div>'
        page = BeautifulSoup(f'<div class="lyrics">{first}{second}</div>', "html.parser")
        self.assertEqual(extract(page, SOURCE, TRACK), part1 + "\n\n" + part2)
        for markup in (
            first + "<h2>Another track</h2>" + second,
            "<article>" + first + "</article><article>" + second + "</article>",
            first.replace("<div ", '<div data-track-id="1" ') + second.replace("<div ", '<div data-track-id="2" '),
        ):
            self.assertFalse(extract(BeautifulSoup(markup, "html.parser"), SOURCE, TRACK))

    def test_heading_and_manual_sources(self):
        body = f'<div class="lyrics">{SAMPLE}</div>'
        for heading in ("Other — Song", "Brand — Test Live", "Brand New — Test"):
            page = BeautifulSoup(f"<title>{heading}</title>" + body, "html.parser")
            self.assertFalse(extract(page, SOURCE, TRACK))
        page = BeautifulSoup(body, "html.parser")
        self.assertEqual(extract(page, SOURCE, TRACK), SAMPLE)
        self.assertFalse(extract(page, SOURCE, TRACK, searched=True))
        self.assertFalse(extract(page, "https://m.youtube.com/x", TRACK))

    def test_structured_artist_conflict(self):
        for artist, expected in (("Other", ""), ("Brand", SAMPLE)):
            data = {"byArtist": {"name": artist}, "name": "Test", "lyrics": {"text": SAMPLE}}
            page = BeautifulSoup(f'<script type="application/ld+json">{json.dumps(data)}</script>', "html.parser")
            self.assertEqual(extract(page, SOURCE, TRACK), expected)
