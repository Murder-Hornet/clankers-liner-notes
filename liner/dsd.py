"""DSD files: DSF, DSDIFF (.dff) and SACD disc images (.iso).

DSD is one bit per sample at 2.8 MHz or more, which ordinary sound hardware
cannot take. There are two ways out:

* DoP carries the bits unchanged inside 24-bit PCM frames, for DACs that
  recognise it. `Dop` below only repackages; nothing is computed.
* Otherwise it has to become PCM. `Pcm` low-pass filters and decimates it at an
  exact fraction of the DSD rate, so there is no resampling, gain or dither.
  Full scale is 100 % modulation. SACDs peak around half of that, so they play
  about 6 dB quieter than most CDs, and never clip.
"""

from __future__ import annotations

import ctypes
import os
import platform
import struct
from pathlib import Path

import numpy as np

EXTENSIONS = (".dsf", ".dff", ".iso")
_REVERSE = np.array([int(f"{i:08b}"[::-1], 2) for i in range(256)], np.uint8)
_PM1 = np.array([[1 if i >> (7 - b) & 1 else -1 for b in range(8)] for i in range(256)], float)


FRAME = 4704  # bytes per channel in 1/75 s of DSD64


def _load_dst():
    """The decoder for compressed discs, see dst.c."""
    try:
        f = ctypes.CDLL(str(Path(__file__).with_name(f"_dst-{platform.machine()}.so"))).dst_decode
    except OSError:
        return None
    f.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
    return f


_dst = _load_dst()


def _sectors(f):
    """A reader of the disc's 2048-byte sectors, or None if this is not an SACD."""
    for size, skip in ((2048, 0), (2064, 12)):  # some rippers keep each sector's own header
        def read(first, count=1):
            f.seek(first * size)
            raw = f.read(count * size)
            if len(raw) < count * size:
                raise ValueError("This SACD image is incomplete.")
            return b"".join(raw[i * size + skip:i * size + skip + 2048] for i in range(count))
        try:
            if read(510)[:8] == b"SACDMTOC":
                return read, size, skip
        except ValueError:
            return None
    return None


def _disc(f) -> dict:
    found = _sectors(f)
    if not found:
        raise ValueError("This is not an SACD image.")
    read, size, skip = found
    master, text = read(510), read(511)
    area, length = struct.unpack(">I", master[64:68])[0], struct.unpack(">H", master[84:86])[0]
    toc = read(area, max(1, min(length, 96))) if area else b""
    if toc[:8] != b"TWOCHTOC":
        raise ValueError("This SACD image has no stereo version.")
    if toc[21] & 15 == 0 and not _dst:
        raise ValueError("This SACD image is compressed. To play it, install a C compiler and run "
                         "packaging/build-native.sh.")
    if toc[21] & 15 not in (0, 2) or toc[20] != 4 or toc[32] != 2:
        raise ValueError("This SACD image has an unusual format, which is not supported.")
    charset = "shift_jis" if toc[90] == 3 else None

    def string(block, at):
        raw = block[at:block.find(b"\0", at)] if at else b""
        for enc in (charset, "utf-8", "cp1252"):
            try:
                return raw.decode(enc).strip() if enc else (_ for _ in ()).throw(LookupError)
            except (UnicodeDecodeError, LookupError):
                pass
        return raw.decode("latin-1").strip()

    names = struct.unpack(">10H", text[16:36]) if text[:8] == b"SACDText" else (0,) * 10
    count, tracks = toc[69], []
    out = {"album": string(text, names[0]) or string(text, names[8]),
           "artist": string(text, names[1]) or string(text, names[9]),
           "date": str(year) if 1980 < (year := struct.unpack(">H", master[120:122])[0]) < 2100 else None,
           "discs": struct.unpack(">H", master[16:18])[0], "disc": struct.unpack(">H", master[18:20])[0],
           "first": struct.unpack(">I", toc[72:76])[0], "last": struct.unpack(">I", toc[76:80])[0],
           "compressed": toc[21] & 15 == 0, "size": size, "skip": skip, "tracks": tracks}
    clock = lambda b, at: (b[at] * 60 + b[at + 1]) * 75 + b[at + 2]
    for i in range(2048, len(toc), 2048):
        s = toc[i:i + 2048]
        if s[:8] == b"SACDTRL2":
            begin = [clock(s, 8 + 4 * k) for k in range(count)]
            end = clock(s, 1028 + 4 * (count - 1)) + begin[-1]
            tracks += [{"begin": a, "end": b} for a, b in zip(begin, begin[1:] + [end])]
    for i in range(2048, len(toc), 2048):
        if toc[i:i + 8] == b"SACDTTxt":
            for k, t in enumerate(tracks):
                at = struct.unpack(">H", toc[i + 8 + 2 * k:i + 10 + 2 * k])[0]
                if not at:
                    continue
                items, at = toc[i + at], i + at + 4
                for _ in range(items):
                    end = toc.find(b"\0", at + 2)
                    if end < 0:
                        break
                    key = {1: "title", 2: "artist"}.get(toc[at])
                    if key and end > at + 2:
                        t[key] = string(toc, at + 2)
                    at = end
                    while at < len(toc) - 2 and toc[at] == 0:
                        at += 1
            break
    if not tracks:
        raise ValueError("This SACD image has no track list.")
    return out


def disc(path: str) -> dict:
    """What an SACD image says about itself. Track times are in 75ths of a second."""
    with open(path, "rb") as f:
        try:
            return _disc(f)
        except (struct.error, IndexError):
            raise ValueError("This SACD image is damaged.") from None


class _Compressed:
    """The frames of a DST-compressed disc. They vary in size, so one is found by
    bisecting on the time codes in the sector headers."""

    def __init__(self, f, d):
        self.f, self.size, self.skip = f, d["size"], d["skip"]
        self.first, self.last = d["first"], d["last"]
        self.frames = d["tracks"][-1]["end"]
        self.done: dict[int, np.ndarray] = {}  # recently decoded
        self.next, self.stream, self.bad = -1, None, 0

    def _sector(self, n):
        """[(starts a frame, its number, data)] for the sound in one sector."""
        self.f.seek(n * self.size + self.skip)
        s = self.f.read(2048)
        if len(s) < 2048:
            raise OSError("The file ended early.")
        packets, infos, coded = s[0] >> 5, s[0] >> 2 & 7, s[0] & 1
        at = 1 + 2 * packets
        times = [(s[i] * 60 + s[i + 1]) * 75 + s[i + 2] for i in range(at, at + infos * (3 + coded), 3 + coded)]
        at += infos * (3 + coded)
        out = []
        for i in range(packets):
            v = s[1 + 2 * i] << 8 | s[2 + 2 * i]
            if v >> 11 & 7 == 2:
                begins = bool(v >> 15 and times)
                out.append((begins, times.pop(0) if begins else None, s[at:at + (v & 2047)]))
            at += v & 2047
        return out

    def _from(self, frame):
        """Compressed frames in order, starting with `frame`."""
        lo, hi = self.first, self.last
        while lo < hi:  # the last sector in which a frame up to this one starts
            mid = at = (lo + hi + 1) // 2
            while at <= hi and not (t := [n for b, n, _ in self._sector(at) if b]):
                at += 1
            if at <= hi and t[0] <= frame:
                lo = at
            else:
                hi = mid - 1
        number, data = None, []
        for n in range(lo, self.last + 1):
            for begins, new, piece in self._sector(n):
                if begins:
                    if number is not None and number >= frame:
                        yield number, b"".join(data)
                    number, data = new, []
                data.append(piece)
        if number is not None and number >= frame:
            yield number, b"".join(data)

    def frame(self, n) -> np.ndarray:
        """1/75 s as (bytes, channels)."""
        if n in self.done:
            return self.done[n]
        if n != self.next:
            self.stream = self._from(n)
        self.next = n + 1
        number, data = next(self.stream, (None, b""))
        out = np.full(FRAME * 2, 0x69, np.uint8)  # silence, should this frame be damaged
        if number != n or _dst(data, len(data), out.ctypes.data, 2):
            out[:] = 0x69
            self.next = -1
            self.bad += 1
            if self.bad > 75:
                raise ValueError("This SACD image is damaged.")
        while len(self.done) >= 64:
            del self.done[next(iter(self.done))]
        self.done[n] = out = out.reshape(-1, 2)
        return out

    def read(self, first, n) -> np.ndarray:
        f0, f1 = first // FRAME, (first + n - 1) // FRAME + 1
        return np.concatenate([self.frame(f) for f in range(f0, f1)])[first - f0 * FRAME:][:n].T


class DsdFile:
    """Random access to the bits of a file, one row of bytes per channel, first bit highest."""

    sector = 0
    packed: _Compressed | None = None

    def __init__(self, path: str):
        self.f = open(path, "rb")
        try:
            size = os.fstat(self.f.fileno()).st_size
            magic = self.f.read(4)
            if magic == b"DSD ":
                self._dsf(size)
            elif magic == b"FRM8":
                self._dff(size)
            elif path.lower().endswith(".iso"):
                self._sacd(size)
            else:
                raise ValueError("This is not a DSF or DSDIFF file.")
            if self.bytes <= 0 or self.channels < 1 or self.rate < 1_000_000:
                raise ValueError("This DSD file is damaged or incomplete.")
        except struct.error:
            self.f.close()
            raise ValueError("This DSD file is damaged or incomplete.") from None
        except BaseException:
            self.f.close()
            raise

    def _dsf(self, size):
        self.f.seek(28)
        head = self.f.read(64)
        if head[:4] != b"fmt ":
            raise ValueError("This DSF file has no format description.")
        length, _, _, _, self.channels, self.rate, bits, samples, self.block = struct.unpack(
            "<QIIIIIIQI", head[4:48])
        self.lsb_first = bits == 1
        self.f.seek(28 + length)
        if self.f.read(4) != b"data":
            raise ValueError("This DSF file has no audio.")
        self.start = 28 + length + 12
        self.interleaved = False
        blocks = max(0, size - self.start) // (self.block * self.channels)
        self.bytes = min(samples // 8, blocks * self.block)  # less if the file is cut short

    def _dff(self, size):
        self.rate = self.channels = self.bytes = 0
        self.lsb_first, self.interleaved = False, True
        at, end = 16, size
        while at + 12 <= end:
            self.f.seek(at)
            cid, n = struct.unpack(">4sQ", self.f.read(12))
            if cid == b"PROP":
                self._dff_properties(self.f.read(min(n, 1 << 20)))
            elif cid == b"DSD ":
                self.start = at + 12
                self.bytes = min(n, size - self.start) // max(1, self.channels)
            elif cid == b"DST ":
                raise ValueError("This DSDIFF file is DST-compressed, which is not supported.")
            at += 12 + n + (n & 1)

    def _dff_properties(self, data):
        at = 4
        while at + 12 <= len(data):
            cid, n = struct.unpack(">4sQ", data[at:at + 12])
            body = data[at + 12:at + 12 + n]
            if cid == b"FS  ":
                self.rate = struct.unpack(">I", body[:4])[0]
            elif cid == b"CHNL":
                self.channels = struct.unpack(">H", body[:2])[0]
            elif cid == b"CMPR" and body[:4] != b"DSD ":
                raise ValueError("This DSDIFF file is DST-compressed, which is not supported.")
            at += 12 + n + (n & 1)

    def _sacd(self, size):
        d = _disc(self.f)
        self.rate, self.channels, self.lsb_first, self.interleaved = 2822400, 2, False, True
        self.sector, self.skip, self.start = d["size"], d["skip"], d["first"] * d["size"]
        if d["compressed"]:
            self.packed = _Compressed(self.f, d)
            self.bytes = self.packed.frames * FRAME
            return
        sectors = min(d["last"] + 1, size // d["size"]) - d["first"]
        self.bytes = sectors * 1008

    def _inside(self, first: int, n: int) -> np.ndarray:
        if n <= 0:
            return np.zeros((self.channels, 0), np.uint8)
        if self.packed:
            return self.packed.read(first, n)
        if self.sector:
            # Three 75ths of a second fill 14 sectors: 32 bytes of bookkeeping, then 2016 of sound.
            s0, s1 = first // 1008, (first + n - 1) // 1008 + 1
            self.f.seek(self.start + s0 * self.sector)
            raw = np.frombuffer(self.f.read((s1 - s0) * self.sector), np.uint8)
            if len(raw) < (s1 - s0) * self.sector:
                raise OSError("The file ended early.")
            raw = raw.reshape(-1, self.sector)[:, self.skip + 32:self.skip + 2048].reshape(-1, 2)
            return raw[first - s0 * 1008:][:n].T
        if self.interleaved:
            self.f.seek(self.start + first * self.channels)
            raw = np.frombuffer(self.f.read(n * self.channels), np.uint8)
            if len(raw) < n * self.channels:
                raise OSError("The file ended early.")
            out = raw.reshape(-1, self.channels).T
        else:
            b0, b1 = first // self.block, (first + n - 1) // self.block + 1
            stride = self.block * self.channels
            self.f.seek(self.start + b0 * stride)
            raw = np.frombuffer(self.f.read((b1 - b0) * stride), np.uint8)
            if len(raw) < (b1 - b0) * stride:
                raise OSError("The file ended early.")
            out = raw.reshape(-1, self.channels, self.block).transpose(1, 0, 2).reshape(self.channels, -1)
            out = out[:, first - b0 * self.block:][:, :n]
        return _REVERSE[out] if self.lsb_first else out

    def read(self, first: int, n: int) -> np.ndarray:
        """`n` bytes per channel from byte `first`. Beyond either end the sound is
        mirrored, so that a filter sees no edge where one track runs into the next."""
        last = first + n
        parts = []
        if first < 0:
            parts.append(_REVERSE[self._inside(max(0, -last), -first - max(0, -last))[:, ::-1]])
        parts.append(self._inside(max(0, first), min(last, self.bytes) - max(0, first)))
        if last > self.bytes:
            skip = max(0, first - self.bytes)
            count = last - self.bytes - skip
            parts.append(_REVERSE[self._inside(self.bytes - skip - count, count)[:, ::-1]])
        return np.concatenate(parts, axis=1)

    def close(self):
        self.f.close()


def _lowpass(taps: int, cut: float) -> np.ndarray:
    """Kaiser-windowed sinc, about 130 dB down; `cut` is a fraction of the sample rate."""
    t = np.arange(taps) - (taps - 1) / 2
    h = np.sinc(2 * cut * t) * np.kaiser(taps, 13.4)
    return h / h.sum()


def _taps(width: float) -> int:
    return int(np.ceil(122 / (2.285 * 2 * np.pi * width))) + 1


def pcm_rates(rate: int) -> list[int]:
    """Exact fractions of a DSD rate, best first: 176.4, 88.2 and 44.1 kHz for SACD."""
    base = rate // max(1, round(rate / 2822400))
    return [base // 16, base // 32, base // 64]


class Pcm:
    """DSD converted to left-justified int32 PCM. Every read stands alone, so the
    result does not depend on where reading started."""

    def __init__(self, path: str, rate: int):
        self.src = DsdFile(path)
        self.rate, self.channels = rate, self.src.channels
        self.step = max(1, round(self.src.rate / 2822400))  # bytes per intermediate sample
        middle = self.src.rate // (8 * self.step)
        if rate not in pcm_rates(self.src.rate):
            self.src.close()
            raise ValueError(f"DSD cannot be converted to {rate} Hz.")
        self.keep = middle // rate
        # The top of the audible band stays flat; DSD's own noise above it goes.
        flat, stop = {2: (30e3, 60e3), 4: (30e3, 44.1e3), 8: (20e3, 24.1e3)}[self.keep]
        n = -(-_taps((middle - stop - flat) / self.src.rate) // 16) * 16
        h = _lowpass(n, middle / 2 / self.src.rate)
        # Eight taps at a time: what each possible byte adds to the sum.
        self.table = h.reshape(-1, 8) @ _PM1.T
        self.half = _taps((stop - flat) / middle) // 2 + 1
        self.fir = _lowpass(2 * self.half + 1, (flat + stop) / 2 / middle)
        self.frames = self.src.bytes // (self.step * self.keep)
        self.at = 0

    def seek(self, frame: int):
        self.at = max(0, min(frame, self.frames))

    def read(self, n: int) -> np.ndarray:
        n = min(n, self.frames - self.at)
        if n <= 0:
            return np.zeros((0, self.channels), np.int32)
        first, count = self.at * self.keep - self.half, (n - 1) * self.keep + 2 * self.half + 1
        k = len(self.table)
        raw = self.src.read(first * self.step - k // 2, (count - 1) * self.step + k)
        mid = np.zeros((self.channels, count))
        for i, row in enumerate(self.table):
            mid += row[raw[:, i:i + (count - 1) * self.step + 1:self.step]]
        out = np.lib.stride_tricks.sliding_window_view(mid, len(self.fir), axis=1)[:, ::self.keep] @ self.fir
        self.at += n
        return np.clip(np.rint(out.T * 2147483648.0), -2147483648, 2147483647).astype(np.int32)

    def close(self):
        self.src.close()


class Dop:
    """The untouched bits as 24-bit "PCM": sixteen of them under a marker byte that alternates."""

    def __init__(self, path: str):
        self.src = DsdFile(path)
        self.rate, self.channels = self.src.rate // 16, self.src.channels
        self.frames = self.src.bytes // 4 * 2  # even, so the marker keeps alternating into the next track
        self.at = 0

    def seek(self, frame: int):
        self.at = max(0, min(frame, self.frames)) // 2 * 2

    def read(self, n: int) -> np.ndarray:
        n = min(n, self.frames - self.at)
        if n <= 0:
            return np.zeros((0, self.channels), np.int32)
        b = self.src.read(self.at * 2, n * 2).reshape(self.channels, n, 2).astype(np.uint32)
        marker = np.where((np.arange(n) + self.at) % 2, 0xFA, 0x05).astype(np.uint32)
        self.at += n
        return ((marker << 24) | (b[..., 0] << 16) | (b[..., 1] << 8)).T.astype(np.int32)

    def close(self):
        self.src.close()


def name(rate: int) -> str:
    return f"DSD{64 * max(1, round(rate / 2822400))}"
