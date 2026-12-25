"""Other computers that offer their sound cards: desktop apps that are open somewhere.

Each keeps one web socket. Engine commands go down it and engine events come back, so to the
player such a computer is just another engine. Losing the connection for a few seconds is
harmless, because the engine there has half a minute of music in hand.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading

from aiohttp import WSMsgType, web

log = logging.getLogger("liner.speakers")
GRACE = 45.0  # seconds; the other computer falls silent by itself just before
GRACE_BROWSER = 180.0  # phones hold whole songs and lose their network more often
MOST = 32
REPLACED, RESTARTING = 4001, 1001  # why we hang up; the other side returns after the second


class Speaker:
    def __init__(self, ref: str, name: str):
        self.id, self.name = ref, name
        self.session = None
        self.sent = 0  # commands so far, to notice when some got lost on the way
        self.devices: list[dict] = []
        self.effects = self.sync = self.volume = False  # older desktop apps cannot do these
        self.headless = False  # a player without a screen: liner-player
        self.version: str | None = None
        self.outbox: asyncio.Queue | None = None  # None while not connected
        self.listed = threading.Event()
        self.leaving: asyncio.TimerHandle | None = None


def _devices(value) -> list[dict]:
    """What another computer says about its outputs, reduced to what we use."""
    out = []
    for d in value if isinstance(value, list) else ():
        if not isinstance(d, dict) or not isinstance(d.get("id"), str) or d.get("kind") not in ("hardware", "shared"):
            continue
        caps = d.get("caps")
        if isinstance(caps, dict):
            caps = {"rates": [int(r) for r in caps.get("rates", [])][:32], "bits": int(caps.get("bits") or 0),
                    "channels": [int(c) for c in caps.get("channels", [])][:32]}
        else:
            caps = None
        out.append({"id": d["id"][:300], "kind": d["kind"], "name": str(d.get("name"))[:120], "card": str(d.get("card"))[:120],
                    "card_index": d["card_index"] if isinstance(d.get("card_index"), int) else None,
                    "connected": bool(d.get("connected")), "busy": bool(d.get("busy")), "caps": caps})
    return out[:64]


class Speakers:
    def __init__(self, on_event, on_back, on_gone):
        self.on_event, self.on_back, self.on_gone = on_event, on_back, on_gone
        self.all: dict[str, Speaker] = {}
        self.network: dict[str, object] = {}  # Sonos and Chromecast, see cast.py
        self.loop: asyncio.AbstractEventLoop | None = None

    # -- used by the player, from any thread ---------------------------------

    def connected(self, ref: str) -> bool:
        s = self.all.get(ref)
        return ref in self.network or bool(s and s.outbox)

    def name(self, ref: str) -> str | None:
        s = self.network.get(ref) or self.all.get(ref)
        return s and s.name

    def effects(self, ref: str) -> bool:
        s = self.all.get(ref)
        return bool(s and s.effects)

    def can(self, ref: str, what: str) -> bool:
        s = self.all.get(ref)
        return bool(s and getattr(s, what))

    def send(self, ref: str, message: dict) -> bool:
        if ref in self.network:
            self.network[ref].send(message)
            return True
        s = self.all.get(ref)
        box = s and s.outbox
        if not box or not self.loop:
            return False
        if message["cmd"] != "devices":
            s.sent += 1
            message = {**message, "n": s.sent}
        self.loop.call_soon_threadsafe(box.put_nowait, json.dumps(message))
        return True

    def list(self, skip: dict[str, str] | None = None) -> list[tuple[Speaker, list[dict]]]:
        """Every connected computer and its outputs as they are now. `skip` has those in use."""
        here = [s for s in list(self.all.values()) if s.outbox]
        for s in here:
            s.listed.clear()
            self.send(s.id, {"cmd": "devices", "skip": (skip or {}).get(s.id)})
        for s in here:
            s.listed.wait(4)
        return [(s, s.devices) for s in here + list(self.network.values())]

    def hang_up(self):
        """The server is stopping. Runs in the event loop."""
        for s in self.all.values():
            if s.outbox:
                s.outbox.put_nowait(RESTARTING)

    # -- the connection --------------------------------------------------------

    async def websocket(self, request):
        self.loop = asyncio.get_running_loop()
        ws = web.WebSocketResponse(heartbeat=15, max_msg_size=1 << 20)
        await ws.prepare(request)
        s = writer = None
        box: asyncio.Queue = asyncio.Queue()
        try:
            hello = await ws.receive_json(timeout=10)
            ref = hello["id"]
            if not re.fullmatch(r"[0-9a-f]{16}", ref) or (ref not in self.all and len(self.all) >= MOST):
                raise ValueError
            s = self.all.get(ref) or self.all.setdefault(ref, Speaker(ref, ""))
            s.name, s.devices = str(hello["name"])[:80] or "Computer", _devices(hello["devices"])
            for what in ("effects", "sync", "volume", "headless"):
                setattr(s, what, bool(hello.get(what)))
            s.version = v if re.fullmatch(r"[\d.]{1,20}", v := str(hello.get("version"))) else None
            same = s.session == hello["session"] and hello.get("seen") == s.sent
            s.session = hello["session"]
            if s.leaving:
                s.leaving.cancel()
                s.leaving = None
            if s.outbox:  # an older connection of the same app that has not noticed yet
                s.outbox.put_nowait(REPLACED)
            s.outbox = box
            writer = asyncio.ensure_future(self._write(ws, box))
            await asyncio.to_thread(self.on_back, ref, same)
            async for msg in ws:
                if msg.type is not WSMsgType.TEXT:
                    break
                e = json.loads(msg.data)
                if e.get("event") == "bye":
                    s.session = None
                    break
                if e.get("event") == "devices":
                    s.devices = _devices(e.get("devices"))
                    s.listed.set()
                elif e.get("event"):
                    await asyncio.to_thread(self._event, ref, e)
        except (ValueError, KeyError, TypeError, AttributeError, asyncio.TimeoutError):
            log.info("a speaker connection was not understood")
        finally:
            if writer:
                writer.cancel()
            if s and s.outbox is box:
                s.outbox = None
                s.leaving = self.loop.call_later(self._grace(s), self._gone, s)
        return ws

    def _event(self, ref: str, e: dict):
        try:
            self.on_event(e, ref)
        except Exception:
            log.exception("event from another computer")

    @staticmethod
    def _grace(s: Speaker) -> float:
        if not s.session:  # it said goodbye
            return 0
        return GRACE_BROWSER if any(d["id"] == "browser" for d in s.devices) else GRACE

    def _gone(self, s: Speaker):
        s.leaving = None
        if not s.outbox:
            self.all.pop(s.id, None)
            self.loop.run_in_executor(None, self.on_gone, s.id, s.name)

    @staticmethod
    async def _write(ws, box):
        try:
            while isinstance(text := await box.get(), str):
                await ws.send_str(text)
            await ws.close(code=text)
        except (ConnectionError, RuntimeError):
            pass
