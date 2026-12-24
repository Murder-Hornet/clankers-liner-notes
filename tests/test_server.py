"""Indexing, queue, playlists, connections and access rules, end to end."""

import asyncio
import json
import os
import shutil
import time

import numpy as np
import pytest
import soundfile as sf
from mutagen.flac import FLAC

from liner.connections import connections
from liner.db import norm_artist, norm_song
from liner.server import App, host_allowed


def song(path, title, artist, album=None, seconds=1.0, **tags):
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, np.zeros((int(44100 * seconds), 2), np.int16), 44100, subtype="PCM_16")
    f = FLAC(path)
    f.update({"title": title, "artist": artist, **({"album": album} if album else {}), **tags})
    f.save()


@pytest.fixture
def music(tmp_path):
    m = tmp_path / "music"
    for i, t in enumerate(["One", "Two", "Three"], 1):
        song(m / "Alpha/First" / f"{i}.flac", t, "Alpha", "First", seconds=i, tracknumber=str(i))
    song(m / "Beta/Second/1.flac", "Two (Live at Home)", "Beta", "Second", seconds=5)
    for d in (1, 2):
        song(m / f"Mix/CD{d}/1.flac", f"M{d}", f"Band {d}", "Mix", seconds=6 + d)
    return m


@pytest.fixture
def app(tmp_path, music):
    a = App(tmp_path / "data", 0)
    a.db.set("online", False)
    a.scanner.add_root(str(music))
    a.scanner.scan()
    yield a
    a.player.close()


def ids(app, album):
    al = app.db.value("SELECT id FROM albums WHERE title=?", album)
    return app.library.resolve({"album": al})


def test_albums_are_grouped_across_disc_folders(app):
    albums = {a["title"]: a["artist"] for a in app.library.albums()}
    assert albums == {"First": "Alpha", "Second": "Beta", "Mix": "Various Artists"}
    assert len(ids(app, "Mix")) == 2


def test_rescan_opens_nothing_when_nothing_changed(app):
    app.scanner.scan()
    assert app.scanner.status["total"] == 0


def test_moved_files_stay_in_playlists(app, music):
    pid = app.library.create_playlist("P", ids(app, "First"))
    shutil.move(music / "Alpha", music / "Renamed")
    app.scanner.scan()
    tracks = app.library.playlist(pid)["tracks"]
    assert [t["title"] for t in tracks] == ["One", "Two", "Three"]
    assert not any(t["missing"] for t in tracks)
    assert len(app.library.albums()) == 3


def test_unmounted_disk_does_not_empty_the_library(app, music):
    music.rename(music.with_name("away"))
    app.scanner.scan()
    assert app.library.counts()["tracks"] == 6
    assert "mounted" in app.scanner.status["errors"][-1]["message"]


def test_deleted_file_disappears_and_comes_back(app, music):
    f = music / "Beta/Second/1.flac"
    f.rename(music.parent / "x.flac")
    app.scanner.scan()
    assert "Second" not in [a["title"] for a in app.library.albums()]
    (music.parent / "x.flac").rename(f)
    app.scanner.scan()
    assert "Second" in [a["title"] for a in app.library.albums()]


def test_music_files_are_never_modified(app, music):
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in music.rglob("*.flac")}
    app.scanner.scan()
    assert before == {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in music.rglob("*.flac")}


def test_search_matches_prefixes_and_context(app):
    assert [t["title"] for t in app.library.search("two alp")["tracks"]] == ["Two"]
    assert app.library.search("beta")["artists"][0]["name"] == "Beta"
    assert app.library.search('"*')["tracks"] == []


def test_queue_editing(app):
    p, (a, b, c) = app.player, ids(app, "First")
    p.add([a, b])
    p.add([c], play_next=True)
    order = lambda: [q["track_id"] for q in p.queue]
    assert order() == [a, c, b]
    p.move(p.queue[2]["qid"], 0)
    assert order() == [b, a, c] and p.index == 1  # still pointing at the same song
    p.remove(p.queue[0]["qid"])
    assert order() == [a, c] and p.index == 0
    p.set_shuffle(True)
    p.set_shuffle(False)
    assert sorted(order()) == sorted([a, c]) and p.queue[p.index]["track_id"] == a


def test_queue_survives_a_restart(app, tmp_path):
    app.player.add(ids(app, "First"))
    app.player.close()
    again = App(tmp_path / "data", 0)
    assert len(again.player.queue) == 3 and again.player.state == "paused"
    again.player.close()


def test_playback_advances_and_reports_the_stream(app, tmp_path, monkeypatch):
    conf = tmp_path / "asound.conf"
    # A paced null device, so tracks take real time.
    conf.write_text('pcm.quiet { type null }\n')
    monkeypatch.setenv("ALSA_CONFIG_PATH", f"/usr/share/alsa/alsa.conf:{conf}")
    app.player._engine.kill()  # also exercises automatic restart
    time.sleep(1.6)
    app.db.set("output", {"id": "quiet", "kind": "hardware", "name": "Q", "card": "", "card_index": None})
    app.player._send_device()
    app.player.play(ids(app, "First"))
    end = time.time() + 10
    while not app.player.ended and time.time() < end:
        time.sleep(0.05)
    assert app.player.ended and app.player.index == 2
    assert app.player.stream["output"]["exact"]


def test_connections(app):
    db = app.db
    two = db.value("SELECT id FROM tracks WHERE title='Two'")
    c = connections(db, two)
    assert c["versions"] == []  # the same title proves nothing

    db.conn.execute("UPDATE artists SET mbid='a' WHERE name='Alpha'")
    db.conn.execute("UPDATE artists SET mbid='b' WHERE name='Beta'")
    db.conn.executemany("INSERT INTO members VALUES (?,?,?,?,?,?,?)", [
        ("a", "Alpha", "p", "Pat", "drums", "1990", "1994"),
        ("b", "Beta", "p", "Pat", "guitar", "1995", None),
        ("z", "Zeta", "p", "Pat", "bass", None, None)])
    c = connections(db, two)
    assert c["members"][0]["artist"] == "Beta" and c["members"][0]["via"][0]["person"] == "Pat"
    assert [e["artist"] for e in c["elsewhere"]] == ["Zeta"]

    # Same title, but known to be different songs.
    db.conn.execute("UPDATE tracks SET work_id=title")
    assert connections(db, two)["versions"] == []


@pytest.mark.parametrize("a,b", [
    ("Heroes (2017 Remaster)", "Heroes"), ("Hurt - Live", "Hurt"), ("Song feat. X", "Song"),
    ("Déjà Vu", "deja vu")])
def test_song_titles_compare_without_version_notes(a, b):
    assert norm_song(a) == norm_song(b)


def test_names():
    assert norm_song("Doctor (Doctor)") != norm_song("Doctor")
    assert norm_artist("The Beatles") == norm_artist("beatles")
    assert norm_artist("The The") == "the"
    assert norm_artist("!!!") == "!!!"


@pytest.mark.parametrize("host,ok", [
    ("192.168.1.5:4680", True), ("musicbox:4680", True), ("musicbox.local", True), ("[::1]:4680", True),
    ("evil.example.com:4680", False), ("example.com", False)])
def test_host_rule(host, ok):
    assert host_allowed(host, []) is ok


def test_http_guards(app):
    from aiohttp.test_utils import TestClient, TestServer

    async def run():
        async with TestClient(TestServer(app.build())) as c:
            assert (await c.get("/api/home")).status == 200
            assert (await c.get("/api/home", headers={"Host": "evil.example.com"})).status == 403
            assert (await c.post("/api/player/stop", json={}, headers={"Origin": "http://evil"})).status == 403
            assert (await c.post("/api/player/stop", data="{}")).status == 415
            assert (await c.get("/api/albums/999")).status == 404
            assert (await c.post("/api/playlists", json={"name": " "})).status == 400
            assert (await c.get("/%2e%2e/server.py")).status in (403, 404)
            r = await c.post("/api/playlists", json={"name": "Mine", "tracks": ids(app, "First")})
            pid = (await r.json())["id"]
            items = [t["item_id"] for t in (await (await c.get(f"/api/playlists/{pid}")).json())["tracks"]]
            await c.post(f"/api/playlists/{pid}/items", json={"items": [items[2], items[0]]})
            after = (await (await c.get(f"/api/playlists/{pid}")).json())["tracks"]
            assert [t["title"] for t in after] == ["Three", "One"]
            async with c.ws_connect("/ws") as ws:
                hello = json.loads((await ws.receive(5)).data)
                assert hello["hello"] and "queue" in hello["player"]
                assert app.receiver.watched()
            await asyncio.sleep(0.05)
            async with c.ws_connect("/ws?view=display") as ws:
                assert (await ws.receive(5)).data
                assert not app.receiver.watched()  # an always-on screen is nobody using Liner
            assert "Up next" in await (await c.get("/display")).text()
    asyncio.run(run())


def test_playing_song_is_looked_up_first(app):
    db, e = app.db, app.enricher
    t = db.one("SELECT t.id, t.album_id, al.artist_id FROM tracks t JOIN albums al ON al.id=t.album_id "
               "WHERE t.title='Two (Live at Home)'")
    e.now_playing(t["id"])
    assert [e._next_job() for _ in range(2)] == [("album", t["album_id"]), ("artist", t["artist_id"])]
    db.conn.execute("UPDATE albums SET enrich_state='done'")
    e.now_playing(t["id"])
    assert e._next_job() == ("artist", t["artist_id"])  # finished work is not repeated


def test_spectrum_follows_the_music(tmp_path):
    import numpy as np
    import soundfile as sf
    from liner.spectrum import BANDS, FPS, analyse
    rate, t = 44100, np.arange(44100 * 4) / 44100
    x = np.where(t < 2, np.sin(2 * np.pi * 100 * t), np.sin(2 * np.pi * 5000 * t)) * 0.5
    sf.write(tmp_path / "x.flac", x, rate)
    out = np.frombuffer(analyse(str(tmp_path / "x.flac")), np.uint8)
    frames = out[2:].reshape(-1, BANDS)
    assert tuple(out[:2]) == (FPS, BANDS) and abs(len(frames) - 4 * FPS) <= 2
    low, high = frames[FPS].argmax(), frames[3 * FPS].argmax()
    assert low < BANDS // 4 and high > BANDS // 2


def test_display_background(app):
    from aiohttp.test_utils import TestClient, TestServer

    async def run():
        async with TestClient(TestServer(app.build())) as c:
            t = app.db.value("SELECT id FROM tracks LIMIT 1")
            r = await c.get(f"/api/tracks/{t}/spectrum")
            assert r.status == 200 and len(await r.read()) > 50
            assert (await c.get("/api/tracks/99999/spectrum")).status == 404
            assert (await c.post("/api/library/settings", json={"display": "spectrum"})).status == 200
            assert (await (await c.get("/api/library")).json())["display"] == "spectrum"
            assert (await c.post("/api/library/settings", json={"display": "x"})).status == 400
    asyncio.run(run())


def test_album_list_columns_and_sorting(app):
    get = app.library.albums
    a = get()[0]
    assert a["tracks"] > 0 and a["duration"] > 0 and a["codecs"] and a["rate"] and a["added_at"]
    for key, field in {"title": "title_sort", "artist": "artist_sort", "duration": "duration", "tracks": "tracks", "added": "added_at"}.items():
        up, down = [x[field] for x in get(key, direction="asc")], [x[field] for x in get(key, direction="desc")]
        assert up == sorted(up) and down == sorted(up, reverse=True), key
    for d in ("asc", "desc"):
        years = [x["date"] for x in get("year", direction=d)]
        assert None not in years[:sum(y is not None for y in years)]  # albums without one come last
        assert len(get("genre", direction=d)) == len(get("quality", direction=d)) == len(years)
    assert get("artist; DROP TABLE albums", direction="x") == get("artist")
    assert all(x["duration"] > 0 for x in app.library.artists())


def test_song_filters_and_sorting(app, music):
    L = app.library
    sf.write(music / "hires.flac", np.zeros((96000, 2), np.int32), 96000, subtype="PCM_24")
    f = FLAC(music / "hires.flac")
    f.update({"title": "Bright", "artist": "Gamma", "date": "1969-05-01", "genre": "Jazz, 100% Rock"})
    f.save()
    app.scanner.scan()

    def find(**kw):
        got = [t["title"] for t in L.tracks(filters=kw)]
        assert L.tracks_total(kw)["tracks"] == len(got) == len(L.resolve({"songs": kw}))
        return got
    assert len(find()) == 7
    assert find(quality="hires") == ["Bright"] and len(find(quality="cd")) == 6 and find(quality="lossy") == []
    assert len(find(format="FLAC")) == 7 and find(format="MP3") == []
    assert find(longer="5", shorter="7") == ["Two (Live at Home)"]  # 5 s in, 7 s out
    assert find(**{"from": "1969", "to": "1969"}) == ["Bright"] and find(to="1950") == []
    assert find(genre="Jazz") == find(genre="100% Rock") == ["Bright"] and find(genre="Jaz") == find(genre="%") == []
    assert find(q="alpha two") == ["Two"] and find(q="two", quality="hires") == []
    assert len(find(longer="x", **{"from": "'; DROP TABLE tracks"})) == 7  # nonsense is ignored
    for key, field in {"duration": "duration", "added": "added_at", "title": "title"}.items():
        for d in ("asc", "desc"):
            got = [t[field][:3] if key == "title" else t[field] for t in L.tracks(key, direction=d)]
            assert got == sorted(got, reverse=d == "desc"), (key, d)
    for d in ("asc", "desc"):
        assert L.tracks("year", direction=d)[0]["title"] == "Bright"  # songs without a year come last
    assert L.tracks("quality")[0]["title"] == "Bright"
    order = [t["id"] for t in L.tracks("duration", filters={"quality": "cd"})]
    assert L.resolve({"songs": {"quality": "cd", "sort": "duration"}}) == order
    facets = L.track_facets()
    assert facets == {"formats": ["FLAC"], "genres": ["100% Rock", "Jazz"], "first": 1969, "last": 1969}

    albums = lambda **f: sorted(a["title"] for a in L.albums(filters=f))
    everything = albums()
    assert L.albums_total({})["albums"] == len(everything) > 1
    hires = albums(quality="hires")
    assert len(hires) == 1 and albums(quality="lossy") == [] and albums(format="FLAC") == everything
    assert albums(genre="Jazz") == hires and albums(genre="Jaz") == [] and albums(**{"from": "1969", "to": "1969"}) == hires
    assert albums(q=hires[0]) and albums(q="nosuchalbum") == []
    assert len(albums(longer="x")) == len(everything) and albums(longer="99999") == []
    assert L.albums_total({"quality": "hires"})["albums"] == 1


def test_artists_come_with_a_cover_for_each_album(app):
    for a in app.library.artists():
        assert len(a["records"]) == a["albums"]
    alpha = next(a for a in app.library.artists() if a["name"] == "Alpha")
    assert [r["title"] for r in alpha["records"]] == ["First"]


def test_the_card_says_what_someone_did_on_the_other_album(app):
    """A producer who sang along on this song did not necessarily play on the other record."""
    db = app.db
    one = db.value("SELECT id FROM tracks WHERE title='One'")
    other = db.value("SELECT id FROM tracks WHERE artist='Beta'")
    db.conn.executemany("INSERT INTO credits VALUES (?,'t','Tony',?,?)", [
        (one, "background vocals", "performer"), (one, "producer", "producer"), (other, "producer", "producer")])
    assert connections(db, one)["headline"]["text"] == "Tony also produced Second"
    db.conn.execute("INSERT INTO credits VALUES (?,'t','Tony','bass','performer')", (other,))
    assert connections(db, one)["headline"]["text"] == "Tony also plays on Second"


def test_the_offered_desktop_app_is_described(app, tmp_path, monkeypatch):
    """The app compares this with itself to know when it is out of date."""
    deb = tmp_path / "liner-desktop.deb"
    monkeypatch.setattr(app, "_deb_path", lambda: deb if deb.exists() else None)
    assert app._offer() is None and app._deb_name() == "liner-desktop.deb"
    deb.write_bytes(b"x")
    assert app._offer() is None  # built before it was described
    deb.with_suffix(".json").write_text('{"version": "9.8.7", "build": "abc"}')
    assert app._offer() == {"version": "9.8.7", "build": "abc"}
    assert app._deb_name() == "liner-desktop_9.8.7_all.deb"
