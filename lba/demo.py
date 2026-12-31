"""Deterministic offline tutorial. No artist archive or network required."""
import json
from urllib.parse import parse_qs, urlsplit

from .models import Track
from .providers import Finder
from .runner import run

SONGS = ("North Window", "Blue Station", "Unlisted", "Night Train", "Map Room", "Paper Kite")
ARTIST = "Signal Orchard (demo)"


class DemoNetwork:
    offline = False

    def __init__(self, retry):
        self.retry = retry

    def allows(self, url):
        return True

    def get(self, url):
        title = parse_qs(urlsplit(url).query)["track_name"][0]
        i = SONGS.index(title)
        if i == 2:
            return "[]"
        if i == 3 and not self.retry:
            raise TimeoutError
        return json.dumps([{
            "trackName": title, "artistName": ARTIST, "id": i + 1,
            "albumName": "Studio" if i != 1 else "Live",
            "plainLyrics": "\n".join(f"Offline example {i + 1}, synthetic test fixture row {j}" for j in range(10))
        }])


class DemoFinder(Finder):
    def find(self, track):
        from dataclasses import replace
        text, _, _ = super().find(track)
        if self.candidate:
            self.candidate = replace(self.candidate, url="", source="demo")
        self.attempts = [replace(a, provider="demo") for a in self.attempts]
        return text, "", "demo"


def demonstrate(out, retry=False):
    items = [Track(f"{i:03d}", title, (), ARTIST, album_name="Studio") for i, title in enumerate(SONGS, 1)]
    return run(items, out, DemoFinder(DemoNetwork(retry)), catalog_id="demo-v1", retry=retry)

