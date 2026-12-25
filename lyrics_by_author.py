"""Lyrics by Author. Python 3.10+, python -m pip install -r requirements.txt
python lyrics_by_author.py --list
python lyrics_by_author.py my_discography.md --only 001,003
python lyrics_by_author.py REBUS_discography.md --all

Работает только с открытым текстом. Используйте материалы в пределах ваших
прав и условий источников. Скрипт не скачивает записи и не авторизуется.
"""
from __future__ import annotations

import argparse
import csv
import ipaddress
import json
import re
import socket
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

try:
    from bs4 import BeautifulSoup
except ImportError:
    sys.exit("Установите зависимость: python -m pip install beautifulsoup4")

ROOT = Path(__file__).resolve().parent
CATALOG = "https://lirik.web.id/r/rebus-ukr/"
LINK = re.compile(r"\]\((https?://[^\s)]+)\)")
SECTION = re.compile(r"(?im)^\s*[\[(]?(?:куплет|припев|приспів|інтро|интро|бридж|verse|chorus|intro)\b")
MARK = re.compile(r"(?im)^[ \t]*\[?(?:текст(?: п[еі]сн[иі])?|lyrics|слова п[еі]сн[иі])(?:[ \t]+[«\"].*?[»\"])?\]?[ \t]*[:：]?[ \t]*$")
HEADER = re.compile(r"^#\s+(.+?)\s+·\s+(?:discography|дискография|дискографія)\s*$", re.I | re.M)
COLUMNS = {"id": "№", "title": "название", "source": "источник"}


def artist_name(path, override=None):
    if override is not None:
        name = override.strip()
    else:
        match = HEADER.search(path.read_text(encoding="utf-8-sig"))
        name = match[1].strip() if match else ""
    if not name or not any(c.isalnum() for c in name):
        raise ValueError("Use '# Artist · Discography' as the heading or pass --artist NAME.")
    return name


def output_name(name):
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return safe[:100] + "_lyrics"


@dataclass(frozen=True)
class Track:
    code: str
    title: str
    urls: tuple[str, ...]
    artist: str
    album: bool = False

    def artist_matches(self, label):
        aliases = (self.artist, "Ребус") if self.artist.casefold() == "rebus" else (self.artist,)
        label = " ".join(label.split())
        return any(re.search(r"(?<!\w)" + re.escape(" ".join(name.split())) + r"(?!\w)", label, re.I)
                   for name in aliases)

    @property
    def filename(self):
        safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", self.title)
        return f"{self.code} - {safe[:120].strip(' .')}.txt"


def tracks(path, extra=False, artist=None):
    artist = artist_name(path, artist)
    section, album, header = "", (), []
    numbers = Counter()
    for row in path.read_text(encoding="utf-8-sig").splitlines():
        row = row.strip()
        if row.startswith("## "):
            section = row[3:].casefold()
            header, album = [], ()
        elif row.startswith("### "):
            header, album = [], ()
        elif not row.startswith("|"):
            if ("альбом" in section or "album" in section) and LINK.search(row):
                album = tuple(LINK.findall(row))
        else:
            cells = [c.strip().replace(r"\|", "|") for c in re.split(r"(?<!\\)\|", row.strip("|"))]
            if not header:
                header = [COLUMNS.get(c.casefold(), c.casefold()) for c in cells]
                continue
            if len(cells) != len(header) or re.fullmatch(r":?-+:?", cells[0]):
                continue
            data = dict(zip(header, cells))
            # Основной источник имеет приоритет над ссылкой из примечаний.
            links = tuple(dict.fromkeys(LINK.findall(data.get("источник", "") + " " + row)))
            if "№" in data and cells[0].isdigit() and data.get("название"):
                yield Track(cells[0].zfill(3), data["название"], links or album, artist,
                            bool(album and not links))
            elif extra and "версия" in data and cells[0].isdigit():
                numbers[cells[0]] += 1
                yield Track(f"{cells[0].zfill(3)}-v{numbers[cells[0]]}", data["версия"], links, artist)
            elif extra and "проверк" in section and data.get("название"):
                numbers["check"] += 1
                yield Track(f"check-{numbers['check']:02}", data["название"], links, artist)


def norm(value):
    s = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    return " ".join(re.findall(r"[^\W_]+", s))


def matches(title, label):
    target = norm(title)
    return bool(target and f" {target} " in f" {norm(label)} ")


def host(url):
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def public_url(url):
    p = urlsplit(url)
    if p.scheme not in ("https", "http") or not p.hostname or p.username is not None or p.port not in (None, 80, 443):
        raise ValueError("недопустимый адрес")
    ips = socket.getaddrinfo(p.hostname, p.port or 443, type=socket.SOCK_STREAM)
    if any(not ipaddress.ip_address(r[4][0]).is_global for r in ips):
        raise ValueError("пропущен непубличный адрес")
    return quote(url, safe=":/?#[]@!$&'()*+,;=%")


class Redirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, public_url(newurl))


class Network:
    def __init__(self, timeout):
        self.opener = build_opener(Redirects())
        self.timeout = timeout
        self.next_call = {}

    def get(self, url):
        domain = host(url)
        wait = self.next_call.get(domain, 0) - time.monotonic()
        if wait > 5:
            raise ValueError("пауза после ограничения запросов")
        if wait > 0:
            time.sleep(wait)
        self.next_call[domain] = time.monotonic() + (3 if "duckduckgo" in domain else 1.2)
        req = Request(public_url(url), headers={
            "User-Agent": "LyricsByAuthor/1.0 (https://github.com/lowcase-code/lyrics_by_author)",
            "Accept": "text/html,application/json,text/plain,application/xhtml+xml",
            "Accept-Language": "uk,ru;q=0.9,en;q=0.7",
        })
        try:
            with self.opener.open(req, timeout=self.timeout) as response:
                kind = response.headers.get_content_type()
                if kind not in ("text/html", "application/xhtml+xml", "text/plain", "application/json"):
                    raise ValueError("не текстовая страница")
                raw = response.read(6_000_001)
                if len(raw) > 6_000_000:
                    raise ValueError("слишком большая страница")
                charset = response.headers.get_content_charset() or "utf-8"
                try:
                    return raw.decode(charset)
                except (UnicodeError, LookupError):
                    return raw.decode("cp1251", "replace")
        except HTTPError as ex:
            if ex.code == 429:
                pause = ex.headers.get("Retry-After", "")
                self.next_call[domain] = time.monotonic() + (int(pause) if pause.isdigit() else 60)
            raise

    @lru_cache(maxsize=12)
    def page(self, url):
        return BeautifulSoup(self.get(url), "html.parser")


def clean(value):
    value = value.replace("\r", "").replace("\u200b", "").replace("\xa0", " ")
    value = re.sub(r"(?m)^(?:\[\d{1,3}:\d{2}(?:[.:]\d+)?\]\s*)+", "", value)
    lines = [re.sub(r"[ \t]+", " ", s).strip() for s in value.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def plausible(value):
    # Не сохраняем короткие превью, рекламные подписи и списки ссылок.
    lines = [s for s in value.splitlines() if len(re.findall(r"[^\W\d_]", s)) >= 5
             and not s.startswith("[")]
    if re.search(r"https?://|(?:sign in|subscribe).*lyrics|текст недоступен|читать далее|показать полностью|full lyrics are|see full lyrics|lyrics are unavailable|read more|увійдіть|войдите, чтобы", value, re.I):
        return False
    return (len(lines) >= 6 and 160 <= len(value) <= 40000
            and len(set(lines)) >= 4 and (len(value) > 600 or not value.endswith(("...", "…"))))


def block_text(node):
    # Работаем с копией, так как страница альбома используется многократно.
    part = BeautifulSoup(str(node), "html.parser")
    for item in part.select("script,style,noscript,iframe,aside,button,nav,footer,form,h1,.adsbygoogle,.advertisement,.related,.sharedaddy,[hidden]"):
        item.decompose()
    for br in part.find_all("br"):
        # html.parser иногда вкладывает строки внутрь <br> при смешении <br> и <br/>.
        br.insert_before("\n")
        br.unwrap()
    for elem in part.find_all(["p", "div", "li", "h2", "h3"]):
        elem.insert_after("\n\n" if elem.name == "p" else "\n")
    return clean(part.get_text())


def youtube_text(page):
    for script in page.find_all("script"):
        body = script.string or ""
        for m in re.finditer(r'"shortDescription"\s*:\s*', body):
            try:
                desc, _ = json.JSONDecoder().raw_decode(body[m.end():])
            except ValueError:
                continue
            if not isinstance(desc, str):
                continue
            desc = clean(desc)
            marker = MARK.search(desc)
            first = SECTION.search(desc)
            if marker:
                desc = desc[marker.end():]
            elif first:
                desc = desc[first.start():]
            elif len(desc.splitlines()) < 14 or len(desc) < 450:
                continue
            desc = re.split(r"(?im)^\s*(?:https?://|#|@|подписывай|соц[. ]?сети|слушать|instagram|telegram|музыка:|prod\.|[-_=]{4})", desc)[0]
            if plausible(desc.strip()):
                return desc.strip()
    return ""


def extract(page, url, track, *, searched=False):
    heading = " ".join(x.get_text(" ", strip=True) for x in page.select("title,h1")[:3])
    if searched and (not track.artist_matches(heading) or not matches(track.title, heading)):
        return ""
    if host(url) in ("youtube.com", "m.youtube.com", "youtu.be"):
        return youtube_text(page)
    for selector in ('[data-lyrics-container="true"]', '[itemprop="lyrics"]',
                     '[data-testid="lyrics"]', '#lyrics', '.lyrics', '.lyrics__content',
                     '.song-lyrics', '.songtext', '.song-text', '#songtext', '.lyric-body',
                     '.lyrics__body', '.lyrics-text', '.lyrics__text', '[class*="Lyrics__Container"]'):
        nodes = page.select(selector)
        if nodes:
            value = clean("\n\n".join(block_text(n) for n in nodes))
            if plausible(value):
                return value
    for tag in page.select('script[type="application/ld+json"]'):
        try:
            records = json.loads(tag.string or "")
        except ValueError:
            continue
        if isinstance(records, dict):
            records = records.get("@graph", [records])
        if not isinstance(records, list):
            continue
        for rec in records:
            if not isinstance(rec, dict) or norm(rec.get("name") or "") != norm(track.title):
                continue
            value = rec.get("lyrics")
            if isinstance(value, dict):
                value = value.get("text")
            if isinstance(value, str) and plausible(clean(value)):
                return clean(value)
    # Для страниц без специальной разметки берём только блок со строфами.
    containers = page.select(".entry-content,.post-content,.song-content,article,main")
    if host(url) == "lirik.web.id":
        # В части шаблонов строфы идут сразу за заголовком без article.
        first = page.find(string=lambda s: bool(s and (MARK.search(s) or SECTION.search(s))))
        if first:
            for parent in first.parents:
                if parent.name in ("div", "article", "main", "section", "body"):
                    if len(parent.find_all("br")) >= 6 or len(parent.find_all("p")) >= 4:
                        containers.append(parent)
                        break
    for node in containers:
        value = block_text(node)
        start = MARK.search(value) or SECTION.search(value)
        if not start:
            continue
        value = value[start.start():]
        value = re.split(r"(?im)^\s*(?:lirik lagu |kumpulan lirik|baca juga|putar video|related songs|другие песни|комментарии|похожие песни|share this|оставить комментарий|loading\.\.\.|lihat juga|lirik lainnya)", value)[0].strip()
        if plausible(value):
            return value
    return ""


def album_links(page, base, track):
    for a in page.select("a[href]"):
        label = a.get_text(" ", strip=True) or a.get("title", "")
        link = urljoin(base, a["href"])
        if host(link) == host(base) and link != base and norm(label) == norm(track.title):
            yield link


def web_links(page, track):
    for a in page.select("a.result__a[href],a.result-link[href]"):
        label = a.get_text(" ", strip=True)
        if not matches(track.title, label) or not track.artist_matches(label):
            continue
        url = urljoin("https://html.duckduckgo.com/", a["href"])
        if host(url).endswith("duckduckgo.com"):
            url = parse_qs(urlsplit(url).query).get("uddg", [""])[0]
        if url.startswith(("https://", "http://")):
            yield url


class Finder:
    def __init__(self, net):
        self.net = net
        self.index = None
        self.index_error = ""
        self.albums = {}

    def catalog(self, track):
        if track.artist.casefold() != "rebus":
            return
        if self.index is None:
            self.index = []
            try:
                page = self.net.page(CATALOG)
                for a in page.select("a[href]"):
                    link = urljoin(CATALOG, a["href"])
                    if link.startswith(CATALOG + "lirik-lagu-"):
                        label = a.get_text(" ", strip=True)
                        label = re.sub(r"^.*?rebus\s*\(?ukr\)?\s*[-–—]\s*", "", label, flags=re.I)
                        self.index.append((label, link))
                if not self.index:
                    self.index_error = "Lirik: каталог не прочитан"
            except Exception as exc:
                self.index_error = f"Lirik: {exc}"
        if self.index_error:
            self.notes.append(self.index_error)
        for label, link in self.index:
            if norm(track.title) in (norm(label), norm(label.split("(")[0])):
                yield link

    def lrclib(self, track):
        url = "https://lrclib.net/api/search?" + urlencode({"track_name": track.title, "artist_name": track.artist})
        records = json.loads(self.net.get(url))
        for rec in records:
            if not track.artist_matches(rec.get("artistName") or ""):
                continue
            title = re.split(r"\s+[\[(](?:feat\.?|ft\.?)\s", rec.get("trackName") or "", flags=re.I)[0]
            if norm(title) != norm(track.title) or rec.get("instrumental"):
                continue
            value = clean(rec.get("plainLyrics") or rec.get("syncedLyrics") or "")
            if plausible(value):
                return value, "https://lrclib.net/api/get/" + str(rec["id"]), "LRCLIB"

    def attempt(self, track, url, origin):
        if url in self.visited:
            return
        self.visited.add(url)
        try:
            page = self.net.page(url)
            value = extract(page, url, track, searched=origin != "Markdown")
            if value:
                return value, url, origin
            self.notes.append(f"{host(url)}: подходящего блока нет")
        except Exception as exc:
            self.notes.append(f"{host(url)}: {exc}")

    def source(self, track, url):
        if not track.album:
            return self.attempt(track, url, "Markdown")
        if url not in self.albums:
            try:
                self.albums[url] = self.net.page(url)
            except Exception as exc:
                self.albums[url] = str(exc)
        page = self.albums[url]
        if isinstance(page, str):
            self.notes.append(f"{host(url)}: {page}")
            return
        # На общей странице не приписываем всем песням первый попавшийся текст.
        for row in page.select("tr,li,[itemprop=track],[data-track-name]"):
            names = [row.get("data-track-name", "")] + [n.get_text(" ", strip=True)
                     for n in row.select("[itemprop=name],a,.track-title")]
            if any(norm(name) == norm(track.title) for name in names):
                result = extract(row, url, track)
                if result:
                    return result, url, "Markdown"
        urls = list(dict.fromkeys(album_links(page, url, track)))
        if not urls:
            self.notes.append(f"{host(url)}: нет отдельной ссылки на трек")
        for link in urls[:2]:
            result = self.attempt(track, link, "Markdown")
            if result:
                return result

    def find(self, track):
        self.notes, self.visited = [], set()
        for url in track.urls:
            try:
                found = self.source(track, url)
                if found:
                    return found
            except Exception as exc:
                self.notes.append(f"Источник: {exc}")
        for url in self.catalog(track):
            found = self.attempt(track, url, "Lirik")
            if found:
                return found
        try:
            found = self.lrclib(track)
            if found:
                return found
        except Exception as exc:
            self.notes.append(f"LRCLIB: {exc}")
        keywords = "текст песни lyrics" if re.search(r"[А-Яа-яІіЇїЄє]", track.title) else "lyrics"
        query = urlencode({"q": f'"{track.artist}" "{track.title}" {keywords}'})
        try:
            page = self.net.page("https://html.duckduckgo.com/html/?" + query)
            if page.select_one("form#challenge-form, .anomaly-modal"):
                self.notes.append("DuckDuckGo: требуется ручная проверка")
            else:
                urls = list(dict.fromkeys(web_links(page, track)))
                if not urls:
                    self.notes.append("DuckDuckGo: нет подходящих ссылок")
                for url in urls[:5]:
                    found = self.attempt(track, url, "Поиск")
                    if found:
                        return found
        except Exception as exc:
            self.notes.append(f"DuckDuckGo: {exc}")
        return "", "", "Не найдено"


def atomic_write(path, write, encoding="utf-8"):
    with NamedTemporaryFile("w", dir=path.parent, delete=False, encoding=encoding, newline="") as f:
        tmp = Path(f.name)
        try:
            write(f)
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


HEADERS = ["Номер", "Название", "Статус", "Найдено через", "URL текста", "Файл",
           "Ссылки из Markdown", "Поиск вручную", "Примечания"]


def save_report(path, rows):
    def write(f):
        writer = csv.DictWriter(f, fieldnames=HEADERS, delimiter=";")
        writer.writeheader()
        writer.writerows(rows.values())
    atomic_write(path, write, "utf-8-sig")


def run(items, out, finder):
    out.mkdir(parents=True, exist_ok=True)
    report = out / "report.csv"
    rows = {}
    if report.exists():
        with report.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f, delimiter=";")
            if reader.fieldnames != HEADERS:
                sys.exit("В папке уже есть другой report.csv. Выберите другую папку через --out.")
            rows = {row["Номер"]: row for row in reader}
    counts = Counter()
    for i, track in enumerate(items, 1):
        dest = out / track.filename
        print(f"[{i}/{len(items)}] {track.code} {track.title}", end=" … ", flush=True)
        prev = rows.get(track.code, {})
        if dest.is_file() and dest.stat().st_size:
            status = "Уже есть"
            if prev.get("Файл") != dest.name:
                prev = {}
            origin, url, notes = [prev.get(key, "") for key in ("Найдено через", "URL текста", "Примечания")]
        else:
            value, url, origin = finder.find(track)
            notes = " | ".join(dict.fromkeys(finder.notes))
            status = "Не найдено"
            if value:
                atomic_write(dest, lambda f: f.write(value.strip() + "\n"))
                status = "Сохранено"
            else:
                origin = ""
        counts[status] += 1
        manual = "https://www.google.com/search?" + urlencode({"q": f'"{track.artist}" "{track.title}" lyrics'})
        row = [track.code, track.title, status, origin, url, dest.name if status != "Не найдено" else "",
               " | ".join(track.urls), manual, notes]
        rows[track.code] = dict(zip(HEADERS, row))
        save_report(report, rows)
        print(status, origin or (notes[:150] if status == "Не найдено" else ""), flush=True)
    print("  ".join(f"{s}: {n}" for s, n in counts.items()))
    print("Отчёт:", report)
    return counts


def main():
    parser = argparse.ArgumentParser(description="Find lyrics from a Markdown discography.")
    parser.add_argument("file", type=Path, nargs="?", help="Markdown file (default: REBUS_discography.md)")
    parser.add_argument("--artist", help="override the artist in the Markdown heading")
    parser.add_argument("--out", type=Path, help="output folder for TXT and CSV files")
    parser.add_argument("--all", action="store_true", help="include versions and unverified titles in the REBUS format")
    parser.add_argument("--only", help="comma-separated IDs, e.g. 003,042")
    parser.add_argument("--list", action="store_true", help="preview the parsed tracks offline")
    parser.add_argument("--timeout", type=int, default=12, help="network timeout in seconds (default: 12)")
    args = parser.parse_args()
    path = args.file
    if path is None:
        files = sorted(ROOT.glob("REBUS_discography*.md"))
        path = ROOT / "REBUS_discography.md"
        if not path.exists() and len(files) == 1:
            path = files[0]
    if not path.is_file():
        parser.error("Укажите путь к файлу дискографии .md или положите REBUS_discography.md рядом со скриптом.")
    try:
        items = list(tracks(path, args.all, args.artist))
    except ValueError as exc:
        parser.error(str(exc))
    if not items or len(set(t.code for t in items)) != len(items):
        parser.error("Проверьте таблицы Markdown и уникальность номеров.")
    if args.only:
        codes = {s.strip().zfill(3) for s in args.only.split(",")}
        unknown = codes.difference(t.code for t in items)
        if unknown:
            parser.error("Нет номеров в выбранных разделах: " + ", ".join(sorted(unknown)))
        items = [t for t in items if t.code in codes]
    artist = items[0].artist
    print(f"{path.name} — {artist} — {len(items)}")
    if args.list:
        for t in items:
            print(t.code, t.title, " | ".join(t.urls) or "поиск")
        return
    counts = run(items, args.out or path.resolve().parent / output_name(artist), Finder(Network(max(1, args.timeout))))
    if counts["Не найдено"]:
        return 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("Остановлено. Повторите команду для продолжения.")
    except OSError as error:
        sys.exit(f"Ошибка файла: {error}. Если отчёт открыт в Excel, закройте его и запустите снова.")
