#!/bin/sh
# Set up the Clanker's Liner Notes server to run in the background for the current user.
#   packaging/install-server.sh             install or update, and start
#   packaging/install-server.sh --uninstall stop and remove the service
set -eu
cd "$(dirname "$0")/.."
here=$(pwd)
unit="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/liner.service"

if [ "${1:-}" = "--uninstall" ]; then
  systemctl --user disable --now liner.service || true
  rm -f "$unit"
  systemctl --user daemon-reload
  echo "Removed. Your index and playlists are still in ~/.local/share/liner."
  exit 0
fi

command -v uv >/dev/null || { echo "Please install uv first: https://docs.astral.sh/uv/"; exit 1; }
uv sync --quiet --no-dev
packaging/build-native.sh || echo "The effects and the decoder for compressed SACD images could not be compiled."
if command -v dpkg-deb >/dev/null; then packaging/build-deb.sh >/dev/null; fi

mkdir -p "$(dirname "$unit")"
cat > "$unit" <<EOF
[Unit]
Description=Clanker's Liner Notes music server
After=pipewire.service wireplumber.service

[Service]
WorkingDirectory=$here
ExecStart="$here/.venv/bin/python" -m liner
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable liner.service
systemctl --user restart liner.service
sleep 2
systemctl --user --quiet is-active liner.service || {
  echo "The server did not start. See: journalctl --user -u liner"; exit 1; }

ip=$(ip route get 192.0.2.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')
echo "Clanker's Liner Notes is running."
echo "  This computer:   http://localhost:4680"
echo "  On your network: http://${ip:-this-computer}:4680"
if systemctl is-active --quiet ufw 2>/dev/null; then
  net=$(ip -o route show scope link src "$ip" 2>/dev/null | awk '{print $1; exit}')
  echo
  echo "Your firewall is on. To let other devices on your network connect, run:"
  echo "  sudo ufw allow from ${net:-192.168.0.0/16} to any port 4680"
fi
