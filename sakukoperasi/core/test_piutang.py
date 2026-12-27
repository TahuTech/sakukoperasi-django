"""Tes impor piutang. Berkas Excel dibuat di tes ini dengan data fiktif; tidak ada data anggota asli."""

import csv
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
from django.db import IntegrityError, transaction
from django.test import TestCase

from core.kasir.data import search_members
from core.models import Jaminan, Loan, LoanPayment, Member, MemberSavingsAccount, Savings, SavingsTransaction, Tanggungan
from core.piutang import importer, reader, report
from core.piutang.dates import parse_comment, parse_date_text
from core.piutang.plan import build_plan
from core.piutang.reader import SheetError, read_sheet, split_name

HEADER = ['no anggota', 'tanggal', 'alamat', 'nama', 'cicilan', 'pinjaman', 'bunga', 'total'] + [
    f'p{i}' for i in range(1, 13)] + ['sisa', 'jaminan', 'merk', 'tahun', 'denda', None]


def comment(day_text):
    return f'Administrator:\n{day_text}'


def build_workbook(path, rows):
    """`rows`: dict kolom-hasil → nilai; kunci 'pay' = [(nomor p, jumlah, teks komentar atau None)]."""
    wb = openpyxl.Workbook()
    wb.active.title = 'Sekarang'
    ws = wb.create_sheet('Sekarang (2)')
    ws.append(HEADER)
    for row in rows:
        values = [None] * 26
        values[0], values[1], values[2], values[3] = row['no'], row['date'], row.get('addr', 'Dusun A'), row['name']
        if row.get('swapped'):
            values[2], values[3] = values[3], values[2]
        values[4], values[5] = row.get('tenor'), row.get('loan')
        values[20] = row.get('sisa')
        if row.get('loan') and row.get('tenor'):
            values[7] = row.get('total', row['loan'] * (1 + Decimal(row['tenor']) * Decimal('0.02')))
        if row.get('total') is not None:
            values[7] = row['total']
        values[21], values[22], values[23] = row.get('jaminan'), row.get('merk'), row.get('tahun')
        values[24], values[25] = row.get('fine'), row.get('note')
        ws.append([float(v) if isinstance(v, Decimal) else v for v in values])
        number = ws.max_row
        for col, amount, text in row.get('pay', []):
            cell = ws.cell(number, 8 + col, amount)
            if text is not None:
                cell.comment = openpyxl.comments.Comment(text, 'Administrator')
    wb.save(path)


class _Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.path = Path(cls.tmp.name) / 'contoh.xlsx'

    def make(self, rows):
        build_workbook(self.path, rows)
        return self.path


class DateParsingTests(TestCase):
    def test_indonesian_english_and_sloppy_spellings(self):
        cases = {
            'Administrator:\n21 September 2024': date(2024, 9, 21),
            'Administrator:\n21 Mart 2024': date(2024, 3, 21),
            'A:\n3 May 2024': date(2024, 5, 3),
            'A:\n30sept 23': date(2023, 9, 30),
            'A:\n12 Agstus 2023': date(2023, 8, 12),
            'A:\n5 Septembe 2023': date(2023, 9, 5),
            'A:\n2 oct 24': date(2024, 10, 2),
            'A:\n4 Februri 2023': date(2023, 2, 4),
            'Pelunasan : 15 April 2023': date(2023, 4, 15),
            '22 juli 2023 lunas': date(2023, 7, 22),
            'Bayar 5 Angsuran 25 Maret 2023': date(2023, 3, 25),
            '2 September 2023 8-12': date(2023, 9, 2),
        }
        for text, expected in cases.items():
            result = parse_comment(text)
            self.assertEqual((result.kind, result.when), ('date', expected), text)

    def test_keterangan_ikut_tersimpan_tetapi_nama_pengisi_tidak(self):
        self.assertEqual(parse_comment('Administrator:\n21 Mei 2024').extra, '')
        self.assertIn('Pelunasan', parse_comment('Pelunasan : 15 April 2023').extra)

    def test_undeterminable_is_not_guessed(self):
        for text in ('2023', 'sudah diambil', 'A:\n31 Februari 2024', 'A:\n1 Jan 2024 dan 2 Feb 2024', '27 April @024'):
            self.assertEqual(parse_comment(text).kind, 'unclear', text)

    def test_empty_or_author_only_means_undated(self):
        for text in ('', None, 'Administrator:'):
            self.assertEqual(parse_comment(text).kind, 'none')

    def test_text_loan_dates(self):
        self.assertEqual(parse_date_text('6-Mei-23'), date(2023, 5, 6))
        self.assertEqual(parse_date_text('19-agus-23'), date(2023, 8, 19))
        self.assertIsNone(parse_date_text('besok'))

    def test_name_references(self):
        self.assertEqual(split_name('Budi Contoh (333)(416)'), ('Budi Contoh', ['333', '416'], ''))
        self.assertEqual(split_name('Budi ( 333 )')[1], ['333'])
        name, refs, note = split_name('Sari ( Tutup tahun')
        self.assertEqual((name, refs, note), ('Sari', [], 'Tutup tahun'))


class ReaderTests(_Base):
    def test_wrong_sheet_or_header(self):
        wb = openpyxl.Workbook()
        wb.save(self.path)
        with self.assertRaisesMessage(SheetError, 'Sheet "Sekarang (2)" tidak ada'):
            read_sheet(self.path)
        wb = openpyxl.Workbook()
        wb.active.title = 'Sekarang (2)'
        wb.active.append(['x', 'y'])
        wb.save(self.path)
        with self.assertRaisesMessage(SheetError, 'bukan header'):
            read_sheet(self.path)

    def test_not_an_excel_file(self):
        self.path.write_text('bukan excel')
        with self.assertRaisesMessage(SheetError, 'tidak bisa dibuka'):
            read_sheet(self.path)


CLOSE_OLD = {'tumpang:601': 'tutup-lama'}  # tidak punya saran, jadi selalu harus diputuskan


def sample_rows():
    return [
        # Satu orang, dua kontrak (rujukan kurung), riwayat tanpa tanggal + bertanggal.
        {'no': 101, 'date': datetime(2022, 1, 10), 'name': 'Andi Contoh', 'addr': 'Dusun Mawar', 'tenor': 6,
         'loan': Decimal(1000000), 'pay': [(1, 187000, None), (2, 187000, None), (3, 187000, comment('15 Mei 2022')),
                                           (4, 187000, comment('3 June 2022')), (5, 187000, comment('30sept 22')),
                                           (6, 187000, comment('Pelunasan : 2 Oktober 2022'))],
         'note': 'sudah diambil'},
        {'no': 150, 'date': datetime(2023, 3, 1), 'name': 'Andi Contoh (101)', 'addr': 'Dusun Mawar', 'tenor': 10,
         'loan': Decimal(2000000), 'jaminan': 'BPKB', 'merk': 'Honda', 'tahun': 2015,
         'pay': [(1, 240000, comment('1 April 2023')), (2, 240000, comment('2 Mei 2023'))]},
        # Dibayar melebihi tagihan, dan lunas di Excel dengan total yang tidak habis dibagi tenor.
        {'no': 201, 'date': datetime(2022, 5, 1), 'name': 'Budi Fiktif', 'tenor': 5, 'loan': Decimal(1000000),
         'pay': [(1, 1104000, None)]},
        {'no': 202, 'date': datetime(2022, 5, 1), 'name': 'Citra Rekaan', 'tenor': 12, 'loan': Decimal(1000000),
         'total': 1240000, 'pay': [(1, 1240000, None)]},
        # Pinjaman berjalan tanpa pembayaran sama sekali + denda + total berbeda dari rumus.
        {'no': 203, 'date': datetime(2025, 1, 1), 'name': 'Dewi Karangan', 'tenor': 3, 'loan': Decimal(900000),
         'total': 1000000, 'fine': 200000},
        # Teks tanggal pinjam, nomor berhuruf.
        {'no': '1237 A', 'date': '6-Mei-23', 'name': 'Eko Imajiner', 'tenor': 12, 'loan': Decimal(1000000),
         'pay': [(1, 100000, None)]},
        # Nama desa dengan banyak alamat: tidak digabung otomatis.
        {'no': 301, 'date': datetime(2021, 1, 1), 'name': 'Desa Contoh', 'addr': 'Gang 1', 'tenor': 1,
         'loan': Decimal(500000), 'pay': [(1, 510000, None)]},
        {'no': 302, 'date': datetime(2021, 2, 1), 'name': 'Desa Contoh', 'addr': 'Perumahan Z', 'tenor': 1,
         'loan': Decimal(500000), 'pay': [(1, 510000, None)]},
        # Nama mirip tanpa rujukan: tinjauan, bukan digabung.
        {'no': 401, 'date': datetime(2021, 1, 1), 'name': 'Sholikin Fiktif', 'tenor': 1, 'loan': Decimal(500000),
         'pay': [(1, 510000, None)]},
        {'no': 402, 'date': datetime(2021, 6, 1), 'name': 'Solikin Fiktif', 'tenor': 1, 'loan': Decimal(500000),
         'pay': [(1, 510000, None)]},
        # Nomor ganda, tenor kosong, pinjaman janggal.
        {'no': 1051, 'date': datetime(2021, 1, 5), 'name': 'Fani Ganda', 'tenor': 1, 'loan': Decimal(500000),
         'pay': [(1, 510000, None)]},
        {'no': 1051, 'date': datetime(2021, 1, 5), 'name': 'Fani Ganda', 'tenor': 1, 'loan': Decimal(500000),
         'pay': [(1, 510000, None)]},
        {'no': 0, 'date': datetime(2022, 12, 31), 'name': 'Gita ( Tutup tahun', 'loan': Decimal(27000000)},
        {'no': 1052, 'date': datetime(2021, 2, 5), 'name': 'Tono Fiktif', 'loan': Decimal(700000)},  # tenor kosong
        # Komentar tanggal tak jelas dan tanggal sebelum pinjaman.
        {'no': 501, 'date': datetime(2023, 1, 1), 'name': 'Hadi Samaran', 'tenor': 6, 'loan': Decimal(600000),
         'pay': [(1, 100000, comment('2023')), (2, 100000, comment('1 Januari 2020')),
                 (3, 112000, comment('5 Maret 2023'))]},
        # Kontrak lama masih bersisa padahal ada kontrak baru.
        {'no': 601, 'date': datetime(2022, 1, 1), 'name': 'Indah Palsu', 'tenor': 6, 'loan': Decimal(600000),
         'pay': [(1, 100000, comment('1 Februari 2022'))]},
        {'no': 602, 'date': datetime(2022, 9, 1), 'name': 'Indah Palsu (601)', 'tenor': 6, 'loan': Decimal(600000),
         'pay': [(1, 672000, comment('1 Oktober 2022'))]},
    ]


class ImportTests(_Base):
    def run_import(self, commit=True, accept=True, decisions=None, rows=None):
        path = self.make(rows or sample_rows())
        return importer.run(path, commit, {**CLOSE_OLD, **(decisions or {})}, accept)

    def items(self, plan, code):
        return [item for item in plan.items if item.code == code]

    def test_dry_run_saves_nothing_but_reports_real_results(self):
        plan, counts = self.run_import(commit=False)
        self.assertEqual((Member.objects.count(), Loan.objects.count(), LoanPayment.objects.count()), (0, 0, 0))
        self.assertGreater(counts['loans'], 10)
        self.assertTrue(all(loan.final_status for member in plan.members for loan in member.loans))

    def test_commit_refused_while_review_items_are_open(self):
        with self.assertRaises(importer.ImportBlocked) as ctx:
            self.run_import(commit=True, accept=False)
        self.assertGreater(len(ctx.exception.items), 3)
        self.assertEqual(Loan.objects.count(), 0)
        self.assertEqual(Member.objects.count(), 0)

    def test_commit_with_accepted_suggestions(self):
        self.run_import()
        # Orang yang sama lewat rujukan kurung: satu anggota, dua pinjaman berurutan.
        andi = Loan.objects.get(legacy_contract_no='101').member
        second = Loan.objects.get(legacy_contract_no='150')
        self.assertEqual(second.member, andi)
        self.assertEqual((Loan.objects.get(legacy_contract_no='101').sequence, second.sequence), (1, 2))
        self.assertEqual(second.loan_number, andi.id_month)
        self.assertEqual(andi.address, 'Dusun Mawar')
        self.assertEqual(andi.phone_number, '')
        self.assertTrue(andi.id_member.startswith('IMP-'))
        self.assertEqual(Loan.objects.get(legacy_contract_no='101').notes, 'sudah diambil')

    def test_loan_values_come_from_excel_not_rate_table(self):
        self.run_import()
        loan = Loan.objects.get(legacy_contract_no='150')  # tenor 10, bukan tenor di tabel tarif
        self.assertIsNone(loan.loan_rate_table)
        self.assertEqual((loan.loan_amount, loan.installment_duration, loan.admin_fee), (Decimal(2000000), 10, 0))
        self.assertEqual(loan.installment_amount, Decimal(240000))  # 2.400.000 / 10
        self.assertEqual(loan.disbursed_amount, Decimal(2000000))
        tight = Loan.objects.get(legacy_contract_no='203')  # total Excel 1.000.000, bukan 954.000 menurut rumus
        self.assertEqual(tight.installment_amount, Decimal(334000))  # 333.333,33 ke atas ke Rp1.000

    def test_collateral_only_when_filled(self):
        self.run_import()
        loan = Loan.objects.get(legacy_contract_no='150')
        self.assertEqual(loan.jaminan.jenis_penjamin, Jaminan.JenisPenjamin.BPKB)
        self.assertIn('Honda', loan.jaminan.keterangan)
        self.assertIsNone(Loan.objects.get(legacy_contract_no='101').jaminan)
        self.assertEqual(Jaminan.objects.count(), 1)

    def test_dated_payments_one_by_one_and_undated_summed_on_loan_date(self):
        self.run_import()
        loan = Loan.objects.get(legacy_contract_no='101')
        payments = list(loan.payments.order_by('payment_date', 'id'))
        self.assertEqual(payments[0].payment_date, date(2022, 1, 10))
        self.assertEqual((payments[0].amount, payments[0].notes), (Decimal(374000), 'Saldo awal hasil impor (riwayat tanpa tanggal)'))
        self.assertEqual([p.payment_date for p in payments[1:]],
                         [date(2022, 5, 15), date(2022, 6, 3), date(2022, 9, 30), date(2022, 10, 2)])
        self.assertIn('Pelunasan', payments[-1].notes)
        self.assertEqual(loan.status, Loan.LoanStatus.LUNAS)

    def test_overpayment_is_capped_and_reported(self):
        plan, _ = self.run_import()
        loan = Loan.objects.get(legacy_contract_no='201')
        self.assertEqual(loan.total_paid, loan.total_due)
        self.assertEqual(loan.status, Loan.LoanStatus.LUNAS)
        planned = next(loan for member in plan.members for loan in member.loans if loan.key == '201')
        self.assertEqual(planned.excess, Decimal(4000))

    def test_loan_paid_in_excel_is_closed_without_rounding_adjustment(self):
        plan, _ = self.run_import()
        loan = Loan.objects.get(legacy_contract_no='202')  # 1.240.000 / 12 = 103.333,33
        self.assertEqual((loan.total_due, loan.installment_amount), (1240000, 104000))
        self.assertEqual((loan.status, loan.remaining), (Loan.LoanStatus.LUNAS, 0))
        self.assertEqual(loan.payments.get().amount, 1240000)

    def test_written_loans_match_excel_to_the_rupiah(self):
        plan, _ = self.run_import()
        for planned in plan.creatable_loans():
            loan = Loan.objects.get(legacy_contract_no=planned.key)
            self.assertEqual(loan.total_due, planned.row.total or planned.total_rule, planned.key)
            if not planned.closed_amount:
                self.assertEqual(loan.remaining, max(planned.row.calculated or 0, 0), planned.key)

    def test_opening_balance_is_marked_undated(self):
        self.run_import()
        payments = LoanPayment.objects.filter(loan__legacy_contract_no='101').order_by('pk')
        self.assertEqual([p.undated for p in payments], [True, False, False, False, False])

    def test_loan_without_payments_is_late_by_normal_rules_and_reported(self):
        self.run_import()
        loan = Loan.objects.get(legacy_contract_no='203')
        self.assertEqual(loan.payments.count(), 0)
        self.assertEqual(loan.status, Loan.LoanStatus.TELAT)
        plan = importer.make_plan(self.path, {}, True)
        text = report.summary(plan, None, False)
        self.assertIn('Telat:', text)
        self.assertIn('bukan tanggal bayar', text)

    def test_text_date_and_lettered_contract_number(self):
        plan, _ = self.run_import()
        loan = Loan.objects.get(legacy_contract_no='1237A')
        self.assertEqual(loan.loan_date, date(2023, 5, 6))
        self.assertTrue(self.items(plan, 'tanggal-teks'))

    def test_place_name_with_different_addresses_is_not_merged(self):
        plan, _ = self.run_import()
        a, b = Loan.objects.get(legacy_contract_no='301'), Loan.objects.get(legacy_contract_no='302')
        self.assertNotEqual(a.member, b.member)
        self.assertTrue(self.items(plan, 'alamat-beda')[0].needs_decision)

    def test_similar_names_go_to_review_and_are_not_merged(self):
        plan, _ = self.run_import()
        self.assertNotEqual(Loan.objects.get(legacy_contract_no='401').member,
                            Loan.objects.get(legacy_contract_no='402').member)
        self.assertTrue(self.items(plan, 'nama-mirip'))

    def test_decision_can_merge_similar_names(self):
        plan, _ = self.run_import(commit=False)
        key = self.items(plan, 'nama-mirip')[0].key
        self.run_import(decisions={key: 'gabung'})
        self.assertEqual(Loan.objects.get(legacy_contract_no='401').member, Loan.objects.get(legacy_contract_no='402').member)

    def test_invalid_decision_blocks_commit(self):
        plan, _ = self.run_import(commit=False)
        key = self.items(plan, 'nama-mirip')[0].key
        with self.assertRaises(importer.ImportBlocked):
            self.run_import(decisions={key: 'mungkin'}, accept=True)
        self.assertEqual(Loan.objects.count(), 0)

    def test_duplicate_number_empty_tenor_and_odd_amount_are_not_imported_silently(self):
        plan, _ = self.run_import()
        self.assertEqual(Loan.objects.filter(legacy_contract_no__startswith='1051').count(), 1)
        self.assertFalse(Loan.objects.filter(loan_amount=27000000).exists())
        self.assertTrue(self.items(plan, 'nomor-ganda'))
        self.assertTrue(self.items(plan, 'tenor-kosong'))

    def test_duplicate_number_can_be_kept_as_two_contracts(self):
        plan, _ = self.run_import(commit=False)
        key = self.items(plan, 'nomor-ganda')[0].key
        self.run_import(decisions={key: 'beda-kontrak'})
        self.assertEqual(set(Loan.objects.filter(legacy_contract_no__startswith='1051').values_list('legacy_contract_no', flat=True)),
                         {'1051', '1051-2'})

    def test_unclear_payment_dates_become_opening_balance_not_guesses(self):
        plan, _ = self.run_import()
        loan = Loan.objects.get(legacy_contract_no='501')
        by_date = {p.payment_date: p.amount for p in loan.payments.all()}
        self.assertEqual(by_date[date(2023, 1, 1)], Decimal(200000))  # "2023" dan 2020 → saldo awal
        self.assertEqual(by_date[date(2023, 3, 5)], Decimal(112000))
        self.assertEqual(len(self.items(plan, 'tanggal-bayar')), 2)

    def test_decision_can_set_an_unclear_payment_date(self):
        plan, _ = self.run_import(commit=False)
        item = next(i for i in self.items(plan, 'tanggal-bayar') if 'p1 ' in i.issue)
        self.run_import(decisions={item.key: '2023-02-02'})
        self.assertIn(date(2023, 2, 2), set(Loan.objects.get(legacy_contract_no='501').payments.values_list('payment_date', flat=True)))

    def test_overlapping_old_contract_is_closed_with_a_flagged_payment(self):
        plan, _ = self.run_import()
        old, new = Loan.objects.get(legacy_contract_no='601'), Loan.objects.get(legacy_contract_no='602')
        self.assertEqual(old.member, new.member)
        self.assertEqual(old.status, Loan.LoanStatus.LUNAS)
        closing = old.payments.order_by('-payment_date').first()
        self.assertEqual(closing.payment_date, new.loan_date)
        self.assertIn('Ditutup saat impor', closing.notes)
        self.assertTrue(self.items(plan, 'tumpang-tindih')[0].needs_decision)

    def test_overlap_can_skip_the_old_contract(self):
        plan, _ = self.run_import(commit=False)
        self.run_import(decisions={self.items(plan, 'tumpang-tindih')[0].key: 'lewati-lama'})
        self.assertFalse(Loan.objects.filter(legacy_contract_no='601').exists())
        self.assertTrue(Loan.objects.filter(legacy_contract_no='602').exists())

    def test_fine_is_reported_not_imported(self):
        plan, _ = self.run_import()
        self.assertEqual(Loan.objects.get(legacy_contract_no='203').penalties.count(), 0)
        self.assertTrue(self.items(plan, 'denda'))
        self.assertFalse(self.items(plan, 'denda')[0].needs_decision)

    def test_no_savings_are_created(self):
        self.run_import()
        self.assertEqual((Savings.objects.count(), SavingsTransaction.objects.count(), MemberSavingsAccount.objects.count()), (0, 0, 0))

    def test_monthly_import_after_weekly_needs_confirmation(self):
        member = Member.objects.create(id_member='IMP-0001', name='Orang Lain', address='x')
        Loan.objects.create(
            member=member, loan_type='weekly', loan_number=member.id_week, legacy_contract_no='M001-20250101',
            loan_date=date(2025, 1, 1), loan_amount=1000, installment_amount=100, installment_duration=10,
            total_due=1000)
        with self.assertRaises(importer.ImportBlocked) as ctx:
            self.run_import()
        self.assertEqual([item.code for item in ctx.exception.items], ['urutan-impor'])
        self.run_import(decisions={'urutan': 'lanjut'})
        plan, _ = self.run_import()  # tidak ada anggota baru lagi, jadi tidak ditanya
        self.assertEqual(plan.unresolved, [])

    def test_second_run_is_idempotent(self):
        self.run_import()
        counts = (Member.objects.count(), Loan.objects.count(), LoanPayment.objects.count(), Jaminan.objects.count())
        plan, written = self.run_import()
        self.assertEqual((Member.objects.count(), Loan.objects.count(), LoanPayment.objects.count(), Jaminan.objects.count()), counts)
        self.assertEqual(written['loans'], 0)
        self.assertTrue(all(loan.existing for loan in plan.loans if not loan.skip_reason))

    def test_new_contract_of_known_person_joins_existing_member(self):
        self.run_import()
        rows = sample_rows() + [
            {'no': 160, 'date': datetime(2024, 1, 1), 'name': 'Andi Contoh (101)(150)', 'addr': 'Dusun Mawar',
             'tenor': 6, 'loan': Decimal(500000)},
        ]
        # Kontrak 150 masih bersisa → harus ditutup dulu; lewati agar uji ini fokus pada anggota lama.
        path = self.make(rows)
        plan = importer.make_plan(path, {}, True)
        member = next(m for m in plan.members if m.member_id)
        self.assertEqual([loan.key for loan in member.loans], ['160'])

    def test_failure_midway_rolls_everything_back(self):
        real = importer._write_loan
        calls = []

        def broken(member, loan_plan, created):
            calls.append(loan_plan.key)
            if len(calls) == 5:
                raise ValidationError('gagal buatan')
            return real(member, loan_plan, created)

        with mock.patch.object(importer, '_write_loan', broken), self.assertRaises(importer.ImportFailed):
            self.run_import()
        self.assertEqual((Member.objects.count(), Loan.objects.count(), LoanPayment.objects.count()), (0, 0, 0))

    def test_backup_runs_before_commit_only(self):
        backup = mock.Mock()
        importer.run(self.make(sample_rows()), False, None, True, backup)
        backup.assert_not_called()
        importer.run(self.path, True, CLOSE_OLD, True, backup)
        backup.assert_called_once()

    def test_blocked_commit_does_not_make_a_backup(self):
        backup = mock.Mock()
        with self.assertRaises(importer.ImportBlocked):
            importer.run(self.make(sample_rows()), True, None, False, backup)
        backup.assert_not_called()

    def test_search_by_old_contract_number(self):
        self.run_import()
        member = Loan.objects.get(legacy_contract_no='1237A').member
        self.assertIn(member, search_members('1237 a'))
        self.assertIn(Loan.objects.get(legacy_contract_no='150').member, search_members('150'))

    def test_normal_loans_still_need_a_rate_table_and_collateral(self):
        member = Member.objects.create(id_member='M-1', name='Biasa', address='x', phone_number='1')
        with self.assertRaises(ValidationError) as ctx:
            Loan(member=member, loan_type=Loan.LoanType.MONTHLY, loan_date=date(2025, 1, 1)).save()
        self.assertIn('loan_rate_table', ctx.exception.message_dict)

    def test_legacy_contract_number_is_unique(self):
        self.run_import()
        loan = Loan.objects.get(legacy_contract_no='101')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Loan.objects.filter(pk=Loan.objects.get(legacy_contract_no='150').pk).update(legacy_contract_no=loan.legacy_contract_no)


def loan_row(no, name, day, addr='Dusun A', **extra):
    """Pinjaman 1.000.000 tenor 6: total 1.120.000."""
    return {'no': no, 'date': day, 'name': name, 'addr': addr, 'tenor': 6, 'loan': Decimal(1000000), **extra}


class SwappedColumnTests(_Base):
    def rows(self, swapped=True):
        return [
            loan_row(1305, 'Andi Contoh', datetime(2024, 1, 1), 'Dusun Mawar'),
            loan_row(1306, 'Budi Fiktif', datetime(2024, 1, 6), 'Dusun Mawar', swapped=swapped),
            loan_row(1307, 'Citra Rekaan (1305)', datetime(2024, 1, 7), 'Dusun Melati', swapped=swapped),
        ]

    def test_name_and_address_are_swapped_from_contract_1306(self):
        sheet = read_sheet(self.make(self.rows()))
        self.assertEqual([(r.name, r.address) for r in sheet.rows], [
            ('Andi Contoh', 'Dusun Mawar'), ('Budi Fiktif', 'Dusun Mawar'), ('Citra Rekaan', 'Dusun Melati')])
        self.assertEqual(sheet.rows[2].refs, ['1305'])
        self.assertEqual(sheet.swapped_from_row, 3)
        self.assertEqual(importer.make_plan(self.path, {}, True).blockers, [])

    def test_commit_is_refused_when_a_name_is_a_village(self):
        # Kolom di Excel ternyata tidak tertukar: hasil penukaran menjadikan desa sebagai nama.
        path, backup = self.make(self.rows(swapped=False)), mock.Mock()
        with self.assertRaises(importer.ImportRejected) as ctx:
            importer.run(path, True, None, True, backup)
        self.assertEqual(len(ctx.exception.blockers), 1)
        self.assertIn('Dusun Mawar', ctx.exception.blockers[0])
        backup.assert_not_called()
        self.assertEqual(Member.objects.count(), 0)

    def test_village_check_ignores_case_and_spaces(self):
        rows = [loan_row(1, 'Andi Contoh', datetime(2024, 1, 1), 'Dusun Mawar'),
                loan_row(2, 'dusunmawar', datetime(2024, 1, 2), 'Dusun Melati')]
        self.assertEqual(len(importer.make_plan(self.make(rows), {}, True).blockers), 1)

    def test_command_reports_the_refusal(self):
        self.make(self.rows(swapped=False))
        folder = Path(self.tmp.name) / 'tertukar'
        with self.assertRaisesMessage(CommandError, 'nama desa'):
            call_command('import_piutang', str(self.path), '--commit', '--terima-saran', '--sudah-backup',
                         '--keluaran', str(folder), stdout=StringIO())
        self.assertIn('COMMIT DITOLAK: berkas tidak terbaca', (folder / 'laporan.txt').read_text(encoding='utf-8'))


class ManualRemainingTests(_Base):
    def plan(self, decisions=None, accept=False, **row):
        rows = [loan_row(701, 'Joko Samaran', datetime(2024, 1, 1), **row)]
        return importer.make_plan(self.make(rows), decisions or {}, accept)

    def item(self, plan):
        return next((i for i in plan.items if i.code == 'sisa-manual'), None)

    def test_typed_remaining_needs_a_human_decision(self):
        plan = self.plan(accept=True, pay=[(1, 1000000, comment('1 Februari 2024'))], sisa=0)
        item = self.item(plan)
        self.assertEqual((item.suggestion, item.unresolved), ('', True))  # --terima-saran tidak menebak
        self.assertEqual(plan.loans[0].remaining, plan.loans[0].total_due - 1000000)

    def test_decision_can_follow_excel_or_the_calculation(self):
        row = {'pay': [(1, 1000000, comment('1 Februari 2024'))], 'sisa': 50000}
        loan = self.plan({'sisa:701': 'excel'}, **row).loans[0]
        self.assertEqual(loan.remaining, Decimal(50000))
        self.assertIn('bukan uang masuk', loan.payments[-1].note)
        self.assertEqual(loan.payments[-1].date, date(2024, 2, 1))
        plan = self.plan({'sisa:701': 'hitung'}, **row)
        self.assertEqual((plan.loans[0].adjusted, plan.unresolved), (0, []))

    def test_formula_that_misses_a_payment_suggests_the_calculation(self):
        self.make([loan_row(701, 'Joko Samaran', datetime(2024, 1, 1), pay=[(1, 100000, None), (2, 300000, None)])])
        workbook = openpyxl.load_workbook(self.path)
        workbook['Sekarang (2)']['U2'] = '=H2-I2-K2'
        row = read_sheet(self.path).rows[0]
        row.remaining = Decimal(1020000)  # openpyxl tidak menyimpan hasil rumus; Excel yang melakukannya
        self.assertTrue(row.remaining_differs)
        workbook.save(self.path)
        reader._read_formulas(self.path, 'Sekarang (2)', [row])
        plan = build_plan(reader.Sheet([row], [], 0), {}, {}, date(2024, 6, 1), True)
        item = self.item(plan)
        self.assertEqual((item.suggestion, item.allowed, item.unresolved), ('hitung', 'hitung', False))
        self.assertIn('melewatkan p2.', item.issue)

    def test_matching_empty_or_overpaid_remaining_is_not_reviewed(self):
        self.assertIsNone(self.item(self.plan(pay=[(1, 120000, None)], sisa=1000000)))
        self.assertIsNone(self.item(self.plan(pay=[(1, 120000, None)])))
        self.assertIsNone(self.item(self.plan(pay=[(1, 1124000, None)], sisa=0)))

    def test_excel_totals_ignore_decisions(self):
        row = {'pay': [(1, 1000000, None)], 'sisa': 0}
        for decision in ('hitung', 'excel'):
            text = '\n'.join(report.excel_check(self.plan({'sisa:701': decision}, **row)))
            self.assertIn('terbaca: 1', text)
            self.assertIn('Rp 120.000 dari 1 pinjaman', text)
            self.assertIn('Sisa Tanggungan: Rp 0', text)


class TanggunganImportTests(_Base):
    def rows(self, **extra):
        return [
            loan_row(700, 'Lina Rekaan', datetime(2024, 1, 1), sisa=1120000),
            {'no': 0, 'date': datetime(2022, 12, 31), 'name': 'Gita ( Tutup tahun 9 )', 'loan': Decimal(27000000),
             'total': 27000000, 'pay': [(1, 22000000, comment('17 april 2023'))], 'sisa': 5000000, **extra},
        ]

    def test_row_zero_becomes_a_tanggungan_once(self):
        for _ in range(2):
            plan, _counts = importer.run(self.make(self.rows()), True)
        self.assertEqual(plan.items, [])
        item = Tanggungan.objects.get()
        self.assertEqual((item.name, item.member, item.notes), ('Gita', None, 'Tanggungan tutup tahun 9'))
        self.assertEqual((item.initial_amount, item.total_paid, item.remaining), (27000000, 22000000, 5000000))
        self.assertEqual((item.date, item.payments.get().payment_date), (date(2022, 12, 31), date(2023, 4, 17)))
        self.assertEqual(Loan.objects.get().legacy_contract_no, '700')
        self.assertFalse(Member.objects.filter(name='Gita').exists())

    def test_dry_run_reports_both_totals_and_saves_nothing(self):
        plan, _ = importer.run(self.make(self.rows()), False)
        text = report.summary(plan, None, False)
        for expected in ('Rp 1.120.000 dari 1 pinjaman', 'Sisa Tanggungan: Rp 5.000.000', 'keduanya: Rp 6.120.000'):
            self.assertIn(expected, text)
        self.assertFalse(Tanggungan.objects.exists())

    def test_incomplete_or_repeated_row_refuses_the_commit(self):
        for rows in (self.rows(date=None), self.rows() + self.rows()[1:]):
            with self.assertRaises(importer.ImportRejected):
                importer.run(self.make(rows), True, None, True)


class OverlapDecisionTests(_Base):
    """Kontrak 811 (total 1.000.000, sisa 700.000) belum lunas ketika 812 dimulai."""

    def rows(self):
        return [
            loan_row(811, 'Mira Karangan', datetime(2022, 1, 1), 'Dusun Mawar', total=1000000, note='titipan',
                     pay=[(1, 300000, comment('1 Februari 2022'))]),
            loan_row(812, 'Mira Karangan', datetime(2023, 1, 1), 'Dusun Mawar'),
        ]

    def run_with(self, choice, commit=True, accept=False):
        return importer.run(self.make(self.rows()), commit, {'tumpang:811': choice} if choice else {}, accept)[0]

    def loan(self, number):
        return Loan.objects.get(legacy_contract_no=number)

    def test_there_is_no_suggestion_so_it_must_be_decided(self):
        plan = self.run_with('', commit=False, accept=True)
        item = plan.unresolved[0]
        self.assertEqual((item.key, item.suggestion), ('tumpang:811', ''))
        self.assertEqual(item.choices, 'tetap-ditagih / beda-orang / tutup-lama / lewati-lama')
        self.assertIn('Belum diputuskan, tidak ikut dihitung di bawah: 1 pinjaman, Rp 700.000', report.overlap_totals(plan))
        with self.assertRaises(importer.ImportBlocked):
            self.run_with('', accept=True)

    def test_still_billed_moves_the_remainder_to_tanggungan(self):
        plan = self.run_with('tetap-ditagih')
        old, new = self.loan('811'), self.loan('812')
        item = Tanggungan.objects.get()
        self.assertEqual((item.member, item.name), (new.member, 'Mira Karangan'))
        self.assertEqual(item.remaining, 700000)
        self.assertIn('nomor kontrak 811', item.notes)
        self.assertEqual((old.member, old.status, new.status), (new.member, 'lunas', 'telat'))
        closing = old.payments.order_by('-payment_date').first()
        self.assertIn('dipindah ke Tanggungan (bukan uang masuk)', closing.notes)
        self.assertEqual(old.notes, 'titipan; Sisa dipindah ke Tanggungan')
        text = report.summary(plan, None, True)
        self.assertIn('Dipindah ke Tanggungan (tetap-ditagih): 1 pinjaman, Rp 700.000', text)
        self.assertIn('Ditutup, dianggap lunas (tutup-lama): 0 pinjaman, Rp 0', text)
        self.assertIn('Total sisa Tanggungan: Rp 700.000', text)
        self.run_with('tetap-ditagih')  # impor ulang tidak menggandakan
        self.assertEqual((Tanggungan.objects.count(), Loan.objects.count()), (1, 2))

    def test_different_person_gets_a_separate_member_and_stays_open(self):
        plan = self.run_with('beda-orang')
        old, new = self.loan('811'), self.loan('812')
        self.assertNotEqual(old.member, new.member)
        self.assertEqual((old.member.name, old.status, old.payments.count()), ('Mira Karangan', 'telat', 1))
        self.assertEqual(new.status, 'telat')
        self.assertFalse(Tanggungan.objects.exists())
        self.assertIn('Tetap berjalan sebagai anggota terpisah (beda-orang): 1 pinjaman, Rp 700.000',
                      report.overlap_totals(plan))
        # Kontrak berikutnya milik pemilik kontrak terbaru, bukan anggota yang dipisah.
        rows = self.rows() + [loan_row(813, 'Mira Karangan', datetime(2024, 1, 1), 'Dusun Mawar')]
        plan = importer.make_plan(self.make(rows), {})
        self.assertEqual([(m.member_id, [x.key for x in m.loans]) for m in plan.members], [(new.member_id, ['813'])])

    def test_closing_is_reported_separately(self):
        plan = self.run_with('tutup-lama')
        self.assertEqual(self.loan('811').status, 'lunas')
        self.assertFalse(Tanggungan.objects.exists())
        self.assertIn('Ditutup, dianggap lunas (tutup-lama): 1 pinjaman, Rp 700.000', report.overlap_totals(plan))

    def test_each_old_contract_is_decided_on_its_own(self):
        rows = [loan_row(810, 'Mira Karangan', datetime(2021, 1, 1), 'Dusun Mawar')] + self.rows()
        importer.run(self.make(rows), True, {'tumpang:810': 'tutup-lama', 'tumpang:811': 'tetap-ditagih'})
        self.assertEqual(Tanggungan.objects.get().import_key, 'kontrak-811')

    def test_typed_remaining_is_what_gets_billed(self):
        rows = self.rows()
        rows[0]['sisa'] = 250000
        importer.run(self.make(rows), True, {'sisa:811': 'excel', 'tumpang:811': 'tetap-ditagih'})
        self.assertEqual(Tanggungan.objects.get().initial_amount, 250000)


class PartialMergeTests(_Base):
    def rows(self, last_name='Nani Fiktif'):
        def paid(no, year, addr, name='Nani Fiktif'):
            return loan_row(no, name, datetime(year, 1, 1), addr, pay=[(1, 1120000, None)])
        return [paid(821, 2019, 'Dusun Mawar'), paid(822, 2020, 'Dusun Mawar'), paid(823, 2021, 'Dusun Mawar'),
                paid(824, 2022, 'Perumahan Z', last_name), paid(825, 2023, 'Gang Kenanga', last_name)]

    def groups(self, key, value, **kwargs):
        plan = importer.make_plan(self.make(self.rows(**kwargs)), {key: value})
        return plan, [[loan.key for loan in member.loans] for member in plan.members]

    def test_only_the_named_contracts_are_merged(self):
        # 823 dikeluarkan dari kelompok otomatis 821+822; keempatnya tidak ikut tergabung.
        plan, groups = self.groups('alamat:nani fiktif', 'gabung: 823 + 824')
        self.assertEqual(groups, [['821', '822'], ['823', '824'], ['825']])
        self.assertEqual(plan.unresolved, [])
        self.assertIn('821+822+823 (Dusun Mawar) / 824 (Perumahan Z)', plan.items[0].issue)
        self.assertEqual(plan.items[0].choices, 'gabung / pisah / gabung:nomor+nomor')

    def test_several_groups_and_full_merge(self):
        self.assertEqual(self.groups('alamat:nani fiktif', 'gabung:821+825,823+824')[1],
                         [['821', '825'], ['822'], ['823', '824']])
        self.assertEqual(self.groups('alamat:nani fiktif', 'gabung')[1], [['821', '822', '823', '824', '825']])

    def test_similar_names_can_be_partly_merged(self):
        rows = self.rows('Nanni Fiktif')
        decisions = {'mirip:nani fiktif|nanni fiktif': 'gabung:823+824', 'alamat:nanni fiktif': 'pisah'}
        importer.run(self.make(rows), True, decisions)
        owner = {loan.legacy_contract_no: loan.member_id for loan in Loan.objects.all()}
        self.assertEqual(owner['823'], owner['824'])
        self.assertEqual(owner['821'], owner['822'])
        self.assertEqual(len(set(owner.values())), 3)

    def test_wrong_numbers_are_refused(self):
        for value, message in (('gabung:823+999', '999 tidak ada'), ('gabung:823+824,823+825', 'dua kali'),
                               ('gabung:823', 'tidak valid')):
            plan, _ = self.groups('alamat:nani fiktif', value)
            self.assertIn(message, plan.unresolved[0].error)


class RenewalTests(_Base):
    def rows(self, new_day, new_name='Kiki Palsu', paid='1 Maret 2024'):
        return [
            loan_row(801, 'Kiki Palsu', datetime(2023, 9, 1), 'Dusun Mawar', pay=[(1, 1120000, paid and comment(paid))]),
            loan_row(802, new_name, new_day, 'Perumahan Z'),
        ]

    def plan(self, *args, decisions=None, **kwargs):
        return importer.make_plan(self.make(self.rows(*args, **kwargs)), decisions or {})

    def codes(self, plan):
        return [(i.code, i.suggestion) for i in plan.items if i.needs_decision]

    def test_new_loan_within_60_days_suggests_a_merge(self):
        plan = self.plan(datetime(2024, 4, 30))  # tepat 60 hari
        self.assertEqual(self.codes(plan), [('pinjaman-lanjutan', 'gabung')])
        self.assertEqual(len(plan.members), 1)
        self.assertTrue(plan.unresolved)

    def test_similar_name_also_counts(self):
        plan = self.plan(datetime(2024, 3, 5), new_name='Kikki Palsu')
        self.assertEqual(self.codes(plan), [('pinjaman-lanjutan', 'gabung')])

    def test_later_or_undated_settlement_keeps_the_old_review(self):
        for plan in (self.plan(datetime(2024, 5, 1)), self.plan(datetime(2024, 3, 5), paid=None)):
            self.assertEqual(self.codes(plan), [('alamat-beda', 'pisah')])
            self.assertEqual(len(plan.members), 2)

    def test_refusing_the_merge_does_not_ask_again(self):
        for name in ('Kiki Palsu', 'Kikki Palsu'):
            plan = self.plan(datetime(2024, 3, 5), new_name=name, decisions={'lanjutan:801~802': 'pisah'})
            self.assertEqual((self.codes(plan), plan.unresolved, len(plan.members)), (
                [('pinjaman-lanjutan', 'gabung')], [], 2))


class CommandTests(_Base):
    def call(self, *args):
        out = StringIO()
        call_command('import_piutang', str(self.path), *args, stdout=out)
        return out.getvalue()

    def test_dry_run_writes_reports_and_no_data(self):
        self.make(sample_rows())
        folder = Path(self.tmp.name) / 'laporan'
        self.call('--dry-run', '--keluaran', str(folder))
        self.assertEqual(Loan.objects.count(), 0)
        text = (folder / 'laporan.txt').read_text(encoding='utf-8')
        for heading in ('Sisa tagihan per tahun pinjam', 'Penyesuaian', 'Tinjauan', 'COMMIT DITOLAK'):
            self.assertIn(heading, text)
        with open(folder / 'tinjauan.csv', newline='', encoding='utf-8-sig') as handle:
            rows = list(csv.DictReader(handle))
        self.assertIn('nomor-ganda', {row['kode'] for row in rows})
        self.assertTrue((folder / 'pinjaman.csv').exists())

    def test_commit_requires_decisions_then_accepts_filled_csv(self):
        self.make(sample_rows())
        folder = Path(self.tmp.name) / 'laporan2'
        with self.assertRaisesMessage(CommandError, 'Commit ditolak'):
            self.call('--commit', '--keluaran', str(folder), '--sudah-backup')
        self.assertEqual(Loan.objects.count(), 0)
        review = folder / 'tinjauan.csv'
        with open(review, newline='', encoding='utf-8-sig') as handle:
            rows = list(csv.DictReader(handle))
        for row in rows:
            row['keputusan'] = CLOSE_OLD.get(row['kunci'], row['saran']) if row['perlu_keputusan'] == 'ya' else ''
        with open(review, 'w', newline='', encoding='utf-8-sig') as handle:
            writer = csv.DictWriter(handle, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
        with mock.patch('core.management.commands._impor.create_backup') as backup:
            backup.return_value.path = Path('b.sqlite3')
            backup.return_value.warning = ''
            self.call('--commit', '--keputusan', str(review), '--keluaran', str(folder), '--sudah-backup')
        self.assertTrue(Loan.objects.filter(legacy_contract_no='101').exists())

    def test_missing_file(self):
        with self.assertRaisesMessage(CommandError, 'tidak ditemukan'):
            call_command('import_piutang', '/tidak/ada.xlsx', '--dry-run')
