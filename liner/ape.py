"""Monkey's Audio (.ape), decoded losslessly by the FFmpeg library that comes with PyAV."""

from __future__ import annotations

import numpy as np


class Ape:
    """The same interface as engine.Source: left-justified int32 frames."""

    lossy = False
    format = "APE"

    def __init__(self, path: str):
        import av  # large, so only when it is needed
        try:
            self.box = av.open(path, format="ape", options={"err_detect": "crccheck+explode"})
        except av.error.FFmpegError as e:
            raise ValueError(f"This Monkey's Audio file cannot be read ({e.strerror}).") from None
        self._error = av.error.FFmpegError
        self.stream = self.box.streams.audio[0]
        c = self.stream.codec_context
        c.options = {"err_detect": "crccheck+explode"}
        self.rate, self.channels = c.sample_rate, c.channels
        self.bits = {"u8": 8, "s16": 16}.get(c.format.name.rstrip("p"), 24)
        self.frames = int(self.stream.duration * self.stream.time_base * self.rate)
        self.seek(0)

    def seek(self, frame: int) -> None:
        self.at = max(0, min(frame, self.frames))
        self.box.seek(int(self.at / self.rate / self.stream.time_base), stream=self.stream, backward=True)
        self.blocks = self._decode()
        self.left = np.zeros((0, self.channels), np.int32)

    def _decode(self):
        """Blocks of samples from the place looked for onwards."""
        skip = None
        for packet in self.box.demux(self.stream):
            if skip is None:
                if packet.pts is None:
                    return
                skip = self.at - round(packet.pts * self.stream.time_base * self.rate)
                if skip < 0:
                    raise ValueError("This Monkey's Audio file has a damaged index.")
            for f in packet.decode():
                x = f.to_ndarray()
                x = (x if f.format.is_planar else x.reshape(-1, self.channels).T)
                if x.dtype == np.uint8:
                    x = x.astype(np.int32) - 128 << 24
                elif x.dtype == np.int16:
                    x = x.astype(np.int32) << 16
                if skip >= x.shape[1]:
                    skip -= x.shape[1]
                    continue
                yield x.T[skip:]
                skip = 0

    def read(self, n: int) -> np.ndarray:
        n = min(n, self.frames - self.at)
        got, have = [self.left], len(self.left)
        try:
            while have < n:
                block = next(self.blocks, None)
                if block is None:
                    break
                got.append(block)
                have += len(block)
        except self._error as e:
            raise ValueError(f"The file is damaged ({e.strerror}).") from None
        x = np.concatenate(got)
        out, self.left = x[:max(0, n)], x[max(0, n):]
        self.at += len(out)
        return out.astype(np.int32, copy=False)

    def close(self) -> None:
        self.box.close()
