"""How loud each part of the sound is over a song, for the now-playing screen.

Run as its own low-priority process, which reads the file separately. The audio
engine never sees any of this, so it cannot affect what is played.
"""

from __future__ import annotations

import os
import struct
import sys

import numpy as np
import soundfile as sf

from . import dsd, parts
from .ape import Ape

FPS, BANDS, WINDOW = 20, 48, 4096
LONGEST = 2 * 3600  # seconds


class _Other:
    """Just enough of soundfile's interface for the files it cannot read."""

    def __init__(self, path):
        self.f = Ape(path) if path.lower().endswith(".ape") else dsd.Pcm(
            path, dsd.pcm_rates(dsd.DsdFile(path).rate)[2])
        self.samplerate, self.frames, self.seek = self.f.rate, self.f.frames, self.f.seek

    def read(self, n, **_):
        return (self.f.read(n) / 2147483648).astype(np.float32)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.f.close()


def analyse(path: str) -> bytes:
    """FPS and BANDS as two bytes, then one byte per band per frame."""
    part, name = parts.split(path), parts.file(path)
    with _Other(name) if name.lower().endswith((".ape", *dsd.EXTENSIONS)) else sf.SoundFile(name) as f:
        rate = f.samplerate
        if part:
            f = parts.Clip(f, part[2], part[3])
        # Bands a constant musical interval apart, at least one bin wide each.
        edges = np.geomspace(45, min(15000, rate * 0.45), BANDS + 1) * WINDOW / rate
        lo = np.maximum(np.floor(edges[:-1]).astype(int), 1)
        hi = np.maximum(np.ceil(edges[1:]).astype(int), lo + 1)
        window = np.hanning(WINDOW).astype(np.float32)
        tilt = np.linspace(0, 16, BANDS)  # music gets quieter towards the treble
        total = min(f.frames, LONGEST * rate)
        tail, start, rows, frame = np.zeros(WINDOW, np.float32), -WINDOW, [], 0
        while start + WINDOW < total:
            block = f.read(rate * 10, dtype="float32", always_2d=True)
            if not len(block):
                break
            data = np.concatenate([tail, block.mean(axis=1)])
            at = []
            while (first := int(frame * rate / FPS) - WINDOW // 2 - start) + WINDOW <= len(data):
                if first >= 0:
                    at.append(first)
                else:  # the very beginning
                    at.append(0)
                frame += 1
            if at:
                pieces = np.lib.stride_tricks.sliding_window_view(data, WINDOW)[at] * window
                power = np.abs(np.fft.rfft(pieces, axis=1)) ** 2
                sums = np.concatenate([np.zeros((len(at), 1)), np.cumsum(power, axis=1)], axis=1)
                rows.append(10 * np.log10((sums[:, hi] - sums[:, lo]) / (hi - lo) + 1e-9) + tilt)
            start += len(data) - WINDOW
            tail = data[-WINDOW:]
    if not rows:
        return bytes([FPS, BANDS])
    level = np.concatenate(rows)
    top = np.percentile(level, 99.5)
    return struct.pack("BB", FPS, BANDS) + (np.clip((level - top + 42) / 42, 0, 1) * 255).astype(np.uint8).tobytes()


if __name__ == "__main__":
    os.nice(19)
    sys.stdout.buffer.write(analyse(sys.argv[1]))
