"""What one server looked up, carried to another."""

import asyncio
import io
import json
import shutil
import zipfile

import pytest
from aiohttp import ClientSession, web
from PIL import Image

from liner import transfer
from liner.connections import crew, who
from liner.server import App
from test_server import music, song  # noqa: F401


def picture(color):
    b = io.BytesIO()
    Image.new("RGB", (600, 600), color).save(b, "PNG")
    return b.getvalue()


def make(tmp_path, name, root):
    a = App(tmp_path / name, 0)
    a.db.set("online", False)
    a.scanner.add_root(str(root))
    a.scanner.scan()
    return a


@pytest.fixture
def two(tmp_path, music):
    """Server A knows everything about 'First' and one nameless album; B has the same music elsewhere."""
    for i in range(1, 6):
        song(music / "08 Rip" / f"Track{i:02d}.flac", "", "", seconds=2 + i / 3)
    shutil.copytree(music, tmp_path / "elsewhere/deeper")
    a, b = make(tmp_path, "a", music), make(tmp_path, "b", tmp_path / "elsewhere")
    cover, face = a.art.add(picture("red")), a.art.add(picture("blue"))
    with a.db.write() as c:
        first = c.execute("SELECT id FROM albums WHERE title='First'").fetchone()[0]
        c.execute("UPDATE albums SET enrich_state='done', enriched_at=5, about='Text', about_url='https://en.wikipedia.org/w', "
                  "recorded='1971', story='[]', cover=?, color='#abc', cover_source='online', identified='tags' WHERE id=?",
                  (cover[0], first))
        rip = c.execute("SELECT album_id FROM tracks WHERE path LIKE '%Track01%'").fetchone()[0]
        c.execute("UPDATE albums SET enrich_state='done', enriched_at=5, title='Real Name', norm='real name', identified='lengths' WHERE id=?", (rip,))
        c.execute("UPDATE tracks SET title='Real Song' WHERE path LIKE '%Track01%'")
        c.execute("UPDATE artists SET enrich_state='done', bio='Life', bio_url='https://x.y', image=?, mbid='m-a' WHERE name='Alpha'", (face[0],))
        t = c.execute("SELECT id FROM tracks WHERE album_id=? ORDER BY track", (first,)).fetchone()[0]
        c.execute("UPDATE tracks SET work_id='w' WHERE id=?", (t,))
        c.execute("INSERT INTO works (mbid,title,writers) VALUES ('w','One','[]')")
        c.execute("INSERT INTO credits VALUES (?,'m-g','Glyn','engineer','engineer')", (t,))
        c.execute("INSERT INTO who (id,kind,name,mbid,about,about_url,image,fetched_at) VALUES (70,'person','Glyn','m-g','Bio','https://z',?,9)", (face[0],))
        c.execute("INSERT INTO album_who VALUES (?,70,'engineer','engineer',1,'MusicBrainz')", (first,))
    yield a, b, tmp_path / "x.zip"
    a.player.close()
    b.player.close()


def test_everything_arrives_although_the_folders_differ(two):
    a, b, f = two
    assert transfer.export(a.db, a.art, f) == {"albums": 2, "artists": 1}
    assert b"elsewhere" not in f.read_bytes() and b"/music" not in f.read_bytes()
    got = transfer.load(b.db, b.art, f)
    assert (got["albums"], got["artists"], got["left"]) == (2, 1, 2)
    al = b.db.one("SELECT * FROM albums WHERE title='First'")
    assert (al["about"], al["recorded"], al["enrich_state"]) == ("Text", "1971", "done") and b.art.side(al["cover"]) == 600
    assert b.db.value("SELECT title FROM tracks WHERE path LIKE '%Track01%'") == "Real Song"
    assert b.db.value("SELECT count(*) FROM albums WHERE title='Real Name'") == 1
    assert b.db.value("SELECT bio FROM artists WHERE name='Alpha'") == "Life"
    g = crew(b.db, al["id"])[0]
    page = who(b.db, g["id"])
    assert (page["name"], page["about"], page["pending"]) == ("Glyn", "Bio", False) and b.art.side(page["image"]) == 600
    assert b.db.value("SELECT count(*) FROM credits") == 1 and b.db.value("SELECT count(*) FROM works") == 1
    again = transfer.load(b.db, b.art, f)
    assert (again["albums"], again["artists"]) == (0, 0)


def test_results_already_here_are_kept(two):
    a, b, f = two
    transfer.export(a.db, a.art, f)
    b.db.conn.execute("UPDATE albums SET enrich_state='done', about='Mine' WHERE title='First'")
    transfer.load(b.db, b.art, f)
    assert b.db.value("SELECT about FROM albums WHERE title='First'") == "Mine"


def test_retagged_files_match_by_length(two):
    a, b, f = two
    transfer.export(a.db, a.art, f)
    b.db.conn.execute("UPDATE tracks SET size=size+100")
    assert transfer.load(b.db, b.art, f)["albums"] == 2


def rewrite(f, change):
    with zipfile.ZipFile(f) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    data = json.loads(parts["metadata.json"])
    change(data, parts)
    parts["metadata.json"] = json.dumps(data)
    with zipfile.ZipFile(f, "w") as z:
        for n, x in parts.items():
            z.writestr(n, x)


def test_a_tampered_file_cannot_plant_links_or_files(two, tmp_path):
    a, b, f = two
    transfer.export(a.db, a.art, f)

    def change(data, parts):
        for al in data["albums"]:
            al["about_url"] = "javascript:alert(1)"
        parts["../evil"] = parts["art/../../evil"] = b"x"
        for n in [n for n in parts if n.startswith("art/") and ".." not in n]:
            parts[n] = b"not a picture"
    rewrite(f, change)
    assert transfer.load(b.db, b.art, f)["albums"] == 2
    assert b.db.value("SELECT about_url FROM albums WHERE title='First'") is None
    assert not list(tmp_path.rglob("evil"))


def test_other_files_are_refused(two, tmp_path):
    _, b, f = two
    for data in (b"hello", b""):
        f.write_bytes(data)
        with pytest.raises(ValueError):
            transfer.load(b.db, b.art, f)
    for inside in ("[]", '{"app":"other"}', '{"app":"clankers-liner-notes","format":1}', '{"app":"clankers-liner-notes","format":9}'):
        with zipfile.ZipFile(f, "w") as z:
            z.writestr("metadata.json", inside)
        with pytest.raises(ValueError):
            transfer.load(b.db, b.art, f)


def test_over_the_network(two):
    a, b, _ = two

    async def run():
        runners, urls = [], []
        for x in (a, b):
            r = web.AppRunner(x.build())
            await r.setup()
            site = web.TCPSite(r, "127.0.0.1", 0)
            await site.start()
            runners.append(r)
            urls.append(f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/api/metadata/")
        while b.scanner.status["running"] or a.scanner.status["running"]:
            await asyncio.sleep(0.05)
        async with ClientSession() as s:
            r = await s.get(urls[0] + "export")
            data = await r.read()
            assert r.status == 200 and data[:2] == b"PK" and ".zip" in r.headers["Content-Disposition"]
            assert (await s.post(urls[1] + "import", data=data, headers={"Content-Type": "text/plain"})).status == 415
            for _ in range(40):
                r = await s.post(urls[1] + "import", data=data, headers={"Content-Type": "application/zip"})
                if r.status == 200:
                    break
                await asyncio.sleep(0.1)
            assert (await r.json())["albums"] == 2
            assert (await s.post(urls[1] + "import", data=b"junk", headers={"Content-Type": "application/zip"})).status == 400
        for r in runners:
            await r.cleanup()
        assert not list(a.art.root.parent.glob("*.tmp")) and not list(b.art.root.parent.glob("*.tmp"))
    asyncio.run(run())
