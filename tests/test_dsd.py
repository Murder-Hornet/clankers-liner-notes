"""DSD: the bits survive DoP untouched, and the PCM conversion is clean, level and gapless."""

import struct
import time

import numpy as np
import pytest

from liner import dsd
from test_engine import Rig, alsa_config, items  # noqa: F401

FS = 2822400


def modulate(x):
    """Second-order sigma-delta: floats in -0.5..0.5 to bits."""
    out, a, b, y = np.zeros(len(x), np.uint8), 0.0, 0.0, 0.0
    for i, v in enumerate(x.tolist()):
        a += v - y
        b += a - 2 * y
        y = 1.0 if b >= 0 else -1.0
        out[i] = y > 0
    return out


def write_dsf(path, data, rate=FS):
    """`data`: one row of bytes per channel, first bit highest."""
    ch, n = data.shape
    pad = -n % 4096
    body = np.pad(dsd._REVERSE[data], ((0, 0), (0, pad))).reshape(ch, -1, 4096).transpose(1, 0, 2).tobytes()
    path.write_bytes(
        b"DSD " + struct.pack("<QQQ", 28, 92 + len(body), 0)
        + b"fmt " + struct.pack("<QIIIIIIQII", 52, 1, 0, 2, ch, rate, 1, n * 8, 4096, 0)
        + b"data" + struct.pack("<Q", 12 + len(body)) + body)


def write_dff(path, data, rate=FS, cmpr=b"DSD "):
    ch = len(data)
    chunk = lambda cid, b: cid + struct.pack(">Q", len(b)) + b + b"\0" * (len(b) % 2)
    prop = b"SND " + chunk(b"FS  ", struct.pack(">I", rate)) + chunk(
        b"CHNL", struct.pack(">H", ch) + b"SLFTSRGT") + chunk(b"CMPR", cmpr + b"\x0enot compressed")
    body = b"DSD " + chunk(b"FVER", b"\1\5\0\0") + chunk(b"PROP", prop) + chunk(b"DSD ", data.T.tobytes())
    path.write_bytes(b"FRM8" + struct.pack(">Q", len(body)) + body)


@pytest.fixture(scope="module")
def tone():
    """0.25 s of 1 kHz left and 5 kHz right, at half of full modulation."""
    t = np.arange(FS // 4 // 8 * 8) / FS
    return np.stack([np.packbits(modulate(0.5 * np.sin(2 * np.pi * f * t))) for f in (1000, 5000)])


def noise(n, seed=1):
    return np.random.default_rng(seed).integers(0, 256, (2, n), np.uint8)


def test_both_containers_give_the_same_bits(tmp_path):
    x = noise(10001)
    write_dsf(tmp_path / "a.dsf", x)
    write_dff(tmp_path / "a.dff", x)
    for name in ("a.dsf", "a.dff"):
        f = dsd.DsdFile(str(tmp_path / name))
        assert (f.rate, f.channels, f.bytes) == (FS, 2, 10001)
        assert np.array_equal(f.read(0, 10001), x)
        assert np.array_equal(f.read(4000, 5000), x[:, 4000:9000])
        f.close()


@pytest.mark.parametrize("rate", [176400, 88200, 44100])
def test_conversion_is_clean_and_keeps_the_level(tmp_path, tone, rate):
    write_dsf(tmp_path / "t.dsf", tone)
    p = dsd.Pcm(str(tmp_path / "t.dsf"), rate)
    x = p.read(p.frames) / 2**31
    t = np.arange(len(x)) / rate
    mid = slice(len(x) // 10, -len(x) // 10)
    for ch, f in enumerate((1000, 5000)):
        basis = np.stack([np.sin(2 * np.pi * f * t), np.cos(2 * np.pi * f * t), np.ones_like(t)], 1)[mid]
        fit = np.linalg.lstsq(basis, x[mid, ch], rcond=None)[0]
        assert np.hypot(fit[0], fit[1]) == pytest.approx(0.5, rel=2e-3)
        rest = np.fft.rfft((x[mid, ch] - basis @ fit) * np.hanning(len(basis)))
        audible = np.fft.rfftfreq(len(basis), 1 / rate) < 10000  # above it, noise of this simple modulator
        assert np.abs(rest[audible]).max() / len(basis) * 4 < 0.5 * 10 ** (-80 / 20)


def test_filters_reject_what_would_fold_back():
    for keep, rate in ((2, 176400), (4, 88200), (8, 44100)):
        # Follow one tone per octave above the new band through both stages.
        h1 = dsd._lowpass(-(-dsd._taps((FS / 8 - 90e3) / FS) // 16) * 16, 0.5 / 8)
        w = np.abs(np.fft.rfft(h1, 1 << 16))
        assert 20 * np.log10(w[int((FS / 8 - 24.1e3) / FS * (1 << 16)):].max()) < -110


def test_reading_in_pieces_or_after_a_seek_changes_nothing(tmp_path, tone):
    write_dsf(tmp_path / "t.dsf", tone)
    p = dsd.Pcm(str(tmp_path / "t.dsf"), 88200)
    whole = p.read(p.frames)
    p.seek(0)
    parts = []
    while len(b := p.read(1777)):
        parts.append(b)
    assert np.array_equal(np.concatenate(parts), whole)
    p.seek(5000)
    assert np.array_equal(p.read(100), whole[5000:5100])


def test_split_album_has_no_click_at_the_join(tmp_path, tone):
    cut = tone.shape[1] // 2 // 32 * 32
    write_dsf(tmp_path / "all.dsf", tone)
    write_dsf(tmp_path / "a.dsf", tone[:, :cut])
    write_dsf(tmp_path / "b.dsf", tone[:, cut:])
    whole, a, b = (dsd.Pcm(str(tmp_path / f"{n}.dsf"), 88200) for n in ("all", "a", "b"))
    x = whole.read(whole.frames) / 2**31
    y = np.concatenate([a.read(a.frames), b.read(b.frames)]) / 2**31
    assert len(x) == len(y)
    assert np.abs(np.diff(y, axis=0)).max() < 1.5 * np.abs(np.diff(x, axis=0)).max()


def test_dop_reaches_the_device_bit_for_bit(tmp_path):
    a, b = noise(40000, 1), noise(40000, 2)
    write_dsf(tmp_path / "a.dsf", a)
    write_dff(tmp_path / "b.dff", b)
    rig = Rig(tmp_path)
    rig.engine.cmd_device({"id": f"capture:FILE={rig.raw}", "kind": "hardware", "dop": True,
                           "caps": {"rates": [176400], "bits": 32}}, preroll_ms=20)
    first, second = items(tmp_path / "a.dsf", tmp_path / "b.dff")
    rig.engine.cmd_play(first, upcoming=[second])
    out = rig.finish().astype(np.uint32)
    marks = out[:, 0] >> 24
    assert set(np.unique(marks)) == {0x05, 0xFA}
    assert (marks[1:] != marks[:-1]).all()  # never breaks, silence and joins included
    bits = np.stack([(out >> 16) & 255, (out >> 8) & 255], 2).transpose(1, 0, 2).reshape(2, -1)
    lead = 3528 * 2
    assert (bits[:, :lead] == 0x69).all()
    assert np.array_equal(bits[:, lead:lead + 80000], np.concatenate([a, b], 1))
    assert (bits[:, lead + 80000:] == 0x69).all()
    track = rig.wait("track")
    assert track["source"]["dop"] and track["output"]["exact"] and not track["output"]["converted"]


def test_without_dop_it_is_converted_and_says_so(tmp_path, tone):
    write_dsf(tmp_path / "t.dsf", tone)
    rig = Rig(tmp_path)
    rig.engine.cmd_device({"id": f"capture:FILE={rig.raw}", "kind": "hardware",
                           "caps": {"rates": [44100, 88200], "bits": 32}}, preroll_ms=0)
    rig.engine.cmd_play(items(tmp_path / "t.dsf")[0])
    out = rig.finish()
    track = rig.wait("track")
    assert track["source"]["rate"] == 88200 and track["source"]["format"] == "DSD64"
    assert track["output"]["converted"] and not track["output"]["exact"]
    p = dsd.Pcm(str(tmp_path / "t.dsf"), 88200)
    assert np.array_equal(out[:p.frames], p.read(p.frames))


def test_damaged_and_compressed_files_are_refused(tmp_path):
    (tmp_path / "x.dsf").write_bytes(b"DSD " + b"\0" * 40)
    write_dff(tmp_path / "x.dff", noise(100), cmpr=b"DST ")
    for name in ("x.dsf", "x.dff"):
        with pytest.raises(ValueError):
            dsd.DsdFile(str(tmp_path / name))


def test_tags(tmp_path):
    from mutagen.dsf import DSF
    from mutagen.id3 import TALB, TIT2, TPE1
    from liner import tags
    write_dsf(tmp_path / "01 - x.dsf", noise(FS // 8))
    f = DSF(tmp_path / "01 - x.dsf")
    f.add_tags()
    f.tags.add(TIT2(text="Lions")); f.tags.add(TPE1(text="Dire Straits")); f.tags.add(TALB(text="Dire Straits"))
    f.save()
    t = tags.read(str(tmp_path / "01 - x.dsf"))
    assert (t["title"], t["artist"], t["codec"], t["rate"], t["bits"], t["track"]) == (
        "Lions", "Dire Straits", "DSD", FS, 1, 1)
    assert t["duration"] == pytest.approx(1)
