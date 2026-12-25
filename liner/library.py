"""Read queries behind the browse, search and playlist screens."""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict

from . import stacks
from .connections import crew
from .db import Database

_ALBUM = """SELECT al.id, al.title, al.cover, al.color, ar.name AS artist, al.artist_id,
  coalesce(al.original_date, al.date) AS date, al.genre, al.added_at, al.norm AS title_sort,
  ar.sort AS artist_sort, coalesce(al.stack, al.id) AS stack, coalesce(v.versions, 1) AS versions, n.tracks, n.duration, n.codecs, n.rate, n.bits, n.channels
  FROM albums al JOIN artists ar ON ar.id=al.artist_id JOIN (
    SELECT album_id, count(*) AS tracks, sum(duration) AS duration, max(rate) AS rate,
      max(bits) AS bits, max(channels) AS channels, group_concat(DISTINCT codec) AS codecs
    FROM tracks WHERE missing=0 GROUP BY album_id) n ON n.album_id=al.id
  LEFT JOIN (SELECT stack AS s, count(*) AS versions FROM albums WHERE EXISTS (SELECT 1 FROM tracks t
    WHERE t.album_id=albums.id AND t.missing=0) GROUP BY stack) v ON v.s=al.stack WHERE 1"""


def _once(where: str) -> str:
    """One version of each album that meets the condition: the main one, or else the best that does."""
    return (f"SELECT id FROM (SELECT id, row_number() OVER (PARTITION BY stack ORDER BY id<>stack, bits DESC, rate DESC, id)"
            f" AS nth FROM ({_ALBUM}{where})) WHERE nth=1")


_TRACK = """SELECT t.id, t.title, t.artist, t.artist_id, t.album_id, al.title AS album, al.cover,
  t.duration, t.disc, t.track, t.rate, t.bits, t.codec, t.bitrate, t.missing
  FROM tracks t LEFT JOIN albums al ON al.id=t.album_id"""
_DATE = "nullif(coalesce(al.original_date, al.date), '')"
# Album orders: the SQL, with {} for the direction, and the direction when none is asked for.
# Albums without a year or genre come last either way.
_SORTS = {
    "artist": (f"ar.sort {{}}, {_DATE}, al.norm", "ASC"),
    "title": ("al.norm {}, ar.sort", "ASC"),
    "year": (f"{_DATE} IS NULL, {_DATE} {{}}, al.norm", "DESC"),
    "added": ("al.added_at {0}, al.id {0}", "DESC"),
    "tracks": ("n.tracks {}, al.norm", "DESC"),
    "duration": ("n.duration {}, al.norm", "DESC"),
    "genre": ("nullif(al.genre, '') IS NULL, al.genre COLLATE NOCASE {}, ar.sort, al.norm", "ASC"),
    "quality": ("n.rate {0}, n.bits {0}, ar.sort, al.norm", "DESC"),
    "random": ("random()", "ASC")}

_SONG_DATE = "coalesce(nullif(al.original_date,''), nullif(al.date,''), nullif(t.original_date,''), nullif(t.date,''))"
_SONG_YEAR = f"CAST(substr({_SONG_DATE}, 1, 4) AS INTEGER)"
_SONG_GENRE = "coalesce(nullif(al.genre,''), t.genre)"
_SONG = _TRACK.replace(" t.missing\n", f""" t.missing, t.added_at,
  {_SONG_DATE} AS date, {_SONG_GENRE} AS genre\n""") + " LEFT JOIN artists ar ON ar.id=t.artist_id"
_IN_ALBUM = "al.norm, coalesce(t.disc,1), t.track, t.id"
_SONG_SORTS = {
    "title": ("t.norm {}, t.id", "ASC"),
    "artist": (f"coalesce(ar.sort, t.artist) {{}}, {_IN_ALBUM}", "ASC"),
    "album": ("al.norm IS NULL, al.norm {}, t.album_id, coalesce(t.disc,1), t.track, t.id", "ASC"),
    "year": (f"{_SONG_DATE} IS NULL, {_SONG_DATE} {{}}, {_IN_ALBUM}", "DESC"),
    "duration": ("t.duration {}, t.norm, t.id", "DESC"),
    "genre": (f"{_SONG_GENRE} IS NULL, {_SONG_GENRE} COLLATE NOCASE {{}}, ar.sort, {_IN_ALBUM}", "ASC"),
    "quality": (f"t.codec<>'MP3' {{0}}, t.rate {{0}}, t.bits {{0}}, t.bitrate {{0}}, t.codec, ar.sort, {_IN_ALBUM}", "DESC"),
    "added": (f"t.added_at {{}}, {_IN_ALBUM}", "DESC")}


def _number(text) -> float | None:
    try:
        return float(text or "")
    except ValueError:
        return None


class Library:
    def __init__(self, db: Database):
        self.db = db

    def home(self) -> dict:
        db = self.db
        return {
            "recent": stacks.one_each(db.all(_ALBUM + " AND al.id IN (SELECT t.album_id FROM plays p JOIN tracks t "
                             "ON t.id=p.track_id) ORDER BY (SELECT max(p.at) FROM plays p JOIN tracks"
                             " t ON t.id=p.track_id WHERE t.album_id=al.id) DESC LIMIT 36"))[:12],
            "added": stacks.one_each(db.all(_ALBUM + " ORDER BY al.added_at DESC, al.id DESC LIMIT 54"))[:18],
            "random": db.all(_ALBUM + f" AND al.id IN ({_once('')}) ORDER BY random() LIMIT 12"),
            "counts": self.counts(),
        }

    def counts(self) -> dict:
        return self.db.one("""SELECT count(*) AS tracks,
            (SELECT count(DISTINCT coalesce(al.stack, al.id)) FROM albums al JOIN tracks x ON x.album_id=al.id WHERE x.missing=0) AS albums,
            count(DISTINCT artist_id) AS artists, coalesce(sum(duration),0) AS seconds,
            (SELECT coalesce(sum(s),0) FROM (SELECT max(size) AS s FROM tracks WHERE missing=0
                GROUP BY CASE WHEN path GLOB '*#*:*-*' THEN album_dir||'/'||size||'/'||mtime ELSE path END)) AS bytes
            FROM tracks WHERE missing=0""")

    @staticmethod
    def _album_filter(f) -> tuple[str, list]:
        """More of the WHERE clause, from the Albums page's address."""
        sql, args = "", []
        words = re.findall(r"\w+", f.get("q") or "", re.UNICODE)
        if words:
            sql += " AND al.id IN (SELECT ref FROM search WHERE search MATCH ? AND kind='album')"
            args.append(" ".join(f'"{w}"*' for w in words))
        if f.get("format"):
            sql += " AND instr(','||n.codecs||',', ','||?||',')>0"
            args.append(f["format"])
        sql += {"hires": " AND n.codecs<>'MP3' AND (n.bits>16 OR n.rate>48000)",
                "cd": " AND instr(n.codecs,'MP3')=0 AND n.bits<=16 AND n.rate<=48000",
                "lossy": " AND instr(n.codecs,'MP3')>0"}.get(f.get("quality"), "")
        if f.get("genre"):
            sql += " AND (', '||al.genre||',') LIKE ? ESCAPE '\\'"
            args.append("%, " + re.sub(r"([%_\\])", r"\\\1", f["genre"]) + ",%")
        year = f"CAST(substr({_DATE}, 1, 4) AS INTEGER)"
        for key, test in (("from", f"{year}>=?"), ("to", f"{year}<=?"),
                          ("longer", "n.duration>=?"), ("shorter", "n.duration<?")):
            if (n := _number(f.get(key))) is not None:
                sql += f" AND {test}"
                args.append(n)
        return sql, args

    def albums_total(self, filters) -> dict:
        where, args = self._album_filter(filters)
        return self.db.one(f"SELECT count(*) AS albums, coalesce(sum(duration),0) AS seconds FROM ({_ALBUM} AND al.id IN ({_once(where)}))", *args)

    def albums(self, sort="artist", offset=0, limit=120, direction=None, filters=None) -> list[dict]:
        where, args = self._album_filter(filters or {})
        sql = f"{_ALBUM} AND al.id IN ({_once(where)})"
        order, usual = _SORTS.get(sort, _SORTS["artist"])
        order = order.format({"asc": "ASC", "desc": "DESC"}.get(direction, usual))
        return self.db.all(sql + f" ORDER BY {order} LIMIT ? OFFSET ?",
                           *args, limit, offset)

    def genres(self) -> list[dict]:
        n: dict[str, set] = defaultdict(set)
        for r in self.db.all("SELECT genre, coalesce(stack, id) AS stack FROM albums al WHERE genre IS NOT NULL AND EXISTS "
                             "(SELECT 1 FROM tracks t WHERE t.album_id=al.id AND t.missing=0)"):
            for g in r["genre"].split(", "):
                n[g].add(r["stack"])
        return [{"name": g, "count": len(c)} for g, c in sorted(n.items(), key=lambda x: (-len(x[1]), x[0]))]

    def album(self, album_id: int) -> dict | None:
        al = self.db.one("""SELECT al.*, ar.name AS artist, coalesce(al.original_date, al.date)
            AS released FROM albums al JOIN artists ar ON ar.id=al.artist_id WHERE al.id=?""", album_id)
        if not al:
            return None
        al["tracks"] = self.db.all(
            _TRACK + " WHERE t.album_id=? AND t.missing=0 ORDER BY coalesce(t.disc,1), "
            "coalesce(t.track,9999), t.path", album_id)
        al["stack"] = al["stack"] or album_id
        al["versions"] = self.versions(album_id)
        al["more"] = self.db.all(f"{_ALBUM} AND al.id IN ({_once(' AND al.artist_id=? AND coalesce(al.stack, al.id)<>?')}) ORDER BY date",
                                 al["artist_id"], al["stack"]) if al["artist"] != "Various Artists" else []
        al["credits"] = crew(self.db, album_id)
        al["story"] = json.loads(al["story"] or "[]")
        return al

    def versions(self, album_id: int) -> list[dict]:
        """All copies of this album, the main one first, or nothing if there is just one."""
        ids = stacks.members(self.db, album_id)
        if len(ids) < 2:
            return []
        rows = self.db.all(_ALBUM.replace("al.genre,", "al.genre, al.label, al.dir, al.date AS released,", 1) +
                           f" AND al.id IN ({','.join('?' * len(ids))}) ORDER BY al.id<>al.stack, n.tracks*2<max(n.tracks) OVER (), "
                           "instr(n.codecs,'DSD')>0, n.bits DESC, n.rate DESC, n.tracks DESC, al.id", *ids)
        for r in rows:
            r["dir"] = r["dir"].rsplit("/", 1)[-1]
        return rows

    def artists(self) -> list[dict]:
        records = defaultdict(list)  # each artist's albums, oldest first
        for r in self.db.all("""SELECT DISTINCT t.a, al.id, al.title, al.cover, coalesce(al.stack, al.id) AS stack, coalesce(al.original_date, al.date, '9999') AS y
            FROM albums al JOIN (SELECT artist_id AS a, album_id FROM tracks WHERE missing=0 UNION
              SELECT x.artist_id, x.id FROM albums x JOIN tracks t ON t.album_id=x.id WHERE t.missing=0) t
            ON t.album_id=al.id ORDER BY y, al.title"""):
            records[r["a"]].append({"id": r["id"], "title": r["title"], "cover": r["cover"], "stack": r["stack"]})
        rows = self.db.all("""SELECT ar.id, ar.name, ar.sort, ar.genres,
            coalesce(ar.image, (SELECT cover FROM albums al WHERE al.artist_id=ar.id
              AND cover IS NOT NULL LIMIT 1)) AS image,
            count(DISTINCT t.album_id) AS albums, count(*) AS tracks,
            sum(t.duration) AS duration
            FROM artists ar JOIN (
              SELECT artist_id AS a, id, album_id, duration FROM tracks WHERE missing=0 UNION
              SELECT al.artist_id, t.id, t.album_id, t.duration FROM tracks t JOIN albums al ON al.id=t.album_id
              WHERE t.missing=0) t ON t.a=ar.id
            GROUP BY ar.id ORDER BY ar.sort""")
        for r in rows:
            r["records"] = stacks.one_each(records[r["id"]])
            r["albums"] = len(r["records"])
        return rows

    def artist(self, artist_id: int) -> dict | None:
        ar = self.db.one("SELECT * FROM artists WHERE id=?", artist_id)
        if not ar:
            return None
        ar["albums"] = self.db.all(f"{_ALBUM} AND al.id IN ({_once(' AND al.artist_id=?')}) ORDER BY date", artist_id)
        ar["appears_on"] = self.db.all(
            f"{_ALBUM} AND al.id IN ({_once(' AND al.artist_id<>? AND al.id IN (SELECT album_id FROM tracks WHERE artist_id=? AND missing=0)')}) "
            "ORDER BY date", artist_id, artist_id)
        ar["top"] = self.db.all(
            _TRACK + " LEFT JOIN plays p ON p.track_id=t.id WHERE t.artist_id=? AND t.missing=0 "
            "GROUP BY t.id HAVING count(p.at)>0 ORDER BY count(p.at) DESC LIMIT 5", artist_id)
        ar["members"] = self.db.all(
            """SELECT m.person AS name, m.roles, m.begin, m.end, a.id AS artist_id FROM members m
            LEFT JOIN artists a ON a.mbid=m.person_mbid WHERE m.band_mbid=?
            ORDER BY m.end IS NOT NULL, m.begin""", ar["mbid"]) if ar["mbid"] else []
        ar["bands"] = self.db.all(
            """SELECT m.band AS name, m.roles, m.begin, m.end, a.id AS artist_id FROM members m
            LEFT JOIN artists a ON a.mbid=m.band_mbid WHERE m.person_mbid=? ORDER BY m.begin""",
            ar["mbid"]) if ar["mbid"] else []
        return ar

    @staticmethod
    def _song_filter(f) -> tuple[str, list]:
        """The WHERE clause for the Songs page. `f` holds text from the page's address."""
        sql, args = " WHERE t.missing=0", []

        words = re.findall(r"\w+", f.get("q") or "", re.UNICODE)
        if words:
            sql += " AND t.id IN (SELECT ref FROM search WHERE search MATCH ? AND kind='track')"
            args.append(" ".join(f'"{w}"*' for w in words))
        if f.get("format"):
            sql += " AND t.codec=?"
            args.append(f["format"])
        sql += {"hires": " AND t.codec<>'MP3' AND (t.bits>16 OR t.rate>48000)",
                "cd": " AND t.codec<>'MP3' AND t.bits<=16 AND t.rate<=48000",
                "lossy": " AND t.codec='MP3'"}.get(f.get("quality"), "")
        if f.get("genre"):
            sql += f" AND (', '||{_SONG_GENRE}||',') LIKE ? ESCAPE '\\'"
            args.append("%, " + re.sub(r"([%_\\])", r"\\\1", f["genre"]) + ",%")
        for key, test in (("from", f"{_SONG_YEAR}>=?"), ("to", f"{_SONG_YEAR}<=?"),
                          ("longer", "t.duration>=?"), ("shorter", "t.duration<?")):
            if (n := _number(f.get(key))) is not None:
                sql += f" AND {test}"
                args.append(n)
        return sql, args

    @staticmethod
    def _song_order(sort, direction) -> str:
        order, usual = _SONG_SORTS.get(sort, _SONG_SORTS["title"])
        way = {"asc": "ASC", "desc": "DESC"}.get(direction, usual)
        return " ORDER BY " + order.format(way)

    def tracks(self, sort="title", offset=0, limit=200, direction=None, filters=None) -> list[dict]:
        where, args = self._song_filter(filters or {})
        return self.db.all(_SONG + where + self._song_order(sort, direction) + " LIMIT ? OFFSET ?",
                           *args, limit, offset)

    def tracks_total(self, filters) -> dict:
        where, args = self._song_filter(filters)
        return self.db.one("SELECT count(*) AS tracks, coalesce(sum(t.duration),0) AS seconds "
                           "FROM tracks t LEFT JOIN albums al ON al.id=t.album_id" + where, *args)

    def track_facets(self) -> dict:
        """What there is to filter songs by."""
        source = " FROM tracks t LEFT JOIN albums al ON al.id=t.album_id WHERE t.missing=0"
        genres = {g for r in self.db.all(f"SELECT DISTINCT {_SONG_GENRE} AS genre{source}")
                  for g in (r["genre"] or "").split(", ") if g}
        return {
            "formats": [r["codec"] for r in self.db.all(
                f"SELECT t.codec{source} AND t.codec IS NOT NULL GROUP BY t.codec ORDER BY count(*) DESC")],
            "genres": sorted(genres, key=str.casefold),
            **self.db.one(f"SELECT min({_SONG_YEAR}) AS first, max({_SONG_YEAR}) AS last{source} "
                          f"AND {_SONG_YEAR}>999")}

    def search(self, q: str) -> dict:
        words = re.findall(r"\w+", q, re.UNICODE)
        out = {"artists": [], "albums": [], "tracks": []}
        if not words:
            return out
        match = " ".join(f'"{w}"*' for w in words)
        limits = {"artist": 8, "album": 36, "track": 40}
        hits = {k: [r["ref"] for r in self.db.all(
            "SELECT ref FROM search WHERE search MATCH ? AND kind=? "
            "ORDER BY bm25(search, 0, 0, 10, 2) LIMIT ?", match, k, n)] for k, n in limits.items()}

        def load(sql, col, ids):
            if not ids:
                return []
            rows = {r["id"]: r for r in self.db.all(
                f"{sql} {col} IN ({','.join('?' * len(ids))})", *ids)}
            return [rows[i] for i in ids if i in rows]
        out["artists"] = load(
            "SELECT ar.id, ar.name, coalesce(ar.image, (SELECT cover FROM albums al WHERE "
            "al.artist_id=ar.id AND cover IS NOT NULL LIMIT 1)) AS image FROM artists ar WHERE",
            "ar.id", hits["artist"])
        out["albums"] = stacks.one_each(load(_ALBUM + " AND", "al.id", hits["album"]))[:12]
        out["tracks"] = load(_TRACK + " WHERE", "t.id", hits["track"])
        return out

    # -- playlists ---------------------------------------------------------

    def playlists(self) -> list[dict]:
        rows = self.db.all("""SELECT p.id, p.name, p.updated_at, count(t.id) AS tracks,
            coalesce(sum(t.duration),0) AS seconds FROM playlists p
            LEFT JOIN playlist_items i ON i.playlist_id=p.id LEFT JOIN tracks t ON t.id=i.track_id
            GROUP BY p.id ORDER BY p.name COLLATE NOCASE""")
        for r in rows:
            r["covers"] = [x["cover"] for x in self.db.all(
                """SELECT al.cover FROM playlist_items i JOIN tracks t ON t.id=i.track_id
                JOIN albums al ON al.id=t.album_id WHERE i.playlist_id=? AND al.cover IS NOT NULL
                GROUP BY al.cover ORDER BY min(i.pos) LIMIT 4""", r["id"])]
        return rows

    def playlist(self, playlist_id: int) -> dict | None:
        p = self.db.one("SELECT * FROM playlists WHERE id=?", playlist_id)
        if p:
            p["tracks"] = self.db.all(
                _TRACK.replace("SELECT t.id", "SELECT i.id AS item_id, t.id") +
                " JOIN playlist_items i ON i.track_id=t.id WHERE i.playlist_id=? ORDER BY i.pos",
                playlist_id)
        return p

    def create_playlist(self, name: str, track_ids: list[int]) -> int:
        name = name.strip()
        if not name:
            raise ValueError("Give the playlist a name.")
        with self.db.write() as c:
            pid = c.execute("INSERT INTO playlists (name, created_at, updated_at) VALUES (?,?,?)",
                            (name[:200], time.time(), time.time())).lastrowid
            self.add_to_playlist(pid, track_ids)
        return pid

    def rename_playlist(self, playlist_id: int, name: str):
        if not name.strip():
            raise ValueError("Give the playlist a name.")
        with self.db.write() as c:
            c.execute("UPDATE playlists SET name=?, updated_at=? WHERE id=?",
                      (name.strip()[:200], time.time(), playlist_id))

    def delete_playlist(self, playlist_id: int):
        with self.db.write() as c:
            c.execute("DELETE FROM playlists WHERE id=?", (playlist_id,))

    def add_to_playlist(self, playlist_id: int, track_ids: list[int]):
        with self.db.write() as c:
            top = c.execute("SELECT coalesce(max(pos),-1) FROM playlist_items WHERE playlist_id=?",
                            (playlist_id,)).fetchone()[0]
            c.executemany("INSERT INTO playlist_items (playlist_id, track_id, pos) VALUES (?,?,?)",
                          [(playlist_id, t, top + 1 + i) for i, t in enumerate(track_ids)])
            c.execute("UPDATE playlists SET updated_at=? WHERE id=?", (time.time(), playlist_id))

    def set_playlist_items(self, playlist_id: int, item_ids: list[int]):
        """Reorder, and drop any item not listed."""
        with self.db.write() as c:
            have = {r[0] for r in c.execute(
                "SELECT id FROM playlist_items WHERE playlist_id=?", (playlist_id,))}
            keep = [i for i in item_ids if i in have]
            c.executemany("DELETE FROM playlist_items WHERE id=?", [(i,) for i in have - set(keep)])
            c.executemany("UPDATE playlist_items SET pos=? WHERE id=?",
                          [(n, i) for n, i in enumerate(keep)])
            c.execute("UPDATE playlists SET updated_at=? WHERE id=?", (time.time(), playlist_id))

    # -- turning a request into tracks -------------------------------------

    def resolve(self, body: dict) -> list[int]:
        order = " AND t.missing=0 ORDER BY {}coalesce(t.disc,1), coalesce(t.track,9999), t.path"
        base = "SELECT t.id FROM tracks t JOIN albums al ON al.id=t.album_id WHERE "
        if "tracks" in body:
            return [int(t) for t in body["tracks"]]
        if "songs" in body:  # everything the Songs page is showing, within reason
            f = {k: str(v) for k, v in body["songs"].items()}
            where, args = self._song_filter(f)
            order = " ORDER BY random()" if body.get("shuffle") else self._song_order(f.get("sort"), f.get("dir"))
            return [r["id"] for r in self.db.all(
                "SELECT t.id FROM tracks t LEFT JOIN albums al ON al.id=t.album_id "
                "LEFT JOIN artists ar ON ar.id=t.artist_id" + where + order + " LIMIT 1000", *args)]
        if "album" in body:
            rows = self.db.all(base + "al.id=?" + order.format(""), int(body["album"]))
        elif "artist" in body:
            a = int(body["artist"])
            once = _once(" AND (al.artist_id=? OR al.id IN (SELECT album_id FROM tracks WHERE artist_id=? AND missing=0))")
            rows = self.db.all(base + f"(al.artist_id=? OR t.artist_id=?) AND al.id IN ({once})" + order.format(
                "coalesce(al.original_date, al.date), al.id, "), a, a, a, a)
        elif "playlist" in body:
            rows = self.db.all("SELECT t.id FROM playlist_items i JOIN tracks t ON t.id=i.track_id "
                               "WHERE i.playlist_id=? AND t.missing=0 ORDER BY i.pos",
                               int(body["playlist"]))
        elif body.get("library"):
            return [r["id"] for r in self.db.all(
                "SELECT id FROM tracks WHERE missing=0 AND (album_id IS NULL OR album_id IN "
                f"({_once('')})) ORDER BY random() LIMIT 500")]
        else:
            raise ValueError("Nothing to play was given.")
        return [r["id"] for r in rows]
