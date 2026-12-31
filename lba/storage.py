"""Local catalog. Text publication uses a committed intent and a no-clobber link."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sqlite3
import stat
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

from .models import Decision, SCHEMA_VERSION, Track, public_link

DB = "catalog.sqlite3"
MAX_BYTES = 2_000_000


def publish_new(tmp, dest):
    # Windows rename fails on existing targets. POSIX rename would overwrite them.
    if os.name == "nt":
        os.rename(tmp, dest)
    else:
        os.link(tmp, dest)


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()


def read_text_file(path):
    if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_BYTES:
        raise ValueError("Expected a regular UTF-8 file up to 2 MB")
    text = path.read_text(encoding="utf-8-sig")
    return validate_text(text)


def validate_text(text):
    if not text.strip() or "\x00" in text:
        raise ValueError("Expected non-empty text")
    return text


def check_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return ""
    if (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"Unsafe or oversized file: {path.name}")
    return fingerprint(path.read_bytes()) if info.st_size else "empty"


def legacy_preview(folder, items):
    by_code = {t.code: t for t in items}
    records = {}
    with (folder / "report.csv").open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter=";", strict=True)
        headers = reader.fieldnames or []
        if (not {"Номер", "Название", "Статус", "Файл"}.issubset(headers)
                or len(set(headers)) != len(headers) or "" in headers):
            raise ValueError("Legacy report: missing or duplicate columns")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"Legacy row {reader.line_num}: wrong column count")
            code = row.get("Номер")
            track = by_code.get(code)
            if not track or code in records or row.get("Название") != track.title:
                raise ValueError(f"Legacy row {reader.line_num}: unknown, duplicate or changed track")
            saved = row.get("Статус") in {"Сохранено", "Уже есть"}
            if (not saved and row.get("Статус") != "Не найдено") or row.get("Файл") != (track.filename if saved else ""):
                raise ValueError(f"Legacy row {reader.line_num}: incompatible filename or status")
            digest = check_file(folder / track.filename)
            if (saved and digest in {"", "empty"}) or (not saved and digest):
                raise ValueError(f"Legacy row {reader.line_num}: file and status disagree")
            records[code] = (track, digest, public_link(row.get("URL текста") or ""))
    if not records:
        raise ValueError("No legacy rows")
    # An interrupted or filtered run can legitimately omit tracks. A None URL
    # distinguishes these from reported rows with no source URL.
    for code, track in by_code.items():
        if code not in records:
            records[code] = (track, check_file(folder / track.filename), None)
    return records


def safe_code(code):
    if not re.fullmatch(r"(?:[0-9]+(?:-v[0-9]+)?|check-[0-9]+)", code):
        raise ValueError("Invalid track ID")


class Catalog:
    def __init__(self, folder, artist=None, catalog_id=None, *, legacy=None):
        self.folder = Path(folder)
        path = self.folder / DB
        if path.is_symlink():
            raise ValueError("Unexpected linked database")
        if not path.exists():
            if not artist:
                raise ValueError("No catalog in this folder")
            if (self.folder / "report.csv").exists() and not legacy:
                raise ValueError("Existing report.csv. Use --legacy-preview then --import-legacy or a new --out.")
        self.folder.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=3)
        try:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS metadata(version INTEGER, artist TEXT, catalog TEXT);
                CREATE TABLE IF NOT EXISTS tracks(
                    code TEXT PRIMARY KEY, record TEXT NOT NULL, draft TEXT NOT NULL, digest TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS history(
                    id INTEGER PRIMARY KEY, code TEXT NOT NULL, instant INTEGER, record TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS report_snapshots(
                    slot INTEGER PRIMARY KEY, payload TEXT NOT NULL
                );
            """)
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                meta = self.db.execute("SELECT * FROM metadata").fetchone()
                existing = meta is not None
                if meta is None:
                    if not artist:
                        raise ValueError("Missing catalog owner")
                    meta = (SCHEMA_VERSION, artist, catalog_id or artist)
                    self.db.execute("INSERT INTO metadata VALUES(?,?,?)", meta)
                    if legacy:
                        for track, digest, url in legacy.values():
                            decision = Decision("needs_review" if digest else "deferred",
                                                "legacy_not_listed" if url is None else "legacy_unverified",
                                                "legacy", url or "")
                            self._put(track, decision, "", digest)
                elif legacy:
                    raise ValueError("Catalog already initialized")
                self.version, self.artist, self.catalog_id = meta
                if self.version != SCHEMA_VERSION:
                    raise ValueError("Unsupported catalog version")
                if (artist and self.artist != artist) or (catalog_id and self.catalog_id != catalog_id):
                    raise ValueError("This output belongs to another artist or list. Choose a different --out.")
                if not self.db.execute("SELECT 1 FROM report_snapshots").fetchone():
                    # A pre-upgrade catalog has no previous run to compare with.
                    baseline = self._snapshot(self._rows()) if existing else {}
                    self.db.executemany("INSERT INTO report_snapshots VALUES(?,?)",
                                        [(slot, json.dumps(baseline)) for slot in (0, 1)])
            for code, in self.db.execute("SELECT code FROM tracks WHERE draft != ''").fetchall():
                self._publish(code)
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def raw(self, code):
        safe_code(code)
        row = self.db.execute("SELECT record,draft,digest FROM tracks WHERE code=?", (code,)).fetchone()
        if row is None:
            return None, "", ""
        record = json.loads(row[0])
        if record["code"] != code or record["filename"] != Track(code, record["title"], (), self.artist).filename:
            raise ValueError("Invalid catalog entry")
        return record, row[1], row[2]

    def state(self, code):
        row, draft, expected = self.raw(code)
        if row is None:
            return None
        actual = check_file(self.folder / row["filename"])
        if not actual:
            state = "missing" if expected else "absent"
        elif not expected:
            state = "unverified"
        elif actual != expected or actual == "empty":
            state = "edited"
        else:
            state = "present"
        row["file_state"] = state
        if state in {"missing", "unverified", "edited"} and row["outcome"] != "rejected":
            row.update(outcome="needs_review", reason="local_" + state)
        row["can_approve"] = row["outcome"] == "needs_review" and bool(
            (actual and actual != "empty") or draft)
        return row

    def _put(self, track, decision, draft, digest):
        safe_code(track.code)
        old = self.raw(track.code)[0]
        if old and old["title"] != track.title:
            raise ValueError(f"ID {track.code} has a different title in this catalog")
        row = dict(code=track.code, title=track.title, filename=track.filename,
                   updated=int(time.time()), **decision.report())
        serialized = json.dumps(row, ensure_ascii=False)
        self.db.execute("INSERT OR REPLACE INTO tracks VALUES(?,?,?,?)",
                        (track.code, serialized, draft, digest))
        self.db.execute("INSERT INTO history(code, instant, record) VALUES(?,?,?)",
                        (track.code, row["updated"], serialized))

    def save(self, track, decision, value="", *, accept_local=False):
        if self.artist != track.artist:
            raise ValueError("Wrong artist")
        if decision.outcome == "matched" and not value.strip() and not accept_local:
            raise ValueError("Cannot save an empty match")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            actual = check_file(self.folder / track.filename)
            if accept_local:
                if actual in {"", "empty"}:
                    raise ValueError("Missing or empty local file")
                data = (self.folder / track.filename).read_bytes()
                if fingerprint(data) != actual:
                    raise ValueError("Local file changed during approval. Review it again.")
                validate_text(data.decode("utf-8-sig"))
            if actual and value:
                raise ValueError("Local file already exists. Review it first.")
            if decision.outcome == "needs_review" and decision.candidate:
                value = decision.candidate.text
            if value:
                validate_text(value)
            if len(value.encode("utf-8")) > MAX_BYTES:
                raise ValueError("Text exceeds 2 MB")
            digest = actual if accept_local else ""
            if decision.outcome == "matched" and value:
                digest = fingerprint(value.encode("utf-8"))
            self._put(track, decision, value, digest)
        if decision.outcome == "matched" and value:
            self._publish(track.code)

    def _publish(self, code):
        # If interrupted, the next open reconciles both sides of the filesystem write.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row, draft, expected = self.raw(code)
            if not draft or row["outcome"] != "matched":
                return
            dest = self.folder / row["filename"]
            if not check_file(dest):
                with NamedTemporaryFile(dir=self.folder, delete=False) as fp:
                    tmp = Path(fp.name)
                    try:
                        fp.write(draft.encode("utf-8"))
                        fp.flush()
                        os.fsync(fp.fileno())
                    except BaseException:
                        fp.close()
                        tmp.unlink(missing_ok=True)
                        raise
                try:
                    try:
                        publish_new(tmp, dest)
                    except FileExistsError:
                        pass
                finally:
                    tmp.unlink(missing_ok=True)
            if check_file(dest) == expected:
                self.db.execute("UPDATE tracks SET draft='' WHERE code=?", (code,))

    def review(self, code, action, path=None):
        row, draft, _ = self.raw(code)
        if not row:
            raise ValueError("Unknown track ID")
        track = Track(code, row["title"], (), self.artist)
        if action == "attach":
            self.save(track, Decision("matched", "user_attached", "local"), read_text_file(path))
        elif action == "reject":
            self.save(track, Decision("rejected", "user_rejected", row["source"], row["url"]))
        elif action == "approve":
            if not self.state(code)["can_approve"]:
                raise ValueError("No reviewable text. Use --attach ID FILE.")
            local = bool(check_file(self.folder / track.filename))
            meta = row.get("candidate") or row
            decision = Decision("matched", "user_approved", "local" if local else meta["source"],
                                "" if local else meta["url"])
            self.save(track, decision, "" if local else draft, accept_local=local)
        else:
            raise ValueError("Unknown review action")

    def _rows(self):
        return [self.state(code) for code, in self.db.execute("SELECT code FROM tracks ORDER BY code")]

    @staticmethod
    def _snapshot(rows):
        fields = ("outcome", "reason", "file_state", "source", "url", "candidate")
        return {row["code"]: {key: row.get(key) for key in fields} for row in rows}

    def report(self, *, advance=False):
        # Only a completed catalog operation advances the comparison. Save it
        # before writing exports so rebuilding a locked report keeps the diff.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE" if advance else "BEGIN")
            rows = self._rows()
            current = self._snapshot(rows)
            previous = json.loads(self.db.execute(
                "SELECT payload FROM report_snapshots WHERE slot=?", (int(advance),)
            ).fetchone()[0])
            if advance:
                self.db.executemany("UPDATE report_snapshots SET payload=? WHERE slot=?",
                                    [(json.dumps(previous), 0), (json.dumps(current), 1)])
        for row in rows:
            code = row["code"]
            before = previous.get(code)
            row["changed"] = before != current[code]
            row["previous_outcome"] = before["outcome"] if before else ""
            row["previous_reason"] = before["reason"] if before else ""
            row["previous_file_state"] = before["file_state"] if before else ""
        return dict(schema_version=SCHEMA_VERSION, artist=self.artist, tracks=rows)

