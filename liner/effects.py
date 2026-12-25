"""Optional effects between the decoder and the sound card, for listening rather than purity.

They are off until someone turns them on, and with them off not a single sample is touched: the
engine then does not even call this module. Each effect can be on or off by itself and they run
in the order the listener chose. The browser has its own copy of the same curves for playing on
phones, in web/js/effects.js; tests/test_effects.py keeps the two in step.

A limiter after the last effect catches peaks that the effects pushed over full scale.
"""

from __future__ import annotations

import copy
import ctypes as C
import platform
from pathlib import Path

import numpy as np

MOST_BANDS = 10
KINDS = ("bell", "lowshelf", "highshelf", "lowcut", "highcut", "notch")


def _n(name, low, high, usual, unit="", log=False, hint="", choices=None):
    return {"name": name, "min": low, "max": high, "default": usual, "unit": unit, "log": log, "hint": hint,
            "choices": choices}


def _band(kind, freq, gain=0.0, q=1.0, on=True):
    return {"kind": kind, "freq": freq, "gain": gain, "q": q, "on": on}


_FLAT = [_band("lowshelf", 80), _band("bell", 250), _band("bell", 1000), _band("bell", 4000), _band("highshelf", 10000)]


def _curve(*gains, output=0.0):
    """The five usual bands with these gains."""
    return {"bands": [{**b, "gain": float(g)} for b, g in zip(_FLAT, gains)], "output": output}


EFFECTS = {
    "expander": {
        "name": "Dynamics expander",
        "about": "For music mastered too loud: lets hits stand out again and moves loud and quiet further apart.",
        "params": {
            "ratio": _n("Contrast", 1, 3, 1.4, ":1", True, "How much further apart loud and quiet passages move."),
            "punch": _n("Punch", 0, 12, 4, "dB", hint="How far drum hits and other sudden sounds are lifted."),
            "range": _n("Range", 0, 18, 6, "dB", hint="Contrast never raises or lowers the sound by more than this."),
            "speed": _n("Speed", 20, 1000, 150, "ms", True, "How quickly Contrast follows the music. Slower sounds calmer."),
            "memory": _n("Memory", 1, 30, 8, "s", True, "How much of the song counts as its usual loudness."),
            "mix": _n("Mix", 0, 100, 100, "%", hint="Blends in some of the untouched sound."),
            "output": _n("Level", -18, 6, -6, "dB", hint="Turned down by default. The hits need that room, or they are cut off again."),
        },
        "presets": {
            "Gentle": dict(ratio=1.2, punch=2, range=4, speed=200, memory=8, mix=100, output=-3),
            "Loud modern master": dict(ratio=1.4, punch=4, range=6, speed=150, memory=8, mix=100, output=-6),
            "Crushed": dict(ratio=1.8, punch=7, range=9, speed=120, memory=8, mix=100, output=-10),
            "Just the drums": dict(ratio=1, punch=6, range=0, speed=150, memory=8, mix=100, output=-5),
            "Quiet verse, loud chorus": dict(ratio=1.7, punch=1, range=8, speed=700, memory=20, mix=100, output=-6),
        },
    },
    "compressor": {
        "name": "Compressor and limiter",
        "about": "Evens out loud and quiet: loud parts are held back, then Boost lifts everything.",
        "params": {
            "threshold": _n("Threshold", -60, 0, -24, "dB", hint="Anything louder than this is held back."),
            "ratio": _n("Ratio", 1, 20, 3, ":1", True, "How firmly it is held back."),
            "boost": _n("Boost", 0, 30, 6, "dB", hint="Makes everything louder afterwards, quiet parts most noticeably."),
            "attack": _n("Attack", 0.1, 200, 10, "ms", True, "How fast it reacts. Slower lets drum hits through."),
            "release": _n("Release", 10, 2000, 250, "ms", True, "How fast it lets go again."),
            "knee": _n("Knee", 0, 24, 6, "dB", hint="How gradually it sets in."),
            "mix": _n("Mix", 0, 100, 100, "%", hint="Blends in some of the untouched sound."),
            "ceiling": _n("Limit", -12, 0, -1, "dB", hint="No peak gets louder than this."),
        },
        "presets": {
            "Gentle": dict(threshold=-24, ratio=2, boost=4, attack=20, release=300, knee=12, mix=100, ceiling=-1),
            "Car stereo": dict(threshold=-34, ratio=4, boost=16, attack=8, release=350, knee=10, mix=100, ceiling=-1),
            "Party": dict(threshold=-22, ratio=5, boost=11, attack=25, release=120, knee=6, mix=100, ceiling=-0.5),
            "Background music": dict(threshold=-42, ratio=3.5, boost=14, attack=30, release=900, knee=18, mix=100, ceiling=-6),
            "Late night": dict(threshold=-40, ratio=6, boost=16, attack=3, release=500, knee=12, mix=100, ceiling=-9),
            "Radio": dict(threshold=-28, ratio=8, boost=18, attack=2, release=90, knee=3, mix=100, ceiling=-0.3),
            "Only catch peaks": dict(threshold=0, ratio=1, boost=0, attack=1, release=100, knee=0, mix=100, ceiling=-3),
        },
    },
    "console": {
        "name": "Console EQ",
        "about": "Bass, mid and treble in the manner of a 1970s British mixing desk.",
        "params": {
            "bass": _n("Bass", -16, 16, 0, "dB"),
            "mid": _n("Mid", -18, 18, 0, "dB"),
            "treble": _n("Treble", -16, 16, 0, "dB", hint="Everything from about 12 kHz, reaching well below."),
            "output": _n("Level", -12, 12, 0, "dB"),
            "bassfreq": _n("Bass at", 35, 220, 110, "Hz", choices=[35, 60, 110, 220]),
            "midfreq": _n("Mid at", 360, 7200, 1600, "Hz", choices=[360, 700, 1600, 3200, 4800, 7200]),
            "lowcut": _n("Low cut", 0, 300, 0, "Hz", choices=[0, 50, 80, 160, 300]),
        },
        "presets": {
            "Flat": dict(bass=0, mid=0, treble=0, output=0, bassfreq=110, midfreq=1600, lowcut=0),
            "Warm": dict(bass=4, mid=-1.5, treble=-2, output=-1, bassfreq=110, midfreq=3200, lowcut=0),
            "Smile": dict(bass=5, mid=-3, treble=4, output=-2, bassfreq=60, midfreq=700, lowcut=0),
            "Voices forward": dict(bass=-1, mid=4, treble=2, output=-2, bassfreq=110, midfreq=3200, lowcut=50),
            "Weight and air": dict(bass=5, mid=0, treble=5, output=-3, bassfreq=60, midfreq=1600, lowcut=0),
            "Old radio": dict(bass=-12, mid=9, treble=-14, output=-4, bassfreq=220, midfreq=1600, lowcut=300),
        },
    },
    "parametric": {
        "name": "Parametric EQ",
        "about": f"Up to {MOST_BANDS} bands. Drag the points on the curve.",
        "params": {"output": _n("Level", -24, 12, 0, "dB")},
        "bands": {"most": MOST_BANDS, "kinds": list(KINDS), "freq": [20, 20000], "gain": [-24, 24], "q": [0.1, 18]},
        "presets": {
            "Flat": _curve(0, 0, 0, 0, 0),
            "Loudness": _curve(7, 0, -2, 0, 5, output=-3),
            "Bass boost": _curve(7, 2, 0, 0, 0, output=-3),
            "Treble boost": _curve(0, 0, 0, 2, 6, output=-2),
            "V shape": _curve(6, -1, -4, 1, 5, output=-3),
            "Warm": _curve(3, 2, 0, -2, -3, output=-1),
            "Clear voices": _curve(-3, -2, 1, 4, 1, output=-2),
            "Small speakers": {"bands": [_band("lowcut", 70, 0, 0.7), _band("bell", 130, 5, 0.9), _band("bell", 400, -2, 1),
                                         _band("bell", 3000, 2, 0.8), _band("highshelf", 9000, 3)], "output": -3},
            "Tame harshness": {"bands": [_band("bell", 3200, -3, 1.2), _band("bell", 6500, -3, 2), _band("highshelf", 11000, -1.5)],
                               "output": 0},
        },
    },
    "tube": {
        "name": "Tube warmth",
        "groups": {"Hi-fi, single-ended": ["300B single-ended", "2A3 single-ended", "300B, working hard"],
                   "Hi-fi, push-pull": ["KT88 push-pull", "EL34 push-pull", "EL84 push-pull"],
                   "Hi-fi, preamps": ["12AX7 phono stage", "12AU7 line stage", "6SN7 line stage", "6922 line stage"],
                   "Guitar amps, for effect": ["12AX7, overdriven", "6L6, American clean", "EL34, British crunch", "EL84, chiming", "Fully overdriven"]},
        "about": "The overtones of a tube amplifier: mostly even ones from single-ended designs, odd ones from push-pull. "
                 "The presets are after the character of well-known tubes, not measurements of them.",
        "params": {
            "drive": _n("Drive", -36, 36, -16, "dB", hint="How hard the tube is pushed. Hi-fi amplifiers sit well below 0."),
            "warmth": _n("Warmth", 0, 100, 55, "%", hint="Even overtones, as from a single tube. At 0 only odd ones, as from a push-pull pair."),
            "edge": _n("Edge", 0, 100, 0, "%", hint="From soft rounding to sudden clipping."),
            "body": _n("Body", -6, 6, 0.5, "dB", hint="Lows below about 150 Hz."),
            "top": _n("Top end", 3000, 20000, 20000, "Hz", True, "Rolls off the highs, as an output transformer does. All the way up it is off."),
            "mix": _n("Mix", 0, 100, 100, "%", hint="Blends in some of the clean sound."),
            "output": _n("Level", -12, 12, 0, "dB"),
        },
        "presets": {
            "300B single-ended": dict(drive=-16, warmth=55, edge=0, body=0.5, top=20000, mix=100, output=0),
            "2A3 single-ended": dict(drive=-19.5, warmth=55, edge=0, body=0.3, top=20000, mix=100, output=0),
            "300B, working hard": dict(drive=-8, warmth=55, edge=0, body=1, top=18000, mix=100, output=0),
            "KT88 push-pull": dict(drive=-8, warmth=0.5, edge=0, body=0, top=20000, mix=100, output=0),
            "EL34 push-pull": dict(drive=-4, warmth=1, edge=0, body=0.3, top=20000, mix=100, output=0),
            "EL84 push-pull": dict(drive=-2, warmth=2, edge=0, body=0, top=20000, mix=100, output=0),
            "12AX7 phono stage": dict(drive=-25.5, warmth=55, edge=0, body=0.3, top=20000, mix=100, output=0),
            "12AU7 line stage": dict(drive=-27.5, warmth=50, edge=0, body=0, top=20000, mix=100, output=0),
            "6SN7 line stage": dict(drive=-27, warmth=20, edge=0, body=0, top=20000, mix=100, output=0),
            "6922 line stage": dict(drive=-22, warmth=12, edge=0, body=0, top=20000, mix=100, output=0),
            "12AX7, overdriven": dict(drive=12, warmth=55, edge=25, body=0.5, top=18000, mix=100, output=0),
            "6L6, American clean": dict(drive=9, warmth=12, edge=50, body=1, top=17000, mix=100, output=0),
            "EL34, British crunch": dict(drive=11, warmth=15, edge=35, body=0.5, top=16000, mix=100, output=0),
            "EL84, chiming": dict(drive=14, warmth=30, edge=45, body=-1, top=17000, mix=100, output=0),
            "Fully overdriven": dict(drive=26, warmth=45, edge=40, body=1, top=9000, mix=100, output=-3),
        },
    },
}


# -- settings ----------------------------------------------------------------


def _number(value, low, high, usual):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return usual
    return min(high, max(low, value)) if value == value else usual


def clean_settings(kind: str, given) -> dict:
    """Settings of one effect, complete and within their limits whatever was given."""
    e, given = EFFECTS[kind], given if isinstance(given, dict) else {}
    out = {}
    for k, p in e["params"].items():
        v = _number(given.get(k), p["min"], p["max"], p["default"])
        out[k] = min(p["choices"], key=lambda c: abs(c - v)) if p["choices"] else v
    if limits := e.get("bands"):
        bands = given.get("bands")
        bands = bands if isinstance(bands, list) else _FLAT
        out["bands"] = [{"kind": b["kind"] if b.get("kind") in KINDS else "bell", "on": bool(b.get("on", True)),
                         "freq": _number(b.get("freq"), *limits["freq"], 1000.0), "gain": _number(b.get("gain"), *limits["gain"], 0.0),
                         "q": _number(b.get("q"), *limits["q"], 1.0)} for b in bands if isinstance(b, dict)][:MOST_BANDS]
    return out


def clean(given) -> dict:
    """The whole chain: every effect exactly once, in the order given."""
    given = given if isinstance(given, dict) else {}
    chain, seen = [], set()
    entries = given.get("chain")
    for e in entries if isinstance(entries, list) else ():
        if isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"] in EFFECTS and e["id"] not in seen:
            seen.add(e["id"])
            chain.append({"id": e["id"], "on": bool(e.get("on")), "set": clean_settings(e["id"], e.get("set"))})
    chain += [{"id": k, "on": False, "set": clean_settings(k, None)} for k in ("expander", "console", "parametric", "tube", "compressor")
              if k not in seen]
    return {"on": bool(given.get("on")), "chain": chain}


def active(config) -> bool:
    return bool(config and config["on"] and any(e["on"] for e in config["chain"]))


# -- filters -----------------------------------------------------------------


def biquad(kind: str, freq: float, gain: float, q: float, rate: int) -> list[float]:
    """b0 b1 b2 a1 a2, by the formulas of the Audio EQ Cookbook, which browsers use as well."""
    w = 2 * np.pi * min(freq, rate * 0.49) / rate
    cos, sin, a = np.cos(w), np.sin(w), 10 ** (gain / 40)
    al = sin / (2 * q)
    if kind in ("lowshelf", "highshelf"):
        s, r = (1 if kind == "lowshelf" else -1), 2 * np.sqrt(a) * sin / np.sqrt(2)
        b = [a * ((a + 1) - s * (a - 1) * cos + r), s * 2 * a * ((a - 1) - s * (a + 1) * cos), a * ((a + 1) - s * (a - 1) * cos - r)]
        d = [(a + 1) + s * (a - 1) * cos + r, -s * 2 * ((a - 1) + s * (a + 1) * cos), (a + 1) + s * (a - 1) * cos - r]
    elif kind == "lowcut":
        b, d = [(1 + cos) / 2, -(1 + cos), (1 + cos) / 2], [1 + al, -2 * cos, 1 - al]
    elif kind == "highcut":
        b, d = [(1 - cos) / 2, 1 - cos, (1 - cos) / 2], [1 + al, -2 * cos, 1 - al]
    elif kind == "notch":
        b, d = [1, -2 * cos, 1], [1 + al, -2 * cos, 1 - al]
    else:
        b, d = [1 + al * a, -2 * cos, 1 - al * a], [1 + al / a, -2 * cos, 1 - al / a]
    return [float(v / d[0]) for v in (*b, d[1], d[2])]


def filters_of(kind: str, s: dict) -> list[tuple]:
    """(kind, freq, gain, q) of every filter in an equalizer."""
    if kind == "console":
        cut = [("lowcut", s["lowcut"], 0, 0.5412), ("lowcut", s["lowcut"], 0, 1.3066)] if s["lowcut"] else []
        return cut + [("lowshelf", s["bassfreq"], s["bass"], 1), ("bell", s["midfreq"], s["mid"], 0.8), ("highshelf", 12000, s["treble"], 1)]
    return [(b["kind"], b["freq"], b["gain"], b["q"]) for b in s["bands"] if b["on"]]


def tube_curve(s: dict) -> list[float]:
    """drive, bias, edge, mix, level. The level keeps music of usual loudness as loud as it was."""
    g, bias, edge = 10 ** (s["drive"] / 20), s["warmth"] / 100 * 0.9, s["edge"] / 100

    def bend(u):
        soft, hard = u / np.sqrt(1 + u * u), u / (1 + u ** 8) ** 0.125
        return soft + (hard - soft) * edge
    ref = 0.25
    return [g, bias, edge, s["mix"] / 100, float(2 * ref / (bend(g * ref + bias) - bend(bias - g * ref)))]


# -- processing --------------------------------------------------------------


def _load():
    try:
        lib = C.CDLL(str(Path(__file__).with_name(f"_effects-{platform.machine()}.so")))
    except OSError:
        return None
    d, p = C.c_double, C.c_void_p
    for f, args in ((lib.fx_filters, [p, C.c_long, C.c_int, p, C.c_int, p]),
                    (lib.fx_compress, [p, C.c_long, C.c_int, p, p]),
                    (lib.fx_expand, [p, C.c_long, C.c_int, p, C.c_int, p]),
                    (lib.fx_limit, [p, C.c_long, C.c_int, d, d, C.c_int, p]),
                    (lib.fx_tube, [p, C.c_long, C.c_int, p, C.c_int, C.c_int, p, p])):
        f.argtypes, f.restype = args, None
    lib.fx_shape.argtypes, lib.fx_shape.restype = [d, p], d
    return lib


_lib = _load()
available = _lib is not None


def _oversampler(rate: int) -> tuple[int, int, np.ndarray]:
    os = 4 if rate <= 50000 else 2 if rate <= 100000 else 1
    taps = {4: 64, 2: 32, 1: 1}[os]
    t = np.arange(os * taps) - (os * taps - 1) / 2
    h = np.sinc(t / os) * np.kaiser(os * taps, 8)
    return os, taps, h / h.sum()


class _Stage:
    """One step of the work: a function, its fixed arguments and its memory."""

    def __init__(self, key, call, size):
        self.key, self.call, self.state = key, call, np.zeros(size)


class Chain:
    """The effects as they are set now, for one sample rate and number of channels."""

    def __init__(self, config: dict, rate: int, channels: int, before: Chain | None = None):
        self.rate, self.channels, self.stages = rate, channels, []
        for e in config["chain"]:
            if e["on"]:
                getattr(self, "_" + e["id"])(e["set"])
        self._limit("last", 0.0, 80)
        if before:  # a turned knob must not make the sound start afresh
            old = {s.key: s.state for s in before.stages}
            for s in self.stages:
                if s.key in old and old[s.key].size == s.state.size:
                    s.state = old[s.key].copy()

    def _add(self, key, f, size, *args):
        ch = self.channels
        keep = [a.ctypes.data if isinstance(a, np.ndarray) else a for a in args]
        stage = _Stage(key, None, max(1, size))
        stage.arrays = args  # referred to by address
        stage.call = lambda x: f(x.ctypes.data, len(x), ch, *keep, stage.state.ctypes.data)
        self.stages.append(stage)

    def _filters(self, key, filters):
        c = np.array([biquad(*f, self.rate) for f in filters], dtype=np.float64)
        if len(c):
            self._add(key, _lib.fx_filters, len(c) * self.channels * 2, c, len(c))

    def _gain(self, key, db):
        """A plain change of level, as a filter that filters nothing."""
        self._add(key, _lib.fx_filters, self.channels * 2, np.array([10 ** (db / 20), 0, 0, 0, 0], dtype=np.float64), 1)

    def _per_sample(self, ms):
        return 1 - np.exp(-1000 / (ms * self.rate))

    def _limit(self, key, ceiling, release):
        ahead = max(8, self.rate * 3 // 2000)
        self._add(key, _lib.fx_limit, 4 + ahead * (self.channels + 2), 10 ** (ceiling / 20) - 1e-6, self._per_sample(release), ahead)

    def _expander(self, s):
        ahead = max(1, round(self.rate * 0.006))
        p = np.array([*(self._per_sample(ms) for ms in (8, 80, s["speed"], s["memory"] * 1000)), s["ratio"] - 1, s["punch"], s["range"], s["mix"] / 100])
        self._add("expander", _lib.fx_expand, 5 + ahead * self.channels, p, ahead)
        self._gain("expander level", s["output"])

    def _compressor(self, s):
        p = np.array([s["threshold"], 1 - 1 / s["ratio"], s["knee"], self._per_sample(s["attack"]), self._per_sample(s["release"]),
                      10 ** (s["boost"] / 20), s["mix"] / 100])
        self._add("compressor", _lib.fx_compress, 2, p)
        self._limit("compressor limit", s["ceiling"], 80)

    def _console(self, s):
        self._filters("console", filters_of("console", s))
        self._gain("console level", s["output"])

    def _parametric(self, s):
        self._filters("parametric", filters_of("parametric", s))
        self._gain("parametric level", s["output"])

    def _tube(self, s):
        os, taps, h = _oversampler(self.rate)
        self._add("tube", _lib.fx_tube, self.channels * taps * (1 + os), np.array(tube_curve(s)), os, taps, h)
        after = [("lowcut", 8, 0, 0.7071), ("lowshelf", 150, s["body"], 1)]  # the first removes the offset that warmth causes
        if s["top"] < 19990:
            after.append(("highcut", s["top"], 0, 0.7071))
        self._filters("tube tone", after)
        self._gain("tube level", s["output"])

    def run(self, x: np.ndarray) -> np.ndarray:
        """Process frames of doubles, in place."""
        for s in self.stages:
            s.call(x)
        return x


class Processor:
    """Runs the chain and changes it without a click while the music plays."""

    def __init__(self, rate: int, channels: int, bits: int):
        self.rate, self.channels, self.bits = rate, channels, bits
        self.config, self.chain = None, None
        self.random = np.random.default_rng()
        self.lately = np.zeros((rate // 10, channels))  # what went in, to warm up a changed chain

    @property
    def idle(self) -> bool:
        """Whether samples pass untouched."""
        return self.chain is None

    def pass_by(self, x: np.ndarray):
        """Take note of sound that goes out untouched."""
        self.lately = np.concatenate([self.lately, x[-len(self.lately):] * 2.0 ** -31])[-len(self.lately):]

    def run(self, x: np.ndarray, config: dict | None) -> np.ndarray:
        """`x` and the result are frames of left-justified int32."""
        config = config if available and active(config) else None
        if config is None and self.chain is None:
            return x
        dry = np.ascontiguousarray(x, dtype=np.float64) * 2.0 ** -31
        coming = np.concatenate([self.lately, dry])[-len(self.lately):]
        if config == self.config:
            y = self.chain.run(dry)
        else:  # fade from the old settings to the new ones
            old = self.chain
            self.chain = Chain(config, self.rate, self.channels, old) if config else None
            self.config = copy.deepcopy(config)
            if self.chain:
                self.chain.run(self.lately.copy())
            a = old.run(dry.copy()) if old else dry
            b = self.chain.run(dry.copy()) if self.chain else dry
            fade = np.minimum(np.arange(1, len(x) + 1) / min(len(x), max(1, self.rate // 40)), 1.0)[:, None]
            y = a + (b - a) * fade
        self.lately = coming
        return self._round(y)

    def _round(self, y: np.ndarray) -> np.ndarray:
        """Back to whole numbers of the output's size. 16 bits are few, so there the rounding
        error is turned into faint, even noise (dither)."""
        bits = min(self.bits, 32)
        y = y * 2.0 ** (bits - 1)
        if bits <= 16:
            y += self.random.random(y.shape) - self.random.random(y.shape)
        top = 2 ** (bits - 1)
        return (np.clip(np.rint(y), -top, top - 1).astype(np.int64) << (32 - bits)).astype(np.int32)
