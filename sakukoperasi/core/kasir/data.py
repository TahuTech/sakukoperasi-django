"""
Data untuk halaman kasir. Hanya membaca: seluruh angka berasal dari model & fungsi yang sudah ada
(sisa, status, tunggakan), tidak ada aturan bisnis baru di sini.
"""

from decimal import Decimal

from django.db.models import Q, Sum
from django.utils import timezone

from ..member_savings import summary
from ..models import Loan, LoanPayment, LoanPenalty, Member, Savings, SavingsProduct, SavingsTransaction

ZERO = Decimal('0')
SEARCH_LIMIT = 10


def search_members(query):
    query = query.strip()
    if not query:
        return []
    match = Q(name__icontains=query) | Q(id_member__icontains=query)
    if query.isdigit():
        match |= Q(id_week=query.zfill(3))
    # Nomor kontrak, termasuk pinjaman yang sudah lunas ("1237 A" sama dengan "1237A").
    contract = ''.join(query.split()).upper()
    match |= Q(loans__legacy_contract_no=contract)
    members = list(Member.objects.filter(match).distinct().order_by('-is_active', 'name', 'id_member')[:SEARCH_LIMIT])
    owners = set(Loan.objects.filter(legacy_contract_no=contract).values_list('member_id', flat=True))
    add_contracts(members)
    for member in members:
        if member.pk in owners:
            member.contract = contract  # yang dicari, walau bukan pinjaman terbarunya
    return members


def add_contracts(members):
    """Isi `contract`: nomor kontrak pinjaman bulanan yang masih berjalan, atau yang terakhir."""
    loans = (
        Loan.objects.filter(member__in=members, loan_type=Loan.LoanType.MONTHLY).exclude(legacy_contract_no='')
        .order_by('sequence').values_list('member_id', 'status', 'legacy_contract_no')
    )
    latest, running = {}, {}
    for member_id, status, number in loans:
        latest[member_id] = number
        if status != Loan.LoanStatus.LUNAS:
            running[member_id] = number
    for member in members:
        member.contract = running.get(member.pk) or latest.get(member.pk, '')


def assess(loan, today):
    """
    Jatuh tempo terlama yang belum dibayar (`next_due`) dan tunggakan angsuran satu pinjaman.
    Dipakai halaman anggota dan daftar tunggakan; `loan` sebaiknya dari `with_totals()`.
    """
    loan.next_due = loan.next_due_date()
    loan.arrears = loan.arrears_on(today)
    return loan


def open_loans(member, today=None):
    """Pinjaman belum lunas beserta jatuh tempo, tunggakan angsuran, dan denda belum dibayar."""
    today = today or timezone.localdate()
    loans = list(
        Loan.objects.with_totals()
        .filter(member=member)
        .exclude(status=Loan.LoanStatus.LUNAS)
        .order_by('loan_type')
    )
    for loan in loans:
        assess(loan, today)
        # Status tersimpan diperbarui harian; dihitung ulang (tanpa disimpan) agar tampilan selalu benar.
        loan.is_late = loan.compute_status(today) == Loan.LoanStatus.TELAT
        loan.default_payment = min(loan.installment_amount, loan.remaining)
        loan.penalty_list = list(loan.penalties.filter(is_paid=False).order_by('penalty_date'))
    return loans


def savings_account(member):
    """Akun simpanan pokok & wajib, atau None bila belum dibuatkan."""
    return getattr(member, 'akun_simpanan', None)


def mandatory_summary(member):
    """Ringkasan pokok & wajib dari `member_savings.summary`, plus totalnya; None bila tanpa akun."""
    account = savings_account(member)
    if account is None:
        return None
    info = summary(account)
    return {
        'account': account,
        'pokok': info.get(SavingsProduct.PRINCIPAL),
        'wajib': info.get(SavingsProduct.MANDATORY),
        'saldo': sum((row['saldo'] for row in info.values()), ZERO),
        'tunggakan': sum((row['tunggakan'] for row in info.values()), ZERO),
        'tagihan_bulan_ini': sum((row['tagihan_bulan_ini'] for row in info.values()), ZERO),
    }


def voluntary_accounts(member):
    accounts = list(
        Savings.objects.filter(nasabah__member=member, member_account__isnull=True, is_active=True)
        .select_related('product', 'nasabah__member')
        .order_by('account_number')
    )
    for account in accounts:
        account.available = max(account.balance - account.product.min_balance, ZERO)
    return accounts


def today_activity(user, today=None):
    """
    Uang masuk & keluar tunai hari ini, hanya dari data yang boleh dilihat user.
    Bunga simpanan tidak dihitung (bukan uang tunai).
    """
    today = today or timezone.localdate()
    rows = []

    def add(kind, member_name, amount, incoming, time=None, officer=None):
        rows.append({
            'kind': kind, 'name': member_name, 'amount': amount, 'incoming': incoming, 'time': time,
            'officer': (officer.get_full_name() or officer.get_username()) if officer else '',
        })

    if user.has_perm('member.view_loanpayment'):
        for payment in LoanPayment.objects.filter(payment_date=today).select_related('loan__member', 'recorded_by'):
            add('Angsuran', payment.loan.member.name, payment.amount, True, payment.created_at, payment.recorded_by)

    if user.has_perm('member.view_savingstransaction'):
        transactions = (
            SavingsTransaction.objects.filter(transaction_date=today)
            .exclude(transaction_type=SavingsTransaction.TransactionType.INTEREST)
            .select_related('savings__nasabah', 'savings__product', 'recorded_by')
        )
        for tx in transactions:
            incoming = tx.transaction_type == SavingsTransaction.TransactionType.DEPOSIT
            label = f"{'Setor' if incoming else 'Tarik'} {tx.savings.product.name.lower()}"
            add(label, tx.savings.nasabah.name, tx.amount, incoming, tx.created_at, tx.recorded_by)

    if user.has_perm('member.view_loan'):
        for loan in Loan.objects.filter(loan_date=today).select_related('member'):
            add('Pencairan pinjaman', loan.member.name, loan.disbursed_amount, False, loan.created_at)

    if user.has_perm('member.view_loanpenalty'):
        paid = LoanPenalty.objects.filter(is_paid=True, paid_date=today).select_related('loan__member', 'paid_by')
        for penalty in paid:
            # Data lama tidak punya jam; tanggal bayar yang dikoreksi di admin juga tidak cocok dengan jamnya.
            paid_at = penalty.paid_at
            if paid_at and timezone.localdate(paid_at) != penalty.paid_date:
                paid_at = None
            add('Denda', penalty.loan.member.name, penalty.amount, True, paid_at, penalty.paid_by)

    complete = user.has_perms([
        'member.view_loanpayment', 'member.view_savingstransaction', 'member.view_loan', 'member.view_loanpenalty',
    ])
    rows.sort(key=lambda row: (row['time'] is not None, row['time'] or 0), reverse=True)
    return {
        'rows': rows,
        'complete': complete,
        'money_in': sum((row['amount'] for row in rows if row['incoming']), ZERO),
        'money_out': sum((row['amount'] for row in rows if not row['incoming']), ZERO),
    }


def paid_today(loan, amount):
    """True bila nominal yang sama untuk pinjaman ini sudah dicatat hari ini."""
    return LoanPayment.objects.filter(loan=loan, amount=amount, payment_date=timezone.localdate()).exists()


def transaction_today(savings, transaction_type, amount):
    return SavingsTransaction.objects.filter(
        savings=savings, transaction_type=transaction_type, amount=amount, transaction_date=timezone.localdate(),
    ).exists()


def unpaid_penalties(member):
    return list(
        LoanPenalty.objects.filter(loan__member=member, is_paid=False)
        .select_related('loan')
        .order_by('penalty_date', 'pk')
    )


def total_unpaid_penalties(member):
    return LoanPenalty.objects.filter(loan__member=member, is_paid=False).aggregate(total=Sum('amount'))['total'] or ZERO
