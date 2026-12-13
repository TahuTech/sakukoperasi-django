#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$ROOT/venv/bin/python"

python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || { echo "Butuh Python 3.12 atau lebih baru."; exit 1; }
[[ -x "$PY" ]] || python3 -m venv "$ROOT/venv"

# Folder vendor/ berisi paket yang sudah diunduh → install tanpa internet.
PIP_ARGS=()
[[ -d "$ROOT/vendor" ]] && PIP_ARGS=(--no-index --find-links "$ROOT/vendor")
"$PY" -m pip install ${PIP_ARGS[@]+"${PIP_ARGS[@]}"} -r "$ROOT/sakukoperasi/requirements-local.txt"

[[ -f "$ROOT/.env" ]] || cp "$ROOT/.env.lokal.example" "$ROOT/.env"
"$PY" "$ROOT/sakukoperasi/lokal.py" setup
echo "Selesai. Jalankan aplikasi dengan: linux/start.sh"
