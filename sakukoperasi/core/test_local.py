"""Test mode lokal: backup/restore, bunga yang terlewat, pergantian tanggal, dan konfigurasi."""

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.core.management.color import no_style
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from sakukoperasi import envfile
from sakukoperasi.envfile import load_env_file, load_or_create_secret_key

from .backup import AUTO_LABEL, BackupError, create_backup, fingerprint, list_backups, restore_backup
from .clock import clock_problem, latest_record_date, trust_date
from .first_run import ensure_admin, prompt_admin, seed_rules_if_empty
from .maintenance import (
    AutoBackup,
    DateWatcher,
    catch_up_interest,
    guarded_catch_up,
    pending_interest_periods,
)
from .models import Loan, LoanPayment, LoanRateTable, LoanRule, SavingsInterestRule, SavingsTransaction
from .server_lock import AlreadyRunning, server_lock
from .tests import DEPOSIT, add_transaction, create_account, create_member, create_rate, voluntary_product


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


class AutoBackupTests(TempDirMixin, SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.database = self.tmp / 'data.sqlite3'
        self.folder = self.tmp / 'backup'
        make_database(self.database, 'awal')
        with closing(sqlite3.connect(self.database)) as db:
            db.executescript(
                'CREATE TABLE django_session (session_key TEXT PRIMARY KEY);'
                'CREATE TABLE auth_user (id INTEGER PRIMARY KEY, username TEXT, last_login TEXT);'
                "INSERT INTO auth_user VALUES (1, 'admin', NULL);"
            )
        overrides = override_settings(BACKUP_DIR=self.folder, LOCAL_BACKUP_DIR=self.folder)
        overrides.enable()
        self.addCleanup(overrides.disable)
        self.now = 0
        self.startup = create_backup(self.database, self.folder, self.folder).path
        self.auto = AutoBackup(
            self.database, 30, last_backup=self.startup, report=lambda message: None, clock=lambda: self.now,
        )

    def write(self, sql):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(sql)
            db.commit()

    def backups(self):
        return [path for path in list_backups(self.folder) if AUTO_LABEL in path.name]

    def test_nothing_when_unchanged(self):
        self.assertIsNone(self.auto.run_if_changed())
        self.assertEqual(self.backups(), [])

    def test_login_alone_is_not_a_change(self):
        self.write("INSERT INTO django_session VALUES ('abc')")
        self.write("UPDATE auth_user SET last_login = '2026-01-01'")
        self.assertIsNone(self.auto.run_if_changed())

    def test_change_is_backed_up_once(self):
        self.write("UPDATE member_member SET name = 'baru'")
        result = self.auto.run_if_changed()
        self.assertEqual(read_marker(result.path), 'baru')
        self.assertIsNone(self.auto.run_if_changed())

    def test_runs_only_after_interval(self):
        self.write("UPDATE member_member SET name = 'baru'")
        self.now = 30 * 60 - 1
        self.auto.tick()
        self.assertEqual(self.backups(), [])
        self.now = 30 * 60
        self.auto.tick()
        self.assertEqual(len(self.backups()), 1)

    def test_zero_interval_disables_periodic_backup_only(self):
        auto = AutoBackup(self.database, 0, report=lambda message: None, clock=lambda: 10 ** 9)
        auto.tick()
        self.assertEqual(self.backups(), [])
        self.assertIsNotNone(auto.run_if_changed())

    def test_keeps_three_per_day_and_never_removes_other_backups(self):
        yesterday = self.folder / f'sakukoperasi-20200101-000000-{AUTO_LABEL}.sqlite3'
        yesterday.touch()
        results = []
        for number in range(5):
            self.write(f"UPDATE member_member SET name = '{number}'")
            results.append(self.auto.run_if_changed().path)
        self.assertEqual(self.backups(), [yesterday, *results[-3:]])
        self.assertTrue(self.startup.exists())

    def test_fingerprint_matches_between_database_and_its_backup(self):
        self.assertEqual(fingerprint(self.database), fingerprint(self.startup))


class ClockTests(TempDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        overrides = override_settings(DATA_DIR=self.tmp, MAX_CLOCK_JUMP_DAYS=35, LOCAL_MODE=True)
        overrides.enable()
        self.addCleanup(overrides.disable)
        self.account = create_account(opened_date=date(2026, 1, 1))
        self.record(date(2026, 3, 7))
        SavingsInterestRule.objects.create(
            product=voluntary_product(), effective_from=date(2026, 3, 1), annual_rate=Decimal('12'),
            basis=SavingsInterestRule.Basis.END_BALANCE,
        )

    def record(self, on_date):
        """Transaksi yang dicatat saat jam PC menunjukkan `on_date`."""
        # Tanggal diubah setelah disimpan karena model menolak tanggal di masa depan menurut jam PC asli.
        tx = add_transaction(self.account, DEPOSIT, '1000000')
        SavingsTransaction.objects.filter(pk=tx.pk).update(transaction_date=on_date, created_at=self.moment(on_date))

    def moment(self, on_date):
        return timezone.make_aware(datetime(on_date.year, on_date.month, on_date.day, 9))

    def run_guarded(self, today):
        out = StringIO()
        posted = guarded_catch_up(out, no_style(), today=today)
        return posted, out.getvalue()

    def interest_count(self):
        return SavingsTransaction.objects.filter(transaction_type='interest').count()

    def test_normal_weekly_use_posts_interest(self):
        for today in (date(2026, 3, 14), date(2026, 3, 21), date(2026, 3, 28), date(2026, 4, 4)):
            self.assertTrue(self.run_guarded(today)[0], today)
        self.assertEqual(self.interest_count(), 1)

    def test_date_before_last_transaction_blocks_interest(self):
        posted, output = self.run_guarded(date(2026, 3, 6))
        self.assertFalse(posted)
        self.assertIn('lebih awal dari transaksi terakhir', output)
        self.assertIn('Cek tanggal', output)

    def test_date_before_last_run_blocks_interest(self):
        trust_date(date(2026, 4, 4))
        self.assertIn('terakhir dipakai', clock_problem(date(2026, 3, 28)))

    def test_big_jump_blocks_interest_and_stays_blocked(self):
        self.run_guarded(date(2026, 3, 7))
        for _ in range(2):
            posted, output = self.run_guarded(date(2027, 3, 6))
            self.assertFalse(posted)
            self.assertIn('melompat', output)
        self.assertEqual(self.interest_count(), 0)

    def test_transaction_entered_with_wrong_clock_does_not_hide_the_jump(self):
        self.run_guarded(date(2026, 3, 7))
        self.record(date(2027, 3, 6))
        self.assertFalse(self.run_guarded(date(2027, 3, 13))[0])
        self.assertEqual(self.interest_count(), 0)

    def test_jump_is_checked_against_records_on_first_run(self):
        self.assertIn('melompat', clock_problem(date(2026, 6, 1)))

    def test_jump_limit_is_inclusive(self):
        self.assertEqual(clock_problem(date(2026, 3, 7) + timedelta(days=35)), '')
        self.assertNotEqual(clock_problem(date(2026, 3, 7) + timedelta(days=36)), '')

    def test_mistyped_future_payment_date_does_not_block(self):
        loan = Loan.objects.create(
            member=create_member(), loan_rate_table=create_rate(Loan.LoanType.WEEKLY), loan_date=date(2026, 3, 1),
        )
        payment = LoanPayment.objects.create(loan=loan, amount=Decimal('1000'), payment_date=date(2030, 1, 1))
        for model, pk in ((Loan, loan.pk), (LoanPayment, payment.pk)):
            model.objects.filter(pk=pk).update(created_at=self.moment(date(2026, 3, 7)))
        self.assertEqual(latest_record_date(), date(2026, 3, 7))

    def test_confirm_posts_missed_months_and_clears_warning(self):
        # Tanggal nyata dipakai karena perintah membaca jam PC.
        trust_date(timezone.localdate() - timedelta(days=100))
        with mock.patch('core.management.commands.confirm_date.backup_now') as backup:
            with mock.patch('builtins.input', return_value='tidak'), self.assertRaises(CommandError):
                call_command('confirm_date', stdout=StringIO())
            backup.assert_not_called()
            self.assertEqual(self.interest_count(), 0)

            with mock.patch('builtins.input', return_value='YA'):
                call_command('confirm_date', stdout=StringIO())
        backup.assert_called_once()
        self.assertGreater(self.interest_count(), 0)
        self.assertEqual(clock_problem(), '')

    def test_confirm_accepts_future_dated_records(self):
        trust_date(date(2026, 3, 1))  # pengurus memastikan hari ini 1 Mar, sebelum tanggal transaksi
        self.assertEqual(clock_problem(date(2026, 3, 1)), '')
        self.assertEqual(clock_problem(date(2026, 3, 8)), '')

    def test_damaged_state_file_is_ignored(self):
        (self.tmp / 'tanggal_terakhir.json').write_text('rusak')
        self.assertEqual(clock_problem(date(2026, 3, 14)), '')

    def test_dashboard_shows_warning(self):
        self.client.force_login(get_user_model().objects.create_superuser('admin', 'a@a.id', 'Rahasia-Kuat-123'))
        trust_date(timezone.localdate() - timedelta(days=100))
        self.assertContains(self.client.get('/admin/'), 'mengecek jam')
        trust_date()
        self.assertNotContains(self.client.get('/admin/'), 'mengecek jam')


class CloseBackupTests(TempDirMixin, SimpleTestCase):
    """
    Menjalankan server sungguhan lalu menghentikannya, seperti systemd atau terminal ditutup.
    Di Windows memakai Ctrl+Break; menutup jendela konsol tidak bisa disimulasikan di test.
    """

    def serve_and_stop(self, stop_signal, change=None):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        env = {
            **os.environ, 'SAKU_DATA_DIR': str(self.tmp / 'data'), 'BACKUP_DIR': str(self.tmp),
            'DJANGO_SECRET_KEY': '', 'PYTHONUNBUFFERED': '1',
            # Seperti Windows saat keluaran dialihkan: cp1252 tidak punya karakter "→".
            'PYTHONIOENCODING': 'cp1252',
        }
        process = subprocess.Popen(
            [sys.executable, 'lokal.py', 'start', '--host', '127.0.0.1', '--port', str(port)],
            cwd=settings.BASE_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding='utf-8', errors='replace',
            # Windows: Ctrl+Break hanya bisa dikirim ke grup proses tersendiri.
            creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0),
        )
        timer = threading.Timer(120, process.kill)
        timer.start()
        try:
            output = []
            for line in process.stdout:
                output.append(line)
                if 'Biarkan jendela' in line:
                    break
            else:
                self.fail('Server tidak sempat jalan:\n' + ''.join(output))
            if change:
                with closing(sqlite3.connect(self.tmp / 'data' / 'sakukoperasi.sqlite3', timeout=30)) as db:
                    db.execute(change)
                    db.commit()
            # Server siap menerima koneksi berarti handler sinyal sudah terpasang.
            with socket.create_connection(('127.0.0.1', port), timeout=10) as client:
                client.sendall('GET /admin/login/ HTTP/1.0\r\nHost: localhost\r\n\r\n'.encode())
                client.recv(1)
            process.send_signal(stop_signal)
            output.append(process.communicate()[0])
        finally:
            timer.cancel()
            process.kill()
            process.wait()
        self.assertEqual(process.returncode, 0, ''.join(output))
        return [path for path in list_backups(self.tmp) if AUTO_LABEL in path.name]

    def test_backup_on_close_only_when_data_changed(self):
        if os.name == 'nt':
            stop_signals = (signal.CTRL_BREAK_EVENT, signal.CTRL_BREAK_EVENT)
        else:
            stop_signals = (signal.SIGHUP, signal.SIGINT)
        first = stop_signals[0] if os.name == 'nt' else signal.SIGTERM
        self.assertEqual(len(self.serve_and_stop(first)), 1)  # database baru dibuat
        self.assertEqual(len(self.serve_and_stop(first)), 1)  # tidak ada perubahan
        change = "UPDATE member_savingsproduct SET name = 'Diubah' WHERE code = 'sukarela'"
        for number, stop_signal in enumerate(stop_signals, start=2):
            backups = self.serve_and_stop(stop_signal, change.replace('Diubah', f'Diubah {number}'))
            self.assertEqual(len(backups), number)


class FirstRunTests(TestCase):
    def test_prompt_repeats_until_password_is_valid(self):
        passwords = iter(['12345678', '12345678', 'Rahasia-Kuat-123', 'beda', 'Rahasia-Kuat-123', 'Rahasia-Kuat-123'])
        out = StringIO()
        prompt_admin(out, ask=lambda _: 'ketua', ask_password=lambda _: next(passwords))
        user = get_user_model().objects.get()
        self.assertEqual((user.username, user.is_superuser, user.is_staff), ('ketua', True, True))
        self.assertTrue(user.check_password('Rahasia-Kuat-123'))
        self.assertIn('tidak sama', out.getvalue())

    def test_no_prompt_when_admin_exists(self):
        get_user_model().objects.create_superuser('admin', 'a@a.id', 'Rahasia-Kuat-123')
        with mock.patch('core.first_run.prompt_admin') as prompt:
            ensure_admin(StringIO())
        prompt.assert_not_called()

    def test_without_terminal_uses_environment_password(self):
        with mock.patch('sys.stdin', StringIO()), mock.patch.dict(os.environ, {'DEFAULT_ADMIN_PASSWORD': 'Rahasia-Kuat-123'}):
            ensure_admin(StringIO())
        self.assertTrue(get_user_model().objects.get(username='admin').is_superuser)

    def test_rules_are_seeded_only_once(self):
        seed_rules_if_empty(StringIO())
        count = LoanRateTable.objects.count()
        self.assertGreater(count, 0)
        LoanRateTable.objects.update(admin_fee=1)
        seed_rules_if_empty(StringIO())
        self.assertEqual(LoanRateTable.objects.filter(admin_fee=1).count(), count)
        self.assertEqual(LoanRule.objects.count(), 2)


class HomeDirTests(SimpleTestCase):
    def test_installed_program_keeps_data_outside_program_folder(self):
        with mock.patch.object(envfile, 'FROZEN', True), mock.patch.dict(os.environ, {'PROGRAMDATA': '/pd', 'SAKU_HOME': ''}):
            self.assertEqual(envfile.home_dir(), Path('/pd') / 'SakuKoperasi')

    def test_source_checkout_uses_repository_root(self):
        with mock.patch.dict(os.environ, {'SAKU_HOME': ''}):
            self.assertEqual(envfile.home_dir(), Path(settings.BASE_DIR).parent)

    def test_override(self):
        with mock.patch.dict(os.environ, {'SAKU_HOME': '/lain'}):
            self.assertEqual(envfile.home_dir(), Path('/lain'))
