"""The shared queue and transport. One of these drives the engine process;
every connected phone, browser and desktop client sees the same state."""

from __future__ import annotations

import itertools
import json
import logging
import random
import subprocess
import sys
import threading
import time

from . import alsa, effects
from .db import Database
from .reserve import give_back
from .speakers import Speakers
from .stream import FORMATS

log = logging.getLogger("liner.player")
LOOKAHEAD = 3
CONFIG = ("id", "kind", "card_index", "allow_conversion", "dop")


def usual_format(device: str) -> str:
    """Lossless for a computer, small for a phone, unless someone chose otherwise."""
    return "opus-192" if device.endswith("|browser") else FORMATS[0]


class Player:
    def __init__(self, db: Database, notify=lambda **k: None, on_track=lambda track_id: None):
        self.db, self.notify, self.on_track = db, notify, on_track
        self.lock = threading.RLock()
        self._ids = itertools.count(int(time.time() * 1000))
        self.queue: list[dict] = []  # {"qid", "track_id", "order"}
        self.index = -1
        self.state = "stopped"       # stopped | playing | paused
        self.repeat = "off"          # off | all | one
        self.shuffle = False
        self.position = 0.0
        self.position_at = 0.0
        self.stream: dict | None = None
        self.notice: dict | None = None
        self.ended = False
        self._loaded = False         # the engine holds the current track
        self._counted = None
        self._saved_at = 0.0
        self._engine: subprocess.Popen | None = None
        self._closing = False
        self._volume: int | None = None
        self._sent_queue: list[str] | None = None
        self._effects: dict | None = None
        self._missed = False         # a command did not reach the other computer
        self.speakers = Speakers(self._on_event, self._speaker_back, self._speaker_gone)
        self._restore()
        self._spawn()

    # -- engine process ----------------------------------------------------

    def _spawn(self):
        self._engine = subprocess.Popen(
            [sys.executable, "-m", "liner.engine"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, bufsize=1)
        threading.Thread(target=self._read_events, args=(self._engine,), daemon=True).start()
        if not self._speaker():
            self._send_device()

    def _speaker(self) -> str | None:
        """The other computer that is playing, or None when it is this one. See speakers.py."""
        return (self.db.get("output") or {}).get("speaker")

    def _send(self, cmd: str, **kw):
        """To whichever engine is in use."""
        if ref := self._speaker():
            if not self.speakers.send(ref, {"cmd": cmd, **kw}):
                self._missed = True
        else:
            self._send_here(cmd, **kw)

    def _send_here(self, cmd: str, **kw):
        try:
            self._engine.stdin.write(json.dumps({"cmd": cmd, **kw}) + "\n")
            self._engine.stdin.flush()
        except (BrokenPipeError, ValueError, OSError):
            log.warning("engine is not accepting commands")

    def _read_events(self, proc):
        for line in proc.stdout:
            try:
                self._on_event(json.loads(line))
            except Exception:
                log.exception("engine event %s", line.strip())
        if self._closing:
            return
        log.error("audio engine exited with %s; restarting", proc.wait())
        time.sleep(1)
        out = self.db.get("output") or {}
        if out.get("card_index") is not None:
            try:
                give_back(out["card_index"])
            except Exception:  # no session bus
                pass
        with self.lock:
            if self._speaker():  # playing elsewhere; only start a fresh one
                return self._spawn()
            self._loaded = False
            if self.state == "playing":
                self.state = "paused"
                self._say("device", "The audio engine restarted. Press play to continue.")
            self._spawn()
            self._changed()

    def _on_event(self, e: dict, speaker: str | None = None):
        with self.lock:
            if speaker != self._speaker():
                return  # the last words of an output that is no longer used
            kind = e["event"]
            if kind == "position":
                if e["token"] == self._qid():
                    self._at(e["position"])
                    self._count_play()
                    if time.monotonic() - self._saved_at > 10:
                        self._save()
                return
            if kind == "track":
                i = self._find(e["token"])
                if i is None:
                    return
                if i != self.index or e["position"] < 1:
                    self._counted = None
                self.index, self.ended = i, False
                self._at(e["position"])
                self.stream = {"source": e["source"], "output": e["output"]}
                if self.notice and self.notice["kind"] != "decode":
                    self.notice = None
                self._feed()
                self._background(self.on_track, self.queue[i]["track_id"])
            elif kind == "paused":
                self._at(e["position"])
            elif kind == "resumed":
                self._at(self.position)
            elif kind == "ended":
                self.state, self.ended, self._loaded = "stopped", True, False
                self._at(0.0)
            elif kind == "error":
                self._on_error(e)
            elif kind == "xrun":
                log.warning("buffer underrun (%s so far)", e["count"])
                return
            else:
                return
            self._changed()

    def _on_error(self, e: dict):
        i = self._find(e.get("token"))
        track = i is not None and self.db.one(
            "SELECT title FROM tracks WHERE id=?", self.queue[i]["track_id"])
        name = track["title"] if track else None
        if e["kind"] == "decode":
            self._say("decode", f"Skipped “{name}”. {e['message']}" if name else e["message"])
        elif e["kind"] in ("unsupported", "device"):
            if i is not None:
                self.index = i
            self.state, self._loaded = "paused", False
            self._say(e["kind"], e["message"])
        else:
            log.error("engine: %s", e["message"])

    @staticmethod
    def _background(fn, *args):
        threading.Thread(target=fn, args=args, daemon=True).start()

    def close(self):
        with self.lock:
            self._closing = True
            self._save()
            self._send("stop") if self._speaker() else None
            self._send_here("quit")
        try:
            self._engine.wait(5)
        except subprocess.TimeoutExpired:
            self._engine.kill()

    # -- helpers, lock held ------------------------------------------------

    def _qid(self):
        return self.queue[self.index]["qid"] if 0 <= self.index < len(self.queue) else None

    def _find(self, qid) -> int | None:
        return next((i for i, q in enumerate(self.queue) if q["qid"] == qid), None)

    def _at(self, position: float):
        self.position, self.position_at = position, time.monotonic()

    def _now(self) -> float:
        if self.state == "playing" and self._loaded and self.stream:
            return self.position + time.monotonic() - self.position_at
        return self.position

    def _say(self, kind: str, message: str):
        self.notice = {"kind": kind, "message": message, "id": next(self._ids)}

    def _count_play(self):
        qid = self._qid()
        if self._counted == qid or not self.stream:
            return
        if self.position > min(30, self.stream["source"]["duration"] / 2):
            self._counted = qid
            with self.db.write() as c:
                c.execute("INSERT INTO plays VALUES (?,?)",
                          (self.queue[self.index]["track_id"], time.time()))

    def _item(self, q: dict) -> dict:
        if self._speaker():
            return {"token": q["qid"], "path": f"stream:{q['track_id']}"}
        path = self.db.value("SELECT path FROM tracks WHERE id=?", q["track_id"])
        return {"token": q["qid"], "path": path or ""}

    def _upcoming(self) -> list[dict]:
        if self.repeat == "one":
            return [self._item(self.queue[self.index])] * LOOKAHEAD
        rest = self.queue[self.index + 1:self.index + 1 + LOOKAHEAD]
        if self.repeat == "all" and len(rest) < LOOKAHEAD:
            wrap = itertools.cycle(self.queue)
            rest = rest + [next(wrap) for _ in range(LOOKAHEAD - len(rest))]
        return [self._item(q) for q in rest]

    def _feed(self):
        """Tell the engine what follows, so it can join tracks seamlessly."""
        if self._loaded and self._qid():
            self._send("upcoming", after=self._qid(), items=self._upcoming())

    def _start(self, position: float = 0.0):
        if not self._qid():
            return
        if not self.db.get("output"):
            self.state = "paused"
            self._say("no_output", "Choose where the music should play.")
            return
        ref = self._speaker()
        if ref and not self.speakers.connected(ref):
            self.state, self._loaded = "paused", False
            self._at(position)
            self._say("device", f"{self.db.get('output')['speaker_name']} is not connected. "
                                "Open Clanker's Liner Notes there, or choose another output.")
            return
        self.state, self.ended, self._loaded, self.stream = "playing", False, True, None
        self.notice = None
        self._at(position)
        self._send("play", item=self._item(self.queue[self.index]), position=position,
                   upcoming=self._upcoming())

    def _changed(self):
        self._save()
        snap = self.snapshot()
        # Long queues are only re-sent when they actually change.
        signature = [q["qid"] for q in self.queue]
        if signature == self._sent_queue:
            del snap["queue"]
        self._sent_queue = signature
        self.notify(player=snap)

    def _save(self):
        self._saved_at = time.monotonic()
        self.db.set("queue", {
            "items": self.queue, "index": self.index, "repeat": self.repeat,
            "shuffle": self.shuffle, "position": self._now(), "ended": self.ended})

    def _restore(self):
        s = self.db.get("queue")
        if not s:
            return
        self.queue, self.index = s["items"], s["index"]
        self.repeat, self.shuffle, self.ended = s["repeat"], s["shuffle"], s["ended"]
        self._at(s["position"])
        self.state = "paused" if self._qid() and not self.ended else "stopped"

    # -- what clients see --------------------------------------------------

    def snapshot(self) -> dict:
        with self.lock:
            q = self.queue
            ids = {x["track_id"] for x in q}
            info = {}
            ids_list = list(ids)
            for i in range(0, len(ids_list), 500):
                part = ids_list[i:i + 500]
                for r in self.db.all(
                    "SELECT t.id, t.title, t.artist, t.artist_id, t.album_id, t.duration, t.missing, "
                    "al.title AS album, al.cover, al.color FROM tracks t "
                    "LEFT JOIN albums al ON al.id=t.album_id "
                    f"WHERE t.id IN ({','.join('?' * len(part))})", *part):
                    info[r["id"]] = r
            return {
                "state": self.state, "index": self.index, "repeat": self.repeat,
                "shuffle": self.shuffle, "position": self._now(), "ended": self.ended,
                "stream": self.stream, "notice": self.notice,
                "output": (out := self.output()) and {**out, "effects": self.effects_possible()}, "volume": self._volume,
                "queue": [{"qid": x["qid"], **info[x["track_id"]]} for x in q
                          if x["track_id"] in info],
            }

    # -- transport ---------------------------------------------------------

    def play(self, track_ids: list[int], start: int = 0, shuffle: bool | None = None):
        if not track_ids:
            raise ValueError("There is nothing playable there.")
        with self.lock:
            if shuffle is not None:
                self.shuffle = shuffle
            self.queue = [{"qid": f"q{next(self._ids)}", "track_id": t, "order": i}
                          for i, t in enumerate(track_ids)]
            self.index = max(0, min(start, len(track_ids) - 1))
            if self.shuffle:
                if shuffle:  # "Shuffle play" begins anywhere
                    self.index = random.randrange(len(self.queue))
                self._shuffle_rest(everything=True)
            self._start()
            self._changed()

    def add(self, track_ids: list[int], play_next: bool = False):
        with self.lock:
            top = max((q["order"] for q in self.queue), default=-1) + 1
            new = [{"qid": f"q{next(self._ids)}", "track_id": t, "order": top + i}
                   for i, t in enumerate(track_ids)]
            at = self.index + 1 if play_next else len(self.queue)
            self.queue[at:at] = new
            if self.index < 0 and self.queue:
                self.index, self.state = 0, "paused"
                self._at(0.0)
            self._feed()
            self._changed()

    def toggle(self):
        self.pause() if self.state == "playing" else self.resume()

    def pause(self):
        with self.lock:
            if self.state == "playing":
                self._at(self._now())
                self.state = "paused"
                self._send("pause")
                self._changed()

    def resume(self):
        with self.lock:
            if self.state == "playing" or not self.queue:
                return
            if self.ended:
                self.index = self.index + 1 if self.index + 1 < len(self.queue) else 0
                self._start()
            elif self._loaded:
                self.state = "playing"
                self._at(self.position)
                self._send("resume")
            else:
                self._start(self.position)
            self._changed()

    def next(self):
        with self.lock:
            if self.index + 1 < len(self.queue):
                self.index += 1
            elif self.repeat == "all" and self.queue:
                self.index = 0
            else:
                return self.stop()
            self._start()
            self._changed()

    def previous(self):
        with self.lock:
            if not self.queue:
                return
            if self._now() < 3 and self.index > 0:
                self.index -= 1
            self._start()
            self._changed()

    def stop(self):
        with self.lock:
            self._send("stop")
            self.state, self.ended, self._loaded = "stopped", bool(self.queue), False
            self.stream = None
            self._at(0.0)
            self._changed()

    def seek(self, position: float):
        with self.lock:
            if not self._qid():
                return
            self._at(max(0.0, position))
            if self._loaded:
                self._send("seek", position=self.position)
            self._changed()

    def jump(self, qid: str):
        with self.lock:
            i = self._find(qid)
            if i is not None:
                self.index = i
                self._start()
                self._changed()

    # -- queue editing -----------------------------------------------------

    def remove(self, qid: str):
        with self.lock:
            i = self._find(qid)
            if i is None:
                return
            current = i == self.index
            del self.queue[i]
            if i < self.index:
                self.index -= 1
            elif current:
                if self.index >= len(self.queue):
                    self.index = len(self.queue) - 1
                    self.stop()
                elif self.state == "playing":
                    self._start()
                else:
                    self._loaded, self.stream = False, None
                    self._send("stop")
                    self._at(0.0)
            self._feed()
            self._changed()

    def move(self, qid: str, to: int):
        with self.lock:
            i = self._find(qid)
            if i is None:
                return
            current = self._qid()
            q = self.queue.pop(i)
            self.queue.insert(max(0, min(to, len(self.queue))), q)
            self.index = self._find(current) if current else self.index
            for n, x in enumerate(self.queue):
                if not self.shuffle:
                    x["order"] = n
            self._feed()
            self._changed()

    def clear(self):
        """Empty the queue except for what is playing."""
        with self.lock:
            keep = self.state != "stopped" and self._qid()
            self.queue = [q for q in self.queue if q["qid"] == keep]
            self.index = 0 if self.queue else -1
            if not self.queue:
                self.stop()
            self._feed()
            self._changed()

    def set_repeat(self, mode: str):
        if mode not in ("off", "all", "one"):
            raise ValueError("Unknown repeat mode.")
        with self.lock:
            self.repeat = mode
            self._feed()
            self._changed()

    def set_shuffle(self, on: bool):
        with self.lock:
            self.shuffle = on
            current = self._qid()
            if on:
                self._shuffle_rest()
            else:
                self.queue.sort(key=lambda q: q["order"])
                self.index = self._find(current) if current else self.index
            self._feed()
            self._changed()

    def _shuffle_rest(self, everything=False):
        """Shuffle what has not played yet; on a fresh queue, everything else."""
        current = self.queue[self.index:self.index + 1]
        done = [] if everything else self.queue[:max(0, self.index)]
        rest = [q for q in self.queue if q not in done and q not in current]
        random.shuffle(rest)
        self.queue = done + current + rest
        self.index = len(done) if current else self.index

    # -- output ------------------------------------------------------------

    def output(self) -> dict | None:
        out = self.db.get("output")
        if not out:
            return None
        prefs = self.db.get("device_prefs", {}).get(out["id"], {})
        return {**out, "transport": prefs.get("transport") or usual_format(out["id"]),
                "allow_conversion": bool(prefs.get("allow_conversion")),
                "dop": bool(prefs.get("dop")),
                "volume_control": bool(prefs.get("volume_control"))}

    def _send_device(self):
        out = self.output()
        if out:
            self._send_effects()
            self._send("device", device=self.device_config(), preroll_ms=self.db.get("preroll_ms", 200))
            self._refresh_volume(out)

    def device_config(self) -> dict:
        """What an engine has to know about the chosen output."""
        out = self.output() or {}
        config = {k: out.get(k) for k in CONFIG}
        config["caps"] = self.db.get("device_caps", {}).get(out.get("id"))
        if self.effects_possible() and effects.active(self.effects()):
            config["dop"] = False  # DSD has to become PCM before anything can be done to it
        if out.get("speaker"):
            config.update(id=out["id"].split("|", 1)[1], transport=out["transport"])
        return config

    # -- effects -----------------------------------------------------------

    def effects(self) -> dict:
        """What the listener has set, whether or not the present output can do it."""
        if self._effects is None:
            self._effects = effects.clean(self.db.get("effects"))
        return self._effects

    def effects_possible(self) -> bool:
        """Whether the chosen output can run effects."""
        ref = self._speaker()
        return self.speakers.effects(ref) if ref else effects.available

    def _send_effects(self):
        if self.effects_possible():
            self._send("effects", effects=self.effects())

    def set_effects(self, given: dict) -> dict:
        with self.lock:
            was = effects.active(self.effects())
            self._effects = effects.clean(given)
            self.db.set("effects", self._effects)
            if was != effects.active(self._effects) and (self.output() or {}).get("dop"):
                self._send_device()
            else:
                self._send_effects()
            return self._effects

    # -- another computer --------------------------------------------------

    def _speaker_back(self, ref: str, same: bool):
        """A desktop app connected. `same`: its engine kept running since we last heard from it."""
        with self.lock:
            if ref != self._speaker():
                self.speakers.send(ref, {"cmd": "stop"})  # it may not know that it was replaced
                return
            goes_on = same and self._loaded and not self._missed
            self._missed = False
            if goes_on:
                self._feed()
                self._send("resume" if self.state == "playing" else "pause")
                return
            position, playing = self._now(), self.state == "playing"
            self._loaded, self.stream = False, None
            self._send("stop")
            self._send_device()
            self._at(position)
            if self.notice and self.notice["kind"] == "device":
                self.notice = None
            if playing:
                self._start(position)
            self._changed()

    def _speaker_gone(self, ref: str, name: str):
        with self.lock:
            if ref != self._speaker() or self.speakers.connected(ref):
                return
            self._at(self._now())
            was, self._loaded, self.stream = self.state, False, None
            if was == "playing":
                self.state = "paused"
                self._say("device", f"{name} is no longer connected, so the music is paused.")
            self._changed()

    def devices(self) -> list[dict]:
        out = self.db.get("output") or {}
        busy = out.get("id") if self._loaded else None
        known = self.db.get("device_caps", {})
        ref = out.get("speaker")
        devices = alsa.list_devices(skip_probe=None if ref else busy)
        in_use = (ref, busy.split("|", 1)[1]) if ref and busy else None
        for s, theirs in self.speakers.list(in_use):
            devices += [{**d, "id": f"{s.id}|{d['id']}", "speaker": s.id, "speaker_name": s.name} for d in theirs]
        if ref and not any(d["id"] == out["id"] for d in devices):
            devices.append({**out, "connected": False, "busy": False, "caps": None})
        prefs = self.db.get("device_prefs", {})
        for d in devices:
            if d["caps"]:
                known[d["id"]] = d["caps"]
            else:
                d["caps"] = known.get(d["id"])
            if d["id"] == busy:
                d["busy"] = False
            d["selected"] = d["id"] == out.get("id")
            p = prefs.get(d["id"], {})
            d["allow_conversion"] = bool(p.get("allow_conversion"))
            d["volume_control"] = bool(p.get("volume_control"))
            d["dop"] = bool(p.get("dop"))
            d["transport"] = p.get("transport") or usual_format(d["id"])
            d["can_dop"] = bool(d["kind"] == "hardware" and d["caps"] and d["caps"]["bits"] >= 24
                                and 176400 in d["caps"]["rates"])
            d["has_volume"] = d["kind"] == "hardware" and not d.get("speaker") and not any(
                w in d["name"] for w in ("HDMI", "Digital", "IEC958", "S/PDIF"))
        self.db.set("device_caps", known)
        return devices

    def select_output(self, device_id: str):
        d = next((d for d in self.devices() if d["id"] == device_id), None)
        if not d:
            raise ValueError("That output is no longer available.")
        with self.lock:
            position, moved = self._now(), d.get("speaker") != self._speaker()
            if moved:
                self._send("stop")
            self.db.set("output", {k: d[k] for k in (
                "id", "kind", "name", "card", "card_index", "has_volume", "speaker", "speaker_name") if k in d})
            if self.notice and self.notice["kind"] != "decode":
                self.notice = None
            self._missed = False
            self._send_device()
            if moved:  # carry on there from the same moment
                self._loaded, self.stream = False, None
                self._at(position)
                if self.state == "playing":
                    self._start(position)
            self._changed()

    def set_output_prefs(self, device_id: str, **prefs):
        if prefs.get("transport", FORMATS[0]) not in FORMATS:
            raise ValueError("Unknown stream format.")
        with self.lock:
            every = self.db.get("device_prefs", {})
            every.setdefault(device_id, {}).update(prefs)
            self.db.set("device_prefs", every)
            self._send_device()
            if prefs.get("allow_conversion") and self.notice and self.notice["kind"] == "unsupported":
                self._start(self.position)
            self._changed()

    def _refresh_volume(self, out: dict):
        self._volume = None
        if out.get("volume_control") and out.get("has_volume") and not out.get("speaker") and out["card_index"] is not None:
            try:
                m = alsa.Mixer(out["card_index"])
                self._volume = m.get()
                m.close()
            except alsa.AlsaError as e:
                log.info("no mixer: %s", e)

    def set_volume(self, percent: int):
        """Move the DAC's own hardware control. Samples are never scaled."""
        with self.lock:
            out = self.output()
            if not out or self._volume is None:
                raise ValueError("Volume control is off for this output.")
            m = alsa.Mixer(out["card_index"])
            try:
                m.set(percent)
                self._volume = m.get()
            finally:
                m.close()
            self._changed()
