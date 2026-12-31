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
    r"(?m:^[ \t]*[\[(]?(?:preview|превью|фрагмент|уривок)(?: only)?[\])]?[ \t]*[:.]?[ \t]*$)", re.I)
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


def _separate_parts(nodes):
    """Only adjacent, explicitly marked fragments may form a single body."""
    if len(nodes) < 2:
        return False
    if not all(node.get("data-lyrics-container") == "true" for node in nodes):
        return True
    if any(len({node.get(key) for node in nodes}) > 1 for key in ("data-song-id", "data-track-id")):
        return True
    return any(a.find_next_sibling() is not b for a, b in zip(nodes, nodes[1:]))


def _preview_badge(node):
    for sibling in (node.find_previous_sibling(), node.find_next_sibling()):
        if sibling and PREVIEW.fullmatch(sibling.get_text(" ", strip=True)):
            return True
    return False


def _blocks(page, track, lirik, nodes):
    if nodes:
        yield "\n\n".join(block_text(n) for n in nodes)
    yield from _structured(page, track)
    if nodes:
        return  # Never bypass a rejected preview by parsing its surrounding article.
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


def extract_candidate(page, url, track, *, searched=False):
    """Return candidate text and an optional reason for manual inspection."""
    domain = host(url)
    state = assess(track, heading(page))
    if manual_only(domain) or state in {"conflict", "ambiguous"} or (searched and state != "match"):
        return "", ""
    # A wrapper and a nested text node can both match the provider selectors.
    # Keep only the leaves so a wrapper cannot duplicate or merge different songs.
    selected = page.select(",".join(SELECTORS))
    parents = {id(ancestor) for node in selected for ancestor in node.parents}
    nodes = [node for node in selected if id(node) not in parents]
    if _separate_parts(nodes):
        return "", "multiple_text_blocks"
    if any(_preview_badge(node) for node in selected):
        return "", ""
    lirik = domain == "lirik.web.id"
    for raw in _blocks(page, track, lirik, nodes):
        value = clean(raw)
        if lirik:
            value = LIRIK_END.split(value, maxsplit=1)[0].strip()
            # Some templates wrap every single line in a paragraph.
            if "\n" not in value.replace("\n\n", ""):
                value = value.replace("\n\n", "\n")
        if plausible(value):
            return value, ""
    return "", ""


def extract(page, url, track, *, searched=False):
    return extract_candidate(page, url, track, searched=searched)[0]
