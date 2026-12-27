from datetime import date, timedelta
from decimal import Decimal

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .kasir import data, tunggakan
from .member_savings import mandatory_arrears, summary
from .models import (
    Loan,
    LoanPayment,
    LoanPenalty,
    Member,
    MemberSavingsAccount,
    SavingsDueRate,
    SavingsTransaction,
    Tanggungan,
    add_months,
)
from .test_kasir import KasirTestCase


class ArrearsPageTests(KasirTestCase):
    url_page = '/kasir/tunggakan/'

    def person(self, number, name='Orang', address='Dusun Mawar'):
        return Member.objects.create(id_member=f'T-{number}', name=f'{name} {number}', address=address)

    def loan(self, member, days_ago, kind='monthly', amount=100_000, count=10, paid=0, total=None):
        """Pinjaman seperti hasil impor (tanpa tabel tarif)."""
        weekly = kind == 'weekly'
        loan = Loan.objects.create(
            member=member, loan_type=kind, loan_number=f'{member.pk:03d}' if weekly else member.id_month,
            legacy_contract_no=f'{kind[0].upper()}{member.pk}', loan_date=self.today - timedelta(days=days_ago),
            loan_amount=amount * count, total_due=total or amount * count, installment_amount=amount, installment_duration=count,
        )
        if paid:
            LoanPayment.objects.create(loan=loan, amount=paid, payment_date=self.today - timedelta(days=2))
        loan.refresh_from_db()
        return loan

    def get(self, **params):
        return self.client.get(self.url_page, params)

    def names(self, response):
        return [row.member.name for row in response.context['all']['rows']]

    def test_requires_login_and_loan_permission(self):
        self.client.logout()
        self.assertRedirects(self.get(), f'/kasir/masuk/?next={self.url_page}')
        self.client.force_login(self.user_with('view_member'))
        self.assertEqual(self.get().status_code, 403)
        self.assertNotContains(self.client.get('/kasir/'), self.url_page)
        self.client.force_login(self.user_with('view_loan'))
        self.assertEqual(self.get().status_code, 200)
        self.assertContains(self.client.get('/kasir/'), self.url_page)

    def test_read_only(self):
        self.assertEqual(self.client.post(self.url_page).status_code, 405)

    def test_row_matches_member_page(self):
        member = self.person(1)
        loan = self.loan(member, 100, paid=150_000)
        LoanPenalty.objects.create(loan=loan, amount=15_000, reason='x')
        LoanPenalty.objects.create(loan=loan, amount=7_000, reason='y', is_paid=True)
        response = self.get()
        row, = response.context['all']['rows']
        expected, = data.open_loans(member)
        self.assertEqual((row.arrears, row.oldest_due, row.remaining),
                         (expected.arrears, expected.next_due, expected.remaining))
        self.assertEqual((row.arrears, row.remaining, row.penalties), (150_000, 850_000, 15_000))
        self.assertEqual(row.oldest_due, add_months(loan.loan_date, 2))
        self.assertEqual(row.last_paid, self.today - timedelta(days=2))
        for text in ('Orang 1', 'Dusun Mawar', loan.full_label, 'Rp 150.000', 'Rp 850.000', 'Rp 15.000'):
            self.assertContains(response, text)
        self.assertContains(response, self.url('angsuran', member))

    def test_last_paid_ignores_opening_balance(self):
        opening, never, both = self.person(1), self.person(2), self.person(3)
        for member in (opening, both):
            LoanPayment.objects.create(
                loan=self.loan(member, 100), amount=50_000, payment_date=self.today - timedelta(days=100), undated=True)
        LoanPayment.objects.create(loan=both.loans.get(), amount=1_000, payment_date=self.today - timedelta(days=60))
        self.loan(never, 100)
        rows = {row.member.name: row for row in self.get().context['all']['rows']}
        self.assertEqual([(rows[f'Orang {n}'].last_paid, rows[f'Orang {n}'].undated_only) for n in (1, 2, 3)],
                         [(None, True), (None, False), (self.today - timedelta(days=60), False)])
        self.assertContains(self.get(), 'Tidak tercatat', count=1)
        self.assertContains(self.get(), 'Belum pernah', count=1)

    def test_arrears_never_exceed_the_remaining_total(self):
        self.loan(self.person(1), 800, amount=104_000, count=12, total=1_240_000, paid=100_000)
        row, = self.get().context['all']['rows']
        self.assertEqual((row.arrears, row.remaining), (1_140_000, 1_140_000))

    def test_only_loans_in_arrears(self):
        self.loan(self.person(1), 10)  # belum jatuh tempo
        self.loan(self.person(2), 40, paid=100_000)  # tepat waktu
        self.loan(self.person(3), 400, paid=1_000_000)  # lunas
        self.assertContains(self.get(), 'Tidak ada tunggakan.')

    def test_age_groups_follow_calendar_months(self):
        due = date(2026, 1, 31)
        for today, code in (
            (date(2026, 2, 1), 'sampai-1-bulan'), (date(2026, 2, 28), 'sampai-1-bulan'), (date(2026, 3, 1), '1-3-bulan'),
            (date(2026, 4, 30), '1-3-bulan'), (date(2026, 5, 1), '3-12-bulan'), (date(2027, 1, 31), '3-12-bulan'),
            (date(2027, 2, 1), 'lebih-1-tahun'),
        ):
            self.assertEqual(tunggakan.age_group(due, today), code, today)

    def test_groups_count_people_once(self):
        both = self.person(1)
        self.loan(both, 20, 'weekly', amount=10_000)  # 2 angsuran
        self.loan(both, 40)  # 1 angsuran
        self.loan(self.person(2), 800)
        groups = {g['code']: (g['people'], len(g['rows']), g['total']) for g in self.get().context['groups']}
        self.assertEqual(groups['sampai-1-bulan'], (1, 2, 120_000))
        self.assertEqual(groups['lebih-1-tahun'], (1, 1, 1_000_000))
        self.assertEqual(groups['1-3-bulan'], (0, 0, 0))
        self.assertEqual(self.get().context['all']['people'], 2)

    def test_tabs(self):
        self.loan(self.person(1), 20, 'weekly')
        self.loan(self.person(2), 40)
        MemberSavingsAccount.objects.filter(pk=self.account.pk).update(opened_date=self.today - timedelta(days=100))
        for tab, names in (
            ('mingguan', {'Orang 1'}), ('bulanan', {'Orang 2'}), ('wajib', {'Budi Santoso'}),
            ('semua', {'Orang 1', 'Orang 2', 'Budi Santoso'}), ('ngawur', {'Orang 1', 'Orang 2', 'Budi Santoso'}),
        ):
            self.assertEqual(set(self.names(self.get(tab=tab))), names, tab)

    def test_search_and_sort(self):
        self.loan(self.person(1, 'Andi', 'Dusun Mawar'), 200, amount=10_000)
        self.loan(self.person(2, 'Sari', 'Dusun Melati'), 160, amount=500_000)
        self.assertEqual(self.names(self.get(q='melati')), ['Sari 2'])
        self.assertEqual(self.names(self.get(q='ANDI')), ['Andi 1'])
        self.assertContains(self.get(q='zzz'), 'Tidak ada tunggakan yang cocok')
        self.assertEqual(self.names(self.get(urut='terbesar')), ['Sari 2', 'Andi 1'])
        response = self.get(urut='terlama')
        self.assertEqual(self.names(response), ['Andi 1', 'Sari 2'])
        group = next(g for g in response.context['groups'] if g['rows'])
        self.assertEqual([row.member.name for row in group['rows']], ['Andi 1', 'Sari 2'])

    def test_mandatory_savings_match_summary(self):
        opened = add_months(self.today.replace(day=1), -5)
        MemberSavingsAccount.objects.filter(pk=self.account.pk).update(opened_date=opened)
        product = self.account.sub_account('wajib').product
        SavingsDueRate.objects.create(product=product, effective_from=add_months(opened, 2), amount=40_000)
        self.account.refresh_from_db()
        for paid in (0, 30_000, 20_000):  # 25+25+40+40+40 = 170 ribu
            if paid:
                SavingsTransaction.objects.create(
                    savings=self.account.sub_account('wajib'), transaction_type='deposit', amount=paid)
            savings, = mandatory_arrears(self.today)
            self.assertEqual(savings.arrears, summary(self.account)['wajib']['tunggakan'])
        self.assertEqual((savings.arrears, savings.oldest_due), (Decimal(120_000), add_months(opened, 2)))
        response = self.get(tab='wajib')
        self.assertContains(response, 'SA-1-WAJIB')
        self.assertContains(response, self.url('setor'))
        MemberSavingsAccount.objects.filter(pk=self.account.pk).update(is_active=False)
        self.assertEqual(mandatory_arrears(self.today), [])

    def test_savings_and_buttons_follow_permissions(self):
        MemberSavingsAccount.objects.filter(pk=self.account.pk).update(opened_date=self.today - timedelta(days=100))
        member = self.person(1)
        self.loan(member, 40)
        self.client.force_login(self.user_with('view_loan'))
        response = self.get()
        self.assertNotContains(response, 'SA-1')
        self.assertContains(response, 'belum punya hak')
        self.assertNotContains(response, self.url('angsuran', member))
        self.assertNotContains(self.get(tab='wajib'), 'Budi Santoso')

    def test_tanggungan_is_not_shown(self):
        Tanggungan.objects.create(name='Rahasia Fiktif', initial_amount=5_000_000)
        self.assertNotContains(self.get(), 'Rahasia Fiktif')

    def test_query_count_does_not_grow(self):
        def count():
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.get().status_code, 200)
            return len(queries)

        def add(numbers):
            for number in numbers:
                member = self.person(number)
                self.loan(member, 100, paid=50_000)
                self.loan(member, 50, 'weekly')
                MemberSavingsAccount.objects.create(
                    account_number=f'S-{number}', member=member, opened_date=self.today - timedelta(days=100))

        add(range(1, 3))
        few = count()
        add(range(3, 30))
        self.assertEqual(count(), few)
        self.assertEqual(len(self.names(self.get())), 29 * 3)
        self.assertLessEqual(few, 10)  # 3 untuk daftar; sisanya login dan pemeriksaan jam

    def test_link_name(self):
        self.assertEqual(reverse('kasir:tunggakan'), self.url_page)
