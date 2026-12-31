"""Compatibility entry point. The implementation is in the lba package."""
from pathlib import Path

from bs4 import BeautifulSoup

from lba.cli import main
from lba.discography import artist_name, output_name, tracks
from lba.extraction import clean, extract, plausible
from lba.matching import matches, norm
from lba.models import Track
from lba.network import Network
from lba.providers import Finder
from lba.runner import run

ROOT = Path(__file__).resolve().parent

if __name__ == "__main__":
    raise SystemExit(main(default=ROOT / "REBUS_discography.md"))
