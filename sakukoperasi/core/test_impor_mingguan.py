"""Tes impor piutang mingguan. Semua data fiktif."""

import tempfile
from datetime import date, datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest import mock

import openpyxl
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from core.models import Loan, LoanPayment, Member, Tanggungan
from core.piutang import importer, mingguan
from core.piutang.reader import SheetError

ORDER = {'urutan': 'lanjut'}  # tes ini tidak mengimpor bulanan lebih dulu
HEADER = ['no', 'tanggal', 'alamat ', 'nama', 'pinjam', 'bunga', *(f'P{i}' for i in range(1, 11)), 'Sisa Pembayaran']


def note(text):
    return f'First quarter:\n{text}\n'


def row(no, day, name, loan, *pay):
    """`pay`: (nomor P, jumlah, komentar atau None)."""
    return {'no': no, 'date': day, 'name': name, 'loan': loan, 'pay': pay}


def rows():
    return [
        # Dua pinjaman satu orang; tanpa komentar dan "22026" dijumlahkan jadi saldo awal.
        row(130, datetime(2025, 1, 4), 'Andi Contoh', 500000, (1, 50000, None), (2, 50000, note('14 Februari 22026')),
            (3, 100000, note('18 Januari 2025')), (10, 300000, note('01 Maret 2025'))),
        row(130, datetime(2025, 3, 8), 'Andi Contoh', 1000000, (1, 100000, note('15 Maret 2025'))),
        row(7, datetime(2025, 1, 1), 'Budi Fiktif', 1000000, (1, 100000, note('8 Januari 2025')),
            (2, 100000, note('15 Januari 2015')), (3, 100000, note('01 Februari 2925'))),
        row(7, datetime(2026, 1, 1), 'Budi Fiktif', ' ', (1, 50000, None)),
        row('110]', datetime(2025, 1, 1), 'Citra Rekaan', 1000000),
        row(0, datetime(2025, 1, 1), 'Dewi Karangan', 800000),
        row(8, datetime(2025, 1, 1), 'Wira', 500000, (1, 500000, note('8 Januari 2025'))),
        row(8, datetime(2025, 2, 1), 'Wira', 500000, (1, 500000, note('8 Februari 2025'))),
        row(8, datetime(2025, 3, 1), 'Wiro', 500000, (1, 500000, note('8 Maret 2025'))),
        row(135, datetime(2025, 1, 1), 'Eko Imajiner', 500000, (1, 500000, note('8 Januari 2025'))),
        row(135, datetime(2025, 2, 1), 'Eko Imajiner', 500000),
        row(135, datetime(2025, 4, 1), 'Rudi Samaran', 1500000),
        row(20, None, 'Fani Tanpa Tanggal', 1000000, (1, 800000, None)),
        row(21, datetime(2025, 9, 7), 'Gita Terbalik', 500000, (1, 50000, note('18 Januari 2025'))),
        row(None, datetime(2026, 10, 17), None, None),  # baris cadangan
    ]


def build(path, data):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Sheet1'
    ws.append(HEADER)
    for item in data:
        loan = item['loan']
        number = isinstance(loan, int)
        ws.append([item['no'], item['date'], 'Dusun A', item['name'], loan, loan / 10 if number else 0])
        for column, amount, text in item['pay']:
            cell = ws.cell(ws.max_row, 6 + column, amount)
            if text:
                cell.comment = openpyxl.comments.Comment(text, 'A')
        ws.cell(ws.max_row, 17, loan - sum(p[1] for p in item['pay']) if number else 0)
    wb.save(path)


class WeeklyImportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.path = Path(cls.tmp.name) / 'mingguan.xlsx'

    def run_import(self, data=None, commit=True, decisions=None, accept=True, backup=None):
        build(self.path, data or rows())
        # Target = sisa di Excel dari data uji itu sendiri; pemeriksaannya diuji terpisah di bawah.
        total = sum(max(r['loan'] - sum(p[1] for p in r['pay']), 0) for r in data or rows() if isinstance(r['loan'], int))
        return mingguan.run(self.path, commit, {**ORDER, **(decisions or {})}, accept, backup, total)

    def items(self, plan, code):
        return [item for item in plan.items if item.code == code]

    def loan(self, key):
        return Loan.objects.get(legacy_contract_no=key)

    def test_wrong_layout_is_refused(self):
        openpyxl.Workbook().save(self.path)
        with self.assertRaises(SheetError):
            mingguan.read_sheet(self.path)

    def test_loans_of_one_person_and_values(self):
        self.run_import()
        first, second = self.loan('M130-20250104'), self.loan('M130-20250308')
        self.assertEqual(first.member, second.member)
        self.assertEqual((first.member.id_week, second.loan_number, second.sequence), ('130', '130', 2))
        self.assertEqual((second.loan_type, second.installment_amount, second.installment_duration), ('weekly', 100000, 10))
        self.assertEqual((second.admin_fee, second.disbursed_amount, second.remaining), (100000, 900000, 900000))
        self.assertEqual(first.status, Loan.LoanStatus.LUNAS)

    def test_readable_dates_one_by_one_and_the_rest_as_one_opening_balance(self):
        plan, _ = self.run_import()
        payments = list(self.loan('M130-20250104').payments.order_by('payment_date').values_list('payment_date', 'amount'))
        self.assertEqual(payments, [(date(2025, 1, 4), 100000), (date(2025, 1, 18), 100000), (date(2025, 3, 1), 300000)])
        self.assertEqual(len(self.items(plan, 'tanggal-tak-terbaca')), 1)

    def test_impossible_years_need_a_decision(self):
        plan, _ = self.run_import(commit=False)
        found = self.items(plan, 'tanggal-bayar')
        self.assertEqual(len(found), 2)
        self.assertIn('2015', found[0].issue)
        self.assertIn('2925', found[1].issue)
        self.run_import(decisions={found[0].key: '2025-01-15'})
        dates = set(self.loan('M007-20250101').payments.values_list('payment_date', flat=True))
        self.assertIn(date(2025, 1, 15), dates)

    def test_problem_rows_are_reported_not_guessed(self):
        plan, _ = self.run_import()
        self.assertEqual(len(self.items(plan, 'nominal-kosong')), 1)
        self.assertEqual(len(self.items(plan, 'nomor-janggal')), 2)
        self.assertFalse(Member.objects.filter(name__in=['Citra Rekaan', 'Dewi Karangan', 'Rudi Samaran']).exists())
        self.assertEqual(self.loan('M007-20250101').member.loans.count(), 1)
        self.assertIn('Rp 3.950.000', '\n'.join(mingguan.skipped_lines(plan)))  # Citra, Dewi, Rudi, Fani, Gita

    def test_same_number_with_another_name(self):
        plan, _ = self.run_import(commit=False)
        by_name = {item.name: item for item in self.items(plan, 'nomor-sama-nama-beda')}
        self.assertEqual((by_name['Wiro'].suggestion, by_name['Rudi Samaran'].suggestion), ('gabung', 'lewati'))
        self.run_import(decisions={by_name['Rudi Samaran'].key: '136'})
        self.assertEqual(Member.objects.get(id_week='136').name, 'Rudi Samaran')
        self.assertEqual(Member.objects.get(id_week='008').loans.count(), 3)

    def test_missing_or_reversed_loan_date_needs_a_date(self):
        plan, _ = self.run_import(commit=False)
        found = {item.name: item for item in self.items(plan, 'tanggal-pinjam')}
        self.assertEqual(set(found), {'Fani Tanpa Tanggal', 'Gita Terbalik'})
        self.run_import(decisions={found['Fani Tanpa Tanggal'].key: '2024-12-07'})
        self.assertEqual(self.loan('M020-20241207').remaining, Decimal(200000))

    def test_nonexistent_or_future_date_decision_is_refused(self):
        plan, _ = self.run_import(commit=False)
        key = self.items(plan, 'tanggal-pinjam')[0].key
        for value in ('2025-02-31', '2999-01-01'):
            with self.assertRaises(importer.ImportBlocked):
                self.run_import(decisions={key: value})

    def test_overlapping_open_loans_go_to_review(self):
        data = [row(5, datetime(2025, 1, 1), 'Hadi Samaran', 500000), row(5, datetime(2025, 6, 1), 'Hadi Samaran', 500000)]
        with self.assertRaises(importer.ImportBlocked) as ctx:
            self.run_import(data, accept=True)  # tidak punya saran
        item, = ctx.exception.items
        self.assertEqual((item.key, item.choices), ('tumpang:M005-20250101', 'tetap-ditagih / tutup-lama / lewati-lama'))
        self.run_import(data, decisions={item.key: 'tutup-lama'})
        self.assertEqual(self.loan('M005-20250101').status, Loan.LoanStatus.LUNAS)
        self.assertIn('Ditutup saat impor', self.loan('M005-20250101').payments.get().notes)

    def test_old_loan_still_billed_moves_to_tanggungan(self):
        data = [row(5, datetime(2025, 1, 1), 'Hadi Samaran', 500000, (1, 50000, None)),
                row(5, datetime(2025, 6, 1), 'Hadi Samaran', 500000)]
        for _ in range(2):
            self.run_import(data, decisions={'tumpang:M005-20250101': 'tetap-ditagih'})
        item, old = Tanggungan.objects.get(), self.loan('M005-20250101')
        self.assertEqual((item.member, item.remaining), (old.member, 450000))
        self.assertEqual(old.status, Loan.LoanStatus.LUNAS)
        self.assertIn('Sisa dipindah ke Tanggungan', old.notes)

    def test_total_must_be_given_and_must_match(self):
        data = [row(5, datetime(2025, 1, 1), 'Hadi Samaran', 500000), row(6, None, 'Ira Fiktif', 300000)]
        build(self.path, data)
        with self.assertRaisesMessage(importer.ImportFailed, '--total-harapan'):
            mingguan.run(self.path, True, None, True)
        with self.assertRaises(importer.ImportBlocked) as ctx:
            mingguan.run(self.path, True, ORDER, True, None, Decimal(500000))
        self.assertEqual([item.code for item in ctx.exception.items], ['total-beda'])
        self.assertEqual(Loan.objects.count(), 0)
        # Baris yang dilewati (tanpa tanggal) tetap ikut dihitung, sama seperti di Excel.
        mingguan.run(self.path, True, ORDER, True, None, Decimal(800000))
        self.assertEqual(Loan.objects.count(), 1)

    def test_dry_run_and_open_items_save_nothing(self):
        backup = mock.Mock()
        self.run_import(commit=False, backup=backup)
        with self.assertRaises(importer.ImportBlocked):
            self.run_import(accept=False, backup=backup)
        backup.assert_not_called()
        self.assertEqual((Member.objects.count(), Loan.objects.count()), (0, 0))

    def test_repeating_the_import_adds_nothing(self):
        def counts():
            return Member.objects.count(), Loan.objects.count(), LoanPayment.objects.count()
        self.run_import()
        before = counts()
        _, written = self.run_import()
        self.assertEqual((counts(), written['loans']), (before, 0))

    def test_failure_rolls_everything_back(self):
        Member.objects.create(id_member='A-1', name='Orang Lain', address='x', id_week='130')
        real, calls = mingguan._write_loan, []

        def broken(*args):
            calls.append(1)
            if len(calls) == 3:
                raise ValidationError('gagal buatan')
            return real(*args)

        with mock.patch.object(mingguan, '_write_loan', broken), self.assertRaises(importer.ImportFailed):
            self.run_import()
        self.assertEqual((Member.objects.count(), Loan.objects.count()), (1, 0))
        self.assertEqual(Member.objects.get().id_week, '130')

    def test_number_held_by_someone_else_is_swapped_only_by_decision(self):
        other = Member.objects.create(id_member='A-1', name='Orang Lain', address='x', id_week='130')
        with self.assertRaises(importer.ImportBlocked) as ctx:
            self.run_import(accept=False)
        self.assertIn('id-week-terpakai', {item.code for item in ctx.exception.items})
        self.run_import()
        other.refresh_from_db()
        self.assertNotIn(int(other.id_week), {130, 7, 8, 135})
        self.assertEqual(self.loan('M130-20250104').member.name, 'Andi Contoh')

    def test_holder_with_weekly_loans_keeps_the_number(self):
        self.run_import([row(130, datetime(2025, 1, 1), 'Orang Lain', 500000)])
        self.run_import()
        self.assertEqual(Member.objects.get(id_week='130').name, 'Orang Lain')
        self.assertFalse(Loan.objects.filter(legacy_contract_no='M130-20250104').exists())

    def monthly_member(self, name='Andi Contoh', week='001', contract='901', code='IMP-0001'):
        """Anggota hasil impor bulanan, dengan id_week otomatis."""
        member = Member.objects.create(id_member=code, name=name, address='Dusun Mawar', id_week=week)
        loan = Loan.objects.create(
            member=member, loan_number=member.id_month, legacy_contract_no=contract, loan_date=date(2025, 1, 1),
            loan_amount=1000, total_due=1000, installment_amount=1000, installment_duration=1)
        LoanPayment.objects.create(loan=loan, amount=1000)
        return member

    def test_member_from_the_monthly_import_is_offered_never_guessed(self):
        # Nama mirip, dan nomornya kebetulan sama: tetap harus diputuskan, juga dengan --terima-saran.
        known = self.monthly_member('Andy Contoh', week='130')
        with self.assertRaises(importer.ImportBlocked) as ctx:
            self.run_import()
        item, = ctx.exception.items
        self.assertEqual((item.code, item.suggestion), ('hubungkan-anggota', ''))
        self.assertEqual(item.choices, 'hubungkan:IMP-0001 / anggota-baru')
        self.assertIn('IMP-0001 "Andy Contoh" (Dusun Mawar; pinjaman bulanan 901)', item.issue)
        self.run_import(decisions={item.key: 'hubungkan: IMP-0001'})
        known.refresh_from_db()
        self.assertEqual((known.id_week, known.loans.count()), ('130', 3))
        self.assertFalse(Member.objects.filter(name='Andi Contoh').exists())

    def test_linked_member_takes_the_number_from_excel(self):
        known = self.monthly_member(week='007')  # nomor otomatisnya milik orang lain di buku mingguan
        self.run_import(decisions={'anggota:130': 'hubungkan:IMP-0001'})
        known.refresh_from_db()
        self.assertEqual((known.id_week, known.loans.count()), ('130', 3))
        self.assertEqual(Member.objects.get(id_week='007').name, 'Budi Fiktif')

    def test_new_member_when_refused_and_invalid_choice_is_refused(self):
        known = self.monthly_member()
        with self.assertRaises(importer.ImportBlocked):
            self.run_import(decisions={'anggota:130': 'hubungkan:IMP-0099'})
        self.run_import(decisions={'anggota:130': 'anggota-baru'})
        self.assertEqual(known.loans.count(), 1)
        self.assertEqual(Member.objects.filter(name='Andi Contoh').count(), 2)

    def test_automatic_number_of_an_unrelated_import_is_replaced_without_asking(self):
        other = self.monthly_member('Orang Lain', week='130')
        plan, _ = self.run_import()
        self.assertEqual([i.needs_decision for i in self.items(plan, 'id-week-diganti')], [False])
        other.refresh_from_db()
        self.assertNotIn(int(other.id_week), {130, 7, 8, 135})

    def test_similar_member_with_weekly_loans_is_reported(self):
        self.run_import([row(50, datetime(2025, 1, 1), 'Andi Contoh', 500000)])
        with self.assertRaises(importer.ImportBlocked) as ctx:
            self.run_import()
        item, = ctx.exception.items
        self.assertEqual(item.choices, 'anggota-baru / lewati')
        self.assertIn('mingguan 050', item.issue)

    def test_monthly_first(self):
        build(self.path, rows())
        self.assertIn('urutan', {i.key for i in mingguan.make_plan(self.path).unresolved})
        self.monthly_member('Orang Lain')
        self.assertNotIn('urutan', {i.key for i in mingguan.make_plan(self.path).unresolved})

    def test_command_writes_reports(self):
        build(self.path, rows())
        folder = Path(self.tmp.name) / 'laporan'
        out = StringIO()
        call_command('import_piutang_mingguan', str(self.path), '--dry-run', '--keluaran', str(folder), stdout=out)
        self.assertIn('Target: belum diberikan', out.getvalue())
        self.assertEqual({p.name for p in folder.iterdir()}, {'laporan.txt', 'tinjauan.csv', 'pinjaman.csv'})
        self.assertIn('PIUTANG MINGGUAN', (folder / 'laporan.txt').read_text(encoding='utf-8'))
        for extra, message in (((), '--total-harapan'), (('--total-harapan', '1.000'), 'Commit ditolak')):
            with self.assertRaisesMessage(CommandError, message):
                call_command('import_piutang_mingguan', str(self.path), '--commit', '--keluaran', str(folder), *extra,
                             stdout=StringIO())
