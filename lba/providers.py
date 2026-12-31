"""Opt-in HTML sources and the default LRCLIB API. All I/O goes through Network."""
from __future__ import annotations

import json
import math
from time import monotonic
from urllib.parse import urlencode, urljoin, urlsplit

from .extraction import clean, extract_candidate, plausible
from .matching import assess, assess_pair, heading, matches, norm
from .models import Attempt, Candidate, Track, public_link
from .network import NetworkError, classify

API = "https://lrclib.net/api/search?"
FAILURES = ("network_error", "rate_limited", "blocked", "provider_error", "deferred")


def album_links(page, base, track):
    """An album is a directory of tracks, never a source of one shared text."""
    for link in page.select("a[href]"):
        label = link.get_text(" ", strip=True) or link.get("title", "")
        url = urljoin(base, link["href"])
        if (url != base and urlsplit(url).hostname == urlsplit(base).hostname
                and matches(track.title, label)):
            yield url


def _record_candidate(record):
    if not isinstance(record, dict):
        raise ValueError("invalid record")
    artist, title = record.get("artistName"), record.get("trackName")
    key = record.get("id")
    if not all(isinstance(s, str) and s.strip() for s in (artist, title)):
        raise ValueError("invalid metadata")
    if not str(key).isascii() or not str(key).isdigit():
        raise ValueError("invalid metadata")
    if type(record.get("instrumental", False)) is not bool:
        raise ValueError("invalid instrumental flag")
    if record.get("instrumental"):
        return None
    if "plainLyrics" not in record and "syncedLyrics" not in record:
        raise ValueError("missing content fields")
    plain, synced = record.get("plainLyrics"), record.get("syncedLyrics")
    album, duration = record.get("albumName") or "", record.get("duration")
    if not isinstance(album, str) or any(v is not None and not isinstance(v, str) for v in (plain, synced)):
        raise ValueError("invalid content")
    if duration is not None:
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0:
            raise ValueError("invalid duration")
        duration = round(duration)
    text = clean(plain or "") or clean(synced or "")
    if not plausible(text):
        return None
    return Candidate(artist, title, f"https://lrclib.net/api/get/{key}", "LRCLIB", text, album, duration)


def _rank(track, records):
    if not isinstance(records, list):
        return "provider_error", "invalid_response", None
    exact, review = [], []
    malformed = False
    for record in records:
        try:
            candidate = _record_candidate(record)
        except (ValueError, OverflowError):
            malformed = True
            continue
        if not candidate:
            continue
        state = assess_pair(track, candidate.artist, candidate.title)
        if state == "conflict":
            continue
        if state != "match":
            review.append(("ambiguous_identity", candidate))
        elif track.album_name and norm(track.album_name) != norm(candidate.album):
            review.append(("album_mismatch", candidate))
        elif track.duration is not None and (candidate.duration is None or
                                             abs(candidate.duration - track.duration) > 2):
            review.append(("duration_mismatch", candidate))
        else:
            exact.append(candidate)
    if exact:
        if any(item.text != exact[0].text for item in exact[1:]):
            return "needs_review", "multiple_candidates", exact[0]
        return "matched", "verified_metadata", exact[0]
    if review:
        return "needs_review", *review[0]
    if malformed:
        return "provider_error", "invalid_record", None
    return "no_match", "no_eligible_record", None


def _page_candidate(page, url, track):
    label = heading(page)
    state = assess(track, label)
    if state == "conflict":
        return "no_match", "metadata_conflict", None
    if state == "ambiguous":
        return "needs_review", "ambiguous_identity", Candidate("", label[:240], public_link(url), "Markdown")
    text, issue = extract_candidate(page, url, track)
    if issue:
        return "needs_review", issue, Candidate("", label[:240], public_link(url), "Markdown")
    if not text:
        return "no_match", "no_valid_text", None
    if state == "unknown":
        return "needs_review", "unverified_identity", Candidate("", label[:240], public_link(url), "Markdown", text)
    return "matched", "verified_heading", Candidate(track.artist, track.title, public_link(url), "Markdown", text)


def _album_row(page, url, track):
    for row in page.select("tr,li,[itemprop=track],[data-track-name]"):
        if row.select_one("[itemprop=track],[data-track-name]"):
            continue  # A surrounding list can contain several unrelated track credits.
        titles = [row.get("data-track-name")] if row.get("data-track-name") else []
        if not titles:
            nodes = row.select(".track-title,[itemprop=name]") or row.select("a")
            titles = [n.get_text(" ", strip=True) for n in nodes]
        if not any(matches(track.title, name) for name in titles):
            continue
        text, issue = extract_candidate(row, url, track)
        if issue:
            return "needs_review", issue, Candidate("", track.title, public_link(url), "Markdown")
        if not text:
            continue
        credit = row.select_one("[itemprop=byArtist],.track-artist")
        if not credit:
            # A credit on another track cannot prove this row's identity.
            credit = next((c for c in page.select("[itemprop=byArtist]")
                           if not c.find_parent(["li", "tr"]) and
                           not c.find_parent(attrs={"itemprop": "track"}) and
                           not c.find_parent(attrs={"data-track-name": True})), None)
        artist = credit.get_text(" ", strip=True) if credit else ""
        candidate = Candidate(artist, track.title, public_link(url), "Markdown", text)
        status = assess_pair(track, artist, track.title)
        if status == "match":
            return "matched", "verified_album_row", candidate
        if status != "conflict":
            return "needs_review", "unverified_album_artist", candidate
    return "no_match", "no_verified_album_row", None


class Finder:
    """One decision per track. Retain failures even when another source succeeds."""

    def __init__(self, net):
        self.net = net
        self._reset()

    def _reset(self):
        self.notes: list[str] = []
        self.attempts: list[Attempt] = []
        self.candidate: Candidate | None = None
        self.outcome = "no_match"
        self.reason = "no_eligible_record"
        self._visited = set()

    def _record(self, provider, start, state, detail, candidate=None, retry_after=None):
        elapsed = round((monotonic() - start) * 1000)
        self.attempts.append(Attempt(provider, state, detail, elapsed, retry_after))
        if state != "matched":
            self.notes.append(f"{provider}: {detail}")
        if state == "matched" or (state == "needs_review" and not self.candidate):
            self.outcome, self.reason, self.candidate = state, detail, candidate

    def _attempt(self, track, url, *, api=False, album=False):
        if (api, url) in self._visited or self.net.offline:
            return
        self._visited.add((api, url))
        start = monotonic()
        provider = "LRCLIB" if api else urlsplit(public_link(url)).hostname or "Markdown"
        links = []
        try:
            if not self.net.allows(url):
                self._record(provider, start, "manual", "manual_only")
                return
            if api:
                result = _rank(track, json.loads(self.net.get(url)))
            else:
                page = self.net.page(url)
                if album:
                    result = _album_row(page, url, track)
                    links = list(dict.fromkeys(album_links(page, url, track)))[:2]
                else:
                    result = _page_candidate(page, url, track)
        except (NetworkError, OSError, ValueError, RecursionError) as exc:
            kind = classify(exc)
            state = "network_error" if kind in ("dns", "timeout") else kind
            self._record(provider, start, state, kind, retry_after=getattr(exc, "retry_after", None))
            return
        self._record(provider, start, *result)
        for link in links:
            if self.outcome == "matched" or self.net.offline:
                break
            self._attempt(track, link)

    def find(self, track: Track):
        self._reset()
        if self.net.offline:
            self.outcome, self.reason = "deferred", "offline"
            return "", "", ""
        for url in track.urls:
            self._attempt(track, url, album=track.album)
            if self.outcome == "matched" or self.net.offline:
                break
        if self.outcome != "matched" and not self.net.offline:
            query = urlencode({"track_name": track.title, "artist_name": track.artist})
            self._attempt(track, API + query, api=True)
        if self.outcome == "matched":
            return self.candidate.text, self.candidate.url, self.candidate.source
        if not self.candidate:
            for state in FAILURES:
                failure = next((a for a in self.attempts if a.outcome == state), None)
                if failure:
                    self.outcome, self.reason = state, failure.detail
                    break
        return "", "", ""
