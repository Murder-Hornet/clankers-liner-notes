"""Links to support artists, and songwriters in "How it was made"."""

import asyncio
import json
import threading
import time

import pytest
from test_server import app, music, song  # noqa: F401

from liner import support
from liner.connections import making
from liner.enrich import Enricher


def rel(kind, url, ended=False):
    return {"type": kind, "url": {"resource": url}, "ended": ended}


HOME = """<a href="#">Shop</a><a href="/">Home</a><a href="https://itunes.apple.com/x">iTunes Store</a>
<a href="https://www.amazon.com/band">Store</a><a href="https://shop.label.test.com/band/products/red-shirt">Red shirt</a>
<a href="https://shop.label.test.com/band"><img alt="Merch"></a><a href="javascript:alert(1)">Store</a>
<a href="https://ko-fi.com/band">Buy us a coffee</a><a href="https://www.patreon.com">Patreon</a><a href="/stores">Stores near you</a>"""


def test_links_in_order_and_without_retailers():
    got = support.find([rel("official homepage", "https://band.test.com/"), rel("bandcamp", "https://band.bandcamp.com/"),
                        rel("purchase for mail-order", "https://www.amazon.com/-/e/1"), rel("crowdfunding", "https://www.kickstarter.com/profile/band"),
                        rel("patronage", "https://www.patreon.com/old", ended=True)], lambda url: (HOME, url))
    assert [(x["kind"], x["url"]) for x in got] == [
        ("patronage", "https://ko-fi.com/band"), ("store", "https://shop.label.test.com/band"), ("bandcamp", "https://band.bandcamp.com/"),
        ("crowdfunding", "https://www.kickstarter.com/profile/band"), ("site", "https://band.test.com/")]


def test_a_shop_on_the_same_site_and_a_site_that_does_not_answer():
    page = '<a href="/tour">Tour</a><a href="/collections/all">Official Merchandise</a>'
    r = [rel("official homepage", "http://band.test.com")]
    assert [x["url"] for x in support.find(r, lambda u: (page, u))] == ["http://band.test.com/collections/all", "http://band.test.com"]
    assert [x["kind"] for x in support.find(r, lambda u: None)] == ["site"]
    assert support.find([], lambda u: 1 / 0) == []


@pytest.mark.parametrize("url", ["javascript:alert(1)", "file:///etc/passwd", "https://user@evil.com/", "https://a.com/\"x", "ftp://a.com", "https://localhost/", None, 5])
def test_only_ordinary_web_addresses(url):
    assert not support.valid(url)


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://192.168.1.1/", "http://10.0.0.1/", "http://[::1]/", "http://169.254.169.254/", "http://1.1.1.1:22/", "http://localhost:80/"])
def test_never_reads_the_home_network(url, monkeypatch):
    monkeypatch.setattr(support.socket, "create_connection", lambda *a, **k: pytest.fail("connected"))
    assert support.read_page(url) is None


def test_looked_up_when_asked_for_and_own_link_first(app, monkeypatch):  # noqa: F811
    from aiohttp.test_utils import TestClient, TestServer
    aid = app.db.value("SELECT id FROM artists WHERE name='Alpha'")
    app.db.set("online", True)
    monkeypatch.setattr(app.enricher, "start", lambda: None)
    asked = []
    monkeypatch.setattr(app.enricher, "want_links", asked.append)
    X = {"X-Liner": "1"}

    async def go():
        async with TestClient(TestServer(app.build())) as c:
            async def get():
                return await (await c.get(f"/api/artists/{aid}/support")).json()
            assert (await get())["links"] == [] and asked == [aid]
            with app.db.write() as w:  # an import could hold anything
                w.execute("UPDATE artists SET links_at=1, links=? WHERE id=?", (json.dumps([
                    {"kind": "site", "name": "x", "url": "javascript:alert(1)"}, {"kind": "site", "name": "Official website", "url": "https://a.com/"}]), aid))
            assert [x["url"] for x in (await get())["links"]] == ["https://a.com/"]
            assert (await c.post(f"/api/artists/{aid}/support", json={"url": "patreon.com/alpha"}, headers=X)).status == 200
            assert [(x["kind"], x["name"]) for x in (await get())["links"]] == [("own", "Patreon"), ("site", "Official website")]
            assert (await c.post(f"/api/artists/{aid}/support", json={"url": "javascript:x"}, headers=X)).status == 400
            assert (await c.post(f"/api/artists/{aid}/support", json={"url": ""}, headers=X)).status == 200
            assert len((await get())["links"]) == 1
    asyncio.run(go())


def test_lookup_saves_links(app, monkeypatch):  # noqa: F811
    aid = app.db.value("SELECT id FROM artists WHERE name='Alpha'")
    e, told = Enricher(app.db, app.art, lambda **k: told.append(k)), []
    e.web.mb = lambda path, **k: {"artists": [{"id": "m", "name": "Alpha", "score": 100}]} if path == "artist" else {
        "relations": [rel("patronage", "https://www.patreon.com/alpha")]}
    e._do_links(aid)
    assert json.loads(app.db.value("SELECT links FROM artists WHERE id=?", aid))[0]["name"] == "Patreon"
    assert told == [{"enriched": {"kind": "support", "id": aid}}]


def test_links_do_not_wait_for_the_album_being_looked_up(app, monkeypatch):  # noqa: F811
    from liner.enrich import Offline
    aid, tries = app.db.value("SELECT id FROM artists WHERE name='Alpha'"), []
    app.db.set("online", True)
    e, done = Enricher(app.db, app.art), threading.Event()
    monkeypatch.setattr(e._stop, "wait", lambda s: False)

    def look(ref):
        tries.append(ref)
        if len(tries) == 1:
            raise Offline("busy")
        done.set()
    e._do_links = look
    e.want_links(aid)  # the main loop is not even running
    assert done.wait(5) and tries == [aid, aid]
    for _ in range(100):
        if not e._links_wanted:
            break
        time.sleep(0.02)
    assert not e._links_wanted


def test_songwriters_in_how_it_was_made(app):  # noqa: F811
    t = app.db.value("SELECT id FROM tracks WHERE title='One'")
    assert making(app.db, t)["writer"] == []
    with app.db.write() as c:
        c.execute("UPDATE tracks SET composer='Pat Doe, Sam Roe; Pat Doe' WHERE id=?", (t,))
        c.execute("INSERT INTO who (id, kind, name, mbid) VALUES (7, 'person', 'Pat Doe', 'x')")
        c.execute("INSERT INTO album_who (album_id, who_id, kind, role) SELECT album_id, 7, 'performer', 'guitar' FROM tracks WHERE id=?", (t,))
    assert making(app.db, t)["writer"] == [{"person": "Pat Doe", "id": 7, "known": True}, {"person": "Sam Roe", "id": None, "known": False}]
    with app.db.write() as c:  # MusicBrainz knows better than the tag
        c.execute("INSERT INTO works (mbid, title, writers) VALUES ('w', 'One', '[\"Kim Poe\"]')")
        c.execute("UPDATE tracks SET work_id='w' WHERE id=?", (t,))
    assert [w["person"] for w in making(app.db, t)["writer"]] == ["Kim Poe"]
