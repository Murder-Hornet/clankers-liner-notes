"""Albums kept in one file: cue sheets and SACD images become ordinary songs."""

import struct
import time

import numpy as np
import pytest
import soundfile as sf

from liner import dsd, parts, tags
from liner import spectrum
from liner.art import ArtStore
from liner.db import Database
from liner.scanner import Scanner
from test_dsd import noise
from test_engine import Rig, alsa_config, items, noise as pcm  # noqa: F401

CUE = '''REM DATE 1990
REM GENRE Metal
PERFORMER "Queensryche"
TITLE "Empire"
FILE "%s" WAVE
  TRACK 01 AUDIO
    TITLE "Best I Can"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "The Thin Line"
    PERFORMER "Guest"
    INDEX 00 00:01:70
    INDEX 01 00:02:03
  TRACK 03 AUDIO
    INDEX 01 00:04:50
'''


@pytest.fixture
def library(tmp_path):
    music = tmp_path / "music"
    music.mkdir()
    db = Database(tmp_path / "liner.db")
    scanner = Scanner(db, ArtStore(tmp_path / "art"))
    with db.write() as c:
        c.execute("INSERT INTO roots (path) VALUES (?)", (str(music),))

    def scan():
        scanner.scan()
        return db.all("SELECT t.*, al.title AS album FROM tracks t LEFT JOIN albums al ON al.id=t.album_id "
                      "WHERE NOT missing ORDER BY t.disc, t.track")
    return music, scan, scanner


def image(folder, name="CDImage.flac", cue="CDImage.cue", listed=None, seconds=6):
    folder.mkdir(exist_ok=True, parents=True)
    x = pcm(44100 * seconds, 16)
    sf.write(folder / name, x, 44100, subtype="PCM_16")
    if cue:
        (folder / cue).write_text(CUE % (listed or name))
    return x


def test_one_flac_and_a_cue_become_songs(library):
    music, scan, scanner = library
    image(music / "Empire")
    from mutagen.flac import FLAC
    f = FLAC(music / "Empire" / "CDImage.flac")
    f["album"], f["artist"], f["title"] = "Queensryche", "Queensryche", "Empire"  # a real rip's tags
    f.save()
    rows = scan()
    assert [r["title"] for r in rows] == ["Best I Can", "The Thin Line", "Track 3"]
    assert [r["artist"] for r in rows] == ["Queensryche", "Guest", "Queensryche"]
    assert [round(r["duration"] * 75) for r in rows] == [153, 197, 100]
    assert {r["album"] for r in rows} == {"Empire"} and len({r["album_id"] for r in rows}) == 1
    assert {(r["date"], r["genre"], r["codec"], r["bits"]) for r in rows} == {("1990", "Metal", "FLAC", 16)}
    ids = [r["id"] for r in rows]
    assert [r["id"] for r in scan()] == ids and not scanner.status["errors"]


def test_adding_the_cue_later_replaces_the_single_song(library):
    music, scan, _ = library
    image(music / "E", cue=None)
    assert len(scan()) == 1
    (music / "E" / "CDImage.cue").write_text(CUE % "CDImage.wav")  # names the original WAV
    assert len(scan()) == 3
    time.sleep(0.02)
    (music / "E" / "CDImage.cue").write_text((CUE % "CDImage.wav").replace("Best I Can", "Renamed"))
    assert scan()[0]["title"] == "Renamed"


def test_songs_already_split_are_not_shown_twice(library):
    music, scan, _ = library
    image(music / "E")
    for i in range(3):
        sf.write(music / "E" / f"0{i + 1} - Song {i + 1}.flac", pcm(44100, 16), 44100)
    rows = scan()
    assert len(rows) == 3 and all("CDImage" not in r["path"] for r in rows)


def test_a_cue_for_separate_files_changes_nothing(library):
    music, scan, _ = library
    for i in (1, 2):
        sf.write(music / f"0{i} - Song {i}.flac", pcm(44100, 16), 44100)
    # The common form where the next song's pause sits at the end of the previous file.
    (music / "a.cue").write_text('''FILE "01 - Song 1.wav" WAVE
  TRACK 01 AUDIO
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    INDEX 00 00:00:50
FILE "02 - Song 2.wav" WAVE
    INDEX 01 00:00:00
''')
    assert [r["title"] for r in scan()] == ["Song 1", "Song 2"]


def test_two_discs_in_one_folder(library):
    music, scan, _ = library
    for n in (1, 2):
        image(music / "Live", f"Live CD{n}.flac", f"Live CD{n}.cue")
    assert [(r["disc"], r["track"]) for r in scan()] == [(d, t) for d in (1, 2) for t in (1, 2, 3)]


def test_songs_cut_from_one_file_play_back_whole(tmp_path):
    x = image(tmp_path)
    f = str(tmp_path / "CDImage.flac")
    rig = Rig(tmp_path)
    a, *rest = items(parts.join(f, 1, 0, 153), parts.join(f, 2, 153, 350), parts.join(f, 3, 350, None))
    rig.engine.cmd_play(a, upcoming=rest)
    out = rig.finish()
    assert np.array_equal(out[:len(x)], x) and not out[len(x):].any()
    assert rig.wait("track")["source"]["duration"] == pytest.approx(153 / 75)


# -- SACD images -------------------------------------------------------------

def write_sacd(path, data, begins, end, fmt=2, header=False, titles=("Alpha", "Beta")):
    """A tiny disc: `data` is one row of bytes per channel, times in 75ths."""
    pad = lambda b: b.ljust(2048, b"\0")
    clock = lambda f: bytes([f // 4500, f // 75 % 60, f % 75, 0])
    payload = data.T.tobytes()
    audio = [b"\x40\x18\x1b\x17\xe0".ljust(32, b"\0") + payload[i:i + 2016] for i in range(0, len(payload), 2016)]
    toc = bytearray(pad(b"TWOCHTOC"))
    toc[20], toc[21], toc[32], toc[69] = 4, fmt, 2, len(begins)
    toc[72:80] = struct.pack(">2I", 560, 560 + len(audio) - 1)
    trl2 = pad(b"SACDTRL2" + b"".join(map(clock, begins)).ljust(1020, b"\0")
               + b"".join(clock(b - a) for a, b in zip(begins, [*begins[1:], end])))
    text, blobs = b"SACDTTxt", b""
    for t in titles:
        text += struct.pack(">H", 512 + len(blobs))
        blobs += b"\2\0\0\0" + b"\1 " + t.encode() + b"\0\0\0" + b"\2 " + b"Band\0\0"
    ttxt = pad(text.ljust(512, b"\0") + blobs)
    master = bytearray(pad(b"SACDMTOC"))
    master[16:20] = struct.pack(">2H", 1, 1)
    master[64:68], master[84:86] = struct.pack(">I", 544), struct.pack(">H", 3)
    master[120:122] = struct.pack(">H", 2012)
    names = pad(b"SACDText".ljust(16, b"\0") + struct.pack(">2H", 64, 80).ljust(48, b"\0") + b"Disc Name\0".ljust(16, b"\0") + b"Band\0")
    sectors = [bytes(2048)] * 510 + [bytes(master), names] + [bytes(2048)] * 32 + [bytes(toc), trl2, ttxt] + [bytes(2048)] * 13 + audio
    path.write_bytes(b"".join(b"h" * 12 + s + b"e" * 4 if header else s for s in sectors))


@pytest.mark.parametrize("header", [False, True])
def test_sacd_image_becomes_songs(library, header):
    music, scan, scanner = library
    x = noise(1008 * 14 * 50)  # 150/75 s
    write_sacd(music / "disc.iso", x, [30, 90], 150, header=header)
    rows = scan()
    assert not scanner.status["errors"]
    assert [(r["title"], r["artist"], r["album"], r["codec"], r["date"]) for r in rows] == [
        (t, "Band", "Disc Name", "DSD", "2012") for t in ("Alpha", "Beta")]
    assert [r["duration"] for r in rows] == [pytest.approx(0.8)] * 2
    f = dsd.DsdFile(str(music / "disc.iso"))
    assert np.array_equal(f.read(0, x.shape[1]), x) and np.array_equal(f.read(5000, 9999), x[:, 5000:14999])


def test_sacd_songs_play_bit_for_bit(tmp_path):
    x = noise(1008 * 14 * 50)
    write_sacd(tmp_path / "disc.iso", x, [30, 90], 150)
    rig = Rig(tmp_path)
    rig.engine.cmd_device({"id": f"capture:FILE={rig.raw}", "kind": "hardware", "dop": True,
                           "caps": {"rates": [176400], "bits": 32}}, preroll_ms=0)
    f = str(tmp_path / "disc.iso")
    a, b = items(parts.join(f, 1, 30, 90), parts.join(f, 2, 90, 150))
    rig.engine.cmd_play(a, upcoming=[b])
    out = rig.finish().astype(np.uint32)
    assert (np.diff((out[:, 0] >> 24).astype(int)) != 0).all()
    bits = np.stack([(out >> 16) & 255, (out >> 8) & 255], 2).transpose(1, 0, 2).reshape(2, -1)
    want = x[:, 30 * 4704:150 * 4704]
    assert np.array_equal(bits[:, :want.shape[1]], want)


def test_unusable_images_are_explained(library):
    music, scan, scanner = library
    (music / "data.iso").write_bytes(bytes(2048 * 600))
    write_sacd(music / "odd.iso", noise(1008 * 14), [0], 3, fmt=3)
    (music / "CDImage.wv").write_bytes(b"wvpk")
    (music / "CDImage.cue").write_text(CUE % "CDImage.wv")
    assert scan() == []
    said = {e["path"].rsplit("/", 1)[-1]: e["message"] for e in scanner.status["errors"]}
    assert "not an SACD" in said["data.iso"] and "unusual" in said["odd.iso"] and "WavPack" in said["CDImage.wv"]


def test_spectrum_covers_only_the_song(tmp_path):
    image(tmp_path)
    out = spectrum.analyse(parts.join(str(tmp_path / "CDImage.flac"), 2, 153, 350))
    assert (len(out) - 2) // spectrum.BANDS == pytest.approx(197 / 75 * spectrum.FPS, abs=3)


def test_a_folder_with_dsd_and_flac_copies_is_two_albums(library):
    from test_dsd import write_dsf
    music, scan, _ = library
    music = music / "Unplugged"
    music.mkdir()
    for i in (1, 2, 3):
        write_dsf(music / f"0{i} - Song {i}.dsf", noise(20000, i))
    scan()  # one album so far, which then has to become two
    for i in (1, 2, 3):
        sf.write(music / f"0{i} - Song {i}.flac", pcm(44100, 16), 44100)
    rows = scan()
    by = {codec: {r["album_id"] for r in rows if r["codec"] == codec} for codec in ("DSD", "FLAC")}
    assert len(rows) == 6 and len(by["DSD"]) == len(by["FLAC"]) == 1 and by["DSD"] != by["FLAC"]


def test_dates_and_size(library, tmp_path):
    from liner.library import Library
    music, scan, scanner = library
    image(music / "E")
    scan()
    assert Library(scanner.db).counts()["bytes"] == (music / "E" / "CDImage.flac").stat().st_size
    assert [tags._date(d) for d in ("2010-22-06", "2010-06-22", "1990", "2010-13-13")] == ["2010-06-22", "2010-06-22", "1990", "2010-13-13"]
