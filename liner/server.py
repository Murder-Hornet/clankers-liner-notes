"""HTTP API, WebSocket updates, static web app and LAN discovery."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import sys
import tempfile
import threading
import time
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from . import __version__, cast, effects, parts, receiver, stacks, stream, support, transfer, updates
from .art import ArtStore
from .connections import connections, making, related, who
from .db import Database
from .enrich import Enricher
from .library import Library
from .player import Player
from .scanner import Scanner

log = logging.getLogger("liner")
WEB = Path(__file__).parent / "web"
DISCOVERY_QUERY = b"LINER?"
_LOCAL_SUFFIXES = (".local", ".lan", ".home", ".internal", ".home.arpa", ".localdomain", ".ts.net")


def host_allowed(host: str, extra: list[str]) -> bool:
    """Only answer to names that can belong to a home network. This stops a
    public web page from reaching the server through DNS rebinding."""
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    name = name.strip("[]").lower().rstrip(".")
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return "." not in name or name.endswith(_LOCAL_SUFFIXES) or name in extra


def machine() -> str:
    """Tells this computer from others, whatever address or tunnel it is reached through.
    The desktop app works out the same value (this_machine there)."""
    try:
        ident = Path("/etc/machine-id").read_text().strip()
    except OSError:
        ident = ""
    return hashlib.sha256(f"liner {ident} {socket.gethostname()}".encode()).hexdigest()[:16]


def lan_address() -> str:
    """The address other machines would use. No packet is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


class StreamCache:
    """Songs prepared for phones and browsers. The oldest make room for new ones."""

    TYPES = {"flac": "audio/flac", "opus": "audio/ogg", "mp3": "audio/mpeg"}

    def __init__(self, root: Path, limit: int = 2 << 30):
        self.root, self.limit = root, limit
        self._locks: dict[str, asyncio.Lock] = {}
        self._few = asyncio.Semaphore(2)

    async def prepare(self, track: int, path: str, device: dict, kind: str, mp3: bool, most: int = 0) -> tuple[str, dict]:
        try:
            made = os.stat(parts.file(path)).st_mtime_ns
        except OSError:
            raise web.HTTPNotFound
        key = hashlib.sha1(f"{track} {path} {made} {kind} {mp3}{most or ''}".encode()).hexdigest()
        async with self._locks.setdefault(key, asyncio.Lock()):
            about = self.root / f"{key}.json"
            if not (about.exists() and (self.root / key).exists()):
                async with self._few:
                    info = await asyncio.to_thread(self._make, key, path, device, kind, mp3, most)
                about.write_text(json.dumps(info))
            os.utime(self.root / key)
            self._locks.pop(key, None)
            return key, json.loads(about.read_text())

    def _make(self, key, path, device, kind, mp3, most) -> dict:
        self.root.mkdir(parents=True, exist_ok=True)
        part = self.root / f"{key}.part"
        try:
            info = stream.to_file(path, device, kind, mp3, part, most)
            part.replace(self.root / key)
        finally:
            part.unlink(missing_ok=True)
        songs = sorted((f for f in self.root.iterdir() if not f.suffix), key=lambda f: f.stat().st_mtime, reverse=True)
        used = 0
        for i, f in enumerate(songs):
            used += f.stat().st_size
            if used > self.limit and i > 3:
                f.unlink()
                f.with_suffix(".json").unlink(missing_ok=True)
        return info


BACKGROUNDS = ("still", "record", "spectrum", "none")  # behind the now-playing screen


class App:
    def __init__(self, data: Path, port: int):
        data.mkdir(parents=True, exist_ok=True)
        self.port = port
        self.loop: asyncio.AbstractEventLoop | None = None
        self.sockets: set[web.WebSocketResponse] = set()
        self.displays: set[web.WebSocketResponse] = set()  # always-on screens; they only watch
        self._spectra: dict[int, bytes] = {}  # the last few songs
        self._analysing = asyncio.Lock()
        self._cache = StreamCache(data / "stream-cache")
        self.traffic = stream.Traffic()
        self._presets = threading.Lock()
        self.db = Database(data / "liner.db")
        stacks.refresh(self.db)
        self.art = ArtStore(data / "art")
        self.library = Library(self.db)
        self.scanner = Scanner(self.db, self.art, self.notify)
        self.enricher = Enricher(self.db, self.art, self.notify, self.scanner.reindex)
        self.player = Player(self.db, self.notify, self.enricher.now_playing)
        self.network = cast.Network(self.db, self.player.speakers, self.player._on_event, self._song_for)
        self.updates = updates.Updates(self.db, data, port, self.notify)
        self.receiver = receiver.Receiver(self.db, self.notify, lambda: bool(self.sockets - self.displays))

    # -- push updates ------------------------------------------------------

    def notify(self, **message):
        """Safe to call from any thread."""
        if self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._broadcast, message)

    def _broadcast(self, message: dict):
        text = json.dumps(message)
        for ws in list(self.sockets):
            asyncio.ensure_future(self._push(ws, text))

    async def _push(self, ws, text):
        try:
            await asyncio.wait_for(ws.send_str(text), 5)
        except (ConnectionError, asyncio.TimeoutError, RuntimeError):
            self.sockets.discard(ws)

    async def websocket(self, request):
        ws = web.WebSocketResponse(heartbeat=20, compress=True)
        await ws.prepare(request)
        if request.query.get("view") == "display":
            self.displays.add(ws)
        self.sockets.add(ws)
        try:
            await ws.send_str(json.dumps({
                "hello": {"version": __version__, "name": socket.gethostname(),
                          "address": f"http://{lan_address()}:{self.port}", "desktop": self._offer()},
                "display": self.db.get("display_background", BACKGROUNDS[0]), "update": self.updates.snapshot(),
                "player": await asyncio.to_thread(self.player.snapshot),
                "scan": self.scanner.status, "receiver": self.receiver.snapshot(), "effects": self.player.effects()}))
            async for msg in ws:
                if msg.type is WSMsgType.ERROR:
                    break
        finally:
            self.sockets.discard(ws)
            self.displays.discard(ws)
        return ws

    # -- lifecycle ---------------------------------------------------------

    async def startup(self, _):
        self.loop = asyncio.get_running_loop()
        self.enricher.start()
        self.receiver.start()
        self.updates.start()
        self._tasks = [asyncio.create_task(self._periodic_scan())]
        try:
            self._discovery, _ = await self.loop.create_datagram_endpoint(
                lambda: Discovery(self.port), local_addr=("0.0.0.0", self.port))
        except OSError as e:
            self._discovery = None
            log.warning("LAN discovery is off: %s", e)

    async def shutdown(self, _):
        self.player.speakers.hang_up()
        for ws in list(self.sockets):
            await ws.close()

    async def cleanup(self, _):
        for t in self._tasks:
            t.cancel()
        if self._discovery:
            self._discovery.close()
        self.enricher.stop()
        self.receiver.stop()
        self.updates.stop()
        await asyncio.to_thread(self.player.close)

    async def _periodic_scan(self):
        while True:
            await self.run_scan()
            await asyncio.sleep(60 * max(5, self.db.get("rescan_minutes", 30)))

    async def run_scan(self):
        if await asyncio.to_thread(self.scanner.scan):
            self.enricher.wake()

    # -- application -------------------------------------------------------

    def build(self) -> web.Application:
        app = web.Application(middlewares=[self.guard], client_max_size=4 << 20)
        app.on_startup.append(self.startup)
        app.on_shutdown.append(self.shutdown)
        app.on_cleanup.append(self.cleanup)
        r = app.router
        L, P, S, R = self.library, self.player, self.scanner, self.receiver

        def get(path, fn):
            r.add_get(path, self._json(fn))

        def post(path, fn):
            r.add_post(path, self._json(fn, body=True))

        def num(q, k, default, top=1000):
            try:
                return max(0, min(top, int(q.get(k, default))))
            except ValueError:
                return default

        get("/api/info", lambda q, m: {"app": "liner", "version": __version__,
                                       "name": socket.gethostname(), "machine": machine()})
        get("/api/clock", lambda q, m: {"now": time.monotonic()})  # what players in step agree on, see sync.py
        get("/api/player", lambda q, m: P.snapshot())
        get("/api/home", lambda q, m: L.home())
        get("/api/albums", lambda q, m: L.albums(q.get("sort", "artist"), num(q, "offset", 0, 10**9),
                                                 num(q, "limit", 120), q.get("dir"), q))
        get("/api/albums/total", lambda q, m: L.albums_total(q))
        get("/api/genres", lambda q, m: L.genres())
        get("/api/albums/{id}", lambda q, m: L.album(m["id"]))
        get("/api/albums/{id}/candidates",
            lambda q, m: self.enricher.candidates(m["id"], q.get("q", "")))
        post("/api/albums/{id}/identify",
             lambda b, m: self.enricher.identify_as(m["id"], str(b["release"])))
        post("/api/albums/{id}/prefer", self._changes_stacks(lambda b, m: stacks.prefer(self.db, m["id"])))
        post("/api/albums/{id}/apart", self._changes_stacks(lambda b, m: stacks.set_apart(self.db, m["id"], bool(b["on"]))))
        get("/api/artists", lambda q, m: L.artists())
        get("/api/artists/{id}", lambda q, m: L.artist(m["id"]))
        get("/api/artists/{id}/support", lambda q, m: self._support(m["id"]))
        post("/api/artists/{id}/support", self._set_support)
        get("/api/tracks", lambda q, m: L.tracks(q.get("sort", "title"), num(q, "offset", 0, 10**9),
                                                 num(q, "limit", 200), q.get("dir"), q))
        get("/api/tracks/total", lambda q, m: L.tracks_total(q))
        get("/api/tracks/facets", lambda q, m: L.track_facets())
        get("/api/tracks/{id}/connections", lambda q, m: connections(self.db, m["id"]))
        get("/api/albums/{id}/connections", lambda q, m: related(self.db, album=m["id"]))
        get("/api/artists/{id}/connections", lambda q, m: related(self.db, artist=m["id"]))
        get("/api/tracks/{id}/making", lambda q, m: making(self.db, m["id"]))
        get("/api/who/{id}", lambda q, m: self._who(m["id"]))
        get("/api/search", lambda q, m: L.search(q.get("q", "")))

        get("/api/playlists", lambda q, m: L.playlists())
        get("/api/playlists/{id}", lambda q, m: L.playlist(m["id"]))
        post("/api/playlists", self._new_playlist)
        post("/api/playlists/{id}/rename", self._changes_playlists(
            lambda b, m: L.rename_playlist(m["id"], b["name"])))
        post("/api/playlists/{id}/delete", self._changes_playlists(
            lambda b, m: L.delete_playlist(m["id"])))
        post("/api/playlists/{id}/add", self._changes_playlists(
            lambda b, m: L.add_to_playlist(m["id"], L.resolve(b))))
        post("/api/playlists/{id}/items", self._changes_playlists(
            lambda b, m: L.set_playlist_items(m["id"], [int(i) for i in b["items"]])))

        post("/api/play", lambda b, m: P.play(L.resolve(b), int(b.get("start", 0)), b.get("shuffle")))
        post("/api/queue/add", lambda b, m: P.add(L.resolve(b), bool(b.get("next"))))
        post("/api/queue/remove", lambda b, m: P.remove(b["qid"]))
        post("/api/queue/move", lambda b, m: P.move(b["qid"], int(b["to"])))
        post("/api/queue/jump", lambda b, m: P.jump(b["qid"]))
        post("/api/queue/clear", lambda b, m: P.clear())
        for name, fn in {"toggle": P.toggle, "play": P.resume, "pause": P.pause, "next": P.next,
                         "previous": P.previous, "stop": P.stop}.items():
            post(f"/api/player/{name}", lambda b, m, fn=fn: fn())
        post("/api/player/seek", lambda b, m: P.seek(float(b["position"])))
        post("/api/player/repeat", lambda b, m: P.set_repeat(b["mode"]))
        post("/api/player/shuffle", lambda b, m: P.set_shuffle(bool(b["on"])))
        post("/api/player/volume", lambda b, m: P.set_volume(int(b["percent"]), b.get("id")))

        get("/api/devices", lambda q, m: P.devices())
        get("/api/effects", lambda q, m: {"effects": effects.EFFECTS, "own": self.db.get("effects_presets", {}), "now": self.player.effects()})
        post("/api/effects", self._set_effects)
        post("/api/effects/preset", self._effects_preset)
        get("/api/bandwidth", lambda q, m: self.traffic.report(self._listener()))
        post("/api/output", lambda b, m: P.select_output(b["id"]))
        post("/api/output/room", lambda b, m: P.set_room(b["id"], bool(b["on"])))
        post("/api/network/find", self._find_speakers)
        post("/api/network/forget", self._forget_speaker)
        post("/api/output/prefs", lambda b, m: P.set_output_prefs(b["id"], **{
            k: bool(b[k]) for k in ("allow_conversion", "volume_control", "dop") if k in b},
            **({"transport": str(b["transport"])} if "transport" in b else {}),
            **({"trim_ms": max(-3000, min(3000, int(b["trim_ms"])))} if "trim_ms" in b else {})))

        get("/api/receiver", lambda q, m: {"receiver": R.snapshot(), "auto": R.auto})
        post("/api/receiver", lambda b, m: R.configure(b.get("host"), b.get("limit")))
        post("/api/receiver/find", lambda b, m: {"found": receiver.find()})
        post("/api/receiver/step", lambda b, m: R.step(float(b["db"])))
        post("/api/receiver/mute", lambda b, m: R.mute(bool(b["on"])))
        post("/api/receiver/forget", lambda b, m: R.forget())

        get("/api/update", lambda q, m: self.updates.snapshot())
        post("/api/update/check", lambda b, m: self.updates.check())
        post("/api/update/install", lambda b, m: self.updates.install())
        post("/api/update/daily", lambda b, m: self.updates.set_daily(bool(b["on"])))

        get("/api/library", lambda q, m: self._library_info())
        get("/api/browse", lambda q, m: self._browse(q.get("path")))
        post("/api/library/roots", self._add_root)
        post("/api/library/roots/remove", self._remove_root)
        post("/api/library/scan", lambda b, m: self._start_scan())
        post("/api/library/settings", self._settings)
        post("/api/refresh", lambda b, m: self.enricher.refresh(b["kind"], int(b["id"])))

        r.add_get("/ws", self.websocket)
        r.add_get("/ws/speaker", P.speakers.websocket)
        r.add_get("/api/tracks/{id}/stream", self._stream)
        r.add_get("/api/tracks/{id}/prepare", self._prepare)
        r.add_get(r"/stream/{key:[0-9a-f]{40}}{kind:(\.(flac|mp3|ogg))?}", self._stream_file)
        r.add_get("/api/tracks/{id}/spectrum", self._spectrum)
        r.add_get("/art/{key}", self._art)
        r.add_get("/api/metadata/export", self._export)
        r.add_post("/api/metadata/import", self._import)
        r.add_get("/download/liner-desktop.deb", self._deb)
        r.add_get("/download/liner-player.deb", self._headless)
        r.add_get("/", self._index)
        r.add_get("/display", self._display)
        r.add_static("/", WEB)
        return app

    @web.middleware
    async def guard(self, request, handler):
        if not host_allowed(request.host, self.db.get("allowed_hosts", [])):
            raise web.HTTPForbidden(text="This host name is not allowed. See README: allowed hosts.")
        origin = request.headers.get("Origin")
        # Songs and covers may be fetched by a Chromecast, which is a web page of its own.
        fetched = request.method in ("GET", "HEAD") and request.path.startswith(("/stream/", "/art/"))
        if origin and not fetched and origin.split("://", 1)[-1] != request.host:
            raise web.HTTPForbidden(text="Cross-site requests are not allowed.")
        kind = "application/zip" if request.path == "/api/metadata/import" else "application/json"
        if request.method == "POST" and request.content_type != kind:
            raise web.HTTPUnsupportedMediaType(text="Send JSON.")
        resp = await handler(request)
        if not resp.prepared:
            resp.headers.setdefault("Cache-Control", "no-cache")
            resp.headers["X-Content-Type-Options"] = "nosniff"
            resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        return resp

    def _json(self, fn, body=False):
        async def handler(request):
            m = {k: int(v) if v.isdigit() else -1 for k, v in request.match_info.items()}
            try:
                arg = (await request.json() if request.can_read_body else {}) if body else request.query
                if body and not isinstance(arg, dict):
                    raise ValueError("Send a JSON object.")
                result = await asyncio.to_thread(fn, arg, m)
            except KeyError as e:
                return web.json_response({"error": f"Missing field {e}."}, status=400)
            except (ValueError, TypeError) as e:
                return web.json_response({"error": str(e)}, status=400)
            if result is None and not body:
                return web.json_response({"error": "Not found."}, status=404)
            return web.json_response({"ok": True} if result is None else result)
        return handler

    # -- handlers ----------------------------------------------------------

    def _new_playlist(self, b, _):
        ids = self.library.resolve(b) if set(b) & {"tracks", "album", "artist", "playlist"} else []
        pid = self.library.create_playlist(b["name"], ids)
        self.notify(playlists=True)
        return {"id": pid}

    def _changes_playlists(self, fn):
        def run(b, m):
            fn(b, m)
            self.notify(playlists=True)
        return run

    def _changes_stacks(self, fn):
        def run(b, m):
            fn(b, m)
            self.notify(stacks=True)
        return run

    def _song_for(self, track: int, kind: str, speaker) -> dict:
        """A song as a file that a Sonos player or Chromecast can fetch. Called from its thread."""
        t = self.db.one("SELECT t.path, t.title, t.artist, al.title AS album, al.cover FROM tracks t "
                        "LEFT JOIN albums al ON al.id=t.album_id WHERE t.id=?", track)
        if not t:
            raise FileNotFoundError("The song is no longer in the library.")
        make = self._cache.prepare(track, t["path"], {"kind": "shared"}, kind if kind != "pcm" else "flac", speaker.MP3, speaker.MOST)
        try:
            key, about = asyncio.run_coroutine_threadsafe(make, self.loop).result(180)
        except web.HTTPException:
            raise FileNotFoundError("The file is missing.") from None
        except (OSError, RuntimeError) as e:
            raise ValueError(str(e)) from e
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:  # our address, as the speaker sees it
            s.connect(cast.split(speaker.host, 9))
            here = f"http://{s.getsockname()[0]}:{self.port}"
        end = {"flac": "flac", "mp3": "mp3", "opus": "ogg"}[about["sent"]]
        return {"url": f"{here}/stream/{key}.{end}", "about": about, "type": StreamCache.TYPES[about["sent"]],
                "cover": f"{here}/art/{t['cover']}?s=640" if t["cover"] else None, "info": t}

    def _find_speakers(self, b, _):
        if b.get("host"):
            hosts = [receiver.clean_address(str(b["host"]))]
        else:
            hosts = receiver.neighbours()
        return {"found": [{"ref": a["ref"], "name": a["name"]} for a in self.network.find(hosts)]}

    def _forget_speaker(self, b, _):
        ref = str(b["ref"])
        if (self.db.get("output") or {}).get("speaker") == ref:
            raise ValueError("Choose another output first.")
        self.network.forget(ref)

    def _library_info(self):
        return {"roots": self.db.all("SELECT * FROM roots ORDER BY path"),
                "counts": self.library.counts(), "scan": self.scanner.status,
                "enrich": self.enricher.progress(), "online": self.db.get("online", True),
                "contact": self.db.get("contact", ""),
                "receiver_auto": self.receiver.auto,
                "display": self.db.get("display_background", BACKGROUNDS[0]),
                "desktop_package": self._deb_path() is not None,
                "player_package": self._player_deb() is not None,
                "players": sorted(({"name": s.name, "version": s.version} for s in list(self.player.speakers.all.values())
                                   if s.headless and s.outbox), key=lambda p: p["name"]),
                "home": str(Path.home())}

    def _settings(self, b, _):
        if "online" in b:
            self.db.set("online", bool(b["online"]))
            self.enricher.wake()
        if "contact" in b:
            self.enricher.set_contact(str(b["contact"]))
        if "display" in b:
            if b["display"] not in BACKGROUNDS:
                raise ValueError("Unknown background.")
            self.db.set("display_background", b["display"])
            self.notify(display=b["display"])

    def _set_effects(self, b, _):
        now = self.player.set_effects(b)
        self.notify(**{"effects": now, "effects_by": str(b.get("by", ""))[:40]})
        return {"ok": True}

    def _effects_preset(self, b, _):
        """Keep the settings of one effect under a name of the listener's, or forget them."""
        kind, name = b["id"], " ".join(str(b["name"]).split())[:40]
        if kind not in effects.EFFECTS or not name or name in effects.EFFECTS[kind]["presets"]:
            raise ValueError("Please choose another name.")
        with self._presets:
            own = self.db.get("effects_presets", {})
            mine = own.setdefault(kind, {})
            if b.get("set") is None:
                mine.pop(name, None)
            elif len(mine) >= 100 and name not in mine:
                raise ValueError("That is a lot of presets. Please delete some first.")
            else:
                mine[name] = effects.clean_settings(kind, b["set"])
            self.db.set("effects_presets", own)
        return own

    def _listener(self) -> str | None:
        """The other computer or phone that is playing, if any. For several rooms, the first."""
        return next((o["speaker"] for o in self.player._outputs() if o.get("speaker")), None)

    def _count(self, who: str | None, size: int):
        if who and who == self._listener():  # not what a device that has just stopped playing still fetches
            self.traffic.add(who, size)

    async def _stream(self, request):
        """A song for the desktop app that is playing it. See stream.py."""
        try:
            track, start = int(request.match_info["id"]), float(request.query.get("start", 0))
        except ValueError:
            raise web.HTTPNotFound
        path = await asyncio.to_thread(self.db.value, "SELECT path FROM tracks WHERE id=?", track)
        if not path or not os.path.exists(parts.file(path)):
            raise web.HTTPNotFound
        who = self._listener()
        blocks = stream.send(path, self.player.config_for(request.query.get("to")), request.query.get("format", "flac"), start)
        step = lambda: next(blocks, None)  # noqa: E731
        resp = web.StreamResponse(headers={"Content-Type": "application/octet-stream", "Cache-Control": "no-store"})
        try:
            try:
                block = await asyncio.to_thread(step)
            except (OSError, RuntimeError, ValueError) as e:
                raise web.HTTPUnprocessableEntity(text=str(e))
            await resp.prepare(request)
            while block is not None:
                await resp.write(block)
                self._count(who, len(block))
                block = await asyncio.to_thread(step)
            await resp.write_eof()
        except (OSError, RuntimeError, ValueError) as e:
            if not resp.prepared:
                raise
            log.info("stream of %s stopped: %s", track, e)  # the other side sees it is incomplete
            if request.transport:
                request.transport.abort()
        finally:
            await asyncio.to_thread(blocks.close)
        return resp

    async def _prepare(self, request):
        """Make a song ready for a browser to play, and say where it is."""
        q = request.query
        path = await asyncio.to_thread(self.db.value, "SELECT path FROM tracks WHERE id=?",
                                       int(request.match_info["id"]) if request.match_info["id"].isdigit() else -1)
        if not path:
            raise web.HTTPNotFound
        kind = q.get("format", "")
        try:
            key, about = await self._cache.prepare(int(request.match_info["id"]), path, {"kind": "shared"}, kind, "mp3" in q)
        except (OSError, RuntimeError, ValueError) as e:
            raise web.HTTPUnprocessableEntity(text=str(e))
        return web.json_response({"url": f"/stream/{key}", "source": about})

    async def _stream_file(self, request):
        key = request.match_info["key"]
        about = self._cache.root / f"{key}.json"
        if not re.fullmatch(r"[0-9a-f]{40}", key) or not about.exists():
            raise web.HTTPNotFound
        kind = json.loads(about.read_text())["sent"]
        try:
            file = await asyncio.to_thread(open, self._cache.root / key, "rb")
        except OSError:
            raise web.HTTPNotFound
        with file:  # sent by hand, and not as a FileResponse, to count what goes out
            size, who = os.fstat(file.fileno()).st_size, self._listener()
            headers = {"Content-Type": StreamCache.TYPES[kind], "Cache-Control": "private, max-age=86400",
                       "Accept-Ranges": "bytes"}
            try:
                asked = request.http_range
                start, stop, _ = asked.indices(size)
                if asked.start is not None and start >= stop:
                    raise ValueError
            except ValueError:
                raise web.HTTPRequestRangeNotSatisfiable(headers={"Content-Range": f"bytes */{size}"})
            partial = asked.start is not None
            if partial:
                headers["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
            resp = web.StreamResponse(status=206 if partial else 200, headers=headers)
            resp.content_length = stop - start
            await resp.prepare(request)
            if request.method != "HEAD":
                file.seek(start)
                while start < stop and (data := await asyncio.to_thread(file.read, min(65536, stop - start))):
                    try:
                        await resp.write(data)
                    except ConnectionResetError:  # the listener skipped on, which is no error
                        return resp
                    self._count(who, len(data))
                    start += len(data)
            await resp.write_eof()
            return resp

    async def _spectrum(self, request):
        """See spectrum.py. One song at a time, and the last few are kept."""
        try:
            track = int(request.match_info["id"])
        except ValueError:
            raise web.HTTPNotFound
        async with self._analysing:
            if track not in self._spectra:
                path = await asyncio.to_thread(self.db.value, "SELECT path FROM tracks WHERE id=?", track)
                if not path:
                    raise web.HTTPNotFound
                p = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "liner.spectrum", path, cwd=Path(__file__).parent.parent,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                try:
                    out, _ = await asyncio.wait_for(p.communicate(), 120)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    p.kill()
                    raise
                if p.returncode:
                    raise web.HTTPNotFound
                while len(self._spectra) >= 4:
                    self._spectra.pop(next(iter(self._spectra)))
                self._spectra[track] = out
            data = self._spectra[track]
        return web.Response(body=data, content_type="application/octet-stream")

    @staticmethod
    def _browse(path):
        """Folder names only, for choosing where the music lives."""
        p = Path(path or Path.home()).resolve()
        try:
            dirs = sorted((d.name for d in p.iterdir()
                           if d.is_dir() and not d.name.startswith(".")), key=str.casefold)
        except OSError as e:
            raise ValueError(e.strerror or str(e))
        return {"path": str(p), "parent": None if p.parent == p else str(p.parent), "dirs": dirs}

    def _start_scan(self):
        asyncio.run_coroutine_threadsafe(self.run_scan(), self.loop)

    def _add_root(self, b, _):
        self.scanner.add_root(b["path"])
        self._start_scan()

    def _remove_root(self, b, _):
        self.scanner.remove_root(int(b["id"]))
        self.notify(scan=self.scanner.status)

    async def _art(self, request):
        try:
            size = int(request.query.get("s", 320))
        except ValueError:
            size = 320
        p = await asyncio.to_thread(self.art.sized, request.match_info["key"], size)
        if not p:
            raise web.HTTPNotFound
        return web.FileResponse(p, headers={
            "Content-Type": "image/webp", "Cache-Control": "public, max-age=31536000, immutable"})

    async def _index(self, _):
        return web.FileResponse(WEB / "index.html")

    def _support(self, ref: int):
        ar = self.db.one("SELECT id, name, norm, links, links_at, own_link FROM artists WHERE id=?", ref)
        if not ar:
            return None
        if not ar["links_at"] and self.db.get("online", True):
            self.enricher.want_links(ref)
        return {"id": ref, "name": ar["name"], "own": ar["own_link"], "links": support.shown(ar)}

    def _set_support(self, b, m):
        url = str(b.get("url") or "").strip()
        if url and "://" not in url:
            url = "https://" + url
        if url and not support.valid(url):
            raise ValueError("Enter a web address, such as https://www.patreon.com/name.")
        with self.db.write() as c:
            c.execute("UPDATE artists SET own_link=? WHERE id=?", (url or None, m["id"]))
        self.notify(enriched={"kind": "support", "id": m["id"]})

    def _who(self, ref: int):
        w = who(self.db, ref)
        if w and w["pending"] and self.db.get("online", True):
            self.enricher.look_up(ref)
        return w

    async def _export(self, request):
        """Everything that was looked up, as one file for another server."""
        with tempfile.NamedTemporaryFile(dir=self.art.root.parent, prefix="export-", suffix=".tmp") as f:
            await asyncio.to_thread(transfer.export, self.db, self.art, Path(f.name))
            resp = web.StreamResponse(headers={
                "Content-Type": "application/zip", "Cache-Control": "no-store",
                "Content-Length": str(os.path.getsize(f.name)), "X-Content-Type-Options": "nosniff",
                "Content-Disposition": f'attachment; filename="liner-notes-{time.strftime("%Y-%m-%d")}.zip"'})
            await resp.prepare(request)
            with open(f.name, "rb") as whole:
                while chunk := await asyncio.to_thread(whole.read, 1 << 20):
                    await resp.write(chunk)
            await resp.write_eof()
            return resp

    async def _import(self, request):
        if self.scanner.status["running"]:
            return web.json_response({"error": "Wait until the scan of your music has finished, then import."}, status=400)
        with tempfile.NamedTemporaryFile(dir=self.art.root.parent, prefix="import-", suffix=".tmp") as f:
            size = 0
            async for chunk in request.content.iter_chunked(1 << 20):
                size += len(chunk)
                if size > 20 << 30:
                    return web.json_response({"error": "That file is too large."}, status=400)
                await asyncio.to_thread(f.write, chunk)
            f.flush()
            try:
                got = await asyncio.to_thread(transfer.load, self.db, self.art, Path(f.name))
            except ValueError as e:
                return web.json_response({"error": str(e)}, status=400)
        await asyncio.to_thread(self.scanner.reindex)
        await asyncio.to_thread(stacks.refresh, self.db)
        self.enricher.wake()
        return web.json_response(got)

    async def _display(self, _):
        return web.FileResponse(WEB / "display.html")

    @staticmethod
    def _deb_path() -> Path | None:
        for d in (Path(__file__).parent.parent / "dist", Path(os.environ.get("LINER_DIST", "/x"))):
            if (d / "liner-desktop.deb").exists():
                return d / "liner-desktop.deb"
        return None

    def _player_deb(self) -> Path | None:
        p = (d := self._deb_path()) and d.with_name("liner-player.deb")
        return p if p and p.exists() else None

    async def _headless(self, _):
        if not (p := self._player_deb()):
            raise web.HTTPNotFound
        return web.FileResponse(p, headers={"Content-Type": "application/vnd.debian.binary-package", "Cache-Control": "no-cache"})

    async def _deb(self, _):
        p = self._deb_path()
        if not p:
            raise web.HTTPNotFound
        return web.FileResponse(p, headers={
            "Content-Type": "application/vnd.debian.binary-package",
            "Cache-Control": "no-cache",
            "Content-Disposition": f'attachment; filename="{self._deb_name()}"'})

    def _offer(self) -> dict | None:
        """The desktop app this server hands out: its version, and a checksum of its code."""
        p = self._deb_path()
        try:
            offer = json.loads(p.with_suffix(".json").read_text()) if p else None
            return {"version": str(offer["version"]), "build": str(offer["build"])} if offer else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _deb_name(self) -> str:
        offer = self._offer()
        return f"liner-desktop_{offer['version']}_all.deb" if offer else "liner-desktop.deb"


class Discovery(asyncio.DatagramProtocol):
    """Answers the desktop client's 'is anyone there?' broadcast."""

    def __init__(self, port: int):
        self.port = port

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if data.strip() == DISCOVERY_QUERY:
            self.transport.sendto(json.dumps({
                "app": "liner", "name": socket.gethostname(), "port": self.port}).encode(), addr)
