"""Membaca sheet piutang bulanan menjadi baris kontrak. Hanya membaca; tidak menyentuh database."""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from .dates import Comment, parse_comment, parse_date_text

# Kolom (1 = A): no kontrak, tanggal, alamat, nama, tenor, pinjaman, total, p1..p12, jaminan, merk, tahun, denda, catatan.
COL_NO, COL_DATE, COL_ADDRESS, COL_NAME, COL_TENOR, COL_PRINCIPAL = 1, 2, 3, 4, 5, 6
COL_TOTAL, COL_FIRST_PAYMENT, COL_LAST_PAYMENT = 8, 9, 20
COL_COLLATERAL, COL_BRAND, COL_YEAR, COL_FINE, COL_NOTE = 22, 23, 24, 25, 26
COL_REMAINING = 21
LAST_COLUMN = 26
SHEET = 'Sekarang (2)'
# Mulai kontrak ini sampai akhir sheet, kolom C berisi NAMA dan D berisi ALAMAT (kebalikan header).
# Bila kolom di Excel kelak dibetulkan, pengaman "nama = desa" di plan.py menolak commit.
SWAPPED_FROM_KEY = '1306'
TANGGUNGAN_KEY = '0'  # baris nomor 0 bukan pinjaman, melainkan tanggungan tutup tahun


class SheetError(Exception):
    pass


@dataclass
class PaymentCell:
    column: int  # 1..12 (p1..p12)
    amount: Decimal
    comment: Comment


@dataclass
class Row:
    excel_row: int
    key: str  # nomor kontrak ternormalisasi ("1237 A" → "1237A")
    raw_no: str
    raw_name: str
    name: str  # nama tampilan tanpa kurung
    name_norm: str
    address: str
    address_norm: str
    refs: list
    paren_note: str  # isi kurung non-angka, mis. "Tutup tahun"
    loan_date: date | None
    loan_date_text: str  # tanggal bertipe teks di Excel (diperbaiki otomatis), kosong bila bertipe tanggal
    tenor: int | None
    principal: Decimal | None
    total: Decimal | None
    payments: list = field(default_factory=list)
    collateral: str = ''
    collateral_detail: str = ''
    fine: Decimal | None = None
    note: str = ''
    total_cached_missing: bool = False
    remaining: Decimal | None = None  # kolom "sisa pembayaran" apa adanya
    remaining_formula: str = ''  # rumusnya; hanya diisi bila sisanya berbeda dari hitungan

    @property
    def paid(self):
        return sum((cell.amount for cell in self.payments), Decimal('0'))

    @property
    def calculated(self):
        """Total - jumlah angsuran menurut Excel (negatif = lebih bayar); None bila total kosong."""
        return None if self.total is None else self.total - self.paid

    @property
    def remaining_differs(self):
        if self.remaining is None or self.calculated is None or abs(self.remaining - self.calculated) <= 1:
            return False
        return not (self.calculated < 0 and self.remaining == 0)  # lebih bayar dengan sisa 0: wajar


@dataclass
class Skipped:
    excel_row: int
    reason: str
    summary: str


@dataclass
class Sheet:
    rows: list
    skipped: list
    blank_rows: int
    swapped_from_row: int | None = None


def normalize_key(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r'\s+', '', str(value)).upper()


def normalize_text(value):
    text = re.sub(r'[^a-z0-9]+', ' ', str(value or '').lower())
    return re.sub(r'\s+', ' ', text).strip()


def _decimal(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    return Decimal(str(value))


def _text(value):
    return re.sub(r'\s+', ' ', str(value)).strip() if value is not None else ''


def split_name(raw):
    """"Suyitno (333)(416)" → ("Suyitno", ["333", "416"], ""); kurung tak tertutup ("Rifai ( Tutup tahun") jadi catatan."""
    raw = _text(raw)
    refs = [normalize_key(m) for m in re.findall(r'\(\s*(\d+\s*[A-Za-z]?)\s*\)', raw)]
    notes = [
        _text(m) for m in re.findall(r'\(([^()]*)\)?', raw)
        if _text(m) and not re.fullmatch(r'\d+\s*[A-Za-z]?', _text(m))
    ]
    name = _text(re.sub(r'\([^)]*\)?', ' ', raw))
    return name, refs, '; '.join(notes)


def _read_formulas(path, sheet, rows):
    import openpyxl

    ws = openpyxl.load_workbook(path)[sheet]
    for row in rows:
        value = ws.cell(row.excel_row, COL_REMAINING).value
        row.remaining_formula = value if isinstance(value, str) and value.startswith('=') else ''


def read_sheet(path, sheet=SHEET):
    import openpyxl

    try:
        workbook = openpyxl.load_workbook(path, data_only=True)
    except Exception as exc:  # noqa: BLE001 - berkas rusak/bukan xlsx: laporkan apa adanya
        raise SheetError(f'Berkas Excel tidak bisa dibuka: {exc}') from exc
    if sheet not in workbook.sheetnames:
        raise SheetError(f'Sheet "{sheet}" tidak ada. Sheet yang ada: {", ".join(workbook.sheetnames)}.')
    ws = workbook[sheet]
    if 'no' not in _text(ws.cell(1, COL_NO).value).lower() or _text(ws.cell(1, COL_FIRST_PAYMENT).value).lower() != 'p1':
        raise SheetError('Baris 1 bukan header yang dikenal (kolom A "no anggota", kolom I "p1").')

    rows, skipped, blank, swapped_from = [], [], 0, None
    for number in range(2, ws.max_row + 1):
        cells = [ws.cell(number, column).value for column in range(1, LAST_COLUMN + 1)]
        if all(value is None or _text(value) == '' for value in cells):
            blank += 1
            continue
        if cells[COL_NO - 1] is None or _text(cells[COL_NO - 1]) == '':
            summary = ' | '.join(_text(v) for v in cells if v is not None and _text(v))[:80]
            skipped.append(Skipped(number, 'Tanpa nomor kontrak (mungkin baris total)', summary))
            continue
        if swapped_from is None and normalize_key(cells[COL_NO - 1]) == SWAPPED_FROM_KEY:
            swapped_from = number
        if swapped_from:
            cells[COL_ADDRESS - 1], cells[COL_NAME - 1] = cells[COL_NAME - 1], cells[COL_ADDRESS - 1]
        rows.append(_read_row(ws, number, cells))
    differing = [row for row in rows if row.remaining_differs]
    if differing:
        _read_formulas(path, sheet, differing)
    return Sheet(rows, skipped, blank, swapped_from)


def _read_row(ws, number, cells):
    raw_no = cells[COL_NO - 1]
    name, refs, paren_note = split_name(cells[COL_NAME - 1])
    address = _text(cells[COL_ADDRESS - 1])

    loan_date, loan_date_text = None, ''
    raw_date = cells[COL_DATE - 1]
    if isinstance(raw_date, datetime):
        loan_date = raw_date.date()
    elif isinstance(raw_date, date):
        loan_date = raw_date
    elif raw_date is not None and _text(raw_date):
        loan_date_text = _text(raw_date)
        loan_date = parse_date_text(loan_date_text)

    tenor = cells[COL_TENOR - 1]
    tenor = int(tenor) if isinstance(tenor, (int, float)) and tenor == int(tenor) and tenor > 0 else None
    principal = _decimal(cells[COL_PRINCIPAL - 1])
    total = _decimal(cells[COL_TOTAL - 1])

    payments = []
    for column in range(COL_FIRST_PAYMENT, COL_LAST_PAYMENT + 1):
        amount = _decimal(cells[column - 1])
        if amount is None or amount <= 0:
            continue
        comment = ws.cell(number, column).comment
        payments.append(PaymentCell(column - COL_FIRST_PAYMENT + 1, amount, parse_comment(comment.text if comment else '')))

    brand, year = _text(cells[COL_BRAND - 1]), _text(cells[COL_YEAR - 1])
    return Row(
        excel_row=number, key=normalize_key(raw_no), raw_no=_text(raw_no), raw_name=_text(cells[COL_NAME - 1]),
        name=name, name_norm=normalize_text(name), address=address, address_norm=normalize_text(address),
        refs=refs, paren_note=paren_note, loan_date=loan_date, loan_date_text=loan_date_text, tenor=tenor,
        principal=principal, total=total, payments=payments,
        collateral=_text(cells[COL_COLLATERAL - 1]), collateral_detail=' '.join(part for part in (brand, year) if part),
        fine=_decimal(cells[COL_FINE - 1]), note=_text(cells[COL_NOTE - 1]),
        total_cached_missing=cells[COL_TOTAL - 1] is None, remaining=_decimal(cells[COL_REMAINING - 1]),
    )
