"""Versioned records shared by the parser, search, review and export layers."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

SCHEMA_VERSION = 1
OUTCOMES = frozenset({
    "matched", "no_match", "needs_review", "blocked", "rate_limited",
    "network_error", "provider_error", "deferred", "rejected",
})
RETRYABLE = frozenset({"network_error", "rate_limited", "deferred"})


def public_link(value: str) -> str:
    """Report the origin and path only. Never persist credentials or query tokens."""
    try:
        parts = urlsplit(value)
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.port not in {80, 443, None}
                or re.search(r"[\s\\\x00-\x1f]", value)):
            return ""
        return parts._replace(query="", fragment="").geturl()
    except ValueError:
        return ""


@dataclass(frozen=True)
class Track:
    code: str
    title: str
    urls: tuple[str, ...]
    artist: str
    album: bool = False
    aliases: tuple[str, ...] = ()
    album_name: str = ""
    duration: int | None = None

    def artist_matches(self, label):
        from .matching import artist_matches
        return artist_matches(self, label)

    @property
    def filename(self):
        safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", self.title)
        return f"{self.code} - {safe[:120].strip(' .')}.txt"


@dataclass(frozen=True)
class Attempt:
    provider: str
    outcome: str
    detail: str = ""
    elapsed_ms: int = 0
    retry_after: int | None = None


@dataclass(frozen=True)
class Candidate:
    artist: str
    title: str
    url: str
    source: str
    text: str = ""
    album: str = ""
    duration: int | None = None

    def metadata(self):
        result = asdict(self)
        result.pop("text")
        result["url"] = public_link(self.url)
        return result


@dataclass(frozen=True)
class Decision:
    outcome: str
    reason: str = ""
    source: str = ""
    url: str = ""
    attempts: tuple[Attempt, ...] = ()
    candidate: Candidate | None = None

    def __post_init__(self):
        if self.outcome not in OUTCOMES:
            raise ValueError(f"Invalid outcome: {self.outcome}")

    def report(self):
        return dict(outcome=self.outcome, reason=self.reason, source=self.source,
                    url=public_link(self.url), attempts=[asdict(a) for a in self.attempts],
                    candidate=self.candidate.metadata() if self.candidate else None)

