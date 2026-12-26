"""
Impor buku piutang mingguan (Sheet1). Kolom A = id_week anggota; satu orang bisa punya beberapa baris pinjaman.

Memakai aturan yang sama dengan impor bulanan: yang tidak pasti TIDAK ditebak, melainkan menjadi item tinjauan.
Pengenal pinjaman (untuk pengulangan yang aman): M<id_week>-<tanggal pinjam>, disimpan di `legacy_contract_no`.
"""

import difflib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import Loan, LoanPayment, Member

from . import anggota, importer
from .dates import parse_date_text
from .plan import ZERO, Items, LoanPlan, MemberPlan, PaymentPlan, Plan, _money, _resolve_overlap, apply_payments, check_total
from .reader import PaymentCell, SheetError, _decimal, _text, normalize_text, parse_comment

SHEET = 'Sheet1'
INSTALLMENTS = 10
FEE = Decimal('0.1')
MAX_LOAN = Decimal('2000000')
SIMILAR = 0.7
LAST_COLUMN = 17
# Tanpa beda-orang: di buku mingguan orang dibedakan lewat id_week di kolom A.
OVERLAP = 'tetap-ditagih|tutup-lama|lewati-lama'
DATE = r'\d{4}-\d{2}-\d{2}'


@dataclass
class Row:
    excel_row: int
    raw_no: str
    number: int | None  # id_week; None bila bukan angka 1-999
    name: str
    name_norm: str
    address: str
    loan_date: date | None
    loan_date_text: str
    principal: Decimal | None
    principal_text: str
    fee: Decimal | None
    remaining: Decimal | None  # kolom "Sisa Pembayaran"
    payments: list = field(default_factory=list)
    odd_cells: list = field(default_factory=list)  # sel angsuran yang bukan angka

    @property
    def calculated(self):
        """Pinjaman - jumlah angsuran menurut Excel; None bila nominal kosong."""
        if self.principal is None:
            return None
        return self.principal - sum((cell.amount for cell in self.payments), ZERO)


def read_sheet(path):
    import openpyxl

    try:
        workbook = openpyxl.load_workbook(path, data_only=True)
    except Exception as exc:  # noqa: BLE001 - berkas rusak/bukan xlsx: laporkan apa adanya
        raise SheetError(f'Berkas Excel tidak bisa dibuka: {exc}') from exc
    if SHEET not in workbook.sheetnames:
        raise SheetError(f'Sheet "{SHEET}" tidak ada. Sheet yang ada: {", ".join(workbook.sheetnames)}.')
    ws = workbook[SHEET]
    header = {column: _text(ws.cell(1, column).value).lower() for column in (1, 4, 5, 7, 16)}
    if header != {1: 'no', 4: 'nama', 5: 'pinjam', 7: 'p1', 16: 'p10'}:
        raise SheetError('Baris 1 bukan header yang dikenal (A "no", D "nama", E "pinjam", G-P "P1"-"P10").')

    rows, blank = [], 0
    for number in range(2, ws.max_row + 1):
        cells = [ws.cell(number, column).value for column in range(1, LAST_COLUMN + 1)]
        # Baris cadangan hanya berisi alamat/tanggal dan rumus bernilai 0.
        if not any(_text(cells[i]) for i in (0, 3, 4, *range(6, 16))):
            blank += 1
            continue
        rows.append(_read_row(ws, number, cells))
    return rows, blank


def _read_row(ws, excel_row, cells):
    raw_no, raw_date = _text(cells[0]), cells[1]
    number = int(raw_no) if re.fullmatch(r'\d{1,3}', raw_no) and int(raw_no) else None
    loan_date, loan_date_text = None, ''
    if isinstance(raw_date, datetime):
        loan_date = raw_date.date()
    elif isinstance(raw_date, date):
        loan_date = raw_date
    elif _text(raw_date):
        loan_date_text = _text(raw_date)
        loan_date = parse_date_text(loan_date_text)
    payments, odd = [], []
    for column in range(1, INSTALLMENTS + 1):
        value, comment = cells[5 + column], ws.cell(excel_row, 6 + column).comment
        amount = _decimal(value)
        if amount is not None and amount > 0:
            payments.append(PaymentCell(column, amount, parse_comment(comment.text if comment else '')))
        elif _text(value) and amount != 0:
            odd.append(f'P{column} "{_text(value)}"')
    name = _text(cells[3])
    return Row(
        excel_row=excel_row, raw_no=raw_no, number=number, name=name, name_norm=normalize_text(name),
        address=_text(cells[2]), loan_date=loan_date, loan_date_text=loan_date_text, principal=_decimal(cells[4]),
        principal_text=_text(cells[4]), fee=_decimal(cells[5]), remaining=_decimal(cells[16]),
        payments=payments, odd_cells=odd,
    )


# --- rencana ---------------------------------------------------------------------------------------------

def _reject(items, message):
    items.all[-1].error = message


def _date_choice(items, choice, today, earliest=None):
    """Tanggal dari keputusan; keputusan yang bukan tanggal nyata/masuk akal ditolak, bukan diabaikan."""
    if not re.fullmatch(DATE, choice):
        return None
    try:
        chosen = date.fromisoformat(choice)
    except ValueError:
        chosen = None
    if chosen is None or chosen > today or (earliest and chosen < earliest):
        _reject(items, f'Tanggal keputusan "{choice}" tidak valid.')
        return None
    return chosen


def build_plan(rows, blank, existing_keys, members, decisions, today, accept_suggestions=False,
               expected=None):
    items = Items(decisions or {}, accept_suggestions)
    anggota.check_order(items, 'monthly')
    loans, numbers = [], {}
    for row in rows:
        loan = LoanPlan(row=row, key='', tenor=INSTALLMENTS, principal=row.principal or ZERO)
        number = _check_row(loan, items, today)
        loans.append(loan)
        if not loan.skip_reason:
            numbers.setdefault(number, []).append(loan)

    numbers = _split_names(numbers, items)
    plans, used = [], set()
    for number, group in sorted(numbers.items()):
        group.sort(key=lambda loan: (loan.loan_date, loan.row.excel_row))
        seen = Counter()
        for loan in group:
            key = f'M{number:03d}-{loan.loan_date:%Y%m%d}'
            seen[key] += 1
            loan.key = key if seen[key] == 1 else f'{key}-{seen[key]}'
            loan.existing = loan.key in existing_keys
        known = {existing_keys[loan.key] for loan in group if loan.existing}
        target, displaced, skip = _find_member(number, group, known, members, used, items)
        if skip:
            for loan in group:
                loan.skip_reason = skip
            continue
        if target:
            used.add(target.pk)
        for loan in group:
            if loan.creatable:
                _plan_payments(loan, items, today)
        _resolve_overlap(group, items, 'mingguan', OVERLAP)
        creatable = [loan for loan in group if loan.creatable]
        if creatable:
            latest = group[-1].row
            member = MemberPlan(latest.name, latest.address, creatable, [loan.row.excel_row for loan in group],
                                member_id=target.pk if target else None)
            member.id_week, member.displaced = number, displaced.pk if displaced else None
            plans.append(member)
    check_total(items, 'Sisa pinjaman mingguan di Excel', excel_total(loans), expected)
    return Plan(members=plans, loans=loans, items=items.all, unresolved=items.unresolved(), skipped=[],
                blank_rows=blank, rows_read=len(rows), kind='mingguan', expected=expected)


def excel_total(loans):
    """Sisa yang masih positif di semua baris Excel, termasuk baris yang dilewati, sebelum keputusan diterapkan."""
    return sum((loan.row.calculated for loan in loans if loan.row.calculated and loan.row.calculated > 0), ZERO)


def _check_row(loan, items, today):
    """Periksa satu baris; mengembalikan id_week atau mengisi `skip_reason`."""
    row, number = loan.row, loan.row.number
    if number is None:
        choice = items.add('nomor-janggal', f'nomor:{row.excel_row}', [row], row.name,
                           f'Nomor "{row.raw_no}" bukan id_week yang sah (1-999).', 'lewati', True, r'lewati|\d{1,3}')
        number = int(choice) if choice.isdigit() else 0
        if not number:
            loan.skip_reason = 'Nomor tidak sah'
            return None
    if not row.name_norm:
        items.add('nama-kosong', f'nama:{row.excel_row}', [row], '', 'Nama kosong; baris dilewati.')
        loan.skip_reason = 'Nama kosong'
        return None

    if loan.principal <= 0:
        choice = items.add('nominal-kosong', f'nominal:{row.excel_row}', [row], row.name,
                           f'Nominal pinjaman kosong/tidak terbaca ("{row.principal_text}").', 'lewati', True,
                           r'lewati|\d{4,}')
        if choice == 'lewati':
            loan.skip_reason = 'Nominal pinjaman kosong'
            return None
        loan.principal = Decimal(choice)
    if loan.principal > MAX_LOAN or loan.principal % INSTALLMENTS:
        choice = items.add('pinjaman-janggal', f'janggal:{row.excel_row}', [row], row.name,
                           f'Pinjaman {_money(loan.principal)} melebihi batas {_money(MAX_LOAN)} atau tidak habis '
                           'dibagi 10.', 'lewati', True, r'terima|lewati')
        if choice != 'terima':
            loan.skip_reason = 'Pinjaman janggal dilewati'
            return None
    if row.odd_cells:
        choice = items.add('angsuran-janggal', f'angsuran:{row.excel_row}', [row], row.name,
                           f'Sel angsuran bukan angka: {", ".join(row.odd_cells)}.', 'lewati', True, r'abaikan-sel|lewati')
        if choice != 'abaikan-sel':
            loan.skip_reason = 'Sel angsuran tidak terbaca'
            return None

    loan.loan_date = _loan_date(row, items, today)
    if not loan.loan_date:
        loan.skip_reason = 'Tanggal pinjam tidak pasti'
        return None

    loan.installment = loan.principal / INSTALLMENTS
    loan.total_excel = loan.total_rule = loan.principal
    if row.principal and row.fee is not None and row.fee != row.principal * FEE:
        items.add('bunga-beda', f'bunga:{row.excel_row}', [row], row.name,
                  f'Bunga di Excel {_money(row.fee)}, bukan 10%; yang dipakai {_money(loan.principal * FEE)}.')
    remaining = loan.principal - sum((cell.amount for cell in row.payments), ZERO)
    if row.remaining is not None and row.remaining != remaining:
        items.add('sisa-beda', f'sisa:{row.excel_row}', [row], row.name,
                  f'Sisa di Excel {_money(row.remaining)}, hasil hitung {_money(remaining)}; yang dipakai hasil hitung.')
    return number


def _loan_date(row, items, today):
    dated = [cell.comment.when for cell in row.payments if cell.comment.kind == 'date']
    before = [when for when in dated if row.loan_date and when < row.loan_date]
    if row.loan_date is None:
        issue = f'Tanggal pinjam tidak terbaca ("{row.loan_date_text}").' if row.loan_date_text else 'Tanggal pinjam kosong.'
    elif row.loan_date > today:
        issue = f'Tanggal pinjam {row.loan_date:%d/%m/%Y} di masa depan.'
    elif len(before) * 2 > len(dated):
        issue = (f'Tanggal pinjam {row.loan_date:%d/%m/%Y} sesudah sebagian besar tanggal bayar ({len(before)} dari '
                 f'{len(dated)}); kemungkinan salah ketik.')
    else:
        return row.loan_date
    if dated:
        issue += f' Bayar pertama yang terbaca {min(dated):%d/%m/%Y}.'
    sisa = _money(row.remaining) if row.remaining is not None else 'tidak terbaca'
    choice = items.add('tanggal-pinjam', f'tglpinjam:{row.excel_row}', [row], row.name,
                       f'{issue} Sisa di Excel {sisa}. Isi tanggal pinjam (TTTT-BB-HH) agar diimpor.', 'lewati', True,
                       rf'lewati|{DATE}')
    return _date_choice(items, choice, today)


def _plan_payments(loan, items, today):
    """Tanggal terbaca: satu per satu. Tidak terbaca/tanpa komentar: dijumlahkan ke satu pembayaran saldo awal."""
    row, undated, dated = loan.row, ZERO, []
    for cell in row.payments:
        comment, pay_date = cell.comment, None
        label = f'P{cell.column} {_money(cell.amount)}'
        if comment.kind == 'date' and loan.loan_date <= comment.when <= today:
            pay_date = comment.when
        elif comment.kind == 'date':
            choice = items.add(
                'tanggal-bayar', f'bayar:{row.excel_row}:p{cell.column}', [row], row.name,
                f'{label}: tanggal bayar {comment.when:%d/%m/%Y} di luar rentang (pinjaman '
                f'{loan.loan_date:%d/%m/%Y} sampai hari ini).', 'saldo-awal', True, rf'saldo-awal|{DATE}')
            pay_date = _date_choice(items, choice, today, loan.loan_date)
        elif comment.kind == 'unclear':
            items.add('tanggal-tak-terbaca', f'takterbaca:{row.excel_row}:p{cell.column}', [row], row.name,
                      f'{label}: komentar "{comment.body}" tidak terbaca sebagai tanggal; masuk saldo awal.')
        if pay_date:
            note = f'Impor Excel P{cell.column}' + (f': {comment.extra}' if comment.extra else '')
            dated.append(PaymentPlan(pay_date, cell.amount, note))
        else:
            undated += cell.amount
        loan.excel_paid += cell.amount
    apply_payments(loan, undated, dated)
    if loan.excess:
        items.add('lebih-bayar', f'lebih:{row.excel_row}', [row], row.name,
                  f'Angsuran di Excel melebihi pinjaman {_money(loan.excess)}; dipotong sampai lunas.')


def _split_names(numbers, items):
    """Nomor sama tetapi nama berbeda: baris dengan nama yang lebih jarang perlu keputusan."""
    result = {number: [] for number in numbers}
    for number, group in numbers.items():
        counts = Counter(loan.row.name_norm for loan in group)
        main = counts.most_common(1)[0][0]
        shown = next(loan.row.name for loan in group if loan.row.name_norm == main)
        for name in counts:
            same = [loan for loan in group if loan.row.name_norm == name]
            if name == main:
                result[number] += same
                continue
            similar = difflib.SequenceMatcher(None, main, name).ratio() >= SIMILAR
            choice = items.add(
                'nomor-sama-nama-beda', f'namabeda:{number}:{name}', [loan.row for loan in same], same[0].row.name,
                f'Nomor {number} dipakai "{shown}" ({counts[main]} baris) dan "{same[0].row.name}" ({len(same)} baris). '
                'gabung = orang yang sama; angka = id_week yang benar untuk baris ini.',
                'gabung' if similar else 'lewati', True, r'gabung|lewati|\d{1,3}')
            if choice == 'gabung':
                result[number] += same
            elif choice.isdigit() and int(choice):
                result.setdefault(int(choice), []).extend(same)
            else:
                for loan in same:
                    loan.skip_reason = f'Nomor {number} juga dipakai "{shown}"'
    return {number: group for number, group in result.items() if group}


def _find_member(number, group, known, members, used, items):
    """(anggota tujuan atau None = baru, anggota yang id_week-nya harus diganti, alasan dilewati)."""
    if known:
        return next(m for m in members if m.pk == min(known)), None, ''
    row = group[-1].row
    names = {loan.row.name for loan in group}
    rows = [loan.row for loan in group]
    holder = next((m for m in members if m.id_week == number), None)
    same_name = holder and normalize_text(holder.name) in {loan.row.name_norm for loan in group}
    if same_name and holder.has_weekly and holder.pk not in used:
        return holder, None, ''  # nomor dan nama cocok dengan peminjam mingguan yang sudah ada

    # Yang sudah punya pinjaman mingguan tidak bisa dihubungkan: nomor pinjamannya mengikuti id_week lama.
    similar = [m for m in anggota.similar_people(names, members) if m.pk not in used]
    target, skipped = anggota.ask(
        items, f'anggota:{number}', rows, row.name, row.address, [m for m in similar if not m.has_weekly],
        [m for m in similar if m.has_weekly], 'sudah punya pinjaman mingguan dengan nomor lain')
    if skipped:
        return None, None, 'Mirip dengan anggota yang sudah punya pinjaman mingguan'
    # Pemilik nomor ini tidak menghalangi bila dia sendiri yang dipilih atau sudah pindah ke nomor lain.
    if holder is None or holder is target or holder.pk in used:
        return target, None, ''

    free = not holder.has_weekly
    if free and holder.id_member.startswith(importer.MEMBER_PREFIX):
        # Nomor otomatis dari impor lain dan belum pernah dipakai meminjam: aman diganti.
        items.add('id-week-diganti', f'idweek:{number}', rows, row.name,
                  f'id_week {number:03d} semula nomor otomatis "{holder.name}" ({holder.id_member}), yang diberi nomor baru.')
        return target, holder, ''
    choice = items.add(
        'id-week-terpakai', f'idweek:{number}', rows, row.name,
        f'id_week {number:03d} di aplikasi milik "{holder.name}" ({holder.id_member}). tukar = {holder.id_member} diberi '
        'id_week baru; gabung = orang yang sama.', 'tukar' if free else 'lewati', True,
        r'tukar|gabung|lewati' if free else r'gabung|lewati')
    if choice == 'gabung':
        return holder, None, ''
    if choice == 'tukar':
        return target, holder, ''
    return None, None, f'id_week {number:03d} dipakai {holder.id_member}'


# --- penulisan -------------------------------------------------------------------------------------------

def _free_numbers(reserved):
    taken = {int(value) for value in Member.objects.values_list('id_week', flat=True)} | reserved
    start = max(taken, default=0) + 1
    yield from (n for n in [*range(start, 1000), *range(1, min(start, 1000))] if n not in taken)
    raise ValidationError('ID mingguan sudah mencapai batas maksimal 999.')


def write_plan(plan):
    """Tulis anggota, pinjaman, dan pembayaran. Panggil di dalam transaction.atomic()."""
    created = {'members': 0, 'loans': 0, 'payments': 0, 'jaminan': 0, 'tanggungan': 0}
    free = _free_numbers({member.id_week for member in plan.members})
    # Kosongkan dulu semua id_week yang akan dipakai, termasuk milik anggota yang berganti nomor.
    moving = {member.displaced for member in plan.members if member.displaced}
    for pk in sorted(moving):
        _set_week(Member.objects.get(pk=pk), next(free))

    counter = importer._next_member_code()
    for member_plan in plan.members:
        if member_plan.member_id:
            member = Member.objects.get(pk=member_plan.member_id)
            if int(member.id_week) != member_plan.id_week:
                _set_week(member, member_plan.id_week)
        else:
            counter += 1
            member = Member(
                id_member=f'{importer.MEMBER_PREFIX}{counter:04d}', id_week=f'{member_plan.id_week:03d}',
                name=member_plan.name[:255], address=member_plan.address or '-', phone_number='',
            )
            member.save()
            created['members'] += 1
        for loan_plan in member_plan.loans:
            _write_loan(member, loan_plan, created)
    return created


def _set_week(member, number):
    member.id_week = f'{number:03d}'
    member.save()


def _write_loan(member, loan_plan, created):
    last = Loan.objects.filter(member=member, loan_type=Loan.LoanType.WEEKLY).order_by('-sequence').first()
    fee = loan_plan.principal * FEE
    loan = Loan(
        member=member, loan_type=Loan.LoanType.WEEKLY, loan_number=member.id_week,
        sequence=(last.sequence if last else 0) + 1, loan_date=loan_plan.loan_date,
        installment_amount=loan_plan.installment, installment_duration=loan_plan.tenor,
        loan_amount=loan_plan.principal, admin_fee=fee, disbursed_amount=loan_plan.principal - fee,
        legacy_contract_no=loan_plan.key,
        notes='; '.join(filter(None, (f'Impor buku mingguan, baris Excel {loan_plan.row.excel_row}', loan_plan.notes))),
    )
    try:
        loan.save()
    except ValidationError as exc:
        raise ValidationError(f'{loan_plan.key} (baris {loan_plan.row.excel_row}): {"; ".join(exc.messages)}') from exc
    created['loans'] += 1
    importer._write_moved(member, loan_plan, created)
    for payment in loan_plan.payments:
        LoanPayment(loan=loan, amount=payment.amount, payment_date=payment.date, notes=payment.note).save()
        created['payments'] += 1


def make_plan(path, decisions=None, accept_suggestions=False, today=None, expected=None):
    rows, blank = read_sheet(path)
    return build_plan(rows, blank, importer.existing_keys(), anggota.load_people(), decisions,
                      today or timezone.localdate(), accept_suggestions, expected)


def run(path, commit, decisions=None, accept_suggestions=False, backup=None, expected=None):
    importer.require_total(commit, expected)
    return importer.execute(make_plan(path, decisions, accept_suggestions, expected=expected), commit, backup, write_plan,
                            importer.finish_loans)


def skipped_lines(plan):
    """Baris yang tidak masuk, dengan sisa tagihannya: uang yang hilang dari catatan bila dibiarkan."""
    skipped = [loan for loan in plan.loans if loan.skip_reason]
    owing = [loan for loan in skipped if loan.row.remaining and loan.row.remaining > 0]
    lines = ['', '== Baris yang tidak diimpor ==',
             f'{len(skipped)} baris; {len(owing)} masih bersisa menurut Excel, total '
             f'{_money(sum((loan.row.remaining for loan in owing), ZERO))}']
    for loan in skipped:
        sisa = _money(loan.row.remaining) if loan.row.remaining is not None else 'tidak terbaca'
        lines.append(f'  baris {loan.row.excel_row} ({loan.row.raw_no or "-"} {loan.row.name}): {loan.skip_reason}; sisa {sisa}')
    return lines
