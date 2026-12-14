import sys

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from core.backup import BackupError
from core.maintenance import startup_maintenance
from core.models import LoanRateTable, LoanRule
from core.server_lock import AlreadyRunning, server_lock

from ._local import require_sqlite


class Command(BaseCommand):
    help = 'Persiapan mode lokal: database, tarif awal (bila kosong), dan akun admin. Aman dijalankan ulang.'

    def handle(self, *args, **options):
        require_sqlite()
        try:
            with server_lock(settings.DATA_DIR):
                startup_maintenance(self.stdout, self.style)
        except (AlreadyRunning, BackupError) as exc:
            raise CommandError(str(exc)) from exc

        # Hanya saat masih kosong, agar tarif yang sudah diubah pengurus tidak tertimpa.
        if not LoanRule.objects.exists() and not LoanRateTable.objects.exists():
            call_command('seed_loan_rules', stdout=self.stdout)

        if not get_user_model().objects.filter(is_superuser=True).exists():
            if sys.stdin.isatty():
                self.stdout.write('\nBuat akun admin (minimal 8 karakter, tidak umum, tidak hanya angka):')
                call_command('createsuperuser')
            else:
                call_command('seed_default_admin', if_not_exists=True, stdout=self.stdout)
