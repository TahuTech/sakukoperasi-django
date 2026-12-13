#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$ROOT/venv/bin/python"

UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT="$UNIT_DIR/sakukoperasi.service"

if [[ "${1:-}" == "off" ]]; then
  systemctl --user disable --now sakukoperasi.service
  rm -f "$UNIT"
  systemctl --user daemon-reload
  echo "Autostart dimatikan."
  exit 0
fi

[[ -x "$PY" ]] || { echo "Belum di-install. Jalankan dulu: linux/install.sh"; exit 1; }
mkdir -p "$UNIT_DIR"
cat > "$UNIT" <<EOF
[Unit]
Description=SakuKoperasi
After=network.target

[Service]
ExecStart="$PY" "$ROOT/sakukoperasi/lokal.py" start
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now sakukoperasi.service

echo "Autostart aktif. Status: systemctl --user status sakukoperasi"
echo "Agar jalan saat PC menyala tanpa perlu login, jalankan sekali:"
echo "  sudo loginctl enable-linger $USER"
