#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$ROOT/venv/bin/python"
[[ -x "$PY" ]] || { echo "Belum di-install. Jalankan dulu: linux/install.sh"; exit 1; }
exec "$PY" "$ROOT/sakukoperasi/lokal.py" confirm-date "$@"
