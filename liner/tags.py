"""Read whatever metadata a file has, in one common shape. Never writes."""

from __future__ import annotations

import re
import struct
from pathlib import Path

import mutagen
from mutagen.aiff import AIFF
from mutagen.dsdiff import DSDIFF
from mutagen.dsf import DSF
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from mutagen.apev2 import APEv2
from mutagen.monkeysaudio import MonkeysAudio
from mutagen.mp3 import MP3
from mutagen.wave import WAVE

from . import dsd, parts
from .dsd import DsdFile
from .identify import placeholder

EXTENSIONS = {".flac": "FLAC", ".wav": "WAV", ".wave": "WAV", ".aiff": "AIFF", ".aif": "AIFF",
              ".aifc": "AIFF", ".mp3": "MP3", ".dsf": "DSD", ".dff": "DSD", ".ape": "APE"}
# Music we know about but cannot play; the scan says so instead of passing over it.
UNREADABLE = {".wv": "WavPack", ".m4a": "AAC or Apple Lossless",
              ".ogg": "Ogg", ".opus": "Opus", ".wma": "Windows Media", ".tak": "TAK", ".tta": "True Audio"}

_ID3 = {"title": "TIT2", "albumartist": "TPE2", "album": "TALB", "track": "TRCK",
        "disc": "TPOS", "composer": "TCOM", "label": "TPUB"}
_TXXX = {"mb_release": "musicbrainz album id", "mb_artist": "musicbrainz artist id",
         "mb_albumartist": "musicbrainz album artist id"}
_VORBIS = {"title": ["title"], "albumartist": ["albumartist", "album artist", "album_artist"],
           "album": ["album"], "track": ["tracknumber", "track"], "disc": ["discnumber", "disc"],
           "composer": ["composer"], "label": ["label", "organization", "publisher"],
           "date": ["date", "year"], "original_date": ["originaldate", "originalyear"],
           "mb_recording": ["musicbrainz_trackid"], "mb_release": ["musicbrainz_albumid"],
           "mb_artist": ["musicbrainz_artistid"], "mb_albumartist": ["musicbrainz_albumartistid"]}
_INFO = {b"INAM": "title", b"IART": "artist", b"IPRD": "album", b"ICRD": "date",
         b"IGNR": "genre", b"ITRK": "track", b"IPRT": "track"}


def read(path: str, cue: dict | None = None) -> dict:
    """Metadata for one audio file. Raises if it is not decodable audio.

    `cue` is the folder's cue sheet, used where tags are missing. The result's
    `guessed` bits say which names did not come from tags: 1 title, 2 artist, 4 album.
    """
    if part := parts.split(path):
        return _read_part(*part)
    ext = Path(path).suffix.lower()
    kind = EXTENSIONS[ext]
    cls = {"FLAC": FLAC, "WAV": WAVE, "AIFF": AIFF, "MP3": MP3,
           "APE": MonkeysAudio, "DSD": DSDIFF if ext == ".dff" else DSF}[kind]
    t: dict = {}
    try:
        f = cls(path)
    except mutagen.MutagenError:
        f = mutagen.File(path)  # wrong extension, or an unusual container
    if f is not None and f.info:
        i = f.info
        t.update(duration=i.length, rate=getattr(i, "sample_rate", None),
                 channels=getattr(i, "channels", None),
                 bits=getattr(i, "bits_per_sample", None) or None,
                 bitrate=int(getattr(i, "bitrate", 0) or 0) or None)
        if f.tags is not None:
            t.update(_id3(f.tags) if isinstance(f.tags, ID3) else
                     _vorbis(_apev2(f.tags)) if isinstance(f.tags, APEv2) else _vorbis(f.tags))
    if kind == "DSD":
        d = DsdFile(path)  # raises if it is not something we can play
        d.close()
        t.update(duration=d.bytes * 8 / d.rate, rate=d.rate, channels=d.channels, bits=1)
    if not t.get("rate") or not t.get("duration"):
        import soundfile as sf
        s = sf.info(path)
        t.update(duration=s.frames / s.samplerate, rate=s.samplerate, channels=s.channels)
    if kind in ("WAV", "AIFF"):
        for k, v in _iff_text(path, kind).items():
            t.setdefault(k, v)
    if kind == "MP3":
        t["bits"] = None
    t["codec"] = kind
    for k in ("title", "artist", "albumartist", "album"):
        if k in t and placeholder(t[k]):
            del t[k]  # 'Track01' or 'Unknown Artist' written by a ripper
    _from_path(t, Path(path), cue or {})
    t["track"], t["disc"] = _num(t.get("track")), _num(t.get("disc"))
    for k in ("date", "original_date"):
        t[k] = _date(t.get(k))
    return t


def _read_part(path: str, number: int, begin: int, end: int | None) -> dict:
    """One song of a file that holds a whole album."""
    if path.lower().endswith(".iso"):
        d = dsd.disc(path)
        t = dict(rate=2822400, channels=2, bits=1, bitrate=5644800, codec="DSD", guessed=0,
                 album=d["album"], artist=d["artist"], date=d["date"])
        if d["discs"] > 1:
            # A box names every disc after itself. Let the track lengths say what it is.
            t.update(disc=d["disc"], guessed=4)
        entry, length = d["tracks"][number - 1], d["tracks"][-1]["end"] / parts.FPS
    else:
        cue = parts.cue_for(path, number, begin)
        t = read(path)  # its tags describe the album, not this song
        length = t["duration"]
        for k in ("mb_recording", "composer"):
            t.pop(k, None)
        if t["guessed"] & 2:
            t.pop("artist", None)
        for k in ("album", "artist", "date", "genre", "disc"):
            if cue.get(k) and not (k in ("album", "artist") and placeholder(cue[k])):
                t[k] = cue[k]  # the sheet knows the album better than one tag for the whole file
                if k == "artist":
                    t["albumartist"] = cue[k]
        if not t.get("disc") and (m := re.search(r"\b(?:cd|dis[ck])[\s._-]*(\d{1,2})\b", Path(path).stem, re.I)):
            t["disc"] = m[1]
        t["disc"] = _num(t.get("disc"))
        t["guessed"] &= ~1
        entry = cue["tracks"].get(number, {})
    if begin / parts.FPS >= length:
        raise ValueError("The cue sheet does not fit this file.")
    whole = t.pop("artist", None) or t.get("albumartist")
    t.pop("artist_primary", None)
    title, artist = entry.get("title"), entry.get("artist")
    if not title or placeholder(title):
        title = f"Track {number}"
        t["guessed"] |= 1
    if not artist or placeholder(artist):
        artist = whole
    if artist:
        t["artist"] = artist
        t["guessed"] &= ~2
    else:
        t["guessed"] |= 2
    if whole:
        t.setdefault("albumartist", whole)
    if not t.get("album") or placeholder(t["album"]):
        t.pop("album", None)
        t["guessed"] |= 4
    else:
        t["guessed"] &= ~4 if not path.lower().endswith(".iso") else ~0
    t.update(title=title, track=number,
             duration=(min(end / parts.FPS, length) if end else length) - begin / parts.FPS)
    return t


def _clean(v) -> str | None:
    v = str(v).replace("\x00", "").strip()
    return v or None


def _id3(tags: ID3) -> dict:
    t = {}
    for key, frame in _ID3.items():
        if frame in tags and tags[frame].text:
            t[key] = _clean(tags[frame].text[0])
    if "TPE1" in tags:
        names = [n for n in (_clean(x) for x in tags["TPE1"].text) if n]
        if names:
            t["artist"], t["artist_primary"] = ", ".join(names), names[0]
    if "TCON" in tags:
        t["genre"] = ", ".join(tags["TCON"].genres[:3]) or None
    for key, frames in (("date", ("TDRC", "TYER", "TDRL")), ("original_date", ("TDOR", "TORY"))):
        for fr in frames:
            if fr in tags and tags[fr].text:
                t[key] = str(tags[fr].text[0])
                break
    txxx = {f.desc.lower(): f.text[0] for f in tags.getall("TXXX") if f.text}
    for key, desc in _TXXX.items():
        if desc in txxx:
            t[key] = _mbid(txxx[desc])
    for u in tags.getall("UFID"):
        if u.owner == "http://musicbrainz.org":
            t["mb_recording"] = _mbid(u.data.decode("ascii", "ignore"))
    return {k: v for k, v in t.items() if v}


def _vorbis(tags) -> dict:
    t = {}
    for key, names in _VORBIS.items():
        for n in names:
            if n in tags and tags[n]:
                v = _clean(tags[n][0])
                t[key] = _mbid(v) if key.startswith("mb_") and v else v
                break
    names = [n for n in (_clean(x) for x in tags.get("artist", [])) if n]
    if names:
        t["artist"], t["artist_primary"] = ", ".join(names), names[0]
    genres = [g for g in (_clean(x) for x in tags.get("genre", [])) if g]
    if genres:
        t["genre"] = ", ".join(genres[:3])
    return {k: v for k, v in t.items() if v}


def _apev2(tags: APEv2) -> dict:
    return {k.lower(): list(v) for k, v in tags.items() if v.kind == 0}


def _iff_text(path: str, kind: str) -> dict:
    """RIFF INFO and AIFF NAME/AUTH chunks, which mutagen does not read."""
    out = {}
    little = kind == "WAV"
    with open(path, "rb") as f:
        if f.read(4) not in (b"RIFF", b"RF64", b"FORM"):
            return out
        f.read(8)
        for _ in range(200):
            head = f.read(8)
            if len(head) < 8:
                break
            cid, size = head[:4], struct.unpack("<I" if little else ">I", head[4:])[0]
            if little and cid == b"LIST" and size < 1 << 20:
                data = f.read(size + (size & 1))
                if data[:4] == b"INFO":
                    p = 4
                    while p + 8 <= len(data):
                        n = struct.unpack("<I", data[p + 4:p + 8])[0]
                        key = _INFO.get(data[p:p + 4])
                        value = _decode(data[p + 8:p + 8 + n])
                        if key and value:
                            out[key] = value
                        p += 8 + n + (n & 1)
                continue
            if not little and cid in (b"NAME", b"AUTH") and size < 4096:
                value = _decode(f.read(size + (size & 1)))
                if value:
                    out["title" if cid == b"NAME" else "artist"] = value
                continue
            f.seek(size + (size & 1), 1)
    return out


def _decode(b: bytes) -> str | None:
    try:
        return _clean(b.decode("utf-8"))
    except UnicodeDecodeError:
        return _clean(b.decode("cp1252", "replace"))


DISC_DIR = re.compile(r"^(cd|dis[ck]|disque|volume|vol)[\s._-]*(\d{1,2})\b", re.I)


def album_dir(path: Path) -> Path:
    """The folder an album lives in, looking past 'CD 1' style subfolders."""
    return path.parent.parent if DISC_DIR.match(path.parent.name) else path.parent


def _from_path(t: dict, path: Path, cue: dict) -> None:
    """Fill gaps from a cue sheet, then the usual Artist/Album/01 - Title naming."""
    t["guessed"] = (0 if t.get("title") else 1) | (
        0 if t.get("artist") or t.get("albumartist") else 2) | (0 if t.get("album") else 4)
    stem = path.stem.replace("_", " ").strip()
    m = re.match(r"^(?:(\d)[-.](?=\d))?(\d{1,3})(?:\s*[-.)]\s*|\s+)(.+)$", stem)
    if m:
        t.setdefault("track", m[2])
        if m[1]:
            t.setdefault("disc", m[1])
        stem = m[3].strip()
    d = DISC_DIR.match(path.parent.name)
    if d:
        t.setdefault("disc", d[2])
    entry = cue.get("tracks", {}).get(_num(t.get("track")), {})
    if not t.get("title") and entry.get("title"):
        t["title"] = entry["title"]
    if not t.get("artist"):
        artist = entry.get("artist") or cue.get("artist")
        if artist:
            t["artist"] = artist
            if cue.get("artist"):
                t.setdefault("albumartist", cue["artist"])
    for k in ("album", "date"):
        if not t.get(k) and cue.get(k):
            t[k] = cue[k]
    if not t.get("title"):
        head, sep, tail = stem.partition(" - ")
        if sep and not t.get("artist"):
            t["artist"], stem = head.strip(), tail.strip()
        number = _num(t.get("track"))
        t["title"] = f"Track {number}" if number and (placeholder(stem) or stem.isdigit()) else stem or path.name


def _num(v) -> int | None:
    m = re.match(r"\s*(\d+)", str(v)) if v else None
    return int(m[1]) if m else None


def _date(v) -> str | None:
    m = re.match(r"\s*(\d{4})(?:-?(\d{2})(?:-?(\d{2}))?)?", str(v)) if v else None
    if not m or m[1] == "0000":
        return None
    y, month, day = m.groups()
    if month and day and int(month) > 12 >= int(day):  # written year-day-month
        month, day = day, month
    return "-".join(x for x in (y, month, day) if x)


def _mbid(v) -> str | None:
    m = re.search(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", str(v).lower())
    return m[0] if m else None


def embedded_pictures(path: str) -> list[bytes]:
    """Embedded images, front cover first."""
    path = parts.file(path)
    if path.lower().endswith(".iso"):
        return []
    try:
        f = mutagen.File(path)
    except mutagen.MutagenError:
        return []
    if f is None:
        return []
    if isinstance(f.tags, APEv2):  # a file name, a zero byte, then the image
        cover = f.tags.get("Cover Art (Front)")
        return [cover.value.partition(b"\0")[2]] if cover is not None and cover.kind == 1 else []
    pics = list(getattr(f, "pictures", []))
    if isinstance(f.tags, ID3):
        pics += f.tags.getall("APIC")
    pics.sort(key=lambda p: p.type != 3)
    return [p.data for p in pics if p.data]
