"""Several players in step, and the volume control, against sound cards whose clocks disagree."""

import threading
import time

import numpy as np
import pytest
import soundfile as sf
from test_engine import noise

from liner import alsa, engine, sync


class Card:
    """A sound card that runs `ppm` fast, reports its delay with some jitter, and remembers
    when each frame was heard."""

    log = {}

    def __init__(self, device):
        self.device, self.spec = device, dict(kv.split("=") for kv in device.split(":")[1].split(","))
        self.ppm, self.jitter = float(self.spec.get("ppm", 0)), float(self.spec.get("jitter", 0)) / 1000
        self.state, self.sbits, self.can_pause = 2, 24, False
        self.heard = Card.log.setdefault(self.spec["n"], [])  # (time of the first frame, rate, samples)
        self.rng = np.random.default_rng(1)

    def caps(self):
        return alsa.Caps([44100, 48000], ["S32_LE"], [2])

    def configure(self, rate, channels, fmt, resample=False, buffer_ms=500):
        self.rate, self.buffer_frames, self.period_frames = rate, rate // 2, rate // 16
        self.true = rate * (1 + self.ppm / 1e6)
        self.reset()

    def reset(self):
        self.state, self.sent, self.began = 2, 0, None

    def _played(self):
        n = int((time.monotonic() - self.began) * self.true) if self.began else 0
        if n > self.sent and self.state == alsa.STATE_RUNNING:
            self.state = alsa.STATE_XRUN
        return min(n, self.sent)

    def filled(self):
        return self.sent - self._played()

    def delay(self):
        return max(0, self.filled() + int(self.rng.normal(0, 1) * self.jitter * self.rate))

    def start(self):
        if self.state == 2:
            self.state, self.began = alsa.STATE_RUNNING, time.monotonic()
            self.heard.append((self.began, self.true, []))
            self.heard[-1][2].extend(self.waiting)

    def write(self, data, n):
        n = min(n, self.buffer_frames - self.filled())
        if self.state == alsa.STATE_XRUN:
            raise alsa.AlsaError(32, "underrun")
        x = np.frombuffer(bytes(data[:n * 8]), "<i4").reshape(-1, 2).copy()
        if self.sent == 0:
            self.waiting = []
        (self.waiting if self.state == 2 else self.heard[-1][2]).append(x)
        self.sent += n
        return n

    def recover(self, e):
        self.reset()

    def wait(self, ms):
        time.sleep(0.01)

    def pause(self, on):
        return False

    def close(self):
        pass


class Room:
    def __init__(self, name, skew=0.0, trim=0, **spec):
        self.events, self.name = [], name
        self.e = engine.Engine(lambda **e: self.events.append(e))
        if skew:  # this computer's idea of the shared clock is off by a little
            self.e.clock = lambda: time.monotonic() + skew
        for work in (self.e.decode_loop, self.e.output_loop):
            threading.Thread(target=work, daemon=True).start()
        extra = "".join(f",{k}={v}" for k, v in spec.items())
        self.e.cmd_device({"id": f"fake:n={name}{extra}", "kind": "hardware", "trim_ms": trim}, preroll_ms=0)

    def starts(self, songs, rates):
        """When, by this computer's clock, each song's marker was heard."""
        out = []
        for began, true, parts in Card.log[self.name]:
            x = np.concatenate(parts)[:, 0]
            for at in np.flatnonzero(np.abs(x) > 2**30):
                t = began + at / true
                if not out or t - out[-1] > 0.05:
                    out.append(t)
        return out


@pytest.fixture(autouse=True)
def cards(monkeypatch):
    Card.log = {}
    monkeypatch.setattr(alsa, "Pcm", Card)


def ticking(path, seconds, rate):
    """Quiet noise with a click at the start of each half second."""
    x = np.random.default_rng(3).integers(-2**20, 2**20, (int(seconds * rate), 2), dtype=np.int32)
    x[::rate // 2] = 2**31 - 256
    sf.write(path, x, rate, subtype="PCM_24")
    return {"token": path.stem, "path": str(path)}


def until(check, seconds=25):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return
        time.sleep(0.02)
    raise AssertionError("it did not happen")


def test_rooms_stay_in_step_over_song_and_rate_changes(tmp_path):
    songs = [ticking(tmp_path / "a.flac", 4, 44100), ticking(tmp_path / "b.flac", 2, 44100), ticking(tmp_path / "c.flac", 3, 48000)]
    rooms = [Room("one", ppm=300, jitter=0.2), Room("two", ppm=-300, jitter=0.2), Room("late", ppm=50, jitter=0.2)]
    at = time.monotonic() + 0.6
    for r in rooms[:2]:
        r.e.cmd_play(songs[0], upcoming=songs[1:], at=at)
    time.sleep(1.6)
    now = time.monotonic() + 0.6
    rooms[2].e.cmd_play(songs[0], position=now - at, upcoming=songs[1:], at=now)  # joins in the middle
    until(lambda: all(any(e["event"] == "ended" for e in r.events) for r in rooms))
    one, two, late = (np.array(r.starts(3, 0)) for r in rooms)
    assert len(one) == len(two) == 18  # nothing lost, nothing twice
    want = at + np.concatenate([np.arange(12) / 2, 6 + sync.GAP + np.arange(6) / 2])
    for x in (one, two):
        assert np.abs(x - want).max() < 0.0015, np.abs(x - want).max()
    assert len(late) >= 14 and np.abs(late - want[-len(late):]).max() < 0.0015
    assert not any(e["event"] in ("error", "xrun") for r in rooms for e in r.events)
    track = [e for e in rooms[0].events if e["event"] == "track"]
    assert [e["token"] for e in track] == ["a", "b", "c"] and abs(track[1]["due"] - at - 4) < 1e-6
    for r in rooms:
        r.e.cmd_quit()


def test_a_room_can_be_moved_forward(tmp_path):
    """For an amplifier or TV that adds a delay of its own."""
    song = ticking(tmp_path / "a.flac", 2, 44100)
    a, b = Room("a"), Room("b", trim=120)
    at = time.monotonic() + 0.6
    for r in (a, b):
        r.e.cmd_play(song, at=at)
    until(lambda: all(any(e["event"] == "ended" for e in r.events) for r in (a, b)))
    d = np.array(a.starts(1, 0)) - np.array(b.starts(1, 0))
    assert np.abs(d - 0.12).max() < 0.0015
    for r in (a, b):
        r.e.cmd_quit()


def test_alone_nothing_is_touched(tmp_path):
    x = noise(60000, 24)
    sf.write(tmp_path / "x.flac", x, 44100, subtype="PCM_24")
    r = Room("solo", ppm=200)
    r.e.cmd_play({"token": "x", "path": str(tmp_path / "x.flac")})
    until(lambda: any(e["event"] == "ended" for e in r.events))
    got = np.concatenate([p for *_, parts in Card.log["solo"] for p in parts])
    assert np.array_equal(got[:60000], x)
    r.e.cmd_quit()


def test_stretching_keeps_the_sound():
    t = np.arange(8192)
    x = (np.stack([np.sin(t * 0.3), np.sin(t * 1.5)], 1) * 2**29).astype(np.int32)
    for k in (-4, -1, 2, 4):
        y = sync.stretch(x, 100, 2048, k)
        at = 100 + np.arange(2048 - k) * 2048 / (2048 - k)
        want = np.stack([np.sin(at * 0.3), np.sin(at * 1.5)], 1) * 2**29
        assert len(y) == 2048 - k and np.abs(y - want).max() < 2**29 * 0.004


def test_volume():
    v, x = sync.Volume(), noise(5000, 24)
    assert v.idle(1.0) and v.run(x, 1.0, 24) is x
    v = sync.Volume()
    y = v.run(x, sync.gain(50), 16)
    assert np.abs(y - x * 0.125).max() <= 1.6 * 65536 and not (y & 0xFFFF).any()
    down = v.run(x, 0.0, 16)  # fades, without a click
    assert np.abs(down[-1]).max() <= 2 * 65536 and not v.run(x * 0, 0.0, 16).any()
    assert sync.gain(None) == sync.gain(100) == 1 and sync.gain(0) == 0
    full = np.full((10, 2), 2**31 - 1, np.int32)
    v = sync.Volume()
    assert (v.run(full, 0.9999999, 16) > 0).all()  # no wrapping round


def test_clock_trusts_the_quickest_answers(monkeypatch):
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)
    c, rng = sync.Clock("http://x:1"), np.random.default_rng(5)
    assert c() is None
    for i in range(40):
        there, back = 0.0005 + rng.exponential(0.01) * (i % 4 > 0), 0.0005 + rng.exponential(0.01) * (i % 4 > 0)
        c.heard(100 + i, 5000 + i + there, 100 + i + there + back)
        c.settle(101 + i)
    assert abs(c.offset - 4900) < 0.0005
