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
    with pytest.raises(ValueError, match="in step"):
        P.set_room(P.output()["id"], True) or P.db.set("output", None) or P.db.set(
            "output", {"id": "x", "kind": "hardware", "name": "x"}) or P.set_room(f"{about['ref']}|{about['type']}", True)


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
