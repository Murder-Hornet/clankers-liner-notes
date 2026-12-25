"""Carry everything looked up online to another server, so it need not be fetched again.

The export is a zip with one JSON file and the downloaded pictures. Albums are recognised on
the other side by their files (name and size), or by track count and lengths, so the music may
live in a different folder. No folder names, playlists or settings are included.
"""

from __future__ import annotations

import json
import re
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from . import __version__, credits
from .art import ArtStore
from .db import Database, norm, norm_song

APP, FORMAT = "clankers-liner-notes", 1
ALBUM = ("title", "date", "original_date", "genre", "label", "kind", "mb_release", "mb_group", "about", "about_url",
         "recorded", "story", "identified", "enrich_state", "enriched_at", "color")
ARTIST = ("name", "norm", "mbid", "kind", "begin", "end", "area", "genres", "bio", "bio_url", "image", "image_credit",
          "enrich_state", "enriched_at", "links", "links_at", "own_link")
WHO = ("id", "kind", "name", "mbid", "page", "note", "about", "about_url", "image", "begin", "end", "area", "fetched_at")
TABLES = {"members": ("band_mbid", "band", "person_mbid", "person", "roles", "begin", "end"),
          "people": ("mbid", "name", "fetched_at"), "works": ("mbid", "title", "writers", "versions", "fetched_at"),
          "lyrics": ("artist", "song", "print", "source", "fetched_at")}
KEY = re.compile(r"[0-9a-f]{40}")


def _file(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def _pick(row, names) -> dict:
    return {k: row[k] for k in names if row[k] is not None}


def _tracks(db: Database) -> dict[int, list[dict]]:
    out = defaultdict(list)
    for t in db.all("SELECT id, album_id, path, size, duration, disc, track, title, artist, artist_id, guessed, mb_recording,"
                    " work_id, is_cover FROM tracks WHERE missing=0 AND album_id IS NOT NULL "
                    "ORDER BY album_id, coalesce(disc,1), coalesce(track,9999), path"):
        out[t["album_id"]].append(t)
    return out


def export(db: Database, art: ArtStore, target: Path) -> dict:
    """Write the export to `target` and say how much is in it."""
    tracks, did, by = _tracks(db), defaultdict(list), defaultdict(list)
    for r in db.all("SELECT * FROM credits"):
        did[r["track_id"]].append([r["person_mbid"], r["person"], r["role"], r["kind"]])
    for r in db.all("SELECT * FROM album_who"):
        by[r["album_id"]].append([r["who_id"], r["kind"], r["role"], r["songs"], r["source"]])
    pictures, albums = set(), []
    for al in db.all("SELECT al.*, ar.name AS artist, ar.mbid AS artist_mbid FROM albums al JOIN artists ar "
                     "ON ar.id=al.artist_id WHERE al.enrich_state IN ('done','nomatch')"):
        if not tracks[al["id"]]:
            continue
        a = _pick(al, (*ALBUM, "artist", "artist_mbid"))
        if al["cover"] and al["cover_source"] == "online":
            a["cover"] = al["cover"]
            pictures.add(al["cover"])
        a["who"] = by[al["id"]]
        a["tracks"] = [{"file": _file(t["path"]), "credits": did[t["id"]], **_pick(t, (
            "size", "duration", "title", "artist", "mb_recording", "work_id", "is_cover"))} for t in tracks[al["id"]]]
        albums.append(a)
    artists = [_pick(r, ARTIST) for r in db.all("SELECT * FROM artists WHERE enrich_state IN ('done','nomatch')")]
    used = {w[0] for a in albums for w in a["who"]}
    who = [_pick(r, WHO) for r in db.all("SELECT * FROM who") if r["id"] in used]
    pictures |= {r["image"] for r in (*artists, *who) if r.get("image")}
    data = {"app": APP, "format": FORMAT, "version": __version__, "albums": albums, "artists": artists, "who": who,
            **{t: [_pick(r, names) for r in db.all(f"SELECT * FROM {t}")] for t, names in TABLES.items()}}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as z:
        z.writestr("metadata.json", json.dumps(data, ensure_ascii=False, separators=(",", ":")), zipfile.ZIP_DEFLATED)
        for key in sorted(pictures):
            p = art.root / "original" / key
            if KEY.fullmatch(key) and p.exists():
                z.write(p, f"art/{key}")
    return {"albums": len(albums), "artists": len(artists)}


def _checked(value, depth=0):
    """The file may come from anywhere: plain values only, and links only to web pages."""
    if isinstance(value, dict) and depth < 10:
        return {str(k): v for k, x in value.items() if (v := _checked(x, depth + 1)) is not None and not (
            str(k).endswith("url") and not re.match(r"https?://", str(v)))}
    if isinstance(value, list) and depth < 10:
        return [_checked(x, depth + 1) for x in value]
    if isinstance(value, str):
        return value[:400_000]
    return value if value is None or isinstance(value, (int, float)) else None


def _read(z: zipfile.ZipFile) -> dict:
    info = z.getinfo("metadata.json")
    if info.file_size > 1 << 30:
        raise ValueError("That file is too large to be an export.")
    data = json.loads(z.read(info))
    if not isinstance(data, dict) or data.get("app") != APP:
        raise KeyError
    if data.get("format") != FORMAT:
        raise ValueError("That export was made by a newer version. Update this server first.")
    return _checked(data)


class _Matcher:
    """Finds the exported album that has the same music as one here."""

    def __init__(self, albums: list[dict]):
        self.files, self.counts = {}, defaultdict(list)
        for a in albums:
            self.files[self._names(a["tracks"])] = a
            self.counts[len(a["tracks"])].append(a)

    @staticmethod
    def _names(tracks):
        return frozenset(Counter((t["file"], t.get("size")) for t in tracks).items())

    def find(self, tracks: list[dict], title: str) -> dict | None:
        mine = [{**t, "file": _file(t["path"])} for t in tracks]
        if hit := self.files.get(self._names(mine)):
            return hit
        best = None
        for a in self.counts[len(mine)]:
            gaps = [abs((x["duration"] or 0) - (y.get("duration") or -99)) for x, y in zip(mine, a["tracks"])]
            if max(gaps) > 0.6 or (len(mine) < 4 and norm(a["title"]) != norm(title)):
                continue
            if best is None or sum(gaps) < best[0]:
                best = (sum(gaps), a)
        return best[1] if best else None


def load(db: Database, art: ArtStore, source: Path) -> dict:
    """Fill in what this library has not looked up yet. Existing results are kept."""
    try:
        with zipfile.ZipFile(source) as z:
            return _load(db, art, z, _read(z))
    except (zipfile.BadZipFile, KeyError, IndexError, AttributeError, TypeError, json.JSONDecodeError, RecursionError):
        raise ValueError("That is not an export from Clanker's Liner Notes, or it is damaged.") from None


def _load(db: Database, art: ArtStore, z: zipfile.ZipFile, data: dict) -> dict:
    from .scanner import Scanner
    inside = {n[4:]: n for n in z.namelist() if n.startswith("art/") and KEY.fullmatch(n[4:])}
    ready: dict[str, str | None] = {}

    def picture(key) -> str | None:
        if key not in ready:
            ready[key] = None
            if key in inside and z.getinfo(inside[key]).file_size < 40_000_000:
                got = art.add(z.read(inside[key]))
                ready[key] = got[0] if got else None
        return ready[key]

    with db.write() as c:
        for table, names in TABLES.items():
            c.executemany(f"INSERT OR IGNORE INTO {table} ({','.join(names)}) VALUES ({','.join('?' * len(names))})",
                          [[r.get(n) for n in names] for r in data.get(table, [])])
    who = {w["id"]: w for w in data["who"]}
    matcher, tracks = _Matcher(data["albums"]), _tracks(db)
    todo = db.all("SELECT * FROM albums WHERE enrich_state IS NULL OR enrich_state<>'done'")
    done = found = 0
    for al in todo:
        mine = tracks[al["id"]]
        a = mine and matcher.find(mine, al["title"])
        if not a:
            continue
        found += 1
        if a["enrich_state"] == "nomatch" and al["enrich_state"]:
            continue
        cover = picture(a["cover"]) if a.get("cover") else None
        if cover and al["cover"] and art.side(al["cover"]) >= art.side(cover):
            cover = None
        images = {w[0]: picture(who[w[0]]["image"]) for w in a["who"] if w[0] in who and who[w[0]].get("image")}
        with db.write() as c:
            _album(c, Scanner, al, a, mine, cover, who, images)
        done += 1
    people = 0
    by_id = {a["mbid"]: a for a in data["artists"] if a.get("mbid")}
    by_name = {a["norm"]: a for a in data["artists"]}
    for r in db.all("SELECT id, norm, mbid FROM artists WHERE enrich_state IS NULL OR enrich_state='error'"):
        a = by_id.get(r["mbid"]) if r["mbid"] else by_name.get(r["norm"])
        if not a:
            continue
        a = {**a, "image": picture(a["image"]) if a.get("image") else None}
        names = [n for n in ARTIST if n not in ("name", "norm")]
        with db.write() as c:
            c.execute(f"UPDATE artists SET {','.join(f'{n}=coalesce(?,{n})' for n in names)} WHERE id=?",
                      (*(a.get(n) for n in names), r["id"]))
        people += 1
    return {"albums": done, "artists": people, "known": len(data["albums"]), "already": found - done,
            "left": len(todo) - found}


def _album(c, scanner, al: dict, a: dict, mine: list[dict], cover, who: dict, images: dict):
    chosen = a.get("identified") == "manual"
    # Names that came from real tags stay, exactly as they do when looking an album up.
    if a["enrich_state"] == "done" and (chosen or all(t["guessed"] & 4 for t in mine)):
        c.execute("UPDATE albums SET title=?, norm=? WHERE id=?", (a["title"], norm(a["title"]), al["id"]))
    if a["enrich_state"] == "done" and a.get("artist") and (chosen or all(t["guessed"] & 2 for t in mine)):
        c.execute("UPDATE albums SET artist_id=? WHERE id=?",
                  (scanner._artist(c, a["artist"], a.get("artist_mbid")), al["id"]))
    keep = ("date", "original_date", "genre", "label")
    names = [n for n in ALBUM if n not in ("title", "color")]
    c.execute(f"UPDATE albums SET {','.join(f'{n}=coalesce({n},?)' if n in keep else f'{n}=?' for n in names)} WHERE id=?",
              (*(a.get(n) for n in names), al["id"]))
    if cover:
        c.execute("UPDATE albums SET cover=?, color=?, cover_source='online' WHERE id=?", (cover, a.get("color") or "", al["id"]))
    theirs = {(t["file"], t.get("size")): t for t in a["tracks"]}
    pairs = [theirs.get((_file(t["path"]), t["size"])) for t in mine]
    if not all(pairs):
        pairs = a["tracks"]
    for t, x in zip(mine, pairs):
        if chosen or t["guessed"] & 1:
            c.execute("UPDATE tracks SET title=?, norm=? WHERE id=?", (x["title"], norm_song(x["title"]), t["id"]))
        if x.get("artist") and (chosen or t["guessed"] & 2):
            c.execute("UPDATE tracks SET artist=?, artist_id=? WHERE id=?",
                      (x["artist"], scanner._artist(c, x["artist"]), t["id"]))
        c.execute("UPDATE tracks SET mb_recording=coalesce(mb_recording,?), work_id=?, is_cover=? WHERE id=?",
                  (x.get("mb_recording"), x.get("work_id"), x.get("is_cover"), t["id"]))
        c.execute("DELETE FROM credits WHERE track_id=?", (t["id"],))
        c.executemany("INSERT OR IGNORE INTO credits VALUES (?,?,?,?,?)", [(t["id"], *r) for r in x["credits"] if len(r) == 4])
    c.execute("DELETE FROM album_who WHERE album_id=?", (al["id"],))
    for ref, kind, role, songs, source in a["who"]:
        w = who.get(ref)
        if not w or kind not in credits.KINDS:
            continue
        i = credits.who_id(c, al["id"], w["kind"], w["name"], w.get("mbid"), w.get("page"), w.get("note"))
        if w.get("fetched_at"):
            c.execute("UPDATE who SET about=?, about_url=?, image=?, begin=?, end=?, area=?, fetched_at=? "
                      "WHERE id=? AND fetched_at IS NULL", (w.get("about"), w.get("about_url"), images.get(ref),
                      w.get("begin"), w.get("end"), w.get("area"), w["fetched_at"], i))
        c.execute("INSERT OR REPLACE INTO album_who VALUES (?,?,?,?,?,?)", (al["id"], i, kind, role, songs, source))
