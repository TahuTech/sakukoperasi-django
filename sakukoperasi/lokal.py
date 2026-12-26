#!/usr/bin/env python
"""
Peluncur mode lokal (satu PC, SQLite, HTTP di WiFi). Dipakai oleh skrip di windows/ dan linux/.

    python lokal.py setup | start | backup | restore [file] | confirm-date
    python lokal.py impor-piutang | impor-mingguan | impor-tabungan berkas.xlsx --dry-run | --commit   (lihat panduan)

Versi terpasang: SakuKoperasi.exe [perintah] [--pause]. Tanpa perintah = start.
--pause menahan jendela setelah selesai (dipakai shortcut).
"""
import os
import sys

from sakukoperasi.envfile import FROZEN, load_env_file

COMMANDS = {
    'setup': 'setup_local', 'start': 'serve_local', 'backup': 'backup_db', 'restore': 'restore_db',
    'confirm-date': 'confirm_date', 'impor-piutang': 'import_piutang',
    'impor-mingguan': 'import_piutang_mingguan', 'impor-tabungan': 'import_tabungan',
}


def run(args):
    if not args or args[0] not in COMMANDS:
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

    execute_from_command_line([sys.argv[0], COMMANDS[args[0]], *args[1:]])


def wait_for_enter():
    try:
        input('\nTekan Enter untuk menutup jendela...')
    except (EOFError, KeyboardInterrupt, OSError):
        pass


def use_utf8_output():
    # Windows memakai cp1252 bila keluaran dialihkan ke file/pipa; karakter di luar itu (mis. "→"
    # pada tarif, atau nama anggota) akan menghentikan program.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding='utf-8', errors='replace')


def main():
    use_utf8_output()
    args = sys.argv[1:]
    pause = '--pause' in args
    args = [arg for arg in args if arg != '--pause']
    if not args and FROZEN:
        args = ['start']

    failed = True
    try:
        run(args)
        failed = False
    except SystemExit as exc:
        failed = exc.code not in (None, 0)
        raise
    finally:
        # Jendela yang dibuka lewat shortcut langsung tertutup, sehingga pesan error tidak sempat terbaca.
        interactive = sys.stdin is not None and sys.stdin.isatty()
        if interactive and (pause or (failed and FROZEN)):
            sys.stdout.flush()
            wait_for_enter()


if __name__ == '__main__':
    main()
