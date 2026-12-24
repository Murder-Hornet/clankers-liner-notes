"""Volume on a network-connected Yamaha AV receiver.

Speaks Yamaha's XML remote control protocol, the one behind the receiver's own
web page: http://<receiver>/YamahaRemoteControl/ctrl. It covers the models from
before MusicCast, such as the RX-A840. The music itself is never touched.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import re
import socket
import subprocess
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET

from .db import Database

log = logging.getLogger("liner.receiver")

LOWEST, HIGHEST = -80.5, 16.5  # what the main zone accepts, in dB
DEFAULT_LIMIT = -20.0
MAX_STEP = 3.0
TIMEOUT = 3
_LOCAL_NAMES = (".local", ".lan", ".home", ".internal", ".home.arpa", ".localdomain")


class Unreachable(ValueError):
    pass


def clean_address(text: str) -> str:
    """A home-network IP address or name. Never a URL to somewhere else."""
    host = text.strip().lower()
    host = re.sub(r"^http://", "", host).rstrip("/")
    name, _, port = host.partition(":")
    try:
        ip = ipaddress.ip_address(name)
        ok = ip.version == 4 and ip.is_private and not ip.is_unspecified
    except ValueError:
        ok = bool(re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", name)) and not re.fullmatch(
            r"[\d.]+", name) and ("." not in name or name.endswith(_LOCAL_NAMES))
    if not ok or (port and not (port.isdigit() and 0 < int(port) < 65536)):
        raise ValueError("Enter the receiver’s address on your network, such as 192.168.1.40.")
    return host


def half(db: float) -> float:
    """The receiver moves in half-decibel steps."""
    return round(db * 2) / 2


class Yamaha:
    """One receiver. Every call opens a short connection of its own."""

    def __init__(self, host: str):
        self.host = host

    def _ask(self, cmd: str, body: str) -> ET.Element:
        data = f'<?xml version="1.0" encoding="utf-8"?><YAMAHA_AV cmd="{cmd}">{body}</YAMAHA_AV>'
        conn = http.client.HTTPConnection(self.host, timeout=TIMEOUT)
        try:
            conn.request("POST", "/YamahaRemoteControl/ctrl", data.encode(),
                         {"Content-Type": "text/xml; charset=UTF-8"})
            r = conn.getresponse()
            raw = r.read(1 << 17)
        except (OSError, http.client.HTTPException) as e:
            raise Unreachable("The receiver is not answering. Check that it is on and that its "
                              "address has not changed.") from e
        finally:
            conn.close()
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            root = None
        if r.status != 200 or root is None or root.tag != "YAMAHA_AV":
            raise Unreachable("Something answered at that address, but it is not a Yamaha "
                              "receiver Clanker's Liner Notes can control.")
        if root.get("RC") != "0":
            raise ValueError("The receiver refused the command. It may be in standby.")
        return root

    def status(self) -> dict:
        root = self._ask("GET", "<Main_Zone><Basic_Status>GetParam</Basic_Status></Main_Zone>")
        lvl = root.find(".//Volume/Lvl")
        try:
            volume = int(lvl.findtext("Val")) / 10 ** int(lvl.findtext("Exp") or 1)
        except (AttributeError, TypeError, ValueError):
            volume = None
        return {"on": root.findtext(".//Power_Control/Power") == "On", "volume": volume,
                "muted": (root.findtext(".//Volume/Mute") or "Off") != "Off"}

    def model(self) -> str:
        try:
            root = self._ask("GET", "<System><Config>GetParam</Config></System>")
        except Unreachable:
            raise
        except ValueError:
            return "receiver"
        return root.findtext(".//Model_Name") or "receiver"

    def set_volume(self, db: float):
        self._ask("PUT", f"<Main_Zone><Volume><Lvl><Val>{int(half(db) * 10)}</Val><Exp>1</Exp>"
                         "<Unit>dB</Unit></Lvl></Volume></Main_Zone>")

    def set_mute(self, on: bool):
        self._ask("PUT", f"<Main_Zone><Volume><Mute>{'On' if on else 'Off'}</Mute></Volume></Main_Zone>")


class Receiver:
    """The configured receiver, its last known state, and the rules for changing it."""

    POLL = 3  # seconds; only while someone has Clanker's Liner Notes open
    SEARCH = (30, 120)  # seconds between automatic searches: at first, and at most

    def __init__(self, db: Database, notify=lambda **k: None, watched=lambda: True, search=None):
        self.db, self.notify, self.watched = db, notify, watched
        self.search = search or find
        self._gap, self._next_search, self._misses = self.SEARCH[0], 0.0, 0
        self.lock = threading.RLock()
        self._state: dict = {}
        self._aim: tuple[float, float] | None = None  # (dB, when) of our last change
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._poll, daemon=True).start()

    def stop(self):
        self._stop.set()

    def _poll(self):
        while not self._stop.wait(self.POLL):
            try:
                self.tick()
            except Exception:
                log.exception("receiver check failed")

    def tick(self):
        """Follow the receiver, and look for it when there is none or it has gone."""
        if not self.watched():
            self._gap, self._next_search = self.SEARCH[0], 0.0  # look at once when Clanker's Liner Notes is opened
            return
        cfg = self.db.get("receiver")
        if cfg:
            self._misses = 0 if self.refresh()["online"] else self._misses + 1
            if self._misses < 2:
                return
        if self.auto and time.monotonic() >= self._next_search:
            self._adopt(cfg, self.search())
            self._next_search = time.monotonic() + self._gap
            self._gap = min(self._gap * 2, self.SEARCH[1])

    @property
    def auto(self) -> bool:
        return self.db.get("receiver_auto", True)

    def _adopt(self, before: dict | None, found: list[dict]):
        """Use the only receiver found. With several there is no telling which one is meant."""
        if len(found) != 1:
            return
        with self.lock:
            if not self.auto or self.db.get("receiver") != before:
                return  # someone changed the setting during the search
            try:
                now = self.configure(found[0]["host"])
            except ValueError as e:
                log.info("found a receiver at %s, but could not connect: %s", found[0]["host"], e)
                return
            log.info("connected to %s at %s", now["name"], now["host"])

    def snapshot(self) -> dict | None:
        cfg = self.db.get("receiver")
        if not cfg:
            return None
        return {"host": cfg["host"], "name": cfg["name"], "limit": cfg["limit"], "online": False,
                "on": False, "volume": None, "muted": False, **self._state}

    def _update(self, **state):
        before = self.snapshot()
        self._state.update(state)
        if (now := self.snapshot()) != before:
            self.notify(receiver=now)

    def _unit(self) -> Yamaha:
        cfg = self.db.get("receiver")
        if not cfg:
            raise ValueError("No receiver is set up. Add one in Settings.")
        return Yamaha(cfg["host"])

    def refresh(self) -> dict | None:
        with self.lock:
            try:
                self._update(online=True, **self._unit().status())
            except ValueError:
                self._update(online=False)
        return self.snapshot()

    def _ready(self) -> tuple[Yamaha, dict]:
        """Read before writing: someone may have used the knob or the remote."""
        unit = self._unit()
        try:
            now = unit.status()
        except ValueError:
            self._update(online=False)
            raise
        self._update(online=True, **now)
        if not now["on"]:
            raise ValueError("The receiver is in standby.")
        return unit, now

    def step(self, db: float) -> dict:
        """Move by a few decibels, never upwards past the limit."""
        db = max(-MAX_STEP, min(MAX_STEP, half(float(db))))
        with self.lock:
            unit, now = self._ready()
            volume = now["volume"]
            if self._aim and time.monotonic() - self._aim[1] < 1:
                volume = self._aim[0]  # it can report the old level for a moment
            if volume is None:
                raise ValueError("The receiver did not report its volume.")
            limit = self.db.get("receiver")["limit"]
            target = max(LOWEST, volume + db)
            if db > 0:
                if volume >= limit:
                    raise ValueError(f"That is the loudest Clanker's Liner Notes may go ({limit:g} dB). "
                                     "You can change the limit in Settings.")
                target = min(target, limit)
            unit.set_volume(target)
            self._aim = (target, time.monotonic())
            self._update(volume=target)
        return self.snapshot()

    def mute(self, on: bool) -> dict:
        with self.lock:
            unit, _ = self._ready()
            unit.set_mute(on)
            self._update(muted=on)
        return self.snapshot()

    def configure(self, host: str | None = None, limit: float | None = None) -> dict:
        with self.lock:
            cfg = self.db.get("receiver") or {"limit": DEFAULT_LIMIT}
            if limit is not None:
                limit = float(limit)
                if not LOWEST <= limit <= HIGHEST:
                    raise ValueError(f"The limit must be between {LOWEST:g} and {HIGHEST:g} dB.")
                cfg["limit"] = half(limit)
            if host is not None:
                unit = Yamaha(clean_address(host))
                status = unit.status()  # raises, so a wrong address is never saved
                name = f"Yamaha {unit.model()}"
                if limit is None and cfg.get("name", name) != name:
                    cfg["limit"] = DEFAULT_LIMIT  # a limit chosen for another model may be too loud
                cfg.update(host=unit.host, name=name)
                self.db.set("receiver_auto", True)
                self._misses = 0
                self._aim, self._state = None, {"online": True, **status}
            if "host" not in cfg:
                raise ValueError("Add a receiver first.")
            self.db.set("receiver", cfg)
            self.notify(receiver=self.snapshot())
        return self.snapshot()

    def forget(self):
        with self.lock:
            self.db.set("receiver", None)
            self.db.set("receiver_auto", False)  # or it would be back within seconds
            self._aim, self._state = None, {}
            self.notify(receiver=None)


def find() -> list[dict]:
    """Receivers on this network that Clanker's Liner Notes can control.

    A firewall on this computer usually drops the answers to a UPnP search, so
    this also tries every nearby address directly, which firewalls let through.
    """
    heard: list[dict] = []
    listener = threading.Thread(target=lambda: heard.extend(announced()), daemon=True)
    listener.start()
    found = {d["host"]: d for d in sweep(neighbours())}
    listener.join(10)
    for d in sweep([d["host"] for d in heard if d["host"] not in found]):
        found[d["host"]] = d
    return list(found.values())


def neighbours() -> list[str]:
    """The other addresses on this computer's own home network, at most 254."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # sends nothing; shows which address is in use
            mine = s.getsockname()[0]
        except OSError:
            return []
    prefix = 24
    try:
        out = subprocess.run(["ip", "-j", "-4", "addr"], capture_output=True, timeout=5).stdout
        prefix = next((a["prefixlen"] for link in json.loads(out) for a in link["addr_info"]
                       if a.get("local") == mine), 24)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    net = ipaddress.ip_network(f"{mine}/{max(24, prefix)}", strict=False)
    return [str(ip) for ip in net.hosts() if str(ip) != mine] if net.is_private else []


def sweep(hosts: list[str], wait: float = 1.5, limit: float = 12) -> list[dict]:
    """Ask each address whether it is a receiver. Only reads; most will not even answer."""
    todo, found = list(hosts), []

    def work():
        while True:
            try:
                host = todo.pop()
            except IndexError:
                return
            name, _, port = host.partition(":")
            try:
                socket.create_connection((name, int(port or 80)), wait).close()
                model = Yamaha(host).model()
            except (OSError, ValueError):
                continue
            found.append({"host": host, "model": model, "name": f"Yamaha {model}"})

    crew = [threading.Thread(target=work, daemon=True) for _ in range(min(128, len(todo)))]
    for t in crew:
        t.start()
    end = time.monotonic() + limit  # one stuck device must not hold up the rest
    for t in crew:
        t.join(max(0, end - time.monotonic()))
    return list(found)


def announced(timeout: float = 2.5) -> list[dict]:
    """Yamaha devices that answer a UPnP search."""
    ask = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 1\r\n"
           "ST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n\r\n").encode()
    found: dict[str, dict] = {}
    seen: set[str] = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        try:
            s.sendto(ask, ("239.255.255.250", 1900))
            s.sendto(ask, ("239.255.255.250", 1900))
        except OSError:
            return []
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            s.settimeout(left)
            try:
                data, (ip, _) = s.recvfrom(8192)
            except OSError:
                break
            m = re.search(rb"^location:\s*(\S+)", data, re.I | re.M)
            if not m or ip in seen:
                continue
            seen.add(ip)
            if d := describe(m[1].decode("latin-1"), ip):
                found[ip] = d
    return list(found.values())


def describe(location: str, ip: str) -> dict | None:
    """Name and model from a UPnP description, if it is a Yamaha at that same address."""
    try:
        url = urllib.parse.urlsplit(location)
        if url.scheme != "http" or url.hostname != ip or not ipaddress.ip_address(ip).is_private:
            return None
        conn = http.client.HTTPConnection(ip, url.port or 80, timeout=TIMEOUT)
        try:
            conn.request("GET", url.path or "/")
            root = ET.fromstring(conn.getresponse().read(1 << 17))
        finally:
            conn.close()
    except (OSError, ValueError, http.client.HTTPException, ET.ParseError):
        return None
    text = {el.tag.rsplit("}", 1)[-1]: (el.text or "").strip() for el in root.iter()}
    if "yamaha" not in text.get("manufacturer", "").lower():
        return None
    return {"host": ip, "model": text.get("modelName", ""), "name": text.get("friendlyName", "")}
