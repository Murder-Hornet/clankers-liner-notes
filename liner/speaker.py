"""The audio engine on another computer, playing for the server.

The desktop app starts this (`python3 -m liner.speaker http://server:4680`) and passes commands
from the server and events back to it. Playback is the very same engine the server uses; only
the samples come over the network. The server may choose only among this computer's own outputs.
"""

from __future__ import annotations

import re
import sys
import threading

from . import alsa, effects, engine, sync
from .stream import FORMATS, RemoteSource


class Speaker(engine.Engine):
    @property
    def BUFFER(self) -> int:
        """Seconds to hold, to ride out a weak network. Compressed audio is for the weakest ones."""
        return 90 if str((self.device or {}).get("transport")).startswith("opus") else 30

    def __init__(self, emit, server: str):
        super().__init__(emit)
        self.server, self.known = server, set()
        self.clock = sync.Clock(server)

    def open(self, seg):
        m = re.fullmatch(r"stream:(\d+)", seg.path)
        if not m:
            raise ValueError("Not a song on the server.")
        kind = (self.device or {}).get("transport")
        return RemoteSource(self.server, int(m[1]), kind if kind in FORMATS else FORMATS[0], seg.start,
                            lambda: seg.cancelled or self.quit, (self.device or {}).get("ref"))

    def cmd_devices(self, skip: str | None = None, **_):
        """List this computer's outputs, without keeping other commands waiting."""
        def work():
            found = alsa.list_devices(skip_probe=skip)
            self.known = {d["id"] for d in found}
            self.emit(event="devices", devices=found, effects=effects.available, sync=True, volume=True)
        threading.Thread(target=work, daemon=True).start()

    def cmd_device(self, device: dict, preroll_ms: int = 200, **_):
        if device.get("id") not in self.known or device.get("kind") not in ("hardware", "shared"):
            return self.emit(event="error", kind="device", token=None, message="That output is no longer available.")
        if "trim_ms" in device:  # about to play in step with others
            self.clock()
        super().cmd_device(device, max(0, min(2000, int(preroll_ms))))


if __name__ == "__main__":
    engine.main(lambda emit: Speaker(emit, sys.argv[1]))
