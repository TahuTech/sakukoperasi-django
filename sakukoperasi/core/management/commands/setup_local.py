from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.backup import BackupError
from core.first_run import ensure_admin, seed_rules_if_empty
from core.maintenance import startup_maintenance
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

        seed_rules_if_empty(self.stdout)
        ensure_admin(self.stdout)
