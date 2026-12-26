"""
Rencana impor: mengubah baris Excel menjadi anggota, pinjaman, dan pembayaran, tanpa menyentuh database.

Hal yang tidak pasti TIDAK ditebak: dicatat sebagai item tinjauan dengan `saran`. Item yang butuh keputusan
harus diputuskan (kolom `keputusan` di CSV) sebelum commit; dry-run tetap jalan memakai saran.
"""

import difflib
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_CEILING, Decimal
from itertools import combinations

from openpyxl.utils import get_column_letter

from .reader import COL_FIRST_PAYMENT, TANGGUNGAN_KEY

MONTHLY_RATE = Decimal('2')  # persen per bulan, flat
BIG_LOAN = Decimal('10000000')
MAX_TENOR = 36
SIMILAR_NAME = 0.86
SAME_ADDRESS = 0.85
RENEWAL_DAYS = 60  # pinjaman baru sedekat ini dengan pelunasan lama: kemungkinan besar orang yang sama
ZERO = Decimal('0')
# Keputusan gabung sebagian: "gabung:1114+1401", beberapa kelompok dipisah koma.
PARTIAL = r'gabung:[0-9A-Z-]+(?:\+[0-9A-Z-]+)+(?:,[0-9A-Z-]+(?:\+[0-9A-Z-]+)+)*'
MERGE_CHOICES = 'gabung|pisah|' + PARTIAL
OVERLAP_CHOICES = 'tetap-ditagih|beda-orang|tutup-lama|lewati-lama'
OPENING_NOTE = 'Saldo awal hasil impor (riwayat tanpa tanggal)'


@dataclass
class Item:
    code: str
    key: str
    rows: list
    contracts: str
    name: str
    issue: str
    suggestion: str
    needs_decision: bool
    allowed: str = ''
    decision: str = ''
    error: str = ''

    @property
    def choices(self):
        """Pilihan untuk dibaca orang (bukan pola regex)."""
        return self.allowed.replace(PARTIAL, 'gabung:nomor+nomor').replace('\\-', '-').replace('|', ' / ')

    @property
    def effective(self):
        return self.decision or self.suggestion

    @property
    def unresolved(self):
        return self.needs_decision and (not self.decision or bool(self.error))


class Items:
    def __init__(self, decisions, accept_suggestions):
        self.decisions, self.accept, self.all = decisions, accept_suggestions, []

    def add(self, code, key, rows, name, issue, suggestion='', needs_decision=False, allowed='', partial_keys=()):
        item = Item(code, key, [r.excel_row for r in rows], ', '.join(r.raw_no for r in rows), name, issue,
                    suggestion, needs_decision, allowed)
        if needs_decision:
            value = self.decisions.get(key, '').strip()
            if value.lower().startswith('gabung:'):
                value = 'gabung:' + re.sub(r'\s+', '', value[len('gabung:'):]).upper()
            if value.lower().startswith('hubungkan:'):
                value = 'hubungkan:' + value[len('hubungkan:'):].strip()
            if value and not re.fullmatch(allowed, value):
                item.error = f'Keputusan "{value}" tidak valid; pilihan: {item.choices}.'
            elif value.startswith('gabung:') and (problem := _partial_problem(value, partial_keys)):
                item.error = f'Keputusan "{value}" tidak valid; {problem}'
            elif value:
                item.decision = value
            elif self.accept:
                item.decision = suggestion
        self.all.append(item)
        return item.effective if not item.error else suggestion

    def unresolved(self):
        return [item for item in self.all if item.unresolved]


def _partial_groups(value):
    return [part.split('+') for part in value[len('gabung:'):].split(',')]


def _partial_problem(value, keys):
    named = [key for part in _partial_groups(value) for key in part]
    unknown = sorted(set(named) - set(keys))
    if unknown:
        return f'nomor {", ".join(unknown)} tidak ada di item ini.'
    return 'ada nomor yang disebut dua kali.' if len(set(named)) < len(named) else ''


@dataclass
class PaymentPlan:
    date: date
    amount: Decimal
    note: str
    undated: bool = False
    closing: bool = False


@dataclass
class LoanPlan:
    row: object
    key: str
    loan_date: date | None = None
    tenor: int | None = None
    principal: Decimal = ZERO
    total_excel: Decimal = ZERO
    total_rule: Decimal = ZERO
    installment: Decimal = ZERO
    notes: str = ''
    payments: list = field(default_factory=list)
    excel_paid: Decimal = ZERO
    excess: Decimal = ZERO
    dust: Decimal = ZERO
    closed_amount: Decimal = ZERO
    moved_amount: Decimal = ZERO  # sisa yang dipindah ke Tanggungan (keputusan tetap-ditagih)
    moved_on: date | None = None
    pending: bool = False  # tumpang tindih yang belum diputuskan; tidak ikut ditulis
    split: bool = False  # keputusan beda-orang: dibuatkan anggota sendiri
    adjusted: Decimal = ZERO  # selisih yang ditutup karena keputusan memakai sisa di Excel
    settled_on: date | None = None  # tanggal pelunasan, hanya bila tanggal bayar terakhir diketahui
    skip_reason: str = ''
    existing: bool = False
    has_opening_balance: bool = False
    final_status: str = ''
    final_remaining: Decimal = ZERO

    @property
    def total_due(self):
        return self.installment * (self.tenor or 0)

    @property
    def paid(self):
        return sum((p.amount for p in self.payments), ZERO)

    @property
    def remaining(self):
        return max(self.total_due - self.paid, ZERO)

    @property
    def creatable(self):
        return not self.skip_reason and not self.existing


@dataclass
class MemberPlan:
    name: str
    address: str
    loans: list
    rows: list
    member_id: int | None = None  # anggota yang sudah ada (impor sebagian sebelumnya)


@dataclass
class Plan:
    members: list
    loans: list  # semua LoanPlan, termasuk yang dilewati atau sudah ada
    items: list
    unresolved: list
    skipped: list  # baris tanpa nomor kontrak (dari pembaca)
    blank_rows: int
    rows_read: int
    blockers: list = field(default_factory=list)  # menolak commit; tidak bisa dilewati dengan keputusan
    swapped_from_row: int | None = None
    kind: str = 'bulanan'
    expected: Decimal | None = None  # target dari --total-harapan (mingguan)
    tanggungan: list = field(default_factory=list)  # LoanPlan satu angsuran tanpa bunga; ditulis ke Tanggungan

    def creatable_loans(self):
        return [loan for member in self.members for loan in member.loans]


class _Groups:
    def __init__(self, ids):
        self.parent = {i: i for i in ids}

    def find(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a, b):
        self.parent[self.find(a)] = self.find(b)


def _money(value):
    return f'Rp {value:,.0f}'.replace(',', '.')


def check_total(items, label, total, expected):
    """Bandingkan dengan target dari pemanggil (`--total-harapan`); None = belum diberikan, tidak diperiksa."""
    if expected is None or total == expected:
        return
    # Tanpa saran: tidak ikut diterima oleh --terima-saran.
    items.add('total-beda', f'total:{total:.0f}:{expected:.0f}', [], '',
              f'{label} {_money(total)} tidak sama dengan target {_money(expected)} (selisih '
              f'{_money(total - expected)}).', '', True, r'terima')


def total_line(total, expected):
    if expected is None:
        return 'Target: belum diberikan (--total-harapan); wajib untuk commit.'
    return f'Target: {_money(expected)} -> ' + (
        'COCOK' if total == expected else f'TIDAK COCOK, selisih {_money(total - expected)}')


def _compatible_address(a, b):
    if not a or not b:
        return a == b
    return a == b or a in b or b in a or difflib.SequenceMatcher(None, a, b).ratio() >= SAME_ADDRESS


def build_plan(sheet, existing_keys, decisions, today, accept_suggestions=False):
    items = Items(decisions or {}, accept_suggestions)
    loan_rows = [row for row in sheet.rows if row.key != TANGGUNGAN_KEY]
    loans = _select_rows(loan_rows, existing_keys, items, today)
    for loan in loans:
        if not loan.skip_reason:
            _plan_payments(loan, items, today)
            _check_remaining(loan, items)
    active = [loan for loan in loans if not loan.skip_reason]
    groups = _group(active, items)
    members = _assemble(groups, items, existing_keys)
    blockers = _village_names(sheet.rows)
    tanggungan = _plan_tanggungan([row for row in sheet.rows if row.key == TANGGUNGAN_KEY], items, today, blockers)
    return Plan(
        members=members, loans=loans, items=items.all, unresolved=items.unresolved(), skipped=sheet.skipped,
        blank_rows=sheet.blank_rows, rows_read=len(sheet.rows), blockers=blockers,
        swapped_from_row=sheet.swapped_from_row, tanggungan=tanggungan,
    )


def _plan_tanggungan(rows, items, today, blockers):
    """Baris nomor 0 → tanggungan. Pembayarannya dibaca dengan aturan yang sama dengan pinjaman."""
    if len(rows) > 1:
        blockers.append(f'Nomor {TANGGUNGAN_KEY} (tanggungan) muncul {len(rows)}x; hanya satu yang dikenali.')
        return []
    plans = []
    for row in rows:
        if not row.principal or row.principal <= 0 or not row.name_norm or row.loan_date is None:
            blockers.append(f'Baris {row.excel_row} (tanggungan): nama, tanggal, atau jumlah kosong.')
            continue
        amount = row.total or row.principal
        plan = LoanPlan(row=row, key=row.key, loan_date=row.loan_date, tenor=1, principal=amount,
                        total_excel=amount, total_rule=amount, installment=amount)
        plan.notes = f'Tanggungan {row.paren_note[:1].lower()}{row.paren_note[1:]}'.strip()
        _plan_payments(plan, items, today)
        _check_remaining(plan, items)
        plans.append(plan)
    return plans


def _village_names(rows):
    """Nama anggota yang sama dengan alamat: tanda kolom nama dan alamat masih tertukar."""
    addresses = {row.address_norm.replace(' ', '') for row in rows} - {''}
    return [
        f'Baris {row.excel_row} (kontrak {row.raw_no}): nama "{row.name}" sama dengan nama desa di kolom alamat.'
        for row in rows if row.name_norm.replace(' ', '') in addresses
    ]


# --- 1. baris → pinjaman ---------------------------------------------------------------------------------

def _select_rows(rows, existing_keys, items, today):
    by_key = {}
    for row in rows:
        by_key.setdefault(row.key, []).append(row)

    keys = {}  # excel_row → kunci simpan
    skip = {}  # excel_row → alasan dilewati
    for key, same in by_key.items():
        if len(same) < 2:
            keys[same[0].excel_row] = key
            continue
        identical = len({(r.name_norm, r.loan_date, r.principal) for r in same}) == 1
        choice = items.add(
            'nomor-ganda', f'ganda:{key}', same, same[0].name,
            f'Nomor kontrak {key} muncul {len(same)}x (baris {", ".join(str(r.excel_row) for r in same)}).',
            'lewati-kedua' if identical else 'beda-kontrak', True, r'beda-kontrak|lewati-kedua|lewati-pertama',
        )
        for index, row in enumerate(same):
            if choice == 'beda-kontrak':
                keys[row.excel_row] = key if index == 0 else f'{key}-{index + 1}'
            elif (choice == 'lewati-kedua' and index) or (choice == 'lewati-pertama' and index < len(same) - 1):
                skip[row.excel_row] = f'Nomor ganda {key} dilewati'
                keys[row.excel_row] = key
            else:
                keys[row.excel_row] = key

    loans = []
    for row in rows:
        loan = LoanPlan(row=row, key=keys[row.excel_row], tenor=row.tenor, loan_date=row.loan_date,
                        principal=row.principal or ZERO)
        loan.skip_reason = skip.get(row.excel_row, '')
        if not loan.skip_reason:
            _check_row(loan, items)
        loan.existing = not loan.skip_reason and loan.key in existing_keys  # existing_keys: kunci → id anggota
        loans.append(loan)
    return loans


def _check_row(loan, items):
    row = loan.row
    if not row.principal or row.principal <= 0:
        loan.skip_reason = 'Pinjaman kosong/0'
        return
    if not row.name_norm:
        choice = items.add('nama-kosong', f'nama:{row.excel_row}', [row], '', 'Nama kosong.', 'lewati', True, r'lewati|.+')
        if choice == 'lewati':
            loan.skip_reason = 'Nama kosong'
            return
        row.name, row.name_norm = choice, re.sub(r'\s+', ' ', choice.lower()).strip()
    if loan.tenor is None:
        choice = items.add('tenor-kosong', f'tenor:{row.excel_row}', [row], row.name,
                           'Tenor kosong atau bukan angka.', 'lewati', True, r'lewati|\d{1,2}')
        if choice == 'lewati' or not int(choice):
            loan.skip_reason = 'Tenor kosong'
            return
        loan.tenor = int(choice)
    if loan.loan_date is None:
        choice = items.add('tanggal-pinjam', f'tglpinjam:{row.excel_row}', [row], row.name,
                           f'Tanggal pinjam tidak terbaca ("{row.loan_date_text}").', 'lewati', True,
                           r'lewati|\d{4}-\d{2}-\d{2}')
        try:
            loan.loan_date = date.fromisoformat(choice)
        except ValueError:
            loan.skip_reason = 'Tanggal pinjam tidak terbaca'
            return
    elif row.loan_date_text:
        items.add('tanggal-teks', f'tgltext:{row.excel_row}', [row], row.name,
                  f'Tanggal pinjam bertipe teks "{row.loan_date_text}" dibaca sebagai {loan.loan_date:%d/%m/%Y}.')
    if loan.principal > BIG_LOAN or loan.tenor > MAX_TENOR:
        choice = items.add('pinjaman-janggal', f'janggal:{row.excel_row}', [row], row.name,
                           f'Pinjaman {_money(loan.principal)} tenor {loan.tenor} bulan tidak lazim.',
                           'lewati', True, r'terima|lewati')
        if choice != 'terima':
            loan.skip_reason = 'Pinjaman janggal dilewati'
            return

    rule_total = loan.principal * (100 + loan.tenor * MONTHLY_RATE) / 100
    loan.total_rule = rule_total
    loan.total_excel = row.total if row.total and row.total > 0 else rule_total
    if row.total_cached_missing:
        items.add('total-hitung', f'totalhitung:{row.excel_row}', [row], row.name,
                  f'Kolom total kosong (rumus belum dihitung); dihitung {_money(rule_total)} dengan rumus 2% flat.')
    elif abs(loan.total_excel - rule_total) > 1:
        items.add('total-beda', f'totalbeda:{row.excel_row}', [row], row.name,
                  f'Total Excel {_money(loan.total_excel)} berbeda dari rumus 2% flat ({_money(rule_total)}); '
                  'memakai total Excel.')
    loan.installment = (loan.total_excel / loan.tenor).to_integral_value(rounding=ROUND_CEILING)

    notes = [row.note] if row.note else []
    if row.paren_note:
        notes.append(f'Keterangan di nama: {row.paren_note}')
    loan.notes = '; '.join(notes)
    if row.fine:
        items.add('denda', f'denda:{row.excel_row}', [row], row.name,
                  f'Denda {_money(row.fine)} di Excel tidak diimpor; input manual bila memang berlaku.')


# --- 2. pembayaran ---------------------------------------------------------------------------------------

def _plan_payments(loan, items, today):
    row = loan.row
    undated, dated = ZERO, []
    for cell in row.payments:
        pay_date, note = None, f'Impor Excel p{cell.column}' + (f': {cell.comment.extra}' if cell.comment.extra else '')
        if cell.comment.kind == 'date' and loan.loan_date <= cell.comment.when <= today:
            pay_date = cell.comment.when
        elif cell.comment.kind != 'none':
            if cell.comment.kind == 'date':
                issue = (f'Tanggal bayar {cell.comment.when:%d/%m/%Y} di luar rentang (pinjaman '
                         f'{loan.loan_date:%d/%m/%Y} sampai hari ini).')
            else:
                issue = f'Komentar tanggal bayar tidak jelas: "{cell.comment.body}".'
            choice = items.add('tanggal-bayar', f'bayar:{row.excel_row}:p{cell.column}', [row], row.name,
                               f'p{cell.column} {_money(cell.amount)}: {issue}', 'saldo-awal', True,
                               r'saldo-awal|\d{4}-\d{2}-\d{2}')
            try:
                chosen = date.fromisoformat(choice)
            except ValueError:
                chosen = None
            if chosen and loan.loan_date <= chosen <= today:
                pay_date = chosen
        if pay_date:
            dated.append(PaymentPlan(pay_date, cell.amount, note))
        else:
            undated += cell.amount
        loan.excel_paid += cell.amount

    if dated and pay_date and loan.excel_paid >= loan.total_excel:  # pay_date: milik angsuran terakhir
        loan.settled_on = max(p.date for p in dated)
    apply_payments(loan, undated, dated)


def apply_payments(loan, undated, dated):
    """Saldo awal + pembayaran bertanggal → pembayaran pinjaman, dipotong sampai total tagihan."""
    sequence = ([PaymentPlan(loan.loan_date, undated, OPENING_NOTE, undated=True)] if undated else [])
    sequence += sorted(dated, key=lambda p: p.date)
    loan.has_opening_balance = bool(undated)

    room = loan.total_due
    for payment in sequence:
        if payment.amount > room:
            loan.excess += payment.amount - max(room, ZERO)
            payment.amount = max(room, ZERO)
        room -= payment.amount
    loan.payments = [p for p in sequence if p.amount > 0]

    # Lunas di Excel, tetapi pembulatan angsuran ke atas menyisakan beberapa rupiah: tutup di pembayaran terakhir.
    if loan.payments and loan.total_excel <= loan.excel_paid and loan.paid < loan.total_due:
        loan.dust = loan.total_due - loan.paid
        loan.payments[-1].amount += loan.dust
        loan.payments[-1].note += f' (+{_money(loan.dust)} pembulatan angsuran)'


def _check_remaining(loan, items):
    """Kolom "sisa pembayaran" yang tidak sama dengan total - jumlah angsuran."""
    row = loan.row
    if not row.remaining_differs:
        return
    issue = (f'Sisa di Excel {_money(row.remaining)}, padahal total {_money(row.total)} - angsuran '
             f'{_money(row.paid)} = {_money(row.calculated)}.')
    if row.remaining_formula:
        used = set(re.findall(r'[A-Z]+', row.remaining_formula.upper()))
        missed = [f'p{cell.column}' for cell in row.payments
                  if get_column_letter(COL_FIRST_PAYMENT + cell.column - 1) not in used]
        issue += ' Rumus Excel melewatkan ' + ', '.join(missed) + '.' if missed else ' Rumus Excel tidak cocok.'
    else:
        issue += ' Sisa diketik manual.'
    # Angka yang diketik manual tidak ditebak (tanpa saran). Sisa Excel yang lebih besar dari hitungan
    # tidak bisa dipakai: itu berarti membuang angsuran yang tercatat.
    lower = row.remaining < loan.remaining
    choice = items.add('sisa-manual', f'sisa:{loan.key}', [row], row.name, issue,
                       'hitung' if row.remaining_formula else '', True, r'hitung|excel' if lower else r'hitung')
    if choice == 'excel':
        loan.adjusted = loan.remaining - max(row.remaining, ZERO)
        loan.payments.append(PaymentPlan(
            max((p.date for p in loan.payments), default=loan.loan_date), loan.adjusted,
            'Penyesuaian saat impor: mengikuti sisa yang diketik di Excel (bukan uang masuk)', closing=True,
        ))


# --- 3. anggota ------------------------------------------------------------------------------------------

def _similar_name(a, b):
    return abs(len(a) - len(b)) <= 3 and difflib.SequenceMatcher(None, a, b).ratio() >= SIMILAR_NAME


def _suggest_renewals(loans, groups, items):
    """
    Nama sama/mirip yang pinjaman barunya mulai berdekatan dengan pelunasan pinjaman lama: disarankan gabung
    walaupun alamatnya berbeda. Mengembalikan pasangan yang diputuskan "pisah" agar tidak ditanyakan lagi.
    """
    refused = []
    ordered = sorted(loans, key=lambda loan: (loan.loan_date, loan.row.excel_row))
    for i, old in enumerate(ordered):
        if not old.settled_on:
            continue
        for new in ordered[i + 1:]:
            days = (new.loan_date - old.settled_on).days
            a, b = old.row, new.row
            if abs(days) > RENEWAL_DAYS or not (a.name_norm == b.name_norm or _similar_name(a.name_norm, b.name_norm)):
                continue
            roots = {groups.find(a.excel_row), groups.find(b.excel_row)}
            if len(roots) == 1 or _is_refused(roots, refused, groups):
                continue
            choice = items.add(
                'pinjaman-lanjutan', f'lanjutan:{old.key}~{new.key}', [a, b], a.name,
                f'"{a.name}" ({a.address or "-"}) melunasi kontrak {old.key} pada {old.settled_on:%d/%m/%Y}; '
                f'"{b.name}" ({b.address or "-"}) meminjam kontrak {new.key} pada {new.loan_date:%d/%m/%Y} '
                f'(selisih {abs(days)} hari). Kemungkinan orang yang sama.',
                'gabung', True, r'gabung|pisah',
            )
            if choice == 'gabung':
                groups.union(a.excel_row, b.excel_row)
            else:
                refused.append((a.excel_row, b.excel_row))
    return refused


def _is_refused(roots, refused, groups):
    return any({groups.find(a), groups.find(b)} == roots for a, b in refused)


def _group(loans, items):
    rows = {loan.row.excel_row: loan for loan in loans}
    groups = _Groups(rows)
    by_name = {}
    for loan in loans:
        by_name.setdefault(loan.row.name_norm, []).append(loan)

    # Nama sama dan alamat cocok: orang yang sama.
    for same in by_name.values():
        for i, a in enumerate(same):
            for b in same[i + 1:]:
                if _compatible_address(a.row.address_norm, b.row.address_norm):
                    groups.union(a.row.excel_row, b.row.excel_row)

    # Rujukan kurung: nomor kontrak lama milik orang yang sama.
    by_contract, mentions = {}, {}
    for loan in loans:
        by_contract.setdefault(loan.row.key, []).append(loan)
        for ref in loan.row.refs:
            mentions.setdefault(ref, []).append(loan)
    links = []
    for ref, mentioning in mentions.items():
        for loan in mentioning:
            links += [(loan, target, ref) for target in by_contract.get(ref, []) if target is not loan]
        links += [(a, b, ref) for i, a in enumerate(mentioning) for b in mentioning[i + 1:]]
    seen = set()
    for a, b, ref in links:
        pair = tuple(sorted((a.row.excel_row, b.row.excel_row)))
        if pair in seen or groups.find(pair[0]) == groups.find(pair[1]):
            continue
        seen.add(pair)
        if a.row.name_norm == b.row.name_norm:
            groups.union(*pair)
            continue
        close = a.row.name_norm.startswith(b.row.name_norm) or b.row.name_norm.startswith(a.row.name_norm)
        choice = items.add(
            'rujukan-beda-nama', f'rujukan:{a.key}~{b.key}', [a.row, b.row], a.row.name,
            f'Rujukan kurung ({ref}) menghubungkan "{a.row.name}" (baris {a.row.excel_row}) dengan '
            f'"{b.row.name}" (baris {b.row.excel_row}).', 'gabung' if close else 'pisah', True, r'gabung|pisah',
        )
        if choice == 'gabung':
            groups.union(*pair)

    refused = _suggest_renewals(loans, groups, items)
    partials = []  # kelompok kontrak dari keputusan "gabung:..."

    # Nama sama tetapi alamat berbeda: bisa orang berbeda (mis. nama desa) atau orang yang pindah.
    for name, same in by_name.items():
        roots = {groups.find(loan.row.excel_row) for loan in same}
        if len(roots) < 2 or all(_is_refused(set(pair), refused, groups) for pair in combinations(roots, 2)):
            continue
        addresses = sorted({loan.row.address for loan in same})
        choice = items.add(
            'alamat-beda', f'alamat:{name}', [loan.row for loan in same], same[0].row.name,
            f'{len(same)} kontrak bernama sama dengan {len(roots)} kelompok alamat berbeda, mis. '
            + ' / '.join(f'"{a}"' for a in addresses[:3]) + f'. Kelompok saat ini: {_describe(same, groups)}.',
            'pisah', True, MERGE_CHOICES, [loan.key for loan in same],
        )
        if choice.startswith('gabung:'):
            partials += _partial_groups(choice)
        elif choice == 'gabung':
            for loan in same[1:]:
                groups.union(same[0].row.excel_row, loan.row.excel_row)

    # Nama mirip (salah ketik?) yang tidak terhubung.
    names = sorted(by_name)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if not _similar_name(a, b):
                continue
            roots_a = {groups.find(loan.row.excel_row) for loan in by_name[a]}
            roots_b = {groups.find(loan.row.excel_row) for loan in by_name[b]}
            if roots_a & roots_b or all(_is_refused({x, y}, refused, groups) for x in roots_a for y in roots_b):
                continue
            both = by_name[a] + by_name[b]
            choice = items.add(
                'nama-mirip', f'mirip:{a}|{b}', [loan.row for loan in both], by_name[a][0].row.name,
                f'Nama mirip dan tidak ada rujukan: "{by_name[a][0].row.name}" dan "{by_name[b][0].row.name}". '
                f'Kelompok saat ini: {_describe(both, groups)}.',
                'pisah', True, MERGE_CHOICES, [loan.key for loan in both],
            )
            if choice.startswith('gabung:'):
                partials += _partial_groups(choice)
            elif choice == 'gabung':
                for loan in both[1:]:
                    groups.union(both[0].row.excel_row, loan.row.excel_row)

    # Gabung sebagian: kontrak yang disebut dikeluarkan dari kelompok otomatisnya dan menjadi satu orang
    # sendiri; sisanya tetap di kelompok semula. Dua keputusan yang menyebut nomor yang sama disatukan.
    chosen = _Groups(key for part in partials for key in part)
    for part in partials:
        for key in part[1:]:
            chosen.union(part[0], key)

    clusters = {}
    for loan in loans:
        cluster = ('sebagian', chosen.find(loan.key)) if loan.key in chosen.parent else groups.find(loan.row.excel_row)
        clusters.setdefault(cluster, []).append(loan)
    ordered = [sorted(c, key=lambda loan: (loan.loan_date, loan.row.excel_row)) for c in clusters.values()]
    return sorted(ordered, key=lambda c: c[0].row.excel_row)


def _describe(loans, groups):
    clusters = {}
    for loan in loans:
        clusters.setdefault(groups.find(loan.row.excel_row), []).append(loan)
    return ' / '.join(f'{"+".join(loan.key for loan in c)} ({c[-1].row.address or "-"})' for c in clusters.values())


def _assemble(groups, items, existing_keys):
    members = []
    for group in groups:
        _resolve_overlap(group, items)
        for loan in group:
            if loan.split:
                members.append(MemberPlan(loan.row.name, loan.row.address, [loan], [loan.row.excel_row]))
        group = [loan for loan in group if not loan.split]
        creatable = [loan for loan in group if loan.creatable]
        if not creatable:
            continue
        latest = max(group, key=lambda loan: (loan.loan_date, loan.row.excel_row)).row
        known = [existing_keys[loan.key] for loan in group if loan.existing]
        members.append(MemberPlan(
            latest.name, latest.address, creatable, [loan.row.excel_row for loan in group],
            # Terbaru, karena kontrak lama bisa milik anggota terpisah (keputusan beda-orang).
            member_id=known[-1] if known else None,
        ))
    return members


def _resolve_overlap(group, items, kind='bulanan', choices=OVERLAP_CHOICES):
    """
    Database hanya mengizinkan satu pinjaman sejenis yang belum lunas per anggota, dan pinjaman dibuat berurutan:
    setiap kontrak yang sudah punya kontrak lebih baru harus sudah lunas. Yang belum, perlu keputusan.
    """
    live = [loan for loan in group if not loan.skip_reason]
    older_open = [loan for loan in live[:-1] if loan.creatable and loan.remaining > 0]
    if not older_open:
        return
    newest = live[-1]
    for loan in older_open:
        choice = items.add(
            'tumpang-tindih', f'tumpang:{loan.key}', [loan.row, newest.row], loan.row.name,
            f'Kontrak lama {loan.key} masih bersisa {_money(loan.remaining)} padahal sudah ada kontrak lebih baru '
            f'({newest.key}) untuk orang yang sama. Aplikasi hanya mengizinkan satu pinjaman {kind} berjalan per anggota.',
            '', True, choices,
        )
        later = next(other for other in live if (other.loan_date, other.row.excel_row) > (loan.loan_date, loan.row.excel_row))
        if choice == 'lewati-lama':
            loan.skip_reason = f'Kontrak lama dilewati (tumpang tindih dengan {newest.key})'
        elif choice == 'beda-orang':
            loan.split = True
        elif choice == 'tetap-ditagih':
            # Yang ditagih adalah sisa menurut Excel, tanpa pembulatan angsuran ke atas.
            loan.moved_amount = loan.remaining if loan.adjusted else loan.total_excel - loan.excel_paid
            loan.moved_on = later.loan_date
            loan.notes = '; '.join(filter(None, (loan.notes, 'Sisa dipindah ke Tanggungan')))
            _close(loan, later.loan_date, 'Ditutup saat impor: sisa dipindah ke Tanggungan (bukan uang masuk)')
        elif choice == 'tutup-lama':
            loan.closed_amount = loan.remaining
            _close(loan, later.loan_date,
                   f'Ditutup saat impor: sisa dianggap lunas lewat kontrak {later.key} (bukan uang masuk)')
        else:
            loan.pending = True
            loan.skip_reason = 'Menunggu keputusan tumpang tindih'


def _close(loan, when, note):
    loan.payments.append(PaymentPlan(when, loan.remaining, note, closing=True))
