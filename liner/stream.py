"""Music on its way from the server to another computer's sound card.

The server decodes, so whatever it can play the other computer can too, and sends one of:

    pcm    the samples as they are
    flac   the same samples, losslessly compressed
    opus   lossy, at 320, 192 or 128 kbit/s and always 48 kHz

The body is a sequence of blocks, each a 32-bit length and that many bytes. The first is a JSON
description; an empty one marks the end, so a broken connection is never mistaken for it. FLAC
blocks are complete little files, which makes joining, seeking and reconnecting exact.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import http.client
import io
import json
import struct
import time
from fractions import Fraction
from urllib.parse import urlsplit

import numpy as np
import soundfile as sf

FORMATS = ("flac", "opus-320", "opus-192", "opus-128", "pcm")
OPUS_RATE, OPUS_FRAME = 48000, 960
OPUS_RUN_IN = 3840  # 80 ms, for the decoder to settle after a jump
PATIENCE = 45       # seconds to keep trying a server that does not answer
_BLOCK = struct.Struct("<I")
_BYTES = {"S16_LE": 2, "S24_3LE": 3, "S32_LE": 4}


class Traffic:
    """How much music goes over the network to whoever is playing it."""

    MOMENT, MINUTE = 5, 60  # seconds that "now" and "lately" look back

    def __init__(self, clock=time.monotonic):
        self.clock, self.who = clock, None
        self.start(None)

    def start(self, who: str | None):
        self.who, self.total, self.seconds, self.began = who, 0, {}, self.clock()

    def add(self, who: str | None, size: int):
        if who != self.who:
            self.start(who)
        now = int(self.clock())
        self.total += size
        self.seconds[now] = self.seconds.get(now, 0) + size
        while (first := next(iter(self.seconds))) < now - self.MINUTE:
            del self.seconds[first]

    def report(self, who: str | None) -> dict:
        """Bits per second, and bytes in all, since the music moved to `who`."""
        if who != self.who:
            return {"now": 0, "minute": 0, "total": 0}
        t, seconds = self.clock(), dict(self.seconds)

        def rate(span):
            first = int(t) - span + 1  # whole seconds, and the part of this one that has passed
            return round(8 * sum(n for s, n in seconds.items() if s >= first) / max(1.0, t - max(first, self.began)))
        return {"now": rate(self.MOMENT), "minute": rate(self.MINUTE), "total": self.total}


# -- server side ---------------------------------------------------------------


def _frame(data: bytes) -> bytes:
    return _BLOCK.pack(len(data)) + data


def _round24(x: np.ndarray) -> np.ndarray:
    y = (x.astype(np.int64) + 128) >> 8
    return (np.minimum(y, 0x7FFFFF) << 8).astype(np.int32)


def send(path: str, device: dict, kind: str, start: float):
    """Yield the blocks for one song, from `start` seconds in."""
    from .engine import open_source, pack
    if kind not in FORMATS:
        raise ValueError("Unknown stream format.")
    kind, _, kbps = kind.partition("-")
    if kind == "opus":
        device = {**device, "dop": False}  # DSD cannot survive lossy coding
    src = open_source(path, device)
    try:
        if kind == "opus" and src.channels > 2:
            kind = "flac"
        dop, bits = bool(getattr(src, "dop", False)), src.bits
        about = {"rate": src.rate, "channels": src.channels, "bits": bits, "frames": src.frames, "lossy": src.lossy,
                 "format": src.format, "dsd": getattr(src, "dsd", None), "dop": dop, "sent": kind}
        at = max(0, min(int(start * src.rate), src.frames - 1))
        if kind == "opus":
            yield from _opus(src, {**about, "kbps": int(kbps)}, start)
            return
        rounded = not bits and (src.lossy or about["dsd"])  # decoded from something that never had 32 bits
        depth = 24 if rounded else bits or 32
        container = "S16_LE" if depth <= 16 else "S24_3LE" if depth <= 24 else "S32_LE"
        if kind == "flac" and (depth > 24 or src.rate > 384000):
            about["sent"] = kind = "pcm"
        if at:
            src.seek(at)
        yield _frame(json.dumps({**about, "at": at, "container": container}).encode())
        size = 4096 * max(1, round(src.rate / 8192))  # half a second, in whole FLAC frames
        while len(x := _fill(src, size)):
            if rounded:
                x = _round24(x)
            if kind == "pcm":
                yield _frame(pack(x, container))
            else:
                f = io.BytesIO()
                sf.write(f, x, src.rate, format="FLAC", subtype="PCM_16" if depth <= 16 else "PCM_24")
                yield _frame(f.getvalue())
        yield _frame(b"")
    finally:
        src.close()


def _fill(src, size: int) -> np.ndarray:
    parts, n = [], 0
    while n < size and len(x := src.read(size - n)):
        parts.append(x)
        n += len(x)
    return np.concatenate(parts) if parts else np.empty((0, src.channels), np.int32)


def _opus(src, about: dict, start: float):
    import av
    layout = "mono" if src.channels == 1 else "stereo"
    frames = -(-src.frames * OPUS_RATE // src.rate)
    at = max(0, min(int(start * OPUS_RATE), frames - 1))
    begin = max(0, at - OPUS_RUN_IN) * src.rate // OPUS_RATE  # in the file's own frames
    if begin:
        src.seek(begin)
    enc = av.CodecContext.create("libopus", "w")
    enc.sample_rate, enc.layout, enc.format, enc.bit_rate = OPUS_RATE, layout, "flt", about["kbps"] * 1000
    enc.time_base = Fraction(1, OPUS_RATE)
    enc.options = {"application": "audio", "compression_level": "10", "frame_duration": "20", "vbr": "on"}
    enc.open()
    delay = struct.unpack_from("<H", bytes(enc.extradata), 10)[0]  # from the OpusHead
    skip = delay + at - round(begin * OPUS_RATE / src.rate)
    yield _frame(json.dumps({**about, "at": at, "frames": frames, "rate": OPUS_RATE, "bits": None, "skip": skip,
                             "original": {"rate": about["rate"], "bits": about["bits"], "lossy": about["lossy"]}}).encode())
    graph = _graph(av, src.rate, layout, "flt")
    left, pts, made = np.empty((0, src.channels), np.float32), 0, 0

    def resampled():
        return [f.to_ndarray().reshape(-1, src.channels) for f in _pull(av, graph)]

    def packets(x):
        nonlocal made
        out = b""
        for i in range(0, len(x) - OPUS_FRAME + 1, OPUS_FRAME):
            f = av.AudioFrame.from_ndarray(np.ascontiguousarray(x[i:i + OPUS_FRAME]).reshape(1, -1), "flt", layout)
            f.sample_rate, f.pts = OPUS_RATE, made
            made += OPUS_FRAME
            out += b"".join(_frame(bytes(p)) for p in enc.encode(f))
        return out

    while len(x := _fill(src, 4096 * max(1, round(src.rate / 8192)))):
        graph.push(_to_frame(av, x, layout, src.rate, pts))
        pts += len(x)
        left = np.concatenate([left, *resampled()])
        whole = len(left) // OPUS_FRAME * OPUS_FRAME
        if out := packets(left[:whole]):
            yield out
        left = left[whole:]
    graph.push(None)
    left = np.concatenate([left, *resampled()])
    short = skip + frames - at + OPUS_FRAME - made - len(left)  # silence to push the last samples through
    left = np.concatenate([left, np.zeros((max(0, short) + OPUS_FRAME, src.channels), np.float32)])
    yield packets(left) + b"".join(_frame(bytes(p)) for p in enc.encode(None)) + _frame(b"")


def to_file(path: str, device: dict, kind: str, mp3: bool, target, most: int = 0) -> dict:
    """The whole song as an ordinary file, for a web browser or network speaker to play. Returns
    what is in it. `most` is the highest sample rate the player takes, if it has a limit."""
    import av
    from .engine import open_source
    if kind not in FORMATS:
        raise ValueError("Unknown stream format.")
    kind, _, kbps = kind.partition("-")
    src = open_source(path, {**device, "dop": False})
    try:
        about = {"rate": src.rate, "channels": src.channels, "bits": src.bits, "lossy": src.lossy, "format": src.format,
                 "duration": src.frames / src.rate, "sent": "flac"}
        if getattr(src, "dsd", None):
            about.update(dsd=src.dsd, dop=False)
        if most and src.channels > 2:
            raise ValueError("Network speakers play stereo only, and this song has more channels.")
        if kind != "opus" and most and src.rate > most:
            rate = most // 44100 * 44100 if src.rate % 44100 == 0 else most // 48000 * 48000
            about.update(rate=rate, bits=24, original={"rate": src.rate, "bits": src.bits, "lossy": src.lossy})
            graph = _graph(av, src.rate, "mono" if src.channels == 1 else "stereo", "flt", 0, rate)
            with sf.SoundFile(target, "w", rate, src.channels, "PCM_24", format="FLAC") as f:
                pts, x = 0, src.read(65536)
                while x is not None:
                    graph.push(_to_frame(av, x, "mono" if src.channels == 1 else "stereo", src.rate, pts) if len(x) else None)
                    pts += len(x)
                    for y in _pull(av, graph):
                        f.write(y.to_ndarray().reshape(-1, src.channels))
                    x = src.read(65536) if len(x) else None
            return about
        if kind != "opus" or src.channels > 2:
            depth = 16 if src.bits and src.bits <= 16 else 24
            with sf.SoundFile(target, "w", min(src.rate, 655350), src.channels, f"PCM_{depth}", format="FLAC") as f:
                while len(x := src.read(65536)):
                    f.write(_round24(x) if depth == 24 and src.bits != 24 else x)
            return about
        layout = "mono" if src.channels == 1 else "stereo"
        about.update(sent="mp3" if mp3 else "opus", kbps=int(kbps), rate=OPUS_RATE, bits=None,
                     original={"rate": src.rate, "bits": src.bits, "lossy": src.lossy})
        with av.open(str(target), "w", format="mp3" if mp3 else "ogg") as out:
            to = out.add_stream("libmp3lame" if mp3 else "libopus", rate=OPUS_RATE, layout=layout)
            coder = to.codec_context
            coder.bit_rate = int(kbps) * 1000
            fmt = "fltp" if mp3 else "flt"
            coder.format = fmt
            if not mp3:
                coder.options = {"application": "audio", "compression_level": "10", "vbr": "on"}
            graph = _graph(av, src.rate, layout, fmt, 1152 if mp3 else OPUS_FRAME)
            pts = 0
            while True:
                x = src.read(65536)
                if len(x):
                    f = _to_frame(av, x, layout, src.rate, pts)
                    pts += len(x)
                graph.push(f if len(x) else None)
                for y in _pull(av, graph):
                    out.mux(to.encode(y))
                if not len(x):
                    break
            out.mux(to.encode(None))
        return about
    finally:
        src.close()


def _graph(av, rate: int, layout: str, fmt: str, size: int = 0, to: int = OPUS_RATE):
    """To another sample rate with a long, steep filter."""
    g = av.filter.Graph()
    chain = [g.add("abuffer", f"sample_rate={rate}:sample_fmt=flt:channel_layout={layout}:time_base=1/{rate}"),
             g.add("aresample", f"{to}:filter_size=64:phase_shift=10:cutoff=0.98"),
             g.add("aformat", f"sample_fmts={fmt}:sample_rates={to}:channel_layouts={layout}")]
    if size:
        chain.append(g.add("asetnsamples", f"n={size}:p=0"))
    chain.append(g.add("abuffersink"))
    for a, b in zip(chain, chain[1:]):
        a.link_to(b)
    g.configure()
    return g


def _to_frame(av, x: np.ndarray, layout: str, rate: int, pts: int):
    y = (x.astype(np.float64) / 2147483648.0).astype(np.float32)
    f = av.AudioFrame.from_ndarray(y.reshape(1, -1), "flt", layout)
    f.sample_rate, f.pts = rate, pts
    return f


def _pull(av, graph):
    while True:
        try:
            yield graph.pull()
        except (av.BlockingIOError, av.EOFError):
            return


# -- receiving side ------------------------------------------------------------


class _Opus:
    """libopus, as far as decoding needs it."""

    _lib = None

    def __init__(self, channels: int):
        if not _Opus._lib:
            lib = ctypes.CDLL(ctypes.util.find_library("opus") or "libopus.so.0")
            lib.opus_decoder_create.restype = ctypes.c_void_p
            lib.opus_decoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
            lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
            lib.opus_decode_float.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32, ctypes.c_void_p,
                                              ctypes.c_int, ctypes.c_int]
            _Opus._lib = lib
        error = ctypes.c_int()
        self.channels = channels
        self.out = np.empty((5760, channels), np.float32)
        self.d = self._lib.opus_decoder_create(OPUS_RATE, channels, ctypes.byref(error))
        if not self.d:
            raise RuntimeError("Opus could not be started.")

    def decode(self, packet: bytes) -> np.ndarray:
        n = self._lib.opus_decode_float(self.d, packet, len(packet), self.out.ctypes.data, len(self.out), 0)
        if n < 0:
            raise ValueError("The stream is damaged.")
        return self.out[:n].astype(np.float64)

    def close(self):
        if self.d:
            self._lib.opus_decoder_destroy(self.d)
            self.d = None


class RemoteSource:
    """A song on the server, read like a file. Survives short losses of the network."""

    def __init__(self, server: str, track: int, kind: str, start: float = 0.0, cancelled=lambda: False,
                 ref: str | None = None):
        self.server, self.track, self.kind, self.cancelled = urlsplit(server), track, kind, cancelled
        self.ref = ref  # which player is asking; several may be playing
        self.conn = self.body = self.opus = None
        self._connect(start)
        i = self.about
        self.rate, self.channels, self.frames, self.bits = i["rate"], i["channels"], i["frames"], i["bits"]
        self.format, self.lossy, self.dsd, self.dop = i["format"], i["lossy"], i["dsd"], i["dop"]
        self.sent, self.original, self.kbps = i["sent"], i.get("original"), i.get("kbps")

    def _open(self, start: float):
        self.close()
        u = self.server
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        self.conn = cls(u.hostname, u.port, timeout=8)
        self.conn.request("GET", f"/api/tracks/{self.track}/stream?format={self.kind}&start={start!r}"
                                 + (f"&to={self.ref}" if self.ref else ""))
        r = self.conn.getresponse()
        if r.status == 404:
            raise FileNotFoundError("The file is missing.")
        if r.status != 200:
            raise ValueError(r.read(300).decode("utf-8", "replace") or "The server could not play this file.")
        self.body = r
        self.about = json.loads(self._block())
        self.at, self.skip = self.about["at"], self.about.get("skip", 0)
        if self.about["sent"] == "opus":
            self.opus = _Opus(self.about["channels"])

    def _connect(self, start: float):
        """Open the stream, waiting for a server or network that is briefly away."""
        begun, wait = time.monotonic(), 0.25
        while True:
            try:
                return self._open(start)
            except FileNotFoundError:
                raise
            except (OSError, http.client.HTTPException) as e:
                if self.cancelled() or time.monotonic() - begun > PATIENCE:
                    raise OSError("The server is not answering.") from e
            time.sleep(wait)
            wait = min(2.0, wait * 2)

    def _exactly(self, n: int) -> bytes:
        out = b""
        while len(out) < n:
            part = self.body.read(n - len(out))
            if not part:
                raise ConnectionError("The connection was lost.")
            out += part
        return out

    def _block(self) -> bytes:
        n = _BLOCK.unpack(self._exactly(4))[0]
        if n > 64 << 20:
            raise ValueError("The stream is damaged.")
        return self._exactly(n)

    def seek(self, frame: int) -> None:
        if frame != self.at:
            self._connect((frame + 0.5) / self.rate)

    def read(self, n: int) -> np.ndarray:
        """The next samples, however many arrived together. None left means the song is over."""
        while self.at < self.frames:
            try:
                data = self._block()
            except (OSError, http.client.HTTPException):
                if self.cancelled():
                    raise
                self._connect((self.at + 0.5) / self.rate)
                continue
            if not data:
                break
            x = self._decode(data)[:self.frames - self.at]
            if len(x):
                self.at += len(x)
                return x
        return np.empty((0, self.channels), np.int32)

    def _decode(self, data: bytes) -> np.ndarray:
        if self.sent == "opus":
            from .engine import float_to_int32
            x = [self.opus.decode(data)]
            while len(x) < 10 and self.at + 960 * len(x) < self.frames:  # a fifth of a second at a time
                try:
                    data = self._block()
                except (OSError, http.client.HTTPException):
                    break  # the next read reconnects
                if not data:
                    break
                x.append(self.opus.decode(data))
            y = np.concatenate(x)
            drop = min(self.skip, len(y))
            self.skip -= drop
            return float_to_int32(y[drop:])
        if self.sent == "flac":
            return sf.read(io.BytesIO(data), dtype="int32", always_2d=True)[0]
        c = self.about["container"]
        if c == "S24_3LE":
            b = np.zeros((len(data) // 3, 4), np.uint8)
            b[:, 1:] = np.frombuffer(data, np.uint8).reshape(-1, 3)
            x = b.view("<i4")
        elif c == "S16_LE":
            x = np.frombuffer(data, "<i2").astype(np.int32) << 16
        else:
            x = np.frombuffer(data, "<i4")
        return x.reshape(-1, self.channels).astype(np.int32, copy=False)

    def close(self) -> None:
        if self.body:
            self.body.close()
        if self.conn:
            self.conn.close()
        if self.opus:
            self.opus.close()
        self.conn = self.body = self.opus = None
