"""Proves the two promises that matter: samples reach ALSA unchanged, and
consecutive tracks form one uninterrupted stream.

ALSA's `file` plugin records every byte the engine writes to the device.
"""

import os
import threading
import time

import numpy as np
import pytest
import soundfile as sf

RNG = np.random.default_rng(7)


@pytest.fixture(scope="module", autouse=True)
def alsa_config(tmp_path_factory):
    d = tmp_path_factory.mktemp("alsa")
    conf = d / "asound.conf"
    conf.write_text("""
pcm.capture {
  @args [ FILE ]
  @args.FILE { type string }
  type file
  slave.pcm { type null }
  file $FILE
  format raw
}
""")
    os.environ["ALSA_CONFIG_PATH"] = f"/usr/share/alsa/alsa.conf:{conf}"
    yield


class Rig:
    def __init__(self, tmp_path):
        from liner.engine import Engine
        self.raw = tmp_path / "out.raw"
        self.events = []
        self.engine = Engine(lambda **e: self.events.append(e))
        self.engine.cmd_device({"id": f"capture:FILE={self.raw}", "kind": "hardware"},
                               preroll_ms=0)
        for loop in (self.engine.decode_loop, self.engine.output_loop):
            threading.Thread(target=loop, daemon=True).start()

    def wait(self, name, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            for e in self.events:
                if e["event"] == name:
                    return e
            time.sleep(0.01)
        raise AssertionError(f"no {name}; got {self.events}")

    def finish(self) -> np.ndarray:
        self.wait("ended")
        self.engine.cmd_quit()
        time.sleep(0.6)
        return np.fromfile(self.raw, dtype="<i4").reshape(-1, 2)


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.engine.cmd_quit()


def items(*paths):
    return [{"token": f"t{i}", "path": str(p)} for i, p in enumerate(paths)]


def noise(frames, bits):
    x = RNG.integers(-2**31, 2**31, (frames, 2), dtype=np.int64).astype(np.int32)
    return (x >> (32 - bits)) << (32 - bits)


@pytest.mark.parametrize("ext,subtype,bits", [
    ("wav", "PCM_16", 16), ("wav", "PCM_24", 24), ("wav", "PCM_32", 32),
    ("flac", "PCM_16", 16), ("flac", "PCM_24", 24),
    ("aiff", "PCM_16", 16), ("aiff", "PCM_24", 24),
])
def test_three_tracks_are_bit_exact_and_gapless(rig, tmp_path, ext, subtype, bits):
    whole = noise(44100 * 3 + 1234, bits)
    cuts = [0, 40001, 99990, len(whole)]
    paths = []
    for i in range(3):
        p = tmp_path / f"{i}.{ext}"
        sf.write(p, whole[cuts[i]:cuts[i + 1]], 44100, subtype=subtype)
        paths.append(p)
    first, *rest = items(*paths)
    rig.engine.cmd_play(first, upcoming=rest)
    out = rig.finish()
    # Identical samples, no frame added, dropped or altered at the joins.
    assert np.array_equal(out[:len(whole)], whole)
    # Only the trailing pad of digital silence follows.
    assert not out[len(whole):].any()


def test_mixed_bit_depths_stay_gapless(rig, tmp_path):
    a, b = noise(30000, 16), noise(30000, 24)
    sf.write(tmp_path / "a.flac", a, 48000, subtype="PCM_16")
    sf.write(tmp_path / "b.wav", b, 48000, subtype="PCM_24")
    first, second = items(tmp_path / "a.flac", tmp_path / "b.wav")
    rig.engine.cmd_play(first, upcoming=[second])
    out = rig.finish()
    assert np.array_equal(out[:60000], np.concatenate([a, b]))


def test_changing_the_next_track_leaves_no_trace_of_the_old_one(rig, tmp_path):
    a, b, c = (noise(44100 * 2, 16) for _ in range(3))
    for n, x in zip("abc", (a, b, c)):
        sf.write(tmp_path / f"{n}.wav", x, 44100, subtype="PCM_16")
    ia, ib, ic = items(*(tmp_path / f"{n}.wav" for n in "abc"))
    rig.engine.cmd_play(ia, upcoming=[ib], paused=True)
    time.sleep(0.5)  # both are decoded and waiting by now
    rig.engine.cmd_upcoming("t0", [ic])
    rig.engine.cmd_resume()
    out = rig.finish()
    assert np.array_equal(out[:len(a) * 2], np.concatenate([a, c]))


def test_mono_is_duplicated_not_mixed():
    x = noise(20000, 16)[:, 0]
    from liner.engine import fit_channels
    y = fit_channels(x.reshape(-1, 1), 2)
    assert np.array_equal(y[:, 0], x) and np.array_equal(y[:, 1], x)


def test_missing_file_is_skipped_with_an_error(rig, tmp_path):
    x = noise(20000, 16)
    sf.write(tmp_path / "ok.wav", x, 44100, subtype="PCM_16")
    gone, ok = items(tmp_path / "gone.wav", tmp_path / "ok.wav")
    rig.engine.cmd_play(gone, upcoming=[ok])
    out = rig.finish()
    assert rig.wait("error")["token"] == "t0"
    assert np.array_equal(out[:len(x)], x)


def test_seek_is_sample_accurate(rig, tmp_path):
    x = noise(44100 * 2, 24)
    sf.write(tmp_path / "s.flac", x, 44100, subtype="PCM_24")
    rig.engine.cmd_play(items(tmp_path / "s.flac")[0], position=1.0)
    out = rig.finish()
    assert np.array_equal(out[:44100], x[44100:])


@pytest.mark.parametrize("container,bits", [
    ("S16_LE", 16), ("S24_LE", 24), ("S24_3LE", 24), ("S32_LE", 32)])
def test_containers_are_lossless(container, bits):
    from liner.engine import pack
    x = noise(1000, bits)
    raw = pack(x, container)
    if container == "S24_3LE":
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3)
        y = np.zeros((len(b), 4), np.uint8)
        y[:, 1:] = b
        back = y.reshape(-1).view("<i4")
    else:
        back = np.frombuffer(raw, "<i2" if bits == 16 else "<i4").astype(np.int32)
        back = back << (8 if container == "S24_LE" else 32 - bits)
    assert np.array_equal(back.reshape(-1, 2), x)


def test_mp3_encoder_padding_is_removed(tmp_path):
    from liner.engine import Source
    t = np.arange(44100 * 2) / 44100
    x = 0.3 * np.sin(2 * np.pi * 440 * t)
    sf.write(tmp_path / "x.mp3", np.stack([x, x], 1), 44100)
    s = Source(str(tmp_path / "x.mp3"))
    got = s.read(10**7)
    assert abs(len(got) - len(x)) <= 1, len(got) - len(x)
    err = got[1000:80000, 0] / 2**31 - x[1000:80000]
    assert np.abs(err).max() < 0.02  # sample-aligned with the original
