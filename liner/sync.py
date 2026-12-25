"""Playing in step with other players, and turning the volume down without harming the sound.

Players that belong together agree on the server's clock. For every song they are told the moment
its first sample must be heard, so nobody has to follow anybody: each one compares what its own
sound card is playing with what is due, and closes the distance. Sound cards run a few
thousandths of a percent fast or slow, so this never ends; the corrections are stretches of a few
samples in two thousand, far below what can be heard as pitch.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from collections import deque
from urllib.parse import urlsplit

import numpy as np

GAP = 1.0          # seconds between songs when sound cards have to change their sample rate
SLICE = 2048       # frames between two looks at the clock
FAR = 0.04         # seconds; further out than this, jump
OUT, IN = 0.0003, 0.00006  # start correcting beyond the first, stop within the second
_TAPS = 16
_PHASE = np.arange(-_TAPS // 2 + 1, _TAPS // 2 + 1)


def stretch(x: np.ndarray, start: int, n: int, k: int) -> np.ndarray:
    """Frames start..start+n of `x`, resampled to n-k frames. The next slice joins on exactly."""
    m = n - k
    at = np.arange(m) * (n / m)
    whole = np.floor(at).astype(np.int64)
    part = (at - whole)[:, None] - _PHASE[None, :]
    weights = np.sinc(part) * np.cos(np.pi * part / (_TAPS + 2)) ** 2
    weights /= weights.sum(1, keepdims=True)
    frames = x[(start + whole)[:, None] + _PHASE[None, :]].astype(np.float64)
    return np.clip(np.rint(np.einsum("ij,ijk->ik", weights, frames)), -2147483648, 2147483647).astype(np.int32)


def can_stretch(x: np.ndarray, start: int, n: int) -> bool:
    return start >= _TAPS and start + n + _TAPS <= len(x)


class Steering:
    """Decides, slice by slice, how many frames to lose (or, if negative, to gain)."""

    def __init__(self):
        self.seen: deque = deque(maxlen=9)
        self.on = False
        self.error = 0.0  # seconds late, for whoever wants to know

    def reset(self):
        self.seen.clear()
        self.on = False

    def step(self, late: float, rate: int) -> int | None:
        """None means so far out that only a jump helps."""
        self.seen.append(late)
        if len(self.seen) < self.seen.maxlen:
            return 0
        self.error = m = float(np.median(self.seen))
        if abs(m) > FAR:
            return None
        if abs(m) > OUT:
            self.on = True
        elif abs(m) < IN:
            self.on = False
        if not self.on:
            return 0
        most = 4 if abs(m) > 0.005 else 2
        return max(-most, min(most, round(m * rate)))

    def did(self, seconds: float):
        self.seen = deque((s - seconds for s in self.seen), self.seen.maxlen)


class Volume:
    """A volume control in software. At full it does nothing at all."""

    def __init__(self):
        self.now = None

    def idle(self, gain: float) -> bool:
        return gain == 1.0 and self.now in (None, 1.0)

    def run(self, x: np.ndarray, gain: float, bits: int) -> np.ndarray:
        before = gain if self.now is None else self.now
        self.now = gain
        if gain == before == 1.0 or not len(x):
            return x
        g = gain if gain == before else np.linspace(before, gain, len(x) + 1)[1:, None]
        y = x * g
        step = 1 << (32 - min(bits, 32))
        if step > 1 and x.any():  # dither, so that quiet sounds fade into noise and not into distortion
            r = _random.random((2, *y.shape))
            y += (r[0] - r[1]) * step
        return (np.clip(np.rint(y / step), -(1 << 31) // step, (1 << 31) // step - 1) * step).astype(np.int32)


_random = np.random.default_rng()


def gain(percent: float | None) -> float:
    """A slider's position as a factor. Loudness is heard on a curve, not a line."""
    return 1.0 if percent is None or percent >= 100 else max(0.0, percent / 100) ** 3


class Clock:
    """The server's clock, as seen from another computer.

    An answer that took long says little, because nobody knows on which leg it was held up. Wi-Fi
    cards doze between packets, which costs a tenth of a second or more; so this asks in quick
    bursts, whose first questions wake everything up, and believes the quickest answers.
    """

    BURST, ENOUGH = 40, 6
    DRIFT = 5e-5  # how far two clocks may move apart, in seconds per second

    def __init__(self, server: str):
        self.server = urlsplit(server)
        self.offset: float | None = None
        self.wanted, self.asked = threading.Event(), 0.0
        self._answers: deque = deque(maxlen=400)
        threading.Thread(target=self._run, name="clock", daemon=True).start()

    def __call__(self) -> float | None:
        self.asked = time.monotonic()
        self.wanted.set()
        return None if self.offset is None else time.monotonic() + self.offset

    def heard(self, sent: float, theirs: float, back: float):
        self._answers.append((back - sent, theirs - (sent + back) / 2, back))

    def settle(self, now: float):
        """Believe the answer with the least room for error, and ease into small changes."""
        new = min(self._answers, key=lambda a: a[0] / 2 + (now - a[2]) * self.DRIFT)[1]
        self.offset = new if self.offset is None or abs(new - self.offset) > 0.02 else self.offset + (new - self.offset) * 0.3

    def _burst(self, conn):
        quickest, good, began = 1e9, 0, time.monotonic()
        for i in range(self.BURST):
            sent = time.monotonic()
            conn.request("GET", "/api/clock")
            r = conn.getresponse()
            data = r.read()
            back = time.monotonic()
            self.heard(sent, float(json.loads(data)["now"]), back)
            took = back - sent
            good = good + 1 if took < quickest * 1.2 else good
            if took < quickest / 1.5:  # it has only now woken up
                good = 1
            quickest = min(quickest, took)
            if (good >= self.ENOUGH and i > 11 and quickest < 0.02) or back - began > 3:
                break
        self.settle(time.monotonic())

    def _run(self):
        conn = None
        while True:
            self.wanted.wait()
            try:
                if conn is None:
                    u = self.server
                    kind = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
                    conn = kind(u.hostname, u.port, timeout=4)
                    conn.connect()
                    conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self._burst(conn)
            except (OSError, ValueError, KeyError, http.client.HTTPException):
                if conn:
                    conn.close()
                conn = None
                time.sleep(0.5)
                continue
            if time.monotonic() - self.asked > 60:  # playing alone again
                self.wanted.clear()
            else:
                time.sleep(4)
