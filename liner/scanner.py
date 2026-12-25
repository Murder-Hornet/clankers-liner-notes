"""Index music folders. Incremental: only new or changed files are opened."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import parts, stacks, tags
from .art import ArtStore
from .db import Database, norm, norm_artist, norm_song
from .identify import read_cue

log = logging.getLogger("liner.scan")
_FEAT = re.compile(r"\s*[(\[]?\b(?:feat|ft|featuring)\b\.?\s.*$", re.I)
VARIOUS = "Various Artists"
UNKNOWN = "Unknown Artist"
_COLS = ("size mtime title norm artist album_dir album_tag albumartist_tag disc track duration rate "
         "bits channels codec bitrate date original_date genre composer label mb_recording "
         "mb_release mb_artist mb_albumartist guessed").split()
INDEX_VERSION = 3  # raise to make every file be read again
GROUPING = 1  # raise to put songs into albums again


class Scanner:
    def __init__(self, db: Database, art: ArtStore, notify=lambda **k: None):
        self.db, self.art, self.notify = db, art, notify
        self._lock = threading.Lock()
        self.status = {"running": False, "done": 0, "total": 0, "phase": "", "errors": [],
                       "finished_at": None}

    def scan(self) -> bool:
        """Run one scan. Returns False if one is already running."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            self.status.update(running=True, done=0, total=0, phase="Looking for files", errors=[])
            self._tell(force=True)
            self._scan()
        except Exception as e:
            log.exception("scan failed")
            self._error("", f"The scan stopped early: {e}")
        finally:
            self.status.update(running=False, phase="", finished_at=time.time())
            self._lock.release()
            self._tell(force=True)
        return True

    _last = 0.0

    def _tell(self, force=False):
        now = time.monotonic()
        if force or now - self._last > 0.4:
            self._last = now
            self.notify(scan=dict(self.status))

    def _error(self, path: str, message: str):
        if len(self.status["errors"]) < 200:
            self.status["errors"].append({"path": path, "message": message})

    def _scan(self):
        found: dict[str, tuple[int, int, float]] = {}
        live_roots = []
        for root in self.db.all("SELECT * FROM roots"):
            before = len(found)
            self._walk(root, found)
            had = self.db.value(
                "SELECT count(*) FROM tracks WHERE root_id=? AND missing=0", root["id"])
            if len(found) == before and had:
                # An unmounted disk looks like an empty folder; keep its index.
                self._error(root["path"], "No music found here now. Is the disk mounted? "
                                          "The existing index was kept.")
                continue
            live_roots.append(root["id"])

        known = {r["path"]: r for r in self.db.all(
            "SELECT id, path, size, mtime, missing, root_id FROM tracks")}
        stale = self.db.get("index_version", 1) < INDEX_VERSION
        self._cues: dict[Path, dict] = {}
        todo = [p for p, (_, size, mtime) in found.items()
                if stale or p not in known or known[p]["missing"] or known[p]["size"] != size
                or known[p]["mtime"] != mtime]
        gone = [r for p, r in known.items()
                if p not in found and not r["missing"] and r["root_id"] in live_roots]

        touched: set[str] = set()
        self.status.update(total=len(todo), phase="Reading tags")
        with ThreadPoolExecutor(4) as pool:
            for i in range(0, len(todo), 200):
                batch = todo[i:i + 200]
                rows = [r for r in pool.map(lambda p: self._read(p, *found[p][1:]), batch) if r]
                with self.db.write() as c:
                    for path, row in rows:
                        self._store(c, path, found[path][0], row, known)
                        touched.add(row["album_dir"])
                self.status["done"] = min(len(todo), i + len(batch))
                self._tell()

        with self.db.write() as c:
            for r in gone:
                c.execute("UPDATE tracks SET missing=1 WHERE id=? AND path=?", (r["id"], r["path"]))
                d = c.execute("SELECT album_dir FROM tracks WHERE id=?", (r["id"],)).fetchone()
                if d:
                    touched.add(d[0])
        if self.db.get("grouping", 0) < GROUPING:
            touched |= {r["album_dir"] for r in self.db.all("SELECT DISTINCT album_dir FROM tracks WHERE missing=0")}
            self.db.set("grouping", GROUPING)
        if touched:
            self.status.update(phase="Grouping albums", done=0, total=len(touched))
            for i, d in enumerate(sorted(touched)):
                self._group(d)
                self.status["done"] = i + 1
                self._tell()
            self._cleanup()
            self.reindex()
        stacks.refresh(self.db)
        if stale:
            with self.db.write() as c:  # give unmatched albums another chance
                c.execute("UPDATE albums SET enrich_state=NULL WHERE enrich_state='nomatch'")
            if live_roots:
                self.db.set("index_version", INDEX_VERSION)

    def _cue(self, folder: Path) -> dict:
        if folder not in self._cues:
            self._cues[folder] = read_cue(folder)
        return self._cues[folder]

    def _walk(self, root: dict, found: dict):
        seen = set()

        def fail(e: OSError):
            self._error(e.filename or root["path"], e.strerror or str(e))

        for d, dirs, files in os.walk(root["path"], followlinks=True, onerror=fail):
            try:
                st = os.stat(d)
            except OSError:
                dirs.clear()
                continue
            if (st.st_dev, st.st_ino) in seen:  # symlink loop
                dirs.clear()
                continue
            seen.add((st.st_dev, st.st_ino))
            dirs[:] = [x for x in dirs if not x.startswith((".", "$", "@eaDir"))]
            ext = lambda f: os.path.splitext(f)[1].lower()
            files = [f for f in files if not f.startswith(".")]
            whole = {}
            if any(ext(f) in (".cue", ".iso") for f in files):
                try:
                    album = parts.Folder(d, files, lambda f: ext(f) in tags.EXTENSIONS,
                                         lambda f: ext(f) in tags.UNREADABLE)
                    whole = album.songs
                    files = [f for f in files if f not in album.hidden]
                    for f, why in album.errors.items():
                        self._error(os.path.join(d, f), why)
                except (OSError, ValueError) as e:
                    self._error(d, f"The cue sheet here could not be used: {e}")
            for f in [*files, *whole]:
                if f not in whole and ext(f) not in tags.EXTENSIONS:
                    if ext(f) in tags.UNREADABLE:
                        self._error(os.path.join(d, f), f"{tags.UNREADABLE[ext(f)]} files ({ext(f)}) are not supported.")
                    continue
                p = os.path.join(d, f)
                try:
                    p.encode("utf-8")
                    s = os.stat(parts.file(p) if f in whole else p)
                except UnicodeEncodeError:
                    self._error(ascii(p), "The file name is not valid UTF-8; rename it to index it.")
                    continue
                except OSError as e:
                    self._error(p, e.strerror or str(e))
                    continue
                found[p] = (root["id"], s.st_size, max(s.st_mtime, whole.get(f, 0)))

    def _read(self, path: str, size: int, mtime: float):
        try:
            t = tags.read(path, self._cue(Path(path).parent))
        except Exception as e:  # anything at all can be wrong with a file on disk
            self._error(path, f"Not readable as audio: {e}")
            return None
        p = Path(path)
        d = tags.album_dir(p)
        artist = t.get("artist")
        if not artist and not t.get("albumartist"):
            artist = d.parent.name if self._looks_like_artist(d.parent) else UNKNOWN
        artist = artist or t["albumartist"]
        t.update(size=size, mtime=mtime, artist=artist, album_dir=str(d), album_tag=t.get("album"),
                 albumartist_tag=t.get("albumartist"), norm=norm_song(t["title"]))
        t["primary"] = _FEAT.sub("", t.get("artist_primary") or artist).strip() or artist
        return path, t

    def _looks_like_artist(self, d: Path) -> bool:
        roots = {r["path"] for r in self.db.all("SELECT path FROM roots")}
        return str(d) not in roots and any(str(d).startswith(r.rstrip("/") + "/") for r in roots)

    def _store(self, c, path: str, root_id: int, t: dict, known: dict):
        aid = self._artist(c, t["primary"], t.get("mb_artist"))
        values = [t.get(k) for k in _COLS]
        row_id = known[path]["id"] if path in known else None
        if row_id is None:
            # A file that moved keeps its identity, and so its playlists and history.
            for r in c.execute("SELECT id, path FROM tracks WHERE size=? AND norm=? "
                               "AND abs(duration-?)<0.01", (t["size"], t["norm"], t["duration"])):
                if not os.path.exists(parts.file(r["path"])):
                    row_id = r["id"]
                    break
        if row_id:
            sets = ",".join(f"{k}=?" for k in _COLS)
            c.execute(f"UPDATE tracks SET path=?, root_id=?, missing=0, artist_id=?, {sets} "
                      "WHERE id=?", (path, root_id, aid, *values, row_id))
        else:
            c.execute(f"INSERT INTO tracks (path, root_id, artist_id, added_at, {','.join(_COLS)}) "
                      f"VALUES ({','.join('?' * (4 + len(_COLS)))})",
                      (path, root_id, aid, time.time(), *values))

    @staticmethod
    def _artist(c, name: str, mbid: str | None = None) -> int:
        n = norm_artist(name)
        r = c.execute("SELECT id, mbid FROM artists WHERE norm=?", (n,)).fetchone()
        if r:
            if mbid and not r["mbid"]:
                c.execute("UPDATE artists SET mbid=? WHERE id=?", (mbid, r["id"]))
            return r["id"]
        return c.execute("INSERT INTO artists (name, norm, sort, mbid) VALUES (?,?,?,?)",
                         (name, n, n, mbid)).lastrowid

    # -- albums ------------------------------------------------------------

    def _group(self, folder: str):
        """Turn one folder's tracks into albums."""
        rows = self.db.all("SELECT * FROM tracks WHERE album_dir=?", folder)
        groups: dict[str, list[dict]] = defaultdict(list)
        named = Counter(r["album_tag"] for r in rows if r["album_tag"])
        is_root = self.db.value("SELECT 1 FROM roots WHERE path=?", folder)
        for r in rows:
            title = r["album_tag"]
            if not title:
                # Untagged strays join the folder's one album; otherwise use the folder name.
                title = (next(iter(named)) if len(named) == 1
                         else None if is_root else self._folder_title(folder))
            r["_title"] = title
            groups[norm(title) if title else ""].append(r)
        saved: set[int] = set()
        with self.db.write() as c:
            for g, items in groups.items():
                if not g:
                    by_artist = defaultdict(list)
                    for r in items:
                        by_artist[r["artist_id"]].append(r)
                    for aid, rs in by_artist.items():
                        self._save_album(c, folder, f"{folder}\n\n{aid}", "Loose tracks", rs, saved)
                    continue
                # Two different albums that share a title and a folder.
                split = defaultdict(list)
                owners = {norm_artist(r["albumartist_tag"]) for r in items if r["albumartist_tag"]}
                for r in items:
                    owner = norm_artist(r["albumartist_tag"]) if r["albumartist_tag"] else (
                        next(iter(owners)) if len(owners) == 1 else "")
                    split[owner].append(r)
                for owner in list(split):  # the same songs twice, as DSD and as PCM: two albums
                    kinds = defaultdict(list)
                    for r in split[owner]:
                        kinds[r["codec"] == "DSD"].append(r)
                    a, b = ({(r["disc"] or 1, r["track"]) for r in kinds[k] if not r["missing"]} for k in (True, False))
                    if len(a & b) > min(len(a), len(b)) / 2:
                        split[owner], split[f"{owner}\nDSD"] = kinds[False], kinds[True]
                for owner, rs in split.items():
                    title = Counter(r["_title"] for r in rs).most_common(1)[0][0]
                    key = f"{folder}\n{g}" + (f"\n{owner}" if len(split) > 1 else "")
                    self._save_album(c, folder, key, title, rs, saved)

    @staticmethod
    def _folder_title(folder: str) -> str:
        name = Path(folder).name.replace("_", " ")
        parent = Path(folder).parent.name
        name = re.sub(r"\s*[\[(](?:flac|mp3|wav|aiff?|\d{2,3}[- /]\d+.*?|\d+ ?k(?:bps)?)[^\])]*[\])]", "",
                      name, flags=re.I)
        name = re.sub(r"^\s*[\[(]?(?:19|20)\d{2}[\])]?\s*[-.]?\s+", "", name)
        name = re.sub(r"\s*[\[(](?:19|20)\d{2}[\])]\s*$", "", name)
        name = re.sub(r"\s*[\[(][^\])]*\b(?:mfsl|mofi|dcc|sacd|vinyl|lp|rip|remaster\w*|eac|lossless)\b"
                      r"[^\])]*[\])]", "", name, flags=re.I)
        if parent and name.lower().startswith(parent.lower() + " - "):
            name = name[len(parent) + 3:]
        return name.strip() or Path(folder).name

    def _save_album(self, c, folder: str, key: str, title: str, rows: list[dict], saved: set[int]):
        def common(k):
            v = Counter(r[k] for r in rows if r[k])
            return v.most_common(1)[0][0] if v else None

        if owner := common("albumartist_tag"):
            artist_id = self._artist(c, owner, common("mb_albumartist"))
        else:
            ids = Counter(r["artist_id"] for r in rows)
            top, n = ids.most_common(1)[0]
            artist_id = top if n >= len(rows) * 0.6 else self._artist(c, VARIOUS)
        date = common("date")
        if date is None:
            m = re.search(r"\b((?:19|20)\d{2})\b", Path(folder).name)
            date = m[1] if m else None
        cols = "id, cover, cover_source, identified"
        old = c.execute(f"SELECT {cols} FROM albums WHERE key=?", (key,)).fetchone()
        if old is None:
            # The folder was renamed or moved: keep the album row the tracks already had.
            prev = common("album_id")
            if prev and prev not in saved:  # not when that album was just split in two
                old = c.execute(
                    f"SELECT {cols} FROM albums WHERE id=? AND norm=? AND NOT EXISTS "
                    "(SELECT 1 FROM tracks WHERE album_id=albums.id AND album_dir<>?)",
                    (prev, norm(title), folder)).fetchone()
        fields = dict(key=key, title=title, norm=norm(title), artist_id=artist_id, dir=folder,
                      date=date, genre=common("genre"), label=common("label"))
        if od := common("original_date"):
            fields["original_date"] = od
        if mb := common("mb_release"):
            fields["mb_release"] = mb
        if old:
            album_id = old["id"]
            manual = old["identified"] == "manual"
            # Names found by identification stay; the lookup then reapplies track names.
            if manual or (old["identified"] and all(r["guessed"] & 4 for r in rows)):
                for k in ("title", "norm", "artist_id"):
                    del fields[k]
            if manual:
                fields.pop("mb_release", None)
            if manual or any(r["guessed"] for r in rows):
                fields["enrich_state"] = None
            for k in ("genre", "label", "date"):  # do not erase what enrichment supplied
                if fields[k] is None:
                    del fields[k]
            c.execute(f"UPDATE albums SET {','.join(k + '=?' for k in fields)} WHERE id=?",
                      (*fields.values(), album_id))
        else:
            fields["added_at"] = min(r["added_at"] for r in rows)
            album_id = c.execute(
                f"INSERT INTO albums ({','.join(fields)}) VALUES ({','.join('?' * len(fields))})",
                tuple(fields.values())).lastrowid
        saved.add(album_id)
        c.executemany("UPDATE tracks SET album_id=? WHERE id=?",
                      [(album_id, r["id"]) for r in rows])
        paths = [r["path"] for r in sorted(rows, key=lambda r: (r["disc"] or 1, r["track"] or 0))
                 if not r["missing"]]
        # A folder of unrelated songs has no single cover.
        got = self.art.find_local(Path(folder), paths) if title != "Loose tracks" else None
        if got:
            (cover, _, color), source = got
            c.execute("UPDATE albums SET cover=?, color=?, cover_source=? WHERE id=?",
                      (cover, color, source, album_id))

    def _cleanup(self):
        with self.db.write() as c:
            c.execute("DELETE FROM albums WHERE id NOT IN "
                      "(SELECT album_id FROM tracks WHERE album_id IS NOT NULL)")
            c.execute("DELETE FROM artists WHERE id NOT IN (SELECT artist_id FROM tracks WHERE "
                      "artist_id IS NOT NULL) AND id NOT IN (SELECT artist_id FROM albums)")

    def reindex(self):
        with self.db.write() as c:
            c.execute("DELETE FROM search")
            c.execute("""INSERT INTO search SELECT 'track', t.id, t.title,
                t.artist || ' ' || coalesce(al.title,'') || ' ' || coalesce(t.composer,'')
                FROM tracks t LEFT JOIN albums al ON al.id=t.album_id WHERE t.missing=0""")
            c.execute("""INSERT INTO search SELECT 'album', al.id, al.title, ar.name || ' ' ||
                coalesce(substr(coalesce(al.original_date, al.date),1,4),'')
                FROM albums al JOIN artists ar ON ar.id=al.artist_id WHERE EXISTS
                (SELECT 1 FROM tracks t WHERE t.album_id=al.id AND t.missing=0)""")
            c.execute("""INSERT INTO search SELECT 'artist', id, name, '' FROM artists WHERE id IN
                (SELECT artist_id FROM tracks WHERE missing=0 UNION SELECT al.artist_id FROM albums al
                 JOIN tracks t ON t.album_id=al.id WHERE t.missing=0)""")

    # -- folders -----------------------------------------------------------

    def add_root(self, path: str) -> None:
        p = str(Path(path).expanduser().resolve())
        if not os.path.isdir(p):
            raise ValueError("That folder does not exist on the server.")
        if not os.access(p, os.R_OK | os.X_OK):
            raise ValueError("Clanker's Liner Notes does not have permission to read that folder.")
        for r in self.db.all("SELECT path FROM roots"):
            if p == r["path"] or p.startswith(r["path"].rstrip("/") + "/"):
                raise ValueError(f"Already covered by {r['path']}.")
            if r["path"].startswith(p.rstrip("/") + "/"):
                raise ValueError(f"This folder contains {r['path']}. Remove that one first.")
        with self.db.write() as c:
            c.execute("INSERT INTO roots (path) VALUES (?)", (p,))

    def remove_root(self, root_id: int) -> None:
        """Hide a folder's music. Rows stay, so re-adding it restores playlists."""
        with self.db.write() as c:
            c.execute("UPDATE tracks SET missing=1 WHERE root_id=?", (root_id,))
            c.execute("DELETE FROM roots WHERE id=?", (root_id,))
        self.reindex()
