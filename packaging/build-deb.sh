#!/bin/sh
# Build dist/liner-desktop.deb, the client for Debian, Ubuntu and Mint.
set -eu
cd "$(dirname "$0")/.."
version=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
chmod 755 "$root"
install -Dm755 desktop/liner-desktop "$root/usr/bin/liner-desktop"
install -Dm644 desktop/liner-desktop.desktop "$root/usr/share/applications/liner-desktop.desktop"
install -Dm644 liner/web/icon.svg "$root/usr/share/icons/hicolor/scalable/apps/liner-desktop.svg"
install -Dm644 liner/web/icon-192.png "$root/usr/share/icons/hicolor/192x192/apps/liner-desktop.png"
mkdir -p "$root/DEBIAN" dist
cat > "$root/DEBIAN/control" <<EOF
Package: liner-desktop
Version: $version
Section: sound
Priority: optional
Architecture: all
Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-3.0, gir1.2-webkit2-4.1, gir1.2-soup-3.0
Maintainer: Liner Notes <liner@localhost>
Description: Desktop client for the Clanker's Liner Notes music server
 Browse, search, queue and control music on a Clanker's Liner Notes server on your network,
 with media keys and sound applet support. Audio plays on the server.
EOF
dpkg-deb --root-owner-group --build "$root" dist/liner-desktop.deb
