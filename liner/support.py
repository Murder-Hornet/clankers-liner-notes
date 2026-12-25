"""Where a listener can support an artist directly: Patreon and the like, the artist's own shop,
Bandcamp, or else the official website.

MusicBrainz knows most of these, but rarely the shop, so the front page of the official website
is searched for a link to it. Big retailers are left out: little of what is spent there arrives."""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from . import __version__

UA = f"liner-notes/{__version__} (self-hosted music player)"
ORDER = ("own", "patronage", "store", "bandcamp", "crowdfunding", "site")
_PATRONS = {"patreon.com": "Patreon", "ko-fi.com": "Ko-fi", "buymeacoffee.com": "Buy Me a Coffee", "liberapay.com": "Liberapay",
            "opencollective.com": "Open Collective", "memberful.com": "Memberful"}
_FUNDS = {"kickstarter.com": "Kickstarter", "indiegogo.com": "Indiegogo", "gofundme.com": "GoFundMe", "pledgemusic.com": None}
# Not the artist's own shop, whatever the link says.
_OTHERS = re.compile(r"(^|\.)(apple|itunes|google|amazon|amzn|spotify|microsoft|facebook|instagram|youtube|youtu|tiktok|twitter|x|"
                     r"deezer|tidal|qobuz|walmart|target|ebay|cdjapan|hmv|bandsintown|songkick|ticketmaster)\.[a-z.]{2,6}$")
_SHOP = re.compile(r"\b(merch(andise)?|(web|online )?(shop|store))\b", re.I)
_NOT_SHOP = re.compile(r"\b(app|play|book|find a|itunes|google|record) (store|shop)|stores\b", re.I)


def host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def valid(url) -> bool:
    if not isinstance(url, str) or len(url) > 400 or re.search(r"[\s\x00-\x1f<>\"\\]", url):
        return False
    try:
        u = urlsplit(url)
        return u.scheme in ("http", "https") and "." in (u.hostname or "") and not u.username and (u.port or 443) > 0
    except ValueError:
        return False


def _under(name: str, sites: dict) -> str | None:
    return next((s for s in sites if name == s or name.endswith("." + s)), None)


def describe(url: str, kind: str | None = None) -> dict | None:
    """What a link is, judged by where it leads."""
    if not valid(url):
        return None
    name = host(url)
    if site := _under(name, _PATRONS):
        return {"kind": "patronage", "name": _PATRONS[site], "url": url}
    if site := _under(name, _FUNDS):
        return {"kind": "crowdfunding", "name": _FUNDS[site], "url": url} if _FUNDS[site] else None
    if name.endswith(".bandcamp.com"):
        return {"kind": "bandcamp", "name": "Bandcamp", "url": url}
    if kind == "store":
        return None if _OTHERS.search(name) else {"kind": "store", "name": "Official store", "url": url}
    return {"kind": "site", "name": "Official website", "url": url} if kind == "site" else None


def from_musicbrainz(relations: list[dict]) -> list[dict]:
    live = [(r["type"], r["url"]["resource"]) for r in relations if r.get("url") and not r.get("ended")]
    sites = [u for t, u in live if t == "official homepage"]
    out = [describe(u, "site") for u in sites]
    for t, u in live:
        if t in ("patronage", "crowdfunding", "bandcamp"):
            out.append(describe(u))
        elif t == "purchase for mail-order" and any(_same_site(u, s) for s in sites):
            out.append(describe(u, "store"))
    return [x for x in out if x]


def _same_site(a: str, b: str) -> bool:
    x, y = host(a), host(b)
    return x == y or x.endswith("." + y) or y.endswith("." + x)


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[list[str]] = []
        self.open = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self.open = [a["href"].strip(), " ".join(filter(None, (a.get("aria-label"), a.get("title")))) + " "]
            self.links.append(self.open)
        elif tag == "img" and self.open and a.get("alt"):
            self.open[1] += a["alt"] + " "

    def handle_endtag(self, tag):
        if tag == "a":
            self.open = None

    def handle_data(self, data):
        if self.open:
            self.open[1] += data


def from_homepage(html: str, base: str) -> list[dict]:
    """Links to a shop or a patronage site on an artist's front page."""
    p = _Links()
    p.feed(html)
    patrons, shops = [], []
    for i, (href, text) in enumerate(p.links):
        try:
            url = urljoin(base, href).split("#")[0]
        except ValueError:
            continue
        if not valid(url) or url.rstrip("/") == base.split("#")[0].rstrip("/"):
            continue
        found, text = describe(url), " ".join(text.split())
        if found and urlsplit(url).path.strip("/"):
            patrons.append(found)
            continue
        if found and found["kind"] == "bandcamp":
            patrons.append(found)
        name, first = host(url), urlsplit(url).path.strip("/").split("/")[0].lower()
        said = len(text) <= 40 and _SHOP.search(text) and not _NOT_SHOP.search(text)
        named = re.match(r"(shop|store|merch)\b", name) or re.search(r"(store|shop|merch)\.[a-z.]{2,6}$", name)
        placed = first in ("shop", "store", "merch", "merchandise") and _same_site(url, base)
        if (said or named or placed) and (shop := describe(url, "store")) and shop["kind"] == "store":
            deep = urlsplit(url).path.count("/") > 2  # a single product rather than the shop
            shops.append((-(2 * bool(said) + 2 * bool(named) + bool(placed) - 2 * deep), i, shop))
    return patrons + [s for *_, s in sorted(shops, key=lambda s: s[:2])[:1]]


def merge(*groups: list[dict]) -> list[dict]:
    """The best link of each sort and site, most direct support first."""
    out: dict[tuple, dict] = {}
    for x in (x for g in groups for x in g):
        out.setdefault((x["kind"], x["name"]), x)
    return sorted(out.values(), key=lambda x: ORDER.index(x["kind"]))


def shown(artist: dict) -> list[dict]:
    """The links to offer for an artist's row, checked again since they may come from an import."""
    links = [x for x in json.loads(artist["links"] or "[]") if isinstance(x, dict) and valid(x.get("url")) and x.get("kind") in ORDER]
    if valid(artist["own_link"]):
        own = describe(artist["own_link"]) or {"name": host(artist["own_link"]), "url": artist["own_link"]}
        links = [{**own, "kind": "own"}, *(x for x in links if x["url"] != own["url"])]
    return [{"kind": x["kind"], "name": str(x.get("name") or host(x["url"])), "url": x["url"], "host": host(x["url"])} for x in links]


# -- reading a website that a stranger may have entered in MusicBrainz -------------
# Only ordinary public web servers: never this computer or anything on the home network.

def _connect(address, timeout=None):
    name, port = address
    problem = OSError("no address")
    if port not in (80, 443):
        raise OSError("not a web server")
    found = [x[4][0] for x in socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)]
    for ip in map(ipaddress.ip_address, found):
        if not ip.is_global or ip.is_multicast or getattr(ip, "ipv4_mapped", None):
            raise OSError("not a public address")
    for ip in sorted(found, key=lambda x: ":" in x)[:4]:  # connect to what was checked, not to the name again
        try:
            return socket.create_connection((ip, port), timeout)
        except OSError as e:
            problem = e
    raise problem


class _Http(http.client.HTTPConnection):
    def connect(self):
        self.sock = _connect((self.host, self.port), self.timeout)


class _Https(http.client.HTTPSConnection):
    def connect(self):
        self.sock = ssl.create_default_context().wrap_socket(_connect((self.host, self.port), self.timeout), server_hostname=self.host)


class _HttpHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_Http, req)


class _HttpsHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_Https, req)


def read_page(url: str) -> tuple[str, str] | None:
    """The page and its final address, or None if it cannot be read."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _HttpHandler, _HttpsHandler)
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"}), timeout=10) as r:
            if "html" not in r.headers.get("Content-Type", ""):
                return None
            return r.read(2_000_000).decode(r.headers.get_content_charset() or "utf-8", "replace"), r.url
    except (OSError, ValueError, LookupError, http.client.HTTPException):
        return None


def find(relations: list[dict], read=read_page) -> list[dict]:
    known = from_musicbrainz(relations)
    site = next((x["url"] for x in known if x["kind"] == "site"), None)
    page = site and read(site)
    return merge(known, from_homepage(*page) if page else [])
