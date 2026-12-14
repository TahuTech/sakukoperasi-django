"""Persiapan saat pertama kali dipakai: tarif awal dan akun admin."""

import getpass
import sys

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management import call_command

from .models import LoanRateTable, LoanRule


def seed_rules_if_empty(stdout):
    # Hanya saat masih kosong, agar tarif yang sudah diubah pengurus tidak tertimpa.
    if not LoanRule.objects.exists() and not LoanRateTable.objects.exists():
        call_command('seed_loan_rules', stdout=stdout)


def prompt_admin(stdout, ask=input, ask_password=getpass.getpass):
    """Tanya nama & password sampai valid, lalu buat akun admin."""
    User = get_user_model()
    stdout.write('\nBELUM ADA AKUN ADMIN. Buat sekarang.')
    stdout.write('Password minimal 8 karakter, tidak umum, dan tidak hanya angka. Ketikan tidak terlihat.')
    while True:
        username = ask('Nama pengguna [admin]: ').strip() or 'admin'
        user = User(username=username)
        try:
            User._meta.get_field('username').clean(username, user)
            if User.objects.filter(username=username).exists():
                raise ValidationError('Nama pengguna sudah dipakai.')
            password = ask_password('Password: ')
            if password != ask_password('Ulangi password: '):
                raise ValidationError('Kedua password tidak sama.')
            validate_password(password, user)
        except ValidationError as exc:
            stdout.write(' '.join(exc.messages))
            continue
        User.objects.create_superuser(username=username, password=password)
        stdout.write(f'Akun admin "{username}" sudah dibuat. Simpan passwordnya baik-baik.')
        return


def ensure_admin(stdout):
    """Pastikan ada akun admin: tanya di layar, atau dari DEFAULT_ADMIN_PASSWORD bila tanpa layar."""
    if get_user_model().objects.filter(is_superuser=True).exists():
        return
    if sys.stdin is not None and sys.stdin.isatty():
        try:
            prompt_admin(stdout)
            return
        except EOFError:
            pass  # Windows menganggap NUL sebagai terminal
    call_command('seed_default_admin', if_not_exists=True, stdout=stdout)
