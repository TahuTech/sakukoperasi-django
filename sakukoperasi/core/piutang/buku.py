"""
Pembaca buku piutang mingguan lama (Sheet1, satu baris per pinjaman, kolom P1-P10).

Impor mingguan hanya memakai nama dan nomornya (kolom A = nomor mingguan yang melekat pada orang); pinjaman dan
sisanya berasal dari kartu sisa, lihat `mingguan.py`.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from .dates import parse_date_text
from .plan import ZERO
from .reader import PaymentCell, SheetError, _decimal, _text, normalize_text, parse_comment

SHEET = 'Sheet1'
INSTALLMENTS = 10
LAST_COLUMN = 17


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
