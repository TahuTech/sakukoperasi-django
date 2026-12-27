from pathlib import Path

from django.core.management.base import CommandError

from core.piutang import mingguan, report

from ._impor import ImportCommand


class Command(ImportCommand):
    help = (
        'Impor piutang mingguan: pinjaman dan sisa dari kartu sisa, nomor orang juga dari buku lama. Selalu mulai '
        'dengan --dry-run; commit hanya bila semua item tinjauan sudah diputuskan.'
    )
    file_help = 'Berkas .xlsx kartu sisa piutang mingguan'
    total_help = 'Total sisa pinjaman di semua baris kartu'

    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument('--buku', required=True,
                            help='Berkas .xlsx buku piutang mingguan lama; hanya untuk daftar orang dan nomornya')

    def run_import(self, path, commit, decisions, options, backup):
        book = Path(options['buku'])
        if not book.is_file():
            raise CommandError(f'Berkas tidak ditemukan: {book}')
        return mingguan.run(path, book, commit, decisions, options['terima_saran'], backup, options['total_harapan'])

    def console_lines(self, plan):
        return report.excel_check(plan) + report.overlap_totals(plan)

    def write_reports(self, folder, plan, counts, committed, backup_path):
        report.write_review_csv(plan, folder / 'tinjauan.csv')
        report.write_loans_csv(plan, folder / 'pinjaman.csv')
        text = report.summary(plan, counts, committed, backup_path, 'LAPORAN IMPOR PIUTANG MINGGUAN',
                              mingguan.report_lines(plan))
        (folder / 'laporan.txt').write_text(text, encoding='utf-8')
