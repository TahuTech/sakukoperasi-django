from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from core.backup import BackupError, list_backups, restore_backup, validate_backup
from core.server_lock import AlreadyRunning, server_lock

from ._local import require_sqlite


class Command(BaseCommand):
    help = 'Kembalikan database dari file backup. Data sekarang dibackup lebih dulu.'

    def add_arguments(self, parser):
        parser.add_argument('file', nargs='?', help='File backup. Tanpa ini: pilih dari daftar.')
        parser.add_argument('--yes', action='store_true', help='Tanpa konfirmasi.')

    def handle(self, *args, **options):
        require_sqlite()
        try:
            with server_lock(settings.DATA_DIR):
                source = Path(options['file']) if options['file'] else self.choose()
                validate_backup(source)
                if not options['yes']:
                    self.stdout.write(f'Data sekarang akan diganti dengan isi: {source}')
                    if input('Ketik YA untuk melanjutkan: ').strip().upper() != 'YA':
                        raise CommandError('Restore dibatalkan.')
                connections.close_all()
                previous = restore_backup(
                    source, settings.DATABASES['default']['NAME'], settings.BACKUP_DIR, settings.LOCAL_BACKUP_DIR,
                )
        except (AlreadyRunning, BackupError) as exc:
            raise CommandError(str(exc)) from exc

        if previous:
            if previous.warning:
                self.stdout.write(self.style.WARNING(f'PERINGATAN: {previous.warning}'))
            self.stdout.write(f'Data sebelum restore disimpan di: {previous.path}')
        self.stdout.write(self.style.SUCCESS('Restore selesai. Jalankan aplikasi seperti biasa.'))

    def choose(self):
        folders = dict.fromkeys((settings.BACKUP_DIR, settings.LOCAL_BACKUP_DIR))
        files = [path for folder in folders for path in list_backups(folder)]
        files.sort(key=lambda path: path.name, reverse=True)
        if not files:
            raise CommandError('Belum ada file backup.')
        for number, path in enumerate(files, 1):
            self.stdout.write(f'{number:3}. {path}')
        answer = input('Nomor backup yang dipakai (kosong = batal): ').strip()
        if not answer.isdigit() or not 1 <= int(answer) <= len(files):
            raise CommandError('Restore dibatalkan.')
        return files[int(answer) - 1]
