"""
Pekerjaan otomatis mode lokal. PC tidak menyala 24 jam, jadi pengganti cron:
dijalankan saat aplikasi start, dan lagi bila tanggal berganti selagi aplikasi jalan.
"""

import logging
import threading

from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.db.models import Max, Min
from django.utils import timezone

from .backup import create_backup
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


def backup_now(stdout, style, label=''):
    result = create_backup(
        settings.DATABASES['default']['NAME'], settings.BACKUP_DIR, settings.LOCAL_BACKUP_DIR, label=label,
    )
    if result.warning:
        stdout.write(style.WARNING(f'PERINGATAN: {result.warning}'))
    stdout.write(f'Backup: {result.path}')
    return result


def startup_maintenance(stdout, style):
    """Backup → migrate → status pinjaman → bunga yang terlewat. Backup gagal = berhenti."""
    stdout.write(f'Tanggal PC: {timezone.localdate():%d/%m/%Y} (pastikan benar).')
    database = settings.DATABASES['default']['NAME']
    connection.close()
    if database.exists() and database.stat().st_size:
        backup_now(stdout, style)
    call_command('migrate', interactive=False, stdout=stdout)
    call_command('refresh_loan_status', stdout=stdout)
    try:
        catch_up_interest(stdout)
    except Exception:
        # Aplikasi tetap dibuka; bulan yang gagal dicoba lagi pada start berikutnya.
        logger.exception('Posting bunga gagal')
        stdout.write(style.ERROR('PERINGATAN: posting bunga gagal, hubungi pengelola aplikasi.'))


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


def daily_job():
    call_command('refresh_loan_status')
    catch_up_interest()


def start_date_watcher(watcher, interval=CHECK_INTERVAL_SECONDS):
    """Jalankan pengecekan di thread latar. Mengembalikan Event untuk menghentikannya."""
    stop = threading.Event()

    def loop():
        while not stop.wait(interval):
            try:
                watcher.check()
            except Exception:
                logger.exception('Pembaruan harian gagal')
            finally:
                connection.close()

    threading.Thread(target=loop, name='pembaruan-harian', daemon=True).start()
    return stop
