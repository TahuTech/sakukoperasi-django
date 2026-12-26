"""Alur bersama semua perintah impor Excel: dry-run/commit, keputusan, backup, dan folder laporan."""

import re
from argparse import ArgumentTypeError
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.backup import BackupError, create_backup
from core.piutang import importer
from core.piutang.reader import SheetError


def rupiah_argument(text):
    """Menerima 1500000, 1.500.000, atau Rp 1.500.000. Pemisah yang meragukan ditolak, bukan ditebak."""
    value = re.sub(r'^rp\.?\s*', '', text.strip(), flags=re.IGNORECASE)
    if not re.fullmatch(r'\d+|\d{1,3}(?:\.\d{3})+', value):
        raise ArgumentTypeError(f'"{text}" bukan nominal rupiah; contoh: 1500000 atau 1.500.000')
    return Decimal(value.replace('.', ''))


class ImportCommand(BaseCommand):
    file_help = 'Berkas .xlsx'
    total_help = ''  # bila diisi, perintah menerima --total-harapan (wajib saat commit)

    def console_lines(self, plan):
        """Ringkasan yang langsung ditampilkan di layar."""
        return []

    def run_import(self, path, commit, decisions, options, backup):
        """Mengembalikan (plan, counts)."""
        raise NotImplementedError

    def write_reports(self, folder, plan, counts, committed, backup_path):
        raise NotImplementedError

    def add_arguments(self, parser):
        parser.add_argument('file', help=self.file_help)
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument('--dry-run', action='store_true', help='Hanya laporan, tidak menyimpan apa pun')
        mode.add_argument('--commit', action='store_true', help='Simpan ke database (satu transaksi)')
        parser.add_argument('--keputusan', help='tinjauan.csv yang kolom "keputusan"-nya sudah diisi')
        parser.add_argument('--terima-saran', action='store_true',
                            help='Anggap semua "saran" di tinjauan sebagai keputusan (tetap tampil di laporan)')
        parser.add_argument('--keluaran', help='Folder laporan (default: laporan-impor-<waktu> di folder data)')
        parser.add_argument('--sudah-backup', action='store_true',
                            help='Wajib untuk commit di PostgreSQL: backup dibuat sendiri dengan pg_dump')
        if self.total_help:
            parser.add_argument('--total-harapan', type=rupiah_argument, metavar='RUPIAH',
                                help=f'{self.total_help}; wajib untuk commit')

    def handle(self, *args, **options):
        path = Path(options['file'])
        if not path.is_file():
            raise CommandError(f'Berkas tidak ditemukan: {path}')
        commit = options['commit']
        decisions = importer.load_decisions(options['keputusan']) if options['keputusan'] else {}
        backup_info = {}

        def backup():
            if not settings.LOCAL_MODE:
                if not options['sudah_backup']:
                    raise CommandError('Commit di PostgreSQL: buat backup dengan pg_dump lalu tambahkan --sudah-backup.')
                return
            try:
                result = create_backup(settings.DATABASES['default']['NAME'], settings.BACKUP_DIR,
                                       settings.LOCAL_BACKUP_DIR, label='sebelum-impor')
            except BackupError as exc:
                raise CommandError(f'Backup gagal, impor dibatalkan: {exc}') from exc
            backup_info['path'] = str(result.path)
            if result.warning:
                self.stdout.write(self.style.WARNING(f'PERINGATAN: {result.warning}'))

        try:
            plan, counts = self.run_import(path, commit, decisions, options, backup)
        except SheetError as exc:
            raise CommandError(str(exc)) from exc
        except importer.ImportRejected as exc:
            folder = self._folder(options)
            self.write_reports(folder, exc.plan, None, False, '')
            raise CommandError(
                f'Commit ditolak, tidak ada yang masuk: {exc}\n' + '\n'.join(exc.blockers[:20]) + f'\nLaporan: {folder}'
            ) from exc
        except importer.ImportBlocked as exc:
            folder = self._folder(options)
            self.write_reports(folder, exc.plan, None, False, '')
            raise CommandError(
                f'Commit ditolak, tidak ada yang masuk: {len(exc.items)} item tinjauan belum diputuskan. '
                'Isi kolom "keputusan" di tinjauan.csv lalu ulangi dengan --keputusan, atau pakai --terima-saran '
                '(item tanpa saran tetap harus diputuskan sendiri). '
                f'Laporan: {folder}'
            ) from exc
        except importer.ImportFailed as exc:
            raise CommandError(str(exc)) from exc

        folder = self._folder(options)
        self.write_reports(folder, plan, counts, commit, backup_info.get('path', ''))
        style = self.style.SUCCESS if commit else self.style.WARNING
        self.stdout.write(style('COMMIT selesai.' if commit else 'DRY-RUN selesai, tidak ada data yang disimpan.'))
        self.stdout.write(f'Laporan: {folder}')
        for line in self.console_lines(plan):
            self.stdout.write(line)
        if plan.blockers:
            self.stdout.write(self.style.ERROR(
                f'COMMIT AKAN DITOLAK: berkas tidak terbaca dengan benar ({len(plan.blockers)} masalah).'))
        if not commit and plan.unresolved:
            self.stdout.write(f'Butuh keputusan: {len(plan.unresolved)} item (lihat tinjauan.csv).')

    @staticmethod
    def _folder(options):
        base = options['keluaran'] or settings.DATA_DIR / f'laporan-impor-{timezone.localtime():%Y%m%d-%H%M%S}'
        return importer.output_dir(base)
