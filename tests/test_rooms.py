"""Players without a screen: volume, and several of them in step, through a real server."""

import asyncio
import threading
import time

import numpy as np
import pytest
from test_engine import alsa_config, noise  # noqa: F401
from test_speaker import serve, until  # noqa: F401
from test_sync import Card, cards  # noqa: F401

from liner import sync
from liner.headless import Player, discover, info, normalize
from liner.player import LEAD
from liner.speaker import Speaker


class Box(Speaker):
    """A small computer with one simulated sound card."""

    def __init__(self, emit, server, card):
        super().__init__(emit, server)
        self.cards = [{"id": card, "kind": "hardware", "name": "DAC", "card": "Test", "card_index": 0, "connected": True, "busy": False,
                       "caps": {"rates": [44100, 48000], "bits": 32, "channels": [2]}}]

    def cmd_devices(self, **_):
        self.known = {d["id"] for d in self.cards}
        self.emit(event="devices", devices=self.cards, effects=False, sync=True, volume=True)


class Pi:
    def __init__(self, server, name, ref, ppm):
        self.name, self.id = name, f"{ref}|fake:n={name},ppm={ppm},jitter=0.2"
        self.events = []

        def emit(**e):
            self.events.append(e)
            self.player.emit(**e)
        self.player = Player.__new__(Player)
        box = Box(emit, server, self.id.split("|")[1])
        self.player.__init__(server, name, ref, box)
        for work in (box.decode_loop, box.output_loop):
            threading.Thread(target=work, daemon=True).start()
        self.loop = asyncio.new_event_loop()
        self.task = None
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.task = self.loop.create_task(self.player.run())
        try:
            self.loop.run_until_complete(self.task)
        except asyncio.CancelledError:
            self.loop.run_until_complete(self.player.goodbye())

    def leave(self):
        self.loop.call_soon_threadsafe(self.task.cancel)

    def sound(self):
        return [(began, true, np.concatenate(parts)) for began, true, parts in Card.log.get(self.name, []) if parts]

    def clicks(self):
        out = []
        for began, true, x in self.sound():
            for at in np.flatnonzero(np.abs(x[:, 0]) > 2**29):
                t = began + at / true
                if not out or t - out[-1] > 0.05:
                    out.append(t)
        return np.array(out)

    def tokens(self):
        return [e["token"] for e in self.events if e["event"] == "track"]


def ticking(seconds, rate):
    x = np.random.default_rng(3).integers(-2**18, 2**18, (int(seconds * rate), 2), dtype=np.int32) & ~255
    x[::rate // 2] = 2**31 - 256
    return x, rate, "PCM_24"


@pytest.fixture
def house(serve):  # noqa: F811
    made = []

    def make(files, *rooms):
        s = serve(*files)
        for name, ref, ppm in rooms:
            made.append(Pi(s.url, name, ref, ppm))
        P = s.app.player
        until(lambda: all(P.speakers.connected(p.id.split("|")[0]) for p in made))
        return s, P, made
    yield make
    for p in made:
        p.leave()
    time.sleep(0.3)


A, B = ("kitchen", "aaaaaaaaaaaaaaaa", 250), ("attic", "bbbbbbbbbbbbbbbb", -250)


def test_two_rooms_play_as_one(house):
    s, P, (a, b) = house([ticking(4, 44100), ticking(3, 44100)], A, B)
    P.select_output(a.id)
    P.set_output_prefs(a.id, volume_control=False)
    P.set_output_prefs(b.id, volume_control=False)
    P.set_room(b.id, True)
    P.play(s.ids)
    until(lambda: P.ended)
    time.sleep(0.8)
    x, y = a.clicks(), b.clicks()
    assert len(x) == len(y) == 14, (len(x), len(y))
    assert np.abs(x - y).max() < 0.002, np.abs(x - y).max()
    assert np.abs(np.diff(x) - 0.5).max() < 0.002  # also from one song to the next
    assert [r["name"] for r in P.snapshot()["rooms"]] == ["kitchen", "attic"]


def test_rooms_come_and_go(house):
    s, P, (a, b) = house([ticking(14, 44100)], A, B)
    P.select_output(a.id)
    P.set_output_prefs(a.id, volume_control=False)
    P.set_output_prefs(b.id, volume_control=False)
    P.play(s.ids)
    until(a.tokens)
    time.sleep(0.5)
    P.set_room(b.id, True)                     # everybody sets off again, together
    until(b.tokens)
    time.sleep(1.5)
    joined = time.monotonic()
    a.leave()                                  # the room that leads goes away
    until(lambda: P._speaker() == B[1])
    assert P.state == "playing" and [o["id"] for o in P._rooms()] == [a.id]
    until(lambda: any(t > joined + 1.2 for t in b.clicks()))
    x, y = a.clicks(), b.clicks()
    shared = [(t, y[np.abs(y - t).argmin()]) for t in x if y[0] - 0.1 < t < joined - 0.2]
    assert len(shared) >= 2 and max(abs(t - u) for t, u in shared) < 0.002
    P.set_room(a.id, False)
    assert not P._rooms() and P.state == "playing"
    until(lambda: P.stream)
    P.pause()
    at = P.position
    P.resume()
    until(lambda: P.stream and P.state == "playing" and P._now() > at)


def test_pause_seek_and_a_dropped_connection_in_step(house):
    s, P, (a, b) = house([ticking(30, 44100)], A, B)
    P.select_output(a.id)
    P.set_room(b.id, True)
    for p in (a, b):
        P.set_output_prefs(p.id, volume_control=False)
    P.play(s.ids)
    until(lambda: a.clicks().size and b.clicks().size)
    P.pause()
    time.sleep(0.3)
    was = P.position
    P.resume()
    time.sleep(2.2)
    P.seek(20)
    time.sleep(LEAD + 0.8)  # well into the song: what is lost while everybody sets off has to be sent again
    mark = time.monotonic()
    asyncio.run_coroutine_threadsafe(b.player.ws.close(), b.loop).result(5)
    until(lambda: P.speakers.connected(B[1]))
    time.sleep(1.5)
    assert was < 5 and 21 < P._now() < 26
    x, y = (np.array([t for t in p.clicks() if t > mark]) for p in (a, b))
    if abs(x[0] - y[0]) > 0.25:  # `mark` fell between the two
        x, y = (x[1:], y) if x[0] < y[0] else (x, y[1:])
    n = min(len(x), len(y))
    assert n >= 3 and np.abs(x[:n] - y[:n]).max() < 0.002  # and nothing was interrupted
    P.stop()


def test_volume_and_the_fixed_level(house):
    s, P, (a,) = house([(noise(44100 * 5, 24), 44100, "PCM_24")], A)
    P.select_output(a.id)
    d = next(d for d in P.devices() if d["id"] == a.id)
    assert d["volume_control"] and d["can_volume"] and d["allow_conversion"] and P.snapshot()["volume"] == 40
    P.play(s.ids)
    until(lambda: a.sound() and len(a.sound()[-1][2]) > 30000)
    quiet = a.sound()[-1][2][10000:20000]
    assert np.abs(quiet).max() < 2**31 * sync.gain(40) * 1.01
    P.set_volume(70)
    assert P.snapshot()["volume"] == 70 and P._stored(a.id) == 70
    until(lambda: abs(a.player.engine.gain - sync.gain(70)) < 1e-9)
    P.set_output_prefs(a.id, volume_control=False)  # fixed: the file's own samples again
    assert P.snapshot()["volume"] is None and a.player.engine.gain in (1.0, sync.gain(70))
    until(lambda: a.player.engine.gain == 1.0)
    P.play(s.ids)
    n = len(a.sound())
    until(lambda: P.ended)
    assert any(len(x) >= 44100 * 5 and np.array_equal(x[:44100 * 5], s.data[0]) for _, _, x in a.sound()[n - 1:])


def test_group_volume_keeps_the_balance(house):
    s, P, (a, b) = house([ticking(2, 44100)], A, B)
    P.select_output(a.id)
    P.set_room(b.id, True)
    P.set_volume(80, a.id)
    P.set_volume(40, b.id)
    assert P.snapshot()["volume"] == 80
    P.set_volume(40)
    assert [r["volume"] for r in P.snapshot()["rooms"]] == [40, 20]
    with pytest.raises(ValueError):
        P.set_volume(5, "someone else")


def test_what_cannot_be_added(house):
    s, P, (a, b) = house([ticking(2, 44100)], A, B)
    P.select_output(a.id)
    P.speakers.all[B[1]].sync = False
    with pytest.raises(ValueError, match="newer version"):
        P.set_room(b.id, True)
    with pytest.raises(ValueError, match="no longer"):
        P.set_room("nothing", True)
    P.set_room(a.id, True)
    assert not P._rooms()


def test_finding_the_server(serve, monkeypatch):  # noqa: F811
    s = serve(ticking(1, 44100))
    assert info(s.url)["app"] == "liner" and info("http://127.0.0.1:9") is None
    monkeypatch.setattr("liner.receiver.neighbours", lambda: ["127.0.0.1"])
    assert [u.rsplit(":", 1)[1] for u in discover(s.port)] == [str(s.port)]
    assert normalize("musicbox") == "http://musicbox:4680" and normalize("https://a.b") == "https://a.b:443"
    with pytest.raises(ValueError):
        normalize("ftp://x")
