"""Shows what is playing in your Discord profile, through the Discord app on this computer.

Discord listens on a local socket. Each message is a 32-bit opcode, a 32-bit length and JSON.
Discord wants every program that does this to be registered, and shows the registered name after
"Listening to"; its Application ID is public, not a secret.
"""

from __future__ import annotations

import json
import os
import re
import socket
import struct
import threading
import time
import uuid

HANDSHAKE, FRAME, CLOSE, PING, PONG = range(5)
SPACING = 4.0  # seconds; Discord allows five changes in twenty
APPLICATION = ""  # filled in, everyone gets the same name without registering their own


def places() -> list[str]:
    run = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return [f"{run}/{sub}discord-ipc-{i}" for sub in ("", "app/com.discordapp.Discord/", "snap.discord/", ".flatpak/com.discordapp.Discord/xdg-run/")
            for i in range(10)]


def activity(track: dict, position: float, now: float) -> dict:
    """The song, in Discord's words."""
    def text(s, fallback):
        s = (s or fallback).strip()[:128]
        return s if len(s) > 1 else s + "\u200b"  # it insists on two characters
    start = int((now - position) * 1000)
    a = {"type": 2, "details": text(track.get("title"), "Unknown song"), "state": text(track.get("artist"), "Unknown artist"),
         "timestamps": {"start": start, "end": start + int((track.get("duration") or 0) * 1000)}, "instance": False}
    if not track.get("duration"):
        del a["timestamps"]["end"]
    if re.fullmatch(r"(release|release-group)/[0-9a-f-]{36}", track.get("online_cover") or ""):
        a["assets"] = {"large_image": f"https://coverartarchive.org/{track['online_cover']}/front-500",
                       "large_text": text(track.get("album"), "Unknown album")}
    return a


class Discord:
    """Keeps Discord up to date from a thread of its own. `on_problem(text)` is told when that
    fails for a reason the user can do something about."""

    def __init__(self, application: str, on_problem=lambda text: None):
        self.application, self.on_problem = application, on_problem
        self.wanted = self.shown = None
        self.cv, self.quit = threading.Condition(), False
        self.sock: socket.socket | None = None
        threading.Thread(target=self._run, name="discord", daemon=True).start()

    def show(self, a: dict | None):
        with self.cv:
            old = self.wanted
            if a and old and {**a, "timestamps": 0} == {**old, "timestamps": 0} \
                    and abs(a["timestamps"]["start"] - old["timestamps"]["start"]) < 2000:
                return  # the same moment of the same song
            self.wanted = a
            self.cv.notify_all()

    def close(self):
        with self.cv:
            self.wanted, self.quit = None, True
            self.cv.notify_all()

    # -- the connection ------------------------------------------------------

    def _send(self, op: int, message: dict):
        data = json.dumps(message).encode()
        self.sock.sendall(struct.pack("<II", op, len(data)) + data)

    def _receive(self) -> dict:
        def exactly(n):
            out = b""
            while len(out) < n:
                if not (part := self.sock.recv(n - len(out))):
                    raise ConnectionError("Discord hung up.")
                out += part
            return out
        while True:
            op, n = struct.unpack("<II", exactly(8))
            m = json.loads(exactly(min(n, 1 << 20)) or b"{}")
            if op == PING:
                self._send(PONG, m)
            elif op == CLOSE:
                raise Refused(m.get("message") or "Discord refused the connection.")
            else:
                return m

    def _connect(self) -> bool:
        for path in places():
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(5)
            try:
                s.connect(path)
            except OSError:
                s.close()
                continue
            self.sock = s
            self._send(HANDSHAKE, {"v": 1, "client_id": self.application})
            self._receive()
            return True
        return False

    def _hang_up(self):
        if self.sock:
            self.sock.close()
        self.sock = self.shown = None

    def _run(self):
        while True:
            with self.cv:
                if self.wanted == self.shown:
                    if self.quit:
                        return self._hang_up()
                    self.cv.wait()
                    continue
                want = self.wanted
            wait = SPACING
            try:
                if self.sock or (want and self._connect()):
                    self._send(FRAME, {"cmd": "SET_ACTIVITY", "nonce": str(uuid.uuid4()),
                                       "args": {"pid": os.getpid(), **({"activity": want} if want else {})}})
                    m = self._receive()
                    if m.get("evt") == "ERROR":
                        raise Refused((m.get("data") or {}).get("message") or "Discord refused this.")
                    self.shown = want
                elif want is None:
                    self.shown = None
                else:
                    wait = 15  # Discord is not running
            except Refused as e:
                self._hang_up()
                self.on_problem(str(e))
                with self.cv:
                    self.wanted = None
                    self.shown = None
            except (OSError, ValueError):
                self._hang_up()
                wait = 5
            with self.cv:
                if self.quit and self.wanted == self.shown:
                    continue
                end = time.monotonic() + (0 if self.quit else wait)
                while not self.quit and (left := end - time.monotonic()) > 0:
                    self.cv.wait(left)
            if self.quit and not self.sock:
                return


class Refused(Exception):
    pass
