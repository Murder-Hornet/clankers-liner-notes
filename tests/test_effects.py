"""The optional effects: they do what their knobs say, and nothing at all when they are off."""

import json
import time

import numpy as np
import pytest
import soundfile as sf
from test_engine import alsa_config, items, noise, rig  # noqa: F401

from liner import effects as fx
from liner import engine

RATE = 48000


def setup(**on):
    """A chain with these effects on, in this order: name=settings."""
    return fx.clean({"on": True, "chain": [{"id": k, "on": True, "set": v} for k, v in on.items()]})


def sine(freq, db, seconds=1.0, rate=RATE):
    y = 10 ** (db / 20) * np.sin(2 * np.pi * freq * np.arange(int(rate * seconds)) / rate)
    return np.repeat(y[:, None], 2, axis=1)


def run(x, config, rate=RATE, size=1024):
    """Through the chain in the engine's small steps, settled in with silence first."""
    c = fx.Chain(config, rate, x.shape[1])
    c.run(np.zeros((rate // 10, x.shape[1])))
    return np.concatenate([c.run(x[i:i + size].copy()) for i in range(0, len(x), size)])


def level(y, freq, rate=RATE):
    """dB of one frequency in the second half of the signal."""
    y = y[len(y) // 2:, 0]
    w = np.hanning(len(y))
    return 20 * np.log10(2 * abs(np.sum(y * w * np.exp(-2j * np.pi * freq * np.arange(len(y)) / rate))) / w.sum() + 1e-12)


def test_every_preset_is_within_its_limits():
    for kind, e in fx.EFFECTS.items():
        for name, s in e["presets"].items():
            assert fx.clean_settings(kind, s) == s, (kind, name)


def test_nonsense_becomes_a_usable_chain():
    ids = {"expander", "console", "parametric", "tube", "compressor"}
    for bad in (None, 5, [], {"on": 1, "chain": 7}, {"chain": [None, {"id": []}, {"id": "x"}, {"id": "tube", "on": 1, "set": 3}, {"id": "tube"}]},
                {"chain": [{"id": "parametric", "set": {"bands": [{"freq": "nan", "gain": 1e99, "q": -1, "kind": {}}, 4] * 50}}]}):
        c = fx.clean(bad)
        assert {e["id"] for e in c["chain"]} == ids and len(c["chain"]) == 5
        assert fx.clean(json.loads(json.dumps(c))) == c
        c["on"] = True
        for e in c["chain"]:
            e["on"] = True
        assert np.isfinite(run(sine(1000, -6, 0.1), c)).all()


def test_equalizers_follow_the_curve_that_is_drawn():
    for kind, s in (("console", dict(bass=9, mid=-7, treble=6, bassfreq=60, midfreq=700, lowcut=80, output=-3)),
                    ("parametric", {"output": 2, "bands": [
                        dict(kind="bell", freq=1000, gain=-9, q=4), dict(kind="lowshelf", freq=90, gain=6), dict(kind="highshelf", freq=8000, gain=-5),
                        dict(kind="notch", freq=3000, q=2), dict(kind="highcut", freq=15000, q=0.7), dict(kind="bell", freq=200, gain=20, on=False)]})):
        config = setup(**{kind: s})
        s = next(e["set"] for e in config["chain"] if e["id"] == kind)
        x = np.zeros((RATE, 2))
        x[0] = 0.01
        got = np.fft.rfft(run(x, config)[:, 0]) / 0.01
        z = np.exp(-2j * np.pi * np.arange(len(got)) / RATE)
        want = 10 ** (s["output"] / 20)
        for f in fx.filters_of(kind, s):
            b0, b1, b2, a1, a2 = fx.biquad(*f, RATE)
            want = want * (b0 + b1 * z + b2 * z * z) / (1 + a1 * z + a2 * z * z)
        assert np.allclose(abs(got), abs(want), atol=1e-3)
    bell = fx.biquad("bell", 1000, 6, 1, RATE)
    z = np.exp(-2j * np.pi * 1000 / RATE)
    assert 20 * np.log10(abs((bell[0] + bell[1] * z + bell[2] * z * z) / (1 + bell[3] * z + bell[4] * z * z))) == pytest.approx(6, abs=1e-6)


def test_compressor_holds_back_the_loud_and_lifts_the_quiet():
    c = setup(compressor=dict(threshold=-30, ratio=4, knee=0, boost=10, attack=1, release=200, mix=100, ceiling=0))
    quiet, loud = level(run(sine(1000, -50), c), 1000), level(run(sine(1000, -10), c), 1000)
    assert quiet == pytest.approx(-40, abs=0.1)
    assert loud == pytest.approx(-30 + 20 / 4 + 10, abs=0.6)
    assert level(run(sine(1000, -10), setup(compressor=dict(threshold=-30, ratio=4, boost=10, mix=0, ceiling=0))), 1000) == pytest.approx(-10, abs=0.1)


def test_nothing_gets_past_the_limit():
    x = np.random.default_rng(3).normal(0, 1, (RATE, 2)) * np.repeat([[0.05], [2.0]], RATE // 2, axis=0)
    for ceiling in (0, -1, -12):
        y = run(x, setup(compressor=dict(threshold=0, ratio=1, boost=20, ceiling=ceiling)))
        assert abs(y).max() <= 10 ** (ceiling / 20) and abs(y).max() > 0.8 * 10 ** (ceiling / 20)
    y = run(sine(100, -6), setup(console=dict(bass=16)))  # an equalizer alone cannot clip either
    assert abs(y).max() <= 1.0


def test_limiter_leaves_what_is_below_it_alone():
    x = sine(440, -3)
    y, late = run(x, setup(compressor=dict(threshold=0, ratio=1, boost=0, ceiling=0))), 2 * (RATE * 3 // 2000)
    assert np.allclose(y[late:], x[:-late], atol=1e-9)


def test_expander_moves_loud_and_quiet_apart():
    s = dict(ratio=1.5, punch=0, range=12, speed=50, memory=30, output=0)
    x = np.concatenate([sine(1000, -20, 6), sine(1000, -10, 1), sine(1000, -20, 1)])
    y = run(x, setup(expander=s))
    loud, quiet = level(y[int(6.2 * RATE):int(6.9 * RATE)], 1000), level(y[int(7.4 * RATE):], 1000)
    assert loud - quiet == pytest.approx(15, abs=0.5)
    y = run(x, setup(expander={**s, "range": 1, "memory": 3}))
    assert level(y[int(6.2 * RATE):int(6.9 * RATE)], 1000) == pytest.approx(-9, abs=0.05)  # never more than Range


def test_expander_brings_hits_back():
    bed = np.random.default_rng(5).normal(0, 0.05, (RATE * 3, 2))
    beat = np.exp(-(np.arange(len(bed)) % (RATE // 2)) / (0.03 * RATE))[:, None]
    x = np.clip(bed + bed * 8 * beat, -0.15, 0.15)  # hits flattened by a limiter
    y = run(x, setup(expander=dict(ratio=1, punch=6, output=0)))
    crest = lambda v: 20 * np.log10(abs(v[RATE:]).max() / v[RATE:].std())  # noqa: E731
    assert crest(y) > crest(x) + 2
    tone = run(sine(50, -12, 2), setup(expander=dict(ratio=1, punch=12, output=0)))
    assert level(tone, 50) == pytest.approx(-12, abs=0.1) and level(tone, 150) < -60  # a steady bass note stays clean


def test_expander_settles_and_can_be_blended_out():
    assert level(run(sine(1000, -25, 12), setup(expander=dict(ratio=2, memory=1, output=0)))[-RATE:], 1000) == pytest.approx(-25, abs=0.1)
    x = noise(20000, 24) / 2 ** 33
    late = 288 + 72  # its own look-ahead and that of the last limiter
    assert np.allclose(run(x, setup(expander=dict(mix=0, output=0)))[late:], x[:-late], atol=1e-9)


def test_tube_adds_the_overtones_it_promises():
    def tones(**s):
        y = run(sine(1000, -12), setup(tube=dict(drive=12, edge=0, mix=100, **s)))
        return [level(y, 1000 * n) for n in (1, 2, 3)]
    first, second, third = tones(warmth=0)
    assert abs(first + 12) < 1 and second < -100 and third > -50  # as loud as before; only odd overtones
    assert tones(warmth=80)[1] > -45
    y = run(sine(1000, -12), setup(tube=dict(warmth=80, drive=20)))
    assert abs(y[RATE // 2:].mean()) < 1e-3  # no offset
    assert abs(level(run(sine(1000, -20), setup(tube=dict(mix=0, body=0))), 1000) + 20) < 0.02


def test_hifi_tubes_stay_subtle_and_true_to_their_kind():
    tube = fx.EFFECTS["tube"]
    assert fx.clean_settings("tube", None) == tube["presets"]["300B single-ended"]
    assert sorted(n for names in tube["groups"].values() for n in names) == sorted(tube["presets"])

    def added(name, db):
        y = run(sine(1000, db), setup(tube=tube["presets"][name]))
        return [100 * 10 ** ((level(y, 1000 * n) - level(y, 1000)) / 20) for n in (2, 3)]
    for group, names in tube["groups"].items():
        for name in names:
            second, third = added(name, -12)
            if "Guitar" in group:
                assert max(second, third) > 2
                continue
            assert 0.1 < max(second, third) < 3.1, name
            assert (third > 1.5 * second) if "push-pull" in group else (second > 10 * third), name
            assert max(added(name, -30)) < max(second, third) / 4  # quiet music is cleaner, as on the real thing


def test_tube_keeps_overtones_from_folding_back():
    y = run(sine(9000, -6), setup(tube=dict(drive=12, warmth=0, edge=0, mix=100)))
    assert level(y, 48000 - 5 * 9000) < -75  # the fifth overtone would land at 3 kHz


@pytest.mark.parametrize("rate,channels", [(44100, 2), (96000, 6), (192000, 2), (8000, 1)])
def test_step_size_makes_no_difference(rate, channels):
    x = np.random.default_rng(1).normal(0, 0.2, (9000, channels))
    c = setup(expander={}, tube={}, console=dict(bass=5, lowcut=80), compressor={}, parametric=dict(bands=[dict(kind="bell", freq=20000, gain=9)]))
    assert np.allclose(run(x, c, rate, 9000), run(x, c, rate, 777), atol=1e-12)


def test_order_matters():
    s = dict(tube=dict(drive=24), console=dict(bass=12))
    a, b = run(sine(100, -12), setup(**s)), run(sine(100, -12), setup(**dict(reversed(s.items()))))
    assert abs(a - b).max() > 0.05


def test_turning_knobs_and_switching_does_not_click():
    p, x = fx.Processor(RATE, 2, 24), (sine(200, -12, 2) * 2 ** 31).astype(np.int32)
    out = []
    for i in range(0, len(x), 1024):
        k = i // 1024
        config = None if k < 10 or k > 80 else setup(console=dict(bass=k % 7), compressor=dict(boost=3 + k % 5, threshold=0)) if k < 40 \
            else setup(tube=dict(drive=k % 9), console=dict(bass=2))
        if config is None and p.idle:
            p.pass_by(x[i:i + 1024])
        out.append(p.run(x[i:i + 1024], config))
    y = np.concatenate(out)
    assert np.array_equal(y[:10 * 1024], x[:10 * 1024]) and np.array_equal(y[82 * 1024:], x[82 * 1024:]) and p.idle
    click = abs(np.diff(y[:, 0] / 2 ** 31, 3)).max()  # a 200 Hz tone is smooth, however loud; a jump is not
    assert click < 0.004


def test_rounding_to_16_bits_is_dithered():
    p = fx.Processor(RATE, 2, 16)
    c = setup(console=dict(mid=0.0))
    x = (sine(1000, -100, 2) * 2 ** 31).astype(np.int32)  # smaller than one step of 16 bits
    y = np.concatenate([p.run(x[i:i + 1024], c) for i in range(0, len(x), 1024)])
    assert not (y & 0xFFFF).any()
    assert level(y / 2 ** 31, 1000) == pytest.approx(-100, abs=1.5)


def test_engine_switches_effects_while_playing(rig, tmp_path, monkeypatch):  # noqa: F811
    x = noise(44100 * 4, 24) >> 3 >> 8 << 8
    sf.write(tmp_path / "a.wav", x[:88200], 44100, subtype="PCM_24")
    sf.write(tmp_path / "b.wav", x[88200:], 44100, subtype="PCM_24")
    a, b = items(tmp_path / "a.wav", tmp_path / "b.wav")
    e, count = rig.engine, [0]
    fit, on = engine.fit_channels, setup(tube=dict(drive=6))

    def counted(part, channels):  # the test device takes everything at once, so go by amount
        count[0] += len(part)
        e.effects = on if 30000 < count[0] < 130000 else None
        return fit(part, channels)
    monkeypatch.setattr(engine, "fit_channels", counted)
    e.cmd_play(a, 0, [b])
    got = rig.finish()
    assert np.array_equal(got[:30000], x[:30000])
    assert not np.array_equal(got[60000:61000], x[60000:61000])
    assert np.array_equal(got[140000:len(x)], x[140000:])  # and nothing was lost or added on the way


def test_engine_with_everything_off_is_bit_exact(rig, tmp_path):  # noqa: F811
    x = noise(44100, 24)
    sf.write(tmp_path / "a.wav", x, 44100, subtype="PCM_24")
    c = setup(tube={}, compressor={})
    rig.engine.cmd_effects({**c, "on": False})
    rig.engine.cmd_play(items(tmp_path / "a.wav")[0])
    assert np.array_equal(rig.finish()[:len(x)], x)


def test_engine_plays_the_last_moment_of_the_effects(rig, tmp_path):  # noqa: F811
    x = np.zeros((44100, 2))
    x[-1] = 0.5  # held back by the limiter, so it leaves after the song has ended
    sf.write(tmp_path / "a.wav", x, 44100, subtype="PCM_24")
    rig.engine.cmd_effects(setup(console={}, tube=dict(mix=0), expander=dict(ratio=1, punch=0, output=0), compressor=dict(threshold=0, ratio=1, boost=0, ceiling=0)))
    rig.engine.cmd_play(items(tmp_path / "a.wav")[0])
    got = rig.finish()
    assert abs(got[44100:] / 2 ** 31).max() == pytest.approx(0.5, abs=0.02)  # the tube's filters spread a lone click a little


def test_server_keeps_and_shares_the_settings(tmp_path):
    import asyncio

    from aiohttp.test_utils import TestClient, TestServer

    from liner.server import App
    app = App(tmp_path, 4699)
    app.db.set("online", False)
    app.db.set("receiver_auto", False)
    sent = []
    app.player._send_here = lambda cmd, **kw: sent.append((cmd, kw))

    async def go():
        async with TestClient(TestServer(app.build())) as c, c.ws_connect("/ws") as ws:
            while "hello" not in (hello := await ws.receive_json(timeout=5)):
                pass
            assert hello["effects"]["on"] is False and len(hello["effects"]["chain"]) == 5
            want = setup(tube=dict(drive=99), compressor={})
            assert (await c.post("/api/effects", json={**want, "by": "me"})).status == 200
            while "effects" not in (m := await ws.receive_json(timeout=5)):
                pass
            assert m["effects"] == want and m["effects_by"] == "me" and want["chain"][0]["set"]["drive"] == 36
            assert sent[-1] == ("effects", {"effects": want}) and app.db.get("effects") == want
            save = lambda **b: c.post("/api/effects/preset", json=b)  # noqa: E731
            own = await (await save(id="tube", name="  My   amp ", set={"drive": 3})).json()
            assert own["tube"]["My amp"]["drive"] == 3 and (await (await c.get("/api/effects")).json())["own"] == own
            assert (await (await c.get("/api/effects")).json())["now"] == want
            assert (await save(id="tube", name="Fully overdriven", set={})).status == 400  # taken by a built-in one
            assert (await save(id="nope", name="x", set={})).status == 400
            assert (await (await save(id="tube", name="My amp", set=None)).json()) == {"tube": {}}
    asyncio.run(go())
    app.player.close()


def test_dsd_is_only_converted_while_effects_are_on(tmp_path):
    from liner.db import Database
    from liner.player import Player
    db = Database(tmp_path / "x.db")
    db.set("output", {"id": "hw:X", "name": "X", "kind": "hardware", "card_index": None})
    db.set("device_prefs", {"hw:X": {"dop": True}})
    p = Player(db, lambda **_: None, lambda _: None)
    assert p.device_config()["dop"]
    p.set_effects(setup(tube={}))
    assert not p.device_config()["dop"] and p.output()["dop"]
    p.set_effects({**setup(tube={}), "on": False})
    assert p.device_config()["dop"]
    p.close()


def test_browsers_make_the_same_sound(tmp_path):
    """Needs Chromium. Compares its version of every effect with ours."""
    import asyncio
    import shutil
    import subprocess

    import aiohttp
    from aiohttp.test_utils import TestServer

    from liner.server import App
    program = shutil.which("chromium") or shutil.which("google-chrome")
    if not program:
        pytest.skip("no Chromium here")
    app = App(tmp_path / "data", 4698)
    app.db.set("online", False)
    app.db.set("receiver_auto", False)
    curves = [("console", dict(bass=9, mid=-7, treble=6, lowcut=80)), ("parametric", fx.EFFECTS["parametric"]["presets"]["Small speakers"])]
    curves = [(k, fx.clean_settings(k, s)) for k, s in curves]
    freqs = [30, 100, 440, 1000, 5000, 12000, 19000]
    tubes = [fx.clean_settings("tube", s) for s in fx.EFFECTS["tube"]["presets"].values()]
    tones = [("console", dict(bass=6, bassfreq=110, mid=4, treble=-5, output=1), 1000, -20), ("tube", dict(drive=12, warmth=60), 1000, -14),
             ("compressor", dict(threshold=-30, ratio=4, knee=0, boost=6, attack=5, release=200), 1000, -45),
             ("compressor", dict(threshold=-30, ratio=4, knee=12, boost=6, attack=5, release=200, mix=50), 1000, -50),
             ("compressor", dict(threshold=-30, ratio=4, knee=0, boost=0, attack=5, release=300), 1000, -6),
             ("expander", dict(ratio=2, punch=5, range=9, speed=60, memory=20, mix=80, output=-2), 1000, -30),
             ("expander", dict(ratio=1.5, punch=5, range=18, speed=300, memory=2, output=-2), 1000, -8),
             ("parametric", {"bands": [dict(kind="lowcut", freq=900, q=2), dict(kind="notch", freq=3000, q=1), dict(kind="highcut", freq=1500, q=0.6)]}, 1000, -12)]
    tones = [(setup(**{k: s}), f, db) for k, s, f, db in tones]
    script = """(async () => { const m = await import('/js/effects.js'), {curves, freqs, tubes, tones} = %s;
      const sound = []; for (const [config, f, db] of tones) {
        const ctx = new OfflineAudioContext(2, 96000, 48000), rack = new m.Rack(ctx), o = new OscillatorNode(ctx, {frequency: f}), g = new GainNode(ctx, {gain: 10 ** (db / 20)});
        rack.path = null; rack.input.disconnect(); rack.set(config); o.connect(g).connect(rack.input); rack.output.connect(ctx.destination); o.start();
        const x = (await ctx.startRendering()).getChannelData(0).slice(48000);
        sound.push([1, 2, 3].map(n => { let a = 0, b = 0; x.forEach((v, i) => { const w = 2 * Math.PI * f * n * i / 48000; a += v * Math.cos(w); b += v * Math.sin(w); }); return 20 * Math.log10(2 * Math.hypot(a, b) / x.length + 1e-9); }));
      }
      return JSON.stringify({ curves: curves.map(([id, s]) => m.response(m.filtersOf(id, s), freqs, 48000)), sound,
        overtones: tubes.map(m.overtones), tubes: tubes.map(s => { const f = m.tubeShape(s); return [-3, -0.5, -0.01, 0.2, 1].map(f); }) }); })()""" % json.dumps(
        dict(curves=curves, freqs=freqs, tubes=tubes, tones=tones))

    async def go():
        async with TestServer(app.build()) as server, aiohttp.ClientSession() as s:
            p = subprocess.Popen([program, "--headless=new", "--no-sandbox", "--disable-gpu", "--remote-debugging-port=0",
                                  f"--user-data-dir={tmp_path / 'chrome'}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                port = tmp_path / "chrome" / "DevToolsActivePort"
                for _ in range(150):
                    if port.exists() and port.read_text().strip():
                        break
                    await asyncio.sleep(0.1)
                base = f"http://127.0.0.1:{port.read_text().split()[0]}/json/new?{server.make_url('/')}"
                page = await (await s.put(base)).json(content_type=None)
                async with s.ws_connect(page["webSocketDebuggerUrl"], max_msg_size=0) as ws:
                    await asyncio.sleep(1.5)
                    await ws.send_json({"id": 1, "method": "Runtime.evaluate", "params": {"expression": script, "awaitPromise": True, "returnByValue": True}})
                    while (r := await ws.receive_json(timeout=30)).get("id") != 1:
                        pass
                    assert "exceptionDetails" not in r["result"], r
                    return json.loads(r["result"]["result"]["value"])
            finally:
                p.terminate()
                p.wait(10)
    got = asyncio.run(go())
    app.player.close()
    for (kind, s), theirs in zip(curves, got["curves"]):
        z = np.exp(-2j * np.pi * np.array(freqs) / RATE)
        ours = 1
        for f in fx.filters_of(kind, s):
            b0, b1, b2, a1, a2 = fx.biquad(*f, RATE)
            ours = ours * (b0 + b1 * z + b2 * z * z) / (1 + a1 * z + a2 * z * z)
        assert np.allclose(theirs, 20 * np.log10(abs(ours)), atol=1e-6)
    for s, theirs in zip(tubes, got["tubes"]):
        p = np.array(fx.tube_curve(s))
        assert np.allclose(theirs, [fx._lib.fx_shape(x, p.ctypes.data) for x in (-3, -0.5, -0.01, 0.2, 1)], atol=1e-9)
    for s, theirs in zip(tubes, got["overtones"]):
        y = run(sine(1000, 20 * np.log10(0.25)), setup(tube={**s, "body": 0, "top": 20000}))
        assert theirs == pytest.approx([100 * 10 ** ((level(y, 1000 * n) - level(y, 1000)) / 20) for n in (2, 3)], rel=0.03, abs=0.01)
    for (config, f, db), theirs in zip(tones, got["sound"]):
        y = run(sine(f, db, 2), config)
        ours = [level(y, f * n) for n in (1, 2, 3)]
        kind = config["chain"][0]["id"]
        print(kind, np.round(ours, 2), np.round(theirs, 2))
        assert theirs[0] == pytest.approx(ours[0], abs=1.0 if kind == "compressor" else 0.1), (kind, db)
        if kind == "tube":
            assert theirs[1:] == pytest.approx(ours[1:], abs=0.3)


def test_effects_play_on_outputs_that_lag_behind(rig, tmp_path, monkeypatch):  # noqa: F811
    """Bluetooth headphones report a delay of their own, which must not count as a full buffer."""
    from liner import alsa
    pcm = next(v for v in vars(alsa).values() if isinstance(v, type) and hasattr(v, "delay"))
    real = pcm.delay
    monkeypatch.setattr(pcm, "delay", lambda self: real(self) + self.rate // 4 if rig.engine.active else 0)
    written, write = [0], pcm.write
    monkeypatch.setattr(pcm, "write", lambda self, data, n: (written.__setitem__(0, written[0] + n), write(self, data, n))[1])
    sf.write(tmp_path / "a.wav", noise(44100, 24), 44100, subtype="PCM_24")
    rig.engine.cmd_effects(setup(tube={}))
    rig.engine.cmd_play(items(tmp_path / "a.wav")[0])
    until = time.monotonic() + 5
    while written[0] < 44100 and time.monotonic() < until:
        time.sleep(0.02)
    rig.engine.cmd_stop()
    assert written[0] >= 44100
