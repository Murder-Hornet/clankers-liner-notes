"""The Discord status, against a stand-in for the Discord app."""

import json
import socket
import struct
import threading
import time

import pytest

from liner import discord

TRACK = {"title": "Hey", "artist": "X", "album": "Doolittle", "duration": 211.0, "online_cover": "release-group/" + "a" * 8 + "-1111-2222-3333-" + "b" * 12}


class FakeDiscord:
    def __init__(self, run, answer=None):
        self.got, self.answer = [], answer
        self.s = socket.socket(socket.AF_UNIX)
        self.s.bind(str(run / "discord-ipc-0"))
        self.s.listen()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            c, _ = self.s.accept()
            f = c.makefile("rb")
            while head := f.read(8):
                op, n = struct.unpack("<II", head)
                m = json.loads(f.read(n))
                self.got.append((op, m))
                if op == 4:
                    continue
                out = self.answer(op, m) if self.answer else None
                op, reply = out or (1, {"evt": "READY"} if op == 0 else {"cmd": m["cmd"], "nonce": m["nonce"]})
                data = json.dumps(reply).encode()
                c.sendall(struct.pack("<II", 3, 2) + b"{}" + struct.pack("<II", op, len(data)) + data)


def until(check, seconds=8):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return
        time.sleep(0.01)
    raise AssertionError


@pytest.fixture(autouse=True)
def quick(monkeypatch, tmp_path):
    monkeypatch.setattr(discord, "SPACING", 0.2)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))


def test_song_pause_and_goodbye(tmp_path):
    app = FakeDiscord(tmp_path)
    d = discord.Discord("123456789012345678")
    d.show(discord.activity(TRACK, 10, 1000))
    d.show(discord.activity(TRACK, 11, 1001))  # the same moment: nothing new to say
    acts = lambda: [m["args"].get("activity") for op, m in app.got if op == 1]  # noqa: E731
    until(lambda: len(acts()) == 1)
    a = acts()[0]
    assert app.got[0] == (0, {"v": 1, "client_id": "123456789012345678"})
    assert a["type"] == 2 and a["details"] == "Hey" and a["state"] == "X\u200b" and a["timestamps"] == {"start": 990000, "end": 1201000}
    assert a["assets"]["large_image"].endswith("/front-500") and any(op == 4 for op, _ in app.got)
    d.show(None)
    until(lambda: acts()[-1] is None)
    d.show(discord.activity({**TRACK, "online_cover": "javascript:x"}, 0, 5))
    until(lambda: acts()[-1])
    assert "assets" not in acts()[-1]
    d.close()
    until(lambda: acts()[-1] is None)
    assert len(acts()) == 4


def test_a_refused_application_is_reported(tmp_path):
    FakeDiscord(tmp_path, lambda op, m: (2, {"code": 4000, "message": "Invalid Client ID"}) if op == 0 else None)
    said = []
    d = discord.Discord("1", said.append)
    d.show(discord.activity(TRACK, 0, 1))
    until(lambda: said)
    time.sleep(0.5)
    assert said == ["Invalid Client ID"]
    d.close()


def test_without_discord_nothing_happens():
    d = discord.Discord("1", pytest.fail)
    d.show(discord.activity(TRACK, 0, 1))
    time.sleep(0.2)
    d.close()
