from datetime import date, timedelta
from decimal import Decimal
from importlib import import_module
from io import StringIO

from django.apps import apps
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from .kasir import data
from .models import Jaminan, Loan, LoanPayment, LoanRateTable, Member, add_months, monthly_installment, monthly_total
from .test_kasir import KasirTestCase

START = date(2026, 1, 15)


class LoanTotalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('seed_loan_rules', stdout=StringIO())
        cls.member = Member.objects.create(id_member='T-1', name='Andi Contoh', address='x')
        cls.jaminan = Jaminan.objects.create(member=cls.member, jenis_penjamin='bpkb')

    def rate(self, amount, months):
        return LoanRateTable.objects.get(loan_rule__loan_type='monthly', loan_amount=amount, installment_count=months)

    def loan(self, amount=5_000_000, months=12):
        return Loan.objects.create(
            member=self.member, loan_rate_table=self.rate(amount, months), jaminan=self.jaminan, loan_date=START)

    def pay(self, loan, amount):
        LoanPayment.objects.create(loan=loan, amount=amount, payment_date=START)
        loan.refresh_from_db()

    def test_five_million_for_twelve_months_is_settled_at_exactly_6_200_000(self):
        loan = self.loan()
        self.assertEqual((loan.total_due, loan.installment_amount), (6_200_000, 517_000))
        self.assertEqual(loan.installment_plan, 'Rp 517.000 × 11 bulan, terakhir Rp 513.000')
        for period in range(1, 12):
            due = add_months(START, period)
            self.assertEqual(loan.next_due_date(), due)
            self.assertEqual(loan.arrears_on(due), 517_000)
            self.pay(loan, 517_000)
            self.assertEqual((loan.arrears_on(due), loan.compute_status(due)), (0, 'proses'))
        last = add_months(START, 12)
        self.assertEqual((loan.remaining, loan.next_due_date(), loan.arrears_on(last)), (513_000, last, 513_000))
        self.assertEqual(data.open_loans(self.member, last)[0].default_payment, 513_000)
        self.pay(loan, 513_000)
        self.assertEqual((loan.total_paid, loan.remaining, loan.status), (6_200_000, 0, 'lunas'))
        self.assertIsNone(loan.next_due_date())

    def test_arrears_are_capped_at_the_total(self):
        loan = self.loan()
        self.assertEqual(loan.arrears_on(START + timedelta(days=2000)), 6_200_000)

    def test_every_monthly_rate_follows_the_rule(self):
        rates = LoanRateTable.objects.filter(loan_rule__loan_type='monthly')
        self.assertEqual(rates.count(), 51)
        for rate in rates:
            total = monthly_total(rate.loan_amount, rate.installment_count)
            self.assertEqual(rate.installment_amount, monthly_installment(total, rate.installment_count), str(rate))

    def test_plan_label_for_unusual_schedules(self):
        for total, installment, count, label in (
            (1_000, 100, 10, 'Rp 100 × 10 bulan'),
            (100_000, 3_000, 36, 'Rp 3.000 × 33 bulan, terakhir Rp 1.000'),
            (1_300, 100, 10, 'Rp 100 × 9 bulan, terakhir Rp 400'),
        ):
            loan = Loan(total_due=Decimal(total), installment_amount=Decimal(installment), installment_duration=count,
                        loan_date=START)
            self.assertEqual(loan.installment_plan, label)
            self.assertEqual(loan.due_after(count), total)

    def test_migration_keeps_agreed_totals_and_fixes_untouched_rates(self):
        loan = self.loan()
        Loan.objects.update(total_due=0)
        wrong, custom = self.rate(1_750_000, 6), self.rate(4_500_000, 6)
        LoanRateTable.objects.filter(pk=wrong.pk).update(installment_amount=372_000)
        LoanRateTable.objects.filter(pk=custom.pk).update(installment_amount=900_000)
        import_module('core.migrations.0025_loan_total_due').fill(apps, None)
        for item in (loan, wrong, custom):
            item.refresh_from_db()
        self.assertEqual(loan.total_due, 517_000 * 12)
        self.assertEqual((wrong.installment_amount, custom.installment_amount), (327_000, 900_000))


class CashierTests(KasirTestCase):
    def test_new_loan_confirmation_shows_the_last_installment(self):
        call_command('seed_loan_rules', stdout=StringIO())
        rate = LoanRateTable.objects.get(loan_rule__loan_type='monthly', loan_amount=5_000_000, installment_count=12)
        response, _ = self.review('pinjaman', {'rate': rate.pk, 'jaminan': self.jaminan.pk})
        self.assertContains(response, 'Rp 517.000 × 11 bulan, terakhir Rp 513.000')
        self.assertContains(response, 'Rp 6.200.000')

    def test_payment_form_offers_the_smaller_last_installment(self):
        loan = self.make_loan()
        Loan.objects.filter(pk=loan.pk).update(total_due=1_190_000)
        LoanPayment.objects.create(loan=loan, amount=1_080_000)
        response = self.client.get(reverse('kasir:angsuran', args=[self.member.pk]))
        self.assertEqual(response.context['form'].loans[0].default_payment, 110_000)
