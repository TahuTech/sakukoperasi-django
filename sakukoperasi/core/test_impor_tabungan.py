"""Tes impor tabungan. Semua data fiktif."""

import csv
import tempfile
from argparse import ArgumentTypeError
from datetime import date
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest import mock

import openpyxl
from django.core.management import call_command
from django.db import transaction
from django.test import TestCase

from core import tabungan_impor
from core.management.commands._impor import rupiah_argument
from core.models import Nasabah, Savings, SavingsInterestRule, SavingsProduct, SavingsTransaction
from core.piutang import importer
from core.piutang.reader import SheetError

IMPORT_DAY = date(2026, 12, 24)
LAST_YEAR = [('Kas Jaga', 900, 0, 0, 900), ('Andi Contoh', 1000, 0, 0, 1000), ('Gani Rekaan ', 0, 400, 0, 400)]
THIS_YEAR = [('Kas Jaga', 900, None, 100, 800), ('Andi Contoh', 1000, 500, 200, 1300), ('Budi Fiktif', None, 700, None, 700),
             ('Citra Rekaan', None, None, None, 0), (None, 0, None, None, 0)]
TOTAL = Decimal(2400)  # 1300 + 700 + Gani 400


def build(path, last_year=LAST_YEAR, this_year=THIS_YEAR):
    wb = openpyxl.Workbook()
    ws = wb.active
    for year, data in ((2025, last_year), (2026, this_year)):
        ws.append(['KOPERASI CONTOH'])
        ws.append([f'KARTU SIMPANAN TAHUN {year}'])
        ws.append(['No', 'Nama ', 'Alamat', f'Saldo {year}', f'     Mutasi {year}', None, 'Saldo 2026'])
        ws.append([None, None, None, None, 'Masuk ', 'Keluar'])
        for number, (name, *amounts) in enumerate(data, 1):
            ws.append([number, name, 'Dusun A', *amounts])
        ws.append([None, None, None, None, 999, 999, 999])  # baris total
    wb.save(path)


class SavingsImportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.path = Path(cls.tmp.name) / 'tabungan.xlsx'

    def run_import(self, commit=True, decisions=None, accept=False, expected=TOTAL, today=IMPORT_DAY, backup=None, **data):
        build(self.path, **data)
        with mock.patch('django.utils.timezone.localdate', return_value=today):
            return tabungan_impor.run(self.path, commit, decisions, accept, backup, expected, ['gani rekaan'])

    def blocked(self, **kwargs):
        with self.assertRaises(importer.ImportBlocked) as ctx:
            self.run_import(**kwargs)
        self.assertEqual(Savings.objects.count(), 0)
        return ctx.exception.items

    def test_opening_and_yearly_summary_match_excel(self):
        plan, counts = self.run_import()
        self.assertEqual((plan.total, counts['accounts']), (TOTAL, 3))
        andi = Savings.objects.get(nasabah__name='Andi Contoh')
        self.assertEqual((andi.account_number, andi.balance, andi.product.code), ('SJ-001', 1300, 'sukarela'))
        rows = list(andi.transactions.order_by('id').values_list('transaction_type', 'amount', 'transaction_date'))
        self.assertEqual(rows, [('deposit', 1000, date(2026, 1, 1)), ('deposit', 500, IMPORT_DAY), ('withdrawal', 200, IMPORT_DAY)])
        notes = list(andi.transactions.order_by('id').values_list('notes', flat=True))
        self.assertEqual(notes[1:], [
            'Total masuk 2026 (ringkasan tahunan, bukan transaksi per tanggal)',
            'Total keluar 2026 (ringkasan tahunan, bukan transaksi per tanggal)'])
        # Tanpa saldo awal: hanya setoran ringkasan.
        self.assertEqual(Savings.objects.get(nasabah__name='Budi Fiktif').transactions.count(), 1)

    def test_special_names(self):
        plan, _ = self.run_import()
        self.assertFalse(Nasabah.objects.filter(name__in=['Kas Jaga', 'Citra Rekaan']).exists())
        self.assertIn('kas-jaga', {item.code for item in plan.items})
        gani = Savings.objects.get(nasabah__name='Gani Rekaan')
        self.assertEqual(gani.balance, 400)
        self.assertIn('PERLU DICEK', gani.transactions.get().notes)

    def test_wrong_total_blocks_even_when_suggestions_are_accepted(self):
        items = self.blocked(expected=Decimal(9999), accept=True)
        self.assertEqual([item.code for item in items], ['total-beda'])

    def test_commit_needs_an_expected_total(self):
        with self.assertRaisesMessage(importer.ImportFailed, '--total-harapan'):
            self.run_import(expected=None)
        plan, counts = self.run_import(expected=None, commit=False)
        self.assertNotIn('Siap di-commit', tabungan_impor.summary(plan, counts, False))
        self.assertEqual(plan.items and [i.code for i in plan.items if i.needs_decision], [])
        self.assertEqual(Savings.objects.count(), 0)

    def test_expected_total_accepts_rupiah_but_not_ambiguous_numbers(self):
        for text in ('1500000', '1.500.000', 'Rp 1.500.000'):
            self.assertEqual(rupiah_argument(text), 1_500_000)
        for text in ('1.500.00', '1,500,000', '1500000.5', 'abc', ''):
            with self.assertRaises(ArgumentTypeError):
                rupiah_argument(text)

    def test_customer_whose_balance_does_not_add_up_goes_to_review(self):
        data = [*THIS_YEAR, ('Dewi Karangan', 100, 50, 0, 999)]
        items = self.blocked(this_year=data)
        self.assertEqual([(item.code, item.name) for item in items], [('selisih', 'Dewi Karangan')])
        self.run_import(this_year=data, accept=True)
        self.assertFalse(Nasabah.objects.filter(name='Dewi Karangan').exists())

    def test_opening_that_differs_from_last_year_is_accepted_when_the_row_adds_up(self):
        last = [('Andi Contoh', 1000, 5, 0, 1005), LAST_YEAR[2]]
        self.run_import(last_year=last)
        self.assertEqual(Savings.objects.get(nasabah__name='Andi Contoh').balance, 1300)

    def test_closed_accounts_are_reported_but_not_created(self):
        last = [*LAST_YEAR, ('Fani Hilang', 300, 0, 0, 300)]
        plan, _ = self.run_import(last_year=last, this_year=[*THIS_YEAR, ('Hadi Samaran', 100, None, 100, 0)])
        self.assertEqual(plan.total, TOTAL)
        self.assertFalse(Nasabah.objects.filter(name__in=['Fani Hilang', 'Hadi Samaran']).exists())
        closed = {a.row.name: a.row.closing for a in plan.accounts if a.skip_reason == tabungan_impor.CLOSED}
        self.assertEqual(closed, {'Fani Hilang': 0, 'Hadi Samaran': 0})

    def test_table_per_customer(self):
        plan, counts = self.run_import(commit=False)
        lines = [line.split() for line in tabungan_impor.summary(plan, counts, False).splitlines()]
        self.assertIn(['Andi', 'Contoh', '1.000', '500', '200', '1.300', '1.300', '0'], lines)
        self.assertIn(['TOTAL', '1.400', '1.200', '200', '2.400', '2.400', '0'], lines)

    def test_summary_is_dated_on_the_import_day(self):
        for day in (date(2026, 7, 1), date(2027, 1, 5)):
            with self.subTest(day=day), transaction.atomic():
                self.run_import(today=day)
                summaries = SavingsTransaction.objects.filter(notes__contains='ringkasan tahunan')
                self.assertEqual(set(summaries.values_list('transaction_date', flat=True)), {day})
                transaction.set_rollback(True)

    def test_repeating_the_import_adds_nothing(self):
        self.run_import()
        before = Savings.objects.count(), SavingsTransaction.objects.count()
        plan, counts = self.run_import()
        self.assertEqual((Savings.objects.count(), SavingsTransaction.objects.count()), before)
        self.assertEqual((counts['accounts'], plan.total), (0, TOTAL))

    def test_numbers_continue_and_same_name_is_not_merged_silently(self):
        product = SavingsProduct.objects.get(code='sukarela')
        old = Nasabah.objects.create(name='Orang Lain')
        Savings.objects.create(account_number='SJ-007', nasabah=old, product=product)
        known = Nasabah.objects.create(name='Andi Contoh')
        with self.assertRaises(importer.ImportBlocked) as ctx:
            self.run_import()
        item, = ctx.exception.items
        self.assertEqual((item.code, item.suggestion), ('nasabah-sama-nama', 'baru'))
        self.run_import(decisions={item.key: 'gabung'})
        self.assertEqual(known.rekening.get().account_number, 'SJ-008')

    def test_active_interest_rule_blocks(self):
        product = SavingsProduct.objects.get(code='sukarela')
        SavingsInterestRule.objects.create(product=product, effective_from=date(2026, 1, 1), annual_rate=3)
        self.assertEqual([item.code for item in self.blocked(accept=True)], ['aturan-bunga'])

    def test_block_not_found(self):
        openpyxl.Workbook().save(self.path)
        with self.assertRaises(SheetError):
            tabungan_impor.read_blocks(self.path)

    def test_command_reports_the_total(self):
        build(self.path)
        folder = Path(self.tmp.name) / 'laporan'
        call_command('import_tabungan', str(self.path), '--dry-run', '--perlu-dicek', 'Gani Rekaan',
                     '--total-harapan', '9.999', '--keluaran', str(folder), stdout=StringIO())
        text = (folder / 'laporan.txt').read_text(encoding='utf-8')
        self.assertIn('TOTAL SALDO AKHIR SEMUA NASABAH: Rp 2.400', text)
        self.assertIn('Target: Rp 9.999 -> TIDAK COCOK, selisih Rp -7.599', text)
        with open(folder / 'tinjauan.csv', newline='', encoding='utf-8-sig') as handle:
            self.assertIn('total-beda', {row['kode'] for row in csv.DictReader(handle)})
