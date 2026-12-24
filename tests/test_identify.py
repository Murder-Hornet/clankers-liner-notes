"""Identifying albums by shape: track count and lengths."""

import sqlite3
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from mutagen.flac import FLAC

from liner.art import ArtStore
from liner.db import Database
from liner.enrich import Enricher
from liner.identify import Clues, choose, disc_id, folder_clues, offsets, placeholder, read_cue, weigh
from liner.scanner import Scanner

LENGTHS = [3.0, 5.0, 2.0, 4.0, 6.0, 2.5, 3.5, 4.5]
UID = "00000000-0000-0000-0000-{:012d}".format


def release(n, title, artist, lengths, media=None):
    credit = [{"name": artist, "joinphrase": "", "artist": {"id": UID(900 + n), "name": artist}}]
    media = media or [lengths]
    return {"id": UID(n), "title": title, "date": "1969-12-05", "artist-credit": credit,
            "release-group": {"id": UID(500 + n), "first-release-date": "1969-12-05"},
            "media": [{"position": d, "format": "CD", "tracks": [
                {"id": f"{n}-{d}-{i}", "position": i, "title": f"Song {'ABCDEFGHIJ'[i - 1]}",
                 "length": x * 1000 if x else None, "recording": {"id": UID(n * 100 + d * 10 + i)}}
                for i, x in enumerate(m, 1)]} for d, m in enumerate(media, 1)]}


class FakeWeb:
    def __init__(self, by_toc=(), by_words=(), exact=False):
        self.toc, self.words, self.exact, self.asked = list(by_toc), list(by_words), exact, []

    def mb(self, path, **kw):
        self.asked.append(path)
        kind, _, ref = path.partition("/")
        if kind == "discid":
            return {"releases": self.toc, **({"id": ref} if self.exact else {})}
        if path == "release":
            return {"releases": [{**r, "track-count": sum(len(m["tracks"]) for m in r["media"])}
                                 for r in self.words]}
        if kind == "release":
            return next((r for r in self.toc + self.words if r["id"] == ref), None)
        return None

    def get(self, url, binary=False):
        return None


@pytest.fixture
def rig(tmp_path):
    def build(web, folder="08 Mystery (MFSL 1-168)", cue=None, tags=None, lengths=LENGTHS):
        d = tmp_path / "music" / folder
        d.mkdir(parents=True)
        for i, s in enumerate(lengths, 1):
            p = d / f"{i:02d}-Track{i:02d}.flac"
            sf.write(p, np.zeros((int(44100 * s), 2), np.int16), 44100)
            if tags:
                f = FLAC(p)
                f.update({k: v.format(i=i) for k, v in tags.items()})
                f.save()
        if cue:
            (d / "x.cue").write_text(cue)
        db = Database(tmp_path / "x.db")
        art = ArtStore(tmp_path / "art")
        sc = Scanner(db, art)
        sc.add_root(str(tmp_path / "music"))
        sc.scan()
        en = Enricher(db, art, reindex=sc.reindex)
        en.web = web
        return db, sc, en, d
    return build


def look(db):
    return db.one("SELECT al.*, ar.name AS artist FROM albums al JOIN artists ar ON ar.id=al.artist_id")


def titles(db):
    return [r["title"] for r in db.all("SELECT title FROM tracks ORDER BY track")]


def test_disc_id_matches_the_published_algorithm():
    # Checked against MusicBrainz, which returned the right album for this ID.
    assert disc_id([150, 16662, 32377, 50292, 73077, 92055, 111835, 131085, 147062, 174585, 189000]
                   ) == "EOp0PTNwnuuw61BINCx_nRpBv54-"


def test_nameless_album_is_identified_by_lengths(rig):
    near = [x + 0.8 for x in LENGTHS]
    db, sc, en, _ = rig(FakeWeb([release(1, "Let It Bleed", "The Rolling Stones", near)]))
    assert titles(db)[0] == "Track 1"
    en._do_album(1)
    al = look(db)
    assert (al["title"], al["artist"], al["identified"]) == (
        "Let It Bleed", "The Rolling Stones", "lengths")
    assert titles(db)[:2] == ["Song A", "Song B"]
    assert db.value("SELECT count(*) FROM search WHERE search MATCH 'bleed AND rolling'") > 0


def test_names_survive_a_forced_reread(rig):
    db, sc, en, d = rig(FakeWeb([release(1, "Found", "Them", LENGTHS)], exact=True))
    en._do_album(1)
    assert look(db)["identified"] == "disc"
    (d / "01-Track01.flac").touch()
    sc.scan()
    assert look(db)["title"] == "Found" and look(db)["enrich_state"] is None
    en._do_album(look(db)["id"])  # reapplies the track that was reread
    assert titles(db)[0] == "Song A" and db.value("SELECT count(*) FROM albums") == 1


def test_real_tags_are_never_overwritten(rig):
    db, _, en, _ = rig(FakeWeb([release(1, "W H O K I L L", "tUnE-yArDs", LENGTHS)]),
                       tags={"title": "Mine {i}", "artist": "Tune-Yards", "album": "Whokill"})
    en._do_album(1)
    al = look(db)
    assert al["enrich_state"] == "done" and al["mb_release"] == UID(1)
    assert (al["title"], al["artist"], titles(db)[0]) == ("Whokill", "Tune-Yards", "Mine 1")
    assert db.value("SELECT count(mb_recording) FROM tracks") == len(LENGTHS)  # still linked


def test_tags_that_name_another_album_beat_a_length_coincidence(rig):
    db, _, en, _ = rig(FakeWeb([release(1, "Polka Party", "Someone", LENGTHS)]),
                       tags={"title": "T{i}", "artist": "Quiet Band", "album": "Winter Hymns"})
    en._do_album(1)
    assert look(db)["enrich_state"] == "nomatch" and look(db)["title"] == "Winter Hymns"


def test_two_equally_good_strangers_are_not_guessed_between(rig):
    db, _, en, _ = rig(FakeWeb([release(1, "One", "A", LENGTHS), release(2, "Two", "B", LENGTHS)]))
    en._do_album(1)
    assert look(db)["enrich_state"] == "nomatch"


def test_folder_name_settles_it_between_two(rig):
    db, _, en, _ = rig(FakeWeb([release(1, "One", "A", LENGTHS), release(2, "Mystery", "B", LENGTHS)]))
    en._do_album(1)
    assert look(db)["artist"] == "B"


def test_manual_choice_wins_and_sticks(rig):
    web = FakeWeb([release(1, "Wrong", "X", LENGTHS), release(2, "Right", "Y", [x + 9 for x in LENGTHS])])
    db, sc, en, d = rig(web, tags={"title": "T{i}", "artist": "Bad", "album": "Wrong"})
    en._do_album(1)
    assert {c["title"] for c in en.candidates(1)["candidates"]} == {"Wrong", "Right"}
    en.identify_as(1, UID(2))
    en._do_album(1)
    (d / "02-Track02.flac").touch()
    sc.scan()
    en._do_album(1)
    assert (look(db)["title"], look(db)["artist"], look(db)["mb_release"]) == ("Right", "Y", UID(2))
    assert titles(db)[1] == "Song B"
    with pytest.raises(ValueError):
        en.identify_as(1, "../x")


def test_cue_sheet_supplies_names_offline(rig):
    cue = ('PERFORMER "The Cue Band"\nTITLE "Cue Album"\nREM DATE 1971\nFILE "x.wav" WAVE\n'
           '  TRACK 01 AUDIO\n    TITLE "First"\n    PERFORMER "The Cue Band"\n'
           '  TRACK 02 AUDIO\n    TITLE "Track02"\n')
    db, *_ = rig(FakeWeb(), cue=cue)
    al = look(db)
    assert (al["title"], al["artist"], al["date"]) == ("Cue Album", "The Cue Band", "1971")
    assert titles(db)[:2] == ["First", "Track 2"]


def test_cue_spelling_gives_way_to_the_proper_name(rig):
    db, _, en, _ = rig(FakeWeb([release(1, "Let It Bleed", "The Rolling Stones", LENGTHS)]),
                       cue='PERFORMER "rolling stones"\nTITLE "let it bleed"\n')
    assert look(db)["artist"] == "rolling stones"
    en._do_album(1)
    assert (look(db)["title"], look(db)["artist"]) == ("Let It Bleed", "The Rolling Stones")


def test_multi_disc_release_must_fit_as_a_whole():
    a, b = LENGTHS[:4], LENGTHS[4:]
    r = release(1, "Double", "A", None, media=[a, b])
    assert weigh(r, [a, b], Clues(["Double"])).whole
    part = weigh(r, [a], Clues(["Double"]))
    assert part.error == 0 and not part.whole


def test_unknown_lengths_are_not_evidence():
    r = release(1, "X", "A", [None] * 8)
    m = weigh(r, [LENGTHS], Clues(["X"]))
    assert m.error is None and choose([m], Clues(["X"])) is None


@pytest.mark.parametrize("name,expected", [
    ("Track01", True), ("Audio Track 3", True), ("Unknown Artist", True),
    ("Unknown Album (12/3/2008 5:05:11 PM)", True), ("311", False), ("1989", False),
    ("Untitled", False), ("Unknown Pleasures", False), ("New Order", False)])
def test_placeholders(name, expected):
    assert placeholder(name) is expected


def test_folder_clues():
    assert folder_clues(Path("/m/08 Let It Bleed (MFSL 1-168)"))[0][0] == "Let It Bleed"
    titles, artists = folder_clues(Path("/m/x/Rolling Stones - 1969 - Let It Bleed [FLAC]"))
    assert titles == ["Let It Bleed"] and "Rolling Stones" in artists


def test_index_from_version_1_is_upgraded(tmp_path):
    db = Database(tmp_path / "old.db")
    with db.write() as c:
        c.execute("ALTER TABLE tracks DROP COLUMN guessed")
        c.execute("ALTER TABLE albums DROP COLUMN identified")
    db.conn.close()
    again = Database(tmp_path / "old.db")
    assert "guessed" in {r["name"] for r in again.all("PRAGMA table_info(tracks)")}
    assert read_cue(tmp_path) == {} and isinstance(again.conn, sqlite3.Connection)
