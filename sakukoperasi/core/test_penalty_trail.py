"""Jejak pembayaran denda (`paid_by`, `paid_at`) lewat model, kasir, admin, dan API."""

from datetime import datetime, timedelta

from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from .models import LoanPenalty
from .test_kasir import KasirTestCase


class PenaltyTrailTests(KasirTestCase):
    def setUp(self):
        super().setUp()
        self.loan = self.make_loan()
        self.penalty = LoanPenalty.objects.create(loan=self.loan, amount=15000, reason='Telat')
        self.other = self.user_with('view_member', 'view_loan', 'view_loanpenalty', 'change_loanpenalty',
                                    'add_loanpenalty')
        self.other.first_name, self.other.last_name = 'Sri', 'Wahyuni'
        self.other.is_staff = True
        self.other.save()

    def assert_trail(self, penalty, user, before):
        penalty.refresh_from_db()
        self.assertTrue(penalty.is_paid)
        self.assertEqual(penalty.paid_by, user)
        self.assertTrue(before <= penalty.paid_at <= timezone.now(), penalty.paid_at)

    def trail(self):
        self.penalty.refresh_from_db()
        return self.penalty.paid_by_id, self.penalty.paid_at, self.penalty.paid_date

    def pay(self):
        self.penalty.is_paid = True
        self.penalty.paid_by = self.other
        self.penalty.save()

    def api(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def test_unpaid_has_no_trail_even_if_supplied(self):
        self.penalty.paid_by = self.other
        self.penalty.paid_at = timezone.now()
        self.penalty.save()
        self.assertEqual(self.trail(), (None, None, None))

    def test_kasir(self):
        self.client.force_login(self.other)
        before = timezone.now()
        self.submit('denda', {'penalty': str(self.penalty.pk)})
        self.assert_trail(self.penalty, self.other, before)

    def test_admin_change_page(self):
        self.client.force_login(self.other)
        before = timezone.now()
        url = reverse('admin:member_loanpenalty_change', args=[self.penalty.pk])
        self.assertEqual(self.client.post(url, {'is_paid': 'on', 'paid_date': ''}).status_code, 302)
        self.assert_trail(self.penalty, self.other, before)

    def test_admin_add_page_already_paid(self):
        before = timezone.now()
        response = self.client.post(reverse('admin:member_loanpenalty_add'), {
            'loan': self.loan.pk, 'amount': '5000', 'penalty_date': self.today.isoformat(), 'reason': 'x',
            'is_paid': 'on', 'paid_date': '',
        })
        self.assertEqual(response.status_code, 302)
        self.assert_trail(LoanPenalty.objects.exclude(pk=self.penalty.pk).get(), self.admin, before)

    def test_admin_inline_on_loan_page(self):
        url = reverse('admin:member_loan_change', args=[self.loan.pk])
        data = {
            'jaminan': self.jaminan.pk, 'loan_date': self.loan.loan_date.isoformat(),
            'payments-TOTAL_FORMS': '0', 'payments-INITIAL_FORMS': '0',
            'penalties-TOTAL_FORMS': '1', 'penalties-INITIAL_FORMS': '1',
            'penalties-0-id': self.penalty.pk, 'penalties-0-loan': self.loan.pk,
            'penalties-0-amount': '15000', 'penalties-0-penalty_date': self.today.isoformat(),
            'penalties-0-reason': 'Telat', 'penalties-0-is_paid': 'on', 'penalties-0-paid_date': '',
        }
        before = timezone.now()
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302, getattr(response, 'context_data', None))
        self.assert_trail(self.penalty, self.admin, before)

    def test_api_patch(self):
        before = timezone.now()
        response = self.api(self.other).patch(
            f'/api/denda-pinjaman/{self.penalty.pk}/',
            {'is_paid': True, 'paid_by': self.admin.pk, 'paid_at': '2000-01-01T00:00:00Z'}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assert_trail(self.penalty, self.other, before)
        self.assertEqual(response.data['paid_by'], self.other.get_username())
        self.assertIsNotNone(response.data['paid_at'])

    def test_api_create_already_paid(self):
        before = timezone.now()
        response = self.api(self.other).post('/api/denda-pinjaman/', {
            'loan': self.loan.pk, 'amount': '5000', 'reason': 'x', 'is_paid': True,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assert_trail(LoanPenalty.objects.get(pk=response.data['id']), self.other, before)

    def test_trail_cannot_change_after_payment(self):
        self.pay()
        original = self.trail()
        self.penalty.paid_by = self.admin
        self.penalty.paid_at = timezone.now() - timedelta(days=3)
        self.penalty.paid_date = None  # simpan ulang dari objek lama
        self.penalty.save()
        self.assertEqual(self.trail(), original)
        self.api(self.admin).patch(f'/api/denda-pinjaman/{self.penalty.pk}/', {'is_paid': True}, format='json')
        self.client.post(reverse('admin:member_loanpenalty_change', args=[self.penalty.pk]), {
            'is_paid': 'on', 'paid_date': original[2].isoformat(),
        })
        self.assertEqual(self.trail(), original)

    def test_old_paid_data_stays_empty(self):
        LoanPenalty.objects.filter(pk=self.penalty.pk).update(is_paid=True, paid_date=self.today)
        self.api(self.admin).patch(f'/api/denda-pinjaman/{self.penalty.pk}/', {'is_paid': True}, format='json')
        self.assertEqual(self.trail(), (None, None, self.today))
        row = next(r for r in self.client.get('/kasir/').context['activity']['rows'] if r['kind'] == 'Denda')
        self.assertEqual((row['time'], row['officer']), (None, ''))

    def test_today_list_shows_time_and_officer(self):
        self.pay()
        at = timezone.make_aware(datetime.combine(self.today, datetime.min.time()).replace(hour=9, minute=41))
        LoanPenalty.objects.filter(pk=self.penalty.pk).update(paid_at=at)
        self.assertContains(self.client.get('/kasir/'), 'Denda · 09:41 · Sri Wahyuni')

    def test_today_list_hides_time_from_another_day(self):
        self.pay()
        LoanPenalty.objects.filter(pk=self.penalty.pk).update(paid_at=timezone.now() - timedelta(days=2))
        row = next(r for r in self.client.get('/kasir/').context['activity']['rows'] if r['kind'] == 'Denda')
        self.assertEqual((row['time'], row['officer']), (None, 'Sri Wahyuni'))

    def test_today_list_shows_officer_of_other_transactions(self):
        self.client.force_login(self.other)
        self.other.user_permissions.add(*self.user_with('add_loanpayment', 'view_loanpayment').user_permissions.all())
        self.submit('angsuran', {'loan': str(self.loan.pk), 'amount': '120.000', 'notes': ''})
        rows = self.client.get('/kasir/').context['activity']['rows']
        self.assertEqual([r['officer'] for r in rows if r['kind'] == 'Angsuran'], ['Sri Wahyuni'])
