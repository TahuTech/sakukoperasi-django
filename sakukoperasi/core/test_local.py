"""Test mode lokal: backup/restore, bunga yang terlewat, pergantian tanggal, dan konfigurasi."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from datetime import date
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase

from sakukoperasi.envfile import load_env_file, load_or_create_secret_key

from .backup import BackupError, create_backup, list_backups, restore_backup
from .maintenance import DateWatcher, catch_up_interest, pending_interest_periods
from .models import SavingsInterestRule, SavingsTransaction
from .server_lock import AlreadyRunning, server_lock
from .tests import DEPOSIT, add_transaction, create_account, voluntary_product


class CatchUpInterestTests(TestCase):
    def setUp(self):
        self.account = create_account(opened_date=date(2026, 1, 1))
        add_transaction(self.account, DEPOSIT, '1000000', on_date=date(2026, 1, 1))

    def add_rule(self, effective_from=date(2026, 1, 1)):
        return SavingsInterestRule.objects.create(
            product=voluntary_product(), effective_from=effective_from, annual_rate=Decimal('12'),
            basis=SavingsInterestRule.Basis.END_BALANCE,
        )

    def postings(self):
        return list(
            self.account.transactions.filter(transaction_type=SavingsTransaction.TransactionType.INTEREST)
            .order_by('interest_period')
            .values_list('interest_period', 'amount')
        )

    def test_nothing_without_rule(self):
        self.assertEqual(pending_interest_periods(date(2026, 6, 1)), [])

    def test_posts_every_missed_month_in_order_and_compounds(self):
        self.add_rule()
        catch_up_interest(StringIO(), today=date(2026, 4, 4))
        # 1.000.000 → +10.191 (Jan) → +9.299 (Feb, dari 1.010.191) → +10.390 (Mar, dari 1.019.490)
        self.assertEqual(self.postings(), [
            (date(2026, 1, 1), Decimal('10191')),
            (date(2026, 2, 1), Decimal('9299')),
            (date(2026, 3, 1), Decimal('10390')),
        ])

    def test_running_again_does_not_duplicate(self):
        self.add_rule()
        catch_up_interest(StringIO(), today=date(2026, 4, 4))
        before = self.postings()
        catch_up_interest(StringIO(), today=date(2026, 4, 4))
        catch_up_interest(StringIO(), today=date(2026, 4, 11))
        self.assertEqual(self.postings(), before)

    def test_continues_after_last_posted_period(self):
        self.add_rule()
        catch_up_interest(StringIO(), today=date(2026, 3, 7))
        self.assertEqual(pending_interest_periods(date(2026, 5, 2)), [date(2026, m, 1) for m in (2, 3, 4)])
        catch_up_interest(StringIO(), today=date(2026, 5, 2))
        self.assertEqual([p for p, _ in self.postings()], [date(2026, m, 1) for m in (1, 2, 3, 4)])

    def test_interrupted_month_is_completed(self):
        other = create_account('TAB-002', name='Lain')
        add_transaction(other, DEPOSIT, '1000000', on_date=date(2026, 1, 1))
        self.add_rule()
        catch_up_interest(StringIO(), today=date(2026, 2, 7))
        # Simulasi PC mati setelah baru sebagian rekening menerima bunga Februari.
        rule = SavingsInterestRule.objects.get()
        SavingsTransaction.objects.create(
            savings=self.account, transaction_type=SavingsTransaction.TransactionType.INTEREST, amount=Decimal('9299'),
            transaction_date=date(2026, 2, 28), interest_period=date(2026, 2, 1), interest_rule=rule,
        )
        catch_up_interest(StringIO(), today=date(2026, 3, 7))
        self.assertEqual(other.transactions.filter(interest_period=date(2026, 2, 1)).count(), 1)
        self.assertEqual(self.account.transactions.filter(interest_period=date(2026, 2, 1)).count(), 1)

    def test_command_flag(self):
        with self.assertRaises(CommandError):
            call_command('apply_savings_interest', '--catch-up', '--dry-run', stdout=StringIO())


class DateWatcherTests(SimpleTestCase):
    def test_runs_job_once_per_new_day_and_retries_on_failure(self):
        days = [date(2026, 1, 3)]
        job = mock.Mock(side_effect=[RuntimeError('gagal'), None, None])
        watcher = DateWatcher(job, today=lambda: days[0])

        self.assertFalse(watcher.check())
        days[0] = date(2026, 1, 4)
        with self.assertRaises(RuntimeError):
            watcher.check()
        self.assertTrue(watcher.check())
        self.assertFalse(watcher.check())
        self.assertEqual(job.call_count, 2)


def make_database(path, marker):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(
            'PRAGMA journal_mode=WAL;'
            'CREATE TABLE django_migrations (id INTEGER); CREATE TABLE member_member (name TEXT);'
        )
        db.execute('INSERT INTO member_member VALUES (?)', (marker,))
        db.commit()


def read_marker(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute('SELECT name FROM member_member').fetchone()[0]


class TempDirMixin:
    def setUp(self):
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)


class BackupTests(TempDirMixin, SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.database = self.tmp / 'data.sqlite3'
        self.local = self.tmp / 'backup'
        self.usb = self.tmp / 'flashdisk'
        make_database(self.database, 'awal')

    def test_includes_uncheckpointed_wal_and_is_single_file(self):
        with closing(sqlite3.connect(self.database)) as writer:
            writer.execute("UPDATE member_member SET name = 'masih di wal'")
            writer.commit()
            result = create_backup(self.database, self.local, self.local)
        self.assertEqual(result.warning, '')
        self.assertEqual(read_marker(result.path), 'masih di wal')
        self.assertEqual(list(self.local.iterdir()), [result.path])

    def test_uses_target_folder(self):
        self.usb.mkdir()
        result = create_backup(self.database, self.usb, self.local)
        self.assertEqual((result.path.parent, result.warning), (self.usb, ''))
        self.assertFalse(self.local.exists())

    def test_missing_target_falls_back_with_warning_and_is_not_created(self):
        result = create_backup(self.database, self.usb, self.local)
        self.assertEqual(result.path.parent, self.local)
        self.assertIn('tidak ditemukan', result.warning)
        self.assertFalse(self.usb.exists())

    def test_keeps_only_latest_thirty_and_leaves_other_files(self):
        self.local.mkdir()
        unrelated = self.local / 'catatan.sqlite3'
        unrelated.touch()
        old = [self.local / f'sakukoperasi-202001{day:02d}-000000.sqlite3' for day in range(1, 31)]
        for path in old:
            path.touch()
        newest = create_backup(self.database, self.local, self.local).path
        self.assertEqual(list_backups(self.local), old[1:] + [newest])
        self.assertTrue(unrelated.exists())

    def test_new_backup_survives_even_if_clock_went_backwards(self):
        self.local.mkdir()
        for day in range(1, 31):
            (self.local / f'sakukoperasi-299901{day:02d}-000000.sqlite3').touch()
        newest = create_backup(self.database, self.local, self.local).path
        self.assertTrue(newest.exists())
        self.assertEqual(len(list_backups(self.local)), 30)

    def test_backups_in_same_second_do_not_overwrite_and_stay_ordered(self):
        paths = [create_backup(self.database, self.local, self.local).path for _ in range(12)]
        self.assertEqual(list_backups(self.local), paths)

    def test_restore_backs_up_current_data_first(self):
        backup = create_backup(self.database, self.local, self.local).path
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE member_member SET name = 'baru'")
            db.commit()

        previous = restore_backup(backup, self.database, self.local, self.local)

        self.assertEqual(read_marker(self.database), 'awal')
        self.assertEqual(read_marker(previous.path), 'baru')
        self.assertIn('sebelum-restore', previous.path.name)

    def test_restoring_the_oldest_of_thirty_backups_works(self):
        self.local.mkdir()
        oldest = self.local / 'sakukoperasi-20200101-000000.sqlite3'
        make_database(oldest, 'paling lama')
        for day in range(2, 31):
            (self.local / f'sakukoperasi-202001{day:02d}-000000.sqlite3').touch()
        restore_backup(oldest, self.database, self.local, self.local)
        self.assertEqual(read_marker(self.database), 'paling lama')

    def test_restore_over_damaged_database_keeps_raw_copy(self):
        backup = create_backup(self.database, self.local, self.local).path
        self.database.write_bytes(b'rusak' * 1000)
        previous = restore_backup(backup, self.database, self.local, self.local)
        self.assertEqual(read_marker(self.database), 'awal')
        self.assertEqual(previous.path.read_bytes(), b'rusak' * 1000)

    def test_invalid_source_is_rejected_and_data_untouched(self):
        junk = self.tmp / 'junk.sqlite3'
        junk.write_bytes(b'bukan database' * 100)
        for source in (junk, self.tmp / 'tidak-ada.sqlite3'):
            with self.assertRaises(BackupError):
                restore_backup(source, self.database, self.local, self.local)
        self.assertEqual(read_marker(self.database), 'awal')
        self.assertFalse(self.local.exists())


class LocalConfigTests(TempDirMixin, SimpleTestCase):
    def test_secret_key_is_created_once(self):
        path = self.tmp / 'data' / 'secret_key'
        key = load_or_create_secret_key(path)
        self.assertGreaterEqual(len(key), 50)
        self.assertEqual(load_or_create_secret_key(path), key)
        path.write_text('')  # file kosong (mis. PC mati saat menulis) dibuat ulang
        self.assertTrue(load_or_create_secret_key(path))

    def test_env_file_does_not_override_environment(self):
        env = self.tmp / '.env'
        env.write_text('\ufeff# komentar\nSAKU_A="C:\\Backup Koperasi"\nSAKU_B=dari-file\n', encoding='utf-8')
        with mock.patch.dict(os.environ, {'SAKU_B': 'dari-env'}):
            load_env_file(env)
            self.assertEqual((os.environ['SAKU_A'], os.environ['SAKU_B']), ('C:\\Backup Koperasi', 'dari-env'))

    def test_only_one_server_per_data_dir(self):
        with server_lock(self.tmp):
            with self.assertRaises(AlreadyRunning), server_lock(self.tmp):
                pass
        with server_lock(self.tmp):
            pass

    def load_settings(self, **env):
        """Muat settings di proses terpisah dengan environment tertentu."""
        clean = {k: v for k, v in os.environ.items() if not k.startswith(('DJANGO_', 'DB_', 'SAKU_', 'BACKUP_'))}
        # Kosong (bukan dihapus) agar .env milik developer tidak ikut terbaca.
        clean.update(DJANGO_DEBUG='false', DJANGO_SECRET_KEY='', SAKU_DATA_DIR=str(self.tmp), **env)
        code = (
            'import json\n'
            'import sakukoperasi.envfile as envfile\n'
            'envfile.load_env_file = lambda *a: None\n'
            'from sakukoperasi import settings as s\n'
            'print(json.dumps([s.DATABASES["default"]["ENGINE"], s.DEBUG, s.SESSION_COOKIE_SECURE,'
            ' s.CSRF_COOKIE_SECURE, s.SECURE_SSL_REDIRECT, bool(s.SECRET_KEY)]))\n'
        )
        return subprocess.run(
            [sys.executable, '-c', code], cwd=settings.BASE_DIR, env=clean, capture_output=True, text=True,
        )

    def test_default_is_sqlite_http_safe_with_generated_key(self):
        result = self.load_settings()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout), ['django.db.backends.sqlite3', False, False, False, False, True],
        )
        self.assertTrue((self.tmp / 'secret_key').is_file())

    def test_postgresql_keeps_secure_defaults_and_requires_key(self):
        result = self.load_settings(DB_ENGINE='postgresql')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('DJANGO_SECRET_KEY wajib diisi', result.stderr)
