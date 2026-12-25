"""Sonos and Chromecast, against stand-ins that speak their protocols."""

import time
import urllib.request

import numpy as np
import pytest
import soundfile as sf
from fake_speakers import FakeChromecast, FakeSonos
from test_engine import alsa_config, noise  # noqa: F401
from test_speaker import serve, until  # noqa: F401

from liner import cast


@pytest.fixture(params=[FakeSonos, FakeChromecast])
def device(request, tmp_path):
    made = []

    def make(speed=1.0):
        d = tmp_path / "device"
        d.mkdir()
        made.append(request.param(d, speed))
        return made[-1]
    yield make
    for d in made:
        d.close()


def choose(s, d):
    found = s.app.network.find([d.host])
    assert len(found) == 1
    P = s.app.player
    P.select_output(f"{found[0]['ref']}|{found[0]['type']}")
    return P, found[0]


def test_an_album_plays_through(serve, device):  # noqa: F811
    s, d = serve((noise(44100 * 6, 16), 44100, "PCM_16"), (noise(44100 * 6, 24), 44100, "PCM_24"), (noise(44100 * 5, 16), 44100, "PCM_16")), device(2)
    P, about = choose(s, d)
    P.play(s.ids)
    seen = []
    until(lambda: seen.append(P.index) if P.index not in seen else P.ended)
    assert seen == [0, 1, 2] and P.state == "stopped"
    assert len({f["url"] for f in d.deck.fetched}) == 3
    for f, x in zip(d.deck.fetched, s.data):  # what arrives is what is in the file
        assert f["type"] == "audio/flac" and np.array_equal(sf.read(f["path"], dtype="int32")[0], x)
    loads = [a for a, _ in d.deck.log if a in ("SetAVTransportURI", "QUEUE_LOAD")]
    assert len(loads) == 1  # the rest was handed over in time, to follow without a gap


def test_transport_and_volume(serve, device):  # noqa: F811
    s, d = serve((noise(44100 * 60, 16), 44100, "PCM_16"), (noise(44100 * 50, 16), 44100, "PCM_16")), device()
    P, about = choose(s, d)
    until(lambda: P.snapshot()["volume"] == 20)  # its own, and not changed by us
    P.play(s.ids)
    until(lambda: P.stream)
    assert P.stream["output"]["network"] in ("Sonos", "Chromecast") and not P.stream["output"]["exact"]
    P.seek(30)
    until(lambda: 29 < d.deck.now() < 33)
    P.set_volume(35)
    until(lambda: d.deck.level == 35)
    P.pause()
    until(lambda: d.deck.state.startswith("PAUSED"))
    P.resume()
    until(lambda: d.deck.state == "PLAYING")
    time.sleep(0.2)
    d.deck.go("PAUSED" if isinstance(d, FakeChromecast) else "PAUSED_PLAYBACK")  # with the device's own app
    until(lambda: P.state == "paused")
    d.deck.level = 11
    until(lambda: P.snapshot()["volume"] == 11)
    P.resume()
    until(lambda: d.deck.state == "PLAYING")
    P.move(P.queue[1]["qid"], 0)  # nothing follows any more
    until(lambda: len(d.deck.queue) == 1)
    P.next()
    until(lambda: d.deck.state != "PLAYING")


def test_high_resolution_is_brought_within_reach(serve, device):  # noqa: F811
    t = np.arange(192000 * 2) / 192000
    x = (np.stack([np.sin(2 * np.pi * 1000 * t)] * 2, 1) * 2**29).astype(np.int32) & ~255
    s, d = serve((x, 192000, "PCM_24")), device(4)
    P, about = choose(s, d)
    P.play(s.ids)
    until(lambda: P.stream)
    want = 48000 if isinstance(d, FakeSonos) else 96000
    f = d.deck.fetched[0]
    y = sf.read(f["path"])[0][:, 0]
    assert f["rate"] == want and abs(len(y) - 2 * want) < 100
    ideal = 0.25 * np.sin(2 * np.pi * 1000 * np.arange(len(y)) / want)
    assert np.abs(y - ideal)[2000:-2000].max() < 1e-4
    P.set_output_prefs(P.output()["id"], transport="opus-320")
    until(lambda: len(d.deck.fetched) > 1)
    assert d.deck.fetched[-1]["type"] == ("audio/mpeg" if isinstance(d, FakeSonos) else "audio/ogg")
    P.stop()


def test_a_speaker_that_goes_away(serve, device):  # noqa: F811
    s, d = serve((noise(44100 * 9, 16), 44100, "PCM_16")), device()
    P, about = choose(s, d)
    until(lambda: P.snapshot()["volume"] == 20)
    s.app.network.speakers.network[about["ref"]].hang_up()
    s.app.network.speakers.network[about["ref"]].host = "127.0.0.1:9"
    P.play(s.ids)
    until(lambda: P.state == "paused")
    assert "not answering" in P.notice["message"]
    s.app.network.forget(about["ref"])
    assert not s.app.db.get("network_speakers") and not s.app.network.speakers.network


def test_only_what_is_there_is_found(serve):  # noqa: F811
    s = serve((noise(4410, 16), 44100, "PCM_16"))
    assert s.app.network.find(["127.0.0.1:9", s.url.split("//")[1]]) == []


def test_the_web_guard_lets_speakers_fetch_songs_only(serve):  # noqa: F811
    s = serve((noise(4410, 16), 44100, "PCM_16"))

    def get(path):
        try:
            return urllib.request.urlopen(urllib.request.Request(s.url + path, headers={"Origin": "https://www.gstatic.com"})).status
        except urllib.error.HTTPError as e:
            return e.code
    assert get("/api/player") == 403 and get(f"/stream/{'0' * 40}.flac") == 404


def test_messages():
    m = cast.pack_message("sender-0", "receiver-0", "urn:x", "é" * 100)
    assert m[:4] == len(m[4:]).to_bytes(4, "big") and cast.unpack_message(m[4:]) == {1: 0, 2: "sender-0", 3: "receiver-0", 4: "urn:x", 5: 0, 6: "é" * 100}
    with pytest.raises(ValueError):
        cast.unpack_message(m[4:30])


# -- several at once -----------------------------------------------------


@pytest.fixture
def sonos_house(tmp_path):
    house = []
    for name in ("Kitchen", "Living room", "Bath"):
        (tmp_path / name).mkdir()
        FakeSonos(tmp_path / name, name=name, house=house)
    yield house
    for d in house:
        d.close()


def by_name(P):
    return {d["speaker_name"]: d for d in P.devices() if d["kind"] == "network"}


def test_ticked_sonos_players_play_together(serve, sonos_house):  # noqa: F811
    s = serve((noise(44100 * 40, 16), 44100, "PCM_16"), (noise(44100 * 40, 16), 44100, "PCM_16"))
    kitchen, living, bath = sonos_house
    bath.leader = living  # as somebody left them in the Sonos app
    s.app.network.find([kitchen.host])
    P, ids = s.app.player, {k: d["id"] for k, d in by_name(s.app.player).items()}
    assert set(ids) == {"Kitchen", "Living room", "Bath"}
    P.select_output(ids["Living room"])
    P.play(s.ids)
    until(lambda: living.deck.state == "PLAYING")
    assert bath.leader is bath  # only what is ticked plays
    P.set_room(ids["Kitchen"], True)
    until(lambda: kitchen.leader is living)
    assert [a for a, _ in living.deck.log].count("SetAVTransportURI") == 1  # the music was not interrupted
    until(lambda: len(r := P.snapshot()["rooms"]) == 2 and all(x["volume"] == 20 for x in r))
    P.set_volume(55, ids["Kitchen"])
    until(lambda: kitchen.deck.level == 55)
    assert living.deck.level == 20
    living.deck.level, kitchen.deck.level = 30, 44  # on the players themselves
    until(lambda: [r["volume"] for r in P.snapshot()["rooms"]] == [30, 44])
    P.next()
    until(lambda: living.deck.queue and living.deck.state == "PLAYING" and P.stream)
    assert kitchen.leader is living and not kitchen.deck.fetched
    P.pause()
    until(lambda: living.deck.state == "PAUSED_PLAYBACK")
    P.resume()
    until(lambda: living.deck.state == "PLAYING")
    P.set_room(ids["Living room"], False)  # the one that leads leaves
    until(lambda: kitchen.leader is kitchen and kitchen.deck.state == "PLAYING" and living.deck.state == "STOPPED")
    assert P.state == "playing" and not P.snapshot()["rooms"]
    P.set_room(ids["Bath"], True)
    until(lambda: bath.leader is kitchen)
    P.set_room(ids["Bath"], False)
    until(lambda: bath.leader is bath)
    assert P.state == "playing" and kitchen.deck.state == "PLAYING"


def test_sonos_chromecast_and_a_player_together(serve, sonos_house, tmp_path, monkeypatch):  # noqa: F811
    from test_rooms import Pi
    from test_sync import Card
    Card.log = {}
    monkeypatch.setattr("liner.alsa.Pcm", Card)
    s = serve((noise(44100 * 5, 16), 44100, "PCM_16"), (noise(44100 * 4, 24), 44100, "PCM_24"), (noise(48000 * 6, 16), 48000, "PCM_16"))
    (tmp_path / "cc").mkdir()
    cc, kitchen = FakeChromecast(tmp_path / "cc"), sonos_house[0]
    cc.deck.slow, kitchen.deck.slow = 0.8, 0.3
    s.app.network.find([kitchen.host, cc.host])
    P, ids = s.app.player, {k: d["id"] for k, d in by_name(s.app.player).items()}
    pi = Pi(s.url, "attic", "cccccccccccccccc", 0)
    try:
        until(lambda: P.speakers.connected("cccccccccccccccc"))
        P.select_output(ids["Kitchen"])
        P.play(s.ids)
        until(lambda: kitchen.deck.state == "PLAYING")
        P.set_room(pi.id, True)
        P.set_room(next(i for n, i in ids.items() if n.startswith("Chromecast")), True)
        assert P.output()["id"] == pi.id and P.state == "playing"  # the one that keeps time leads now
        P.play(s.ids)
        apart = []

        def look():
            now = P._now()
            if P.stream and 1 < now < P.stream["source"]["duration"] - 0.7 and len(kitchen.deck.queue) and len(cc.deck.queue):
                apart.append((P.index, round(kitchen.deck.now() - now, 2), round(cc.deck.now() - now, 2), round(now, 2)))
            return P.ended
        until(look, 30)
        assert {a[0] for a in apart} == {0, 1, 2}, apart  # also past the change of sample rate
        worst = [a for a in apart if max(abs(a[1]), abs(a[2])) > 0.35]
        assert not worst, (len(apart), worst[:3], worst[-3:], [b for a, b in zip(apart, apart[1:]) if abs(a[1] - b[1]) + abs(a[2] - b[2]) > 0.1])
        until(lambda: kitchen.deck.state == "STOPPED" and cc.deck.state == "STOPPED")
    finally:
        pi.leave()
        cc.close()
        time.sleep(0.3)
