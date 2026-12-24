"""
Impor tabungan sukarela dari kartu simpanan Excel: per nasabah satu rekening SJ-nnn dengan saldo awal per
1 Januari 2026, lalu satu setoran dan satu penarikan ringkasan bertanggal hari impor.

Nasabah dikenali saat impor diulang lewat catatan transaksi impor + nama, sehingga tidak masuk dua kali.
"""

import csv
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import Nasabah, Savings, SavingsInterestRule, SavingsProduct, SavingsTransaction
from core.piutang import importer
from core.piutang.plan import ZERO, Items, _money
from core.piutang.reader import SheetError, _decimal, _text, normalize_text

YEAR = 2026
OPENING_DATE = date(YEAR, 1, 1)
EXPECTED_TOTAL = Decimal('136005000')
PREFIX = 'SJ-'
SUMMARY_TEXT = 'ringkasan tahunan, bukan transaksi per tanggal'
NOTE_OPENING = f'Saldo awal {YEAR} hasil impor'
NOTE_IN = f'Total masuk {YEAR} ({SUMMARY_TEXT})'
NOTE_OUT = f'Total keluar {YEAR} ({SUMMARY_TEXT})'
NOTE_CHECK = 'PERLU DICEK'
NOT_CUSTOMER = {'kas jaga'}
CLOSED = 'Rekening ditutup (saldo akhir 0)'
COLUMNS = ['nama', 'baris_excel', 'no_rekening', 'saldo_awal', 'total_masuk', 'total_keluar', 'saldo_akhir',
           'saldo_akhir_excel', 'perlu_dicek', 'status']


@dataclass
class Row:
    excel_row: int
    raw_no: str
    name: str
    name_norm: str
    address: str
    opening: Decimal
    deposit: Decimal
    withdrawal: Decimal
    closing: Decimal
    unreadable: list = field(default_factory=list)

    @property
    def computed(self):
        return self.opening + self.deposit - self.withdrawal

    @property
    def empty(self):
        return not (self.opening or self.deposit or self.withdrawal or self.closing or self.unreadable)


@dataclass
class Account:
    row: Row
    nasabah_id: int | None = None
    check: bool = False
    skip_reason: str = ''
    existing: bool = False
    number: str = ''
    balance: Decimal | None = None  # saldo rekening sesudah ditulis

    @property
    def result(self):
        return self.row.computed if self.balance is None else self.balance


@dataclass
class SavingsPlan:
    accounts: list
    items: list
    expected: Decimal
    unresolved: list = field(default_factory=list)

    @property
    def included(self):
        """Yang (akan) ada di aplikasi: rekening baru dan yang sudah masuk pada impor sebelumnya."""
        return [a for a in self.accounts if not a.skip_reason]

    @property
    def total(self):
        return sum((a.row.computed for a in self.included), ZERO)


# --- membaca ---------------------------------------------------------------------------------------------

def read_blocks(path):
    """{tahun: baris-baris nasabah} dari blok "KARTU SIMPANAN TAHUN <tahun>"."""
    import openpyxl

    try:
        workbook = openpyxl.load_workbook(path, data_only=True)
    except Exception as exc:  # noqa: BLE001 - berkas rusak/bukan xlsx: laporkan apa adanya
        raise SheetError(f'Berkas Excel tidak bisa dibuka: {exc}') from exc
    ws = workbook.worksheets[0]
    blocks, year, in_table = {}, None, False
    for number in range(1, ws.max_row + 1):
        cells = [ws.cell(number, column).value for column in range(1, 8)]
        first = _text(cells[0])
        title = re.fullmatch(r'kartu simpanan tahun (\d{4})', first.lower())
        if title:
            year, in_table = int(title.group(1)), False
            blocks[year] = []
        elif year and first.lower() == 'no':
            headers = [_text(value).lower() for value in cells]
            if headers[1] != 'nama' or not headers[3].startswith('saldo') or not headers[6].startswith('saldo'):
                raise SheetError(f'Header blok {year} tidak dikenal (B "Nama", D "Saldo", E/F mutasi, G "Saldo").')
            in_table = True
        elif in_table and first and _decimal(cells[0]) is not None:
            blocks[year].append(_read_row(number, cells))
    if not blocks.get(YEAR):
        raise SheetError(f'Blok "KARTU SIMPANAN TAHUN {YEAR}" tidak ditemukan.')
    return blocks


def _read_row(excel_row, cells):
    amounts, unreadable = [], []
    for letter, value in zip('DEFG', cells[3:7]):
        amount = _decimal(value)
        if amount is None and _text(value) or amount is not None and amount < 0:
            unreadable.append(f'{letter} "{_text(value)}"')
        amounts.append(amount if amount is not None and amount > 0 else ZERO)
    name = _text(cells[1])
    return Row(excel_row, _text(cells[0]), name, normalize_text(name), _text(cells[2]), *amounts, unreadable)


# --- rencana ---------------------------------------------------------------------------------------------

def imported_accounts():
    """{nama ternormalisasi: nomor rekening} dari impor sebelumnya."""
    transactions = SavingsTransaction.objects.filter(
        savings__account_number__startswith=PREFIX, transaction_type__in=['deposit', 'withdrawal'],
    ).select_related('savings__nasabah')
    return {
        normalize_text(t.savings.nasabah.name): t.savings.account_number for t in transactions
        if t.notes.startswith((NOTE_OPENING, NOTE_IN))
    }


def build_plan(blocks, decisions, accept_suggestions=False, expected=EXPECTED_TOTAL, check_names=()):
    items = Items(decisions or {}, accept_suggestions)
    rows, previous = blocks[YEAR], {row.name_norm: row for row in blocks.get(YEAR - 1, []) if row.name_norm}
    imported, accounts = imported_accounts(), []
    names = Counter(row.name_norm for row in rows if row.name_norm)

    for row in rows:
        if row.empty and not row.name_norm:
            continue
        account = Account(row)
        accounts.append(account)
        _check(account, names, items)
    accounts += _missing_from_block(previous, names, items, {normalize_text(name) for name in check_names})

    for account in accounts:
        if account.skip_reason:
            continue
        if account.row.name_norm in imported:
            account.existing, account.number = True, imported[account.row.name_norm]
        else:
            _match_customer(account, items)

    plan = SavingsPlan(accounts, items.all, expected)
    _check_interest(items)
    if plan.total != expected:
        # Tanpa saran: tidak ikut diterima oleh --terima-saran.
        items.add('total-beda', f'total:{plan.total:.0f}', [], '',
                  f'Total saldo akhir {_money(plan.total)} tidak sama dengan {_money(expected)} (selisih '
                  f'{_money(plan.total - expected)}).', '', True, r'terima')
    plan.unresolved = items.unresolved()
    return plan


def _check(account, names, items):
    row = account.row
    if row.name_norm in NOT_CUSTOMER:
        items.add('kas-jaga', f'kasjaga:{row.excel_row}', [_Ref(row)], row.name,
                  f'"{row.name}" bukan nasabah, tidak diimpor. Saldo akhir di Excel {_money(row.closing)}: putuskan '
                  'pencatatannya di luar tabungan nasabah.')
        account.skip_reason = 'Bukan nasabah'
        return
    if not row.name_norm:
        items.add('nama-kosong', f'nama:{row.excel_row}', [_Ref(row)], '',
                  f'Nama kosong tetapi ada nominal (saldo akhir {_money(row.closing)}); tidak diimpor.')
        account.skip_reason = 'Nama kosong'
        return
    if row.empty:
        items.add('tanpa-saldo', f'kosong:{row.excel_row}', [_Ref(row)], row.name,
                  'Semua angka kosong/0; rekening tidak dibuat.')
        account.skip_reason = 'Tanpa saldo dan mutasi'
        return
    if names[row.name_norm] > 1:
        items.add('nama-ganda', f'ganda:{row.excel_row}', [_Ref(row)], row.name,
                  'Nama muncul lebih dari sekali di blok ini. Bedakan namanya di Excel lalu ulangi.', '', True, 'lewati')
        account.skip_reason = 'Nama ganda'
        return
    if row.unreadable or row.computed != row.closing or row.computed < 0:
        issue = (f'Angka tidak terbaca: {", ".join(row.unreadable)}.' if row.unreadable else
                 f'Saldo awal + masuk - keluar = {_money(row.computed)}, tetapi saldo akhir di Excel '
                 f'{_money(row.closing)}.')
        items.add('selisih', f'selisih:{row.excel_row}', [_Ref(row)], row.name,
                  f'{issue} Perbaiki di Excel, atau lewati.', 'lewati', True, 'lewati')
        account.skip_reason = 'Saldo akhir tidak cocok'
        return
    if not row.closing:
        account.skip_reason = CLOSED


def _missing_from_block(previous, names, items, check_names):
    """
    Bersaldo di akhir 2025, tetapi namanya tidak tertulis di blok 2026: rekening ditutup, saldo akhir 0.
    `check_names`: sudah diputuskan tetap diimpor dengan saldo 2025.
    """
    accounts = []
    for row in previous.values():
        if row.name_norm in names or row.name_norm in NOT_CUSTOMER or not row.closing:
            continue
        carried = Row(row.excel_row, row.raw_no, row.name, row.name_norm, row.address, row.closing, ZERO, ZERO, row.closing)
        account = Account(carried)
        if row.name_norm in check_names:
            account.check = True
            items.add('perlu-dicek', f'cek:{row.excel_row}', [_Ref(row)], row.name,
                      f'Tidak ada di blok {YEAR}; diimpor dengan saldo akhir {YEAR - 1} {_money(row.closing)} dan tanda '
                      f'"{NOTE_CHECK}".')
        else:
            items.add('rekening-ditutup', f'tutup:{row.excel_row}', [_Ref(row)], row.name,
                      f'Saldo akhir {YEAR - 1} {_money(row.closing)}; namanya tidak tertulis di blok {YEAR}. Dianggap '
                      'ditutup dengan saldo akhir 0; rekening tidak dibuat.')
            account.row = Row(row.excel_row, row.raw_no, row.name, row.name_norm, row.address, row.closing, ZERO,
                              row.closing, ZERO)
            account.skip_reason = CLOSED
        accounts.append(account)
    return accounts


def _match_customer(account, items):
    row = account.row
    same = [n for n in Nasabah.objects.all() if normalize_text(n.name) == row.name_norm]
    if not same:
        return
    # Satu nasabah hanya boleh punya satu rekening sukarela.
    usable = [n for n in same if not n.rekening.filter(product__code=SavingsProduct.VOLUNTARY).exists()]
    joinable = usable[0] if len(usable) == 1 else None
    choice = items.add(
        'nasabah-sama-nama', f'nasabah:{row.excel_row}', [_Ref(row)], row.name,
        f'Di aplikasi sudah ada {len(same)} nasabah bernama sama. baru = orang berbeda'
        + ('; gabung = orang yang sama.' if joinable else '.'), 'baru', True, r'baru|gabung' if joinable else r'baru')
    if choice == 'gabung' and joinable:
        account.nasabah_id = joinable.pk


def _check_interest(items):
    rules = SavingsInterestRule.objects.filter(product__code=SavingsProduct.VOLUNTARY, annual_rate__gt=0)
    if rules.exists():
        items.add('aturan-bunga', 'bunga', [], '',
                  'Tabungan impor seharusnya tanpa bunga, tetapi simpanan sukarela punya aturan bunga aktif sehingga '
                  'rekening ini akan ikut mendapat bunga.', '', True, r'terima')


class _Ref:
    """Bentuk baris yang diminta `Items.add`."""

    def __init__(self, row):
        self.excel_row, self.raw_no = row.excel_row, row.raw_no


# --- penulisan -------------------------------------------------------------------------------------------

def _next_number():
    used = [
        int(number[len(PREFIX):])
        for number in Savings.objects.filter(account_number__startswith=PREFIX).values_list('account_number', flat=True)
        if number[len(PREFIX):].isdigit()
    ]
    return max(used, default=0) + 1


def write_plan(plan):
    """Tulis nasabah, rekening, dan transaksi. Panggil di dalam transaction.atomic()."""
    product = SavingsProduct.objects.get(code=SavingsProduct.VOLUNTARY)
    summary_date = timezone.localdate()
    counts, number = {'customers': 0, 'accounts': 0, 'transactions': 0}, _next_number()
    for account in plan.included:
        if account.existing:
            continue
        row = account.row
        if account.nasabah_id:
            nasabah = Nasabah.objects.get(pk=account.nasabah_id)
        else:
            nasabah = Nasabah.objects.create(name=row.name, address=row.address)
            counts['customers'] += 1
        account.number, number = f'{PREFIX}{number:03d}', number + 1
        savings = Savings(account_number=account.number, nasabah=nasabah, product=product, opened_date=OPENING_DATE)
        mark = f' - {NOTE_CHECK}' if account.check else ''
        entries = [
            (SavingsTransaction.TransactionType.DEPOSIT, row.opening, OPENING_DATE, NOTE_OPENING),
            (SavingsTransaction.TransactionType.DEPOSIT, row.deposit, summary_date, NOTE_IN),
            (SavingsTransaction.TransactionType.WITHDRAWAL, row.withdrawal, summary_date, NOTE_OUT),
        ]
        try:
            savings.full_clean()
            savings.save()
            for kind, amount, day, note in entries:
                if amount:
                    SavingsTransaction(savings=savings, transaction_type=kind, amount=amount, transaction_date=day,
                                       notes=note + mark).save()
                    counts['transactions'] += 1
        except ValidationError as exc:
            raise ValidationError(f'{row.name} (baris {row.excel_row}): {"; ".join(exc.messages)}') from exc
        savings.refresh_from_db()
        account.balance = savings.balance
        if savings.balance != row.closing:
            raise ValidationError(f'{row.name}: saldo {_money(savings.balance)}, seharusnya {_money(row.closing)}.')
        counts['accounts'] += 1
    return counts


def run(path, commit, decisions=None, accept_suggestions=False, backup=None, expected=EXPECTED_TOTAL,
        check_names=()):
    plan = build_plan(read_blocks(path), decisions, accept_suggestions, expected, check_names)
    return importer.execute(plan, commit, backup, write_plan)


# --- laporan ---------------------------------------------------------------------------------------------

def write_accounts_csv(plan, path):
    with open(path, 'w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.writer(handle)
        writer.writerow(COLUMNS)
        for a in plan.accounts:
            row = a.row
            status = a.skip_reason or ('sudah ada' if a.existing else 'diimpor')
            writer.writerow([row.name, row.excel_row, a.number, row.opening, row.deposit, row.withdrawal, row.computed,
                             row.closing, 'ya' if a.check else '', status])


def _table(accounts):
    """Tabel per nasabah; "hasil impor" dibaca dari rekening di database (dry-run: sebelum dibatalkan)."""
    heads = ['Nama', f'Awal 1/1/{YEAR}', 'Masuk', 'Keluar', 'Hasil impor', 'Akhir Excel', 'Selisih']
    rows = [[a.row.opening, a.row.deposit, a.row.withdrawal, a.result, a.row.closing, a.result - a.row.closing]
            for a in accounts]
    rows.append([sum(column, ZERO) for column in zip(*rows)] if rows else [ZERO] * 6)
    names = [a.row.name + (' [PERLU DICEK]' if a.check else '') for a in accounts] + ['TOTAL']
    width = max(len(name) for name in names)
    lines = ['', '== Per nasabah (Rp) ==', heads[0].ljust(width) + ''.join(head.rjust(15) for head in heads[1:])]
    return lines + [
        name.ljust(width) + ''.join(f'{value:,.0f}'.replace(',', '.').rjust(15) for value in row)
        for name, row in zip(names, rows)
    ]


def summary(plan, counts, committed, backup_path=''):
    included = plan.included
    match = plan.total == plan.expected
    lines = ['LAPORAN IMPOR TABUNGAN SUKARELA',
             f'Mode: {"COMMIT (data masuk)" if committed else "DRY-RUN (tidak ada yang disimpan)"}']
    if backup_path:
        lines.append(f'Backup sebelum commit: {backup_path}')
    lines += [
        '', '== Total ==',
        f'TOTAL SALDO AKHIR SEMUA NASABAH: {_money(plan.total)}',
        f'Seharusnya: {_money(plan.expected)} -> ' + (
            'COCOK' if match else f'TIDAK COCOK, selisih {_money(plan.total - plan.expected)}'),
        f'Saldo awal {_money(sum((a.row.opening for a in included), ZERO))}, masuk '
        f'{_money(sum((a.row.deposit for a in included), ZERO))}, keluar '
        f'{_money(sum((a.row.withdrawal for a in included), ZERO))}',
        f'Rekening baru: {counts["accounts"] if counts else "-"} | sudah ada: {sum(a.existing for a in included)} | '
        f'tidak diimpor: {len(plan.accounts) - len(included)}',
        f'Transaksi: {counts["transactions"] if counts else "-"}',
        f'Saldo awal bertanggal {OPENING_DATE:%d/%m/%Y}, ringkasan masuk/keluar bertanggal hari impor '
        f'({timezone.localdate():%d/%m/%Y}).',
    ]
    lines += _table(included)
    lines += ['', '== Tidak diimpor ==']
    lines += [f'baris {a.row.excel_row} {a.row.name or "(tanpa nama)"}: {a.skip_reason}; saldo akhir Excel '
              f'{_money(a.row.closing)}' for a in plan.accounts if a.skip_reason]
    lines += ['', '== Tinjauan ==']
    lines += [f'[{item.code}] {"BUTUH KEPUTUSAN: " if item.unresolved else ""}{item.name + ": " if item.name else ""}'
              f'{item.issue} {item.error}'.rstrip() for item in plan.items]
    lines += ['', 'COMMIT DITOLAK sampai semua item "butuh keputusan" diisi di kolom keputusan.' if plan.unresolved
              else 'Siap di-commit.']
    return '\n'.join(lines) + '\n'
