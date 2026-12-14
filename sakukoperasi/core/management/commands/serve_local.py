import socket

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from core.backup import BackupError
from core.first_run import ensure_admin, seed_rules_if_empty
from core.maintenance import AutoBackup, DateWatcher, daily_job, start_background, startup_maintenance
from core.server_lock import AlreadyRunning, announce_running, server_lock
from core.shutdown import install_stop_handlers
from sakukoperasi.envfile import FROZEN

from ._local import require_sqlite


def lan_addresses():
    """Alamat IPv4 PC ini di jaringan lokal (tidak mengirim data apa pun)."""
    addresses = set()
    for probe in ('192.168.255.255', '10.255.255.255', '172.31.255.255'):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.connect((probe, 9))
                addresses.add(sock.getsockname()[0])
            except OSError:
                pass
    try:
        addresses.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    return sorted(a for a in addresses if not a.startswith(('127.', '0.')))


class Command(BaseCommand):
    help = 'Mode lokal: backup, migrate, pembaruan data, lalu jalankan server Waitress.'

    def add_arguments(self, parser):
        parser.add_argument('--host', default='0.0.0.0')
        parser.add_argument('--port', type=int, default=8000)

    def handle(self, *args, **options):
        require_sqlite()
        if settings.DEBUG:
            raise CommandError('Server lokal tidak boleh dijalankan dengan DJANGO_DEBUG=true.')

        try:
            with server_lock(settings.DATA_DIR):
                announce_running()
                self.serve(options['host'], options['port'])
        except (AlreadyRunning, BackupError) as exc:
            raise CommandError(str(exc)) from exc

    def serve(self, host, port):
        from django.core.wsgi import get_wsgi_application
        from waitress import create_server

        last_backup = startup_maintenance(self.stdout, self.style)
        seed_rules_if_empty(self.stdout)
        ensure_admin(self.stdout)
        # Versi terpasang: file statis sudah dikumpulkan saat build, dan folder programnya hanya-baca.
        if not FROZEN:
            call_command('collectstatic', interactive=False, verbosity=0)
        # Dibuat setelah collectstatic karena WhiteNoise mendata file statis saat aplikasi dibuat.
        application = get_wsgi_application()

        try:
            server = create_server(application, host=host, port=port, threads=8)
        except OSError as exc:
            raise CommandError(f'Port {port} tidak bisa dipakai (mungkin dipakai program lain): {exc}') from exc

        self.stdout.write(self.style.SUCCESS('\nSakuKoperasi sudah jalan. Buka di browser:'))
        self.stdout.write(f'  PC ini          : http://localhost:{port}/admin/')
        for address in lan_addresses():
            self.stdout.write(f'  HP/laptop (WiFi): http://{address}:{port}/admin/')
        self.stdout.write('Biarkan jendela ini terbuka. Untuk berhenti: tekan Ctrl+C atau tutup jendela.\n')
        self.stdout.flush()

        auto_backup = AutoBackup(
            settings.DATABASES['default']['NAME'], settings.BACKUP_INTERVAL_MINUTES,
            last_backup=last_backup, report=self.report,
        )
        watcher = DateWatcher(lambda: daily_job(self.stdout, self.style))

        def final_backup():
            try:
                auto_backup.run_if_changed()
            except Exception as exc:  # noqa: BLE001 - aplikasi sedang ditutup, cukup laporkan
                try:
                    self.stderr.write(f'PERINGATAN: backup saat ditutup gagal: {exc}')
                except OSError:
                    pass

        stop = start_background(watcher.check, auto_backup.tick)
        try:
            install_stop_handlers(final_backup)
            server.run()
        finally:
            stop.set()
            final_backup()

    def report(self, message):
        self.stdout.write(message)
        self.stdout.flush()
