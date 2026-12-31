"""Restricted, sequential HTTP client. No proxy, cookies or automatic redirects."""
import http.client
import ipaddress
import math
import re
import socket
import ssl
import time
from collections import Counter
from email.utils import parsedate_to_datetime
from functools import lru_cache
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlsplit

from bs4 import BeautifulSoup


MAX_BYTES = 6_000_000
TEXT = {"text/html", "application/xhtml+xml", "text/plain", "application/json"}
MANUAL_ONLY = ("youtube.com", "youtu.be", "youtube-nocookie.com", "duckduckgo.com", "duck.com", "ddg.gg")
HEADERS = {
    "User-Agent": "LyricsByAuthor (https://github.com/lowcase-code/lyrics_by_author)",
    "Accept": "application/json,text/html,application/xhtml+xml,text/plain",
    "Connection": "close",
}


class NetworkError(RuntimeError):
    def __init__(self, kind, retry_after=None):
        super().__init__(kind)
        self.kind = kind
        self.retry_after = retry_after


def classify(exc):
    if isinstance(exc, NetworkError):
        return exc.kind
    if isinstance(exc, HTTPError):
        return {401: "blocked", 403: "blocked", 429: "rate_limited", 451: "blocked", 503: "deferred"}.get(
            exc.code, "provider_error")
    if isinstance(exc, URLError):
        return classify(exc.reason) if isinstance(exc.reason, Exception) else "network_error"
    if isinstance(exc, socket.gaierror):
        return "dns"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, (OSError, http.client.HTTPException)):
        return "network_error"
    return "provider_error"


def _domain(name):
    name = name.encode("idna").decode("ascii").lower().removesuffix(".")
    if not name or len(name) > 253 or any(
        not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in name.split(".")
    ):
        raise ValueError("Invalid host name")
    return name


def host(url):
    """Short display label only. Authorization always uses the exact host."""
    try:
        return _domain(urlsplit(url).hostname or "").removeprefix("www.")
    except ValueError:
        return ""


def manual_only(domain):
    return any(domain == d or domain.endswith("." + d) for d in MANUAL_ONLY)


def _retry_after(value):
    try:
        if len(value) <= 12 and value.isascii() and value.isdigit():
            return max(1, int(value))
        return max(1, math.ceil(parsedate_to_datetime(value).timestamp() - time.time()))
    except (TypeError, ValueError, OverflowError, OSError):
        return 60


def _resolve(domain, port):
    records = socket.getaddrinfo(domain, port, type=socket.SOCK_STREAM)
    if not records:
        raise socket.gaierror()
    ips = [ipaddress.ip_address(r[4][0]) for r in records]
    if any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
        raise NetworkError("blocked")
    return list(dict.fromkeys(map(str, ips)))


def _request(domain, parts, ips, timeout):
    """Connect to a validated address, keeping the original Host and TLS name."""
    tls = parts.scheme == "https"
    port = 443 if tls else 80
    target = quote(parts.path or "/", safe="/:@!$&'()*+,;=-._~%")
    if parts.query:
        target += "?" + quote(parts.query, safe="/:?@!$&'()*+,;=-._~%")
    conn = http.client.HTTPConnection(domain, port, timeout=timeout)
    try:
        targets = ips[:4]
        for index, ip in enumerate(targets):
            try:
                conn.sock = socket.create_connection((ip, port), timeout=timeout)
                break
            except OSError:
                if index == len(targets) - 1:
                    raise
        if tls:
            conn.sock = ssl.create_default_context().wrap_socket(conn.sock, server_hostname=domain)
        conn.request("GET", target, headers={**HEADERS, "Host": domain})
        with conn.getresponse() as response:
            hdr = response.headers
            if response.status != 200:
                return response.status, hdr, ""
            if hdr.get_content_type() not in TEXT or hdr.get("Content-Encoding", "identity") != "identity":
                raise NetworkError("provider_error")
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES or response.length:
                raise NetworkError("provider_error")
            try:
                body = raw.decode(hdr.get_content_charset() or "utf-8").removeprefix("\ufeff")
            except (UnicodeError, LookupError):
                raise NetworkError("provider_error") from None
            return response.status, hdr, body
    finally:
        conn.close()


class Network:
    def __init__(self, timeout, allowed_hosts=()):
        self.timeout = max(1, timeout)
        self.allowed_hosts = {"lrclib.net", *(_domain(h) for h in allowed_hosts)}
        self.offline = False
        self._dns_hosts = set()
        self._failures = Counter()
        self._server_errors = Counter()
        self._blocked = set()
        self._resume = {}
        self._next = {}
        self.page = lru_cache(maxsize=12)(self._page)

    def allows(self, url):
        """Check the URL policy without performing DNS resolution."""
        try:
            if re.search(r"[\x00-\x20\x7f\\]", url):
                return False
            parts = urlsplit(url)
            domain = _domain(parts.hostname or "")
            return (parts.scheme in ("http", "https") and parts.username is None
                    and parts.port in (None, 443 if parts.scheme == "https" else 80)
                    and domain in self.allowed_hosts and not manual_only(domain)
                    and (domain != "lrclib.net" or parts.scheme == "https"))
        except ValueError:
            return False

    def _fetch(self, domain, parts):
        if self.offline or self._failures[domain] >= 2:
            raise NetworkError("deferred")
        if domain in self._blocked:
            raise NetworkError("blocked")
        pause = self._resume.get(domain, 0) - time.monotonic()
        if pause > 0:
            raise NetworkError("deferred", math.ceil(pause))
        wait = self._next.get(domain, 0) - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._next[domain] = time.monotonic() + 1.2
        try:
            ips = _resolve(domain, 443 if parts.scheme == "https" else 80)
            result = _request(domain, parts, ips, self.timeout)
        except (OSError, http.client.HTTPException) as exc:
            kind = classify(exc)
            if kind == "dns":
                self._dns_hosts.add(domain)
                self.offline = len(self._dns_hosts) >= 3
            else:
                self._dns_hosts.clear()
            self._failures[domain] += 1
            raise NetworkError(kind) from None
        except NetworkError as exc:
            self._dns_hosts.clear()
            if exc.kind == "blocked":
                self._blocked.add(domain)
            raise
        self._dns_hosts.clear()
        self._failures[domain] = 0
        return result

    def get(self, url):
        for _ in range(6):
            if not self.allows(url):
                raise NetworkError("manual")
            parts = urlsplit(url)
            domain = _domain(parts.hostname)
            status, headers, body = self._fetch(domain, parts)
            if 500 <= status < 600:
                self._server_errors[domain] += 1
            else:
                self._server_errors[domain] = 0
            if status in (301, 302, 303, 307, 308) and headers.get("Location"):
                url = urljoin(url, headers["Location"])
                if parts.scheme == "https" and urlsplit(url).scheme != "https":
                    raise NetworkError("manual")
                continue
            if status in (429, 503) or self._server_errors[domain] >= 2:
                delay = _retry_after(headers.get("Retry-After", ""))
                self._resume[domain] = time.monotonic() + delay
                raise NetworkError("rate_limited" if status == 429 else "deferred", delay)
            if status in (401, 403, 451) or re.search(
                r"""(?i)(?:id=["']?challenge-form|class=["']?(?:anomaly-modal|g-recaptcha|h-captcha|cf-turnstile)|"""
                r"""cf-chl-|<title>\s*(?:just a moment\.\.\.|access denied|captcha|verify you are human))""",
                body[:200_000],
            ):
                self._blocked.add(domain)
                raise NetworkError("blocked")
            if status != 200:
                raise NetworkError("provider_error")
            return body
        raise NetworkError("provider_error")

    def _page(self, url):
        return BeautifulSoup(self.get(url), "html.parser")
