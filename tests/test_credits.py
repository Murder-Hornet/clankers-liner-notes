"""Producers, engineers, musicians and studios: reading them, storing them, connecting them."""

import pytest

from liner import credits
from liner.connections import connections, crew, making, related, who
from liner.db import Database
from liner.enrich import Enricher

ARTICLE = """{{Short description|x}}
{{Infobox album
| name = Loud Record
| recorded = {{start date|1971|3|2|df=y}} – May 1971<ref>{{cite|a=b}}</ref>
| studio = {{hlist|[[Olympic Studios|Olympic]], [[London]]|Barn Sound, Kent}}
| producer = [[Pat Producer]]
| misc = {{Extra chronology | artist = X | type = studio }}
}}
'''Loud Record''' is an album.
== Recording ==
Text.
== Personnel ==
Adapted from the notes.<ref name="n" />
{{col-begin}}
'''The Band'''
* [[Ann Artist]] – vocals (all but 7), guitar (2, 5)
* "Fast" Eddie O'Bow and [[Bea Bass|Bea]] – [[bass guitar]]
;Additional musicians
* [[Guest Player]] – piano, horn arrangements
'''Technical'''
* Pat Producer – production
* [[Glyn Knobs]], Jo Helper – engineering
* Mike Reese at The Mastering Lab, [[Los Angeles]], CA – mastering
* Produced by [[Pat Producer]]
* Snap Shot – photography
== Charts ==
* Nobody – vocals
"""


def known(name, artist=None, place=None, person=True, studio=False, note=""):
    return {"page": name, "note": note, "artist": artist, "place": place, "person": person, "studio": studio}


KNOWN = {"Pat Producer": known("Pat Producer", "m-pat"), "Ann Artist": known("Ann Artist", "m-ann"),
         "Bea Bass": known("Bea Bass"), "Guest Player": known("Guest Player", "m-guest"),
         "Glyn Knobs": known("Glyn Knobs", "m-glyn"), "Los Angeles": known("Los Angeles", person=False),
         "London": known("London", person=False),
         "Olympic Studios": known("Olympic Studios", place="p-oly", person=False, studio=True, note="studio in London")}


def test_an_album_article_is_understood():
    found = credits.parse(ARTICLE)
    assert found["album"] and found["recorded"] == "2 March 1971 – May 1971"
    got = {(x["name"], x["kind"]): x for x in credits.settle(found, KNOWN)}
    assert got["Ann Artist", "performer"]["role"] == "vocals (all but 7), guitar (2, 5)"
    assert got["\"Fast\" Eddie O'Bow", "performer"]["page"] is None
    assert got["Bea", "performer"]["page"] == "Bea Bass" and got["Bea", "performer"]["role"] == "bass guitar"
    assert got["Guest Player", "performer"]["role"] == "piano"
    assert got["Guest Player", "arranger"]["role"] == "horn arrangements"
    assert got["Glyn Knobs", "engineer"] and got["Jo Helper", "engineer"] and got["Snap Shot", "art"]
    assert got["Mike Reese", "engineer"]["role"] == "mastering"
    assert got["Olympic Studios", "studio"]["mbid"] == "p-oly" and got["Barn Sound", "studio"]
    names = {n for n, _ in got}
    assert not names & {"London", "Los Angeles", "CA", "Nobody", "Kent"}


@pytest.mark.parametrize("text", ["", "{{", "}}{{Infobox album|", "{{Infobox album|studio=[[|]]|producer=''}}\n==Personnel==\n* – x\n*:",
                                  "{{Infobox song|producer=X}}", "[[File:a.jpg|x [[y]] z]]" * 50])
def test_odd_articles_are_harmless(text):
    credits.settle(credits.parse(text), {})


def test_story_keeps_only_the_telling_sections():
    s = credits.stories("Intro\n\n== Background ==\n" + "It began. " * 30 + "\n=== Detail ===\nMore.\n\n== Charts ==\n" + "x " * 200)
    assert [x["title"] for x in s] == ["Background"] and "Detail" not in s[0]["text"] and "More." in s[0]["text"]


@pytest.fixture
def db(tmp_path):
    db = Database(tmp_path / "x.db")
    with db.write() as c:
        for i, name in enumerate(("Ann Artist", "Other Band", "Third Act"), 1):
            c.execute("INSERT INTO artists (id,name,norm,sort,mbid) VALUES (?,?,?,?,?)",
                      (i, name, name.lower(), name, "m-ann" if i == 1 else f"m-{i}"))
            c.execute("INSERT INTO albums (id,key,title,norm,artist_id,dir,added_at) VALUES (?,?,?,?,?,?,0)",
                      (i, str(i), f"Album {i}", f"album {i}", i, "/"))
            for n in (1, 2):
                c.execute("INSERT INTO tracks (id,path,root_id,title,norm,artist,artist_id,album_id,work_id,added_at) "
                          "VALUES (?,?,1,?,?,?,?,?,?,0)", (i * 10 + n, f"/{i}/{n}", f"Song {n}", f"song {n}", name, i, i,
                                                          "w1" if n == 1 and i < 3 else None))
        c.execute("INSERT INTO works (mbid,title,writers) VALUES ('w1','Song 1','[]')")
    return db


def credit(c, track, mbid, name, role, kind):
    c.execute("INSERT INTO credits VALUES (?,?,?,?,?)", (track, mbid, name, role, kind))


def test_sources_are_combined_and_link_albums(db):
    extra = credits.settle(credits.parse(ARTICLE), KNOWN)
    with db.write() as c:
        credits.save(c, 1, extra)
        for t in (21, 22):  # MusicBrainz knows the same engineer and studio elsewhere
            credit(c, t, "m-glyn", "Glyn Knobs", "engineer", "engineer")
            credit(c, t, "p-oly", "Olympic Studios", "recorded at", "studio")
        credits.save(c, 2, [])
        credits.save(c, 3, [{"name": "Jo Helper", "kind": "engineer", "role": "engineer", "page": None, "mbid": None, "note": None}])
    people = {(x["person"], x["kind"]): x for x in crew(db, 1)}
    assert people["Pat Producer", "producer"]["role"] == "producer"  # said three times, kept once
    assert people["Glyn Knobs", "engineer"]["others"] == 1 and people["Olympic Studios", "studio"]["others"] == 1
    assert people["Jo Helper", "engineer"]["others"] == 0 and not people["Jo Helper", "engineer"]["known"]  # a bare name proves nothing
    r = related(db, album=1)
    assert {p["name"] for p in r["people"]} == {"Glyn Knobs", "Olympic Studios"}
    assert [(s["mine"], s["artist"]) for s in r["songs"]] == [("Song 1", "Other Band")]
    assert {p["name"] for p in related(db, artist=2)["people"]} == {"Glyn Knobs", "Olympic Studios"}
    page = who(db, people["Glyn Knobs", "engineer"]["id"])
    assert [a["id"] for a in page["albums"]] == [1, 2] and page["pending"]
    assert who(db, 999) is None
    m = making(db, 21)
    assert m["studio"][0]["scope"] == "song" and m["engineer"][0]["person"] == "Glyn Knobs"
    assert making(db, 11)["producer"][0]["scope"] == "album"
    c = connections(db, 22)
    assert {p["name"] for p in c["crew"]} == {"Glyn Knobs", "Olympic Studios"} and c["headline"]["album_id"] == 1


def test_saving_twice_changes_nothing_and_albums_clean_up(db):
    extra = credits.settle(credits.parse(ARTICLE), KNOWN)
    for _ in range(2):
        with db.write() as c:
            credits.save(c, 1, extra)
    assert db.value("SELECT count(*) FROM who") == len({x["id"] for x in crew(db, 1)})
    with db.write() as c:
        c.execute("DELETE FROM albums WHERE id=1")
    assert db.value("SELECT count(*) FROM album_who") == 0


def test_two_entries_for_one_person_are_merged(db):
    row = {"name": "Sam", "kind": "engineer", "role": "engineer", "note": None}
    with db.write() as c:
        credits.save(c, 1, [{**row, "page": "Sam", "mbid": None}])
        credits.save(c, 2, [{**row, "page": None, "mbid": "m-sam"}])
        credits.save(c, 3, [{**row, "page": "Sam", "mbid": "m-sam"}])
    assert db.value("SELECT count(*) FROM who") == 1 and crew(db, 1)[0]["others"] == 2


def test_a_page_is_filled_in_when_opened(db):
    class Web:
        def mb(self, path, **k):
            assert path == "place/p-oly"
            return {"relations": [], "area": {"name": "London"}, "life-span": {"begin": "1966"}}

        def get(self, url, binary=False):
            return {"query": {"pages": [{"extract": "A studio.", "fullurl": "https://en.wikipedia.org/x"}]}}
    with db.write() as c:
        credits.save(c, 1, credits.settle(credits.parse(ARTICLE), KNOWN))
    ref, told = db.value("SELECT id FROM who WHERE mbid='p-oly'"), []
    en = Enricher(db, None, lambda **k: told.append(k))
    en.web = Web()
    en._do_who(ref)
    w = who(db, ref)
    assert (w["about"], w["area"], w["begin"], w["pending"]) == ("A studio.", "London", "1966", False)
    assert told == [{"enriched": {"kind": "studio", "id": ref}}]


def test_a_library_from_before_credits_is_looked_up_again(tmp_path, db):
    with db.write() as c:
        c.execute("UPDATE albums SET enrich_state='done'")
        c.execute("ALTER TABLE albums DROP COLUMN story")
    assert Database(db.path).value("SELECT count(*) FROM albums WHERE enrich_state IS NULL") == 3
    with db.write() as c:
        c.execute("UPDATE albums SET enrich_state='done'")
    assert Database(db.path).value("SELECT count(*) FROM albums WHERE enrich_state IS NULL") == 0


def test_one_studio_under_two_spellings(db):
    place = {"name": "A & R Recording", "kind": "studio", "role": "recorded at", "page": "A & R Recording", "mbid": None, "note": "n"}
    with db.write() as c:
        credits.save(c, 3, [place])  # known from another album's article first
        credit(c, 11, "p-ar", "A&R Recording Studio", "recorded at", "studio")
        credit(c, 12, "p-ar", "A&R Recording Studio", "recorded at", "studio")
        credits.save(c, 1, [place])
        credits.save(c, 1, [place])
    assert [(x["person"], x["others"]) for x in crew(db, 1)] == [("A&R Recording Studio", 1)]
    assert db.value("SELECT count(*) FROM who") == 1


def test_links_are_identified_with_few_requests():
    asked = []

    class Web:
        def get(self, url, binary=False):
            asked.append(url)
            if "wikidata" in url:
                ent = lambda t, **c: {"sitelinks": {"enwiki": {"title": t}}, "descriptions": {}, "claims": c}
                claim = [{"mainsnak": {"datavalue": {"value": "m-x"}}}]
                every = {"Real Name": ent("Real Name", P434=claim), "Direct": ent("Direct", P434=claim)}
                return {"entities": {t: e for t, e in every.items() if t.replace(" ", "+") in url}}
            return {"query": {"redirects": [{"from": "Nickname", "to": "Real Name"}],
                              "pages": [{"title": "Real Name", "pageprops": {"wikibase_item": "Q1"}}, {"title": "Nobody"}]}}
    cache = {}
    got = credits.identities(Web(), ["Direct", "Nickname", "Nobody"], cache)
    assert got["Nickname"]["page"] == "Real Name" and got["Direct"]["person"] and "Nobody" not in got
    assert len(asked) == 3
    assert credits.identities(Web(), ["Direct", "Nickname", "Nobody"], cache) == got and len(asked) == 3


def test_wikimedia_sites_share_one_pace_and_contact_is_optional(db):
    en = Enricher(db, None)
    slow = en.web._pace("en.wikipedia.org")
    assert slow == en.web._pace("www.wikidata.org") and 60 / slow[1] < 10
    for bad in ("nonsense", "a@b", "x@y.com\r\nEvil: 1", "https://a.b/) x", "javascript:alert(1)"):
        with pytest.raises(ValueError):
            en.set_contact(bad)
    en.set_contact(" someone@example.org ")
    assert Enricher(db, None).web.contact == "someone@example.org"
    assert 60 / en.web._pace("en.wikipedia.org")[1] < 200
    en.set_contact("")
    assert en.web._pace("en.wikipedia.org") == slow
