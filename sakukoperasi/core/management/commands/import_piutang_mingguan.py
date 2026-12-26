from core.piutang import mingguan, report

from ._impor import ImportCommand


class Command(ImportCommand):
    help = (
        'Impor buku piutang mingguan dari Excel (Sheet1). Selalu mulai dengan --dry-run; commit hanya bila semua '
        'item tinjauan sudah diputuskan.'
    )
    file_help = 'Berkas .xlsx buku piutang mingguan'
    total_help = 'Total sisa pinjaman di semua baris Excel'

    def run_import(self, path, commit, decisions, options, backup):
        return mingguan.run(path, commit, decisions, options['terima_saran'], backup, options['total_harapan'])

    def console_lines(self, plan):
        return report.excel_check(plan) + report.overlap_totals(plan)

    def write_reports(self, folder, plan, counts, committed, backup_path):
        report.write_review_csv(plan, folder / 'tinjauan.csv')
        report.write_loans_csv(plan, folder / 'pinjaman.csv')
        text = report.summary(plan, counts, committed, backup_path, 'LAPORAN IMPOR PIUTANG MINGGUAN',
                              mingguan.skipped_lines(plan))
        (folder / 'laporan.txt').write_text(text, encoding='utf-8')
