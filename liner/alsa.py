"""Minimal ctypes binding to libasound: PCM playback, capability probing, device
listing and the hardware mixer.

We talk to ALSA directly, rather than through a general-purpose player, so the
signal path is short enough to reason about: the exact integers decoded from
the file are handed to the driver, and rate conversion is explicitly disabled.
"""

from __future__ import annotations

import ctypes as C
import ctypes.util
import errno
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

_lib = C.CDLL(ctypes.util.find_library("asound") or "libasound.so.2", use_errno=True)

_pcm = C.c_void_p
_ulong = C.c_ulong
_long = C.c_long

PLAYBACK = 0
NONBLOCK = 1
ACCESS_RW_INTERLEAVED = 3
STATE_RUNNING = 3
STATE_XRUN = 4
STATE_PAUSED = 6

# name -> (ALSA enum value, valid bits, bytes per sample)
FORMATS = {
    "S16_LE": (2, 16, 2),
    "S24_LE": (6, 24, 4),
    "S32_LE": (10, 32, 4),
    "S24_3LE": (32, 24, 3),
}
RATES = (44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000, 705600, 768000)


class AlsaError(OSError):
    pass


def _fn(name, restype, *argtypes):
    f = getattr(_lib, name)
    f.restype = restype
    f.argtypes = argtypes
    return f


_strerror = _fn("snd_strerror", C.c_char_p, C.c_int)
_open = _fn("snd_pcm_open", C.c_int, C.POINTER(_pcm), C.c_char_p, C.c_int, C.c_int)
_close = _fn("snd_pcm_close", C.c_int, _pcm)
_nonblock = _fn("snd_pcm_nonblock", C.c_int, _pcm, C.c_int)
_hw_malloc = _fn("snd_pcm_hw_params_malloc", C.c_int, C.POINTER(C.c_void_p))
_hw_free = _fn("snd_pcm_hw_params_free", None, C.c_void_p)
_hw_any = _fn("snd_pcm_hw_params_any", C.c_int, _pcm, C.c_void_p)
_hw_resample = _fn("snd_pcm_hw_params_set_rate_resample", C.c_int, _pcm, C.c_void_p, C.c_uint)
_hw_access = _fn("snd_pcm_hw_params_set_access", C.c_int, _pcm, C.c_void_p, C.c_int)
_hw_format = _fn("snd_pcm_hw_params_set_format", C.c_int, _pcm, C.c_void_p, C.c_int)
_hw_channels = _fn("snd_pcm_hw_params_set_channels", C.c_int, _pcm, C.c_void_p, C.c_uint)
_hw_rate = _fn("snd_pcm_hw_params_set_rate", C.c_int, _pcm, C.c_void_p, C.c_uint, C.c_int)
_hw_test_format = _fn("snd_pcm_hw_params_test_format", C.c_int, _pcm, C.c_void_p, C.c_int)
_hw_test_channels = _fn("snd_pcm_hw_params_test_channels", C.c_int, _pcm, C.c_void_p, C.c_uint)
_hw_test_rate = _fn("snd_pcm_hw_params_test_rate", C.c_int, _pcm, C.c_void_p, C.c_uint, C.c_int)
_hw_buffer_near = _fn(
    "snd_pcm_hw_params_set_buffer_size_near", C.c_int, _pcm, C.c_void_p, C.POINTER(_ulong))
_hw_period_near = _fn(
    "snd_pcm_hw_params_set_period_size_near",
    C.c_int, _pcm, C.c_void_p, C.POINTER(_ulong), C.POINTER(C.c_int))
_hw_apply = _fn("snd_pcm_hw_params", C.c_int, _pcm, C.c_void_p)
_hw_sbits = _fn("snd_pcm_hw_params_get_sbits", C.c_int, C.c_void_p)
_hw_can_pause = _fn("snd_pcm_hw_params_can_pause", C.c_int, C.c_void_p)
_sw_malloc = _fn("snd_pcm_sw_params_malloc", C.c_int, C.POINTER(C.c_void_p))
_sw_free = _fn("snd_pcm_sw_params_free", None, C.c_void_p)
_sw_current = _fn("snd_pcm_sw_params_current", C.c_int, _pcm, C.c_void_p)
_sw_start = _fn("snd_pcm_sw_params_set_start_threshold", C.c_int, _pcm, C.c_void_p, _ulong)
_sw_apply = _fn("snd_pcm_sw_params", C.c_int, _pcm, C.c_void_p)
_prepare = _fn("snd_pcm_prepare", C.c_int, _pcm)
_start = _fn("snd_pcm_start", C.c_int, _pcm)
_drop = _fn("snd_pcm_drop", C.c_int, _pcm)
_pause = _fn("snd_pcm_pause", C.c_int, _pcm, C.c_int)
_state = _fn("snd_pcm_state", C.c_int, _pcm)
_delay = _fn("snd_pcm_delay", C.c_int, _pcm, C.POINTER(_long))
_avail = _fn("snd_pcm_avail_update", _long, _pcm)
_wait = _fn("snd_pcm_wait", C.c_int, _pcm, C.c_int)
_writei = _fn("snd_pcm_writei", _long, _pcm, C.c_void_p, _ulong)
_recover = _fn("snd_pcm_recover", C.c_int, _pcm, C.c_int, C.c_int)

# libasound prints diagnostics to stderr by default; errors are raised instead.
_HANDLER = C.CFUNCTYPE(None, C.c_char_p, C.c_int, C.c_char_p, C.c_int, C.c_char_p)
_quiet = _HANDLER(lambda *a: None)
_lib.snd_lib_error_set_handler(_quiet)


def _check(rc: int, what: str) -> int:
    if rc < 0:
        raise AlsaError(-rc, f"{what}: {_strerror(rc).decode()}")
    return rc


@dataclass
class Caps:
    """What a device accepts natively, with no conversion."""

    rates: list[int] = field(default_factory=list)
    formats: list[str] = field(default_factory=list)
    channels: list[int] = field(default_factory=list)

    @property
    def max_bits(self) -> int:
        return max((FORMATS[f][1] for f in self.formats), default=0)

    def container(self) -> str | None:
        """Widest sample container.

        Always using the widest one means 16- and 24-bit tracks share a stream
        format, so moving between them does not reopen the device. Widening
        only appends zero bits, so no sample value changes.
        """
        for name in ("S32_LE", "S24_LE", "S24_3LE", "S16_LE"):
            if name in self.formats:
                return name
        return None


class Pcm:
    def __init__(self, device: str):
        self.device = device
        self._h = _pcm()
        # Open non-blocking so a busy device reports EBUSY instead of hanging.
        _check(_open(C.byref(self._h), device.encode(), PLAYBACK, NONBLOCK), f"open {device}")
        self.rate = self.channels = 0
        self.format = ""
        self.sbits = 0
        self.buffer_frames = self.period_frames = 0
        self.can_pause = False

    def close(self) -> None:
        if self._h:
            _drop(self._h)
            _close(self._h)
            self._h = _pcm()

    def _params(self) -> C.c_void_p:
        p = C.c_void_p()
        _check(_hw_malloc(C.byref(p)), "hw_params_malloc")
        try:
            _check(_hw_any(self._h, p), "hw_params_any")
        except AlsaError:
            _hw_free(p)
            raise
        return p

    def caps(self) -> Caps:
        p = self._params()
        try:
            _hw_resample(self._h, p, 0)
            return Caps(
                rates=[r for r in RATES if _hw_test_rate(self._h, p, r, 0) == 0],
                formats=[n for n, f in FORMATS.items() if _hw_test_format(self._h, p, f[0]) == 0],
                channels=[c for c in range(1, 9) if _hw_test_channels(self._h, p, c) == 0],
            )
        finally:
            _hw_free(p)

    def configure(self, rate: int, channels: int, fmt: str, resample: bool = False,
                  buffer_ms: int = 500) -> None:
        """Set the exact stream format. Fails rather than approximating it."""
        p = self._params()
        try:
            _check(_hw_resample(self._h, p, int(resample)), "set resample")
            _check(_hw_access(self._h, p, ACCESS_RW_INTERLEAVED), "set access")
            _check(_hw_format(self._h, p, FORMATS[fmt][0]), f"set format {fmt}")
            _check(_hw_channels(self._h, p, channels), f"set {channels} channels")
            _check(_hw_rate(self._h, p, rate, 0), f"set rate {rate}")
            buf = _ulong(rate * buffer_ms // 1000)
            _check(_hw_buffer_near(self._h, p, C.byref(buf)), "set buffer")
            per = _ulong(max(256, buf.value // 8))
            _check(_hw_period_near(self._h, p, C.byref(per), None), "set period")
            _check(_hw_apply(self._h, p), "apply hw params")
            self.sbits = max(0, _hw_sbits(p))
            self.can_pause = _hw_can_pause(p) == 1
        finally:
            _hw_free(p)
        self.rate, self.channels, self.format = rate, channels, fmt
        self.buffer_frames, self.period_frames = buf.value, per.value

        s = C.c_void_p()
        _check(_sw_malloc(C.byref(s)), "sw_params_malloc")
        try:
            _check(_sw_current(self._h, s), "sw_params_current")
            # Playback is started explicitly once the buffer is primed.
            _check(_sw_start(self._h, s, _ulong(0x7FFFFFFF)), "set start threshold")
            _check(_sw_apply(self._h, s), "apply sw params")
        finally:
            _sw_free(s)
        _check(_prepare(self._h), "prepare")

    @property
    def state(self) -> int:
        return _state(self._h)

    def start(self) -> None:
        if self.state not in (STATE_RUNNING, STATE_PAUSED):
            _check(_start(self._h), "start")

    def write(self, data: memoryview | bytes, frames: int) -> int:
        """Write up to `frames`; returns the count accepted (0 if full).

        Raises AlsaError(EPIPE) after an underrun.
        """
        buf = (C.c_char * len(data)).from_buffer_copy(data)
        n = _writei(self._h, buf, frames)
        if n == -errno.EAGAIN:
            return 0
        return _check(n, "write")

    def wait(self, ms: int) -> None:
        _wait(self._h, ms)

    def recover(self, err: int) -> None:
        _check(_recover(self._h, -abs(err), 1), "recover")

    def delay(self) -> int:
        """Frames written but not yet heard."""
        d = _long()
        return max(0, d.value) if _delay(self._h, C.byref(d)) == 0 else 0

    def filled(self) -> int:
        """Frames waiting in the buffer. Unlike delay(), this leaves out what is already on its
        way beyond it, which on Bluetooth is a good part of a second."""
        free = _avail(self._h)
        return max(0, self.buffer_frames - free) if free >= 0 else 0

    def pause(self, on: bool) -> bool:
        return self.can_pause and _pause(self._h, int(on)) == 0

    def reset(self) -> None:
        _drop(self._h)
        _check(_prepare(self._h), "prepare")


# --------------------------------------------------------------------------
# Device listing


def _card_names() -> dict[int, tuple[str, str]]:
    out = {}
    try:
        text = Path("/proc/asound/cards").read_text()
    except OSError:
        return out
    for m in re.finditer(r"^\s*(\d+)\s+\[(\S+)\s*\]:\s*(.*?) - (.*)$", text, re.M):
        out[int(m[1])] = (m[2], m[4].strip())
    return out


def _hdmi_monitors(card: int) -> dict[int, str]:
    """Map HDMI/DP PCM device number -> connected monitor name."""
    out = {}
    try:
        r = subprocess.run(["aplay", "-l"], capture_output=True, text=True, timeout=5,
                           env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.TimeoutExpired):
        return out
    for m in re.finditer(r"^card (\d+): .*?, device (\d+): (.*?) \[(.*?)\]", r.stdout, re.M):
        if int(m[1]) == card and m[3].startswith("HDMI") and not m[4].startswith("HDMI"):
            out[int(m[2])] = m[4]
    return out


def list_devices(probe: bool = True, skip_probe: str | None = None) -> list[dict]:
    """Every playback device on this host: direct hardware first, then the
    desktop sound server's outputs (which include Bluetooth and network sinks)."""
    devices = []
    cards = _card_names()
    try:
        pcms = Path("/proc/asound/pcm").read_text()
    except OSError:
        pcms = ""
    for line in pcms.splitlines():
        m = re.match(r"(\d+)-(\d+): (.*?) : (.*?) : (.*)", line)
        if not m or "playback" not in m[5]:
            continue
        card, dev, name = int(m[1]), int(m[2]), m[4].strip()
        card_id, card_name = cards.get(card, (str(card), f"Card {card}"))
        entry = {
            "id": f"hw:CARD={card_id},DEV={dev}",
            "kind": "hardware",
            "name": name,
            "card": card_name,
            "card_index": card,
            "connected": True,
            "busy": False,
            "caps": None,
        }
        if name.startswith("HDMI"):
            monitor = _hdmi_monitors(card).get(dev)
            entry["connected"] = monitor is not None
            if monitor:
                entry["name"] = f"{monitor} ({name})"
        if probe and entry["id"] != skip_probe:
            try:
                pcm = Pcm(entry["id"])
                try:
                    c = pcm.caps()
                finally:
                    pcm.close()
                entry["caps"] = {"rates": c.rates, "bits": c.max_bits, "channels": c.channels}
            except AlsaError as e:
                entry["busy"] = e.errno == errno.EBUSY
        devices.append(entry)
    devices += _shared_devices()
    return devices


def _shared_devices() -> list[dict]:
    base = {"kind": "shared", "card": "Desktop sound server", "card_index": None,
            "connected": True, "busy": False, "caps": None}
    try:
        r = subprocess.run(["pactl", "list", "sinks"], capture_output=True, text=True, timeout=5,
                           env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        return []
    if r.returncode != 0:
        return []
    out = [{**base, "id": "pipewire", "name": "System default output"}]
    names = re.findall(r"^\s*Name: (\S+)\s*\n\s*Description: (.+)$", r.stdout, re.M)
    out += [{**base, "id": f"pipewire:NODE={n}", "name": d.strip()} for n, d in names]
    return out


# --------------------------------------------------------------------------
# Hardware mixer (the DAC's own volume control, never a software gain)


class Mixer:
    _ORDER = ("Master", "PCM", "Digital", "Speaker", "Headphone", "Line Out")

    def __init__(self, card: int):
        L = _lib
        for n in ("snd_mixer_first_elem", "snd_mixer_elem_next"):
            getattr(L, n).restype = C.c_void_p
            getattr(L, n).argtypes = [C.c_void_p]
        L.snd_mixer_selem_get_name.restype = C.c_char_p
        L.snd_mixer_selem_get_name.argtypes = [C.c_void_p]
        L.snd_mixer_selem_has_playback_volume.argtypes = [C.c_void_p]
        L.snd_mixer_selem_has_playback_switch.argtypes = [C.c_void_p]
        L.snd_mixer_selem_get_playback_volume_range.argtypes = [
            C.c_void_p, C.POINTER(_long), C.POINTER(_long)]
        L.snd_mixer_selem_get_playback_volume.argtypes = [C.c_void_p, C.c_int, C.POINTER(_long)]
        L.snd_mixer_selem_set_playback_volume_all.argtypes = [C.c_void_p, _long]
        L.snd_mixer_selem_set_playback_switch_all.argtypes = [C.c_void_p, C.c_int]
        L.snd_mixer_attach.argtypes = [C.c_void_p, C.c_char_p]
        L.snd_mixer_selem_register.argtypes = [C.c_void_p, C.c_void_p, C.c_void_p]
        for n in ("snd_mixer_load", "snd_mixer_close", "snd_mixer_handle_events"):
            getattr(L, n).argtypes = [C.c_void_p]
        self._m = C.c_void_p()
        _check(L.snd_mixer_open(C.byref(self._m), 0), "mixer open")
        try:
            _check(L.snd_mixer_attach(self._m, f"hw:{card}".encode()), "mixer attach")
            _check(L.snd_mixer_selem_register(self._m, None, None), "mixer register")
            _check(L.snd_mixer_load(self._m), "mixer load")
        except AlsaError:
            self.close()
            raise
        elems = {}
        e = L.snd_mixer_first_elem(self._m)
        while e:
            name = L.snd_mixer_selem_get_name(e).decode()
            if L.snd_mixer_selem_has_playback_volume(e) and "Mic" not in name:
                elems.setdefault(name, e)
            e = L.snd_mixer_elem_next(e)
        self.name = next((n for n in self._ORDER if n in elems), None) or next(iter(elems), None)
        self._e = elems.get(self.name)

    def close(self) -> None:
        if self._m:
            _lib.snd_mixer_close(self._m)
            self._m = C.c_void_p()

    def _range(self) -> tuple[int, int]:
        lo, hi = _long(), _long()
        _lib.snd_mixer_selem_get_playback_volume_range(self._e, C.byref(lo), C.byref(hi))
        return lo.value, hi.value

    def get(self) -> int | None:
        if not self._e:
            return None
        _lib.snd_mixer_handle_events(self._m)
        lo, hi = self._range()
        v = _long()
        _lib.snd_mixer_selem_get_playback_volume(self._e, 0, C.byref(v))
        return round(100 * (v.value - lo) / (hi - lo)) if hi > lo else None

    def set(self, percent: int) -> None:
        if not self._e:
            return
        lo, hi = self._range()
        value = lo + round((hi - lo) * max(0, min(100, percent)) / 100)
        _lib.snd_mixer_selem_set_playback_volume_all(self._e, value)
        if _lib.snd_mixer_selem_has_playback_switch(self._e):
            _lib.snd_mixer_selem_set_playback_switch_all(self._e, 1)
