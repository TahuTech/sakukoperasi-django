"""Tes batas pinjaman dan tarif mingguan (seed untuk database baru, migrasi untuk yang sudah dipakai)."""

from datetime import date
from decimal import Decimal
from importlib import import_module
from io import StringIO

from django.apps import apps
from django.core.management import call_command
from django.test import TestCase

from core.models import Loan, LoanRateTable, LoanRule, Member

AMOUNTS = [200_000, 500_000, 800_000, 1_000_000, 1_200_000, 1_500_000, 2_000_000]
migrate_rates = import_module('core.migrations.0022_weekly_rates').add_weekly_rates


class WeeklyRateTests(TestCase):
    def weekly_rates(self):
        return LoanRateTable.objects.filter(loan_rule__loan_type='weekly').order_by('loan_amount')

    def assert_standard_rates(self):
        rates = list(self.weekly_rates())
        self.assertEqual([rate.loan_amount for rate in rates], AMOUNTS)
        for rate in rates:
            rate.full_clean()  # tidak melewati batas aturan
            self.assertEqual(rate.installment_count, 10)
            self.assertEqual((rate.installment_amount, rate.admin_fee), (rate.loan_amount / 10, rate.loan_amount / 10))

    def test_seed_creates_rates_and_can_be_repeated(self):
        for _ in range(2):
            call_command('seed_loan_rules', stdout=StringIO())
        self.assertEqual(LoanRule.objects.get(loan_type='weekly').max_loan_amount, 2_000_000)
        self.assert_standard_rates()

    def test_loan_is_disbursed_minus_ten_percent(self):
        call_command('seed_loan_rules', stdout=StringIO())
        member = Member.objects.create(id_member='M-1', name='Contoh', address='x', phone_number='1')
        loan = Loan.objects.create(member=member, loan_rate_table=self.weekly_rates().last(), loan_date=date(2026, 1, 1))
        self.assertEqual((loan.disbursed_amount, loan.total_due), (Decimal(1_800_000), Decimal(2_000_000)))

    def test_migration_updates_a_database_in_use(self):
        LoanRule.objects.create(loan_type='weekly', max_loan_amount=1_000_000, max_installments=10, interest_rate=10)
        for _ in range(2):
            migrate_rates(apps, None)
        self.assertEqual(LoanRule.objects.get().max_loan_amount, 2_000_000)
        self.assert_standard_rates()

    def test_migration_keeps_existing_rates_and_higher_limit(self):
        rule = LoanRule.objects.create(loan_type='weekly', max_loan_amount=3_000_000, max_installments=12, interest_rate=10)
        LoanRateTable.objects.create(
            loan_rule=rule, loan_amount=500_000, installment_count=10, installment_amount=55_000, admin_fee=10_000)
        migrate_rates(apps, None)
        rule.refresh_from_db()
        self.assertEqual((rule.max_loan_amount, rule.max_installments), (3_000_000, 12))
        kept = self.weekly_rates().get(loan_amount=500_000)
        self.assertEqual((kept.installment_amount, kept.admin_fee), (55_000, 10_000))
        self.assertEqual(self.weekly_rates().count(), len(AMOUNTS))

    def test_migration_leaves_a_new_database_for_the_seed(self):
        migrate_rates(apps, None)
        self.assertFalse(LoanRule.objects.exists())
