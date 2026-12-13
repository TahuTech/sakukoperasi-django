"""
Pekerjaan otomatis mode lokal. PC tidak menyala 24 jam, jadi pengganti cron:
dijalankan saat aplikasi start, dan lagi bila tanggal berganti selagi aplikasi jalan.
"""

import logging
import threading
import time

from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.db.models import Max, Min
from django.utils import timezone

from .backup import AUTO_LABEL, create_backup, fingerprint
from .clock import clock_problem, trust_date
from .member_savings import iter_months, previous_month
from .models import SavingsInterestRule, SavingsTransaction

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 60


def pending_interest_periods(today=None):
    """
    Bulan (tanggal 1) yang perlu diposting bunganya, berurutan s.d. bulan lalu.

    Dimulai dari periode terakhir yang pernah diposting (diulang agar posting yang terputus
    di tengah jalan dilengkapi); bila belum pernah, dari bulan aturan bunga pertama berlaku.
    Posting tidak bisa dobel: rekening yang sudah menerima bunga suatu periode dilewati.
    """
    today = today or timezone.localdate()
    start = SavingsTransaction.objects.filter(
        transaction_type=SavingsTransaction.TransactionType.INTEREST,
    ).aggregate(last=Max('interest_period'))['last']
    start = start or SavingsInterestRule.objects.aggregate(first=Min('effective_from'))['first']
    if start is None:
        return []
    return list(iter_months(start, previous_month(today)))


def catch_up_interest(stdout=None, today=None):
    for period in pending_interest_periods(today):
        call_command('apply_savings_interest', period=f'{period:%Y-%m}', stdout=stdout)


def guarded_catch_up(stdout, style, today=None):
    """Posting bunga yang terlewat, hanya bila tanggal PC masuk akal. False bila ditahan."""
    problem = clock_problem(today)
    if problem:
        stdout.write(style.ERROR(f'PERINGATAN JAM: {problem}'))
        stdout.write(style.ERROR(
            'Bunga simpanan TIDAK diposting. Cek tanggal & jam PC. Bila sudah benar, jalankan confirm-date '
            '(shortcut "Konfirmasi Tanggal", windows\\confirm-date.bat, atau linux/confirm-date.sh).'
        ))
        return False
    trust_date(today)
    catch_up_interest(stdout, today)
    return True


def backup_now(stdout, style, label=''):
    result = create_backup(
        settings.DATABASES['default']['NAME'], settings.BACKUP_DIR, settings.LOCAL_BACKUP_DIR, label=label,
    )
    if result.warning:
        stdout.write(style.WARNING(f'PERINGATAN: {result.warning}'))
    stdout.write(f'Backup: {result.path}')
    return result


def startup_maintenance(stdout, style):
    """
    Backup → migrate → status pinjaman → bunga yang terlewat. Backup gagal = berhenti.
    Mengembalikan file backup yang dibuat (None bila database belum ada).
    """
    stdout.write(f'Tanggal PC: {timezone.localdate():%d/%m/%Y} (pastikan benar).')
    database = settings.DATABASES['default']['NAME']
    connection.close()
    backup = None
    if database.exists() and database.stat().st_size:
        backup = backup_now(stdout, style).path
    call_command('migrate', interactive=False, stdout=stdout)
    call_command('refresh_loan_status', stdout=stdout)
    try:
        guarded_catch_up(stdout, style)
    except Exception:
        # Aplikasi tetap dibuka; bulan yang gagal dicoba lagi pada start berikutnya.
        logger.exception('Posting bunga gagal')
        stdout.write(style.ERROR('PERINGATAN: posting bunga gagal, hubungi pengelola aplikasi.'))
    return backup


class AutoBackup:
    """Backup berkala dan saat ditutup, hanya bila data berubah sejak backup sebelumnya."""

    def __init__(self, database, interval_minutes, last_backup=None, report=print, clock=time.monotonic):
        self.database = database
        self.interval = interval_minutes * 60
        self.report = report
        self.clock = clock
        self.last_run = clock()
        # Dibandingkan dengan isi file backup terakhir, bukan database saat ini, agar perubahan
        # setelah backup itu (mis. bunga yang baru diposting) ikut terbackup.
        self.saved = fingerprint(last_backup) if last_backup else None
        # Penutupan bisa bersamaan dengan backup berkala.
        self.lock = threading.Lock()

    def tick(self):
        """Dipanggil berkala; interval 0 mematikan backup berkala (backup saat ditutup tetap jalan)."""
        if self.interval and self.clock() - self.last_run >= self.interval:
            self.last_run = self.clock()
            self.run_if_changed()

    def run_if_changed(self):
        with self.lock:
            if fingerprint(self.database) == self.saved:
                return None
            result = create_backup(
                self.database, settings.BACKUP_DIR, settings.LOCAL_BACKUP_DIR, label=AUTO_LABEL,
            )
            self.saved = fingerprint(result.path)
        warning = f'PERINGATAN: {result.warning}\n' if result.warning else ''
        try:
            self.report(f'{warning}Backup otomatis: {result.path}')
        except OSError:
            pass  # jendela/terminal sudah tertutup
        return result


class DateWatcher:
    """Jalankan `job` sekali setiap tanggal berganti. Bila gagal, dicoba lagi pada pengecekan berikutnya."""

    def __init__(self, job, today=timezone.localdate):
        self.job = job
        self.today = today
        self.last_date = today()

    def check(self):
        current = self.today()
        if current == self.last_date:
            return False
        self.job()
        self.last_date = current
        return True


def daily_job(stdout, style):
    call_command('refresh_loan_status', stdout=stdout)
    guarded_catch_up(stdout, style)


def start_background(*tasks, interval=CHECK_INTERVAL_SECONDS):
    """Jalankan tiap tugas berkala di thread latar. Mengembalikan Event untuk menghentikannya."""
    stop = threading.Event()

    def loop():
        while not stop.wait(interval):
            for task in tasks:
                try:
                    task()
                except Exception:
                    logger.exception('Tugas latar gagal')
                finally:
                    connection.close()

    threading.Thread(target=loop, name='tugas-latar', daemon=True).start()
    return stop
