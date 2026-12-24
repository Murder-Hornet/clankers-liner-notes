"""A shared title is not a shared song: songwriters or lyrics have to agree."""

import json

import pytest
from mutagen.flac import FLAC
from test_server import app, music, song  # noqa: F401

from liner import songs, transfer
from liner.connections import connections, related
from liner.enrich import Enricher

VERSE = "\n".join(f"line {w} walks slowly over {w} hills under {w} skies" for w in
                  "amber birch cedar delta ember fjord grove heron island juniper".split())
OTHER = "\n".join(f"{w} engines burn tonight because {w} never came home" for w in
                  "kestrel lagoon marble nectar onyx pepper quartz raven saffron timber".split())


def two(app, **by):
    """Set songwriters on Alpha's and Beta's song called "Two", and return Alpha's."""
    for artist, names in by.items():
        app.db.conn.execute("UPDATE tracks SET composer=? WHERE artist=? AND norm='two'", (names, artist))
    return app.db.value("SELECT id FROM tracks WHERE artist='Alpha' AND norm='two'")


def words(app, **by):
    for artist, text in by.items():
        mark = songs.fingerprint(text)
        app.db.conn.execute("INSERT OR REPLACE INTO lyrics VALUES (?,'two',?,'file',1)",
                            (artist.lower(), json.dumps(mark) if mark else None))


def found(app, track):
    return [(v["artist"], v["why"]) for v in connections(app.db, track)["versions"]]


def test_the_title_alone_is_not_enough(app):
    t = two(app)
    assert found(app, t) == [] and connections(app.db, t)["headline"] is None


@pytest.mark.parametrize("a,b,same", [
    ("James Hetfield", "Lars Ulrich, James Hetfield", True), ("Lennon/McCartney", "John Lennon & Paul McCartney", True),
    ("J. Lennon", "John Lennon", True), ("Willie Nelson", "Steven Tyler, Joe Perry", False),
    ("Julian Lennon", "Sean Lennon", False), ("Traditional", "Traditional", False), ("", "", False)])
def test_songwriters_decide(app, a, b, same):
    assert bool(found(app, two(app, Alpha=a, Beta=b))) is same


def test_lyrics_decide_when_songwriters_do_not(app):
    t = two(app, Alpha="Wrong Tag", Beta=None)
    words(app, Alpha=VERSE, Beta="[Chorus]\n[00:12.30]" + VERSE.upper().replace("cedar", "maple"))
    assert found(app, t) == [("Beta", "lyrics")]
    album = app.db.value("SELECT album_id FROM tracks WHERE id=?", t)
    assert [s["artist"] for s in related(app.db, album=album)["songs"]] == ["Beta"]
    words(app, Beta=OTHER)
    assert found(app, t) == [] and related(app.db, album=album)["songs"] == []


def test_different_words_overrule_a_shared_songwriter(app):
    t = two(app, Alpha="Pat Doe", Beta="Pat Doe")
    assert found(app, t) == [("Beta", "writers")]
    words(app, Alpha=VERSE, Beta=OTHER)
    assert found(app, t) == []


def test_movements_by_one_composer_are_not_one_song(app):
    t = two(app, Alpha="J. S. Bach", Beta="J. S. Bach")
    app.db.conn.execute("UPDATE tracks SET norm='allegro' WHERE norm='two'")
    assert found(app, t) == []


def test_lyrics_are_looked_up_once_and_never_kept(app, music):
    f = FLAC(music / "Alpha/First/2.flac")
    f["lyrics"] = VERSE
    f.save()
    t, asked = two(app), []

    class Web:
        def get(self, url, binary=False):
            asked.append(url)
            return [{"trackName": "Two", "artistName": "Someone Else", "plainLyrics": OTHER, "duration": 5},
                    {"trackName": "Two", "artistName": "Beta", "plainLyrics": VERSE, "duration": 5}]
    en = Enricher(app.db, None)
    en.web = Web()
    en._do_words(t)
    assert found(app, t) == [("Beta", "lyrics")]
    assert len(asked) == 1 and "artist_name=Beta" in asked[0] and "Live" not in asked[0]  # Alpha's were in the file
    en._do_words(t)
    assert len(asked) == 1 and en._next_job()[0] != "lyrics"
    assert not any("hills" in (r["print"] or "") for r in app.db.all("SELECT print FROM lyrics"))


def test_a_silent_lyrics_site_does_not_hold_up_the_rest(app):
    class Web:
        def get(self, url, binary=False):
            raise OSError("down")
    en = Enricher(app.db, None)
    en.web = Web()
    assert en._next_job()[0] == "lyrics"
    en._do_lyrics(en._next_job()[1])
    assert en._next_job()[0] == "album" and app.db.value("SELECT count(*) FROM lyrics") == 0


def test_fingerprints_move_to_another_server(app, tmp_path):
    words(app, Alpha=VERSE)
    transfer.export(app.db, app.art, tmp_path / "x.zip")
    app.db.conn.execute("DELETE FROM lyrics")
    transfer.load(app.db, app.art, tmp_path / "x.zip")
    assert app.db.value("SELECT count(*) FROM lyrics") == 1
