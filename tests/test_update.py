"""The script that installs a newer desktop app with administrator rights must refuse anything else."""

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "packaging" / "install-update"


def package(folder, name, version):
    (folder / "DEBIAN").mkdir(parents=True)
    (folder / "DEBIAN" / "control").write_text(
        f"Package: {name}\nVersion: {version}\nArchitecture: all\nMaintainer: x <x@localhost>\nDescription: test\n")
    subprocess.run(["dpkg-deb", "--build", folder, f"{folder}.deb"], check=True, capture_output=True)
    return f"{folder}.deb"


@pytest.fixture
def install(tmp_path):
    """The script with a stand-in for apt-get, on a computer that has version 1.5 of the app."""
    tools = tmp_path / "tools"
    tools.mkdir()
    for name, text in (("apt-get", f'echo "$@" > {tmp_path}/ran'), ("dpkg-query", "printf 1.5.0")):
        (tools / name).write_text(f"#!/bin/sh\n{text}\n")
        (tools / name).chmod(0o755)
    copy = tmp_path / "script"
    copy.write_text(SCRIPT.read_text().replace("PATH=/usr/sbin", f"PATH={tools}:/usr/sbin"))

    def run(*args):
        r = subprocess.run(["sh", copy, *args], capture_output=True, text=True)
        return r.returncode, r.stderr, (tmp_path / "ran").exists()
    return run


def test_installs_a_newer_version(install, tmp_path):
    assert install(package(tmp_path / "a", "liner-desktop", "1.10.0")) == (0, "", True)


@pytest.mark.parametrize("name,version,code", [("liner-desktop", "1.5.0", 4), ("liner-desktop", "1.4.9", 4), ("other", "9.0", 3)])
def test_refuses_other_packages_and_older_versions(install, tmp_path, name, version, code):
    got, message, ran = install(package(tmp_path / "a", name, version))
    assert got == code and message and not ran


def test_refuses_files_that_are_no_package(install, tmp_path):
    (tmp_path / "x.deb").write_text("<html>")
    assert install(tmp_path / "x.deb")[::2] == (3, False)
    assert install()[::2] == (2, False)
