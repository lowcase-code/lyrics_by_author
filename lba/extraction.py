"""Extract candidate text from authorized HTML pages or structured metadata."""
import json
import re

from bs4 import BeautifulSoup

from .matching import assess, assess_pair, heading, norm
from .network import host, manual_only


SECTION = re.compile(
    r"(?im)^[ \t]*[\[(]?(?:куплет|припев|приспів|інтро|интро|бридж|verse|chorus|intro)\b")
MARK = re.compile(
    r'(?im)^[ \t]*\[?(?:текст(?: п[еі]сн[иі])?|lyrics|слова п[еі]сн[иі])'
    r'(?:[ \t]+[«"].*?[»"])?\]?[ \t]*[:：]?[ \t]*$')
END = re.compile(
    r"(?im)^[ \t]*(?:related songs|другие песни|комментарии|похожие песни|share this|"
    r"оставить комментарий|loading\.\.\.)[ \t]*:?[ \t]*$")
LIRIK_END = re.compile(
    r"(?im)^[ \t]*(?:[-–—][ \t]*)?(?:lirik lagu|kumpulan lirik|baca juga|putar video|"
    r"lihat juga|lirik lainnya)\b")
PREVIEW = re.compile(
    r"https?://|(?:sign in|subscribe).*lyrics|текст недоступен|читать далее|показать полностью|"
    r"full lyrics are|see full lyrics|lyrics are unavailable|read more|увійдіть|войдите, чтобы|"
    r"(?m:^\s*[\[(]?(?:preview|превью|фрагмент|уривок)(?: only)?[\])]?\s*[:.]?\s*$)", re.I)
SELECTORS = (
    '[data-lyrics-container="true"]', '[itemprop="lyrics"]', '[data-testid="lyrics"]',
    '#lyrics', '.lyrics', '.lyrics__content', '.song-lyrics', '.songtext', '.song-text',
    '#songtext', '.lyric-body', '.lyrics__body', '.lyrics-text', '.lyrics__text',
    '[class*="Lyrics__Container"]',
)


def clean(value):
    value = value.replace("\r\n", "\n").replace("\r", "\n").replace("\u200b", "").replace("\xa0", " ")
    value = re.sub(r"(?m)^(?:\[\d{1,3}:\d{2}(?:[.:]\d+)?\][ \t]*)+", "", value)
    lines = [re.sub(r"[ \t]+", " ", s).strip() for s in value.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def plausible(value):
    if not 160 <= len(value) <= 40_000 or value.rstrip().endswith(("...", "…")) or PREVIEW.search(value):
        return False
    lines = [s for s in value.splitlines() if not s.startswith("[")
             and len(re.findall(r"[^\W\d_]", s)) >= 5]
    return len(lines) >= 6 and len(set(lines)) >= 4


def block_text(node):
    # Album pages may be cached. Avoid mutating nodes shared between tracks.
    part = BeautifulSoup(str(node), "html.parser")
    for item in part.select("script,style,noscript,iframe,aside,button,nav,footer,form,h1,"
                            ".adsbygoogle,.advertisement,.related,.sharedaddy,[hidden]"):
        item.decompose()
    for br in part.find_all("br"):
        br.insert_before("\n")
        br.unwrap()
    for elem in part.find_all(["p", "div", "li", "h2", "h3"]):
        elem.insert_after("\n\n" if elem.name == "p" else "\n")
    return clean(part.get_text())


def _structured(page, track):
    for tag in page.select('script[type="application/ld+json"]'):
        try:
            records = json.loads(tag.string or "")
        except (ValueError, RecursionError):
            continue
        if isinstance(records, dict):
            records = records.get("@graph", [records])
        if not isinstance(records, list):
            continue
        for rec in records:
            if not isinstance(rec, dict) or not isinstance(rec.get("name"), str):
                continue
            if norm(rec["name"]) != norm(track.title):
                continue
            artist = rec.get("byArtist")
            if isinstance(artist, dict):
                artist = artist.get("name")
            if artist and (not isinstance(artist, str) or assess_pair(track, artist, rec["name"]) != "match"):
                continue
            value = rec.get("lyrics")
            if isinstance(value, dict):
                value = value.get("text")
            if isinstance(value, str):
                yield value


def _blocks(page, track, lirik):
    for selector in SELECTORS:
        nodes = page.select(selector)
        if nodes:
            yield "\n\n".join(block_text(n) for n in nodes)
    yield from _structured(page, track)
    containers = page.select(".entry-content,.post-content,.song-content,article,main")
    if lirik:
        first = page.find(string=lambda s: s and (MARK.search(s) or SECTION.search(s)))
        if first:
            for parent in first.parents:
                if (parent.name in ("div", "article", "main", "section", "body")
                        and (len(parent.find_all("br")) >= 6 or len(parent.find_all("p")) >= 4)):
                    containers.append(parent)
                    break
    for node in containers:
        value = block_text(node)
        start = MARK.search(value) or SECTION.search(value)
        if start and not PREVIEW.search(value[:start.start()]):
            yield END.split(value[start.start():], maxsplit=1)[0]


def extract(page, url, track, *, searched=False):
    domain = host(url)
    state = assess(track, heading(page))
    if manual_only(domain) or state in {"conflict", "ambiguous"} or (searched and state != "match"):
        return ""
    lirik = domain == "lirik.web.id"
    for raw in _blocks(page, track, lirik):
        value = clean(raw)
        if lirik:
            value = LIRIK_END.split(value, maxsplit=1)[0].strip()
            # Some templates wrap every single line in a paragraph.
            if "\n" not in value.replace("\n\n", ""):
                value = value.replace("\n\n", "\n")
        if plausible(value):
            return value
    return ""
