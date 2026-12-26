from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.backup import BackupError, create_backup
from core.piutang import importer, report
from core.piutang.reader import SheetError


class Command(BaseCommand):
    help = (
        'Impor piutang bulanan dari Excel (sheet "Sekarang (2)"). Selalu mulai dengan --dry-run: tidak ada data '
        'yang disimpan, hanya laporan + tinjauan.csv. Commit hanya bila semua item tinjauan sudah diputuskan.'
    )

    def add_arguments(self, parser):
        parser.add_argument('file', help='Berkas .xlsx piutang bulanan')
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument('--dry-run', action='store_true', help='Hanya laporan, tidak menyimpan apa pun')
        mode.add_argument('--commit', action='store_true', help='Simpan ke database (satu transaksi)')
        parser.add_argument('--keputusan', help='tinjauan.csv yang kolom "keputusan"-nya sudah diisi')
        parser.add_argument('--terima-saran', action='store_true',
                            help='Anggap semua "saran" di tinjauan sebagai keputusan (tetap tampil di laporan)')
        parser.add_argument('--keluaran', help='Folder laporan (default: laporan-impor-<waktu> di folder data)')
        parser.add_argument('--sudah-backup', action='store_true',
                            help='Wajib untuk commit di PostgreSQL: backup dibuat sendiri dengan pg_dump')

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
            plan, counts = importer.run(path, commit, decisions, options['terima_saran'], backup)
        except SheetError as exc:
            raise CommandError(str(exc)) from exc
        except importer.ImportRejected as exc:
            plan = importer.make_plan(path, decisions, options['terima_saran'])
            self._write(plan, None, options, False)
            raise CommandError(
                f'Commit ditolak, tidak ada yang masuk: {exc}\n' + '\n'.join(exc.blockers[:20])
            ) from exc
        except importer.ImportBlocked as exc:
            plan = importer.make_plan(path, decisions, options['terima_saran'])
            self._write(plan, None, options, False)
            raise CommandError(
                f'Commit ditolak, tidak ada yang masuk: {len(exc.items)} item tinjauan belum diputuskan. '
                'Isi kolom "keputusan" di tinjauan.csv lalu ulangi dengan --keputusan, atau pakai --terima-saran '
                '(item tanpa saran tetap harus diputuskan sendiri).'
            ) from exc
        except importer.ImportFailed as exc:
            raise CommandError(str(exc)) from exc

        folder = self._write(plan, counts, options, commit, backup_info.get('path', ''))
        style = self.style.SUCCESS if commit else self.style.WARNING
        self.stdout.write(style('COMMIT selesai.' if commit else 'DRY-RUN selesai, tidak ada data yang disimpan.'))
        self.stdout.write(f'Laporan: {folder}')
        for line in report.excel_check(plan) + report.overlap_totals(plan):
            self.stdout.write(line)
        if plan.blockers:
            self.stdout.write(self.style.ERROR(f'COMMIT AKAN DITOLAK: berkas tidak terbaca dengan benar ({len(plan.blockers)} masalah).'))
        if not commit and plan.unresolved:
            self.stdout.write(f'Butuh keputusan: {len(plan.unresolved)} item (lihat tinjauan.csv).')

    def _write(self, plan, counts, options, committed, backup_path=''):
        base = options['keluaran'] or settings.DATA_DIR / f'laporan-impor-{timezone.localtime():%Y%m%d-%H%M%S}'
        folder = importer.output_dir(base)
        report.write_review_csv(plan, folder / 'tinjauan.csv')
        report.write_loans_csv(plan, folder / 'pinjaman.csv')
        (folder / 'laporan.txt').write_text(report.summary(plan, counts, committed, backup_path), encoding='utf-8')
        return folder
