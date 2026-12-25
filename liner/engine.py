"""The audio engine. Runs as its own process so that nothing else (scanning,
web traffic, garbage collection of a big library query) can disturb playback.

Protocol: one JSON object per line, commands on stdin and events on stdout.

Signal path:

    file -> decoder thread -> RAM buffer (~12 s) -> output thread -> ALSA

Samples travel as int32, left-justified, which holds 16-, 24- and 32-bit PCM
exactly. There is no gain, dither, resampling, crossfade or normalization stage
anywhere in this file. Consecutive tracks with the same sample rate and channel
count are written to the device as one uninterrupted stream, which is what makes
playback gapless.

The one stage that changes samples is effects.py, and only while the listener has effects
turned on. Without them it is not called, and the path is exactly as described above. Two more
stay out of the way unless asked for, both in sync.py: a volume control for outputs that have
none, and the small corrections that keep several players in step.

DSD is the other exception: hardware that does not take it needs it converted to
PCM. See dsd.py.
"""

from __future__ import annotations

import errno
import json
import os
import re
import sys
import threading
import time
from collections import deque

import numpy as np
import soundfile as sf

from . import alsa, dsd, effects, parts, sync
from .ape import Ape
from .reserve import Reservation, give_back

BUFFER_SECONDS = 12
BLOCK_FRAMES = 8192
PAUSE_RELEASE_SECONDS = 15
IDLE_RELEASE_SECONDS = 3
SLICE_FRAMES = 1024     # with effects on, work in small steps so that a turned knob is heard soon
CLOSE_SECONDS = 0.12    # and for this long keep little in the device's own buffer
TURNING_SECONDS = 20    # after the last change

_PCM_BITS = {"PCM_S8": 8, "PCM_U8": 8, "PCM_16": 16, "PCM_24": 24, "PCM_32": 32}
# WAV/FLAC order (FL FR FC LFE BL BR SL SR) -> ALSA order (FL FR RL RR FC LFE SL SR)
_CHANNEL_MAP = {6: [0, 1, 4, 5, 2, 3], 8: [0, 1, 4, 5, 2, 3, 6, 7]}


class Unsupported(Exception):
    """The device cannot take this track without altering it."""


class Source:
    """Decodes one file to left-justified int32 frames."""

    def __init__(self, path: str):
        self.f = sf.SoundFile(path)
        self.rate = self.f.samplerate
        self.channels = self.f.channels
        self.frames = self.f.frames
        self.bits = _PCM_BITS.get(self.f.subtype)  # None for float and lossy sources
        self.lossy = self.f.subtype.startswith("MPEG") or self.f.format == "OGG"
        self.format = "MP3" if self.f.subtype.startswith("MPEG") else self.f.format

    def seek(self, frame: int) -> None:
        self.f.seek(max(0, min(frame, self.frames)))

    def read(self, n: int) -> np.ndarray:
        if self.bits:
            return self.f.read(n, dtype="int32", always_2d=True)
        x = self.f.read(n, dtype="float64", always_2d=True)
        return float_to_int32(x)

    def close(self) -> None:
        self.f.close()


class DsdSource:
    """A DSD file, in the best form the output can take."""

    lossy = False

    def __init__(self, path: str, device: dict | None):
        device = device or {}
        caps = device.get("caps") or {}
        rates = caps.get("rates") or []
        hardware = device.get("kind") == "hardware"
        f = dsd.DsdFile(path)
        f.close()
        self.dop = bool(device.get("dop") and hardware and caps.get("bits", 0) >= 24
                        and f.rate // 16 in rates)
        if self.dop:
            self.f = dsd.Dop(path)
        else:
            usable = dsd.pcm_rates(f.rate)
            # A desktop mixer resamples anyway; an unknown device most likely takes the lowest.
            rate = next((r for r in usable if r in rates), usable[2] if hardware else usable[1])
            self.f = dsd.Pcm(path, rate)
        self.rate, self.channels, self.frames = self.f.rate, self.f.channels, self.f.frames
        self.bits = 24 if self.dop else None
        self.format, self.dsd = dsd.name(f.rate), f.rate
        self.seek, self.read, self.close = self.f.seek, self.f.read, self.f.close


def open_source(path: str, device: dict | None = None):
    part = parts.split(path)
    path = part[0] if part else path
    if path.lower().endswith(dsd.EXTENSIONS):
        src = DsdSource(path, device)
    else:
        src = Ape(path) if path.lower().endswith(".ape") else Source(path)
    return parts.Clip(src, part[2], part[3]) if part else src


def float_to_int32(x: np.ndarray) -> np.ndarray:
    """Exact for any float whose value fits in 32 bits; out-of-range peaks clip."""
    return np.clip(np.rint(x * 2147483648.0), -2147483648, 2147483647).astype(np.int32)


def pack(x: np.ndarray, container: str) -> bytes:
    """Place left-justified int32 samples in the device's sample container."""
    if container == "S32_LE":
        return x.astype("<i4", copy=False).tobytes()
    if container == "S16_LE":
        return (x >> 16).astype("<i2").tobytes()
    y = (x >> 8).astype("<i4")
    if container == "S24_LE":
        return y.tobytes()
    if container == "S24_3LE":
        return y.reshape(-1).view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
    raise ValueError(container)


def fit_channels(x: np.ndarray, out: int) -> np.ndarray:
    n = x.shape[1]
    if n == 1 and out == 2:
        return np.repeat(x, 2, axis=1)
    if n in _CHANNEL_MAP:
        return x[:, _CHANNEL_MAP[n]]
    return x


def effects_config(given) -> dict | None:
    config = effects.clean(given)
    return config if effects.active(config) else None


class Segment:
    """A track's place in the output stream."""

    def __init__(self, item: dict, start: float = 0.0):
        self.token = item["token"]
        self.path = item["path"]
        self.start = start
        self.src: Source | None = None
        self.info: dict = {}
        self.cancelled = False
        self.committed = False  # some of it has been handed to the device
        self.announced = False
        self.due: float | None = None  # when frame 0 is to be heard, by the shared clock


def stream_key(info: dict) -> tuple:
    """Tracks with the same key are written as one uninterrupted stream."""
    return info["rate"], info["channels"], bool(info.get("dop"))


def song_key(info: dict) -> tuple:
    """The same on every player, however the song was sent there."""
    return info.get("dsd") or (info.get("original") or info)["rate"], info["channels"]


class Output:
    """An open device plus what we decided about how to feed it."""

    def __init__(self, cfg: dict, seg: Segment, reservation: Reservation | None = None):
        info = seg.info
        self.key = stream_key(info)
        self.dop = bool(info.get("dop"))
        self.card = cfg.get("card_index")
        self.reservation = reservation
        self.pcm = None
        device = cfg["id"]
        hardware = cfg["kind"] == "hardware"
        self.converted = False
        try:
            self.pcm = self._open(device, cfg)
            caps = self.pcm.caps()
            container = caps.container()
            if not container:
                raise Unsupported("This output has no PCM sample format Clanker's Liner Notes can use.")
            channels = info["channels"]
            if channels == 1 and 1 not in caps.channels and 2 in caps.channels:
                channels = 2  # both speakers get the identical signal
            problem = None
            if info["rate"] not in caps.rates and hardware:
                top = max(caps.rates, default=0)
                problem = (f"This track is {info['rate'] / 1000:g} kHz, and this output "
                           f"goes up to {top / 1000:g} kHz.") if info["rate"] > top else (
                           f"This output does not accept {info['rate'] / 1000:g} kHz.")
            elif channels not in caps.channels:
                problem = f"This track has {channels} channels; this output does not accept that."
            elif info["bits"] and info["bits"] > alsa.FORMATS[container][1]:
                problem = (f"This track is {info['bits']}-bit, and this output is "
                           f"{alsa.FORMATS[container][1]}-bit.")
            if problem:
                if info.get("dop"):
                    raise Unsupported("This output cannot carry DSD unchanged. Turn off DoP for it.")
                if not cfg.get("allow_conversion"):
                    raise Unsupported(problem)
                self.pcm.close()
                self.converted = True
                self.pcm = alsa.Pcm(f'plug:SLAVE="{device}"')
                container = self.pcm.caps().container() or "S32_LE"
            self.container, self.channels = container, channels
            self.pcm.configure(info["rate"], channels, container,
                               resample=self.converted or not hardware)
        except BaseException:
            self.close()
            raise
        self.hardware = hardware
        self.fresh_effects()

    def fresh_effects(self):
        """Forget the sound that came before, as after a jump to another place."""
        bits = min(alsa.FORMATS[self.container][1], self.pcm.sbits or 32)
        self.effects = effects.Processor(self.pcm.rate, self.channels, bits)

    def _open(self, device: str, cfg: dict) -> alsa.Pcm:
        try:
            return alsa.Pcm(device)
        except alsa.AlsaError as e:
            if e.errno != errno.EBUSY or cfg["kind"] != "hardware":
                raise
        # In use, most likely by the desktop sound server. Ask it to step aside.
        if self.card is not None and not self.reservation:
            try:
                self.reservation = Reservation(self.card)
                granted = self.reservation.acquire()
            except Exception:  # no session bus (e.g. running as a system service)
                granted = False
            for _ in range(15 if granted else 0):
                try:
                    return alsa.Pcm(device)
                except alsa.AlsaError:
                    time.sleep(0.1)
        raise alsa.AlsaError(errno.EBUSY, "Another program is using this output.")

    def describe(self, info: dict) -> dict:
        # DSD that is not sent as DSD has been through our own conversion to PCM.
        converted = self.converted or bool(info.get("dsd") and not self.dop)
        exact = self.hardware and not converted
        return {
            "rate": self.pcm.rate, "channels": self.channels, "container": self.container,
            "bits": min(alsa.FORMATS[self.container][1], self.pcm.sbits or 32),
            "exact": exact and (not info["bits"]
                                or not self.pcm.sbits or self.pcm.sbits >= info["bits"])
                     and info.get("sent") != "opus",
            "converted": converted, "shared": not self.hardware,
        }

    def silence(self, n: int, at: int) -> bytes:
        """`n` silent frames, to follow the `at` already written. In DoP that is DSD's
        idle pattern: zeros would drop the DAC out of DSD."""
        if not self.dop:
            return bytes(n * alsa.FORMATS[self.container][2] * self.channels)
        marker = np.where((np.arange(n) + at) % 2, 0xFA, 0x05).astype(np.uint32)
        x = ((marker << 24) | 0x696900).astype(np.int32)
        return pack(np.repeat(x[:, None], self.channels, axis=1), self.container)

    def close(self, keep_reservation=False) -> Reservation | None:
        if self.pcm:
            self.pcm.close()
            self.pcm = None
        held, self.reservation = self.reservation, None
        if held and not keep_reservation:
            held.close()
            # Not a daemon thread: the engine must not exit before this is done.
            threading.Thread(target=self._give_back, daemon=False).start()
            held = None
        return held

    def _give_back(self) -> None:
        try:
            give_back(self.card)
        except Exception:  # the bus went away; nothing left to restore
            pass


class Engine:
    BUFFER = BUFFER_SECONDS

    def __init__(self, emit):
        self.emit = emit
        self.cv = threading.Condition()
        self.gen = 0
        self.active = False
        self.paused = False
        self.quit = False
        self.device: dict | None = None
        self.preroll_ms = 200
        self.pipeline: list[Segment] = []
        self.pending: deque[Segment] = deque()  # not yet decoding
        self.decoding: Segment | None = None
        self.chunks: deque = deque()  # (segment, int32 frames, first frame number)
        self.buffered = 0.0
        self.audible: Segment | None = None
        self.position = 0.0
        self.xruns = 0
        self.close_requested = False
        self.effects: dict | None = None
        self.effects_at = -1e9
        self.gain = 1.0
        self.sync = False      # playing in step with others
        self.clock = time.monotonic  # what they agree on
        self.steering = sync.Steering()

    # -- commands (called from the stdin thread) ---------------------------

    def cmd_device(self, device: dict, preroll_ms: int = 200, **_):
        with self.cv:
            changed = device != self.device
            self.device, self.preroll_ms = device, preroll_ms
            if changed:
                self.close_requested = True
                if self.active:
                    self._reload_here()
            self.cv.notify_all()

    def cmd_effects(self, effects: dict | None = None, **_):
        config = effects_config(effects)
        with self.cv:
            if config != self.effects:
                self.effects, self.effects_at = config, time.monotonic()

    def cmd_due(self, token: str, due: float, **_):
        """The exact moment a song began elsewhere, so that small differences never add up."""
        with self.cv:
            if self.sync and self.audible and self.audible.token == token:
                self.audible.due = due

    def cmd_volume(self, percent: float | None = None, **_):
        """In software. None is full: samples then pass untouched."""
        with self.cv:
            new = sync.gain(percent)
            if new != self.gain:
                self.gain, self.effects_at = new, time.monotonic()

    def cmd_play(self, item: dict, position: float = 0.0, upcoming=(), paused=False, at: float | None = None, **_):
        """`at` is the moment, by the shared clock, when `position` is to be heard."""
        with self.cv:
            self.sync = at is not None
            first = Segment(item, position)
            if self.sync:
                first.due = at - position
            self._load([first] + [Segment(i) for i in upcoming])
            self.paused = paused
            self.cv.notify_all()

    def cmd_upcoming(self, after: str, items: list[dict], **_):
        """Replace what follows the track `after`, keeping anything already
        decoded that is still right."""
        with self.cv:
            idx = next((i for i, s in enumerate(self.pipeline) if s.token == after), None)
            if idx is None:
                return
            tail = self.pipeline[idx + 1:]
            keep = 0
            while keep < len(tail) and (
                tail[keep].committed
                or (keep < len(items) and tail[keep].token == items[keep]["token"])
            ):
                keep += 1
            for seg in tail[keep:]:
                seg.cancelled = True
            fresh = [Segment(i) for i in items[keep:]]
            self.pipeline = self.pipeline[:idx + 1 + keep] + fresh
            self.pending = deque([s for s in self.pending if not s.cancelled] + fresh)
            self.chunks = deque(c for c in self.chunks if not c[0].cancelled)
            self._recount()
            self.cv.notify_all()

    def cmd_pause(self, **_):
        with self.cv:
            self.paused = True
            self.cv.notify_all()

    def cmd_resume(self, **_):
        with self.cv:
            self.paused = False
            self.cv.notify_all()

    def cmd_seek(self, position: float, **_):
        with self.cv:
            if self.active and self.audible:
                self._reload_here(position)
                self.cv.notify_all()

    def cmd_stop(self, **_):
        with self.cv:
            self._load([])
            self.close_requested = True
            self.cv.notify_all()

    def cmd_quit(self, **_):
        with self.cv:
            self._load([])
            self.quit = True
            self.cv.notify_all()

    # -- helpers, lock held ------------------------------------------------

    def _load(self, segments: list[Segment]):
        self.gen += 1
        for s in self.pipeline:
            s.cancelled = True
        self.pipeline = segments
        self.pending = deque(segments)
        self.chunks.clear()
        self.buffered = 0.0
        self.active = bool(segments)
        self.audible = segments[0] if segments else None
        self.position = segments[0].start if segments else 0.0

    def _reload_here(self, position: float | None = None):
        i = self.pipeline.index(self.audible)
        items = [{"token": s.token, "path": s.path} for s in self.pipeline[i:]]
        start = self.position if position is None else position
        first, due, now = Segment(items[0], start), self.audible.due, self.clock() if self.sync else None
        if self.sync and due is not None and now is not None:  # catch up with the others
            first.due, first.start = due, max(0.0, now - due + 1.0)
        self._load([first] + [Segment(x) for x in items[1:]])

    def _recount(self):
        self.buffered = sum(len(c[1]) / c[0].info["rate"] for c in self.chunks)

    # -- decoder thread ----------------------------------------------------

    def open(self, seg: Segment):
        return open_source(seg.path, self.device)

    def decode_loop(self):
        while True:
            with self.cv:
                while not self.quit and not self.pending:
                    self.cv.wait()
                if self.quit:
                    return
                seg = self.pending.popleft()
                self.decoding = seg
            error = None
            try:
                self._decode(seg)
            except (OSError, RuntimeError, ValueError) as e:
                missing = isinstance(e, FileNotFoundError) or (
                    not seg.path.startswith("stream:") and not os.path.exists(parts.file(seg.path)))
                error = "The file is missing." if missing else f"The file could not be decoded: {e}"
            finally:
                if seg.src:
                    seg.src.close()
            with self.cv:
                self.decoding = None
                if error and not seg.cancelled:
                    self.emit(event="error", kind="decode", token=seg.token, message=error)
                self.cv.notify_all()

    def _decode(self, seg: Segment):
        src = seg.src = self.open(seg)
        seg.info = {
            "rate": src.rate, "channels": src.channels, "bits": src.bits,
            "format": src.format, "lossy": src.lossy, "duration": src.frames / src.rate,
        }
        if getattr(src, "dsd", None):
            seg.info.update(dsd=src.dsd, dop=src.dop)
        if getattr(src, "sent", None):  # over the network, see stream.py
            seg.info.update(sent=src.sent, original=src.original, kbps=src.kbps)
        frame = min(int(seg.start * src.rate), max(0, src.frames - 1))
        if frame > 0:
            src.seek(frame)
        while True:
            x = src.read(BLOCK_FRAMES)
            if not len(x):
                return
            with self.cv:
                while self.buffered > self.BUFFER and not seg.cancelled and not self.quit:
                    self.cv.wait()
                if seg.cancelled or self.quit:
                    return
                self.chunks.append((seg, x, frame))
                self.buffered += len(x) / src.rate
                self.cv.notify_all()
            frame += len(x)

    # -- output thread -----------------------------------------------------

    def output_loop(self):
        out: Output | None = None
        gen = -1
        written = 0            # frames handed to the device since it was (re)started
        marks: deque = deque() # (written at start, segment, first frame)
        data, frames, offset = None, 0, 0
        taken = 0              # frames of the current chunk that are in `data` or were written
        padded = False
        paused_at = idle_since = None
        hw_paused = False
        last_report = 0.0

        held: Reservation | None = None  # carried over a sample rate change
        volume = sync.Volume()
        steering = self.steering
        fresh = True           # in step with others: has to find its place first
        last: Segment | None = None  # the song before, whose end says when the next is due

        def close(reopening=False):
            nonlocal out, written, hw_paused, padded, held
            if out:
                held = out.close(keep_reservation=reopening)
            out, written, hw_paused, padded = None, 0, False, False
            marks.clear()

        def track_position():
            """Work out what is coming out of the device right now."""
            nonlocal last_report
            if not out or not marks:
                return
            heard = written - out.pcm.delay()
            while len(marks) > 1 and heard >= marks[1][0]:
                marks.popleft()
            at, seg, first = marks[0]
            with self.cv:
                if gen != self.gen:
                    return
                if heard >= at:
                    self.audible = seg
                    self.position = (first + heard - at) / seg.info["rate"]
                    if self.pipeline and self.pipeline[0] is not seg and seg in self.pipeline:
                        del self.pipeline[:self.pipeline.index(seg)]
            if heard < at:
                return
            if not seg.announced:
                seg.announced = True
                self.emit(event="track", token=seg.token, position=self.position, due=seg.due if self.sync else None,
                          source=seg.info, output=out.describe(seg.info))
                last_report = time.monotonic()
            elif time.monotonic() - last_report > 0.5:
                last_report = time.monotonic()
                self.emit(event="position", token=seg.token, position=self.position,
                          xruns=self.xruns)

        def push(buf, n) -> int:
            """Non-blocking write that also starts the device once it is full."""
            nonlocal written
            asked = n
            if time.monotonic() - self.effects_at < TURNING_SECONDS and not (out.effects.idle and volume.idle(self.gain)):
                keep = max(int(out.pcm.rate * CLOSE_SECONDS), 3 * out.pcm.period_frames)
                n = min(n, max(0, keep - out.pcm.filled()))
                if not n:
                    out.pcm.start()
                    time.sleep(0.005)
                    return 0
            try:
                w = out.pcm.write(buf, n)
            except alsa.AlsaError as e:
                if e.errno not in (errno.EPIPE, errno.ESTRPIPE):
                    raise
                self.xruns += 1
                self.emit(event="xrun", count=self.xruns)
                out.pcm.recover(e.errno)
                return 0
            written += w
            if w < asked:
                out.pcm.start()
                if w == 0:
                    out.pcm.wait(50)
            return w

        def silence(n):
            n += n % 2  # DoP markers alternate, so keep to whole pairs
            tail = None
            if not out.effects.idle:  # what they still hold back, and whatever rings on
                tail = pack(out.effects.run(np.zeros((n, out.channels), np.int32), self.effects), out.container)
            done, width = 0, alsa.FORMATS[out.container][2] * out.channels
            while done < n and gen == self.gen and not self.paused:
                done += push(tail[done * width:] if tail else out.silence(n - done, written), n - done)
                track_position()

        def drained() -> bool:
            """Let the tail play out. Trailing silence keeps the hardware from
            replaying stale buffer contents after the last sample."""
            nonlocal padded, end
            if not padded:
                end = written
                padded = True
                silence(out.pcm.period_frames * 2)
            out.pcm.start()
            track_position()
            if written - out.pcm.delay() >= end or out.pcm.state == alsa.STATE_XRUN:
                return True
            time.sleep(0.005)
            return False

        def in_step(seg, x, frame) -> int | None:
            """Make sure that `frame` will be heard when it is due. Returns how many frames the
            next slice should lose, or None after doing something else about it first."""
            nonlocal fresh, last, taken
            if seg is not last:
                if seg.due is None and last:
                    apart = 0.0 if song_key(last.info) == song_key(seg.info) else sync.GAP
                    seg.due = last.due + last.info["duration"] + apart
                    fresh = fresh or apart > 0
                last = seg
            now = self.clock()
            if now is None or seg.due is None:
                with self.cv:
                    if gen == self.gen:
                        self.cv.wait(0.02)
                return None
            if out.pcm.state != alsa.STATE_RUNNING:  # its delay is only known once it runs
                silence(max(out.pcm.rate * 3 // 20, 2 * out.pcm.period_frames))
                out.pcm.start()
                fresh = True
                return None
            late = self.clock() + out.pcm.delay() / rate + trim - (seg.due + frame / rate)
            if fresh:
                n = round(late * rate)
                if n < -8:
                    silence(min(-n, rate // 10))
                    return None
                if n > (8 if frame else rate // 1000):  # a hair late: rather that than lose its first note
                    taken += min(n, len(x) - taken)
                    return None
                steering.reset()
                return 0
            k = steering.step(late, rate)
            if k is None:
                fresh = True
            return k

        end = 0
        while True:
            with self.cv:
                if self.quit:
                    break
                changed = gen != self.gen
                gen = self.gen
                must_close, self.close_requested = self.close_requested, False
                active, paused, device = self.active, self.paused, self.device
                chunk = self.chunks[0] if self.chunks else None
                more = bool(self.pending or self.decoding)
            try:
                if must_close:
                    close()
                if changed:
                    data, taken, padded = None, 0, False
                    written = 0
                    marks.clear()
                    if out:
                        out.pcm.reset()
                        out.fresh_effects()
                        hw_paused = False
                    fresh, last, volume.now = True, None, None

                if not active:
                    idle_since = idle_since or time.monotonic()
                    if out and time.monotonic() - idle_since > IDLE_RELEASE_SECONDS:
                        close()
                    with self.cv:
                        if gen == self.gen and not self.active:
                            self.cv.wait(0.5)
                    continue
                idle_since = None

                if paused:
                    if paused_at is None:
                        paused_at = time.monotonic()
                        track_position()
                        if out:
                            hw_paused = out.pcm.state == alsa.STATE_RUNNING and out.pcm.pause(True)
                        self.emit(event="paused", position=self.position)
                    if out and (not hw_paused
                                or time.monotonic() - paused_at > PAUSE_RELEASE_SECONDS):
                        # Give the device back; resume by reloading at this point.
                        close()
                        with self.cv:
                            if gen == self.gen:
                                self._reload_here()
                                self.pipeline[0].announced = True
                    with self.cv:
                        if self.paused and gen == self.gen:
                            self.cv.wait(0.5)
                    continue
                if paused_at is not None:
                    paused_at = None
                    if hw_paused and out:
                        out.pcm.pause(False)
                    hw_paused = False
                    self.emit(event="resumed")

                if chunk is None:
                    if more:
                        track_position()
                        with self.cv:
                            if not self.chunks and gen == self.gen:
                                self.cv.wait(0.02)
                    elif not out or not marks or drained():
                        with self.cv:
                            if gen != self.gen or self.pending or self.chunks:
                                continue
                            self.active = False
                        self.emit(event="ended")
                    continue

                seg, x, first = chunk
                key = stream_key(seg.info)
                if out and out.key != key:
                    # The hardware clock has to change: finish this stream first.
                    if marks and not drained():
                        continue
                    close(reopening=True)
                if not out:
                    if not device:
                        raise Unsupported("Choose an audio output first.")
                    carried, held = held, None
                    out = Output(device, seg, carried)
                    data, taken, fresh = None, 0, True
                    if self.preroll_ms and not self.sync:
                        silence(out.pcm.rate * self.preroll_ms // 1000)
                    if gen != self.gen:
                        continue
                if data is None:
                    lose, moved = 0, False
                    if self.sync and not out.dop:
                        rate, trim, was = out.pcm.rate, float((device or {}).get("trim_ms") or 0) / 1000, fresh
                        lose = in_step(seg, x, first + taken) if taken < len(x) else None
                        if lose is None:
                            if taken >= len(x):
                                taken = 0
                                with self.cv:
                                    if gen == self.gen and self.chunks and self.chunks[0] is chunk:
                                        self.chunks.popleft()
                                        self.buffered -= len(x) / seg.info["rate"]
                                        self.cv.notify_all()
                            continue
                        moved, fresh = was, False
                    with self.cv:
                        if gen != self.gen or seg.cancelled:
                            continue
                        if not seg.committed or moved:
                            seg.committed = True
                            marks.append((written, seg, first + taken))
                    now, quiet = None if out.dop else self.effects, not out.dop and not volume.idle(self.gain)
                    size = SLICE_FRAMES if now or not out.effects.idle or quiet else len(x)
                    if self.sync:
                        size = sync.SLICE
                    if lose and sync.can_stretch(x, taken, size):
                        x, used = sync.stretch(x, taken, size, lose), size
                        steering.did(lose / out.pcm.rate)
                        marks.append((written + len(x), seg, first + taken + used))
                    else:
                        x = x[taken:taken + size]
                        used = len(x)
                    y = fit_channels(x, out.channels)
                    if now or not out.effects.idle:
                        y = out.effects.run(y, now)
                    else:
                        out.effects.pass_by(y)
                    if quiet:
                        y = volume.run(y, self.gain, min(alsa.FORMATS[out.container][1], out.pcm.sbits or 32))
                    data = memoryview(pack(y, out.container))
                    frames, offset = len(x), 0
                    taken += used
                    width = len(data) // frames
                    padded = False
                offset += push(data[offset * width:], frames - offset)
                if offset >= frames:
                    data = None
                    if taken < len(chunk[1]):
                        track_position()
                        continue
                    taken = 0
                    with self.cv:
                        if gen == self.gen and self.chunks and self.chunks[0] is chunk:
                            self.chunks.popleft()
                            self.buffered -= len(chunk[1]) / seg.info["rate"]
                            self.cv.notify_all()
                track_position()
            except (Unsupported, OSError) as e:
                kind = "unsupported" if isinstance(e, Unsupported) else "device"
                message = str(e) if kind == "unsupported" else (e.strerror or str(e))
                close()
                data, taken = None, 0
                with self.cv:
                    stale = gen != self.gen
                    token = chunk[0].token if chunk else (
                        self.audible.token if self.audible else None)
                    if not stale:
                        self._load([])
                if not stale:
                    self.emit(event="error", kind=kind, token=token, message=message)
        close()


def main(make=Engine):
    # Commands and events use private descriptors so stray prints from
    # libraries cannot corrupt the protocol.
    out_fd = os.dup(1)
    os.dup2(2, 1)
    stream = os.fdopen(out_fd, "w", buffering=1)
    lock = threading.Lock()

    def emit(**event):
        with lock:
            try:
                stream.write(json.dumps(event) + "\n")
            except (BrokenPipeError, ValueError):
                pass

    try:
        os.sched_setscheduler(0, os.SCHED_RR, os.sched_param(10))
    except OSError:
        try:
            os.nice(-11)
        except OSError:
            pass  # unprivileged; the deep buffers cover us

    engine = make(emit)
    threads = [threading.Thread(target=engine.decode_loop, daemon=True),
               threading.Thread(target=engine.output_loop, daemon=True)]
    for t in threads:
        t.start()
    emit(event="ready")
    for line in sys.stdin:
        try:
            msg = json.loads(line)
            name = msg.pop("cmd")
            if re.fullmatch(r"[a-z]+", name):
                getattr(engine, f"cmd_{name}")(**msg)
        except Exception as e:  # a bad command must not stop the music
            emit(event="error", kind="protocol", token=None, message=repr(e))
        if engine.quit:
            break
    engine.cmd_quit()
    for t in threads:
        t.join(timeout=2)


if __name__ == "__main__":
    main()
