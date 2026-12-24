#!/bin/sh
# Show the Clanker's Liner Notes now-playing screen on a monitor connected to the server.
# For a server without a desktop. Debian and Ubuntu.
#   sudo packaging/install-display.sh              install or update, and start
#   sudo packaging/install-display.sh --uninstall  back to the text console
set -eu
cd "$(dirname "$0")/.."
unit=/etc/systemd/system/liner-display.service
[ "$(id -u)" = 0 ] || { echo "Please run this with sudo."; exit 1; }

if [ "${1:-}" = "--uninstall" ]; then
  systemctl disable --now liner-display.service || true
  rm -f "$unit" /usr/local/bin/liner-display
  systemctl daemon-reload
  chvt 1 || true
  echo "Removed. The packages it used are still installed."
  exit 0
fi

user=${SUDO_USER:-}
[ -n "$user" ] && [ "$user" != root ] || { echo "Please run this with sudo from your own account."; exit 1; }
if systemctl is-active --quiet display-manager.service; then
  echo "This computer has a desktop. Open http://localhost:4680/display in its browser instead."; exit 1
fi

apt-get update -q
DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends \
  cage kbd grim python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1 \
  libgl1-mesa-dri libegl-mesa0 libgles2 fonts-noto-core fonts-noto-cjk

rm -f /usr/local/bin/liner-display  # where version 1.3.0 put it
here=$(pwd)

# Its own virtual terminal, so the text console stays available on Ctrl+Alt+F1.
cat > "$unit" <<EOF
[Unit]
Description=Clanker's Liner Notes now-playing screen
After=systemd-user-sessions.service systemd-logind.service
StartLimitIntervalSec=0

[Service]
User=$user
SupplementaryGroups=video render
PAMName=login
TTYPath=/dev/tty7
TTYReset=yes
TTYVHangup=yes
StandardInput=tty-fail
StandardOutput=journal
StandardError=journal
Environment=XDG_SESSION_TYPE=wayland WLR_LIBINPUT_NO_DEVICES=1
# An invisible mouse pointer: many keyboards also count as a mouse.
Environment="XCURSOR_PATH=$here/desktop/no-cursor"
ExecStartPre=+/usr/bin/chvt 7
ExecStart=/usr/bin/cage -s -- "$here/desktop/liner-display"
Restart=always
RestartSec=5
Nice=10

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable liner-display.service
systemctl restart liner-display.service
sleep 12  # long enough for a crash and restart to show
if [ "$(systemctl show -P NRestarts liner-display.service)" != 0 ] || ! systemctl -q is-active liner-display.service; then
  echo "The screen did not start properly. See: journalctl -b _COMM=cage + _COMM=liner-display"; exit 1
fi
echo "Clanker's Liner Notes is on the monitor. Ctrl+Alt+F1 shows the text console, Ctrl+Alt+F7 this screen."
