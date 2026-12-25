"""SQLite storage. One connection per thread, WAL mode, a single write lock."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import unicodedata
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS roots (id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL);

CREATE TABLE IF NOT EXISTS artists (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, norm TEXT UNIQUE NOT NULL, sort TEXT NOT NULL,
  mbid TEXT, kind TEXT, begin TEXT, end TEXT, area TEXT, genres TEXT,
  bio TEXT, bio_url TEXT, image TEXT, image_credit TEXT,
  enrich_state TEXT, enriched_at REAL);
CREATE INDEX IF NOT EXISTS artists_mbid ON artists(mbid);

CREATE TABLE IF NOT EXISTS albums (
  id INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL, title TEXT NOT NULL, norm TEXT NOT NULL,
  artist_id INTEGER NOT NULL REFERENCES artists(id), dir TEXT NOT NULL,
  date TEXT, original_date TEXT, genre TEXT, label TEXT, kind TEXT,
  cover TEXT, cover_source TEXT, color TEXT,
  mb_release TEXT, mb_group TEXT, about TEXT, about_url TEXT,
  added_at REAL NOT NULL, enrich_state TEXT, enriched_at REAL);
CREATE INDEX IF NOT EXISTS albums_artist ON albums(artist_id);

CREATE TABLE IF NOT EXISTS tracks (
  id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, root_id INTEGER NOT NULL,
  size INTEGER, mtime REAL, missing INTEGER NOT NULL DEFAULT 0,
  title TEXT NOT NULL, norm TEXT NOT NULL, artist TEXT NOT NULL, artist_id INTEGER,
  album_id INTEGER, album_dir TEXT, album_tag TEXT, albumartist_tag TEXT,
  disc INTEGER, track INTEGER, duration REAL, rate INTEGER, bits INTEGER, channels INTEGER,
  codec TEXT, bitrate INTEGER, date TEXT, original_date TEXT, genre TEXT, composer TEXT,
  label TEXT, mb_recording TEXT, mb_release TEXT, mb_artist TEXT, mb_albumartist TEXT,
  work_id TEXT, is_cover INTEGER, added_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS tracks_album ON tracks(album_id);
CREATE INDEX IF NOT EXISTS tracks_artist ON tracks(artist_id);
CREATE INDEX IF NOT EXISTS tracks_norm ON tracks(norm);
CREATE INDEX IF NOT EXISTS tracks_work ON tracks(work_id);
CREATE INDEX IF NOT EXISTS tracks_dir ON tracks(album_dir);

-- Who belongs to which band, whether or not either is in the library.
CREATE TABLE IF NOT EXISTS members (
  band_mbid TEXT, band TEXT, person_mbid TEXT, person TEXT,
  roles TEXT, begin TEXT, end TEXT, PRIMARY KEY (band_mbid, person_mbid));
CREATE INDEX IF NOT EXISTS members_person ON members(person_mbid);
CREATE TABLE IF NOT EXISTS people (mbid TEXT PRIMARY KEY, name TEXT, fetched_at REAL);

-- Fingerprints of lyrics (never the words), to tell versions of a song from namesakes. See songs.py.
CREATE TABLE IF NOT EXISTS lyrics (
  artist TEXT, song TEXT, print TEXT, source TEXT, fetched_at REAL, PRIMARY KEY (artist, song));

-- Performer and production credits per track.
CREATE TABLE IF NOT EXISTS credits (
  track_id INTEGER, person_mbid TEXT, person TEXT, role TEXT, kind TEXT,
  PRIMARY KEY (track_id, person_mbid, role));
CREATE INDEX IF NOT EXISTS credits_person ON credits(person_mbid);

-- People and studios, and what they did on each album. `local` marks a bare name that
-- nothing identifies, which therefore belongs to one album only.
CREATE TABLE IF NOT EXISTS who (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, mbid TEXT, page TEXT, local TEXT,
  note TEXT, about TEXT, about_url TEXT, image TEXT, begin TEXT, end TEXT, area TEXT, fetched_at REAL,
  UNIQUE (kind, mbid), UNIQUE (kind, page), UNIQUE (kind, local));
CREATE TABLE IF NOT EXISTS album_who (
  album_id INTEGER NOT NULL REFERENCES albums(id) ON DELETE CASCADE, who_id INTEGER NOT NULL, kind TEXT NOT NULL,
  role TEXT, songs INTEGER, source TEXT, PRIMARY KEY (album_id, who_id, kind));
CREATE INDEX IF NOT EXISTS album_who_who ON album_who(who_id);
CREATE TABLE IF NOT EXISTS works (
  mbid TEXT PRIMARY KEY, title TEXT, writers TEXT, versions TEXT, fetched_at REAL);

CREATE TABLE IF NOT EXISTS playlists (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS playlist_items (
  id INTEGER PRIMARY KEY, playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
  track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE, pos INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS pli ON playlist_items(playlist_id, pos);
CREATE TABLE IF NOT EXISTS plays (track_id INTEGER NOT NULL, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS plays_at ON plays(at);

CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(
  kind UNINDEXED, ref UNINDEXED, name, context, tokenize='unicode61 remove_diacritics 2',
  prefix='1 2 3');
"""


def norm(text: str) -> str:
    """Comparable form of a name: no case, accents or punctuation."""
    t = unicodedata.normalize("NFKD", text).casefold()
    t = "".join(c for c in t if not unicodedata.combining(c)).replace("&", " and ")
    t = re.sub(r"['’`.]", "", t)
    out = re.sub(r"[\W_]+", " ", t).strip()
    return out or text.strip().casefold()


def norm_artist(name: str) -> str:
    n = norm(name)
    return n[4:] if n.startswith("the ") and len(n) > 4 else n


_VERSION = re.compile(
    r"\b(live|remaster(ed)?|demo|mono|stereo|mix|remix|edit|version|acoustic|take|session|bonus|"
    r"feat|ft|featuring|with|unplugged|reprise|alternate|instrumental|single|deluxe|outtake)\b", re.I)


def norm_song(title: str) -> str:
    """Song title without version notes, for finding other recordings of it."""
    t = re.sub(r"[(\[]([^)\]]*)[)\]]", lambda m: "" if _VERSION.search(m[1]) else m[0], title)
    head, sep, tail = t.partition(" - ")
    if sep and _VERSION.search(tail):
        t = head
    t = re.sub(r"\s(feat\.?|ft\.?|featuring)\s.*$", "", t, flags=re.I)
    return norm(t) or norm(title)


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._local = threading.local()
        self._write = threading.RLock()
        with self.write() as c:
            c.executescript(SCHEMA)
        self._migrate()

    def _migrate(self):
        """Add columns introduced after 1.0."""
        with self.write() as c:
            for table, column in (
                ("artists", "links TEXT"),  # JSON: where to support them, see support.py
                ("artists", "links_at REAL"),
                ("artists", "own_link TEXT"),  # the same, given by the listener
                ("albums", "stack INTEGER"),  # see stacks.py
                ("albums", "preferred INTEGER"),  # chosen by the listener to stand for its stack
                ("albums", "apart INTEGER"),  # kept out of any stack by the listener
                ("tracks", "guessed INTEGER NOT NULL DEFAULT 0"),  # bits: 1 title, 2 artist, 4 album
                ("albums", "identified TEXT"),  # how: tags, disc, lengths, name or manual
                ("albums", "recorded TEXT"),
                ("albums", "story TEXT"),  # JSON: sections of the Wikipedia article
            ):
                have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
                if column.split()[0] not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
                    if column == "story TEXT":  # look known albums up again for studios and credits
                        c.execute("UPDATE albums SET enrich_state=NULL WHERE enrich_state='done'")

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA cache_size=-32000")
            self._local.conn = c
        return c

    @contextmanager
    def write(self):
        with self._write:
            c = self.conn
            if c.in_transaction:  # nested
                yield c
                return
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise
            if c.in_transaction:
                c.execute("COMMIT")

    def all(self, sql: str, *args) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, args)]

    def one(self, sql: str, *args) -> dict | None:
        r = self.conn.execute(sql, args).fetchone()
        return dict(r) if r else None

    def value(self, sql: str, *args):
        r = self.conn.execute(sql, args).fetchone()
        return r[0] if r else None

    def get(self, key: str, default=None):
        v = self.value("SELECT value FROM settings WHERE key=?", key)
        return default if v is None else json.loads(v)

    def set(self, key: str, value) -> None:
        with self.write() as c:
            c.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE "
                      "SET value=excluded.value", (key, json.dumps(value)))
