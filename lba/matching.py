"""Deterministic identity checks shared by structured providers and HTML pages."""
from __future__ import annotations

import re
import unicodedata

# Split on displayed credits, never on whitespace within a name ("Brand New").
_SEPARATOR = re.compile(r"\s+[-–—|:]\s+|\s*[–—|]\s*")
_CREDIT = re.compile(r"\s+(?:feat(?:uring)?\.?|ft\.?|при уч(?:астии)?\.?|&|×)\s+", re.I)
_FEATURE = re.compile(r"\s+[\[(]?(?:feat(?:uring)?\.?|ft\.?)\s+(.+?)[\])]?$", re.I)
_VERSION = re.compile(
    r"\b(?:live|remix|mix|instrumental|acoustic|remaster(?:ed)?|cover|edit|version|"
    r"demo|karaoke|rework|sped up|slowed|unplugged|alternate|radio|extended|"
    r"лайв|ремикс|ремікс|версия|версія|кавер|акустика|акустическая|акустична|демо)\b"
)
_PREFIX = re.compile(r"^(?:текст песни|текст пісні|lyrics(?: of)?|lirik lagu)\s*[:–—-]?\s+", re.I)
_SUFFIX = re.compile(r"\s+(?:[\[(]?(?:lyrics|текст песни|текст пісні|слова пісні)[\])]?)$", re.I)


def norm(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    return " ".join(re.findall(r"[^\W_]+", value))


def _contains(needle, value):
    return bool(needle and f" {needle} " in f" {value} ")


def _aliases(track):
    names = [track.artist, *track.aliases]
    if track.artist.casefold() == "rebus":
        names.append("Ребус")
    return {norm(name) for name in names} - {""}


def _artist_status(track, label):
    actual = norm(label)
    aliases = _aliases(track)
    if not actual or not aliases:
        return "unknown"
    if actual in aliases or any(norm(credit) in aliases for credit in _CREDIT.split(label)):
        return "match"
    if any(_contains(name, actual) or _contains(actual, name) for name in aliases):
        return "ambiguous"
    return "conflict"


def artist_matches(track, label):
    """Accept a complete name, an explicit collaboration or an artist credit in a heading."""
    return any(_artist_status(track, part) == "match" for part in [label, *_SEPARATOR.split(label)])


def _title_status(title, label):
    requested, actual = norm(title), norm(label)
    if not requested or not actual:
        return "unknown"
    if requested == actual:
        return "match"
    # An extra featured credit is acceptable, but cannot hide a different edition.
    feature = _FEATURE.search(label)
    if feature and norm(label[:feature.start()]) == requested and not _VERSION.search(norm(feature[1])):
        return "match"
    if _contains(requested, actual) or _contains(actual, requested):
        return "ambiguous"
    return "conflict"


def matches(title, label):
    return _title_status(title, label) == "match"


def assess_pair(track, artist, title):
    """Structured metadata must match both fields independently."""
    states = {_artist_status(track, artist), _title_status(track.title, title)}
    for state in ("conflict", "unknown", "ambiguous"):
        if state in states:
            return state
    return "match"


def heading(page):
    """Keep separate headings separate so a page cannot combine two unrelated credits."""
    return "\n".join(dict.fromkeys(node.get_text(" ", strip=True)
                                  for node in page.select("title,h1")[:3]))


def _line_status(track, line):
    line = line.strip()
    if len(line) > 1024:
        return "ambiguous"
    clean = _SUFFIX.sub("", _PREFIX.sub("", line))
    parts = _SEPARATOR.split(clean)
    if len(parts) >= 2:
        # Preserve an artist or title containing a dash. Try both common credit orders.
        states = set()
        for separator in list(_SEPARATOR.finditer(clean))[:6]:
            left, right = clean[:separator.start()], clean[separator.end():]
            states.update((assess_pair(track, left, right), assess_pair(track, right, left)))
        if "match" in states:
            return "match"
        if "ambiguous" in states:
            return "ambiguous"
        return "conflict"

    label = norm(clean)
    title = norm(track.title)
    if not label or not title or label == title or label in _aliases(track):
        return "unknown"
    for alias in _aliases(track):
        if label in (f"{alias} {title}", f"{title} {alias}"):
            return "match"
        if _contains(title, label) and _contains(alias, label):
            return "ambiguous"
    # A separate h1 may contradict an apparently exact <title> by edition alone.
    if _contains(title, label) and _VERSION.search(label):
        return "ambiguous"
    return "unknown"


def assess(track, heading: str) -> str:
    """Evaluate title and h1 separately. Never guess when explicit metadata disagree."""
    states = {_line_status(track, line) for line in heading.splitlines() if line.strip()}
    if "ambiguous" in states or {"match", "conflict"} <= states:
        return "ambiguous"
    if "conflict" in states:
        return "conflict"
    return "match" if "match" in states else "unknown"
