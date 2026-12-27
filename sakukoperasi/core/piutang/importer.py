"""Menulis rencana impor ke database lewat model yang ada (satu transaksi, semua-atau-tidak-sama-sekali)."""

import csv
from io import StringIO
from decimal import Decimal
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import transaction
from django.utils import timezone

from core.models import Jaminan, Loan, LoanPayment, Member, Savings, Tanggungan, TanggunganPayment

from . import anggota
from .plan import Items, build_plan
from .reader import normalize_text, read_sheet

MEMBER_PREFIX = 'IMP-'


class ImportBlocked(Exception):
    def __init__(self, plan):
        self.plan, self.items = plan, plan.unresolved
        super().__init__(f'{len(self.items)} item tinjauan belum diputuskan atau tidak valid.')


class ImportRejected(Exception):
    """Berkas terbaca salah (mis. kolom tertukar); keputusan tinjauan tidak bisa melewatinya."""

    def __init__(self, plan):
        self.plan, self.blockers = plan, plan.blockers
        super().__init__(f'berkas tidak terbaca dengan benar ({len(self.blockers)} masalah).')


class _Rollback(Exception):
    pass


class ImportFailed(Exception):
    pass


def _record_outcome(plan):
    """Status & sisa akhir tiap pinjaman, dibaca sebelum transaksi dibatalkan (dry-run)."""
    loans = {loan.key: loan for member in plan.members for loan in member.loans}
    for loan in Loan.objects.filter(legacy_contract_no__in=list(loans)).with_totals():
        plan_loan = loans[loan.legacy_contract_no]
        plan_loan.final_status, plan_loan.final_remaining = loan.status, loan.remaining


def load_decisions(path):
    """CSV hasil dry-run yang sudah diisi: kolom `kunci` dan `keputusan`."""
    decisions = {}
    with open(path, newline='', encoding='utf-8-sig') as handle:
        for row in csv.DictReader(handle):
            if (row.get('keputusan') or '').strip():
                decisions[row['kunci']] = row['keputusan'].strip()
    return decisions


def existing_keys():
    # Hanya hasil impor (tanpa tarif). Nomor yang sudah dipakai pinjaman dari kasir bukan "sudah diimpor":
    # penulisannya ditolak aturan nomor unik, bukan dilewati diam-diam.
    return dict(
        Loan.objects.filter(loan_rate_table__isnull=True).exclude(legacy_contract_no='').values_list('legacy_contract_no', 'member_id')
    )


def make_plan(path, decisions=None, accept_suggestions=False, today=None):
    sheet = read_sheet(path)
    plan = build_plan(sheet, existing_keys(), decisions, today or timezone.localdate(), accept_suggestions)
    if any(member.member_id is None for member in plan.members) and (
        anggota.imported_before('weekly') or Savings.objects.filter(account_number__startswith='SJ-').exists()
    ):
        # Impor bulanan tidak menawarkan hubungan ke anggota yang sudah ada, jadi harus yang pertama.
        items = Items(decisions or {}, accept_suggestions)
        items.add('urutan-impor', 'urutan', [], '',
                  'Impor mingguan atau tabungan sudah masuk lebih dulu, sedangkan impor ini masih membuat anggota baru. '
                  'Orang yang sama bisa menjadi dua anggota.', '', True, r'lanjut')
        plan.items += items.all
        plan.unresolved += items.unresolved()
    known = set(Tanggungan.objects.exclude(import_key='').values_list('import_key', flat=True))
    for tanggungan in plan.tanggungan:
        tanggungan.existing = _tanggungan_key(tanggungan) in known
    return plan


def _jaminan_kind(text):
    lowered = text.lower()
    if 'bpkb' in lowered:
        return Jaminan.JenisPenjamin.BPKB
    if any(word in lowered for word in ('tanah', 'sertifikat', 'shm', 'akta')):
        return Jaminan.JenisPenjamin.SURAT_TANAH
    return Jaminan.JenisPenjamin.LAINNYA


def new_member(name, address, **fields):
    """Anggota baru hasil impor (ID IMP-nnnn). Akun simpanan pokok/wajib sengaja tidak dibuat."""
    member = Member(id_member=f'{MEMBER_PREFIX}{_next_member_code() + 1:04d}', name=name[:255], address=address or '-',
                    phone_number='', **fields)
    member.save()
    return member


def _next_member_code():
    last = 0
    for code in Member.objects.filter(id_member__startswith=MEMBER_PREFIX).values_list('id_member', flat=True):
        suffix = code[len(MEMBER_PREFIX):]
        if suffix.isdigit():
            last = max(last, int(suffix))
    return last


def write_plan(plan):
    """Tulis anggota, pinjaman, dan pembayaran. Panggil di dalam transaction.atomic()."""
    counter = _next_member_code()
    created = {'members': 0, 'loans': 0, 'payments': 0, 'jaminan': 0, 'tanggungan': 0}
    for member_plan in plan.members:
        if member_plan.member_id:
            member = Member.objects.get(pk=member_plan.member_id)
        else:
            counter += 1
            member = Member(
                id_member=f'{MEMBER_PREFIX}{counter:04d}', name=member_plan.name[:255],
                address=member_plan.address or '-', phone_number='',
            )
            member.save()
            created['members'] += 1
        for loan_plan in member_plan.loans:
            _write_loan(member, loan_plan, created)
    for tanggungan_plan in plan.tanggungan:
        if not tanggungan_plan.existing:
            _write_tanggungan(tanggungan_plan, created)
    return created


def _tanggungan_key(plan):
    return f'bulanan-{plan.key}'


def _write_tanggungan(plan, created):
    # Tidak ditautkan ke anggota: nama yang sama belum tentu orang yang sama. Admin bisa memilihnya nanti.
    tanggungan = Tanggungan(
        name=plan.row.name[:255], date=plan.loan_date, initial_amount=plan.principal, notes=plan.notes,
        import_key=_tanggungan_key(plan),
    )
    tanggungan.save()
    created['tanggungan'] += 1
    for payment in plan.payments:
        TanggunganPayment(
            tanggungan=tanggungan, amount=payment.amount, payment_date=payment.date, notes=payment.note,
        ).save()


def _write_moved(member, loan_plan, created):
    """Sisa pinjaman lama yang diputuskan "tetap-ditagih"."""
    if loan_plan.moved_amount:
        Tanggungan(
            member=member, date=loan_plan.moved_on, initial_amount=loan_plan.moved_amount,
            notes=f'Sisa pinjaman lama, nomor kontrak {loan_plan.key}', import_key=f'kontrak-{loan_plan.key}',
        ).save()
        created['tanggungan'] += 1


def write_payments(loan, loan_plan, created):
    for payment in loan_plan.payments:
        LoanPayment(
            loan=loan, amount=payment.amount, payment_date=payment.date, notes=payment.note,
            undated=payment.undated or payment.closing,
        ).save()
        created['payments'] += 1


def _write_loan(member, loan_plan, created):
    row = loan_plan.row
    notes = loan_plan.notes
    if normalize_text(row.name) != normalize_text(member.name):  # digabung: anggota memakai nama kontrak terbaru
        notes = '; '.join(filter(None, (notes, anggota.EXCEL_NAME + row.name)))
    jaminan = None
    if row.collateral:
        jaminan = Jaminan.objects.create(
            member=member, jenis_penjamin=_jaminan_kind(row.collateral),
            keterangan=' '.join(part for part in (row.collateral, row.collateral_detail) if part),
        )
        created['jaminan'] += 1
    last = Loan.objects.filter(member=member, loan_type=Loan.LoanType.MONTHLY).order_by('-sequence').first()
    loan = Loan(
        member=member, loan_type=Loan.LoanType.MONTHLY, loan_number=member.id_month,
        sequence=(last.sequence if last else 0) + 1, jaminan=jaminan, loan_date=loan_plan.loan_date,
        installment_amount=loan_plan.installment, installment_duration=loan_plan.tenor,
        total_due=loan_plan.total_due, loan_amount=loan_plan.principal, admin_fee=Decimal('0'), disbursed_amount=loan_plan.principal,
        legacy_contract_no=loan_plan.key, notes=notes,
    )
    try:
        loan.save()  # full_clean(): aturan yang sama dengan input biasa, kecuali tarif & jaminan wajib
    except ValidationError as exc:
        raise ValidationError(f'Kontrak {loan_plan.key} (baris {row.excel_row}): {"; ".join(exc.messages)}') from exc
    created['loans'] += 1
    _write_moved(member, loan_plan, created)
    write_payments(loan, loan_plan, created)


def execute(plan, commit, backup, write, finish=None):
    """
    Jalankan `write(plan)` lalu `finish(plan)` dalam satu transaksi; mengembalikan (plan, jumlah yang ditulis).

    Dry-run: menjalankan penulisan sungguhan di dalam transaksi lalu membatalkannya, sehingga laporan memuat
    hasil nyata (termasuk penolakan dari aturan model). Commit: backup dulu, lalu satu transaksi.
    """
    if commit and plan.blockers:
        raise ImportRejected(plan)
    if commit and plan.unresolved:
        raise ImportBlocked(plan)
    if commit and backup:
        backup()
    outcome = {'counts': None, 'error': ''}
    try:
        with transaction.atomic():
            try:
                outcome['counts'] = write(plan)
            except ValidationError as exc:
                outcome['error'] = '; '.join(exc.messages)
                raise _Rollback from exc
            if finish:
                finish(plan)
            if not commit:
                raise _Rollback
    except _Rollback:
        pass
    if outcome['error']:
        raise ImportFailed(f'Impor dibatalkan, tidak ada data yang masuk: {outcome["error"]}')
    return plan, outcome['counts']


def require_total(commit, expected):
    if commit and expected is None:
        raise ImportFailed('Commit wajib menyertakan --total-harapan (total menurut Excel).')


def finish_loans(plan):
    call_command('refresh_loan_status', stdout=StringIO())
    _record_outcome(plan)


def run(path, commit, decisions=None, accept_suggestions=False, backup=None):
    return execute(make_plan(path, decisions, accept_suggestions), commit, backup, write_plan, finish_loans)


def output_dir(base):
    folder = Path(base)
    folder.mkdir(parents=True, exist_ok=True)
    return folder
