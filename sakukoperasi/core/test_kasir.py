import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .member_savings import deposit
from .models import (
    Jaminan,
    KasirSubmission,
    Loan,
    LoanPayment,
    LoanPenalty,
    LoanRateTable,
    LoanRule,
    Member,
    MemberSavingsAccount,
    Nasabah,
    Savings,
    SavingsDueRate,
    SavingsProduct,
    SavingsTransaction,
    Tanggungan,
    TanggunganPayment,
    next_contract_no,
)


class KasirTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.today = timezone.localdate()
        cls.member = Member.objects.create(id_member='A-001', name='Budi Santoso', address='x', phone_number='1')
        for code, amount in (('pokok', 100000), ('wajib', 25000)):
            SavingsDueRate.objects.create(
                product=SavingsProduct.objects.get(code=code), effective_from=cls.today - timedelta(days=400),
                amount=amount,
            )
        cls.account = MemberSavingsAccount.objects.create(
            account_number='SA-1', member=cls.member, opened_date=cls.today,
        )
        cls.voluntary = Savings.objects.create(
            account_number='TAB-1', nasabah=Nasabah.objects.get(member=cls.member),
            product=SavingsProduct.objects.get(code='sukarela'), opened_date=cls.today - timedelta(days=30),
        )
        monthly = LoanRule.objects.create(
            loan_type='monthly', max_loan_amount=5_000_000, max_installments=12, interest_rate=0,
        )
        cls.rate = LoanRateTable.objects.create(
            loan_rule=monthly, loan_amount=1_000_000, installment_count=10, installment_amount=120_000,
            admin_fee=50_000,
        )
        cls.jaminan = Jaminan.objects.create(member=cls.member, jenis_penjamin='bpkb')
        cls.admin = get_user_model().objects.create_superuser('admin', password='x-Rahasia-123')

    def setUp(self):
        self.client.force_login(self.admin)

    def url(self, name, member=None):
        return reverse(f'kasir:{name}', args=[(member or self.member).pk])

    def make_loan(self, days_ago=0):
        return Loan.objects.create(
            member=self.member, loan_rate_table=self.rate, jaminan=self.jaminan,
            loan_date=self.today - timedelta(days=days_ago),
        )

    def review(self, name, data):
        """Langkah pertama: kembalikan (response, token) dari layar konfirmasi."""
        response = self.client.post(self.url(name), data)
        return response, response.context.get('token')

    def submit(self, name, data):
        """Konfirmasi lalu simpan."""
        response, token = self.review(name, data)
        self.assertIsNotNone(token, response.context['form'].errors)
        return self.client.post(self.url(name), {**data, 'langkah': 'simpan', 'token': str(token)}, follow=True)

    def user_with(self, *codenames):
        user = get_user_model().objects.create_user(f'u{get_user_model().objects.count()}', password='x')
        user.user_permissions.set(Permission.objects.filter(codename__in=codenames, content_type__app_label='member'))
        return user


class AccessTests(KasirTestCase):
    def test_root_redirects_to_kasir_and_admin_stays(self):
        self.assertRedirects(self.client.get('/'), '/kasir/')
        self.assertEqual(self.client.get('/admin/').status_code, 200)

    def test_every_page_requires_login(self):
        self.client.logout()
        urls = [reverse('kasir:beranda'), reverse('kasir:cari')]
        urls += [self.url(name) for name in ('anggota', 'angsuran', 'denda', 'setor', 'tarik', 'pinjaman')]
        for url in urls:
            self.assertRedirects(self.client.get(url), f'/kasir/masuk/?next={url}')

    def test_non_staff_cashier_can_log_in(self):
        get_user_model().objects.create_user('kasir', password='x-Rahasia-123')
        self.client.logout()
        response = self.client.post(reverse('kasir:masuk'), {'username': 'kasir', 'password': 'x-Rahasia-123'})
        self.assertRedirects(response, '/kasir/')

    def test_logout(self):
        self.assertRedirects(self.client.post(reverse('kasir:keluar')), '/kasir/masuk/')
        self.assertEqual(self.client.get('/kasir/').status_code, 302)

    def test_user_without_permissions_sees_no_data(self):
        deposit(self.account, 'pokok', amount=100000)
        self.client.force_login(self.user_with())
        response = self.client.get(reverse('kasir:beranda'), {'q': 'budi'})
        self.assertNotContains(response, 'Budi')
        self.assertNotContains(response, '100.000')
        for name in ('anggota', 'angsuran', 'denda', 'setor', 'tarik', 'pinjaman'):
            self.assertEqual(self.client.get(self.url(name)).status_code, 403, name)
        self.assertEqual(self.client.get(reverse('kasir:cari'), {'q': 'budi'}).status_code, 403)

    def test_buttons_and_cards_follow_permissions(self):
        self.make_loan()
        self.client.force_login(self.user_with('view_member', 'view_loan', 'add_loanpayment'))
        response = self.client.get(self.url('anggota'))
        self.assertContains(response, self.url('angsuran'))
        for name in ('setor', 'tarik', 'pinjaman'):
            self.assertNotContains(response, self.url(name))
            self.assertEqual(self.client.post(self.url(name), {}).status_code, 403, name)
        self.assertNotContains(response, 'TAB-1')

    def test_hidden_data_is_not_reported_as_missing(self):
        loan = self.make_loan()
        LoanPenalty.objects.create(loan=loan, amount=15000, reason='Alasan rahasia')
        self.client.force_login(self.user_with('view_member', 'view_loan', 'add_loanpayment'))
        for name in ('anggota', 'angsuran'):
            response = self.client.get(self.url(name))
            self.assertContains(response, 'Rp 15.000')
            self.assertNotContains(response, 'Alasan rahasia')
        response = self.client.get(self.url('anggota'))
        self.assertContains(response, 'Tidak ada hak akses', count=2)
        self.assertNotContains(response, 'Belum ada akun simpanan')
        self.assertContains(response, 'hanya mencakup transaksi')

    def test_view_only_user_cannot_post_payment(self):
        loan = self.make_loan()
        self.client.force_login(self.user_with('view_member', 'view_loan'))
        response = self.client.post(self.url('angsuran'), {
            'loan': loan.pk, 'amount': '120.000', 'langkah': 'simpan', 'token': 'a' * 32,
        })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(LoanPayment.objects.count(), 0)

    def test_admin_menu_only_for_staff_with_permission(self):
        self.assertContains(self.client.get('/kasir/'), '/admin/member/loanratetable/')
        user = self.user_with('view_member', 'view_loanratetable')
        self.client.force_login(user)
        self.assertNotContains(self.client.get('/kasir/'), '/admin/')
        user.is_staff = True
        user.save()
        response = self.client.get('/kasir/')
        self.assertContains(response, '/admin/member/member/')
        self.assertContains(response, '/admin/member/loanratetable/')
        self.assertNotContains(response, 'Laporan')

    def test_csrf_enforced(self):
        client = self.client_class(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.post(self.url('setor'), {}).status_code, 403)


class HomeTests(KasirTestCase):
    def test_search_by_name_and_ids(self):
        for query in ('budi', 'A-001', self.member.id_week, str(int(self.member.id_month))):
            response = self.client.get(reverse('kasir:cari'), {'q': query})
            self.assertContains(response, 'Budi Santoso', msg_prefix=query)
        self.assertContains(self.client.get(reverse('kasir:cari'), {'q': 'zzz'}), 'Tidak ada anggota')

    def test_member_panel_shows_balances_due_date_and_penalty(self):
        loan = self.make_loan(days_ago=70)
        LoanPenalty.objects.create(loan=loan, amount=15000, reason='Telat minggu lalu')
        SavingsTransaction.objects.create(savings=self.voluntary, transaction_type='deposit', amount=300000)
        response = self.client.get(self.url('anggota'))
        self.assertContains(response, 'Rp 300.000')
        self.assertContains(response, 'Rp 1.200.000')
        self.assertContains(response, 'Angsuran telat')
        self.assertContains(response, 'Denda belum dibayar: <strong>Rp 15.000</strong>')
        self.assertContains(response, 'Telat minggu lalu')
        self.assertEqual(response.context['loans'][0].next_due, next(loan.due_dates()))

    def test_today_activity_excludes_other_days_and_interest(self):
        SavingsTransaction.objects.create(
            savings=self.voluntary, transaction_type='deposit', amount=500000,
            transaction_date=self.today - timedelta(days=1),
        )
        SavingsTransaction.objects.create(savings=self.voluntary, transaction_type='deposit', amount=40000)
        SavingsTransaction.objects.create(savings=self.voluntary, transaction_type='withdrawal', amount=10000)
        SavingsTransaction.objects.create(
            savings=self.voluntary, transaction_type='interest', amount=999, interest_period=self.today,
        )
        loan = self.make_loan()
        LoanPayment.objects.create(loan=loan, amount=120000)
        LoanPenalty.objects.create(loan=loan, amount=5000, reason='x', is_paid=True)
        activity = self.client.get('/kasir/').context['activity']
        self.assertEqual(activity['money_in'], Decimal(40000 + 120000 + 5000))
        self.assertEqual(activity['money_out'], Decimal(10000 + 950000))

    def test_member_without_accounts(self):
        other = Member.objects.create(id_member='A-002', name='Siti', address='x', phone_number='1')
        response = self.client.get(self.url('anggota', other))
        self.assertContains(response, 'Belum ada akun simpanan')
        self.assertContains(response, 'Belum ada rekening')
        for name in ('angsuran', 'setor', 'tarik', 'pinjaman'):
            self.assertEqual(self.client.get(self.url(name, other)).status_code, 200, name)


class PaymentTests(KasirTestCase):
    def setUp(self):
        super().setUp()
        self.loan = self.make_loan()

    def data(self, amount='120.000'):
        return {'loan': str(self.loan.pk), 'amount': amount, 'notes': ''}

    def test_form_prefills_installment(self):
        response = self.client.get(self.url('angsuran'))
        self.assertContains(response, 'value="120.000"')
        self.assertContains(response, 'data-sisa="1200000.00"')

    def test_prefill_capped_at_remaining(self):
        LoanPayment.objects.create(loan=self.loan, amount=1_150_000)
        self.assertContains(self.client.get(self.url('angsuran')), 'value="50.000"')

    def test_confirmation_shows_name_amount_and_saves_nothing(self):
        response, token = self.review('angsuran', self.data())
        self.assertContains(response, 'Budi Santoso')
        self.assertContains(response, 'Rp 120.000')
        self.assertContains(response, 'Rp 1.080.000')
        self.assertIsNotNone(token)
        self.assertEqual(LoanPayment.objects.count(), 0)

    def test_save_records_cashier(self):
        response = self.submit('angsuran', self.data())
        self.assertContains(response, 'tersimpan')
        payment = LoanPayment.objects.get()
        self.assertEqual((payment.amount, payment.recorded_by), (Decimal(120000), self.admin))

    def test_same_confirmation_is_saved_once(self):
        _, token = self.review('angsuran', self.data())
        post = {**self.data(), 'langkah': 'simpan', 'token': str(token)}
        self.client.post(self.url('angsuran'), post)
        response = self.client.post(self.url('angsuran'), post, follow=True)
        self.assertContains(response, 'sudah tersimpan sebelumnya')
        self.assertEqual(LoanPayment.objects.count(), 1)

    def test_double_save_of_full_payoff_reports_already_saved(self):
        _, token = self.review('angsuran', self.data('1.200.000'))
        post = {**self.data('1.200.000'), 'langkah': 'simpan', 'token': str(token)}
        self.client.post(self.url('angsuran'), post)
        self.assertContains(self.client.post(self.url('angsuran'), post, follow=True), 'sudah tersimpan')
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.status, Loan.LoanStatus.LUNAS)

    def test_save_without_token_only_asks_for_confirmation(self):
        response = self.client.post(self.url('angsuran'), {**self.data(), 'langkah': 'simpan'})
        self.assertTemplateUsed(response, 'kasir/konfirmasi.html')
        self.assertEqual(LoanPayment.objects.count(), 0)

    def test_warns_when_same_amount_already_recorded_today(self):
        LoanPayment.objects.create(loan=self.loan, amount=120000)
        response, _ = self.review('angsuran', self.data())
        self.assertContains(response, 'sudah dicatat hari ini')

    def test_edit_keeps_typed_values(self):
        response = self.client.post(self.url('angsuran'), {**self.data('75.000'), 'langkah': 'ubah'})
        self.assertContains(response, 'value="75.000"')
        self.assertEqual(LoanPayment.objects.count(), 0)

    def test_invalid_amounts_rejected(self):
        for amount in ('', '0', '-5', '1.5', 'abc', '1.200.001'):
            response, token = self.review('angsuran', self.data(amount))
            self.assertIsNone(token, amount)
            self.assertTrue(response.context['form'].errors, amount)

    def test_balance_changed_after_confirmation_is_rejected_and_token_reusable(self):
        _, token = self.review('angsuran', self.data('1.200.000'))
        LoanPayment.objects.create(loan=self.loan, amount=120000)
        response = self.client.post(
            self.url('angsuran'), {**self.data('1.200.000'), 'langkah': 'simpan', 'token': str(token)},
        )
        self.assertContains(response, 'Melebihi sisa pinjaman')
        self.assertEqual(LoanPayment.objects.count(), 1)
        self.assertEqual(KasirSubmission.objects.count(), 0)

    def test_other_members_loan_cannot_be_paid(self):
        other = Member.objects.create(id_member='A-002', name='Siti', address='x', phone_number='1')
        response = self.client.post(self.url('angsuran', other), self.data())
        self.assertNotIn('token', response.context)


class PenaltyFormTests(KasirTestCase):
    def setUp(self):
        super().setUp()
        self.loan = self.make_loan()
        self.penalty = LoanPenalty.objects.create(loan=self.loan, amount=15000, reason='Telat minggu lalu')
        self.data = {'penalty': str(self.penalty.pk)}

    def test_button_only_when_there_is_an_unpaid_penalty(self):
        self.assertContains(self.client.get(self.url('anggota')), self.url('denda'))
        self.submit('denda', self.data)
        self.assertNotContains(self.client.get(self.url('anggota')), self.url('denda'))
        self.assertContains(self.client.get(self.url('denda')), 'Tidak ada denda')

    def test_confirmation_shows_name_and_amount_and_saves_nothing(self):
        response, token = self.review('denda', self.data)
        for text in ('Budi Santoso', 'Rp 15.000', 'Telat minggu lalu', 'tidak dapat dibatalkan'):
            self.assertContains(response, text)
        self.assertIsNotNone(token)
        self.penalty.refresh_from_db()
        self.assertFalse(self.penalty.is_paid)

    def test_pay_marks_paid_and_counts_as_money_in(self):
        before = self.client.get('/kasir/').context['activity']['money_in']
        self.assertContains(self.submit('denda', self.data), 'dibayar')
        self.penalty.refresh_from_db()
        self.assertEqual((self.penalty.is_paid, self.penalty.paid_date), (True, self.today))
        self.assertEqual((self.penalty.amount, self.penalty.reason), (15000, 'Telat minggu lalu'))
        activity = self.client.get('/kasir/').context['activity']
        self.assertEqual(activity['money_in'] - before, 15000)
        self.assertIn('Denda', [row['kind'] for row in activity['rows']])

    def test_recorder_of_the_penalty_is_not_overwritten(self):
        self.submit('denda', self.data)
        self.penalty.refresh_from_db()
        self.assertIsNone(self.penalty.recorded_by)

    def test_same_confirmation_is_saved_once(self):
        _, token = self.review('denda', self.data)
        post = {**self.data, 'langkah': 'simpan', 'token': str(token)}
        self.client.post(self.url('denda'), post)
        self.assertContains(self.client.post(self.url('denda'), post, follow=True), 'sudah tersimpan sebelumnya')
        self.assertEqual(KasirSubmission.objects.count(), 1)

    def test_stale_confirmation_does_not_move_paid_date(self):
        _, token = self.review('denda', self.data)
        yesterday = self.today - timedelta(days=1)
        LoanPenalty.objects.filter(pk=self.penalty.pk).update(is_paid=True, paid_date=yesterday)
        response = self.client.post(self.url('denda'), {**self.data, 'langkah': 'simpan', 'token': str(token)})
        self.assertIn('sudah dibayar', str(response.context['form'].errors))
        self.penalty.refresh_from_db()
        self.assertEqual(self.penalty.paid_date, yesterday)
        self.assertEqual(KasirSubmission.objects.count(), 0)

    def test_paying_last_penalty_of_repaid_loan_closes_it(self):
        LoanPayment.objects.create(loan=self.loan, amount=1_200_000)
        self.loan.refresh_from_db()
        self.assertNotEqual(self.loan.status, Loan.LoanStatus.LUNAS)
        self.assertContains(self.submit('denda', self.data), 'Pinjaman lunas')
        self.loan.refresh_from_db()
        self.assertEqual(self.loan.status, Loan.LoanStatus.LUNAS)

    def test_other_members_penalty_cannot_be_paid(self):
        other = Member.objects.create(id_member='A-002', name='Siti', address='x', phone_number='1')
        response = self.client.post(self.url('denda', other), self.data)
        self.assertNotIn('token', response.context)
        self.penalty.refresh_from_db()
        self.assertFalse(self.penalty.is_paid)

    def test_permissions(self):
        perms = ['view_member', 'view_loan', 'view_loanpenalty', 'change_loanpenalty']
        for missing in perms:
            self.client.force_login(self.user_with(*(p for p in perms if p != missing)))
            post = {**self.data, 'langkah': 'simpan', 'token': 'a' * 32}
            self.assertEqual(self.client.post(self.url('denda'), post).status_code, 403, missing)
        self.penalty.refresh_from_db()
        self.assertFalse(self.penalty.is_paid)
        self.client.force_login(self.user_with(*perms))
        self.assertContains(self.client.get(self.url('anggota')), self.url('denda'))
        self.submit('denda', self.data)
        self.penalty.refresh_from_db()
        self.assertTrue(self.penalty.is_paid)


class SavingsFormTests(KasirTestCase):
    def test_setor_prefills_bill_and_deposits_mandatory(self):
        pokok = self.account.sub_account('pokok')
        self.assertContains(self.client.get(self.url('setor')), 'value="100.000"')
        response = self.submit('setor', {'savings': str(pokok.pk), 'amount': '100.000', 'notes': ''})
        self.assertContains(response, 'tersimpan')
        pokok.refresh_from_db()
        self.assertEqual(pokok.balance, 100000)
        self.assertEqual(pokok.transactions.get().recorded_by, self.admin)

    def test_setor_voluntary_once(self):
        data = {'savings': str(self.voluntary.pk), 'amount': '50.000', 'notes': 'x'}
        _, token = self.review('setor', data)
        post = {**data, 'langkah': 'simpan', 'token': str(token)}
        self.client.post(self.url('setor'), post)
        self.client.post(self.url('setor'), post)
        self.voluntary.refresh_from_db()
        self.assertEqual(self.voluntary.balance, 50000)

    def test_withdrawal_respects_minimum_balance(self):
        SavingsTransaction.objects.create(savings=self.voluntary, transaction_type='deposit', amount=100000)
        SavingsProduct.objects.filter(code='sukarela').update(min_balance=20000)
        response, token = self.review('tarik', {'savings': str(self.voluntary.pk), 'amount': '90.000'})
        self.assertIsNone(token)
        self.assertContains(response, 'Saldo tidak cukup')
        self.submit('tarik', {'savings': str(self.voluntary.pk), 'amount': '80.000'})
        self.voluntary.refresh_from_db()
        self.assertEqual(self.voluntary.balance, 20000)

    def test_mandatory_savings_cannot_be_withdrawn(self):
        wajib = self.account.sub_account('wajib')
        response, token = self.review('tarik', {'savings': str(wajib.pk), 'amount': '1'})
        self.assertIsNone(token)
        self.assertTrue(response.context['form'].errors)


class LoanFormTests(KasirTestCase):
    def data(self, jaminan=True):
        return {'rate': str(self.rate.pk), 'jaminan': str(self.jaminan.pk) if jaminan else ''}

    def test_new_loan_uses_rate_table(self):
        response, _ = self.review('pinjaman', self.data())
        for text in ('Budi Santoso', 'Rp 1.000.000', 'Rp 950.000', 'Rp 120.000 × 10 bulan'):
            self.assertContains(response, text)
        self.assertEqual(Loan.objects.count(), 0)
        self.submit('pinjaman', self.data())
        loan = Loan.objects.get()
        self.assertEqual((loan.disbursed_amount, loan.loan_date), (950000, self.today))

    def test_monthly_requires_collateral(self):
        response, token = self.review('pinjaman', self.data(jaminan=False))
        self.assertIsNone(token)
        self.assertContains(response, 'wajib memakai jaminan')

    def test_no_second_active_loan(self):
        self.make_loan()
        response, token = self.review('pinjaman', self.data())
        self.assertIsNone(token)
        self.assertContains(response, 'belum lunas')

    def test_inactive_member(self):
        self.member.deactivate()
        response, token = self.review('pinjaman', self.data())
        self.assertIsNone(token)
        self.assertContains(response, 'Anggota nonaktif')


class ContractNumberTests(KasirTestCase):
    def imported(self, number, member=None):
        """Pinjaman lunas hasil impor (tanpa tarif)."""
        member = member or Member.objects.create(id_member=f'IMP-{number}', name=f'Impor {number}', address='x')
        loan = Loan.objects.create(
            member=member, loan_number=member.id_month, legacy_contract_no=number, loan_date=self.today,
            loan_amount=1000, total_due=1000, installment_amount=1000, installment_duration=1,
        )
        LoanPayment.objects.create(loan=loan, amount=1000)
        return loan

    def test_new_monthly_loans_continue_the_excel_numbers(self):
        self.assertEqual(self.make_loan().legacy_contract_no, '1434')  # walau data Excel belum diimpor
        self.imported('1500A')
        self.imported('1499-2')
        self.assertEqual(next_contract_no(), '1501')

    def test_number_belongs_to_the_loan_not_the_member(self):
        first = self.make_loan()
        LoanPayment.objects.create(loan=first, amount=first.remaining)
        second = self.make_loan()
        self.assertEqual((first.legacy_contract_no, second.legacy_contract_no), ('1434', '1435'))
        second.notes = 'diubah'
        second.save()
        self.assertEqual(second.legacy_contract_no, '1435')

    def test_weekly_loans_keep_using_id_week(self):
        rule = LoanRule.objects.create(loan_type='weekly', max_loan_amount=500_000, max_installments=10, interest_rate=0)
        rate = LoanRateTable.objects.create(
            loan_rule=rule, loan_amount=500_000, installment_count=10, installment_amount=50_000)
        loan = Loan.objects.create(member=self.member, loan_rate_table=rate, loan_date=self.today)
        self.assertEqual((loan.legacy_contract_no, loan.loan_number), ('', self.member.id_week))
        self.assertNotIn('Kontrak', loan.full_label)

    def test_number_taken_by_another_cashier_is_replaced(self):
        self.imported('1434')
        with mock.patch('core.models.next_contract_no', side_effect=['1434', '1435']):
            self.assertEqual(self.make_loan().legacy_contract_no, '1435')

    def test_collateral_is_still_required(self):
        with self.assertRaises(ValidationError) as ctx:
            Loan.objects.create(member=self.member, loan_rate_table=self.rate, loan_date=self.today)
        self.assertIn('jaminan', ctx.exception.message_dict)

    def test_shown_and_searchable_in_kasir(self):
        response = self.submit('pinjaman', {'rate': self.rate.pk, 'jaminan': self.jaminan.pk})
        self.assertContains(response, 'Nomor kontrak 1434.')
        self.assertContains(response, 'Kontrak 1434')
        self.assertContains(self.client.get(self.url('angsuran')), 'Kontrak 1434')
        result = self.client.get(reverse('kasir:cari'), {'q': '1434'})
        self.assertContains(result, 'Budi Santoso')
        self.assertContains(result, '<strong>Kontrak 1434</strong>', html=True)
        self.assertNotContains(self.client.get(reverse('kasir:cari'), {'q': 'Budi'}), 'Kontrak 1434')


class TanggunganTests(KasirTestCase):
    def setUp(self):
        super().setUp()
        self.item = Tanggungan.objects.create(member=self.member, initial_amount=7_654_321, notes='Rahasia pengurus')

    def form(self, **extra):
        return {
            'member': self.member.pk, 'name': self.item.name, 'date': '2026-01-01', 'initial_amount': '7654321',
            'notes': 'x', 'payments-TOTAL_FORMS': 1, 'payments-INITIAL_FORMS': 0, 'payments-0-amount': '',
            'payments-0-payment_date': str(self.today), 'payments-0-notes': '', **extra,
        }

    def change_url(self):
        return reverse('admin:member_tanggungan_change', args=[self.item.pk])

    def test_admin_records_payment_with_officer_and_time(self):
        self.client.post(self.change_url(), self.form(**{'payments-0-amount': '54321'}))
        payment = self.item.payments.get()
        self.assertEqual(payment.recorded_by, self.admin)
        self.assertIsNotNone(payment.created_at)
        self.assertEqual(self.item.remaining, 7_600_000)

    def test_overpayment_and_too_small_amount_are_form_errors(self):
        response = self.client.post(self.change_url(), self.form(**{'payments-0-amount': '7654322'}))
        self.assertContains(response, 'melebihi sisa tanggungan')
        TanggunganPayment.objects.create(tanggungan=self.item, amount=1000)
        response = self.client.post(self.change_url(), self.form(
            initial_amount='999', **{'payments-TOTAL_FORMS': 0}))
        self.assertContains(response, 'Tidak boleh kurang dari yang sudah dibayar')
        with self.assertRaises(ValidationError):
            TanggunganPayment.objects.create(tanggungan=self.item, amount=7_654_321)

    def test_payments_are_append_only(self):
        payment = TanggunganPayment.objects.create(tanggungan=self.item, amount=1000)
        with self.assertRaises(ValidationError):
            payment.save()
        with self.assertRaises(ValidationError):
            payment.delete()
        with self.assertRaises(ProtectedError):
            self.item.delete()

    def test_name_or_member_is_required(self):
        self.assertEqual(self.item.name, self.member.name)
        with self.assertRaises(ValidationError):
            Tanggungan.objects.create(initial_amount=1)

    def test_does_not_block_a_loan_and_has_its_own_total(self):
        loan = self.make_loan()
        cards = {c['label']: c for c in self.client.get(reverse('admin:index')).context['dashboard_cards']}
        self.assertEqual(cards['Tanggungan']['money'], 7_654_321)
        self.assertEqual(cards['Pinjaman berjalan']['money'], loan.total_due)

    def test_hidden_from_kasir_pages_even_for_admin(self):
        for url in (self.url('anggota'), self.url('angsuran'), reverse('kasir:beranda')):
            response = self.client.get(url)
            self.assertNotContains(response, 'Tanggungan')
            self.assertNotContains(response, '7.654.321')

    def test_staff_with_every_permission_cannot_see_it(self):
        staff = get_user_model().objects.create_user('pengurus', password='x', is_staff=True)
        staff.user_permissions.set(Permission.objects.all())
        self.client.force_login(staff)
        index = self.client.get(reverse('admin:index'))
        self.assertNotContains(index, 'Tanggungan')
        self.assertEqual(self.client.get(self.change_url()).status_code, 403)
        self.assertEqual(self.client.get(reverse('admin:member_tanggungan_changelist')).status_code, 403)
        self.assertEqual(self.client.post(self.change_url(), self.form()).status_code, 403)


class FooterTests(KasirTestCase):
    """Teks footer hanya ada di saku/footer.html; semua halaman harus memuatnya tepat sekali."""

    def assert_footer(self, url, status=200):
        response = self.client.get(url)
        self.assertContains(response, 'Dibuat oleh TahuTech', count=1, status_code=status, msg_prefix=url)

    def test_kasir_admin_and_api_pages(self):
        self.assert_footer('/kasir/')
        for name in ('anggota', 'angsuran', 'denda', 'setor', 'tarik', 'pinjaman'):
            self.assert_footer(self.url(name))
        for url in ('/admin/', '/admin/member/member/', '/admin/member/member/add/', '/admin/password_change/'):
            self.assert_footer(url)
        response = self.client.get('/api/members/', headers={'accept': 'text/html'})
        self.assertContains(response, 'Dibuat oleh TahuTech', count=1)

    def test_login_confirmation_and_denied_pages(self):
        response = self.client.post(self.url('setor'), {'savings': str(self.voluntary.pk), 'amount': '1.000'})
        self.assertContains(response, 'Dibuat oleh TahuTech', count=1)
        self.client.force_login(self.user_with())
        self.assert_footer(self.url('anggota'), status=403)
        self.client.logout()
        self.assert_footer('/kasir/masuk/')
        self.assert_footer('/admin/login/')


class OfflineAssetTests(TestCase):
    """Halaman kasir harus jalan tanpa internet, dan installer harus memuat seluruh asetnya."""

    root = Path(__file__).parent

    def test_no_external_urls(self):
        files = [*(self.root / 'templates' / 'kasir').glob('*.html'), *(self.root / 'static' / 'kasir').glob('*.[cj]s*')]
        self.assertGreater(len(files), 5)
        for path in files:
            self.assertNotRegex(path.read_text(encoding='utf-8'), r'(https?:)?//[\w-]+\.\w', path.name)

    def test_referenced_fonts_exist(self):
        css = Path(finders.find('kasir/kasir.css'))
        fonts = re.findall(r'url\("([^"]+)"\)', css.read_text(encoding='utf-8'))
        self.assertTrue(fonts)
        for font in fonts:
            self.assertTrue((css.parent / font).is_file(), font)
