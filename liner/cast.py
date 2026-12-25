"""Sonos players and Chromecasts as outputs.

To the player each of these is one more engine: it takes the same commands and reports the same
events. The speaker fetches every song from this server as an ordinary FLAC or MP3 file and
decodes it itself, so bit-perfect output is not possible. Several Sonos players are joined to a group
of their own kind and are then exactly together. Beside anything else a speaker is started at the
right moment, which is roughly together: how long each takes to make a sound cannot be known.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import math
import queue
import re
import select
import socket
import ssl
import struct
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from html import escape

log = logging.getLogger("liner.cast")
GAP = 1.0  # seconds between songs of different sample rates when others play along, as in sync.py


def ref_of(uid: str) -> str:
    return hashlib.sha256(f"speaker {uid}".encode()).hexdigest()[:16]


def split(host: str, port: int) -> tuple[str, int]:
    name, _, given = host.partition(":")
    return name, int(given or port)


class NetworkSpeaker:
    """What Sonos and Chromecast have in common. All talking to the device happens in one thread."""

    MOST = 48000          # highest sample rate
    effects = sync = headless = False
    version = None
    SLOW = 0.3            # seconds it usually takes from being told to play until it does
    volume = True
    kind = ""

    def __init__(self, about: dict, on_event, song):
        """`song(track id, format, this)` prepares a song and tells its address and details."""
        self.id, self.name, self.host, self.uid = about["ref"], about["name"], about["host"], about["uid"]
        self.on_event, self.song = on_event, song
        self.devices = [{"id": self.kind, "kind": "network", "name": about.get("model") or self.TITLE, "card": self.TITLE,
                         "card_index": None, "connected": True, "busy": False, "caps": None}]
        self.commands: queue.Queue = queue.Queue()
        self.transport = "flac"
        self.playing: dict | None = None  # the song it is on
        self.next: dict | None = None     # the song it was told about
        self.rest: list[dict] = []
        self.state, self.level, self.count, self.quiet_until = "stopped", None, 0, 0.0
        self.closed = False
        self.following = False            # another speaker leads, and this one only has a volume
        self.group: list[str] = []        # those that follow this one
        self.trim, self.due, self.gaps = 0.0, None, False  # when playing beside others: see cmd_play
        self.later: tuple | None = None   # what follows a song that this speaker has yet to reach
        threading.Thread(target=self._run, name=f"speaker {self.name}", daemon=True).start()

    # -- to be provided ------------------------------------------------------
    # start(song, position, at), follow(song or None), pause(), resume(), seek(position), stop(),
    # set_level(percent), look() -> {"state", "url", "position", "level"}, hang_up()

    def send(self, message: dict):
        self.commands.put(message)

    def close(self):
        self.closed = True
        self.commands.put({"cmd": "stop"})

    def emit(self, event: str, **more):
        try:
            self.on_event({"event": event, **more}, self.id)
        except Exception:
            log.exception("event from %s", self.name)

    def _run(self):
        failures = 0
        while True:
            try:
                m = self.commands.get(timeout=self._patience())
            except queue.Empty:
                m = None
            if m and m["cmd"] == "volume":  # a slider sends many; only the last one counts
                while not self.commands.empty() and self.commands.queue[0]["cmd"] == "volume":
                    m = self.commands.get()
            try:
                if m:
                    if act := getattr(self, f"cmd_{m.pop('cmd')}", None):
                        act(**m)
                elif self.state != "stopped" or self.level is not None:
                    self._watch()
                failures = 0
            except (OSError, ValueError, KeyError, ET.ParseError, http.client.HTTPException) as e:
                log.info("%s: %r", self.name, e)
                self.hang_up()
                failures += 1
                if self.state != "stopped" and (m or failures >= 5):
                    self.state, self.playing, self.next = "stopped", None, None
                    why = str(e) if isinstance(e, Refused) else "It is not answering. Check that it is switched on and on this network."
                    self.emit("error", kind="device", token=None, message=f"{self.name}: {why}")
            if self.closed and self.commands.empty():
                return self.hang_up()

    def _patience(self) -> float:
        if self.state == "stopped":
            return 1 if self.following else 10
        if left := self._until_gap():
            return max(0.02, min(1, left))
        return 1

    def _until_gap(self) -> float | None:
        """Seconds until a song that cannot follow without a gap has to be started."""
        if self.state != "playing" or self.due is None or self.next or not self.rest or not self._apart(self.rest[0]):
            return None
        return self.due + self.playing["about"]["duration"] - time.monotonic() or 0.001

    def _apart(self, item: dict) -> bool:
        return self.gaps and item.get("shape") != self.playing["item"].get("shape")

    def _hold(self, at: float | None) -> bool:
        """Wait for the moment to start. False if something else was asked for meanwhile."""
        while at is not None and time.monotonic() < at:
            if any(m["cmd"] in ("play", "stop", "join") for m in list(self.commands.queue)):
                return False
            time.sleep(0.01)
        return True

    # -- commands ------------------------------------------------------------

    def cmd_device(self, device: dict, **_):
        self.trim = device.get("trim_ms", 0) / 1000
        new = device.get("transport") or "flac"
        changed, self.transport = new != self.transport, new
        self._level(self.look()["level"])
        if changed and self.state == "playing" and self.playing and self.due is None:
            self.cmd_play(self.playing["item"], self.look()["position"], self.rest)

    def _level(self, level):
        if level is not None and level != self.level and time.monotonic() > self.quiet_until:
            self.level = level
            self.emit("volume", percent=level)

    def _prepare(self, item: dict) -> dict:
        self.count += 1  # the same song twice in a row still gets two addresses
        s = self.song(int(item["path"].removeprefix("stream:")), self.transport, self)
        return {**s, "url": f"{s['url']}?n={self.count}", "item": item}

    def cmd_play(self, item: dict, position: float = 0.0, upcoming=(), at: float | None = None, group=(), gaps=False, **_):
        """`at` is the moment, by this server's clock, when `position` should be heard beside
        others. `group` are speakers of the same make that will follow this one."""
        self.following, self.group, self.gaps, self.later = False, list(group), gaps, None
        self.due = None if at is None else at - position
        self.state, self.rest, self.next = "playing", list(upcoming), None
        for i, x in enumerate([item, *upcoming]):
            try:
                song = self._prepare(x)
                break
            except (ValueError, FileNotFoundError) as e:
                self.emit("error", kind="decode", token=x["token"], message=str(e))
        else:
            self.state = "stopped"
            return self.emit("ended")
        self.rest = [item, *upcoming][i + 1:]
        position = position if i == 0 else 0.0
        if at is not None:
            if i:
                self.due = at
            at -= self.trim + self.SLOW
            if (late := time.monotonic() - at) > 0.3:
                position, at = position + late, None
        self.playing = song
        if self.start(song, position, at) is False:
            return
        self._told(position)
        self._line_up()

    def _told(self, position):
        i = self.playing["about"]
        self.emit("track", token=self.playing["item"]["token"], position=position, source=i,
                  output={"rate": i["rate"], "bits": i["bits"], "channels": i["channels"], "exact": False,
                          "converted": False, "shared": True, "network": self.TITLE})

    def _line_up(self):
        """Tell the speaker about the next song, so that it can join it without a gap."""
        want = self.rest[0] if self.rest and not self._apart(self.rest[0]) else None
        if (self.next and self.next["item"]) == want:
            return
        self.next = None
        while want and self.rest:
            if self._apart(self.rest[0]):
                break
            try:
                self.next = self._prepare(self.rest[0])
                break
            except (ValueError, FileNotFoundError):
                self.rest.pop(0)
        self.follow(self.next)

    def cmd_upcoming(self, after: str, items: list, **_):
        """What follows a song. Beside others, this speaker may be a moment behind or ahead."""
        if not self.playing or self.state == "stopped":
            return
        now, tokens = self.playing["item"]["token"], [x["token"] for x in items]
        if now == after:
            self.rest = list(items)
            self._line_up()
        elif now in tokens:
            self.rest = list(items[tokens.index(now) + 1:])
            self._line_up()
        else:
            self.later = (after, items)

    def cmd_due(self, token: str, due: float, **_):
        """When the player that leads began this song. Set off again if this one is far from it."""
        if self.playing and self.due is not None and self.playing["item"]["token"] == token:
            if abs(due - self.due) > 0.4 and self.state == "playing":
                at = time.monotonic() + 1.5
                self.cmd_play(self.playing["item"], at - due, self.rest, at=at, group=self.group, gaps=self.gaps)
            else:
                self.due = due

    def cmd_join(self, leader: str, **_):
        """Follow another speaker of the same make, which takes all commands but the volume."""
        self.following, self.state, self.playing, self.next, self.due = True, "stopped", None, None, None
        self.join(leader)

    def cmd_pause(self, **_):
        if self.state == "playing":
            at = self.look()["position"]
            self.pause()
            self.state = "paused"
            self.emit("paused", position=at)

    def cmd_resume(self, **_):
        if self.state == "paused":
            self.resume()
            self.state = "playing"
            self.emit("resumed")

    def cmd_seek(self, position: float, **_):
        if self.playing and self.state != "stopped":
            self.seek(max(0.0, min(position, self.playing["about"]["duration"] - 1)))

    def cmd_stop(self, **_):
        self.due = None
        if self.following:
            self.following = False
            self.leave()
        elif self.playing:
            self.state, self.playing, self.next = "stopped", None, None
            self.stop()
        self.level = None  # no more need to watch it
        self.hang_up()

    def cmd_volume(self, percent: int | None = None, **_):
        if percent is not None:
            self.set_level(percent)
            self.level, self.quiet_until = percent, time.monotonic() + 2

    def _watch(self):
        now = self.look()
        self._level(now["level"])
        if self.state == "stopped" or not self.playing:
            return
        if self.next and now["url"] == self.next["url"]:
            if self.due is not None:
                self.due += self.playing["about"]["duration"]
            self.playing, self.next, self.rest = self.next, None, self.rest[1:]
            self._told(now["position"])  # the answer to this brings the next songs
            if self.later and self.later[0] == self.playing["item"]["token"]:
                later, self.later = self.later, None
                self.cmd_upcoming(*later)
            return
        elif now["url"] and now["url"] != self.playing["url"] and now["state"] == "playing":
            self.state, self.playing, self.next = "stopped", None, None
            return self.emit("error", kind="device", token=None, message=f"Something else was started on {self.name}.")
        if now["state"] == "stopped" or (self._until_gap() or 1) < 0:
            if self.due is not None and (self.next or self.rest):
                item = (self.next or {}).get("item") or self.rest[0]
                due = self.due + self.playing["about"]["duration"] + (GAP if self._apart(item) else 0)
                rest, self.next = self.rest[1:], None
                return self.cmd_play(item, 0.0, rest, at=max(due, time.monotonic()), group=self.group, gaps=self.gaps)
            if self.next:  # it did not carry on by itself
                item, self.next = self.next["item"], None
                return self.cmd_play(item, 0.0, self.rest[1:])
            self.state, self.playing = "stopped", None
            return self.emit("ended")
        if now["state"] in ("playing", "paused") and now["state"] != self.state:
            self.state = now["state"]
            self.emit("outside", state=self.state, position=now["position"])
        self.emit("position", token=self.playing["item"]["token"], position=now["position"])


class Refused(ValueError):
    """The device answered, and said no. The text is for the user."""


# -- Sonos -------------------------------------------------------------------


class Sonos(NetworkSpeaker):
    TITLE, kind, MOST, PORT = "Sonos", "sonos", 48000, 1400
    MP3 = True
    _WHERE = {"AVTransport": "/MediaRenderer/AVTransport/Control", "RenderingControl": "/MediaRenderer/RenderingControl/Control",
              "ZoneGroupTopology": "/ZoneGroupTopology/Control"}

    @classmethod
    def call(cls, host: str, service: str, action: str, **args) -> dict:
        urn = f"urn:schemas-upnp-org:service:{service}:1"
        body = (f'<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                f's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:{action} xmlns:u="{urn}">'
                + "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in args.items())
                + f"</u:{action}></s:Body></s:Envelope>").encode()
        c = http.client.HTTPConnection(*split(host, cls.PORT), timeout=5)
        try:
            c.request("POST", cls._WHERE[service], body, {"Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{urn}#{action}"'})
            r = c.getresponse()
            text = r.read(4 << 20)
        finally:
            c.close()
        if r.status != 200:
            code = re.search(rb"<errorCode>(\d+)", text)
            raise Refused(f"Sonos refused this (error {code[1].decode() if code else r.status}).")
        return {e.tag: e.text or "" for e in ET.fromstring(text).iter() if "}" not in e.tag}

    @classmethod
    def groups(cls, host: str) -> list[list[dict]]:
        """Every group of players, the leader first."""
        state = cls.call(host, "ZoneGroupTopology", "GetZoneGroupState")["ZoneGroupState"]
        out = []
        for g in ET.fromstring(state).iter("ZoneGroup"):
            members = []
            for m in g.iter("ZoneGroupMember"):
                if m.get("Invisible") != "1":  # the second of a stereo pair, for example
                    u = re.match(r"https?://([^/]+)", m.get("Location", ""))
                    members.append({"uid": m.get("UUID"), "name": m.get("ZoneName"), "host": u and u[1]})
            members.sort(key=lambda m: m["uid"] != g.get("Coordinator"))
            if members:
                out.append(members)
        return out

    @classmethod
    def ask(cls, host: str) -> list[dict]:
        """All Sonos players in the household of the one at `host`."""
        found = []
        for g in cls.groups(host):
            for m in g:
                if m["host"]:
                    found.append({"type": cls.kind, "ref": ref_of(m["uid"]), "uid": m["uid"], "name": m["name"], "host": m["host"]})
        return found

    def _transport(self, action, **args):
        return self.call(self.host, "AVTransport", action, InstanceID=0, **args)

    def _about(self, s) -> str:
        i = s["info"]
        return ('<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
                'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/"><item id="-1" parentID="-1" restricted="true">'
                f"<dc:title>{escape(i['title'] or '')}</dc:title><dc:creator>{escape(i['artist'] or '')}</dc:creator>"
                f"<upnp:album>{escape(i['album'] or '')}</upnp:album>"
                + (f"<upnp:albumArtURI>{escape(s['cover'])}</upnp:albumArtURI>" if s["cover"] else "")
                + '<upnp:class>object.item.audioItem.musicTrack</upnp:class>'
                f'<res protocolInfo="http-get:*:{s["type"]}:*">{escape(s["url"])}</res></item></DIDL-Lite>')

    def _mine(self) -> list[dict]:
        """The group this player is in, the leader first."""
        return next((g for g in self.groups(self.host) if any(m["uid"] == self.uid for m in g)), [])

    def leave(self):
        self._transport("BecomeCoordinatorOfStandaloneGroup")

    def join(self, leader):
        for wait in (0.2, 0.4, 0.8, 1.5, 2.0, 0):  # the leader may still be leaving a group of its own
            groups = self.groups(self.host)
            group = next((g for g in groups if g[0]["uid"] == leader), None)
            if group and any(m["uid"] == self.uid for m in group):
                return
            if group:
                self._transport("SetAVTransportURI", CurrentURI=f"x-rincon:{leader}", CurrentURIMetaData="")
                return
            time.sleep(wait)
        raise Refused("It could not join the other Sonos players.")

    def start(self, song, position, at=None):
        """Only the chosen players play: whoever else is in this one's group is let go."""
        group = self._mine()
        if group and group[0]["uid"] != self.uid:
            self.leave()
            time.sleep(0.2)
        else:
            for m in group[1:]:
                if m["uid"] not in self.group and m["host"]:
                    self.call(m["host"], "AVTransport", "BecomeCoordinatorOfStandaloneGroup", InstanceID=0)
        self._transport("SetAVTransportURI", CurrentURI=song["url"], CurrentURIMetaData=self._about(song))
        if at is not None and position % 1:  # it can only seek to whole seconds
            at, position = at + math.ceil(position) - position, math.ceil(position)
        if not self._hold(at):
            return False
        self._transport("Play", Speed=1)
        if position > 1:
            self.seek(position)

    def follow(self, song):
        self._transport("SetNextAVTransportURI", NextURI=song["url"] if song else "", NextURIMetaData=self._about(song) if song else "")

    def pause(self):
        self._transport("Pause")

    def resume(self):
        self._transport("Play", Speed=1)

    def seek(self, position):
        t = int(position)
        self._transport("Seek", Unit="REL_TIME", Target=f"{t // 3600}:{t // 60 % 60:02}:{t % 60:02}")

    def stop(self):
        self._transport("Stop")

    def set_level(self, percent):
        self.call(self.host, "RenderingControl", "SetVolume", InstanceID=0, Channel="Master", DesiredVolume=percent)

    def look(self):
        state = self._transport("GetTransportInfo")["CurrentTransportState"]
        at = self._transport("GetPositionInfo")
        t = re.fullmatch(r"(\d+):(\d+):(\d+)", at.get("RelTime", ""))
        level = self.call(self.host, "RenderingControl", "GetVolume", InstanceID=0, Channel="Master")["CurrentVolume"]
        return {"state": {"PLAYING": "playing", "PAUSED_PLAYBACK": "paused", "STOPPED": "stopped"}.get(state, "busy"),
                "url": at.get("TrackURI"), "position": sum(int(x) * y for x, y in zip(t.groups(), (3600, 60, 1))) if t else 0.0,
                "level": int(level)}

    def hang_up(self):
        pass  # every question is a connection of its own


# -- Chromecast --------------------------------------------------------------


def _varint(n: int) -> bytes:
    out = b""
    while n > 127:
        out += bytes([n & 127 | 128])
        n >>= 7
    return out + bytes([n])


def pack_message(source: str, target: str, space: str, payload: str) -> bytes:
    """A CastMessage, in protocol buffer form, behind its length."""
    m = b"\x08\x00"
    for field, text in ((2, source), (3, target), (4, space)):
        m += bytes([field << 3 | 2]) + _varint(len(text.encode())) + text.encode()
    m += b"\x28\x00\x32" + _varint(len(payload.encode())) + payload.encode()
    return struct.pack(">I", len(m)) + m


def unpack_message(m: bytes) -> dict:
    """Field number to value; only the kinds of fields that a CastMessage has."""
    out, i = {}, 0

    def number():
        nonlocal i
        n = shift = 0
        while True:
            b = m[i]
            i += 1
            n |= (b & 127) << shift
            shift += 7
            if b < 128:
                return n
    try:
        while i < len(m):
            key = number()
            if key & 7 == 0:
                out[key >> 3] = number()
            elif key & 7 == 2:
                n = number()
                if i + n > len(m):
                    raise IndexError
                out[key >> 3] = m[i:i + n].decode("utf-8", "replace")
                i += n
            else:
                raise ValueError("The Chromecast sent something unexpected.")
    except IndexError:
        raise ValueError("The Chromecast sent something unexpected.") from None
    return out


class Channel:
    """The connection to a Chromecast."""

    CONNECTION, HEARTBEAT, RECEIVER, MEDIA = (f"urn:x-cast:com.google.cast.{x}" for x in
                                              ("tp.connection", "tp.heartbeat", "receiver", "media"))

    def __init__(self, host: str, timeout=5):
        tls = ssl.create_default_context()
        tls.check_hostname, tls.verify_mode = False, ssl.CERT_NONE  # they all sign their own
        self.s = tls.wrap_socket(socket.create_connection(split(host, 8009), timeout))
        self.s.settimeout(timeout)
        self.n, self.app, self.buffer, self.heard = 0, None, b"", time.monotonic()
        self.volume, self.media = None, None
        self.say("receiver-0", self.CONNECTION, {"type": "CONNECT"})

    def say(self, target, space, message):
        self.s.sendall(pack_message("sender-0", target, space, json.dumps(message)))

    def _read(self, wait: float) -> dict | None:
        """The next message, or None if there is none within `wait` seconds."""
        end = time.monotonic() + wait
        while True:
            if len(self.buffer) >= 4:
                n = struct.unpack(">I", self.buffer[:4])[0]
                if n > 1 << 20:
                    raise ValueError("The Chromecast sent something unexpected.")
                if len(self.buffer) >= 4 + n:
                    raw, self.buffer = self.buffer[4:4 + n], self.buffer[4 + n:]
                    return unpack_message(raw)
            left = end - time.monotonic()
            if not self.s.pending() and not select.select([self.s], [], [], max(0, left))[0]:
                return None
            try:
                data = self.s.recv(65536)
            except ssl.SSLWantReadError:
                continue
            if not data:
                raise ConnectionError("The connection was closed.")
            self.buffer += data

    def listen(self, wait: float = 0.0, until=lambda m: False) -> dict | None:
        end = time.monotonic() + wait
        while (raw := self._read(max(0.0, end - time.monotonic()))) is not None:
            self.heard = time.monotonic()
            try:
                m = json.loads(raw.get(6, "{}"))
            except ValueError:
                continue
            space = raw.get(4)
            if space == self.HEARTBEAT and m.get("type") == "PING":
                self.say(raw.get(2, "receiver-0"), self.HEARTBEAT, {"type": "PONG"})
            elif space == self.CONNECTION and m.get("type") == "CLOSE" and raw.get(2) == self.app:
                self.app = self.media = None
            elif m.get("type") == "RECEIVER_STATUS":
                status = m.get("status", {})
                self.volume = status.get("volume", self.volume)
                self.apps = status.get("applications", [])
                if self.app and not any(a.get("transportId") == self.app for a in self.apps):
                    self.app = self.media = None
            elif m.get("type") == "MEDIA_STATUS" and raw.get(2) == self.app:
                for s in m.get("status", []):
                    self.media = {**(self.media or {}), **s}
            if until(m):
                return m
        return None

    def ask(self, target, space, message, wait=8.0) -> dict:
        self.n += 1
        n = self.n
        self.say(target, space, {**message, "requestId": n})
        m = self.listen(wait, lambda m: m.get("requestId") == n)
        if m is None:
            raise OSError("No answer.")
        if m.get("type") in ("LOAD_FAILED", "LAUNCH_ERROR", "INVALID_REQUEST", "INVALID_PLAYER_STATE", "LOAD_CANCELLED"):
            raise Refused(f"The Chromecast refused this ({m.get('reason') or m['type']}).")
        return m

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


class Chromecast(NetworkSpeaker):
    TITLE, kind, MOST, PORT = "Chromecast", "chromecast", 96000, 8009
    MP3 = False
    APP = "CC1AD845"  # Google's own media player, which every Chromecast has
    link: Channel | None = None
    ours = False
    SLOW = 0.8

    @classmethod
    def ask(cls, host: str) -> list[dict]:
        link = Channel(host, 3)
        try:
            link.ask("receiver-0", Channel.RECEIVER, {"type": "GET_STATUS"}, 3)
        finally:
            link.close()
        name, about = split(host, cls.PORT)[0], {}
        try:
            c = http.client.HTTPConnection(name, 8008, timeout=3)
            c.request("GET", "/setup/eureka_info?params=name,device_info")
            about = json.loads(c.getresponse().read(65536))
            c.close()
        except (OSError, ValueError, http.client.HTTPException):
            pass
        uid = about.get("ssdp_udn") or (about.get("device_info") or {}).get("ssdp_udn") or host
        return [{"type": cls.kind, "ref": ref_of(uid), "uid": uid, "host": host,
                 "name": str(about.get("name") or f"Chromecast at {name}"), "model": (about.get("device_info") or {}).get("model_name")}]

    def _connect(self) -> Channel:
        if not self.link:
            self.link = Channel(self.host)
            self.link.ask("receiver-0", Channel.RECEIVER, {"type": "GET_STATUS"})
        return self.link

    def _player(self) -> Channel:
        """Our media player on the device, started if need be."""
        c = self._connect()
        c.listen()
        if not c.app or not self.ours:
            c.ask("receiver-0", Channel.RECEIVER, {"type": "LAUNCH", "appId": self.APP}, 20)
            app = next((a for a in c.apps if a.get("appId") == self.APP), None)
            end = time.monotonic() + 15
            while not (app and app.get("transportId")) and time.monotonic() < end:
                c.listen(1, lambda m: m.get("type") == "RECEIVER_STATUS")
                app = next((a for a in c.apps if a.get("appId") == self.APP), None)
            if not app:
                raise Refused("The Chromecast did not start its media player.")
            c.app, c.media, self.ours = app["transportId"], None, True
            c.say(c.app, Channel.CONNECTION, {"type": "CONNECT"})
        return c

    def _item(self, song, **more) -> dict:
        i = song["info"]
        meta = {"metadataType": 3, "title": i["title"], "artist": i["artist"], "albumName": i["album"]}
        if song["cover"]:
            meta["images"] = [{"url": song["cover"]}]
        return {"media": {"contentId": song["url"], "contentType": song["type"], "streamType": "BUFFERED",
                          "duration": song["about"]["duration"], "metadata": meta}, "autoplay": True, "preloadTime": 20, **more}

    def _media(self, message, **more):
        c = self._player()
        if not c.media or "mediaSessionId" not in c.media:
            raise Refused("The Chromecast is no longer playing this.")
        return c.ask(c.app, Channel.MEDIA, {"type": message, "mediaSessionId": c.media["mediaSessionId"], **more})

    def start(self, song, position, at=None):
        c = self._player()
        if not self._hold(at):
            return False
        c.media = None
        c.ask(c.app, Channel.MEDIA, {"type": "QUEUE_LOAD", "items": [self._item(song, startTime=position)], "startIndex": 0,
                                     "repeatMode": "REPEAT_OFF", "currentTime": position}, 20)
        self.items = {}

    def _find(self, url) -> int | None:
        return next((i["itemId"] for i in (self.link.media or {}).get("items", [])
                     if (i.get("media") or {}).get("contentId") == url), None)

    def follow(self, song):
        self._look()
        current = self.link.media.get("currentItemId")
        later = [i["itemId"] for i in self.link.media.get("items", []) if i["itemId"] > (current or 0)]
        if later:
            self._media("QUEUE_REMOVE", itemIds=later)
        if song:
            self._media("QUEUE_INSERT", items=[self._item(song)])

    def pause(self):
        self._media("PAUSE")

    def resume(self):
        self._media("PLAY")

    def seek(self, position):
        self._media("SEEK", currentTime=position)

    def stop(self):
        if self.link and self.link.app and self.ours:
            self._media("STOP")

    def set_level(self, percent):
        self._connect().ask("receiver-0", Channel.RECEIVER, {"type": "SET_VOLUME", "volume": {"level": percent / 100}})

    def _look(self):
        c = self._connect()
        c.listen()
        if c.app:
            c.ask(c.app, Channel.MEDIA, {"type": "GET_STATUS"})
        c.ask("receiver-0", Channel.RECEIVER, {"type": "GET_STATUS"})
        return c

    def look(self):
        c = self._look()
        m = c.media or {}
        item = next((i for i in m.get("items", []) if i.get("itemId") == m.get("currentItemId")), {})
        state = {"PLAYING": "playing", "PAUSED": "paused", "IDLE": "stopped"}.get(m.get("playerState"), "busy") if c.app else "stopped"
        level = (c.volume or {}).get("level")
        return {"state": state, "position": float(m.get("currentTime") or 0), "level": None if level is None else round(level * 100),
                "url": ((item.get("media") or m.get("media") or {}).get("contentId")) if state != "stopped" else None}

    def hang_up(self):
        self.ours = False
        if self.link:
            self.link.close()
            self.link = None


KINDS = {k.kind: k for k in (Sonos, Chromecast)}


class Network:
    """The speakers someone has added. Searching happens only when asked to."""

    def __init__(self, db, speakers, on_event, song):
        self.db, self.speakers, self.on_event, self.song = db, speakers, on_event, song
        for about in self.db.get("network_speakers", {}).values():
            self._add(about)

    def _add(self, about: dict):
        old = self.speakers.network.get(about["ref"])
        if old and (old.host, old.name) == (about["host"], about["name"]):
            return
        if old:  # it moved to another address
            old.host, old.name = about["host"], about["name"]
            old.commands.put({"cmd": "device", "device": {"transport": old.transport}})
            return
        self.speakers.network[about["ref"]] = KINDS[about["type"]](about, self.on_event, self.song)

    def find(self, hosts: list[str]) -> list[dict]:
        """Look at each address for a Sonos player or a Chromecast, and remember those there are."""
        def look(job):
            host, kind = job
            try:
                socket.create_connection(split(host, kind.PORT), 1.5).close()
                return kind.ask(host)
            except (OSError, ValueError, KeyError, ET.ParseError, http.client.HTTPException):
                return []
        with ThreadPoolExecutor(128) as crew:
            answers = list(crew.map(look, [(h, k) for h in hosts for k in KINDS.values()]))
        found = {a["ref"]: a for some in answers for a in some}
        known = {**self.db.get("network_speakers", {}), **found}
        self.db.set("network_speakers", known)
        for about in found.values():
            self._add(about)
        return sorted(found.values(), key=lambda a: a["name"].lower())

    def forget(self, ref: str):
        known = self.db.get("network_speakers", {})
        known.pop(ref, None)
        self.db.set("network_speakers", known)
        if s := self.speakers.network.pop(ref, None):
            s.close()
