#!/bin/sh
# Build dist/liner-player.deb: the player without a screen, for a Raspberry Pi or other small
# computer with Debian, Ubuntu or Raspberry Pi OS, whatever its processor.
set -eu
cd "$(dirname "$0")/.."
version=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
chmod 755 "$root"
lib="$root/usr/lib/liner-player"
for f in __init__ alsa ape dsd effects engine headless parts receiver reserve speaker stream sync; do
    install -Dm644 "liner/$f.py" "$lib/liner/$f.py"
done
install -Dm644 liner/effects.c "$lib/liner/effects.c"  # compiled where it is installed
install -Dm755 packaging/player/liner-player "$root/usr/bin/liner-player"
install -Dm644 packaging/player/liner-player.service "$root/usr/lib/systemd/system/liner-player.service"
install -Dm644 packaging/player/liner-player.default "$root/etc/default/liner-player"
install -Dm755 packaging/player/postinst "$root/DEBIAN/postinst"
install -Dm755 packaging/player/prerm "$root/DEBIAN/prerm"
echo /etc/default/liner-player > "$root/DEBIAN/conffiles"
cat > "$root/DEBIAN/control" <<EOF
Package: liner-player
Version: $version
Section: sound
Priority: optional
Architecture: all
Depends: python3 (>= 3.10), python3-numpy, python3-soundfile, python3-aiohttp, python3-jeepney, libasound2t64 | libasound2, libopus0, adduser
Recommends: gcc, libc6-dev, alsa-utils
Maintainer: Liner Notes <liner@localhost>
Description: Player without a screen for the Clanker's Liner Notes music server
 Turns a Raspberry Pi or other small computer into a speaker for a Clanker's Liner
 Notes server on your network, alone or in step with other rooms.
EOF
mkdir -p dist
dpkg-deb --root-owner-group --build "$root" dist/liner-player.deb
