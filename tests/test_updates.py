"""Updating the server: asking GitHub, fetching, and the script that swaps versions."""

import io
import json
import os
import subprocess
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from liner import __version__, updates
from liner.db import Database

ROOT = Path(__file__).resolve().parent.parent
SHA = "a" * 40


def pack(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as t:
        for name, text in files.items():
            i = tarfile.TarInfo(f"project-{SHA}/{name}")
            i.size, i.mode = len(text), 0o755
            t.addfile(i, io.BytesIO(text.encode()))
    return out.getvalue()


@pytest.fixture
def github(monkeypatch):
    class H(BaseHTTPRequestHandler):
        version, status, files, asked = "99.0.1", 200, None, []

        def log_message(self, *a):
            pass

        def do_GET(self):
            H.asked.append((self.path, dict(self.headers)))
            said = f'"""x"""\n__version__ = "{H.version}"\n'
            data = (SHA.encode() if "/commits/" in self.path else said.encode() if self.path.endswith("__init__.py") else
                    pack({"liner/__init__.py": said, "packaging/install-server.sh": "#!/bin/sh\n", "packaging/update-server.sh": "#!/bin/sh\n", **(H.files or {})}))
            self.send_response(H.status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    H.asked = []
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    for what in ("API", "RAW", "CODE"):
        monkeypatch.setattr(updates, what, f"http://127.0.0.1:{s.server_port}")
    yield H
    s.shutdown()


@pytest.fixture
def u(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    (tmp_path / "server").mkdir()
    said = []
    x = updates.Updates(Database(tmp_path / "data/liner.db"), tmp_path / "data", 4680, lambda **k: said.append(k["update"]), tmp_path / "server")
    monkeypatch.setattr(x, "obstacle", lambda: None)
    x.said = said
    return x


def until(check, seconds=8):
    end = time.time() + seconds
    while not check():
        assert time.time() < end, "it did not happen"
        time.sleep(0.02)


def test_checking(u, github):
    assert not u.snapshot()["available"] and u.snapshot()["version"] == __version__
    s = u.check()
    assert s["available"] and s["latest"] == "99.0.1" and time.time() - s["checked"] < 5 and s["phase"] is None
    assert [x["phase"] for x in u.said] == ["checking", None]
    assert all(set(h) <= {"Host", "User-Agent", "Accept", "Connection", "Accept-Encoding"} for _, h in github.asked)  # nothing about us
    for same_or_older in (__version__, "0.9.12"):
        github.version = same_or_older
        assert not u.check()["available"]
    with pytest.raises(ValueError, match="up to date"):
        u.install()
    github.status = 403
    with pytest.raises(ValueError, match="an hour"):
        u.check()
    assert u.snapshot()["phase"] is None and u.snapshot()["latest"] == "0.9.12"


def test_once_a_day(u, github, monkeypatch):
    waits = iter([False] * 4 + [True])
    monkeypatch.setattr(u._stop, "wait", lambda s: next(waits))
    u._daily()
    assert len(github.asked) == 2  # one check, two questions
    u.db.set("update_known", {**u.db.get("update_known"), "tried": time.time() - 86500})
    waits = iter([False, True])
    u._daily()
    assert len(github.asked) == 4
    u.db.set("update_known", {"tried": 0})
    u.set_daily(False)
    waits = iter([False, True])
    u._daily()
    assert len(github.asked) == 4


def test_fetching_and_handing_over(u, github, monkeypatch):
    handed = []
    monkeypatch.setattr(u, "_hand_over", lambda work, version: handed.append((work, version)))
    u.check()
    u.install()
    with pytest.raises(ValueError, match="under way"):
        u.install()
    until(lambda: handed)
    work, version = handed[0]
    assert version == "99.0.1" and work.parent == u.home.parent and (work / "new/liner/__init__.py").exists() and (work / "update-server.sh").exists()
    assert [x["phase"] for x in u.said][-2:] == ["downloading", "installing"]
    u._stop.set()


@pytest.mark.parametrize("files", [{"liner/__init__.py": '__version__ = "99.0.0"\n'}, {"../../evil": "x"}])
def test_a_wrong_download_changes_nothing(u, github, files):
    u.check()
    github.files = files
    u.install()
    until(lambda: u.error)
    assert "Nothing was changed" in u.error and u.phase is None
    assert sorted(p.name for p in u.home.parent.iterdir()) == ["data", "server"] and not any(u.home.iterdir())


def test_what_cannot_update_itself(tmp_path, monkeypatch):
    make = lambda home: updates.Updates(Database(tmp_path / "x.db"), tmp_path, 1, home=home)  # noqa: E731
    home = tmp_path / "my server"
    (home / ".git").mkdir(parents=True)
    assert "git pull" in make(home).obstacle()
    (home / ".git").rmdir()
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    assert "install-server.sh" in make(home).obstacle()
    monkeypatch.setenv("INVOCATION_ID", "1")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    (tmp_path / "cfg/systemd/user").mkdir(parents=True)
    (tmp_path / "cfg/systemd/user/liner.service").write_text(f"[Service]\nWorkingDirectory={home}\n")
    monkeypatch.setattr(updates.shutil, "which", lambda x, path=None: x)
    assert make(home).obstacle() is None
    with pytest.raises(ValueError):
        make(home).install()


INSTALL = """#!/bin/sh
cd "$(dirname "$0")/.."
echo "$(cat liner/version)" >> ../installs
[ -e ../server.pid ] && kill "$(cat ../server.pid)" 2>/dev/null
[ -e liner/broken ] && exit %d
nohup .venv/bin/python -c "
import http.server, json, sys
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(json.dumps({'version': open('liner/version').read().strip()}).encode())
http.server.HTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()
" "$(cat ../port)" >/dev/null 2>&1 &
echo $! > ../server.pid
"""


@pytest.mark.parametrize("broken", [None, "installer fails", "never answers"])
def test_the_script_swaps_and_goes_back(tmp_path, broken):
    import sys
    from test_speaker import free_port
    top = tmp_path / "a folder"
    here, work = top / "server", top / "work"
    code = 1 if broken == "installer fails" else 0
    for where, version in ((here, "1.0"), (work / "new", "2.0")):
        (where / "liner").mkdir(parents=True)
        (where / "packaging").mkdir()
        (where / "liner/version").write_text(version)
        (where / "packaging/install-server.sh").write_text(INSTALL % code)
        (where / "packaging/install-server.sh").chmod(0o755)
    (work / "new/added").write_text("only in 2.0")
    (work / "new/.hidden").write_text("2.0")
    (here / ".hidden").write_text("1.0")
    (here / "Music").mkdir()
    (here / "Music/song.flac").write_text("mine")
    (here / ".venv/bin").mkdir(parents=True)
    (here / ".venv/bin/python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    (here / ".venv/bin/python").chmod(0o755)
    if broken:
        (work / "new/liner/broken").write_text("")
    port = free_port()
    (top / "port").write_text(str(port))
    try:
        r = subprocess.run(["sh", str(ROOT / "packaging/update-server.sh"), str(here), str(work), "2.0", str(port), str(top / "result.json")],
                           env={**os.environ, "LINER_UPDATE_PATIENCE": "10" if not broken else "2"}, capture_output=True, text=True, timeout=50)
        now = "1.0" if broken else "2.0"
        assert r.returncode == (1 if broken else 0), r.stderr
        assert json.loads((top / "result.json").read_text()) == {"ok": not broken, "version": "2.0"}
        assert (here / "liner/version").read_text() == now and (here / ".hidden").read_text() == now
        assert (here / "added").exists() is not bool(broken)
        assert (here / "Music/song.flac").read_text() == "mine" and (here / ".venv/bin/python").exists()
        assert (top / "installs").read_text().split() == (["2.0", "1.0"] if broken else ["2.0"])
        assert not work.exists()
    finally:
        if (top / "server.pid").exists():
            subprocess.run(["kill", (top / "server.pid").read_text().strip()], capture_output=True)


def test_the_new_version_tells_how_it_went(tmp_path):
    (tmp_path / "update-result.json").write_text('{"ok": false, "version": "2.0"}')
    x = updates.Updates(Database(tmp_path / "x.db"), tmp_path, 1, home=tmp_path)
    assert x.snapshot()["result"]["ok"] is False and not (tmp_path / "update-result.json").exists()
