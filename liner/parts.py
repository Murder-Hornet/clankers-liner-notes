"""Songs that are only part of a file: an album ripped to one FLAC or WAV with a cue
sheet, or an SACD disc image.

Such a song is indexed under a path that says where it is:

    /music/Album/CDImage.flac#3:41250-60000

which is track 3, from 41250/75 s up to 60000/75 s. CDs, cue sheets and SACDs all count
in 75ths of a second, a whole number of samples at every rate we play, so songs cut this
way still join without a gap.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from . import dsd

FPS = 75
_PART = re.compile(r"^(.+\.(?:flac|wave?|aiff?|aifc|ape|dsf|dff|iso))#(\d+):(\d+)-(\d*)$", re.I | re.S)
_SPLIT = re.compile(r"\.(flac|wave?|aiff?|aifc|ape|dsf|dff)$", re.I)


def split(path: str) -> tuple[str, int, int, int | None] | None:
    """(file, track number, begin, end) if this is part of a file."""
    m = _PART.match(path)
    return (m[1], int(m[2]), int(m[3]), int(m[4]) if m[4] else None) if m else None


def file(path: str) -> str:
    """The file on disk that a song is in."""
    part = split(path)
    return part[0] if part else path


def join(name: str, number: int, begin: int, end: int | None) -> str:
    return f"{name}#{number}:{begin}-{'' if end is None else end}"


class Clip:
    """Part of a source, behaving like a source of its own."""

    def __init__(self, src, begin: int, end: int | None):
        self.src = src
        rate = getattr(src, "samplerate", None) or src.rate
        self.first = min(round(begin * rate / FPS), src.frames)
        last = src.frames if end is None else min(round(end * rate / FPS), src.frames)
        self.frames = max(0, last - self.first)
        self.at = 0
        src.seek(self.first)

    def __getattr__(self, name):  # rate, channels, bits, format…
        return getattr(self.src, name)

    def seek(self, frame: int) -> None:
        self.at = max(0, min(frame, self.frames))
        self.src.seek(self.first + self.at)

    def read(self, n: int, **options):
        x = self.src.read(max(0, min(n, self.frames - self.at)), **options)
        self.at += len(x)
        return x


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def parse_cue(text: str) -> dict:
    """Everything of use in a cue sheet. A track has `file` and `begin` if they are given."""
    out: dict = {"tracks": {}}
    track, name = None, None
    for line in text.splitlines():
        m = re.match(r'\s*(REM\s+\w+|\w+)\s+(.*?)\s*$', line)
        if not m:
            continue
        key, value = " ".join(m[1].upper().split()), m[2]
        plain = value.strip('"').strip()
        if key == "FILE":
            q = re.match(r'"(.*)"|(.*?)(?:\s+\w+)?$', value)
            name = (q[1] if q[1] is not None else q[2]).replace("\\", "/").rsplit("/", 1)[-1]
        elif key == "TRACK":
            n = re.match(r"(\d+)(?:\s+(\w+))?", value)
            track = out["tracks"].setdefault(int(n[1]), {}) if n and (n[2] or "AUDIO").upper() == "AUDIO" else {}
        elif key == "INDEX":
            at = re.match(r"0*1\s+(\d+):(\d+):(\d+)$", value)
            if at and track is not None:  # index 1 is where the song itself starts
                track.update(file=name, begin=(int(at[1]) * 60 + int(at[2])) * FPS + int(at[3]))
        elif not plain:
            continue
        elif key in ("TITLE", "PERFORMER"):
            if track is None:
                out["album" if key == "TITLE" else "artist"] = plain
            else:
                track["title" if key == "TITLE" else "artist"] = plain
        elif track is None and key in ("REM DATE", "REM GENRE", "REM DISCNUMBER"):
            out[{"REM DATE": "date", "REM GENRE": "genre", "REM DISCNUMBER": "disc"}[key]] = plain
    return out


class Folder:
    """The whole-album files in one folder.

    `songs`   path of each song in them -> the time its cue sheet or image last changed
    `hidden`  names of files that are not songs themselves
    `errors`  name -> why it cannot be used
    """

    def __init__(self, folder: str, names: list[str], playable, known):
        self.folder, self.songs, self.hidden, self.errors = folder, {}, set(), {}
        audio = {n for n in names if playable(n)}
        audible = audio | {n for n in names if known(n)}
        lower = {n.lower(): n for n in audible}
        stems = {os.path.splitext(n)[0].lower(): n for n in sorted(audible)}
        cues = sorted(n for n in names if n.lower().endswith(".cue"))
        found: dict[str, tuple[str, dict]] = {}
        for cue in cues:
            try:
                if os.path.getsize(os.path.join(folder, cue)) > 1 << 18:
                    continue
                sheet = parse_cue(read_text(Path(folder, cue)))
            except OSError:
                continue
            by_file: dict[str, dict] = {}
            for n, t in sheet["tracks"].items():
                if t.get("file"):
                    by_file.setdefault(t["file"], {})[n] = t
            for name, tracks in by_file.items():
                if len(tracks) < 2:
                    continue  # one file per song: the ordinary way
                real = lower.get(name.lower()) or stems.get(os.path.splitext(name)[0].lower())
                if not real and len(audible) == len(cues) == len(by_file) == 1:
                    real = next(iter(audible))  # renamed since
                if real and real not in found:
                    found[real] = (cue, {n: t["begin"] for n, t in tracks.items()})
        images = {n for n in names if n.lower().endswith(".iso")}
        # The same album is often there twice: whole, and already split into songs.
        separate = len(audio - set(found) - images)
        for name, (cue, begins) in found.items():
            if separate >= len(begins):
                self.hidden.add(name)
            elif _SPLIT.search(name):
                self.hidden.add(name)
                order = sorted(begins.items(), key=lambda x: x[1])
                ends = [b for _, b in order[1:]] + [None]
                stamp = os.path.getmtime(os.path.join(folder, cue))
                for (n, begin), end in zip(order, ends):
                    self.songs[join(name, n, begin, end)] = stamp
        for name in images:
            self.hidden.add(name)
            try:
                tracks = dsd.disc(os.path.join(folder, name))["tracks"]
            except (OSError, ValueError) as e:
                if separate < 5:
                    self.errors[name] = str(e)
                continue
            if separate < len(tracks):
                self.songs.update({join(name, n, t["begin"], t["end"]): 0 for n, t in enumerate(tracks, 1)})


def cue_for(path: str, number: int, begin: int) -> dict:
    """The cue sheet that puts track `number` of this file at `begin`."""
    folder = Path(path).parent
    for cue in sorted(folder.iterdir()):
        if cue.suffix.lower() == ".cue":
            sheet = parse_cue(read_text(cue))
            if sheet["tracks"].get(number, {}).get("begin") == begin and len(sheet["tracks"]) > 1:
                return sheet
    return {"tracks": {}}
