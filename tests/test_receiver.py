"""Yamaha receiver volume, against a simulated RX-A840."""

import pytest
from fake_yamaha import FakeYamaha

from liner import receiver
from liner.db import Database
from liner.receiver import Receiver, clean_address, describe


@pytest.fixture
def amp():
    a = FakeYamaha()
    yield a
    a.close()


@pytest.fixture
def rx(tmp_path, amp):
    r = Receiver(Database(tmp_path / "x.db"))
    r.configure(amp.host)
    return r


def test_connecting_reads_the_model_and_changes_nothing(rx, amp):
    s = rx.snapshot()
    assert (s["name"], s["volume"], s["online"], s["on"]) == ("Yamaha RX-A840", -40.0, True, True)
    assert amp.puts == []


def test_steps(rx, amp):
    assert rx.step(1)["volume"] == -39.0 and amp.volume == -390
    assert rx.step(-0.5)["volume"] == -39.5 and amp.volume == -395


def test_one_request_can_never_jump_far(rx, amp):
    rx.step(50)
    assert amp.volume == -370


def test_never_louder_than_the_limit(rx, amp):
    amp.volume = -205
    assert rx.step(1)["volume"] == -20.0
    with pytest.raises(ValueError, match="loudest"):
        rx.step(1)
    assert amp.volume == -200


def test_knob_already_above_the_limit(rx, amp):
    amp.volume = -100  # turned up by hand
    with pytest.raises(ValueError, match="loudest"):
        rx.step(1)
    assert amp.volume == -100
    assert rx.step(-1)["volume"] == -11.0


def test_follows_the_knob_between_steps(rx, amp):
    rx.step(1)
    rx._aim = (rx._aim[0], rx._aim[1] - 5)
    amp.volume = -600
    assert rx.step(1)["volume"] == -59.0


def test_bottom_of_the_range(rx, amp):
    amp.volume = -800
    rx.step(-3)
    assert amp.volume == -805


def test_mute(rx, amp):
    assert rx.mute(True)["muted"] and amp.muted == "On"
    assert not rx.mute(False)["muted"]


def test_standby_and_switched_off(rx, amp):
    amp.on = False
    with pytest.raises(ValueError, match="standby"):
        rx.step(1)
    assert rx.snapshot()["on"] is False
    amp.close()
    assert rx.refresh()["online"] is False
    with pytest.raises(ValueError, match="not answering"):
        rx.step(1)


def test_updates_are_pushed_only_on_change(tmp_path, amp):
    sent = []
    r = Receiver(Database(tmp_path / "x.db"), lambda **k: sent.append(k["receiver"]))
    r.configure(amp.host)
    sent.clear()
    r.refresh()
    assert sent == []
    amp.volume = -300
    r.refresh()
    assert [s["volume"] for s in sent] == [-30.0]


def test_a_failed_connection_is_not_saved(tmp_path):
    r = Receiver(Database(tmp_path / "x.db"))
    with pytest.raises(ValueError):
        r.configure("127.0.0.1:1")
    assert r.snapshot() is None


def test_limit_and_forget(rx):
    assert rx.configure(limit=-30)["limit"] == -30
    for bad in (40, float("nan")):
        with pytest.raises(ValueError):
            rx.configure(limit=bad)
    rx.forget()
    assert rx.snapshot() is None


@pytest.mark.parametrize("text,ok", [
    ("192.168.1.40", "192.168.1.40"), (" http://10.0.0.5/ ", "10.0.0.5"), ("yamaha.local", "yamaha.local"),
    ("8.8.8.8", None), ("example.com", None), ("evil.com/x", None), ("a@192.168.1.4", None),
    ("192.168.1.4:99999", None), ("", None), ("0.0.0.0", None)])
def test_only_home_addresses(text, ok):
    if ok:
        assert clean_address(text) == ok
    else:
        with pytest.raises(ValueError):
            clean_address(text)


def test_discovery_ignores_links_to_other_machines():
    assert describe("http://192.168.1.9/desc.xml", "192.168.1.8") is None
    assert describe("https://192.168.1.9/desc.xml", "192.168.1.9") is None
    assert receiver.half(-30.26) == -30.5


def seeker(tmp_path, found):
    """A Receiver whose network search returns whatever is in `found`."""
    calls = []
    r = Receiver(Database(tmp_path / "s.db"),
                 search=lambda: calls.append(1) or [{"host": h} for h in found])
    return r, calls


def test_connects_by_itself(tmp_path, amp):
    r, _ = seeker(tmp_path, [amp.host])
    r.tick()
    assert r.snapshot()["name"] == "Yamaha RX-A840" and r.snapshot()["limit"] == -20
    assert amp.puts == []


def test_does_not_guess_between_two(tmp_path, amp):
    r, _ = seeker(tmp_path, [amp.host, "127.0.0.1:1"])
    r.tick()
    assert r.snapshot() is None


def test_removing_stops_the_search_until_asked(tmp_path, amp):
    r, calls = seeker(tmp_path, [amp.host])
    r.tick()
    r.forget()
    r._next_search = 0
    r.tick()
    assert r.snapshot() is None and len(calls) == 1
    r.configure(amp.host)
    assert r.auto


def test_removing_during_a_search_wins(tmp_path, amp):
    r, _ = seeker(tmp_path, [])
    r.search = lambda: r.forget() or [{"host": amp.host}]
    r.tick()
    assert r.snapshot() is None


def test_follows_a_new_address_and_keeps_the_limit(tmp_path):
    old, new, found = FakeYamaha(), FakeYamaha(), []
    r, _ = seeker(tmp_path, found)
    r.configure(old.host, limit=-30)
    old.close()
    found.append(new.host)
    r.tick()
    assert r.snapshot()["host"] == old.host  # one missed answer is not enough
    r.tick()
    s = r.snapshot()
    assert (s["host"], s["limit"], s["online"]) == (new.host, -30, True)
    new.close()


def test_another_model_starts_from_the_safe_limit(tmp_path, amp):
    r, _ = seeker(tmp_path, [])
    r.db.set("receiver", {"host": "127.0.0.1:1", "name": "Yamaha RX-V999", "limit": 0.0})
    assert r.configure(amp.host)["limit"] == -20


def test_searches_are_spaced_and_only_while_in_use(tmp_path):
    r, calls = seeker(tmp_path, [])
    r.tick()
    r.tick()
    assert len(calls) == 1
    r.watched = lambda: False
    r.tick()
    assert len(calls) == 1
    r.watched = lambda: True
    r.tick()
    assert len(calls) == 2


def test_sweep_picks_only_the_receiver(amp):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading
    other = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)  # some other web server
    threading.Thread(target=other.serve_forever, daemon=True).start()
    got = receiver.sweep([amp.host, "127.0.0.1:1", f"127.0.0.1:{other.server_port}"])
    other.shutdown()
    other.server_close()
    assert [(d["host"], d["model"]) for d in got] == [(amp.host, "RX-A840")]
    assert amp.puts == []


def test_neighbours_are_private_and_few():
    import ipaddress
    hosts = receiver.neighbours()
    assert len(hosts) <= 254 and all(ipaddress.ip_address(h).is_private for h in hosts)
