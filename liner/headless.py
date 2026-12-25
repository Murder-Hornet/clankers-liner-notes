"""A player without a screen: a Raspberry Pi or other small computer that plays for the server.

    liner-player                      find the server on this network, and play for it
    liner-player --server musicbox    or say where it is
    liner-player --list               show this computer's sound outputs

It appears under "Play on" in the app, where its output, volume and rooms are chosen. The engine
is the one the server and the desktop app use (see speaker.py).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import signal
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener
from . import __version__

PORT = 4680
COMMANDS = {"device", "play", "upcoming", "pause", "resume", "seek", "stop", "devices", "effects", "volume", "due"}
ALONE = 40  # seconds that music goes on without word from the server, which gives up on us at 45
log = logging.getLogger("liner-player")
_web = build_opener(ProxyHandler({}))


def this_machine() -> str:
    """The same value as machine() in server.py."""
    try:
        ident = Path("/etc/machine-id").read_text().strip()
    except OSError:
        ident = ""
    return hashlib.sha256(f"liner {ident} {socket.gethostname()}".encode()).hexdigest()[:16]


def info(base: str, timeout=3.0) -> dict | None:
    """What answers at `base`, if it is one of our servers."""
    try:
        with _web.open(f"{base}/api/info", timeout=timeout) as r:
            m = json.loads(r.read(4096))
        return m if isinstance(m, dict) and m.get("app") == "liner" else None
    except (OSError, URLError, ValueError):
        return None


def normalize(address: str) -> str:
    """'musicbox' -> 'http://musicbox:4680'"""
    u = urlsplit(address if "://" in address else "http://" + address)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError(f"“{address}” is not an address.")
    host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
    return f"{u.scheme}://{host}:{u.port or (443 if u.scheme == 'https' else PORT)}"


def discover(port=PORT) -> list[str]:
    """Servers on this network: first by asking everyone at once, then, because firewalls often
    drop such questions, by trying each nearby address."""
    found = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.3)
        try:
            s.sendto(b"LINER?", ("255.255.255.255", port))
        except OSError:
            pass
        end = time.monotonic() + 1.2
        while time.monotonic() < end:
            try:
                data, addr = s.recvfrom(2048)
                m = json.loads(data)
                if m.get("app") == "liner":
                    found.append(f"http://{addr[0]}:{int(m['port'])}")
            except (OSError, ValueError, KeyError, AttributeError, TypeError):
                continue
    if found:
        return sorted(set(found))
    from .receiver import neighbours

    def look(host):
        try:
            socket.create_connection((host, port), 1).close()
        except OSError:
            return None
        return f"http://{host}:{port}" if info(f"http://{host}:{port}") else None
    with ThreadPoolExecutor(64) as crew:
        return [b for b in crew.map(look, neighbours()) if b]


class Player:
    """Joins the engine to the server. The engine keeps playing while the connection is away."""

    def __init__(self, server: str, name: str, ref: str, engine=None):
        self.server, self.name, self.ref = server, name, ref
        self.life = secrets.token_hex(8)  # tells the server whether this is still the same engine
        self.seen, self.ws, self.track, self.lost = 0, None, None, time.monotonic()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.outbox: asyncio.Queue | None = None
        self.listed = None
        if engine is None:
            from .speaker import Speaker
            engine = Speaker(self.emit, server)
            for work in (engine.decode_loop, engine.output_loop):
                threading.Thread(target=self._must, args=(work,), daemon=True).start()
        self.engine = engine

    @staticmethod
    def _must(work):
        """Without its engine this program is of no use; systemd starts it again."""
        try:
            work()
        except BaseException:
            logging.exception("the audio engine failed")
            os._exit(1)

    def emit(self, **e):
        """From the engine's threads."""
        if self.loop:
            self.loop.call_soon_threadsafe(self._emitted, e)

    def _emitted(self, e: dict):
        kind = e["event"]
        if kind == "devices":
            self.listed = e
        elif kind == "track":
            self.track = e
            log.info("playing at %s Hz", e["output"]["rate"])
        elif kind in ("ended", "error"):
            self.track = None
            if kind == "error":
                log.warning("%s", e.get("message"))
        if self.ws and self.outbox:
            self.outbox.put_nowait(json.dumps(e))

    def command(self, m: dict):
        name = m.pop("cmd", None)
        self.seen = m.pop("n", self.seen)
        if name not in COMMANDS:
            return
        if name in ("play", "stop"):
            self.track = None
        try:
            getattr(self.engine, f"cmd_{name}")(**m)
        except Exception:  # a bad command must not stop the music
            log.exception("command %s", name)

    async def run(self):
        import aiohttp
        self.loop = asyncio.get_running_loop()
        self.engine.cmd_devices()
        while self.listed is None:
            await asyncio.sleep(0.05)
        asyncio.ensure_future(self._mind())
        told = None
        async with aiohttp.ClientSession() as session:
            while True:
                try:
                    async with session.ws_connect(self.server + "/ws/speaker", heartbeat=10, max_msg_size=4 << 20) as ws:
                        if told != "in":
                            log.info("connected to %s as “%s”", self.server, self.name)
                            told = "in"
                        await self._talk(ws)
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
                    if told != "out":
                        log.warning("no connection to %s (%s); trying again until there is", self.server, e)
                        told = "out"
                finally:
                    if self.ws:
                        self.ws, self.lost = None, time.monotonic()
                await asyncio.sleep(1.5)

    async def _talk(self, ws):
        self.outbox = asyncio.Queue()
        await ws.send_json({"id": self.ref, "name": self.name, "session": self.life, "seen": self.seen, "headless": True, "version": __version__,
                            **{k: v for k, v in self.listed.items() if k != "event"}})
        self.ws = ws
        if self.track:  # it may have changed while we were cut off
            await ws.send_json(self.track)

        async def write():
            while True:
                await ws.send_str(await self.outbox.get())
        writer = asyncio.ensure_future(write())
        try:
            async for msg in ws:
                if msg.type.name != "TEXT":
                    break
                m = json.loads(msg.data)
                if isinstance(m, dict):
                    await asyncio.to_thread(self.command, m)
        except asyncio.CancelledError:  # we are being switched off; the server need not wait for us
            await ws.send_json({"event": "bye"})
            raise
        finally:
            writer.cancel()

    async def _mind(self):
        while True:
            await asyncio.sleep(1)
            if not self.ws and self.lost and time.monotonic() - self.lost > ALONE:
                self.lost, self.life, self.track = 0, secrets.token_hex(8), None
                await asyncio.to_thread(self.command, {"cmd": "stop"})

    async def goodbye(self):
        await asyncio.to_thread(self.engine.cmd_quit)


def _identity(folder: Path) -> str:
    """A name for this player that stays the same."""
    p = folder / "id"
    try:
        if re.fullmatch(r"[0-9a-f]{16}", old := p.read_text().strip()):
            return old
    except OSError:
        pass
    new = secrets.token_hex(8)
    folder.mkdir(parents=True, exist_ok=True)
    p.write_text(new)
    return new


def _show():
    from . import alsa
    for d in alsa.list_devices():
        rates = (d["caps"] or {}).get("rates") or []
        print(f"{d['name']}  ({d['card']})" + (f"  up to {max(rates) / 1000:g} kHz" if rates else "")
              + ("" if d["connected"] else "  nothing connected"))


def main():
    ap = argparse.ArgumentParser(prog="liner-player", description="Plays for a Clanker's Liner Notes server, without a screen.")
    ap.add_argument("--server", default=os.environ.get("LINER_SERVER", ""), help="name or address (default: find it on this network)")
    ap.add_argument("--name", default=os.environ.get("LINER_NAME", ""), help="what to call this player, such as Kitchen (default: this computer's name)")
    ap.add_argument("--state", type=Path, default=Path(os.environ.get("STATE_DIRECTORY") or Path.home() / ".local/share/liner-player"))
    ap.add_argument("--list", action="store_true", help="show this computer's sound outputs and stop")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    if args.list:
        return _show()
    server, told = args.server and normalize(args.server), False
    remembered = args.state / "server"
    while not server:
        old = remembered.read_text().strip() if remembered.exists() else ""
        if old and info(old):
            server = old
            break
        found = discover()
        if len(found) > 1:
            ap.exit(2, f"There are several servers: {', '.join(found)}. Choose one with --server, "
                       "or with LINER_SERVER in /etc/default/liner-player.\n")
        if found:
            server = found[0]
        else:
            if not told:
                log.info("no server found on this network yet; still looking")
                told = True
            time.sleep(10)
    if (i := info(server)) and i.get("machine") == this_machine():
        ap.exit(0, "The server runs on this very computer, whose outputs it has already.\n")
    try:
        os.sched_setscheduler(0, os.SCHED_RR, os.sched_param(10))
    except OSError:
        pass  # the deep buffers cover us
    ref = _identity(args.state)
    if i and not args.server:
        remembered.write_text(server)
    player = Player(server, (args.name or socket.gethostname())[:80], ref)

    async def go():
        loop, me = asyncio.get_running_loop(), asyncio.current_task()
        for s in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(s, me.cancel)
        try:
            await player.run()
        except asyncio.CancelledError:
            await player.goodbye()
    asyncio.run(go())


if __name__ == "__main__":
    main()
