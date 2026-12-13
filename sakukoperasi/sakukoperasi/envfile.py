"""Pembacaan file `.env` dan SECRET_KEY lokal. Sengaja tanpa dependensi Django."""

import os
import secrets
import sys
from pathlib import Path

# True bila dijalankan sebagai program hasil PyInstaller (installer Windows).
FROZEN = getattr(sys, 'frozen', False)


def home_dir():
    """
    Folder tempat .env, data, dan backup. Versi terpasang memakai folder di luar folder program,
    agar update dan uninstall tidak menghapus data. Versi dari kode sumber memakai root repo.
    """
    if os.getenv('SAKU_HOME'):
        return Path(os.environ['SAKU_HOME'])
    if FROZEN:
        return Path(os.getenv('PROGRAMDATA') or Path.home()) / 'SakuKoperasi'
    return Path(__file__).resolve().parents[2]


ROOT_DIR = home_dir()


def load_env_file(path=ROOT_DIR / '.env'):
    """Isi environment dari file KEY=VALUE. Variabel yang sudah ada di environment tidak ditimpa."""
    try:
        # utf-8-sig: Notepad Windows bisa menambahkan BOM.
        lines = Path(path).read_text(encoding='utf-8-sig').splitlines()
    except FileNotFoundError:
        return
    for line in lines:
        key, separator, value = line.strip().partition('=')
        if not separator or key.startswith('#'):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def load_or_create_secret_key(path):
    """Baca SECRET_KEY dari `path`; buat (hanya bisa dibaca pemilik) bila belum ada atau kosong."""
    path = Path(path)
    try:
        key = path.read_text(encoding='utf-8').strip()
    except FileNotFoundError:
        key = ''
    if key:
        return key

    key = secrets.token_urlsafe(50)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as handle:
        handle.write(key)
    os.replace(temporary, path)
    return key
