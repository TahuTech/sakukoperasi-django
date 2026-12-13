from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.backup import BackupError
from core.clock import clock_problem, trust_date
from core.maintenance import backup_now, catch_up_interest

from ._local import require_sqlite


class Command(BaseCommand):
    help = 'Konfirmasi bahwa tanggal PC sudah benar, lalu posting bunga yang tertahan.'

    def add_arguments(self, parser):
        parser.add_argument('--yes', action='store_true', help='Tanpa konfirmasi.')

    def handle(self, *args, **options):
        require_sqlite()
        today = timezone.localdate()
        problem = clock_problem(today)
        if not problem:
            self.stdout.write('Tanggal PC wajar, tidak ada yang perlu dikonfirmasi.')
            return

        self.stdout.write(self.style.WARNING(problem))
        if not options['yes']:
            self.stdout.write(f'Tanggal PC sekarang: {timezone.localtime():%d/%m/%Y %H:%M}. Cocokkan dengan kalender.')
            self.stdout.write('Bunga yang sudah diposting TIDAK bisa dihapus.')
            if input('Ketik YA bila tanggal ini benar: ').strip().upper() != 'YA':
                raise CommandError('Dibatalkan. Betulkan tanggal & jam PC, lalu jalankan lagi aplikasinya.')

        try:
            backup_now(self.stdout, self.style)
        except BackupError as exc:
            raise CommandError(str(exc)) from exc
        trust_date(today)
        catch_up_interest(self.stdout, today)
        self.stdout.write(self.style.SUCCESS('Tanggal dikonfirmasi.'))
