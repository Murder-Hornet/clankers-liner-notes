"""Is it the same song? A shared title is not enough: the songwriters or the words have to agree.

Lyrics themselves are never kept, only a fingerprint: numbers standing for each run of three words,
enough to tell whether two songs share their words and useless for reading them.
"""

from __future__ import annotations

import json
import re
import zlib
from pathlib import Path

from . import parts
from .db import Database, norm

SAME, DIFFERENT = 0.3, 0.08  # share of the shorter lyric's word runs found in the other
MIN_RUNS = 20
# Names of movements and album furniture, which one composer uses many times over.
_GENERIC = re.compile(
    r"^(track \d+|(the )?(intro(duction)?|outro|interlude|prelude|overture|finale|medley|untitled|instrumental|jam|coda|"
    r"epilogue|prologue|allegro|adagio|andante|presto|largo|scherzo|menuet(to)?|rondo|aria|fugue|toccata|gigue|"
    r"sarabande|courante|allemande|sonata|etude|waltz|theme|(guitar|drum|bass|piano) solo)\b.*)$")
_NOBODY = {"traditional", "trad", "unknown", "various", "various artists", "anonymous", "public domain", "none", "n a"}


def fingerprint(text: str | None) -> list[int] | None:
    """Numbers for the word runs of a lyric, or None if there is too little to compare."""
    text = re.sub(r"\[[^\]\n]*\]|<\d[^>\n]*>", " ", text or "")  # [01:23.45] and [Chorus]
    words = norm(text).split()
    runs = {zlib.crc32(" ".join(words[i:i + 3]).encode()) for i in range(len(words) - 2)}
    return sorted(runs) if len(runs) >= MIN_RUNS else None


def likeness(a: list[int], b: list[int]) -> float:
    return len(set(a) & set(b)) / min(len(a), len(b))


def writer_names(row: dict) -> list[str]:
    """Songwriters as MusicBrainz lists them, or else as the file's composer tag does."""
    names = json.loads(row["writers"] or "[]") or re.split(r"[;,/|\n]|\s&\s|\sand\s", row["composer"] or "")
    return list({norm(x): x.strip() for x in names if x.strip() and norm(x) not in _NOBODY}.values())


def writers(row: dict) -> set[str]:
    return {norm(x) for x in writer_names(row)}


def _same_person(a: str, b: str) -> bool:
    x, y = a.split(), b.split()
    if x == y:
        return True
    if x[-1] != y[-1]:
        return False
    return len(x) == 1 or len(y) == 1 or x[0][0] == y[0][0] and (len(x[0]) == 1 or len(y[0]) == 1)


def reason(a: dict, b: dict) -> str | None:
    """Why two recordings are the same song: 'work', 'writers' or 'lyrics'. None when nothing shows that they are."""
    if a["work_id"] and a["work_id"] == b["work_id"]:
        return "work"
    if a["norm"] != b["norm"]:
        return None
    alike = likeness(json.loads(a["print"]), json.loads(b["print"])) if a["print"] and b["print"] else None
    if alike is not None and alike >= SAME:
        return "lyrics"
    if alike is not None and alike < DIFFERENT or _GENERIC.match(a["norm"]):
        return None
    return "writers" if any(_same_person(x, y) for x in writers(a) for y in writers(b)) else None


_ROW = """SELECT t.id, t.title, t.artist, t.artist_id, t.duration, t.is_cover, t.work_id, t.norm, t.composer,
  w.writers, l.print, l.song IS NOT NULL AS looked, ar.norm AS artist_norm,
  al.id AS album_id, al.title AS album, al.cover, coalesce(al.original_date, al.date) AS date
  FROM tracks t JOIN albums al ON al.id=t.album_id JOIN artists ar ON ar.id=t.artist_id
  LEFT JOIN works w ON w.mbid=t.work_id LEFT JOIN lyrics l ON l.artist=ar.norm AND l.song=t.norm
  WHERE t.missing=0 AND """
_INSIDE = ("writers", "print", "composer", "norm", "artist_norm", "looked")


def _near(db: Database, where: str, args) -> tuple[list[dict], list[dict]]:
    """Some recordings, and everything by others that shares a title or a work with them."""
    mine = db.all(_ROW + where, *args)
    others: dict[int, dict] = {}
    for column in ("norm", "work_id"):
        keys = sorted({r[column] for r in mine if r[column]})
        for i in range(0, len(keys), 400):
            part = keys[i:i + 400]
            others.update({r["id"]: r for r in db.all(_ROW + f"t.{column} IN ({','.join('?' * len(part))})", *part)})
    return mine, list(others.values())


def versions(db: Database, where: str, args, skip: set, limit: int) -> list[dict]:
    """Other artists' recordings of these songs, each with the title it is known by here."""
    mine, others = _near(db, where, args)
    by: dict[tuple, list[dict]] = {}
    for r in mine:
        by.setdefault(("n", r["norm"]), []).append(r)
        if r["work_id"]:
            by.setdefault(("w", r["work_id"]), []).append(r)
    out = []
    for o in others:
        if o["artist_id"] in skip:
            continue
        for m in (*by.get(("w", o["work_id"]), ()), *by.get(("n", o["norm"]), ())):
            if m["artist_id"] != o["artist_id"] and (why := reason(m, o)):
                out.append({**{k: v for k, v in o.items() if k not in _INSIDE},
                            "why": why, "mine": m["title"], "cover_here": m["is_cover"]})
                break
    out.sort(key=lambda r: (r["mine"], r["date"] or "9999", r["id"]))
    # A song on several copies of the same album counts once.
    stack = {r["id"]: r["stack"] for r in db.all("SELECT id, coalesce(stack, id) AS stack FROM albums")} if out else {}
    seen, once = set(), []
    for r in out:
        key = (r["mine"], r["artist_id"], stack.get(r["album_id"], r["id"]))
        if key not in seen:
            seen.add(key)
            once.append(r)
    return once[:limit]


def undecided(db: Database, track_id: int) -> list[int]:
    """Recordings whose words would settle whether they are the same song as this one, itself first."""
    mine, others = _near(db, "t.id=?", (track_id,))
    if not mine:
        return []
    me, seen, out = mine[0], set(), []
    for o in others:
        key = (o["artist_norm"], o["norm"])
        if o["artist_id"] == me["artist_id"] or o["norm"] != me["norm"] or key in seen or reason(me, o):
            continue
        seen.add(key)
        if not o["looked"]:
            out.append(o["id"])
    return ([] if me["looked"] or not seen else [me["id"]]) + (out if not me["looked"] or me["print"] else [])


def own_lyrics(path: str) -> str | None:
    """Lyrics that came with the music: an .lrc beside it, or in its tags."""
    if parts.split(path) or not Path(path).is_file():
        return None
    side = Path(path).with_suffix(".lrc")
    try:
        if side.is_file() and side.stat().st_size < 200_000:
            return side.read_text("utf-8", "replace")
        import mutagen
        f = mutagen.File(path)
    except (OSError, mutagen.MutagenError):
        return None
    for key, value in (f.tags.items() if f is not None and f.tags and hasattr(f.tags, "items") else ()):
        if key.startswith("USLT"):
            return value.text
        if key.lower().replace("_", "").replace(" ", "") in ("lyrics", "lyric", "unsyncedlyrics"):
            return "\n".join(map(str, value)) if isinstance(value, list) else str(value)
    return None
