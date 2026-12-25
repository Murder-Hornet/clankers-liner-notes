"""Copies of one album are shown as one; look-alikes are not."""

import asyncio

import pytest
from test_server import song  # noqa: F401

from liner import stacks
from liner.connections import who
from liner.server import App


def record(folder, title, songs, artist="Alpha", start=2.0, **tags):
    for i, name in enumerate(songs, 1):
        song(folder / f"{i}.flac", name, artist, title, seconds=start + i / 4, tracknumber=str(i), **tags)


@pytest.fixture
def make(tmp_path):
    apps = []

    def build(fill):
        fill(tmp_path / "music")
        a = App(tmp_path / "data", 0)
        a.db.set("online", False)
        a.scanner.add_root(str(tmp_path / "music"))
        a.scanner.scan()
        apps.append(a)
        return a
    yield build
    for a in apps:
        a.player.close()


ABC = ["Ay", "Bee", "Sea", "Dee"]


def copies(m):
    record(m / "A - Blue", "Blue", ABC, date="1971", genre="Folk")
    record(m / "A - Blue MFSL", "Blue (2015 MFSL Remaster)", ABC, date="2015", genre="Folk")
    record(m / "A - Blue Deluxe", "Blue [Deluxe Edition]", [*ABC, "Extra", "More"], date="2020", genre="Rock")
    record(m / "B - Other", "Other", ["Gee", "Ay"], artist="Beta")


def test_copies_are_one_album_everywhere(make):
    app = make(copies)
    L = app.library
    assert sorted((a["title"], a["versions"]) for a in L.albums()) == [("Blue [Deluxe Edition]", 3), ("Other", 1)]
    assert L.albums_total({})["albums"] == 2 == L.counts()["albums"] and L.counts()["tracks"] == 16
    assert {g["name"]: g["count"] for g in L.genres()} == {"Folk": 1, "Rock": 1}
    alpha = next(a for a in L.artists() if a["name"] == "Alpha")
    assert alpha["albums"] == 1 == len(alpha["records"]) == len(L.artist(alpha["id"])["albums"])
    assert len(L.search("blue")["albums"]) == 1
    home = L.home()
    assert len(home["added"]) == len(home["random"]) == 2
    page = L.album(L.albums()[0]["id"])
    assert len(page["versions"]) == 3 and page["versions"][0]["id"] == page["id"] == page["stack"]
    assert page["more"] == []
    for v in page["versions"]:  # each has a page of its own, listing all three, and plays its own songs
        assert len(L.album(v["id"])["versions"]) == 3
        assert len(L.resolve({"album": v["id"]})) == v["tracks"]
    assert len(L.resolve({"artist": alpha["id"]})) == 6  # the album once, not three times
    assert len(L.resolve({"library": True})) == 8


def test_filters_find_the_version_that_matches(make):
    L = make(copies).library
    assert [(a["title"], a["versions"]) for a in L.albums(filters={"from": "2010", "to": "2016"})] == [("Blue (2015 MFSL Remaster)", 3)]
    assert L.albums_total({"genre": "Folk"})["albums"] == 1 == len(L.albums(filters={"genre": "Folk"}))
    assert [a["title"] for a in L.search("mfsl")["albums"]] == ["Blue (2015 MFSL Remaster)"]


def test_the_listener_decides(make):
    app = make(copies)
    L = app.library
    by = {v["title"]: v["id"] for v in L.album(L.albums()[0]["id"])["versions"]}
    stacks.prefer(app.db, by["Blue"])
    assert sorted(a["title"] for a in L.albums()) == ["Blue", "Other"]
    stacks.set_apart(app.db, by["Blue"], True)
    assert sorted((a["title"], a["versions"]) for a in L.albums()) == [("Blue", 1), ("Blue [Deluxe Edition]", 2), ("Other", 1)]
    app.scanner.scan()  # and it stays that way
    assert L.album(by["Blue"])["versions"] == [] and L.album(by["Blue"])["apart"]
    stacks.set_apart(app.db, by["Blue"], False)
    assert len(L.albums()) == 2


def test_look_alikes_stay_apart(make):
    def fill(m):
        record(m / "Weezer Blue", "Weezer", ["A", "B", "C", "D"])
        record(m / "Weezer Green", "Weezer (Green Album)", ["E", "F", "G", "H"], start=8)
        record(m / "Set/one", "Anthology (Disc 1)", ["P", "Q", "R"])
        record(m / "Set/two", "Anthology (Disc 2)", ["P", "Q", "S"])
        record(m / "Studio", "Night", ["J", "K", "L"])
        record(m / "Stage", "Night (Live)", ["J", "K", "L"])
        record(m / "Theirs", "Weezer", ["A", "B", "C", "D"], artist="Someone Else")
    L = make(fill).library
    assert len(L.albums()) == 7 and all(a["versions"] == 1 for a in L.albums())


def test_unnamed_songs_are_compared_by_length(make):
    def fill(m):
        record(m / "x", "Blue", ABC)
        record(m / "y", "Blue", ["Track 1", "Track 2", "Track 3", "Track 4"])
    assert [a["versions"] for a in make(fill).library.albums()] == [2]


def test_a_removed_copy_leaves_the_stack(make, tmp_path):
    import shutil
    app = make(copies)
    shutil.rmtree(tmp_path / "music" / "A - Blue Deluxe")
    app.scanner.scan()
    assert ("Blue", 2) in {(a["title"].split(" (")[0], a["versions"]) for a in app.library.albums()}


def test_people_count_an_album_once(make):
    app = make(copies)
    with app.db.write() as c:
        c.execute("INSERT INTO who (id, kind, name, mbid) VALUES (1, 'person', 'Pat', 'x')")
        c.execute("INSERT INTO album_who (album_id, who_id, kind, role) SELECT id, 1, 'producer', 'producer' FROM albums")
    assert len(who(app.db, 1)["albums"]) == 2
    assert [c["others"] for c in app.library.album(app.library.albums()[0]["id"])["credits"]] == [1]


def test_over_the_network(make):
    from aiohttp.test_utils import TestClient, TestServer
    app = make(copies)

    async def go():
        async with TestClient(TestServer(app.build())) as c:
            al = (await (await c.get("/api/albums?q=blue")).json())[0]
            other = next(v["id"] for v in (await (await c.get(f"/api/albums/{al['id']}")).json())["versions"] if v["id"] != al["id"])
            assert (await c.post(f"/api/albums/{other}/prefer", json={}, headers={"X-Liner": "1"})).status == 200
            assert (await (await c.get("/api/albums?q=blue")).json())[0]["id"] == other
            assert (await c.post(f"/api/albums/{other}/apart", json={"on": True}, headers={"X-Liner": "1"})).status == 200
            assert len(await (await c.get("/api/albums?q=blue")).json()) == 2
    asyncio.run(go())
