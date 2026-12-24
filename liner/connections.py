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
                "credits": [], "writers": [], "is_cover": False, "count": 0, "headline": None}
    mine = {t["artist_id"], t["owner_id"]}
    versions = _versions(db, t, mine)
    members, elsewhere = _members(db, t, mine)
    shown = {m["artist_id"] for m in members}
    players = _players(db, t, mine | shown)
    writers = json.loads(t["writers"] or "[]")
    credits = db.all("SELECT person, group_concat(role, ', ') AS role, kind FROM credits "
                     "WHERE track_id=? GROUP BY person_mbid, kind ORDER BY "
                     "CASE kind WHEN 'performer' THEN 0 WHEN 'producer' THEN 1 ELSE 2 END, rowid",
                     track_id)
    out = {"versions": versions, "members": members, "players": players, "elsewhere": elsewhere,
           "recorded_by": _recorded_by(db, t, versions), "credits": credits,
           "writers": writers, "is_cover": bool(t["is_cover"]),
           "count": len(versions) + len(members) + len(players)}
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
        FROM credits c JOIN credits o ON o.person_mbid=c.person_mbid AND o.kind<>'engineer'
        JOIN tracks ot ON ot.id=o.track_id AND ot.missing=0 JOIN albums al ON al.id=ot.album_id
        WHERE c.track_id=? AND c.kind<>'engineer' AND al.id<>? AND al.artist_id NOT IN ("""
                  + _marks(exclude) + ") GROUP BY c.person_mbid, al.id, o.role",
                  t["id"], t["album_id"] or 0, *exclude)
    people: dict[str, dict] = {}
    for r in rows:
        p = people.setdefault(r["person_mbid"], {
            "person": r["person"], "here": r["here"], "kind": r["kind"], "albums": {}})
        p["albums"].setdefault(r["album_id"], []).append(r["there"])
    out = []
    for p in people.values():
        albums = db.all(_ALBUM + f" AND al.id IN ({_marks(p['albums'])}) ORDER BY date",
                        *p["albums"])
        for a in albums:
            a["role"] = ", ".join(dict.fromkeys(p["albums"][a["id"]]))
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
        verb = "also produced" if p["kind"] == "producer" else "also plays on"
        return {"text": f"{p['person']} {verb} {a['title']}", "cover": a["cover"],
                "sub": a["artist"], "album_id": a["id"]}
    if c["versions"]:
        v = c["versions"][0]
        return {"text": f"{v['artist']} has a song with this title", "cover": v["cover"],
                "sub": v["album"], "album_id": v["album_id"]}
    return None
