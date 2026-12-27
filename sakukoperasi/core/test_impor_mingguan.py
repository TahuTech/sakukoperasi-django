"""Tes impor piutang mingguan (kartu sisa + buku lama). Semua data fiktif."""

import tempfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest import mock

import openpyxl
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from core.models import Loan, LoanPayment, LoanRateTable, Member, Tanggungan
from core.piutang import buku, importer, mingguan
from core.piutang.reader import SheetError

ORDER = {'urutan': 'lanjut'}  # tes ini tidak mengimpor bulanan lebih dulu
BOOK_HEADER = ['no', 'tanggal', 'alamat ', 'nama', 'pinjam', 'bunga', *(f'P{i}' for i in range(1, 11)), 'Sisa Pembayaran']
RECENT = datetime.combine(timezone.localdate() - timedelta(days=60), datetime.min.time())


def card(no, name, loan, paid=None, day=datetime(2015, 1, 10), sisa=None, address='Dusun A'):
    return [no, name, address, day, loan, paid, loan - (paid or 0) if sisa is None else sisa]


def cards():
    return [
        card(1, 'Siti Contoh', 500000, 100000),
        card(7, 'Budi Fiktif', 320000, 155000),  # nominal di luar tabel tarif
        [None, 'Tutup Tahun 2020', None, None, None, None, 565000],
        card(144, 'Toby Rekaan', 30000),
        card(417, 'Dewi Karangan', 1000000, 1000000),
        [None, None, 'Dusun A', None, None, None, None],
    ]


def build_card(path, data, title=True):
    wb = openpyxl.Workbook()
    ws = wb.active
    for _ in range(3 if title else 0):
        ws.append(['KOPERASI CONTOH'])
    for item in [['No', 'NAMA', 'ALAMAT ', 'TANGGAL', 'PINJAMAN ', 'PEMBAYARAN', 'SISA'], *data]:
        ws.append(item)
    wb.save(path)


def build_book(path, people):
    """`people`: (nomor, nama[, tanggal])."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Sheet1'
    ws.append(BOOK_HEADER)
    for number, name, *day in people:
        ws.append([number, day[0] if day else datetime(2015, 2, 1), 'Dusun B', name, 500000, 50000, 50000])
    wb.save(path)


class WeeklyCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.path, cls.book = Path(cls.tmp.name) / 'kartu.xlsx', Path(cls.tmp.name) / 'buku.xlsx'

    def run_import(self, data=None, book=(), commit=True, decisions=None, accept=True, backup=None):
        data = cards() if data is None else data
        build_card(self.path, data)
        build_book(self.book, book)
        total = sum(row[4] - (row[5] if isinstance(row[5], int) else 0) for row in data if row[0] and row[4])
        return mingguan.run(self.path, self.book, commit, {**ORDER, **(decisions or {})}, accept, backup, total)

    def blocked(self, *args, **kwargs):
        with self.assertRaises(importer.ImportBlocked) as ctx:
            self.run_import(*args, **kwargs)
        return ctx.exception.items

    def loan(self, key):
        return Loan.objects.get(legacy_contract_no=key)

    def numbers(self):
        return {member.name: member.id_week for member in Member.objects.all()}


class CardTests(WeeklyCase):
    def test_wrong_layout_is_refused(self):
        build_card(self.path, cards(), title=False)
        with self.assertRaises(SheetError):
            mingguan.read_card(self.path)
        with self.assertRaises(SheetError):
            buku.read_sheet(self.path)

    def test_loan_values_and_undated_opening_balance(self):
        plan, counts = self.run_import()
        self.assertEqual((counts['loans'], counts['payments'], plan.blank_rows), (4, 3, 2))
        loan = self.loan('M007-20150110')
        self.assertEqual((loan.loan_number, loan.member.id_week, loan.total_due), ('007', '007', 320000))
        self.assertEqual((loan.installment_amount, loan.installment_duration, loan.remaining), (32000, 10, 165000))
        payment = loan.payments.get()
        self.assertEqual((payment.amount, payment.undated), (155000, True))
        self.assertEqual(self.loan('M144-20150110').payments.count(), 0)
        self.assertEqual(self.loan('M417-20150110').status, Loan.LoanStatus.LUNAS)
        self.assertFalse(LoanRateTable.objects.exists())

    def test_rows_that_do_not_add_up_refuse_the_commit(self):
        future = datetime.combine(timezone.localdate() + timedelta(days=2), datetime.min.time())
        for bad, text in (
            (card(9, 'Salah Sisa', 500000, 100000, sisa=300000), 'SISA Rp 300.000'),
            (card(9, 'Teks', 500000)[:5] + ['seratus', 500000], 'PEMBAYARAN tidak terbaca'),
            (card(9, 'Masa Depan', 500000, day=future), 'masa depan'),
            (card(9, 'Tanpa Tanggal', 500000, day=None), 'tanggal kosong'),
            (card('9x', 'Nomor Aneh', 500000), 'nomor bukan'),
            (card(None, 'Tanpa Nomor', 500000), 'tidak ada nomor'),
        ):
            backup = mock.Mock()
            with self.assertRaises(importer.ImportRejected) as ctx:
                self.run_import([*cards(), bad], backup=backup)
            self.assertEqual(len(ctx.exception.blockers), 1, text)
            self.assertIn(text, ctx.exception.blockers[0])
            backup.assert_not_called()
        self.assertEqual(Member.objects.count(), 0)

    def test_total_must_be_given_and_must_match(self):
        build_card(self.path, cards())
        build_book(self.book, [])
        with self.assertRaisesMessage(importer.ImportFailed, '--total-harapan'):
            mingguan.run(self.path, self.book, True, ORDER, True)
        with self.assertRaises(importer.ImportBlocked) as ctx:
            mingguan.run(self.path, self.book, True, ORDER, True, None, Decimal(500000))
        self.assertEqual([item.code for item in ctx.exception.items], ['total-beda'])

    def test_two_open_loans_of_one_person_have_no_suggestion(self):
        data = [card(73, 'Erni Samaran', 500000, 330000), card(73, 'Erni Samaran', 1000000, 100000, datetime(2023, 2, 18))]
        item, = self.blocked(data)
        self.assertEqual((item.key, item.suggestion), ('tumpang:M073-20150110', ''))
        self.assertEqual(item.choices, 'tetap-ditagih / tutup-lama / lewati-lama')
        for _ in range(2):
            self.run_import(data, decisions={item.key: 'tetap-ditagih'})
        self.assertEqual(Tanggungan.objects.get().remaining, 170000)
        self.assertEqual(self.loan('M073-20230218').remaining, 900000)
        self.assertEqual(Member.objects.count(), 1)

    def test_dry_run_saves_nothing_and_repeating_adds_nothing(self):
        def counts():
            return Member.objects.count(), Loan.objects.count(), LoanPayment.objects.count()
        book = [(20, 'Gita Lama')]
        self.run_import(book=book, commit=False)
        self.assertEqual(counts(), (0, 0, 0))
        self.run_import(book=book)
        before = counts()
        self.assertEqual(before, (5, 4, 3))
        plan, written = self.run_import(book=book)
        self.assertEqual((counts(), written['loans'], plan.unresolved), (before, 0, []))

    def test_failure_rolls_everything_back(self):
        real, calls = mingguan._write_loan, []

        def broken(*args):
            calls.append(1)
            if len(calls) == 3:
                raise ValidationError('gagal buatan')
            return real(*args)

        with mock.patch.object(mingguan, '_write_loan', broken), self.assertRaises(importer.ImportFailed):
            self.run_import()
        self.assertEqual((Member.objects.count(), Loan.objects.count()), (0, 0))

    def test_command_writes_reports(self):
        build_card(self.path, cards())
        build_book(self.book, [(20, 'Gita Lama')])
        folder, out = Path(self.tmp.name) / 'laporan', StringIO()
        args = ['import_piutang_mingguan', str(self.path), '--buku', str(self.book), '--keluaran', str(folder)]
        call_command(*args, '--dry-run', stdout=out)
        self.assertIn('Target: belum diberikan', out.getvalue())
        self.assertEqual({p.name for p in folder.iterdir()}, {'laporan.txt', 'tinjauan.csv', 'pinjaman.csv'})
        text = (folder / 'laporan.txt').read_text(encoding='utf-8')
        self.assertIn('020: Gita Lama (hanya di buku lama)', text)
        self.assertIn('Nomor untuk peminjam baru berikutnya: 145', text)
        for extra, message in (((), '--total-harapan'), (('--total-harapan', '1.000'), 'Commit ditolak')):
            with self.assertRaisesMessage(CommandError, message):
                call_command(*args, '--commit', *extra, stdout=StringIO())
        with self.assertRaisesMessage(CommandError, '--buku'):
            call_command('import_piutang_mingguan', str(self.path), '--dry-run', stdout=StringIO())


class NumberTests(WeeklyCase):
    """Nomor mingguan melekat pada orang."""

    def test_people_only_in_the_old_book_keep_their_number_without_a_loan(self):
        self.run_import(book=[(20, 'Gita Lama'), (20, 'Gita Lama'), (1, 'Siti Contoh')])
        member = Member.objects.get(id_week='020')
        self.assertEqual((member.name, member.loans.count()), ('Gita Lama', 0))
        self.assertEqual(Member.objects.count(), 5)

    def test_spelling_variants_are_one_person(self):
        for a, b in (('Feny', 'Feni'), ('Tobi', 'Toby'), ('Faisal', 'Faizal'), ('Paulus Uji', 'Paolus Uji')):
            self.assertTrue(mingguan.same_spelling(a, b), a)
        for a, b in (('Gina', 'Bagus Uji'), ('Melati', 'Kartono'), ('Tarjo', 'Tarmin'), ('Wulan', 'Wulandari')):
            self.assertFalse(mingguan.same_spelling(a, b), a)
        self.run_import(book=[(144, 'Tobi Rekaan')])
        self.assertEqual(Member.objects.get(id_week='144').name, 'Toby Rekaan')

    def two_people(self):
        return ([card(1, 'Siti Contoh', 500000), card(22, 'Kasno Lama', 200000),
                 card(22, 'Muklis Baru', 1000000, 700000, RECENT)], [(144, 'Zaki Terakhir')])

    def test_number_of_two_people_is_never_guessed(self):
        data, book = self.two_people()
        item, = self.blocked(data, book)
        self.assertEqual((item.code, item.suggestion), ('nomor-dua-orang', ''))
        # Peminjam baru tidak boleh tanpa nomor.
        self.assertEqual(item.choices, 'sama / A B=baru|nomor / B A=baru|kosong|nomor')
        self.assertIn('A = "Kasno Lama"', item.issue)
        for wrong in ('A', 'A B=kosong', 'C A=baru', 'A B=1'):  # 1 milik Siti
            self.assertEqual(len(self.blocked(data, book, decisions={item.key: wrong})), 1, wrong)

    def test_owner_and_the_other_person(self):
        data, book = self.two_people()
        key = self.blocked(data, book)[0].key
        for choice, kasno, muklis in (
            ('B A=kosong', None, '022'), ('b a=BARU', '145', '022'), ('A B=baru', '022', '145'), ('A  B=30', '022', '030'),
        ):
            with self.subTest(choice), mock.patch.object(importer, 'finish_loans', side_effect=lambda plan: self.check(kasno, muklis)):
                self.run_import(data, book, commit=False, decisions={key: choice})
        self.run_import(data, book, decisions={key: 'B A=kosong'})
        old = self.loan('M022-20150110')
        self.assertEqual((old.loan_number, old.full_label), ('', 'Mingguan'))
        self.assertIn('Nomor lama 022', old.notes)
        plan, written = self.run_import(data, book, decisions={key: 'B A=kosong'})
        self.assertEqual((written['members'], written['loans']), (0, 0))

    def check(self, kasno, muklis):
        numbers = self.numbers()
        self.assertEqual((numbers['Kasno Lama'], numbers['Muklis Baru']), (kasno, muklis))
        self.assertEqual(Loan.objects.get(member__name='Muklis Baru').loan_number, muklis)

    def test_same_person_under_one_number(self):
        data, book = self.two_people()
        key = self.blocked(data, book)[0].key
        items = self.blocked(data, book, decisions={key: 'sama'})
        self.assertEqual([item.code for item in items], ['tumpang-tindih'])

    def test_person_recorded_under_two_numbers_is_joined_by_the_decision(self):
        # Mirip data nyata: orangnya bernomor 30 di buku, tetapi tertulis 103 di kartu.
        data = [card(103, 'Miran Contoh', 1000000, 650000, RECENT), card(103, 'Paolus Contoh', 2000000, 0, RECENT),
                card(30, 'Mujiono Lama', 280000)]
        book = [(30, 'Miran Contoh', RECENT), (103, 'Paulus Contoh', RECENT)]
        first, second = self.blocked(data, book)
        self.assertIn('nama ini juga tercatat di nomor 103', first.issue)
        self.run_import(data, book, decisions={first.key: 'A B=kosong', second.key: 'B A=30'})
        self.assertEqual(self.numbers(), {'Miran Contoh': '030', 'Paolus Contoh': '103', 'Mujiono Lama': None})
        self.assertEqual(Member.objects.get(id_week='030').loans.get().remaining, 350000)

    def test_unreadable_number_in_the_old_book(self):
        plan, _ = self.run_import(book=[('1]', 'Siti Contoh')])
        self.assertEqual([i.needs_decision for i in plan.items if i.code == 'nomor-tak-terbaca'], [False])
        item, = self.blocked(book=[('x', 'Hana Baru')])
        self.assertEqual((item.code, item.suggestion), ('nomor-tak-terbaca', ''))
        self.run_import(book=[('x', 'Hana Baru')], decisions={item.key: '55'})
        self.assertEqual(Member.objects.get(id_week='055').name, 'Hana Baru')


class LinkTests(WeeklyCase):
    def monthly_member(self, name='Budy Fiktif', contract='901', code='IMP-0001'):
        member = Member.objects.create(id_member=code, name=name, address='Dusun Mawar')
        loan = Loan.objects.create(
            member=member, loan_number=member.id_month, legacy_contract_no=contract, loan_date=date(2025, 1, 1),
            loan_amount=1000, total_due=1000, installment_amount=1000, installment_duration=1)
        LoanPayment.objects.create(loan=loan, amount=1000)
        return member

    def test_member_from_the_monthly_import_is_offered_never_guessed(self):
        known = self.monthly_member()
        item, = self.blocked()
        self.assertEqual((item.code, item.suggestion), ('hubungkan-anggota', ''))
        self.assertEqual(item.choices, 'hubungkan:kontrak-901 / anggota-baru')
        self.assertIn('IMP-0001 "Budy Fiktif" (Dusun Mawar; pinjaman bulanan 901)', item.issue)
        self.run_import(decisions={item.key: 'hubungkan: IMP-0001'})
        known.refresh_from_db()
        self.assertEqual((known.id_week, known.loans.count()), ('007', 2))
        self.assertFalse(Member.objects.filter(name='Budi Fiktif').exists())

    def test_person_from_the_old_book_can_be_linked_and_repeated(self):
        known = self.monthly_member('Gita Lamaran')
        book = [(20, 'Gita Lama')]
        item, = self.blocked(book=book)
        self.assertIn('hanya di buku lama', item.issue)
        for _ in range(2):
            self.run_import(book=book, decisions={item.key: 'hubungkan:IMP-0001'})
        known.refresh_from_db()
        self.assertEqual((known.id_week, Member.objects.count()), ('020', 4 + 1))

    def test_linked_person_with_a_new_number_can_be_repeated(self):
        known = self.monthly_member('Gita Lamaran')
        data, book = [card(20, 'Zaki Lain', 500000)], [(20, 'Gita Lama')]
        choices = {}
        for _ in range(2):
            for item in self.blocked(data, book, decisions=choices):
                choices[item.key] = 'B A=baru' if item.code == 'nomor-dua-orang' else 'hubungkan:IMP-0001'
            if len(choices) == 2:
                break
        for _ in range(2):
            self.run_import(data, book, decisions=choices)
            known.refresh_from_db()
            self.assertEqual((known.id_week, Member.objects.count()), ('021', 2))

    def test_refused_link_makes_a_new_member_and_invalid_choice_is_refused(self):
        self.monthly_member()
        item, = self.blocked()
        self.blocked(decisions={item.key: 'hubungkan:IMP-0099'})
        self.run_import(decisions={item.key: 'anggota-baru'})
        self.assertEqual(self.numbers()['Budy Fiktif'], None)
        self.assertEqual(self.numbers()['Budi Fiktif'], '007')

    def test_number_held_by_someone_else_is_never_taken(self):
        Member.objects.create(id_member='A-1', name='Orang Lain', address='x', id_week='007')
        item, = self.blocked()
        self.assertEqual(item.choices, 'hubungkan:mingguan-007 / lewati')
        self.assertIn('Nomor 007 di aplikasi milik A-1', item.issue)
        self.run_import(decisions={item.key: 'lewati'})
        self.assertEqual(Member.objects.get(id_week='007').name, 'Orang Lain')

    def test_similar_member_with_another_number_is_reported(self):
        Member.objects.create(id_member='A-1', name='Budi Fiktif', address='x', id_week='050')
        item, = self.blocked()
        self.assertEqual(item.choices, 'anggota-baru / lewati')
        self.assertIn('sudah punya nomor mingguan lain', item.issue)

    def test_monthly_first(self):
        build_card(self.path, cards())
        build_book(self.book, [])
        self.assertIn('urutan', {i.key for i in mingguan.make_plan(self.path, self.book).unresolved})
        self.monthly_member('Orang Lain')
        self.assertNotIn('urutan', {i.key for i in mingguan.make_plan(self.path, self.book).unresolved})
