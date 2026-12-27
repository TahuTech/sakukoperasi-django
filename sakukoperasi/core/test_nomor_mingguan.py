"""Nomor mingguan melekat pada orang: diberikan saat pinjaman mingguan pertama, tetap, dan tidak dipakai ulang."""

from importlib import import_module

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.urls import reverse

from .models import Loan, LoanPayment, LoanRateTable, LoanRule, Member, next_weekly_number
from .test_kasir import KasirTestCase


class WeeklyNumberTests(KasirTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        rule = LoanRule.objects.create(loan_type='weekly', max_loan_amount=2_000_000, max_installments=10, interest_rate=10)
        cls.weekly_rate = LoanRateTable.objects.create(
            loan_rule=rule, loan_amount=500_000, installment_count=10, installment_amount=50_000, admin_fee=50_000)

    def person(self, name, **fields):
        return Member.objects.create(id_member=f'P-{Member.objects.count()}', name=name, address='x', **fields)

    def weekly(self, member):
        return Loan.objects.create(member=member, loan_rate_table=self.weekly_rate, loan_date=self.today)

    def settle(self, loan):
        LoanPayment.objects.create(loan=loan, amount=loan.remaining)

    def test_first_borrower_keeps_001_for_the_next_loan(self):
        siti = self.person('Siti Contoh')
        self.assertIsNone(siti.id_week)
        first = self.weekly(siti)
        self.assertEqual((first.loan_number, siti.id_week), ('001', '001'))
        self.settle(first)
        self.weekly(self.person('Orang Lain'))
        siti = Member.objects.get(pk=siti.pk)
        second = self.weekly(siti)
        self.assertEqual((second.loan_number, second.number_label), ('001', '001 (ke-2)'))
        siti.refresh_from_db()
        self.assertEqual(siti.id_week, '001')

    def test_monthly_only_member_has_no_weekly_number(self):
        loan = self.make_loan()
        self.member.refresh_from_db()
        self.assertIsNone(self.member.id_week)
        for url in (self.url('anggota'), reverse('kasir:cari') + '?q=budi'):
            response = self.client.get(url)
            self.assertNotContains(response, 'Mingguan')
            self.assertNotContains(response, self.member.id_month)
            self.assertContains(response, f'Kontrak {loan.legacy_contract_no}')
        self.assertEqual(loan.full_label, 'Bulanan · Kontrak 1434')

    def test_kasir_shows_and_finds_the_weekly_number(self):
        self.weekly(self.member)
        self.assertContains(self.client.get(self.url('anggota')), 'Mingguan 001')
        self.assertContains(self.client.get(reverse('kasir:cari'), {'q': '1'}), 'Mingguan 001')

    def test_running_contract_is_shown_before_older_ones(self):
        first = self.make_loan()
        self.settle(first)
        second = self.make_loan()
        response = self.client.get(reverse('kasir:cari'), {'q': 'budi'})
        self.assertContains(response, f'Kontrak {second.legacy_contract_no}')
        response = self.client.get(reverse('kasir:cari'), {'q': first.legacy_contract_no})
        self.assertContains(response, f'Kontrak {first.legacy_contract_no}')

    def test_new_numbers_continue_below_400_and_skip_used_ones(self):
        self.assertEqual(next_weekly_number(), 1)
        self.person('A', id_week='144')
        self.person('B', id_week='441')
        self.assertEqual(next_weekly_number(), 145)
        self.assertEqual(next_weekly_number({146}), 147)
        self.person('C', id_week='399')
        self.person('D', id_week='400')
        self.assertEqual(next_weekly_number(), 442)

    def test_number_cannot_be_changed_cleared_or_freed(self):
        member = self.person('Andi', id_week='7')
        for value in ('8', '', None):
            member.id_week = value
            with self.assertRaises(ValidationError):
                member.save()
        member.refresh_from_db()
        self.assertEqual(member.id_week, '007')
        member.name = 'Andi Baru'
        member.save()
        with self.assertRaises(ProtectedError):
            member.delete()
        page = self.client.get(reverse('admin:member_member_change', args=[member.pk]))
        self.assertNotContains(page, 'name="id_week"')
        self.assertEqual(self.client.post(reverse('admin:member_member_delete', args=[member.pk]), {'post': 'yes'}).status_code, 403)

    def test_admin_can_leave_the_number_empty_for_many_members(self):
        for code in ('N-1', 'N-2'):
            self.client.post(reverse('admin:member_member_add'), {
                'id_member': code, 'name': code, 'address': 'x', 'phone_number': '1', 'is_active': 'on', 'id_week': '', 'id_month': ''})
        self.assertEqual(Member.objects.filter(id_member__startswith='N-', id_week=None).count(), 2)

    def test_failed_loan_does_not_use_up_a_number(self):
        member = self.person('Andi', is_active=False)
        with self.assertRaises(ValidationError):
            self.weekly(member)
        member.refresh_from_db()
        self.assertIsNone(member.id_week)

    def test_migration_clears_numbers_that_were_never_used(self):
        used, unused = self.person('Pernah'), self.person('Belum', id_week='009')
        self.weekly(used)
        import_module('core.migrations.0026_weekly_number_on_first_loan').clear_unused(apps, None)
        used.refresh_from_db()
        unused.refresh_from_db()
        self.assertEqual((bool(used.id_week), unused.id_week), (True, None))
