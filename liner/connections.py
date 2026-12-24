"""How the playing track relates to the rest of the library: shared band
members, other recordings of the song, and players who turn up elsewhere."""

from __future__ import annotations

import json

from .db import Database, norm_artist

_ALBUM = """SELECT al.id, al.title, al.cover, coalesce(al.original_date, al.date) AS date,
  ar.name AS artist, ar.id AS artist_id FROM albums al JOIN artists ar ON ar.id=al.artist_id
  WHERE EXISTS (SELECT 1 FROM tracks t WHERE t.album_id=al.id AND t.missing=0)"""


def _marks(xs) -> str:
    return ",".join("?" * len(xs))


def connections(db: Database, track_id: int) -> dict:
    t = db.one("""SELECT t.*, a.name AS artist_name, a.mbid AS artist_mbid, al.artist_id AS owner_id,
        w.title AS work, w.writers, w.versions FROM tracks t LEFT JOIN artists a ON a.id=t.artist_id
        LEFT JOIN albums al ON al.id=t.album_id LEFT JOIN works w ON w.mbid=t.work_id
        WHERE t.id=?""", track_id)
    if not t:
        return {"versions": [], "members": [], "players": [], "elsewhere": [], "recorded_by": [],
                "credits": [], "writers": [], "crew": [], "making": {}, "is_cover": False, "count": 0, "headline": None}
    mine = {t["artist_id"], t["owner_id"]}
    versions = _versions(db, t, mine)
    members, elsewhere = _members(db, t, mine)
    shown = {m["artist_id"] for m in members}
    players = _players(db, t, mine | shown)
    writers = json.loads(t["writers"] or "[]")
    credits = db.all("SELECT c.person, group_concat(c.role, ', ') AS role, c.kind, w.id FROM credits c "
                     "LEFT JOIN who w ON w.mbid=c.person_mbid AND w.kind=CASE c.kind WHEN 'studio' THEN 'studio' "
                     "ELSE 'person' END WHERE c.track_id=? AND c.kind<>'studio' GROUP BY c.person_mbid, c.kind ORDER BY "
                     "CASE c.kind WHEN 'performer' THEN 0 WHEN 'producer' THEN 1 ELSE 2 END, c.rowid",
                     track_id)
    known = {p["person"] for p in players} | {v["person"] for m in members for v in m["via"]}
    crew = [p for p in _shared(db, [t["album_id"]], mine | shown, 12) if p["name"] not in known]
    out = {"versions": versions, "members": members, "players": players, "elsewhere": elsewhere,
           "recorded_by": _recorded_by(db, t, versions), "credits": credits,
           "writers": writers, "is_cover": bool(t["is_cover"]), "crew": crew, "making": making(db, track_id),
           "count": len(versions) + len(members) + len(players) + len(crew)}
    out["headline"] = _headline(t, out)
    return out


def _versions(db: Database, t: dict, mine: set) -> list[dict]:
    rows = db.all("""SELECT t.id, t.title, t.artist, t.artist_id, t.duration, t.work_id, t.is_cover,
        al.id AS album_id, al.title AS album, al.cover, coalesce(al.original_date, al.date) AS date
        FROM tracks t JOIN albums al ON al.id=t.album_id
        WHERE t.missing=0 AND t.id<>? AND t.artist_id<>?
          AND ((? IS NOT NULL AND t.work_id=?) OR t.norm=?)
        ORDER BY t.work_id IS NULL, date LIMIT 40""",
                  t["id"], t["artist_id"], t["work_id"], t["work_id"], t["norm"])
    out = []
    for r in rows:
        same_work = t["work_id"] and r["work_id"] == t["work_id"]
        if not same_work and t["work_id"] and r["work_id"]:
            continue  # known to be a different song with the same name
        r["confirmed"] = bool(same_work)
        out.append(r)
    return out


def _members(db: Database, t: dict, mine: set) -> tuple[list[dict], list[dict]]:
    mbids = [r["mbid"] for r in db.all(
        f"SELECT mbid FROM artists WHERE mbid IS NOT NULL AND id IN ({_marks(mine)})", *mine)]
    if not mbids:
        return [], []
    people = {r["person_mbid"]: r for r in db.all(
        f"SELECT * FROM members WHERE band_mbid IN ({_marks(mbids)})", *mbids)}
    for m in mbids:  # a solo artist is their own member
        people.setdefault(m, None)
    links: dict[str, dict] = {}
    for r in db.all(f"SELECT * FROM members WHERE person_mbid IN ({_marks(people)})", *people):
        if r["band_mbid"] in mbids:
            continue
        here = people[r["person_mbid"]]
        links.setdefault(r["band_mbid"], {"name": r["band"], "via": []})["via"].append({
            "person": r["person"], "roles": r["roles"], "begin": r["begin"], "end": r["end"],
            "here": here["roles"] if here else None})
    for p, here in people.items():
        if here:
            links.setdefault(p, {"name": here["person"], "via": []})["via"].append({
                "person": here["person"], "roles": "solo", "begin": None, "end": None,
                "here": here["roles"]})
    if not links:
        return [], []
    local, away = [], []
    owned = {r["mbid"]: r for r in db.all(
        f"SELECT id, name, mbid, image FROM artists WHERE mbid IN ({_marks(links)})", *links)}
    for mbid, link in links.items():
        ar = owned.get(mbid)
        albums = db.all(_ALBUM + " AND (al.artist_id=? OR al.id IN (SELECT album_id FROM tracks "
                        "WHERE artist_id=? AND missing=0)) ORDER BY date", ar["id"], ar["id"]
                        ) if ar and ar["id"] not in mine else []
        if albums:
            local.append({"artist_id": ar["id"], "artist": ar["name"], "image": ar["image"],
                          "albums": albums, "via": link["via"]})
        elif not ar and link["via"][0]["roles"] != "solo":
            away.append({"artist": link["name"], "via": [v["person"] for v in link["via"]]})
    local.sort(key=lambda x: (-len(x["via"]), x["artist"]))
    away.sort(key=lambda x: (-len(x["via"]), x["artist"]))
    return local, away[:24]


def _players(db: Database, t: dict, exclude: set) -> list[dict]:
    """Musicians and producers on this track who are credited on other artists' albums."""
    rows = db.all("""SELECT DISTINCT c.person_mbid, c.person, c.kind,
          group_concat(DISTINCT c.role) AS here, o.role AS there, o.kind AS there_kind, al.id AS album_id
        FROM credits c JOIN credits o ON o.person_mbid=c.person_mbid AND o.kind IN ('performer','producer')
        JOIN tracks ot ON ot.id=o.track_id AND ot.missing=0 JOIN albums al ON al.id=ot.album_id
        WHERE c.track_id=? AND c.kind IN ('performer','producer') AND al.id<>? AND al.artist_id NOT IN ("""
                  + _marks(exclude) + ") GROUP BY c.person_mbid, al.id, o.role",
                  t["id"], t["album_id"] or 0, *exclude)
    people: dict[str, dict] = {}
    for r in rows:
        p = people.setdefault(r["person_mbid"], {
            "person": r["person"], "here": r["here"], "kind": r["kind"], "albums": {}})
        p["albums"].setdefault(r["album_id"], []).append((r["there"], r["there_kind"]))
    out = []
    for p in people.values():
        albums = db.all(_ALBUM + f" AND al.id IN ({_marks(p['albums'])}) ORDER BY date",
                        *p["albums"])
        for a in albums:
            there = p["albums"][a["id"]]
            a["role"] = ", ".join(dict.fromkeys(role for role, _ in there))
            a["plays"] = any(kind == "performer" for _, kind in there)
        out.append({"person": p["person"], "here": p["here"], "kind": p["kind"], "albums": albums})
    out.sort(key=lambda p: (p["kind"] != "performer", -len(p["albums"])))
    return out[:12]


def _recorded_by(db: Database, t: dict, versions: list[dict]) -> list[dict]:
    have = {v["artist_id"] for v in versions if v["confirmed"]} | {t["artist_id"]}
    names = {r["norm"] for r in db.all(
        f"SELECT norm FROM artists WHERE id IN ({_marks(have)})", *have)}
    return [{"artist": v["artist"], "year": v["year"]}
            for v in json.loads(t["versions"] or "[]")
            if v["mbid"] != t["artist_mbid"] and norm_artist(v["artist"]) not in names][:40]


def _headline(t: dict, c: dict) -> dict | None:
    """One line for the pop-up card: the most interesting thing we know."""
    confirmed = [v for v in c["versions"] if v["confirmed"]]
    if confirmed:
        v = confirmed[0]
        return {"text": f"{v['artist']} also recorded this song", "cover": v["cover"],
                "sub": v["album"], "album_id": v["album_id"]}
    if c["members"]:
        m = c["members"][0]
        people = [v["person"] for v in m["via"]]
        who = people[0] if len(people) == 1 else (
            f"{people[0]} and {people[1]}" if len(people) == 2
            else f"{people[0]} and {len(people) - 1} others")
        a = m["albums"][0]
        text = (f"{who} also made solo records" if m["via"][0]["roles"] == "solo"
                and people == [m["artist"]] else f"{who} also played in {m['artist']}")
        return {"text": text, "cover": a["cover"], "sub": a["title"], "album_id": a["id"]}
    if c["players"]:
        p = c["players"][0]
        a = p["albums"][0]
        verb = "also plays on" if a["plays"] else "also produced"
        return {"text": f"{p['person']} {verb} {a['title']}", "cover": a["cover"],
                "sub": a["artist"], "album_id": a["id"]}
    if c["crew"]:
        p = c["crew"][0]
        a = p["albums"][0]
        text = (f"{a['title']} was made at {p['name']} too" if p["kind"] == "studio"
                else f"{p['name']} also worked on {a['title']}")
        return {"text": text, "cover": a["cover"], "sub": a["artist"], "album_id": a["id"]}
    if c["versions"]:
        v = c["versions"][0]
        return {"text": f"{v['artist']} has a song with this title", "cover": v["cover"],
                "sub": v["album"], "album_id": v["album_id"]}
    return None


# -- people and studios --------------------------------------------------------

_RANK = "CASE {0}.kind WHEN 'studio' THEN 0 WHEN 'producer' THEN 1 WHEN 'engineer' THEN 2 WHEN 'performer' THEN 3 " \
        "WHEN 'arranger' THEN 4 ELSE 5 END"


def crew(db: Database, album_id: int) -> list[dict]:
    """Everyone credited on an album, and how many other albums here they are on."""
    return db.all(f"""SELECT w.id, w.name AS person, w.note, w.local IS NULL AS known, a.kind, a.role, a.songs, a.source,
          (SELECT count(DISTINCT o.album_id) FROM album_who o WHERE o.who_id=w.id AND o.album_id<>a.album_id) AS others
        FROM album_who a JOIN who w ON w.id=a.who_id WHERE a.album_id=?
        ORDER BY {_RANK.format('a')}, a.songs DESC, a.rowid""", album_id)


def making(db: Database, track_id: int) -> dict:
    """Where and by whom the playing song was made: its own credits first, then its album's."""
    t = db.one("SELECT t.album_id, al.recorded, al.about_url, al.title FROM tracks t JOIN albums al ON al.id=t.album_id "
               "WHERE t.id=?", track_id)
    if not t:
        return {}
    own = db.all("SELECT c.person, group_concat(c.role, ', ') AS role, c.kind, w.id, w.note, w.local IS NULL AS known "
                 "FROM credits c JOIN who w ON w.mbid=c.person_mbid AND w.kind=CASE c.kind WHEN 'studio' THEN 'studio' ELSE "
                 "'person' END WHERE c.track_id=? AND c.kind IN ('studio','producer','engineer') "
                 "GROUP BY c.person_mbid, c.kind ORDER BY c.rowid", track_id)
    album = [c for c in crew(db, t["album_id"]) if c["source"] == "Wikipedia" or not own]
    out = {"recorded": t["recorded"], "url": t["about_url"], "album": t["title"], "album_id": t["album_id"]}
    for kind in ("studio", "producer", "engineer"):
        mine = [c for c in own if c["kind"] == kind]
        out[kind] = [{**c, "scope": "song"} for c in mine] or [
            {**c, "scope": "album"} for c in album if c["kind"] == kind][:12]
    return out


def _shared(db: Database, albums: list[int], exclude: set, limit: int) -> list[dict]:
    """People and studios of these albums that other artists' albums here have in common."""
    if not albums:
        return []
    rows = db.all(f"""SELECT w.id, w.name, w.note, a.kind, a.role AS here, o.role AS there, o.album_id
        FROM album_who a JOIN who w ON w.id=a.who_id AND w.local IS NULL
        JOIN album_who o ON o.who_id=a.who_id JOIN albums al ON al.id=o.album_id
        WHERE a.album_id IN ({_marks(albums)}) AND o.album_id NOT IN ({_marks(albums)})
          AND al.artist_id NOT IN ({_marks(exclude)})
          AND (w.mbid IS NULL OR w.mbid NOT IN (SELECT mbid FROM artists WHERE mbid IS NOT NULL
               AND id IN ({_marks(exclude)}))) ORDER BY {_RANK.format('a')}""",
                  *albums, *albums, *exclude, *exclude)
    people: dict[int, dict] = {}
    for r in rows:
        p = people.setdefault(r["id"], {"id": r["id"], "name": r["name"], "note": r["note"], "kind": r["kind"],
                                        "here": [], "albums": {}})
        for x in (r["here"] or "").split(", "):
            if x and x not in p["here"]:
                p["here"].append(x)
        there = p["albums"].setdefault(r["album_id"], [])
        if r["there"] and r["there"] not in there:
            there.append(r["there"])
    order = {"performer": 0, "producer": 1, "studio": 2, "engineer": 3, "arranger": 4}
    out = sorted(people.values(), key=lambda p: (order.get(p["kind"], 5), -len(p["albums"])))
    if len(out) > limit:  # keep a mix rather than forty guitarists
        kinds: dict[str, int] = {}
        for p in out:
            p["nth"] = kinds[p["kind"]] = kinds.get(p["kind"], 0) + 1
        keep = {p["id"] for p in sorted(out, key=lambda p: (p.pop("nth"), order.get(p["kind"], 5)))[:limit]}
        out = [p for p in out if p["id"] in keep]
    for p in out:
        ids = p["albums"]
        rows = db.all(_ALBUM + f" AND al.id IN ({_marks(ids)}) ORDER BY date LIMIT 8", *ids)
        p["total"] = len(ids)
        p["here"] = ", ".join(p["here"][:6])
        p["albums"] = [{**a, "role": ", ".join(ids[a["id"]])} for a in rows]
    return [p for p in out if p["albums"]]


def related(db: Database, album: int | None = None, artist: int | None = None) -> dict:
    """Connections of a whole album or artist to the rest of the library."""
    if album is not None:
        albums = [album]
        mine = {r["a"] for r in db.all("SELECT artist_id AS a FROM albums WHERE id=? UNION "
                                       "SELECT artist_id FROM tracks WHERE album_id=? AND missing=0", album, album)}
    else:
        albums = [r["id"] for r in db.all("SELECT id FROM albums WHERE artist_id=?", artist)]
        mine = {artist}
    mine.discard(None)
    where = "t.album_id=?" if album is not None else "t.artist_id=?"
    songs = db.all(f"""SELECT DISTINCT o.id, o.title, o.artist, o.artist_id, o.is_cover, t.title AS mine, t.is_cover AS cover_here,
          al.id AS album_id, al.title AS album, al.cover, coalesce(al.original_date, al.date) AS date
        FROM tracks t JOIN tracks o ON o.work_id=t.work_id AND o.missing=0 AND o.artist_id<>t.artist_id
        JOIN albums al ON al.id=o.album_id
        WHERE {where} AND t.missing=0 AND t.work_id IS NOT NULL AND o.artist_id NOT IN ({_marks(mine)})
        GROUP BY o.id ORDER BY t.title, date LIMIT 60""", album if album is not None else artist, *mine) if mine else []
    members, elsewhere = _members(db, {}, mine) if 0 < len(mine) <= 6 else ([], [])
    shown = {m["artist_id"] for m in members}
    return {"songs": songs, "members": members, "elsewhere": elsewhere,
            "people": _shared(db, albums, mine | shown, 24) if mine else []}


def who(db: Database, ref: int) -> dict | None:
    """A person's or studio's own page."""
    w = db.one("SELECT * FROM who WHERE id=?", ref)
    if not w:
        return None
    w["artist"] = db.one("SELECT id, name, bio, bio_url, image FROM artists WHERE mbid=?", w["mbid"]) \
        if w["mbid"] and w["kind"] == "person" else None
    if w["artist"]:
        bio = w["artist"]
        if not w["about"]:
            w["about"], w["about_url"] = bio["bio"], bio["bio_url"]
        w["image"] = w["image"] or bio["image"]
    did: dict[int, list[dict]] = {}
    for r in db.all(f"SELECT a.* FROM album_who a WHERE a.who_id=? ORDER BY {_RANK.format('a')}", ref):
        did.setdefault(r["album_id"], []).append({"kind": r["kind"], "role": r["role"], "source": r["source"]})
    w["albums"] = [{**a, "did": did[a["id"]]} for a in db.all(
        _ALBUM + " AND al.id IN (SELECT album_id FROM album_who WHERE who_id=?) ORDER BY date", ref)]
    w["bands"] = db.all("SELECT m.band AS name, m.roles, m.begin, m.end, a.id AS artist_id FROM members m "
                        "LEFT JOIN artists a ON a.mbid=m.band_mbid WHERE m.person_mbid=? ORDER BY m.begin",
                        w["mbid"]) if w["mbid"] and w["kind"] == "person" else []
    w["pending"] = not w["fetched_at"] and not w["local"]
    return w
