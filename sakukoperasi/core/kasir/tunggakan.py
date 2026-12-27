"""
Daftar tunggakan untuk menagih. Hanya membaca; angkanya dari `data.assess` (pinjaman) dan
`member_savings.mandatory_arrears` (simpanan wajib), sama dengan halaman anggota.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.db.models import Max, OuterRef, Q, Subquery
from django.utils import timezone

from ..member_savings import mandatory_arrears
from ..models import Loan, LoanPayment, Member, add_months
from .data import ZERO, assess

TABS = {'semua': 'Semua', 'mingguan': 'Mingguan', 'bulanan': 'Bulanan', 'wajib': 'Simpanan wajib'}
LOAN_TABS = {
    'semua': (Loan.LoanType.WEEKLY, Loan.LoanType.MONTHLY),
    'mingguan': (Loan.LoanType.WEEKLY,),
    'bulanan': (Loan.LoanType.MONTHLY,),
}
SORTS = {'terbesar': 'Tunggakan terbesar', 'terlama': 'Tunggakan terlama'}
# (kode, judul, batas bulan sejak jatuh tempo terlama); yang paling lama telat tampil lebih dulu.
AGES = (
    ('lebih-1-tahun', 'Lebih dari 1 tahun', None),
    ('3-12-bulan', '3–12 bulan', 12),
    ('1-3-bulan', '1–3 bulan', 3),
    ('sampai-1-bulan', 'Sampai 1 bulan', 1),
)
SAVINGS_GROUP = ('simpanan-wajib', 'Simpanan wajib')


@dataclass
class Row:
    member: Member
    number: str
    arrears: Decimal
    oldest_due: date
    last_paid: date | None  # None: belum ada pembayaran, atau hanya saldo awal impor (`undated_only`)
    remaining: Decimal | None = None  # None: tidak berlaku (simpanan wajib)
    penalties: Decimal | None = None
    undated_only: bool = False


def age_group(oldest_due, today):
    """Kelompok lama telat menurut bulan kalender, mis. jatuh tempo 15 Jan masih "sampai 1 bulan" pada 15 Feb."""
    for code, _, months in reversed(AGES):
        if months is None or today <= add_months(oldest_due, months):
            return code


def _member_match(query, prefix=''):
    return Q(**{f'{prefix}name__icontains': query}) | Q(**{f'{prefix}address__icontains': query})


def loan_rows(types, query, today):
    last_paid = LoanPayment.objects.filter(loan=OuterRef('pk'), undated=False).values('loan').annotate(last=Max('payment_date'))
    loans = (
        Loan.objects.with_totals()
        .filter(loan_type__in=types)
        .exclude(status=Loan.LoanStatus.LUNAS)
        .annotate(last_paid=Subquery(last_paid.values('last')[:1]))
        .select_related('member')
    )
    if query:
        loans = loans.filter(_member_match(query, 'member__'))
    return [
        Row(loan.member, loan.full_label, loan.arrears, loan.next_due, loan.last_paid, loan.remaining,
            loan.unpaid_penalties, undated_only=loan.last_paid is None and loan.total_paid > 0)
        for loan in (assess(loan, today) for loan in loans) if loan.arrears
    ]


def savings_rows(query, today):
    members = _member_match(query, 'member_account__member__') if query else Q()
    return [
        Row(savings.member_account.member, savings.account_number, savings.arrears, savings.oldest_due, savings.last_paid)
        for savings in mandatory_arrears(today, members)
    ]


def _group(code, title, rows):
    return {
        'code': code, 'title': title, 'rows': rows, 'is_savings': code == SAVINGS_GROUP[0],
        'people': len({row.member.pk for row in rows}),
        'total': sum((row.arrears for row in rows), ZERO),
    }


def overview(tab, query='', sort='terbesar', include_savings=True, today=None):
    today = today or timezone.localdate()
    query = query.strip()

    def ordered(rows):
        if sort == 'terlama':
            return sorted(rows, key=lambda row: (row.oldest_due, -row.arrears, row.member.name))
        return sorted(rows, key=lambda row: (-row.arrears, row.oldest_due, row.member.name))

    groups, rows = [], []
    if tab in LOAN_TABS:
        rows = ordered(loan_rows(LOAN_TABS[tab], query, today))
        by_age = {code: [] for code, _, _ in AGES}
        for row in rows:
            by_age[age_group(row.oldest_due, today)].append(row)
        groups = [_group(code, title, by_age[code]) for code, title, _ in AGES]
    if tab in ('semua', 'wajib') and include_savings:
        savings = ordered(savings_rows(query, today))
        groups.append(_group(*SAVINGS_GROUP, savings))
        rows = rows + savings
    return {'groups': groups, 'all': _group('', 'Jumlah', rows)}
