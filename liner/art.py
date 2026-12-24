"""Cover art: find it, keep the original, serve resized copies."""

from __future__ import annotations

import colorsys
import hashlib
import io
import re
from pathlib import Path

from PIL import Image

from .tags import embedded_pictures

Image.MAX_IMAGE_PIXELS = 80_000_000
_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
_FRONT = re.compile(r"^(cover|front|folder|album|albumart.*|artwork)$|\bfront\b|\bcover\b", re.I)
_NOT_FRONT = re.compile(r"back|inlay|booklet|disc|cd\b|tray|spine|artist|band", re.I)
_ART_DIRS = {"artwork", "art", "scans", "covers", "cover", "images"}
SIZES = (160, 320, 640, 1200)


class ArtStore:
    def __init__(self, root: Path):
        self.root = root
        (root / "original").mkdir(parents=True, exist_ok=True)
        (root / "sized").mkdir(exist_ok=True)

    def add(self, data: bytes) -> tuple[str, int, str] | None:
        """Store an image. Returns (id, smaller side in pixels, accent colour)."""
        try:
            with Image.open(io.BytesIO(data)) as im:
                side = min(im.size)
                small = im.convert("RGB").resize((48, 48))
        except Exception:  # Pillow raises many types on damaged images
            return None
        if side < 50:
            return None
        key = hashlib.sha1(data).hexdigest()
        p = self.root / "original" / key
        if not p.exists():
            p.write_bytes(data)
        return key, side, _accent(small)

    def sized(self, key: str, size: int) -> Path | None:
        if not re.fullmatch(r"[0-9a-f]{40}", key):
            return None
        src = self.root / "original" / key
        if not src.exists():
            return None
        size = next((s for s in SIZES if s >= size), SIZES[-1])
        out = self.root / "sized" / f"{key}-{size}.webp"
        if not out.exists():
            with Image.open(src) as im:
                im = im.convert("RGB")
                im.thumbnail((size, size), Image.Resampling.LANCZOS)
                tmp = out.with_suffix(f".{id(im)}.tmp")
                im.save(tmp, "WEBP", quality=86)
                tmp.replace(out)
        return out

    def side(self, key: str) -> int:
        try:
            with Image.open(self.root / "original" / key) as im:
                return min(im.size)
        except OSError:
            return 0

    def find_local(self, folder: Path, track_paths: list[str]):
        """Best cover among named image files and embedded pictures."""
        named, other = [], []
        dirs = {folder, *(Path(p).parent for p in track_paths)}
        for d in list(dirs):
            try:
                dirs |= {s for s in d.iterdir() if s.name.lower() in _ART_DIRS and s.is_dir()}
            except OSError:
                pass
        for d in sorted(dirs):
            try:
                files = [f for f in d.iterdir()
                         if f.suffix.lower() in _IMAGE_EXT and not f.name.startswith(".")]
            except OSError:
                continue
            for f in files:
                if _NOT_FRONT.search(f.stem):
                    continue
                (named if _FRONT.search(f.stem) else other).append(f)
        best = None
        for data, source in self._candidates(named, track_paths):
            got = self.add(data)
            if got and (best is None or got[1] > best[0][1]):
                best = (got, source)
        if best is None and len(other) == 1:  # a lone image beside the music
            got = self.add(_read(other[0]))
            best = (got, "folder") if got else None
        return best

    @staticmethod
    def _candidates(named: list[Path], track_paths: list[str]):
        for f in named[:6]:
            yield _read(f), "folder"
        for p in track_paths[:2]:
            for data in embedded_pictures(p)[:1]:
                yield data, "embedded"


def _read(p: Path) -> bytes:
    try:
        return p.read_bytes() if p.stat().st_size < 40_000_000 else b""
    except OSError:
        return b""


def _accent(im: Image.Image) -> str:
    """The most present saturated colour, normalised so it reads on dark."""
    buckets: dict[int, list[float]] = {}
    for count, (r, g, b) in im.getcolors(48 * 48):
        h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
        w = count * s * (1 - abs(2 * l - 1))
        k = buckets.setdefault(int(h * 24), [0.0, 0.0, 0.0])
        k[0] += w
        k[1] += h * w
        k[2] += s * w
    w, h, s = max(buckets.values(), key=lambda b: b[0])
    if w < 48 * 48 * 0.03:
        return ""  # effectively monochrome
    r, g, b = colorsys.hls_to_rgb(h / w, 0.66, min(0.75, s / w))
    return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"
