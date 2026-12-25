"""Background enrichment from MusicBrainz, Wikipedia and the Cover Art Archive.

Works through the library slowly (MusicBrainz allows one request a second),
putting whatever is playing at the front of the queue. Only artist names, album
titles and public identifiers are ever sent. Tags read from your files always
win; online data fills gaps and adds credits, biographies and links.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path

from . import __version__, credits, songs, stacks, support
from .art import ArtStore
from .db import Database, norm, norm_artist, norm_song
from .identify import (
    Clues, Match, alike, choose, disc_id, folder_clues, offsets, placeholder, read_cue, toc_query, weigh)

log = logging.getLogger("liner.enrich")
UA = f"Liner/{__version__} (self-hosted music player)"
MB = "https://musicbrainz.org/ws/2/"
VARIOUS_MBID = "89ad4ac3-39f7-470e-963a-56509c546377"
DAY = 86400
RETRY = {"error": DAY, "nomatch": 30 * DAY, "lyrics": 60 * DAY}
# One song whose title another artist here also uses, and whose words have not been compared yet.
_NAMESAKES = """SELECT t.id FROM tracks t JOIN artists a ON a.id=t.artist_id
  LEFT JOIN lyrics l ON l.artist=a.norm AND l.song=t.norm
  WHERE t.missing=0 AND t.album_id IS NOT NULL AND t.guessed&3=0 AND (l.song IS NULL OR (l.print IS NULL AND l.fetched_at<?))
    AND EXISTS (SELECT 1 FROM tracks o WHERE o.norm=t.norm AND o.artist_id<>t.artist_id AND o.missing=0) LIMIT 1"""
MIN_COVER = 500


class Offline(Exception):
    pass


class Web:
    """HTTP with per-host pacing and retry on overload."""

    # Wikimedia allows anonymous programs 10 requests a minute over all its sites together,
    # and 200 to those that say how to reach whoever runs them.
    WIKI = 6.3
    WIKI_KNOWN = 0.4

    def __init__(self, stop: threading.Event):
        self._next: dict[str, float] = {}
        self._lock = threading.Lock()
        self.stop = stop
        self.contact = ""

    def _pace(self, host: str) -> tuple[str, float]:
        if host == "musicbrainz.org":
            return host, 1.1
        if host == "lrclib.net":
            return host, 1.0
        if host.endswith((".wikipedia.org", ".wikidata.org")):
            return "wikimedia", self.WIKI_KNOWN if self.contact else self.WIKI
        return host, 0.25

    def get(self, url: str, binary=False):
        host, pace = self._pace(urllib.parse.urlsplit(url).hostname)
        agent = UA[:-1] + f"; {self.contact})" if self.contact and host != "lrclib.net" else UA
        for attempt in range(8):
            with self._lock:  # reserve a slot, so threads share one pace
                now = time.monotonic()
                slot = max(now, self._next.get(host, 0))
                self._next[host] = slot + pace
            if slot > now and self.stop.wait(slot - now):
                raise Offline
            try:
                req = urllib.request.Request(url, headers={"User-Agent": agent})
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = r.read(40_000_000)
                return data if binary else json.loads(data)
            except urllib.error.HTTPError as e:
                if e.code in (400, 404, 410):
                    return None
                if e.code not in (429, 500, 502, 503, 504):
                    raise
                log.debug("%s from %s, retrying", e.code, host)
                asked = e.headers.get("Retry-After", "")
                wait = max(min(15, 2 * 1.5 ** attempt), min(60, int(asked) if asked.isdigit() else 0))
                with self._lock:
                    self._next[host] = max(self._next[host], time.monotonic() + wait)
        raise Offline(f"{host} is busy")

    def mb(self, path: str, **params):
        params["fmt"] = "json"
        return self.get(MB + path + "?" + urllib.parse.urlencode(params))


def similar(a: str, b: str) -> float:
    return 1.0 if a == b else difflib.SequenceMatcher(None, a, b).ratio()


def _quote(s: str) -> str:
    return '"' + re.sub(r'([\\"])', r"\\\1", s) + '"'


def _credit_names(credit: list[dict]) -> list[str]:
    return [norm_artist(x) for c in credit for x in (c["name"], c["artist"]["name"])]


class Enricher:
    def __init__(self, db: Database, art: ArtStore, notify=lambda **k: None,
                 reindex=lambda: None):
        self.db, self.art, self.notify, self.reindex = db, art, notify, reindex
        self._urgent: deque = deque()
        self._links_wanted: list[int] = []
        self._links_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self.web = Web(self._stop)
        self.web.contact = db.get("contact", "") if db else ""
        self._thread = None
        self._offline_until = 0.0
        self._words_until = 0.0
        self._known: dict = {}  # what links in album articles turned out to be

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="enrich", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def wake(self):
        self._offline_until = 0
        self._wake.set()

    def now_playing(self, track_id: int):
        """Jump the queue for everything the connections panel needs."""
        t = self.db.one("SELECT t.album_id, t.artist_id, al.artist_id AS owner FROM tracks t "
                        "JOIN albums al ON al.id=t.album_id WHERE t.id=?", track_id)
        if not t:
            return
        jobs = [("album", t["album_id"]), ("artist", t["owner"])]
        if t["artist_id"] != t["owner"]:
            jobs.append(("artist", t["artist_id"]))
        jobs += [("links", t["artist_id"]), ("words", track_id), ("versions", track_id), ("bands", t["artist_id"]), ("crew", t["album_id"])]
        self._urgent = deque(jobs)
        self._wake.set()

    def progress(self) -> dict:
        def count(table):
            return self.db.one(f"SELECT count(*) AS total, count(enrich_state) AS done FROM {table}")
        a, b = count("albums"), count("artists")
        return {"done": a["done"] + b["done"], "total": a["total"] + b["total"]}

    def set_contact(self, text: str):
        """An address the listener chose to give to the sites that are asked, or nothing."""
        text = text.strip()
        if text and not re.fullmatch(r"[^\s@()<>;]{1,64}@[A-Za-z0-9.-]{1,120}\.[A-Za-z]{2,24}|https?://[!-'*-:=?-~]{4,180}", text):
            raise ValueError("Enter an email address or a web address starting with https://.")
        self.db.set("contact", text)
        self.web.contact = text
        self.wake()

    def refresh(self, kind: str, ref: int):
        table = {"album": "albums", "artist": "artists"}[kind]
        with self.db.write() as c:
            c.execute(f"UPDATE {table} SET enrich_state=NULL WHERE id=?", (ref,))
        self._urgent.append((kind, ref))
        self.wake()

    # -- queue -------------------------------------------------------------

    def _loop(self):
        while not self._stop.is_set():
            job = None
            if self.db.get("online", True) and time.monotonic() >= self._offline_until:
                job = self._next_job()
            if not job:
                self._wake.wait(60)
                self._wake.clear()
                continue
            kind, ref = job
            try:
                getattr(self, f"_do_{kind}")(ref)
            except (Offline, OSError) as e:  # URLError and timeouts are OSErrors
                if self._stop.is_set():
                    return
                log.info("enrichment paused: %s", e)
                self._offline_until = time.monotonic() + 90
            except Exception:
                log.exception("enriching %s %s", kind, ref)
                self._mark(kind, ref, "error")

    def _mark(self, kind, ref, state):
        with self.db.write() as c:
            if kind in ("album", "artist"):
                c.execute(f"UPDATE {kind}s SET enrich_state=?, enriched_at=? WHERE id=?",
                          (state, time.time(), ref))
            elif kind == "person":
                c.execute("INSERT OR REPLACE INTO people VALUES (?,?,?)", (ref, None, time.time()))
            elif kind == "links":
                c.execute("UPDATE artists SET links_at=? WHERE id=?", (time.time(), ref))
            elif kind == "who":
                c.execute("UPDATE who SET fetched_at=? WHERE id=?", (time.time(), ref))
        if kind in ("album", "artist"):
            self.notify(enriched={"kind": kind, "id": ref})

    def _due(self, table, ref=None):
        now = time.time()
        sql = (f"SELECT id FROM {table} WHERE (enrich_state IS NULL"
               f" OR (enrich_state='error' AND enriched_at<{now - RETRY['error']})"
               f" OR (enrich_state='nomatch' AND enriched_at<{now - RETRY['nomatch']}))")
        if ref is not None:
            return self.db.value(sql + " AND id=?", ref)
        return self.db.value(sql + " ORDER BY id LIMIT 1")

    def _next_job(self):
        while self._urgent:
            try:
                kind, ref = self._urgent.popleft()
            except IndexError:
                break
            if kind not in ("album", "artist") or self._due(kind + "s", ref):
                return kind, ref
        # Lyrics come from a site of their own that answers quickly, so they need not wait for the albums.
        if time.monotonic() >= self._words_until:
            if ref := self.db.value(_NAMESAKES, time.time() - RETRY["lyrics"]):
                return "lyrics", ref
            self._words_until = time.monotonic() + 600
        for kind in ("album", "artist"):
            if ref := self._due(kind + "s"):
                return kind, ref
        person = self.db.value(
            "SELECT m.person_mbid FROM members m JOIN artists a ON a.mbid=m.band_mbid "
            "WHERE m.person_mbid NOT IN (SELECT mbid FROM people) LIMIT 1")
        if person:
            return "person", person
        who = self.db.value("SELECT w.id FROM who w JOIN album_who a ON a.who_id=w.id WHERE w.fetched_at IS NULL "
                            "AND w.local IS NULL GROUP BY w.id HAVING count(DISTINCT a.album_id)>1 LIMIT 1")
        if who:
            return "who", who
        rest = self.db.value("SELECT id FROM artists WHERE links_at IS NULL AND enrich_state='done' LIMIT 1")
        return ("links", rest) if rest else None

    # -- people and studios --------------------------------------------------

    def look_up(self, who: int):
        """Someone opened this person's or studio's page."""
        if ("who", who) not in self._urgent:
            self._urgent.appendleft(("who", who))
            self._wake.set()

    def _do_crew(self, album_id: int):
        """The people and studios behind what is playing, so their pages are ready."""
        for r in self.db.all("SELECT DISTINCT w.id FROM who w JOIN album_who a ON a.who_id=w.id WHERE a.album_id=? "
                             "AND w.fetched_at IS NULL AND w.local IS NULL AND a.kind IN ('studio','producer','engineer')"
                             " LIMIT 10", album_id):
            if self._stop.is_set() or self._urgent:
                return
            self._do_who(r["id"])

    def _do_who(self, who: int):
        w = self.db.one("SELECT * FROM who WHERE id=?", who)
        if not w or w["fetched_at"] or w["local"]:
            return
        fields = {"fetched_at": time.time()}
        title = w["page"]
        data = w["mbid"] and self.web.mb(f"{'place' if w['kind'] == 'studio' else 'artist'}/{w['mbid']}", inc="url-rels")
        if data:
            span = data.get("life-span") or {}
            if w["kind"] == "studio" or data.get("type") == "Person":  # a band is not "born"
                fields.update(begin=span.get("begin"), end=span.get("end"))
            fields.update(area=(data.get("area") or {}).get("name"),
                          note=w["note"] or data.get("disambiguation") or None)
            title = title or self._title(data.get("relations", []))
        page = title and self._page(title)
        if page:
            fields.update(about=page["text"], about_url=page["url"])
            raw = page["image"] and self.web.get(page["image"], binary=True)
            if got := raw and self.art.add(raw):
                fields["image"] = got[0]
        with self.db.write() as c:
            c.execute(f"UPDATE who SET {','.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), who))
        self.notify(enriched={"kind": w["kind"], "id": who})

    # -- albums ------------------------------------------------------------

    def _do_album(self, album_id: int):
        al = self.db.one("SELECT al.*, ar.name AS artist FROM albums al JOIN artists ar "
                         "ON ar.id=al.artist_id WHERE al.id=?", album_id)
        if not al:
            return
        tracks = self._tracks(album_id)
        if not tracks or al["title"] == "Loose tracks":
            return self._mark("album", album_id, "nomatch")
        how, release_id = al["identified"], al["mb_release"]
        if not release_id:
            how, release_id = self._identify(al, tracks)
        rel = release_id and self.web.mb(
            f"release/{release_id}",
            inc="recordings+artist-credits+labels+release-groups+artist-rels+place-rels+recording-level-rels"
                "+work-rels+work-level-rels+genres")
        if not rel:
            return self._mark("album", album_id, "nomatch")
        group = rel["release-group"]
        various = al["artist"] == "Various Artists"
        renamed = self._apply_names(al, rel, tracks, how == "manual")
        fields = {"identified": how or "tags",
                  "mb_release": rel["id"], "mb_group": group["id"],
                  "original_date": al["original_date"] or group.get("first-release-date") or None,
                  "date": al["date"] or rel.get("date") or None,
                  "kind": ", ".join(filter(None, [group.get("primary-type"),
                                                  *group.get("secondary-types", [])])) or None}
        if not al["label"]:
            fields["label"] = next((x["label"]["name"] for x in rel.get("label-info", [])
                                    if x.get("label")), None)
        if not al["genre"]:
            genres = sorted(group.get("genres", []), key=lambda g: -g["count"])
            fields["genre"] = ", ".join(g["name"].title() for g in genres[:3]) or None
        with self.db.write() as c:
            c.execute(f"UPDATE albums SET {','.join(k + '=?' for k in fields)} WHERE id=?",
                      (*fields.values(), album_id))
            credit = rel.get("artist-credit", [])
            if credit and not various and credit[0]["artist"]["id"] != VARIOUS_MBID:
                owner = c.execute("SELECT artist_id FROM albums WHERE id=?", (album_id,)).fetchone()[0]
                self._link_artist(c, owner, credit[0])
            self._save_tracks(c, rel, tracks, how == "manual")
        if renamed:
            self.reindex()

        if not al["cover"] or self.art.side(al["cover"]) < MIN_COVER:
            self._fetch_cover(al, rel["id"], group["id"])
        full = self.web.mb(f"release-group/{group['id']}", inc="url-rels")
        title = full and self._title(full.get("relations", []))
        page = title and self._page(title)
        found, extra = {}, []
        if page:
            with self.db.write() as c:
                c.execute("UPDATE albums SET about=?, about_url=? WHERE id=?",
                          (page["text"], page["url"], album_id))
            found, extra, story = self._article(page)
            with self.db.write() as c:
                c.execute("UPDATE albums SET recorded=?, story=? WHERE id=?",
                          (found.get("recorded"), json.dumps(story) if story else None, album_id))
        with self.db.write() as c:
            credits.save(c, album_id, extra)
        stacks.refresh(self.db)  # it may turn out to be a copy of another one
        self._mark("album", album_id, "done")

    def _article(self, page: dict) -> tuple[dict, list[dict], list[dict]]:
        """Recording dates, people, studios and the story, from an album's Wikipedia article."""
        try:
            found = credits.parse(page["wikitext"])
            if not found["album"]:
                return {}, [], []
            links = [p for _, p, _, _ in found["people"] if p] + [p for s in found["studios"] for p, _ in s["links"]]
            if len(self._known) > 20000:
                self._known.clear()
            extra = credits.settle(found, credits.identities(self.web, links, self._known))
        except (KeyError, IndexError, ValueError, TypeError, AttributeError):
            log.exception("reading the article %s", page["url"])
            return {}, [], []
        return found, extra, credits.stories(page["whole"])

    def _tracks(self, album_id: int) -> list[dict]:
        return self.db.all("SELECT id, path, title, norm, disc, track, duration, artist, artist_id, "
                           "album_tag, guessed FROM tracks WHERE album_id=? AND missing=0 "
                           "ORDER BY coalesce(disc,1), coalesce(track,9999), path", album_id)

    @staticmethod
    def _discs(tracks: list[dict]) -> list[list[float]]:
        discs: dict[int, list[float]] = {}
        for t in tracks:
            discs.setdefault(t["disc"] or 1, []).append(t["duration"] or 0)
        return list(discs.values())

    def _clues(self, al: dict, tracks: list[dict]) -> Clues:
        titles, artists = folder_clues(Path(al["dir"]))
        cue = read_cue(Path(tracks[0]["path"]).parent)
        tagged = not all(t["guessed"] & 4 for t in tracks)
        if tagged:
            titles = [al["title"]]  # do not let a folder name argue with real tags
        titles += [cue["album"]] if cue.get("album") else []
        artists = [al["artist"], *artists, *([cue["artist"]] if cue.get("artist") else [])]
        return Clues([t for t in dict.fromkeys(titles) if not placeholder(t)],
                     [a for a in dict.fromkeys(artists) if not placeholder(a)], tagged)

    def _by_lengths(self, discs: list[list[float]], clues: Clues) -> list[Match]:
        """Ask MusicBrainz which releases have this many tracks of these lengths."""
        disc = max(discs, key=len)
        if not 3 <= len(disc) <= 99 or not all(disc):
            return []
        toc = offsets(disc)
        found = self.web.mb(f"discid/{disc_id(toc)}", toc=toc_query(toc),
                            inc="artist-credits+recordings+release-groups",
                            **{"media-format": "all", "cdstubs": "no"}) or {}
        exact = found.get("id") == disc_id(toc)
        return [m for r in found.get("releases", []) if (m := weigh(r, discs, clues, exact))]

    def _identify(self, al: dict, tracks: list[dict]) -> tuple[str | None, str | None]:
        clues, discs = self._clues(al, tracks), self._discs(tracks)
        best = choose(self._by_lengths(discs, clues), clues)
        if best:
            log.info("%s: matched %s by %s by track lengths (%.1f s apart on average)",
                     al["title"], best.title, best.artist, best.error)
            return ("disc" if best.exact else "lengths"), best.release
        if release := self._find_release(al, tracks):
            return "name", release
        best = choose(self._by_words(clues, discs, limit=4), clues)
        return ("lengths", best.release) if best else (None, None)

    def _by_words(self, clues: Clues, discs, text: str | None = None, limit=6) -> list[Match]:
        """Loose word search; every hit is then compared by track lengths."""
        n = sum(map(len, discs))
        if text:
            queries = [text]
        else:
            queries = [f"release:({w}) AND tracks:{n}" for t in clues.titles[:2] if (w := norm(t))]
        ids: list[str] = []
        for q in queries:
            for r in (self.web.mb("release", query=q, limit=25) or {}).get("releases", []):
                if r["id"] not in ids and (text or r.get("track-count") == n):
                    ids.append(r["id"])
        if text:  # prefer the right number of tracks, but show what was asked for
            ids = ids[:limit]
        out = []
        for i in ids[:limit]:
            rel = self.web.mb(f"release/{i}", inc="artist-credits+recordings+release-groups")
            if rel and (m := weigh(rel, discs, clues)):
                out.append(m)
        return out

    def candidates(self, album_id: int, text: str = "") -> dict:
        """Possible releases for the Identify dialog, best first."""
        al = self.db.one("SELECT al.*, ar.name AS artist FROM albums al JOIN artists ar "
                         "ON ar.id=al.artist_id WHERE al.id=?", album_id)
        tracks = al and self._tracks(album_id)
        if not tracks:
            raise ValueError("That album is no longer in the library.")
        clues, discs = self._clues(al, tracks), self._discs(tracks)
        try:
            if words := norm(text):
                found = self._by_words(clues, discs, words)
            else:
                found = self._by_lengths(discs, clues) or self._by_words(clues, discs)
        except (Offline, OSError):
            raise ValueError("MusicBrainz is not answering right now. Try again in a minute.")
        found.sort(key=lambda m: m.rank, reverse=True)
        return {"current": al["mb_release"], "tracks": len(tracks), "candidates": [
            {"release": m.release, "title": m.title, "artist": m.artist, "date": m.date,
             "format": m.format, "error": m.error, "exact": m.exact and (m.error or 9) < 1,
             "sure": m.sure, "whole": m.whole} for m in found[:12]]}

    def identify_as(self, album_id: int, release: str):
        """The listener picked a release by hand; their choice is final."""
        if not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", release):
            raise ValueError("That is not a MusicBrainz release.")
        with self.db.write() as c:
            c.execute("UPDATE albums SET mb_release=?, identified='manual', enrich_state=NULL, "
                      "original_date=NULL, date=NULL, label=NULL, genre=NULL, about=NULL, about_url=NULL, recorded=NULL, story=NULL,"
                      " cover=CASE WHEN cover_source='online' THEN NULL ELSE cover END WHERE id=?",
                      (release, album_id))
        self._urgent.appendleft(("album", album_id))
        self.wake()

    def _apply_names(self, al: dict, rel: dict, tracks: list[dict], everything: bool) -> bool:
        """Replace names that were only guesses. Names from real tags are kept,
        unless the listener identified the album by hand. Files are not touched."""
        from .scanner import Scanner
        credit = rel.get("artist-credit") or []
        name = "".join(c["name"] + c.get("joinphrase", "") for c in credit)
        theirs = self._pair(rel, tracks)
        changed = False
        with self.db.write() as c:
            if everything or all(t["guessed"] & 4 for t in tracks):
                c.execute("UPDATE albums SET title=?, norm=? WHERE id=?",
                          (rel["title"], norm(rel["title"]), al["id"]))
                changed = True
            if credit and (everything or all(t["guessed"] & 2 for t in tracks)):
                aid = Scanner._artist(c, name if len(credit) > 1 else credit[0]["name"],
                                      credit[0]["artist"]["id"] if len(credit) == 1 else None)
                c.execute("UPDATE albums SET artist_id=? WHERE id=?", (aid, al["id"]))
                # A cue sheet's "rolling stones" gives way to the proper spelling,
                # unless real tags elsewhere in the library use that name too.
                if len(credit) == 1 and not c.execute(
                        "SELECT 1 FROM tracks WHERE artist_id=? AND NOT guessed & 2", (aid,)).fetchone():
                    c.execute("UPDATE artists SET name=? WHERE id=?", (credit[0]["name"], aid))
                changed = True
            for t in tracks:
                hit = theirs.get(t["id"])
                if not hit:
                    continue
                if everything or t["guessed"] & 1:
                    t["title"], t["norm"] = hit["title"], norm_song(hit["title"])
                    c.execute("UPDATE tracks SET title=?, norm=? WHERE id=?",
                              (t["title"], t["norm"], t["id"]))
                    changed = True
                who = hit.get("artist-credit") or credit
                if who and (everything or t["guessed"] & 2):
                    t["artist_id"] = Scanner._artist(c, who[0]["name"], who[0]["artist"]["id"])
                    c.execute("UPDATE tracks SET artist=?, artist_id=? WHERE id=?", (
                        "".join(x["name"] + x.get("joinphrase", "") for x in who),
                        t["artist_id"], t["id"]))
                    changed = True
        return changed

    @staticmethod
    def _pair(rel: dict, tracks: list[dict]) -> dict[int, dict]:
        """Match tracks by place in the album, when the lengths agree that it lines up."""
        discs: dict[int, list[dict]] = {}
        for t in tracks:
            discs.setdefault(t["disc"] or 1, []).append(t)
        media = [m["tracks"] for m in rel.get("media", []) if m.get("tracks")]
        mine = [t for d in discs.values() for t in d]
        options = [[t for m in media for t in m]] + (media if len(discs) == 1 else [])
        best = None
        for theirs in options:
            if len(theirs) != len(mine):
                continue
            gaps = [abs(b["length"] / 1000 - a["duration"]) for a, b in zip(mine, theirs)
                    if b.get("length") and a["duration"]]
            error = sum(gaps) / len(gaps) if gaps else 5
            if error < 15 and (best is None or error < best[0]):
                best = (error, theirs)
        return {a["id"]: b for a, b in zip(mine, best[1])} if best else {}

    def _find_release(self, al: dict, tracks: list[dict]) -> str | None:
        various = al["artist"] == "Various Artists"
        title = re.sub(r"\s*[(\[][^)\]]*(deluxe|remaster|edition|expanded|anniversary|disc|cd)"
                       r"[^)\]]*[)\]]", "", al["title"], flags=re.I).strip() or al["title"]
        q = f"release:{_quote(title)}"
        if not various:
            q += f" AND artist:{_quote(al['artist'])}"
        found = (self.web.mb("release", query=q, limit=50) or {}).get("releases", [])
        want, year = norm(title), (al["date"] or "")[:4]
        best = None
        for r in found:
            t = similar(want, norm(re.sub(r"\s*\(.*?\)$", "", r["title"])))
            if t < 0.86:
                continue
            names = _credit_names(r.get("artist-credit", []))
            if not various and max((similar(norm_artist(al["artist"]), n) for n in names),
                                   default=0) < 0.86:
                continue
            count = r.get("track-count", 0)
            points = (t * 10 + (6 if count == len(tracks) else -min(4, abs(count - len(tracks))))
                      + (2 if year and r.get("date", "").startswith(year) else 0)
                      + (2 if r.get("status") == "Official" else 0))
            if various and count != len(tracks):
                continue  # a title alone is too weak to identify a compilation
            if best is None or points > best[0]:
                best = (points, r["id"])
        return best[1] if best else None

    @staticmethod
    def _link_artist(c, artist_id: int, credit: dict):
        a = c.execute("SELECT norm, mbid FROM artists WHERE id=?", (artist_id,)).fetchone()
        if a and not a["mbid"] and max(similar(a["norm"], n) for n in _credit_names([credit])) > 0.86:
            c.execute("UPDATE artists SET mbid=? WHERE id=?", (credit["artist"]["id"], artist_id))

    def _save_tracks(self, c, rel: dict, tracks: list[dict], trust_order=False):
        placed = self._pair(rel, tracks)
        theirs = [(m["position"], t) for m in rel.get("media", []) for t in m.get("tracks", [])]
        used = set()
        shared = [r for r in rel.get("relations", []) if r["target-type"] in ("artist", "place")]
        for mine in tracks:
            def fit(x):
                disc, t = x
                s = similar(mine["norm"], norm_song(t["title"]))
                here = disc == (mine["disc"] or 1) and t["position"] == mine["track"]
                close = (not t.get("length") or not mine["duration"]
                         or abs(t["length"] / 1000 - mine["duration"]) < 15)
                return s + (0.3 if here else 0) + (0.1 if close else 0)
            options = [x for x in theirs if x[1]["id"] not in used]
            top = max(options, key=fit, default=None)
            if not top or similar(mine["norm"], norm_song(top[1]["title"])) < 0.7:
                # The titles disagree, but this place in the album has the same length.
                hit = placed.get(mine["id"])
                if not hit or hit["id"] in used or not (trust_order or abs(
                        (hit.get("length") or 0) / 1000 - (mine["duration"] or 0)) < 4):
                    continue
                top = (0, hit)
            used.add(top[1]["id"])
            rec = top[1]["recording"]
            work = cover = None
            c.execute("DELETE FROM credits WHERE track_id=?", (mine["id"],))
            for r in rec.get("relations", []) + shared:
                if r["target-type"] == "work" and r["type"] == "performance":
                    w = r["work"]
                    work, cover = w["id"], int("cover" in r.get("attributes", []))
                    writers = list(dict.fromkeys(
                        x["artist"]["name"] for x in w.get("relations", [])
                        if x["type"] in ("composer", "lyricist", "writer") and x.get("artist")))
                    c.execute("INSERT INTO works (mbid,title,writers) VALUES (?,?,?) ON CONFLICT(mbid)"
                              " DO UPDATE SET title=excluded.title, writers=excluded.writers",
                              (w["id"], w["title"], json.dumps(writers)))
                elif r["target-type"] == "artist":
                    did = credits.mb_role(r)
                    if did and r["artist"]["id"] != VARIOUS_MBID:
                        c.execute("INSERT OR IGNORE INTO credits VALUES (?,?,?,?,?)",
                                  (mine["id"], r["artist"]["id"], r["artist"]["name"], did[1], did[0]))
                elif r["target-type"] == "place" and (did := credits.mb_role(r)):
                    p = r["place"]
                    c.execute("INSERT OR IGNORE INTO credits VALUES (?,?,?,?,?)",
                              (mine["id"], p["id"], p["name"], did[1], "studio"))
            c.execute("UPDATE tracks SET mb_recording=coalesce(mb_recording,?), work_id=?, is_cover=? "
                      "WHERE id=?", (rec["id"], work, cover, mine["id"]))
            if top[1].get("artist-credit"):
                self._link_artist(c, mine["artist_id"], top[1]["artist-credit"][0])

    def _fetch_cover(self, al: dict, release: str, group: str):
        for path in (f"release/{release}", f"release-group/{group}"):
            data = self.web.get(f"https://coverartarchive.org/{path}/front-1200", binary=True)
            got = data and self.art.add(data)
            if got and got[1] > (self.art.side(al["cover"]) if al["cover"] else 0):
                with self.db.write() as c:
                    c.execute("UPDATE albums SET cover=?, color=?, cover_source='online' WHERE id=?",
                              (got[0], got[2], al["id"]))
                return

    # -- artists -----------------------------------------------------------

    def _do_artist(self, artist_id: int):
        ar = self.db.one("SELECT * FROM artists WHERE id=?", artist_id)
        if not ar:
            return
        if ar["norm"] in ("various artists", "unknown artist"):
            return self._mark("artist", artist_id, "nomatch")
        mbid = ar["mbid"] or self._find_artist(ar)
        data = mbid and self.web.mb(f"artist/{mbid}", inc="artist-rels+url-rels+genres")
        if not data:
            return self._mark("artist", artist_id, "nomatch")
        self._save_members(data)
        span = data.get("life-span") or {}
        genres = sorted(data.get("genres", []), key=lambda g: -g["count"])[:4]
        fields = {"mbid": data["id"], "kind": data.get("type"), "begin": span.get("begin"),
                  "end": span.get("end"), "area": (data.get("area") or {}).get("name"),
                  "genres": ", ".join(g["name"] for g in genres) or None}
        page = self._wikipedia(data.get("relations", []))
        if page:
            fields.update(bio=page["text"], bio_url=page["url"])
            if page["image"]:
                raw = self.web.get(page["image"], binary=True)
                got = raw and self.art.add(raw)
                if got:
                    fields.update(image=got[0], image_credit=page["url"])
        with self.db.write() as c:
            c.execute(f"UPDATE artists SET {','.join(k + '=?' for k in fields)} WHERE id=?",
                      (*fields.values(), artist_id))
        self._mark("artist", artist_id, "done")
        self._save_links(artist_id, data.get("relations", []))

    def _do_links(self, artist_id: int):
        """Where to support an artist, for those looked up before this was collected."""
        ar = self.db.one("SELECT * FROM artists WHERE id=?", artist_id)
        if not ar or ar["links_at"]:
            return
        named = ar["norm"] not in ("various artists", "various", "unknown artist")
        mbid = named and (ar["mbid"] or self._find_artist(ar))
        data = mbid and self.web.mb(f"artist/{mbid}", inc="url-rels")
        self._save_links(artist_id, (data or {}).get("relations", []))

    def _save_links(self, artist_id: int, relations: list[dict]):
        links = support.find(relations)
        with self.db.write() as c:
            c.execute("UPDATE artists SET links=?, links_at=? WHERE id=?", (json.dumps(links), time.time(), artist_id))
        self.notify(enriched={"kind": "support", "id": artist_id})

    def want_links(self, artist_id: int):
        """Someone is looking at this artist, so do not wait for the album being looked up."""
        with self._links_lock:
            if artist_id in self._links_wanted:
                return
            self._links_wanted.append(artist_id)
            if len(self._links_wanted) == 1:
                threading.Thread(target=self._links_loop, name="links", daemon=True).start()

    def _links_loop(self):
        while True:
            with self._links_lock:
                if not self._links_wanted or self._stop.is_set():
                    self._links_wanted.clear()
                    return
                ref = self._links_wanted[-1]  # the page opened last
            for again in (True, True, False):
                try:
                    if self.db.get("online", True):
                        self._do_links(ref)
                except (Offline, OSError) as e:
                    log.info("support links are waiting: %s", e)
                    if again and not self._stop.wait(45):
                        continue
                except Exception:
                    log.exception("support links for %s", ref)
                break
            with self._links_lock:
                self._links_wanted.remove(ref)

    def _find_artist(self, ar: dict) -> str | None:
        found = (self.web.mb("artist", query=f"artist:{_quote(ar['name'])}", limit=5) or {}
                 ).get("artists", [])
        same = [a for a in found if norm_artist(a["name"]) == ar["norm"]]
        # Several artists share this name and nothing tells them apart: do not guess.
        if not same or (len(same) > 1 and same[0]["score"] - same[1]["score"] < 10):
            return None
        return same[0]["id"]

    def _save_members(self, data: dict):
        rows: dict[tuple, dict] = {}
        for r in data.get("relations", []):
            if r["type"] != "member of band" or not r.get("artist"):
                continue
            here, there = (data["id"], data["name"]), (r["artist"]["id"], r["artist"]["name"])
            band, person = (here, there) if r["direction"] == "backward" else (there, here)
            m = rows.setdefault((band[0], person[0]), {
                "band": band, "person": person, "roles": [], "begin": [], "end": []})
            m["roles"] += [a for a in r.get("attributes", [])
                           if a not in ("original", "additional", "minor", "eponymous")]
            m["begin"].append(r.get("begin") or "")
            m["end"].append(r.get("end") or ("" if r.get("ended") else "9999"))
        with self.db.write() as c:
            for m in rows.values():
                end = max(m["end"])
                c.execute("INSERT OR REPLACE INTO members VALUES (?,?,?,?,?,?,?)",
                          (*m["band"], *m["person"], ", ".join(dict.fromkeys(m["roles"])),
                           min(m["begin"]) or None, None if end in ("", "9999") else end))
            if data.get("type") == "Person":
                c.execute("INSERT OR REPLACE INTO people VALUES (?,?,?)",
                          (data["id"], data["name"], time.time()))

    def _do_person(self, mbid: str):
        """Find a band member's other bands."""
        data = self.web.mb(f"artist/{mbid}", inc="artist-rels")
        if data:
            self._save_members(data)
        with self.db.write() as c:
            c.execute("INSERT OR REPLACE INTO people VALUES (?,?,?)",
                      (mbid, data and data["name"], time.time()))

    def _do_bands(self, artist_id: int):
        people = self.db.all(
            "SELECT DISTINCT m.person_mbid AS p FROM members m JOIN artists a ON a.mbid=m.band_mbid "
            "WHERE a.id=? AND m.person_mbid NOT IN (SELECT mbid FROM people)", artist_id)
        for i, r in enumerate(people):
            if self._stop.is_set() or self._urgent:
                return  # something newer is playing
            self._do_person(r["p"])
            if i % 4 == 3 or i == len(people) - 1:
                self.notify(enriched={"kind": "artist", "id": artist_id})

    # -- songs -------------------------------------------------------------

    def _do_words(self, track_id: int):
        """Settle which namesakes of the playing song really are the same song."""
        todo = songs.undecided(self.db, track_id)[:12]
        for ref in todo:
            if self._stop.is_set() or self._urgent and self._urgent[0][0] == "album":
                return  # something newer is playing
            self._do_lyrics(ref)
        if todo:
            self.notify(enriched={"kind": "track", "id": track_id})

    def _do_lyrics(self, track_id: int):
        t = self.db.one("SELECT t.path, t.title, t.artist, t.norm, t.duration, a.norm AS artist_norm, a.name AS artist_name "
                        "FROM tracks t JOIN artists a ON a.id=t.artist_id WHERE t.id=?", track_id)
        if not t:
            return
        mark, source = songs.fingerprint(songs.own_lyrics(t["path"])), "file"
        if not mark:
            source = "lrclib"
            try:
                mark = songs.fingerprint(self._find_lyrics(t))
            except (Offline, OSError, ValueError) as e:
                if self._stop.is_set():
                    raise
                log.info("lyrics paused: %s", e)  # the rest of the lookups carry on
                self._words_until = time.monotonic() + 1800
                return
        with self.db.write() as c:
            c.execute("INSERT OR REPLACE INTO lyrics VALUES (?,?,?,?,?)", (
                t["artist_norm"], t["norm"], json.dumps(mark, separators=(",", ":")) if mark else None, source, time.time()))

    def _find_lyrics(self, t: dict) -> str | None:
        title = re.sub(r"\s*[(\[].*?[)\]]|\s+-\s.*$", "", t["title"]).strip() or t["title"]
        found = self.web.get("https://lrclib.net/api/search?" + urllib.parse.urlencode(
            {"track_name": title, "artist_name": t["artist_name"]})) or []
        fits = [x for x in found if x.get("plainLyrics") and norm_song(x.get("trackName") or "") == t["norm"]
                and similar(norm_artist(x.get("artistName") or ""), t["artist_norm"]) > 0.8]
        best = min(fits, key=lambda x: abs((x.get("duration") or 0) - (t["duration"] or 0)), default=None)
        return best and best["plainLyrics"]

    def _do_versions(self, track_id: int):
        w = self.db.one("SELECT w.* FROM works w JOIN tracks t ON t.work_id=w.mbid WHERE t.id=?",
                        track_id)
        if not w or w["fetched_at"]:
            return
        data = self.web.mb("recording", work=w["mbid"], inc="artist-credits", limit=100) or {}
        out: dict[str, dict] = {}
        for r in data.get("recordings", []):
            credit = r.get("artist-credit") or []
            if not credit:
                continue
            name = "".join(x["name"] + x.get("joinphrase", "") for x in credit)
            year = (r.get("first-release-date") or "")[:4]
            v = out.setdefault(credit[0]["artist"]["id"], {
                "mbid": credit[0]["artist"]["id"], "artist": name, "year": year})
            if year and (not v["year"] or year < v["year"]):
                v["year"] = year
        versions = sorted(out.values(), key=lambda v: v["year"] or "9999")
        with self.db.write() as c:
            c.execute("UPDATE works SET versions=?, fetched_at=? WHERE mbid=?",
                      (json.dumps(versions), time.time(), w["mbid"]))
        self.notify(enriched={"kind": "track", "id": track_id})

    # -- Wikipedia ---------------------------------------------------------

    def _wikipedia(self, relations: list[dict]) -> dict | None:
        title = self._title(relations)
        return title and self._page(title)

    def _title(self, relations: list[dict]) -> str | None:
        url = {r["type"]: r["url"]["resource"] for r in relations if r.get("url")}
        title = None
        if "wikidata" in url:
            q = url["wikidata"].rsplit("/", 1)[-1]
            data = self.web.get("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode({
                "action": "wbgetentities", "ids": q, "props": "sitelinks",
                "sitefilter": "enwiki", "format": "json"}))
            entity = (data or {}).get("entities", {}).get(q, {})
            title = (entity.get("sitelinks") or {}).get("enwiki", {}).get("title")
        elif "en.wikipedia.org/wiki/" in url.get("wikipedia", ""):
            title = urllib.parse.unquote(url["wikipedia"].rsplit("/wiki/", 1)[1])
        return title

    def _page(self, title: str) -> dict | None:
        data = self.web.get("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
            "action": "query", "prop": "extracts|pageimages|info|revisions", "explaintext": 1,
            "rvprop": "content", "rvslots": "main",
            "piprop": "thumbnail", "pithumbsize": 960, "inprop": "url", "redirects": 1,
            "titles": title, "format": "json", "formatversion": 2}))
        page = ((data or {}).get("query", {}).get("pages") or [{}])[0]
        if not page.get("extract"):
            return None
        # The whole article comes in one request; the part before the first heading introduces it.
        whole = page["extract"]
        raw = (page.get("revisions") or [{}])[0].get("slots", {}).get("main", {}).get("content") or ""
        return {"text": whole.partition("\n== ")[0].strip(), "url": page["fullurl"], "whole": whole, "wikitext": raw,
                "image": (page.get("thumbnail") or {}).get("source")}
