"""Stand-ins for a Sonos player and a Chromecast. They fetch what they are told to play over
HTTP, like the real ones, and play it by the clock, `SPEED` times as fast."""

import http.server
import json
import re
import socket
import socketserver
import ssl
import struct
import subprocess
import threading
import time
import urllib.request
from html import unescape

import soundfile as sf

from liner.cast import pack_message, unpack_message


class Deck:
    """Plays one address after the other."""

    def __init__(self, tmp, speed=1.0):
        self.tmp, self.speed, self.queue, self.at, self.since, self.state = tmp, speed, [], 0.0, 0.0, "STOPPED"
        self.slow = 0.0  # seconds until sound comes out
        self.fetched, self.log, self.level, self.lock = [], [], 20, threading.RLock()

    def load(self, url):
        with urllib.request.urlopen(url) as r:
            data, kind = r.read(), r.headers["Content-Type"]
        p = self.tmp / f"song{len(self.fetched)}"
        p.write_bytes(data)
        i = sf.info(str(p))
        self.fetched.append({"url": url, "type": kind, "rate": i.samplerate, "path": str(p), "seconds": i.duration})
        return {"url": url, "seconds": i.duration}

    def now(self):
        with self.lock:
            if self.state == "PLAYING":
                t = max(self.since, time.monotonic())
                self.at += (t - self.since) * self.speed
                self.since = t
                while self.queue and self.at >= self.queue[0]["seconds"]:
                    self.at -= self.queue.pop(0)["seconds"]
                if not self.queue:
                    self.state, self.at = "STOPPED", 0.0
            return self.at

    def go(self, state):
        self.now()
        self.state, self.since = state, time.monotonic() + (self.slow if state == "PLAYING" else 0)


class FakeSonos:
    def __init__(self, tmp, speed=1.0, name="Kitchen", house=None):
        self.house = house if house is not None else []
        self.house.append(self)
        self.uid, self.name, self.leader = f"RINCON_{len(self.house)}", name, self
        self.deck = d = Deck(tmp, speed)
        me = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                action = self.headers["SOAPACTION"].strip('"').split("#")[1]
                arg = {k: unescape(v) for k, v in re.findall(r"<(\w+)>(.*?)</\1>", body, re.S)}
                with d.lock:
                    d.log.append((action, arg))
                    try:
                        out, code = me.do(action, arg), 200
                    except KeyError as e:
                        out, code = {"errorCode": e.args[0] if isinstance(e.args[0], int) else 701}, 500
                inner = "".join(f"<{k}>{str(v).replace('&', '&amp;').replace('<', '&lt;')}</{k}>" for k, v in out.items())
                data = (f'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><u:{action}Response xmlns:u="x">'
                        f"{inner}</u:{action}Response></s:Body></s:Envelope>").encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.host = f"127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def groups(self):
        out = ""
        for g in self.house:
            if g.leader is g:
                out += f'<ZoneGroup Coordinator="{g.uid}" ID="x">' + "".join(
                    f'<ZoneGroupMember UUID="{m.uid}" ZoneName="{m.name}" Location="http://{m.host}/xml/device_description.xml"/>'
                    for m in self.house if m.leader is g) + (
                    f'<ZoneGroupMember UUID="{g.uid}b" ZoneName="{g.name}" Invisible="1" Location="http://127.0.0.1:9/x"/></ZoneGroup>')
        return f"<ZoneGroupState><ZoneGroups>{out}</ZoneGroups></ZoneGroupState>"

    def do(self, action, a):
        d = self.deck
        if action == "GetZoneGroupState":
            return {"ZoneGroupState": self.groups()}
        if action == "BecomeCoordinatorOfStandaloneGroup":
            if self.leader is self:  # another one of the group takes over
                left = [m for m in self.house if m.leader is self and m is not self]
                for m in left:
                    m.leader = left[0]
            self.leader = self
            d.queue, d.state = [], "STOPPED"
            return {}
        if action == "SetAVTransportURI" and a["CurrentURI"].startswith("x-rincon:"):
            to = next(m for m in self.house if m.uid == a["CurrentURI"][9:])
            if to.leader is not to:
                raise KeyError(800)
            self.leader = to
            return {}
        if self.leader is not self and action not in ("SetVolume", "GetVolume", "GetTransportInfo", "GetPositionInfo"):
            raise KeyError(800)
        if action == "SetAVTransportURI":
            assert "object.item.audioItem.musicTrack" in a["CurrentURIMetaData"]
            d.now()
            d.queue, d.at, d.state = [d.load(a["CurrentURI"])], 0.0, "STOPPED"
        elif action == "SetNextAVTransportURI":
            d.now()
            d.queue[1:] = [d.load(a["NextURI"])] if a["NextURI"] else []
        elif action == "Play":
            d.queue[0:1] or {}["nothing"]
            d.go("PLAYING")
        elif action == "Pause":
            d.go("PAUSED_PLAYBACK")
        elif action == "Stop":
            d.go("STOPPED")
        elif action == "Seek":
            h, m, s = map(int, a["Target"].split(":"))
            d.now()
            d.at = h * 3600 + m * 60 + s
        elif action == "GetTransportInfo":
            d.now()
            return {"CurrentTransportState": d.state}
        elif action == "GetPositionInfo":
            t = int(d.now())
            return {"TrackURI": d.queue[0]["url"] if d.queue else "", "RelTime": f"{t // 3600}:{t // 60 % 60:02}:{t % 60:02}"}
        elif action == "SetVolume":
            d.level = int(a["DesiredVolume"])
        elif action == "GetVolume":
            return {"CurrentVolume": d.level}
        return {}

    def close(self):
        self.server.shutdown()


class FakeChromecast:
    def __init__(self, tmp, speed=1.0):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{tmp}/k", "-out", f"{tmp}/c", "-days", "2",
                        "-subj", "/CN=fake"], check=True, capture_output=True)
        self.deck, self.app, self.items, self.n = Deck(tmp, speed), None, [], 0
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(f"{tmp}/c", f"{tmp}/k")
        me = self

        class H(socketserver.BaseRequestHandler):
            def handle(self):
                s = tls.wrap_socket(self.request, server_side=True)

                def exactly(n):
                    out = b""
                    while len(out) < n:
                        if not (p := s.recv(n - len(out))):
                            raise ConnectionError
                        out += p
                    return out
                try:
                    s.sendall(pack_message("receiver-0", "sender-0", "urn:x-cast:com.google.cast.tp.heartbeat", '{"type":"PING"}'))
                    while True:
                        m = unpack_message(exactly(struct.unpack(">I", exactly(4))[0]))
                        with me.deck.lock:
                            reply = me.do(m[3], m[4].rsplit(".", 1)[1], json.loads(m[6]))
                        if reply:
                            s.sendall(pack_message(m[3], "sender-0", m[4], json.dumps(reply)))
                except (OSError, ConnectionError):
                    pass
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.host = f"127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def do(self, target, space, m):
        d, n = self.deck, m.get("requestId")
        d.log.append((m["type"], m))
        if space == "receiver":
            if m["type"] == "LAUNCH":
                assert m["appId"] == "CC1AD845"
                self.app = "web-1"
            if m["type"] == "SET_VOLUME":
                d.level = round(m["volume"]["level"] * 100)
            apps = [{"appId": "CC1AD845", "transportId": self.app}] if self.app else []
            return {"type": "RECEIVER_STATUS", "requestId": n, "status": {"applications": apps, "volume": {"level": d.level / 100}}}
        if space != "media":
            return None
        assert target == self.app
        if m["type"] == "QUEUE_LOAD":
            d.queue, d.at, self.items = [], m["currentTime"], []
            self.add(m["items"])
            d.go("PLAYING")
        elif m["type"] != "GET_STATUS":
            assert m["mediaSessionId"] == 7
            if m["type"] == "QUEUE_INSERT":
                self.add(m["items"])
            elif m["type"] == "QUEUE_REMOVE":
                gone = {i["media"]["contentId"] for i in self.items if i["itemId"] in m["itemIds"]}
                self.items = [i for i in self.items if i["itemId"] not in m["itemIds"]]
                d.queue = [q for q in d.queue if q["url"] not in gone]
            elif m["type"] == "SEEK":
                d.now()
                d.at = m["currentTime"]
            else:
                d.go({"PAUSE": "PAUSED", "PLAY": "PLAYING", "STOP": "STOPPED"}[m["type"]])
        t = d.now()
        current = next((i["itemId"] for i in self.items if d.queue and i["media"]["contentId"] == d.queue[0]["url"]), None)
        return {"type": "MEDIA_STATUS", "requestId": n, "status": [{
            "mediaSessionId": 7, "playerState": {"STOPPED": "IDLE"}.get(d.state, d.state), "currentTime": t, "currentItemId": current,
            "items": [i for i in self.items if current is None or i["itemId"] >= current]}]}

    def add(self, items):
        for i in items:
            self.n += 1
            self.items.append({"itemId": self.n, "media": i["media"]})
            self.deck.queue.append(self.deck.load(i["media"]["contentId"]))

    def close(self):
        self.server.shutdown()
