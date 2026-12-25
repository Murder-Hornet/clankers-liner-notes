"""Keeps the server itself up to date.

Once a day, or when asked, it looks at the project on GitHub. If the version there is newer,
someone can press a button: the new version is downloaded next to this one, and a small script,
outside this process, puts it in place and restarts the server. If the new version does not
answer, the script puts the old one back. The music index is not touched.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from . import __version__

log = logging.getLogger("liner.updates")
REPO, BRANCH = "Murder-Hornet/clankers-liner-notes", "main"
API, RAW, CODE = "https://api.github.com", "https://raw.githubusercontent.com", "https://codeload.github.com"
DAY = 86400
MOST = 200 << 20  # bytes; far more than the project has
HERE = Path(__file__).resolve().parent.parent
PATH = os.pathsep.join([str(Path.home() / ".local/bin"), str(Path.home() / ".cargo/bin"), os.environ.get("PATH", "/usr/bin:/bin")])


def number(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split("."))


def version_in(text: str) -> str:
    m = re.search(r'^__version__ = "(\d+(?:\.\d+){1,3})"', text, re.M)
    if not m:
        raise ValueError("GitHub did not say which version it has.")
    return m[1]


def _fetch(url: str, limit: int, **headers) -> bytes:
    with urlopen(Request(url, headers={"User-Agent": "liner-notes-server", **headers}), timeout=20) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("GitHub sent more than expected.")
    return data


class Updates:
    def __init__(self, db, data: Path, port: int, notify=lambda **k: None, home: Path = HERE):
        self.db, self.port, self.notify, self.home = db, port, notify, home
        self.result_file = data / "update-result.json"
        self.phase: str | None = None  # checking | downloading | installing
        self.error: str | None = None
        self.result: dict | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._read_result()

    def start(self):
        threading.Thread(target=self._daily, name="updates", daemon=True).start()

    def stop(self):
        self._stop.set()

    # -- what everybody sees ---------------------------------------------------

    @property
    def daily(self) -> bool:
        return bool(self.db.get("update_daily", True))

    def set_daily(self, on: bool):
        self.db.set("update_daily", on)
        self._tell()

    def snapshot(self) -> dict:
        known = self.db.get("update_known") or {}
        latest = known.get("version")
        return {"version": __version__, "latest": latest, "checked": known.get("at"), "daily": self.daily,
                "available": bool(latest and number(latest) > number(__version__)),
                "phase": self.phase, "error": self.error, "result": self.result, "obstacle": self.obstacle()}

    def _tell(self):
        self.notify(update=self.snapshot())

    def obstacle(self) -> str | None:
        """Why this copy cannot replace itself, or None if it can."""
        if (self.home / ".git").exists():
            return "This server runs from a Git checkout. Update it there with git pull, then run packaging/install-server.sh."
        if not os.environ.get("INVOCATION_ID") or not self._service():
            return "This server was not set up with packaging/install-server.sh, so it cannot restart itself. Update it the way you installed it."
        if not os.access(self.home, os.W_OK) or not os.access(self.home.parent, os.W_OK):
            return f"The server may not write to {self.home.parent}."
        if missing := [x for x in ("uv", "systemd-run") if not shutil.which(x, path=PATH)]:
            return f"{' and '.join(missing)} could not be found on the server."
        return None

    def _service(self) -> bool:
        unit = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user/liner.service"
        try:
            return f"WorkingDirectory={self.home}\n" in unit.read_text()
        except OSError:
            return False

    def _read_result(self):
        """What became of an update that restarted us."""
        try:
            r = json.loads(self.result_file.read_text())
            self.result_file.unlink()
            self.result = {"ok": bool(r["ok"]), "version": str(r["version"]), "at": time.time()}
        except (OSError, ValueError, KeyError, TypeError):
            pass

    # -- looking -----------------------------------------------------------------

    def _daily(self):
        while not self._stop.wait(60):
            last = (self.db.get("update_known") or {}).get("tried", 0)
            if self.daily and not self.phase and not 0 <= time.time() - last < DAY:
                try:
                    self.check()
                except ValueError as e:
                    log.info("looking for an update: %s", e)

    def check(self) -> dict:
        """Ask GitHub now. Raises ValueError with a message for the user."""
        with self._lock:
            if self.phase:
                return self.snapshot()
            self.phase, self.error = "checking", None
        self._tell()
        known = {**(self.db.get("update_known") or {}), "tried": time.time()}
        try:
            commit = _fetch(f"{API}/repos/{REPO}/commits/{BRANCH}", 200, Accept="application/vnd.github.sha").decode().strip()
            if not re.fullmatch(r"[0-9a-f]{40}", commit):
                raise ValueError("GitHub sent an answer that makes no sense.")
            version = version_in(_fetch(f"{RAW}/{REPO}/{commit}/liner/__init__.py", 65536).decode("utf-8", "replace"))
            known.update(version=version, commit=commit, at=known["tried"])
        except HTTPError as e:
            raise ValueError("GitHub is limiting requests from this network. Try again in an hour." if e.code in (403, 429)
                             else f"GitHub answered with an error ({e.code}).") from None
        except OSError:
            raise ValueError("GitHub could not be reached. Check the server's internet connection.") from None
        finally:
            self.db.set("update_known", known)
            self.phase = None
            self._tell()
        return self.snapshot()

    # -- installing ----------------------------------------------------------------

    def install(self) -> dict:
        """Fetch the version that was found, then hand over to the script. Returns at once."""
        if why := self.obstacle():
            raise ValueError(why)
        with self._lock:
            if self.phase:
                raise ValueError("An update is already under way.")
            if not self.snapshot()["available"]:
                raise ValueError("This server is up to date.")
            self.phase, self.error, self.result = "downloading", None, None
        self._tell()
        threading.Thread(target=self._install, args=(self.db.get("update_known"),), name="update", daemon=True).start()
        return self.snapshot()

    def _install(self, known: dict):
        work = None
        try:
            work = Path(tempfile.mkdtemp(prefix=".liner-update-", dir=self.home.parent))
            self._unpack(known, work)
            self.phase = "installing"
            self._tell()
            self._hand_over(work, known["version"])
            # The script restarts this server. If we are still here much later, something is stuck.
            if not self._stop.wait(900):
                raise ValueError("The update did not finish. See: journalctl --user -u 'liner-update*'")
        except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as e:
            log.warning("update: %r", e)
            if work and self.phase == "downloading":
                shutil.rmtree(work, ignore_errors=True)
            self.error = str(e) if isinstance(e, ValueError) else "The new version could not be downloaded. Nothing was changed."
            self.phase = None
            self._tell()

    def _unpack(self, known: dict, work: Path):
        pack = work / "new.tar.gz"
        pack.write_bytes(_fetch(f"{CODE}/{REPO}/tar.gz/{known['commit']}", MOST))
        with tarfile.open(pack) as t:
            t.extractall(work / "unpacked", filter="data")
        pack.unlink()
        inside = list((work / "unpacked").iterdir())
        if len(inside) != 1 or not (inside[0] / "packaging/install-server.sh").is_file() or not (inside[0] / "packaging/update-server.sh").is_file():
            raise ValueError("The download is not complete. Nothing was changed.")
        if version_in((inside[0] / "liner/__init__.py").read_text()) != known["version"]:
            raise ValueError("The download is another version than expected. Nothing was changed.")
        inside[0].rename(work / "new")
        # Run from a copy, because the script moves the folder it came in.
        shutil.copy(work / "new/packaging/update-server.sh", work / "update-server.sh")

    def _hand_over(self, work: Path, version: str):
        subprocess.run(["systemd-run", "--user", "--collect", "--quiet", f"--unit=liner-update-{int(time.time())}", f"--setenv=PATH={PATH}",
                        "/bin/sh", str(work / "update-server.sh"), str(self.home), str(work), version, str(self.port), str(self.result_file)],
                       check=True, timeout=30, capture_output=True)
