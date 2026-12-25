#!/bin/sh
# Build dist/liner-desktop.deb, the client for Debian, Ubuntu and Mint.
set -eu
cd "$(dirname "$0")/.."
packaging/build-native.sh
version=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
chmod 755 "$root"
install -Dm755 desktop/liner-desktop "$root/usr/bin/liner-desktop"
install -Dm644 desktop/liner-desktop.desktop "$root/usr/share/applications/liner-desktop.desktop"
install -Dm644 liner/web/icon.svg "$root/usr/share/icons/hicolor/scalable/apps/liner-desktop.svg"
install -Dm644 liner/web/icon-192.png "$root/usr/share/icons/hicolor/192x192/apps/liner-desktop.png"
install -Dm755 packaging/install-update "$root/usr/lib/liner-desktop/install-update"
install -Dm644 packaging/liner-desktop.policy "$root/usr/share/polkit-1/actions/io.github.liner.desktop.policy"
modules="alsa ape discord dsd effects engine parts reserve speaker stream sync"
for f in __init__ $modules; do
    install -Dm644 "liner/$f.py" "$root/usr/lib/liner-desktop/liner/$f.py"
done
for lib in liner/_effects-*.so; do  # compiled by build-native.sh; without it the app has no effects
    [ -e "$lib" ] && install -Dm644 "$lib" "$root/usr/lib/liner-desktop/$lib"
done
mkdir -p "$root/DEBIAN" dist
# The app compares this with what its server offers. The version number itself is left out of the
# checksum, so a release that only changes the server does not ask anyone to update.
build=$( (cat desktop/liner-desktop; for f in $modules; do cat "liner/$f.py"; done; cat liner/effects.c packaging/install-update packaging/liner-desktop.policy) | sha256sum | cut -c1-16)
printf '{"version": "%s", "build": "%s"}\n' "$version" "$build" > "$root/usr/lib/liner-desktop/package.json"
cat > "$root/DEBIAN/control" <<EOF
Package: liner-desktop
Version: $version
Section: sound
Priority: optional
Architecture: all
Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-3.0, gir1.2-webkit2-4.1, gir1.2-soup-3.0, python3-numpy, python3-soundfile, python3-jeepney, libasound2t64 | libasound2, libopus0
Recommends: pkexec | policykit-1, alsa-utils, pulseaudio-utils
Maintainer: Liner Notes <liner@localhost>
Description: Desktop client for the Clanker's Liner Notes music server
 Browse, search, queue and control music on a Clanker's Liner Notes server on your network,
 with media keys and sound applet support. Audio plays on the server, or on this
 computer: lossless, or compressed for slow connections.
EOF
dpkg-deb --root-owner-group --build "$root" dist/liner-desktop.deb
cp "$root/usr/lib/liner-desktop/package.json" dist/liner-desktop.json
packaging/build-player.sh
