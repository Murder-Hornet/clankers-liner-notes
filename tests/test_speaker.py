"""Playing on another computer: the same samples without gaps, over networks that are not perfect."""

import asyncio
import contextlib
import json
import socket
import threading
import time

import aiohttp
import numpy as np
import pytest
import soundfile as sf
from aiohttp import web
from test_engine import alsa_config, noise  # noqa: F401

from liner import stream
from liner.server import App
from liner.speaker import Speaker

ME = "00112233aabbccdd"


def until(check, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if got := check():
            return got
        time.sleep(0.02)
    raise AssertionError("it did not happen")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, tmp_path, files):
        self.app, self.port = App(tmp_path / "data", free_port()), 0
        self.app.db.set("online", False)
        self.app.db.set("receiver_auto", False)
        self.port, self.url = self.app.port, f"http://127.0.0.1:{self.app.port}"
        music = tmp_path / "music"
        music.mkdir()
        self.data = []
        for i, (x, rate, subtype) in enumerate(files):
            sf.write(music / f"{i}.flac", x, rate, subtype=subtype)
            self.data.append(x)
        self.app.scanner.add_root(str(music))
        self.app.scanner.scan()
        self.ids = [self.app.db.value("SELECT id FROM tracks WHERE path LIKE ?", f"%/{i}.flac") for i in range(len(files))]
        self.loop = asyncio.new_event_loop()
        self.runner = web.AppRunner(self.app.build())
        threading.Thread(target=self._run, daemon=True).start()
        until(lambda: self._up())

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self.runner.setup())
        self.loop.run_until_complete(web.TCPSite(self.runner, "127.0.0.1", self.port).start())
        self.loop.run_forever()

    def _up(self):
        with socket.socket() as s:
            return s.connect_ex(("127.0.0.1", self.port)) == 0

    def close(self):
        asyncio.run_coroutine_threadsafe(self.runner.cleanup(), self.loop).result(20)
        self.loop.call_soon_threadsafe(self.loop.stop)


class Desk:
    """What the desktop app does: an engine, and a socket that joins it to the server."""

    def __init__(self, server: str, raw, session="one", engine=None):
        self.server, self.raw, self.session = server, raw, session
        self.events, self.commands, self.seen, self.ws = [], [], 0, None
        self.device = {"id": f"capture:FILE={raw}", "kind": "hardware", "name": "Test", "card": "Desk", "card_index": None,
                       "connected": True, "busy": False, "caps": {"rates": [44100, 48000, 96000], "bits": 32, "channels": [2]}}
        self.engine = engine or Speaker(self.emit, server)
        if not engine:
            self.engine.known = {self.device["id"]}
            for work in (self.engine.decode_loop, self.engine.output_loop):
                threading.Thread(target=work, daemon=True).start()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=lambda: self.loop.run_until_complete(self._talk()), daemon=True).start()
        until(lambda: self.ws)

    def emit(self, **e):
        self.events.append(e)
        if self.ws:
            asyncio.run_coroutine_threadsafe(self.ws.send_json(e), self.loop)

    async def _talk(self):
        async with aiohttp.ClientSession() as s, s.ws_connect(self.server + "/ws/speaker") as ws:
            await ws.send_json({"id": ME, "name": "desk", "session": self.session, "seen": self.seen, "devices": [self.device]})
            self.ws = ws
            async for m in ws:
                m = json.loads(m.data)
                self.seen = m.pop("n", self.seen)
                self.commands.append(dict(m))
                if m["cmd"] == "devices":
                    await ws.send_json({"event": "devices", "devices": [self.device]})
                else:
                    getattr(self.engine, "cmd_" + m.pop("cmd"))(**m)

    def drop(self):
        ws, self.ws = self.ws, None
        asyncio.run_coroutine_threadsafe(ws.close(), self.loop).result(5)

    def got(self, name):
        return [e for e in self.events if e["event"] == name]

    def heard(self):
        until(lambda: self.got("ended"), 30)
        self.engine.cmd_quit()
        time.sleep(0.6)
        return np.fromfile(self.raw, dtype="<i4").reshape(-1, 2)


@pytest.fixture
def serve(tmp_path, monkeypatch):
    monkeypatch.setattr("liner.alsa.list_devices", lambda skip_probe=None: [])
    made = []

    def make(*files):
        made.append(Server(tmp_path, files))
        made[-1].app.db.set("preroll_ms", 0)
        return made[-1]
    yield make
    for s in made:
        s.close()


def choose(server, desk, transport):
    P = server.app.player
    until(lambda: P.speakers.connected(ME))  # the greeting was sent, but may not have been read yet
    P.select_output(f"{ME}|{desk.device['id']}")
    P.set_output_prefs(f"{ME}|{desk.device['id']}", transport=transport)
    return P


@pytest.mark.parametrize("transport", ["flac", "pcm"])
def test_songs_arrive_bit_exact_and_gapless(serve, tmp_path, transport):
    s = serve((noise(70001, 16), 44100, "PCM_16"), (noise(50003, 24), 44100, "PCM_24"), (noise(9000, 16), 44100, "PCM_16"))
    d = Desk(s.url, tmp_path / "out.raw")
    P = choose(s, d, transport)
    P.play(s.ids)
    got, want = d.heard(), np.concatenate(s.data)
    assert np.array_equal(got[:len(want)], want) and not got[len(want):].any()
    assert d.got("track")[0]["output"]["exact"] and d.got("track")[0]["source"]["sent"] == transport
    until(lambda: P.state == "stopped" and P.ended)
    assert not s.app.db.value("SELECT count(*) FROM plays WHERE track_id=-1")


@pytest.mark.parametrize("transport", stream.FORMATS)
def test_a_connection_that_keeps_breaking_changes_nothing(serve, tmp_path, transport):
    """Cut every request off after a while; the song must still come out whole."""
    n = 44100 * 12
    t = np.arange(n) / 44100
    x = (np.stack([np.sin(2 * np.pi * 440 * t), np.sin(2 * np.pi * 660 * t)], 1) * 2**14).astype(np.int32) << 16
    s = serve((x, 44100, "PCM_16"))
    s.app.db.set("output", {"id": "x", "kind": "hardware"})
    cuts, inside, port = [], [], free_port()
    size = {"flac": 120_000, "pcm": 700_000}.get(transport, 90_000)

    def pipe(client):
        with contextlib.suppress(OSError), client, socket.create_connection(("127.0.0.1", s.port)) as up:
            up.sendall(client.recv(65536))
            sent = 0
            while data := up.recv(16384):
                client.sendall(data)
                sent += len(data)
                if sent > size:
                    cuts.append(sent)
                    return
    door = socket.create_server(("127.0.0.1", port))

    def answer():
        while True:
            try:
                c, _ = door.accept()
            except OSError:
                return
            threading.Thread(target=pipe, args=(c,), daemon=True).start()
    threading.Thread(target=answer, daemon=True).start()
    src = stream.RemoteSource(f"http://127.0.0.1:{port}", s.ids[0], transport)
    while len(y := src.read(8192)):
        inside.append(y)
    door.close()
    src.close()
    y = np.concatenate(inside)
    assert len(cuts) > 1 and len(y) == src.frames
    if transport.startswith("opus"):
        assert src.rate == 48000 and len(y) == n * 480 // 441
        t = np.arange(len(y)) / 48000
        want = np.sin(2 * np.pi * 440 * t) * 0.5
        error = y[:, 0] / 2**31 - want
        assert np.sqrt((error[4800:-4800] ** 2).mean()) < 0.01  # in step throughout, also where it was joined
    else:
        assert np.array_equal(y, x)


def test_seeking_is_exact(serve):
    x = noise(300000, 16)
    s = serve((x, 44100, "PCM_16"))
    s.app.db.set("output", {"id": "x", "kind": "hardware"})
    src = stream.RemoteSource(s.url, s.ids[0], "flac", 1.0)
    assert src.at == 44100
    for frame in (0, 1, 123457, 299999):
        src.seek(frame)
        y = src.read(100)
        assert np.array_equal(y, x[frame:frame + len(y)]) and len(y)
    with pytest.raises(FileNotFoundError):
        stream.RemoteSource(s.url, 999999, "flac")


def test_the_server_steers_and_forgives_short_breaks(serve, tmp_path):
    s = serve((np.zeros((44100 * 60, 2), np.int32), 44100, "PCM_16"), (np.zeros((44100 * 60, 2), np.int32), 44100, "PCM_16"))
    d = Desk(s.url, "/dev/null")
    P = choose(s, d, "flac")
    P.play(s.ids)
    until(lambda: P.stream and P.state == "playing")
    # The same app returns having missed nothing: the music there is left alone.
    d.drop()
    again = Desk(s.url, "/dev/null", engine=d.engine)
    again.seen = 0
    until(lambda: any(c["cmd"] == "play" for c in again.commands))  # it said it had seen nothing, so it is told anew
    again.drop()
    third = Desk.__new__(Desk)
    third.__dict__.update(again.__dict__, commands=[], ws=None, seen=s.app.player.speakers.all[ME].sent, loop=asyncio.new_event_loop())
    threading.Thread(target=lambda: third.loop.run_until_complete(third._talk()), daemon=True).start()
    until(lambda: any("items" in c or c.get("cmd") == "resume" for c in third.commands))
    time.sleep(0.3)
    assert P.state == "playing" and not any("item" in c for c in third.commands)
    # It says goodbye: the music pauses, and nothing starts playing on the server.
    asyncio.run_coroutine_threadsafe(third.ws.send_json({"event": "bye"}), third.loop)
    until(lambda: P.state == "paused")
    assert "no longer connected" in P.notice["message"]
    P.resume()
    assert P.state == "paused" and "is not connected" in P.notice["message"]
    d.engine.cmd_quit()


def test_playback_moves_between_computers_at_the_same_moment(serve, monkeypatch):
    s = serve((np.zeros((44100 * 60, 2), np.int32), 44100, "PCM_16"))
    P = s.app.player
    here = {"id": "quiet", "kind": "hardware", "name": "Q", "card": "", "card_index": None, "connected": True, "busy": False,
            "caps": {"rates": [44100], "bits": 32, "channels": [2]}}
    monkeypatch.setattr("liner.alsa.list_devices", lambda skip_probe=None: [dict(here)])
    sent = []
    P._send_here = lambda cmd, **kw: sent.append(cmd)
    d = Desk(s.url, "/dev/null")
    P.select_output("quiet")
    P.play(s.ids)
    P._on_event({"event": "track", "token": P.queue[0]["qid"], "position": 20.0, "source": {"duration": 60}, "output": {}})
    P.select_output(f"{ME}|{d.device['id']}")
    assert sent[-1] == "stop"
    play = until(lambda: [c for c in d.commands if "item" in c])[0]
    assert 20 <= play["position"] < 21 and play["item"]["path"] == f"stream:{s.ids[0]}"
    # A late word from the server's own engine changes nothing now.
    P._on_event({"event": "ended"})
    assert P.state == "playing"
    P.select_output("quiet")
    until(lambda: d.engine.active is False)
    assert sent[-1] == "play" and P.state == "playing"
    d.engine.cmd_quit()


def test_only_outputs_of_this_computer_can_be_opened():
    said = []
    e = Speaker(lambda **m: said.append(m), "http://x")
    e.known = {"hw:CARD=A,DEV=0"}
    e.cmd_device({"id": "file:FILE=/tmp/x", "kind": "hardware"})
    assert e.device is None and said[0]["kind"] == "device"
    e.cmd_device({"id": "hw:CARD=A,DEV=0", "kind": "hardware"})
    assert e.device


def test_songs_are_prepared_for_phones_once(serve, tmp_path):
    import urllib.error
    import urllib.request
    x = noise(48000, 16)
    s = serve((x, 48000, "PCM_16"))

    def ask(path, **h):
        with urllib.request.urlopen(urllib.request.Request(s.url + path, headers=h)) as r:
            return r.status, r.headers, r.read()
    got = {}
    for kind, what in (("flac", "audio/flac"), ("opus-128", "audio/ogg"), ("opus-128&mp3=1", "audio/mpeg")):
        info = json.loads(ask(f"/api/tracks/{s.ids[0]}/prepare?format={kind}")[2])
        again = json.loads(ask(f"/api/tracks/{s.ids[0]}/prepare?format={kind}")[2])
        assert info == again and info["source"]["duration"] == 1
        status, head, body = ask(info["url"], Range="bytes=0-99")
        assert (status, len(body), head["Content-Type"]) == (206, 100, what)
        (tmp_path / "f").write_bytes(ask(info["url"])[2])
        got[kind] = sf.read(tmp_path / "f", dtype="int32", always_2d=True)[0]
        assert len(got[kind]) == len(x)
    assert np.array_equal(got["flac"], x)
    for bad in (f"/api/tracks/{s.ids[0]}/prepare?format=../x", "/api/tracks/99999/prepare?format=flac", "/stream/" + "0" * 40):
        with pytest.raises(urllib.error.HTTPError):
            ask(bad)


def test_app_and_server_agree_on_which_computer_this_is():
    """The address cannot tell: 127.0.0.1 may be a tunnel."""
    import ast
    import hashlib
    from pathlib import Path

    from liner.server import machine
    source = (Path(__file__).parent.parent / "desktop" / "liner-desktop").read_text()
    names = {"Path": Path, "hashlib": hashlib, "socket": socket}
    wanted = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "this_machine"]
    exec(compile(ast.Module(wanted, []), "liner-desktop", "exec"), names)
    assert names["this_machine"]() == machine()


def test_traffic_is_averaged_over_the_right_time():
    t = [100.0]
    m = stream.Traffic(lambda: t[0])
    m.add("a", 1000)
    assert m.report("a") == {"now": 8000, "minute": 8000, "total": 1000}  # not divided by next to nothing
    for _ in range(9):
        t[0] += 1
        m.add("a", 1000)
    t[0] += 0.999
    assert m.report("a")["now"] == pytest.approx(8000, rel=0.01) and m.report("a")["total"] == 10000
    t[0] = 130.0
    assert m.report("a") == {"now": 0, "minute": round(80000 / 30), "total": 10000}
    t[0] = 200.0
    assert m.report("a") == {"now": 0, "minute": 0, "total": 10000}
    m.add("a", 1)
    assert len(m.seconds) == 1  # the past is forgotten
    assert m.report("b") == {"now": 0, "minute": 0, "total": 0}
    m.add("b", 5)
    assert m.report("b")["total"] == 5


def test_bandwidth_counts_what_the_player_was_sent(serve):
    import urllib.error
    import urllib.request
    s = serve((noise(48000 * 2, 16), 48000, "PCM_16"))

    def ask(path, method="GET", **h):
        with urllib.request.urlopen(urllib.request.Request(s.url + path, headers=h, method=method)) as r:
            return r.status, r.headers, r.read()
    used = lambda: json.loads(ask("/api/bandwidth")[2])  # noqa: E731
    url = json.loads(ask(f"/api/tracks/{s.ids[0]}/prepare?format=flac")[2])["url"]
    whole = ask(url)[2]
    assert used()["total"] == 0  # the music plays on the server itself
    s.app.db.set("output", {"id": f"{ME}|x", "name": "x", "speaker": ME, "speaker_name": "x"})
    assert ask(url)[2] == whole and used()["total"] == len(whole)
    n = len(whole)
    for asked, part in ((f"bytes=10-{n * 2}", whole[10:]), ("bytes=5-5", whole[5:6]), ("bytes=-7", whole[-7:]), ("bytes=0-", whole)):
        status, head, body = ask(url, Range=asked)
        assert status == 206 and body == part and int(head["Content-Length"]) == len(part)
        assert head["Content-Range"] == f"bytes {n - len(part) if asked != 'bytes=5-5' else 5}-{5 if asked == 'bytes=5-5' else n - 1}/{n}"
    with pytest.raises(urllib.error.HTTPError) as e:
        ask(url, Range=f"bytes={n}-")
    assert e.value.code == 416
    before = used()["total"]
    status, head, body = ask(url, "HEAD")
    assert body == b"" and int(head["Content-Length"]) == n and used()["total"] == before
    raw = ask(f"/api/tracks/{s.ids[0]}/stream?format=pcm")[2]
    u = used()
    assert u["total"] == before + len(raw) and u["now"] > 0 and u["minute"] > 0
