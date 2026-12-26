from core import tabungan_impor
from core.piutang import report
from core.piutang.plan import _money, total_line

from ._impor import ImportCommand


class Command(ImportCommand):
    help = (
        'Impor tabungan sukarela dari Excel (blok "KARTU SIMPANAN TAHUN 2026"): saldo awal + ringkasan masuk/keluar '
        'setahun per nasabah. Selalu mulai dengan --dry-run.'
    )
    file_help = 'Berkas .xlsx tabungan nasabah'
    total_help = 'Total saldo akhir semua nasabah yang diimpor'

    def add_arguments(self, parser):
        super().add_arguments(parser)
        parser.add_argument('--perlu-dicek', action='append', default=[], metavar='NAMA',
                            help='Nasabah kartu 2025 yang tidak ada di blok 2026 tetapi tetap diimpor dengan tanda '
                                 '"PERLU DICEK" (boleh diulang)')

    def run_import(self, path, commit, decisions, options, backup):
        return tabungan_impor.run(path, commit, decisions, options['terima_saran'], backup, options['total_harapan'],
                                  options['perlu_dicek'])

    def console_lines(self, plan):
        return [f'Total saldo akhir: {_money(plan.total)}', total_line(plan.total, plan.expected)]

    def write_reports(self, folder, plan, counts, committed, backup_path):
        report.write_review_csv(plan, folder / 'tinjauan.csv')
        tabungan_impor.write_accounts_csv(plan, folder / 'nasabah.csv')
        (folder / 'laporan.txt').write_text(
            tabungan_impor.summary(plan, counts, committed, backup_path), encoding='utf-8')
