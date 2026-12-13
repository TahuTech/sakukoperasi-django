#!/usr/bin/env python
"""
Peluncur mode lokal (satu PC, SQLite, HTTP di WiFi). Dipakai oleh skrip di windows/ dan linux/.

    python lokal.py setup | start | backup | restore [file] | confirm-date
"""
import os
import sys

from sakukoperasi.envfile import load_env_file

COMMANDS = {
    'setup': 'setup_local', 'start': 'serve_local', 'backup': 'backup_db', 'restore': 'restore_db',
    'confirm-date': 'confirm_date',
}


def use_utf8_output():
    # Windows memakai cp1252 bila keluaran dialihkan ke file/pipa; karakter di luar itu (mis. "→"
    # pada tarif, atau nama anggota) akan menghentikan program.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding='utf-8', errors='replace')


def main():
    use_utf8_output()
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        sys.exit(__doc__)

    load_env_file()
    # Dipaksakan: server lokal selalu SQLite, tanpa DEBUG, dan HTTP biasa (tanpa HTTPS),
    # sekalipun .env berisi setelan Docker/development.
    os.environ.update(
        DB_ENGINE='sqlite',
        DJANGO_DEBUG='false',
        DJANGO_SECURE_COOKIES='false',
        DJANGO_SECURE_SSL_REDIRECT='false',
    )
    # IP PC di WiFi bisa berubah; batasi lewat DJANGO_ALLOWED_HOSTS di .env bila perlu.
    os.environ['DJANGO_ALLOWED_HOSTS'] = os.getenv('DJANGO_ALLOWED_HOSTS') or '*'
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'sakukoperasi.settings')

    from django.core.management import execute_from_command_line

    execute_from_command_line([sys.argv[0], COMMANDS[sys.argv[1]], *sys.argv[2:]])


if __name__ == '__main__':
    main()
