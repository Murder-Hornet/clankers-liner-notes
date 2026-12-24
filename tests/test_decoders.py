"""Compressed SACD images and Monkey's Audio."""

import binascii
import struct

import numpy as np
import pytest

from liner import dsd, parts, spectrum
from liner.ape import Ape
from test_dsd import noise
from test_parts import CUE, library, write_sacd  # noqa: F401

FRAME = dsd.FRAME


def encode(bits, coeffs, probs):
    """One DST frame, written from the standard: `bits` is one row of 0/1 per channel."""
    head = "1" + "111" + "1" + "1" + "0" * len(bits)  # one segment, one shared table, no half probability
    head += f"{len(coeffs) - 1:07b}0" + "".join(f"{c & 511:09b}" for c in coeffs)
    head += f"{len(probs) - 1:06b}0" + "".join(f"{p - 1:07b}" for p in probs) + "0"
    a, low, n = 4095, 0, 12

    def put(e, p):
        nonlocal a, low, n
        q = (a >> 8 | a >> 7 & 1) * p
        if e:
            a -= q
        else:
            low, a = low + a - q, q
        while a < 2048:
            a, low, n = a << 1, low << 1, n + 1

    put(0, int(f"{coeffs[0] & 127:07b}"[::-1], 2) + 1)
    past = [[(0xAA >> (i % 8)) & 1 for i in range(128)] for _ in bits]
    for i in range(bits.shape[1]):
        for ch, row in enumerate(bits):
            guess = sum(c if past[ch][k] else -c for k, c in enumerate(coeffs))
            put(int(row[i]) ^ (guess < 0), probs[min(abs(guess) >> 3, len(probs) - 1)])
            past[ch] = [int(row[i]), *past[ch][:-1]]
    text = head + f"{low:0{n}b}"
    text += "0" * (-len(text) % 8)
    return int(text, 2).to_bytes(len(text) // 8, "big")


@pytest.fixture(scope="module")
def frames():
    """Three frames that a predictor can shorten, then one stored as it is."""
    rng = np.random.default_rng(3)
    x = (rng.random((2, FRAME * 8 * 3)) < 0.9).astype(np.uint8)
    x[:, 1::2] ^= 1
    raw = np.packbits(x, axis=1)
    packed = [encode(x[:, i * FRAME * 8:(i + 1) * FRAME * 8], [-160, 40, -7], [70, 40, 25, 14]) for i in range(3)]
    last = noise(FRAME, 9)
    return np.concatenate([raw, last], 1), [*packed, b"\0" + last.T.tobytes()]


def write_compressed(path, packed, header=False):
    write_sacd(path, noise(1008), [0, 2], len(packed), fmt=0)
    blob = bytearray(path.read_bytes()[:560 * 2048])
    pieces, sectors, room = [], [], 0
    def flush():
        if pieces:
            starts = [p for p in pieces if p[0] is not None]
            head = bytes([len(pieces) << 5 | len(starts) << 2 | 1])
            head += b"".join(struct.pack(">H", (n is not None) << 15 | 2 << 11 | len(d)) for n, d in pieces)
            head += b"".join(bytes([n // 4500, n // 75 % 60, n % 75, 0]) for n, _ in starts)
            sectors.append((head + b"".join(d for _, d in pieces)).ljust(2048, b"\0"))
            pieces.clear()
    for n, data in enumerate(packed):
        first = n
        while data:
            room = 2000 - sum(len(d) + 6 for _, d in pieces)
            if room < 50 or len(pieces) == 7:
                flush()
                continue
            pieces.append((first, data[:room]))
            data, first = data[room:], None
    flush()
    at = 544 * 2048 + 72
    blob[at:at + 8] = struct.pack(">2I", 560, 560 + len(sectors) - 1)
    path.write_bytes(bytes(blob) + b"".join(sectors))


def test_dst_returns_the_original_bits(frames):
    raw, packed = frames
    assert all(p[0] & 128 for p in packed[:3])  # really compressed frames, not stored ones
    out = np.zeros(FRAME * 2, np.uint8)
    for i, p in enumerate(packed):
        assert dsd._dst(p, len(p), out.ctypes.data, 2) == 0
        assert np.array_equal(out.reshape(-1, 2).T, raw[:, i * FRAME:(i + 1) * FRAME])


def test_nonsense_never_crashes_the_decoder(frames):
    rng = np.random.default_rng(5)
    out = np.zeros(FRAME * 2, np.uint8)
    for i in range(300):
        junk = bytearray(rng.integers(0, 256, rng.integers(0, 400), np.uint8).tobytes())
        if i % 3 and junk:
            junk[0] = 0xF0 | junk[0] & 15
        if i % 5 == 0:
            junk = bytearray(frames[1][0][:200])
            junk[rng.integers(0, 200)] ^= 1 << rng.integers(0, 8)
        dsd._dst(bytes(junk), len(junk), out.ctypes.data, 2)


def test_compressed_disc_reads_like_any_other(tmp_path, frames):
    raw, packed = frames
    write_compressed(tmp_path / "d.iso", packed * 5)
    whole = np.concatenate([raw] * 5, 1)
    f = dsd.DsdFile(str(tmp_path / "d.iso"))
    assert f.bytes == whole.shape[1]
    assert np.array_equal(f.read(0, f.bytes), whole)
    for at, n in ((50000, 9000), (3, 100), (FRAME * 13 - 1, 2), (FRAME * 7, FRAME)):  # in any order
        f = dsd.DsdFile(str(tmp_path / "d.iso"))
        assert np.array_equal(f.read(at, n), whole[:, at:at + n])


def test_a_damaged_frame_is_silent_and_the_rest_plays(tmp_path, frames):
    raw, packed = frames
    write_compressed(tmp_path / "d.iso", [packed[0], b"\xff" * 300, packed[2], packed[3]])
    x = dsd.DsdFile(str(tmp_path / "d.iso")).read(0, FRAME * 4)
    assert (x[:, FRAME:FRAME * 2] == 0x69).all()
    keep = np.r_[0:FRAME, FRAME * 2:FRAME * 4]
    assert np.array_equal(x[:, keep], raw[:, keep])


def write_ape(path, seconds=6, block=73728, rate=44100):
    """Digital silence, the one thing that can be written without a Monkey's Audio encoder."""
    total = seconds * rate
    sizes = [block] * (total // block) + [total % block]
    data = []
    for n in sizes:
        crc = binascii.crc32(bytes(n * 4)) >> 1
        data.append(struct.pack("<4I", crc | 1 << 31, 3, 0, 0))
    start = 52 + 24 + 4 * len(sizes)
    table = b"".join(struct.pack("<I", start + 16 * i) for i in range(len(sizes)))
    body = b"".join(data)
    path.write_bytes(
        b"MAC " + struct.pack("<HH6I", 3990, 0, 52, 24, len(table), 0, len(body), 0) + struct.pack("<I", 0) + bytes(16)
        + struct.pack("<HHIIIHHI", 2000, 0, block, sizes[-1], len(sizes), 16, 2, rate) + table + body)
    return total


def test_ape_with_a_cue_becomes_songs(library):
    music, scan, scanner = library
    (music / "A").mkdir()
    total = write_ape(music / "A" / "CDImage.ape")
    (music / "A" / "CDImage.cue").write_text(CUE % "CDImage.ape")
    rows = scan()
    assert not scanner.status["errors"]
    assert [(r["title"], r["codec"], r["bits"], r["rate"]) for r in rows] == [
        (t, "APE", 16, 44100) for t in ("Best I Can", "The Thin Line", "Track 3")]
    a = Ape(str(music / "A" / "CDImage.ape"))
    assert (a.frames, a.rate, a.channels, a.bits) == (total, 44100, 2, 16)
    assert a.read(total + 5).shape == (total, 2)
    a.seek(total - 10)
    assert len(a.read(100)) == 10 and len(a.read(1)) == 0
    assert len(spectrum.analyse(rows[0]["path"])) > 50


def test_a_broken_ape_is_an_error(tmp_path):
    (tmp_path / "x.ape").write_bytes(b"MAC nothing useful")
    with pytest.raises(ValueError):
        Ape(str(tmp_path / "x.ape"))
