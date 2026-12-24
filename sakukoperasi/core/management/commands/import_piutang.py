from core.piutang import importer, report

from ._impor import ImportCommand


class Command(ImportCommand):
    help = (
        'Impor piutang bulanan dari Excel (sheet "Sekarang (2)"). Selalu mulai dengan --dry-run: tidak ada data '
        'yang disimpan, hanya laporan + tinjauan.csv. Commit hanya bila semua item tinjauan sudah diputuskan.'
    )
    file_help = 'Berkas .xlsx piutang bulanan'

    def run_import(self, path, commit, decisions, options, backup):
        return importer.run(path, commit, decisions, options['terima_saran'], backup)

    def console_lines(self, plan):
        return report.excel_check(plan) + report.overlap_totals(plan)

    def write_reports(self, folder, plan, counts, committed, backup_path):
        report.write_review_csv(plan, folder / 'tinjauan.csv')
        report.write_loans_csv(plan, folder / 'pinjaman.csv')
        (folder / 'laporan.txt').write_text(report.summary(plan, counts, committed, backup_path), encoding='utf-8')
