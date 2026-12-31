"""Validate a whole single-artist manifest before exposing tracks to the runner."""
from __future__ import annotations

import csv
import io
import re
from collections import Counter
from pathlib import Path
from .models import Track, public_link

HEADING = re.compile(r"#\s+(.+?)\s+·\s+(?:discography|дискография|дискографія)\s*", re.I)
NAMES = {
    "id": ("№", "номер"),
    "title": ("название", "назва"),
    "source": ("источник", "джерело", "url"),
    "artist": ("исполнитель", "виконавець"),
    "version": ("версия", "версія"),
    "original": ("оригинал №", "№ оригинала", "№ оригіналу", "оригінал №", "original id", "original #"),
    "aliases": ("псевдонимы", "псевдоніми"),
    "album": ("альбом",),
    "duration": ("длительность", "тривалість"),
}
COLUMNS = {name: key for key, names in NAMES.items() for name in names}
# Allow a parenthesized suffix in e.g. .../Title_(Live).
LINK = re.compile(r"\]\(((?:[^\s()]|\([^\s()]*\))+)\)")
EMPTY = {"", "-", "—", "–"}


def output_name(name):
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return safe[:100] + "_lyrics"


def _error(number, message):
    raise ValueError(f"Line {number}: {message}")


def _artist(name, number):
    if not any(c.isalnum() for c in name) or not name.isprintable():
        _error(number, "use '# Artist · Discography', a CSV Artist column or --artist NAME")
    return name.strip()


def _heading(text, override):
    if override is not None:
        return _artist(override.strip(), 1)
    for number, line in enumerate(text.splitlines(), 1):
        match = HEADING.fullmatch(line.strip())
        if match:
            return _artist(match[1].strip(), number)
    _error(1, "missing '# Artist · Discography' heading. Alternatively use --artist NAME")


def artist_name(path, override=None):
    path = Path(path)
    if path.suffix.lower() == ".csv":
        return next(tracks(path, artist=override)).artist
    return _heading(path.read_text(encoding="utf-8-sig"), override)


def _urls(field, number, *, source=False):
    if field in EMPTY:
        return []
    urls = LINK.findall(field)
    if source and field.count("](") != len(urls):
        _error(number, "malformed Markdown link in Source")
    if source and not urls:
        urls = [field[1:-1] if field.startswith("<") and field.endswith(">") else field]
    if not source:
        urls = [url for url in urls if not url.startswith("#")]
    for url in urls:
        if not public_link(url) or re.search(r'[<>"]', url):
            _error(number, "expected an HTTP(S) link or an empty Source cell")
    return urls


def _column_names(cells, number):
    headers = [COLUMNS.get(c.casefold(), c.casefold()) for c in cells]
    if "" in headers or len(set(headers)) != len(headers):
        _error(number, "empty or duplicate column name")
    return headers


def _record(headers, cells, number):
    if len(cells) != len(headers):
        _error(number, f"expected {len(headers)} columns, got {len(cells)}")
    return dict(zip(headers, cells))


def _csv(text, override):
    if not text.strip():
        _error(1, "empty CSV")
    first = text.splitlines()[0]
    delimiter = ";" if first.count(";") > first.count(",") else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    try:
        headers = _column_names([c.strip() for c in next(reader)], 1)
        if not {"id", "title"}.issubset(headers):
            _error(1, "CSV requires ID and Title")
        artist = None
        for row in reader:
            if not row:
                continue
            number = reader.line_num
            data = _record(headers, [c.strip() for c in row], number)
            current = _artist(override if override is not None else data.get("artist", ""), number)
            if artist and artist.casefold() != current.casefold():
                _error(number, "use a separate CSV for each artist")
            artist = artist or current
            yield number, artist, data, (), ""
    except csv.Error as exc:
        _error(reader.line_num, str(exc))


def _cells(line):
    # Removing all outer pipes would swallow the last cell of '| 2 | Song ||'.
    body = line.removeprefix("|").removesuffix("|")
    return [part.strip().replace(r"\|", "|") for part in re.split(r"(?<!\\)\|", body)]


def _table_type(headers, section, number):
    # Auxiliary tables in the extended discography describe album ranges,
    # previously listed singles and skits. They are not extra tracks.
    if headers[0] in ("номера", "№ песни", "позиция из 20"):
        return "skip"
    if "version" in headers and ("original" in headers or "id" in headers):
        return "version"
    if "title" in headers and "id" in headers:
        return "track"
    if "title" in headers and re.search("проверк|перевір|unverified|check|verify", section):
        return "check"
    _error(number, "expected ID and Title columns or a version table")


def _markdown(text, override, extra):
    artist = _heading(text, override)
    section = album_name = ""
    album_links = ()
    headers = None
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line.startswith("|"):
            if headers and "|" in line and line and not line.startswith("#"):
                _error(number, "expected a leading pipe in table row")
            headers = None
            if line.startswith("## "):
                section, album_name, album_links = line[3:].casefold(), "", ()
            elif line.startswith("### "):
                album_name = line[4:].strip() if re.search("альбом|album", section) else ""
                album_links = ()
            elif re.search("альбом|album", section) and LINK.search(line):
                album_links = tuple(_urls(line, number)) or album_links
            continue
        cells = _cells(line)
        if headers is None:
            headers = _column_names(cells, number)
            kind = _table_type(headers, section, number)
            continue
        data = _record(headers, cells, number)
        if all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            continue
        if kind == "skip" or (kind != "track" and not extra):
            continue
        if kind == "check":
            data["check"] = True
        yield number, artist, data, album_links, album_name


def _duration(value, number):
    if value in EMPTY:
        return None
    if re.fullmatch(r"[0-9]{1,6}", value) and int(value):
        return int(value)
    if re.fullmatch(r"[0-9]{1,4}:[0-5][0-9]", value):
        minutes, seconds = map(int, value.split(":"))
        if minutes or seconds:
            return minutes * 60 + seconds
    _error(number, "use positive whole seconds or M:SS for Duration")


def tracks(path, extra=False, artist=None):
    """Return an iterator only after checking every selected row, including duplicate IDs."""
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig")
    is_csv = path.suffix.lower() == ".csv"
    rows = _csv(text, artist) if is_csv else _markdown(text, artist, extra)
    versions, seen, items = Counter(), {}, []
    for number, name, data, album_urls, album_name in rows:
        title = data.get("version", data.get("title", ""))
        if not title or not title.isprintable():
            _error(number, "missing or invalid track title")
        if data.get("check") is True:
            versions["check"] += 1
            code = f"check-{versions['check']:02}"
        else:
            code = data.get("original", data.get("id", ""))
            if not re.fullmatch(r"[0-9]{1,12}", code):
                _error(number, "ID must contain 1 to 12 digits")
            code = code.zfill(3)
            if "version" in data:
                versions[code] += 1
                code += f"-v{versions[code]}"
        if code in seen:
            _error(number, f"duplicate ID {code} (first seen on line {seen[code]})")
        seen[code] = number
        links = _urls(data.get("source", ""), number, source=True)
        if not is_csv:
            for key, value in data.items():
                if key not in ("source", "title", "version", "check"):
                    links.extend(_urls(value, number))
        aliases = tuple(v.strip() for v in data.get("aliases", "").split(";") if v.strip())
        items.append(Track(code, title, tuple(dict.fromkeys(links)) or album_urls, name,
                           album=bool(album_urls and not links), aliases=aliases,
                           album_name=data.get("album", album_name),
                           duration=_duration(data.get("duration", ""), number)))
    if not items:
        _error(1, "no selected tracks. Check table headers and --all")
    return iter(items)
