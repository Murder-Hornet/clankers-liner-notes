"""Copies of the same album: another format, a remaster, a deluxe edition. They are shown as
one album with a choice of versions.

A matching title is not enough (box sets name ten records alike, and Weezer has six albums
called Weezer), so copies must also have their songs in common. Every album's `stack` holds the
id of the version that stands for all of them; for an album without other copies, its own."""

from __future__ import annotations

import re
import threading
from collections import defaultdict

from .db import Database, norm, norm_song

_BRACKETS = re.compile(r"[(\[{]([^)\]}]*)[)\]}]?")
# Other recordings rather than other editions: these words stay part of the title.
_DIFFERENT = re.compile(r"\b(live|demos?|acoustic|remix(ed|es)?|instrumentals?|karaoke|taylor.?s|re-?record(ed|ings?)|unplugged|sessions?)\b", re.I)
_EDITION = re.compile(r"\b(re-?master(ed)?|deluxe|expanded|anniversary|edition|mono|stereo|mfsl|mofi|dcc|sacd|shm|hdcd|dsd|hdtracks|"
                      r"hi-?res|vinyl|bonus|24.?bit)\b", re.I)
_DISC = re.compile(r"\b(?:disc|disk|cd)\s*\.?\s*(\d+|one|two|three|four|five|six)\b", re.I)
_WORDS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6"}
_lock = threading.Lock()


def plain_title(title: str) -> str:
    """The title without notes about the edition."""
    t = _BRACKETS.sub(lambda m: m[0] if _DIFFERENT.search(m[1]) else " ", title)
    head, sep, tail = t.rpartition(" - ")
    if sep and _EDITION.search(tail) and not _DIFFERENT.search(tail):
        t = head
    out = norm(t)
    return out if re.search(r"\w", out) else norm(title)


def _disc(al: dict) -> str | None:
    """Which disc of a set this is, if it is only one of them."""
    m = _DISC.search(al["title"]) or _DISC.search(al["dir"].rsplit("/", 1)[-1])
    if m:
        return _WORDS.get(m[1].lower(), m[1].lstrip("0"))
    discs = {t["disc"] or 1 for t in al["tracks"]}
    return str(*discs) if len(discs) == 1 and discs != {1} else None


def _shared(a: dict, b: dict) -> float:
    """How much of the shorter album is on the other one too, from 0 to 1."""
    if len(a["tracks"]) > len(b["tracks"]):
        a, b = b, a
    lengths = defaultdict(list)
    for t in b["tracks"]:
        lengths[t["song"]].append(t["duration"] or 0)
    same = 0
    for t in a["tracks"]:
        d = t["duration"] or 0
        near = [x for x in lengths[t["song"]] if abs(x - d) <= max(12, 0.2 * max(x, d))]
        if near:
            lengths[t["song"]].remove(near[0])
            same += 1
    if len(a["tracks"]) == len(b["tracks"]) > 3:  # files without proper names: go by the lengths
        gaps = [abs((x["duration"] or 0) - (y["duration"] or 0)) for x, y in zip(a["tracks"], b["tracks"])]
        same = max(same, sum(g < 2.5 for g in gaps) if sum(gaps) / len(gaps) < 2.5 else 0)
    return same / len(a["tracks"])


def alike(a: dict, b: dict) -> bool:
    """Are these two versions of one album? Both are known to be by the same artist, or to be the
    same release to MusicBrainz."""
    da, db_ = _disc(a), _disc(b)
    if da and db_ and da != db_:
        return False
    small, large = sorted((len(a["tracks"]), len(b["tracks"])))
    if a["plain"] == b["plain"] or (a["mb_group"] and a["mb_group"] == b["mb_group"]):
        return _shared(a, b) >= 0.6
    # Titled differently, but song for song the same record.
    return small >= 5 and small >= 0.9 * large and _shared(a, b) >= 0.9


def _rank(al: dict, longest: int) -> tuple:
    """The version to show first: whole, then the best sound that plays without conversion."""
    codecs = {t["codec"] for t in al["tracks"]}
    bits, rate = max(t["bits"] or 0 for t in al["tracks"]), max(t["rate"] or 0 for t in al["tracks"])
    kind = 0 if "MP3" in codecs else 2 if "DSD" in codecs else 3 if bits > 16 or rate > 48000 else 1
    surround = max(t["channels"] or 2 for t in al["tracks"]) > 2
    return (al["preferred"] or 0, len(al["tracks"]) * 2 >= longest, not surround, kind, bits, rate, len(al["tracks"]), -al["id"])


def find(albums: list[dict]) -> dict[int, int]:
    """For each album id, the id of the version that stands for it."""
    parent = {a["id"]: a["id"] for a in albums}

    def top(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    near = defaultdict(list)
    for a in albums:
        if a["apart"] or not a["tracks"] or a["title"] == "Loose tracks":
            continue
        a["plain"] = plain_title(a["title"])
        near["artist", a["artist_id"]].append(a)
        if a["mb_group"]:
            near["group", a["mb_group"]].append(a)
    for group in near.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if top(a["id"]) != top(b["id"]) and alike(a, b):
                    parent[top(a["id"])] = top(b["id"])
    sets = defaultdict(list)
    for a in albums:
        sets[top(a["id"])].append(a)
    out = {}
    for versions in sets.values():
        longest = max(len(a["tracks"]) for a in versions)
        first = max(versions, key=lambda a: _rank(a, longest))["id"] if len(versions) > 1 else versions[0]["id"]
        out.update((a["id"], first) for a in versions)
    return out


def refresh(db: Database):
    """Work out all stacks again. Cheap enough to do after every change to an album."""
    with _lock:
        albums = {a["id"]: {**a, "tracks": []} for a in db.all(
            "SELECT id, title, artist_id, dir, mb_group, apart, preferred, stack FROM albums")}
        for t in db.all("SELECT album_id, title, disc, duration, codec, bits, rate, channels FROM tracks "
                        "WHERE missing=0 AND album_id IS NOT NULL ORDER BY coalesce(disc,1), coalesce(track,9999), path"):
            if t["album_id"] in albums:
                albums[t["album_id"]]["tracks"].append({**t, "song": norm_song(t["title"])})
        changed = [(s, i) for i, s in find(list(albums.values())).items() if albums[i]["stack"] != s]
        if changed:
            with db.write() as c:
                c.executemany("UPDATE albums SET stack=? WHERE id=?", changed)


def members(db: Database, album_id: int) -> list[int]:
    return [r["id"] for r in db.all("SELECT id FROM albums WHERE stack=(SELECT stack FROM albums WHERE id=?) AND EXISTS "
                                    "(SELECT 1 FROM tracks t WHERE t.album_id=albums.id AND t.missing=0)", album_id)]


def prefer(db: Database, album_id: int):
    """The listener wants this version to stand for the album."""
    with db.write() as c:
        c.executemany("UPDATE albums SET preferred=? WHERE id=?", [(1 if i == album_id else None, i) for i in members(db, album_id)])
    refresh(db)


def set_apart(db: Database, album_id: int, apart: bool):
    """Show this copy as an album of its own, or let it join its stack again."""
    with db.write() as c:
        c.execute("UPDATE albums SET apart=?, preferred=NULL WHERE id=?", (1 if apart else None, album_id))
    refresh(db)


def one_each(rows: list[dict]) -> list[dict]:
    """Albums (with their `stack`) in the same order, each once: as its main version if that is there."""
    main = {r["stack"]: r for r in rows if r["id"] == r["stack"]}
    out = {}
    for r in rows:
        out.setdefault(r["stack"], main.get(r["stack"], r))
    return list(out.values())
