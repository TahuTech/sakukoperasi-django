from django.core.management.base import BaseCommand, CommandError

from core.backup import BackupError
from core.maintenance import backup_now

from ._local import require_sqlite


class Command(BaseCommand):
    help = 'Backup database SQLite ke BACKUP_DIR (aman dijalankan saat aplikasi sedang dipakai).'

    def handle(self, *args, **options):
        require_sqlite()
        try:
            backup_now(self.stdout, self.style)
        except BackupError as exc:
            raise CommandError(str(exc)) from exc
