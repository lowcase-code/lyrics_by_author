"""Experimental MusicBrainz catalog drafts. No audio or lyrics are requested.

API reference: https://musicbrainz.org/doc/MusicBrainz_API
A recording MBID, not a title, identifies each version. A new import only appends
rows. Existing IDs, corrections, sources and recordings absent upstream survive.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode
from uuid import UUID

from .discography import tracks

BASE = "https://musicbrainz.org/ws/2/"
SCHEMA = "musicbrainz-v1"
FIELDS = ("ID", "Artist", "Title", "Source", "Duration", "Album", "Aliases",
          "Recording note", "Artist MBID", "Recording MBID", "LBA draft")


def _mbid(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", value):
        raise ValueError("Expected a MusicBrainz UUID")
    key = str(UUID(value))
    if key != value.lower():
        raise ValueError("Expected a canonical MusicBrainz UUID")
    return key


def _text(value, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError("Invalid MusicBrainz text field")
    result = " ".join(value.split())
    if (required and not result) or not result.isprintable():
        raise ValueError("Missing or invalid MusicBrainz text field")
    return result


def _cell(value):
    # Prevent spreadsheet applications interpreting remote metadata as formulas.
    return "'" + value if value.startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")) else value


def _get(net, entity, **params):
    data = json.loads(net.get(BASE + entity + "?" + urlencode({**params, "fmt": "json"})))
    if not isinstance(data, dict) or "error" in data:
        raise ValueError("Invalid MusicBrainz response")
    return data


def search_artists(name: str, net) -> list[dict]:
    """Return a shortlist for explicit user selection, never pick the first match."""
    literal = _text(name, required=True).replace("\\", "\\\\").replace('"', '\\"')
    data = _get(net, "artist", query=f'artist:"{literal}"', limit=20)
    if not isinstance(data.get("artists"), list):
        raise ValueError("MusicBrainz artist list missing")
    artists = {}
    for item in data["artists"]:
        if not isinstance(item, dict):
            raise ValueError("Invalid MusicBrainz artist")
        key = _mbid(item.get("id"))
        artists[key] = dict(id=key, name=_text(item.get("name"), True),
                            disambiguation=_text(item.get("disambiguation")),
                            country=_text(item.get("country")))
    return list(artists.values())


def _recordings(mbid, net):
    offset = 0
    total = None
    while total is None or offset < total:
        page = _get(net, "recording", artist=mbid, limit=100, offset=offset)
        count, items = page.get("recording-count"), page.get("recordings")
        if (type(count) is not int or count < 0 or not isinstance(items, list)
                or page.get("recording-offset", offset) != offset
                or offset + len(items) > count or (not items and offset < count)
                or (total is not None and total != count)):
            raise ValueError("MusicBrainz catalog changed or pagination failed. Retry the import.")
        total = count
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Invalid MusicBrainz recording")
            yield _mbid(item.get("id")), item
        offset += len(items)


def _previous(old, mbid):
    if old is None:
        return {}, 0, ""
    source = io.StringIO(old.decode("utf-8-sig"), newline="")
    reader = csv.DictReader(source, strict=True)
    seen, ids, artist = {}, set(), ""
    try:
        if reader.fieldnames != list(FIELDS):
            raise ValueError("Not a Lyrics by Author MusicBrainz draft. Choose another CSV.")
        for row in reader:
            if (None in row or row["LBA draft"] != SCHEMA or row["Artist MBID"] != mbid
                    or not row["Artist"] or (artist and row["Artist"] != artist)):
                raise ValueError(f"Draft identity mismatch on row {reader.line_num}")
            artist = row["Artist"]
            key = _mbid(row["Recording MBID"])
            if not re.fullmatch("[0-9]{1,12}", row["ID"]):
                raise ValueError(f"Invalid draft ID on row {reader.line_num}")
            number = int(row["ID"])
            if key in seen or number in ids:
                raise ValueError(f"Duplicate recording or ID on row {reader.line_num}")
            seen[key] = number
            ids.add(number)
    except csv.Error as exc:
        raise ValueError("Invalid draft CSV") from exc
    if not seen:
        raise ValueError("Empty CSV cannot establish draft ownership")
    return seen, max(ids), artist


def _publish(path, old, data):
    # A canceled download or validation failure must not truncate an existing file.
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, suffix=".csv", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        tracks(temp)  # The CLI validator checks the entire manifest before returning.
        if old is None:
            # On Windows rename fails if another editor already created the target.
            # POSIX rename overwrites, so use an atomic, exclusive hard link instead.
            if os.name == "nt":
                temp.rename(path)
            else:
                os.link(temp, path)
        else:
            if path.is_symlink() or path.read_bytes() != old:
                raise ValueError("Draft was edited during import. Retry with the current file.")
            temp.replace(path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def update_draft(mbid: str, path: Path, net) -> tuple[str, int, int]:
    """Browse a chosen artist, then publish a complete, locally validated CSV."""
    key, path = _mbid(mbid), Path(path)
    if path.suffix.lower() != ".csv" or path.is_symlink():
        raise ValueError("Choose a regular .csv draft path")
    old = path.read_bytes() if path.exists() else None
    known, last, previous_artist = _previous(old, key)
    if old is not None:
        tracks(path)
    artist = _get(net, "artist/" + key)
    if _mbid(artist.get("id")) != key:
        raise ValueError("Artist lookup returned a different MBID")
    name = _text(artist.get("name"), True)
    if previous_artist and previous_artist != _cell(name):
        raise ValueError("Artist name changed. Review the existing draft before proceeding.")

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    if old is None:
        writer.writerow(FIELDS)
    added = 0
    for recording_id, item in _recordings(key, net):
        if recording_id in known:
            continue
        title = _text(item.get("title"), True)
        note = _text(item.get("disambiguation"))
        length = item.get("length")
        if length is not None and (type(length) is not int or length < 0):
            raise ValueError("Invalid recording length")
        seconds = max(1, (length + 500) // 1000) if length else ""
        last += 1
        writer.writerow((f"{last:03d}", _cell(name), _cell(title), "", seconds, "", "",
                         _cell(note), key, recording_id, SCHEMA))
        known[recording_id] = last
        added += 1

    if not known:
        raise ValueError("MusicBrainz returned no recordings for the selected artist")
    if added:
        # Keep the user's CSV rows byte-for-byte, including line endings and quoting.
        body = (old.decode("utf-8-sig") if old else "")
        if body and not body.endswith(("\n", "\r")):
            body += "\r\n"
        _publish(path, old, (body + buffer.getvalue()).encode("utf-8-sig"))
    return name, added, len(known)
