"""Work out which release a folder of music is when its names do not say.

The strongest clue is the shape of the album: how many tracks, and how long
each one is. A CD rip keeps the disc's exact table of contents, which
MusicBrainz can look up directly, or loosely to find other pressings. Names
from cue sheets and folders are used as supporting evidence.
"""

from __future__ import annotations

import base64
import difflib
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .db import norm, norm_artist
from .parts import parse_cue, read_text

_PLACEHOLDER = re.compile(
    r"^(audio\s*)?(track|piste|titel|spur|pista)[\s_#.-]*\d+$"
    r"|^(unknown|new|no)\s+(artist|album|title|track|disc|cd)(\s*[(\[].*[)\]]|\s*\d+)?$", re.I)
_CATALOGUE = re.compile(r"[\[({][^\])}]*[\])}]")


def placeholder(text: str | None) -> bool:
    """True for names that rippers invent: 'Track01', 'Unknown Artist'."""
    return not text or bool(_PLACEHOLDER.match(text.strip()))


# -- table of contents ------------------------------------------------------


def offsets(durations: list[float]) -> list[int]:
    """CD sector offsets for these track lengths; the last entry is the lead-out."""
    out = [150]
    for d in durations:
        out.append(out[-1] + round(d * 75))
    return out


def disc_id(toc: list[int]) -> str:
    """MusicBrainz disc ID (https://musicbrainz.org/doc/Disc_ID_Calculation)."""
    n = len(toc) - 1
    text = f"01{n:02X}{toc[-1]:08X}" + "".join(f"{x:08X}" for x in toc[:-1]) + "0" * 8 * (99 - n)
    b = base64.b64encode(hashlib.sha1(text.encode()).digest()).decode()
    return b.translate(str.maketrans("+/=", "._-"))


def toc_query(toc: list[int]) -> str:
    return " ".join(map(str, (1, len(toc) - 1, toc[-1], *toc[:-1])))


# -- names ------------------------------------------------------------------


@dataclass
class Clues:
    titles: list[str] = field(default_factory=list)
    artists: list[str] = field(default_factory=list)
    tagged: bool = False  # the album title comes from real tags


def read_cue(folder: Path) -> dict:
    """Album artist, title, date and track titles from a cue sheet, if there is just one."""
    try:
        cues = [f for f in folder.iterdir() if f.suffix.lower() == ".cue" and f.stat().st_size < 1 << 18]
    except OSError:
        return {}
    if len(cues) != 1:
        return {}
    sheet = parse_cue(read_text(cues[0]))
    out = {k: v for k, v in sheet.items() if k in ("album", "artist", "date") and not placeholder(v)}
    out["tracks"] = {n: {k: v for k, v in t.items() if k in ("title", "artist") and not placeholder(v)}
                     for n, t in sheet["tracks"].items()}
    return out


def folder_clues(folder: Path) -> tuple[list[str], list[str]]:
    """Possible (titles, artists) hidden in 'Artist - 1969 - Album (Pressing)'."""
    name = _CATALOGUE.sub(" ", folder.name.replace("_", " "))
    pieces = [p.strip() for p in re.split(r"\s+[-–—]\s+", name) if p.strip()]
    pieces = [p for p in pieces if not re.fullmatch(r"[\d\W]+", p)]
    title = re.sub(r"^\W*(19|20)\d{2}\W+", "", pieces[-1]) if pieces else ""
    titles = [re.sub(r"^\d{1,2}[\s._-]+", "", title), title]
    return [t for t in dict.fromkeys(titles) if t], pieces[:-1] + [folder.parent.name]


def alike(a: str, b: str) -> float:
    """Name similarity that also sees through 'W H O K I L L'."""
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    x, y = a.replace(" ", ""), b.replace(" ", "")
    if x == y:
        return 1.0
    return max(difflib.SequenceMatcher(None, a, b).ratio(),
               difflib.SequenceMatcher(None, x, y).ratio())


# -- weighing candidates -----------------------------------------------------


@dataclass
class Match:
    release: str
    group: str
    title: str
    artist: str
    date: str
    format: str
    tracks: int
    error: float | None  # average difference per track, in seconds
    worst: float | None
    name: float          # 0..1, how well the album title agrees
    person: float        # 0..1, how well the artist agrees
    whole: bool          # the release holds these tracks and nothing else
    exact: bool = False  # identical disc table of contents

    @property
    def sure(self) -> bool:
        """Safe to apply without asking."""
        if self.error is None:
            return False
        if self.exact and self.error < 1 and self.tracks >= 3:
            return True
        if self.name >= 0.8 and self.error <= 6:
            return True
        # Lengths alone: chance agreement of this many tracks is negligible.
        return self.tracks >= 7 and self.error <= 2 and self.worst <= 5

    @property
    def rank(self):
        e = self.error if self.error is not None else 30
        return (self.sure, self.whole, self.exact and e < 1, self.name >= 0.8,
                -e + 3 * self.person + 2 * self.name, self.date[:4] or "0")


def weigh(rel: dict, discs: list[list[float]], clues: Clues, exact=False) -> Match | None:
    """Compare a MusicBrainz release with what is on disk."""
    media = [m for m in rel.get("media", []) if m.get("tracks")]
    theirs = [[(t.get("length") or 0) / 1000 for t in m["tracks"]] for m in media]
    mine = [d for disc in discs for d in disc]
    fits, whole = [], False
    if sum(map(len, theirs)) == len(mine):
        fits, whole = [[x for m in theirs for x in m]], True
    elif len(discs) == 1:
        fits = [m for m in theirs if len(m) == len(mine)]
    error = worst = None
    for lengths in fits:
        known = [abs(a - b) for a, b in zip(lengths, mine) if a]
        if len(known) < len(mine) * 0.8:
            continue
        e = sum(known) / len(known)
        if error is None or e < error:
            error, worst = e, max(known)
    credit = rel.get("artist-credit") or []
    names = [n for c in credit for n in (c["name"], c["artist"]["name"])]
    return Match(
        release=rel["id"], group=(rel.get("release-group") or {}).get("id", ""), title=rel["title"],
        artist="".join(c["name"] + c.get("joinphrase", "") for c in credit),
        date=rel.get("date") or "", format=" + ".join(dict.fromkeys(
            m.get("format") or "" for m in media)).strip(" +"),
        tracks=len(mine), error=error, worst=worst, whole=whole, exact=exact,
        name=max((alike(t, rel["title"]) for t in clues.titles), default=0.0),
        person=max((alike(norm_artist(a), norm_artist(n)) for a in clues.artists for n in names),
                   default=0.0))


def choose(matches: list[Match], clues: Clues) -> Match | None:
    """The match to apply automatically, or None if there is real doubt."""
    good = sorted((m for m in matches if m.sure), key=lambda m: m.rank, reverse=True)
    if not good:
        return None
    best = good[0]
    # Real tags that plainly name another album outrank a coincidence of lengths.
    if clues.tagged and best.name < 0.5 and best.person < 0.6:
        return None
    if best.name < 0.8 and not best.exact:
        rivals = {(norm(m.title), norm(m.artist)) for m in good if m.whole == best.whole}
        if len(rivals) > 1:
            return None
    return best
