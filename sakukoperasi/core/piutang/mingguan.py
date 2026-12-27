"""
Impor piutang mingguan dari dua berkas:
- Kartu sisa (`No, NAMA, ALAMAT, TANGGAL, PINJAMAN, PEMBAYARAN, SISA`): sumber pinjaman dan sisanya.
- Buku lama (`buku.py`): hanya daftar orang dan nomornya, supaya nomor mereka tidak diberikan ke orang lain.

Nomor mingguan melekat pada orang dan tidak dipakai ulang. Nomor yang tercatat atas nama dua orang TIDAK ditebak:
masuk tinjauan tanpa saran, begitu juga hubungan ke anggota dari impor bulanan.
Pengenal pinjaman (untuk pengulangan yang aman): M<nomor di kartu>-<tanggal pinjam>, di `legacy_contract_no`.
"""

import difflib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import Loan, Member, next_weekly_number

from . import anggota, buku, importer
from .plan import ZERO, Items, LoanPlan, MemberPlan, Plan, _money, _resolve_overlap, apply_payments, check_total
from .reader import SheetError, _decimal, _text, normalize_text

HEADER_ROW = 4
HEADER = ['no', 'nama', 'alamat', 'tanggal', 'pinjaman', 'pembayaran', 'sisa']
INSTALLMENTS = 10
FEE = Decimal('0.1')
SAME_SPELLING = 0.85
OLD_LOAN = timedelta(days=365)  # pinjaman terakhir selama ini: orangnya boleh tanpa nomor
# Tanpa beda-orang: di mingguan orang dibedakan lewat nomornya.
OVERLAP = 'tetap-ditagih|tutup-lama|lewati-lama'
NEW_NUMBER = 'baru'


@dataclass
class CardRow:
    excel_row: int
    raw_no: str
    number: int | None
    name: str
    address: str
    loan_date: date | None
    principal: Decimal | None
    paid: Decimal
    remaining: Decimal | None
    odd_paid: str = ''  # isi PEMBAYARAN yang bukan angka

    @property
    def name_norm(self):
        return normalize_text(self.name)

    @property
    def calculated(self):
        return None if self.principal is None else self.principal - self.paid


def read_card(path):
    """(baris bernomor, jumlah baris lain, masalah). Masalah menolak commit: Excel-nya yang harus dibetulkan."""
    import openpyxl

    try:
        ws = openpyxl.load_workbook(path, data_only=True).worksheets[0]
    except Exception as exc:  # noqa: BLE001 - berkas rusak/bukan xlsx: laporkan apa adanya
        raise SheetError(f'Berkas Excel tidak bisa dibuka: {exc}') from exc
    if [_text(ws.cell(HEADER_ROW, column).value).lower() for column in range(1, 8)] != HEADER:
        raise SheetError(f'Baris {HEADER_ROW} bukan header kartu sisa (No, NAMA, ALAMAT, TANGGAL, PINJAMAN, PEMBAYARAN, SISA).')

    rows, other, problems = [], 0, []
    for excel_row in range(HEADER_ROW + 1, ws.max_row + 1):
        no, name, address, day, principal, paid, remaining = (
            ws.cell(excel_row, column).value for column in range(1, 8))
        if not _text(no):  # "Tutup Tahun ..." dan baris cadangan
            other += 1
            if _decimal(principal):
                problems.append(f'Baris {excel_row}: ada PINJAMAN tetapi tidak ada nomor.')
            continue
        raw_no = _text(no)
        row = CardRow(
            excel_row, raw_no, int(raw_no) if re.fullmatch(r'\d{1,3}', raw_no) and int(raw_no) else None, _text(name),
            _text(address), day.date() if isinstance(day, datetime) else day if isinstance(day, date) else None,
            _decimal(principal), _decimal(paid) or ZERO, _decimal(remaining),
            _text(paid) if _decimal(paid) is None else '')
        rows.append(row)
        problems += [f'Baris {excel_row} ({raw_no} {row.name}): {text}' for text in _row_problems(row)]
    return rows, other, problems


def _row_problems(row):
    if row.number is None:
        yield 'nomor bukan 1-999.'
    if not row.name_norm:
        yield 'nama kosong.'
    if row.loan_date is None:
        yield 'tanggal kosong atau tidak terbaca.'
    elif row.loan_date > timezone.localdate():
        yield f'tanggal {row.loan_date:%d/%m/%Y} di masa depan.'
    if not row.principal or row.principal <= 0:
        yield 'PINJAMAN kosong atau tidak terbaca.'
    if row.paid < 0 or row.odd_paid:
        yield f'PEMBAYARAN tidak terbaca ("{row.odd_paid or row.paid}").'
    elif row.principal and row.calculated != row.remaining:
        shown = 'kosong' if row.remaining is None else _money(row.remaining)
        yield f'PINJAMAN - PEMBAYARAN = {_money(row.calculated)}, tetapi SISA {shown}.'


# --- orang dan nomornya ----------------------------------------------------------------------------------

def _spelling(name):
    """Beda ejaan yang lazim disamakan: Feny/Feni, Tobi/Toby, Faisal/Faizal."""
    text = re.sub(r'[^a-z]', '', normalize_text(name).replace('y', 'i').replace('z', 's'))
    return re.sub(r'(.)\1+', r'\1', text)


def same_spelling(a, b):
    a, b = _spelling(a), _spelling(b)
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= SAME_SPELLING


@dataclass
class Borrower:
    """Satu orang di kartu dan/atau buku lama."""
    number: int  # nomor di Excel
    card: list = field(default_factory=list)
    book: list = field(default_factory=list)
    final: int | str | None = None  # nomor yang dipakai; NEW_NUMBER = nomor berikutnya; None = tanpa nomor
    wanted: int | None = None  # nomor lain yang dipilih di tinjauan
    item: object = None  # item "nomor-dua-orang"

    @property
    def rows(self):
        return self.card + self.book

    @property
    def latest(self):
        """Ejaan dan alamat diambil dari kartu bila ada."""
        return max(self.card or self.book, key=lambda row: (row.loan_date or date.min, row.excel_row))

    @property
    def name(self):
        return self.latest.name

    @property
    def key(self):
        return normalize_text(self.name)

    @property
    def last_loan(self):
        return max((row.loan_date for row in self.rows if row.loan_date), default=None)

    def describe(self):
        source = [f'kartu {row.loan_date:%d/%m/%Y} sisa {_money(row.remaining)}' for row in self.card
                  if row.loan_date and row.remaining is not None]
        if self.book:
            last = max((row.loan_date for row in self.book if row.loan_date), default=None)
            source.append(f'buku lama{f", terakhir {last:%d/%m/%Y}" if last else ""}')
        return f'"{self.name}" ({"; ".join([self.latest.address or "tanpa alamat", *source])})'


def _borrowers(card, book, items):
    """{nomor: [orang]}; baris bernomor sama dan beda ejaan saja adalah satu orang."""
    people = {}

    def add(row, number, kind):
        group = people.setdefault(number, [])
        person = next((p for p in group if any(same_spelling(row.name, other.name) for other in p.rows)), None)
        if person is None:
            person = Borrower(number, final=number)
            group.append(person)
        getattr(person, kind).append(row)

    for row in card:
        if row.number and row.name_norm:
            add(row, row.number, 'card')
    unnumbered = []
    for row in book:
        if row.name_norm and row.number:
            add(row, row.number, 'book')
        elif row.name_norm:
            unnumbered.append(row)
    for row in unnumbered:
        known = [p for group in people.values() for p in group if _spelling(p.name) == _spelling(row.name)]
        issue = f'Nomor "{row.raw_no}" di buku lama tidak terbaca'
        if len(known) == 1:
            items.add('nomor-tak-terbaca', f'nomor:{row.excel_row}', [row], row.name,
                      f'{issue}; nama yang sama bernomor {known[0].number:03d}, dianggap orang itu.')
            continue
        choice = items.add('nomor-tak-terbaca', f'nomor:{row.excel_row}', [row], row.name,
                           f'{issue}. Isi nomornya, atau lewati bila orang ini tidak perlu dibuat.', '', True, r'lewati|\d{1,3}')
        if choice.isdigit() and int(choice):
            add(row, int(choice), 'book')
    return people


def _ask_owner(number, group, people, items, today):
    """Nomor yang tercatat atas nama lebih dari satu orang: pemilik dan nomor untuk yang lain diputuskan pengurus."""
    group.sort(key=lambda p: p.key)
    letters = 'ABCDEFGHIJ'[:len(group)]
    parts, labels, hints = {}, {}, []
    for letter, person in zip(letters, group):
        old = person.last_loan is None or person.last_loan < today - OLD_LOAN
        parts[letter] = rf'{letter}=(?:{NEW_NUMBER}|{"kosong|" if old else ""}\d{{1,3}})'
        labels[letter] = f'{letter}={NEW_NUMBER}{"|kosong" if old else ""}|nomor'
        other = sorted({p.number for n, others in people.items() if n != number for p in others
                        if _spelling(p.name) == _spelling(person.name)})
        hints.append(f'{letter} = {person.describe()}'
                     + (f', nama ini juga tercatat di nomor {", ".join(f"{n:03d}" for n in other)}' if other else ''))
    allowed, label = ['sama'], ['sama']
    for owner in letters:
        rest = [letter for letter in letters if letter != owner]
        allowed.append(r'\s+'.join([owner, *(parts[letter] for letter in rest)]))
        label.append(' '.join([owner, *(labels[letter] for letter in rest)]))
    choice = items.add(
        'nomor-dua-orang', f'nomor:{number}:{"|".join(p.key for p in group)}', [row for p in group for row in p.card],
        ' / '.join(p.name for p in group),
        f'Nomor {number:03d} tercatat atas nama {len(group)} orang: {"; ".join(hints)}. Huruf pertama = pemilik nomor '
        f'{number:03d}; yang lain diberi nomor berikutnya (baru), tanpa nomor (kosong, hanya bila pinjamannya sudah lama), '
        'atau nomor tertentu. sama = satu orang.', '', True, '(?i)' + '|'.join(allowed), label=' / '.join(label))
    item = items.all[-1]
    for person in group:
        person.final, person.item = None, item
    if not choice:
        return
    if choice.lower() == 'sama':
        for person in group[1:]:
            group[0].card += person.card
            group[0].book += person.book
        del group[1:]
        group[0].final = number
        return
    owner, *others = choice.split()
    by_letter = dict(zip(letters, group))
    by_letter[owner.upper()].final = number
    for part in others:
        letter, value = part.split('=')
        if value.isdigit():
            by_letter[letter.upper()].wanted = int(value)
        else:
            by_letter[letter.upper()].final = NEW_NUMBER if value.lower() == NEW_NUMBER else None


def _apply_wanted(people):
    """Nomor tertentu dari tinjauan: orang yang sama di nomor itu disatukan; nomor milik orang lain ditolak."""
    for number in list(people):
        for person in list(people[number]):
            wanted = person.wanted
            if wanted is None:
                continue
            others = people.setdefault(wanted, []) if wanted != number else [None]
            same = next((p for p in others if p and same_spelling(p.name, person.name)), None)
            if same and (same.final == wanted or (same.item and same.item.unresolved)):
                same.card += person.card
                same.book += person.book
                people[number].remove(person)
            elif not wanted or others:
                person.item.error = f'Nomor {wanted:03d} untuk "{person.name}" sudah dipakai orang lain atau tidak sah.'
            else:
                person.final = wanted
                people[number].remove(person)
                others.append(person)


# --- rencana ---------------------------------------------------------------------------------------------

def build_plan(card, other_rows, problems, book, existing_keys, members, decisions, today, accept_suggestions=False,
               expected=None):
    items = Items(decisions or {}, accept_suggestions)
    anggota.check_order(items, 'monthly')
    loans, seen = {}, Counter()
    for row in card:
        loan = LoanPlan(row=row, key='', tenor=INSTALLMENTS, principal=row.principal or ZERO, loan_date=row.loan_date)
        if any(_row_problems(row)):
            loan.skip_reason = 'Baris tidak terbaca dengan benar'
        else:
            _plan_loan(loan, seen, existing_keys)
        loans[row.excel_row] = loan

    people = _borrowers(card, book, items)
    reserved = set(people)
    for number, group in sorted(people.items()):
        if len(group) > 1:
            _ask_owner(number, group, people, items, today)
    _apply_wanted(people)

    plans, used = [], set()
    for number in sorted(people):
        for person in people[number]:
            group = sorted((loans[row.excel_row] for row in person.card), key=lambda loan: (loan.loan_date or date.min,
                                                                                         loan.row.excel_row))
            target, skip = _find_member(person, group, existing_keys, members, used, items, reserved)
            if skip:
                for loan in group:
                    loan.skip_reason = skip
                continue
            if target:
                used.add(target.pk)
            for loan in group:
                if person.final != loan.row.number:
                    loan.notes = f'Nomor lama {loan.row.number:03d}'
            _resolve_overlap(group, items, 'mingguan', OVERLAP)
            member = MemberPlan(person.name, person.latest.address, [loan for loan in group if loan.creatable],
                                [row.excel_row for row in person.card], member_id=target.pk if target else None)
            member.borrower = person
            plans.append(member)
    ordered = list(loans.values())
    check_total(items, 'Sisa pinjaman mingguan di Excel', excel_total(ordered), expected)
    plan = Plan(members=plans, loans=ordered, items=items.all, unresolved=items.unresolved(), skipped=[],
                blank_rows=other_rows, rows_read=len(card), blockers=problems, kind='mingguan', expected=expected)
    plan.reserved, plan.next_number = reserved, None
    return plan


def excel_total(loans):
    """Sisa yang masih positif di semua baris kartu, sebelum keputusan diterapkan."""
    return sum((loan.row.calculated for loan in loans if loan.row.calculated and loan.row.calculated > 0), ZERO)


def _plan_loan(loan, seen, existing_keys):
    row = loan.row
    key = f'M{row.number:03d}-{row.loan_date:%Y%m%d}'
    seen[key] += 1
    loan.key = key if seen[key] == 1 else f'{key}-{seen[key]}'
    loan.existing = loan.key in existing_keys
    loan.installment = loan.principal / INSTALLMENTS
    loan.total_excel = loan.total_rule = loan.principal
    loan.excel_paid = row.paid
    apply_payments(loan, row.paid, [])  # satu saldo awal tanpa tanggal


def _find_member(person, group, existing_keys, members, used, items, reserved):
    """(anggota tujuan atau None = baru, alasan dilewati)."""
    known = {existing_keys[loan.key] for loan in group if loan.existing}
    if known:
        return next(m for m in members if m.pk == min(known)), ''
    free = [m for m in members if m.pk not in used]
    number = person.final if isinstance(person.final, int) else None
    holder = next((m for m in members if number and m.id_week == number), None)
    if holder and holder.pk not in used and same_spelling(holder.name, person.name):
        return holder, ''
    if not group:
        # Orang dari buku lama yang sudah dibuat impor sebelumnya, tetapi nomornya kosong atau baru.
        again = next((m for m in free if not m.loans and m.id_member.startswith(importer.MEMBER_PREFIX)
                      and normalize_text(m.name) == person.key and number is None), None)
        if again:
            return again, ''

    similar = anggota.similar_people({row.name for row in person.rows}, free)
    # Orang yang diberi nomor baru: pada pengulangan, anggotanya sudah punya nomor yang tidak ada di Excel.
    linkable = [m for m in similar if m.id_week in (None, number)
                or (person.final == NEW_NUMBER and m.id_week not in reserved)]
    taken = ''
    if holder:
        taken = f'Nomor {number:03d} di aplikasi milik {holder.id_member} "{holder.name}".'
        if holder.pk not in used and holder not in linkable:
            linkable.append(holder)
    target, skipped = anggota.ask(
        items, f'anggota:{person.number}:{person.key}', person.card or person.book, person.name,
        (person.latest.address or 'tanpa alamat') + ('' if person.card else '; hanya di buku lama'), members, linkable,
        [m for m in similar if m not in linkable], 'sudah punya nomor mingguan lain', taken)
    if skipped or (holder and not target):
        return None, taken or 'Mirip dengan anggota yang sudah punya nomor mingguan lain'
    return target, ''


# --- penulisan -------------------------------------------------------------------------------------------

def write_plan(plan):
    """Tulis anggota, nomor, pinjaman, dan saldo awal. Panggil di dalam transaction.atomic()."""
    created = {'members': 0, 'loans': 0, 'payments': 0, 'jaminan': 0, 'tanggungan': 0}
    # Nomor baru dibagikan terakhir, sesudah semua nomor dari Excel terpakai.
    for member_plan in sorted(plan.members, key=lambda m: m.borrower.final == NEW_NUMBER):
        member = Member.objects.get(pk=member_plan.member_id) if member_plan.member_id else None
        number = member_plan.borrower.final
        if number == NEW_NUMBER:
            number = None if member and member.id_week else next_weekly_number(plan.reserved)
        week = f'{number:03d}' if number else None
        if member is None:
            member = importer.new_member(member_plan.name, member_plan.address, id_week=week)
            created['members'] += 1
        elif week and not member.id_week:
            member.id_week = week
            member.save()
        member_plan.id_week = member.id_week
        for loan_plan in member_plan.loans:
            _write_loan(member, loan_plan, created)
    plan.next_number = next_weekly_number(plan.reserved)
    return created


def _write_loan(member, loan_plan, created):
    last = Loan.objects.filter(member=member, loan_type=Loan.LoanType.WEEKLY).order_by('-sequence').first()
    fee = loan_plan.principal * FEE
    loan = Loan(
        member=member, loan_type=Loan.LoanType.WEEKLY, loan_number=member.id_week or '',
        sequence=(last.sequence if last else 0) + 1, loan_date=loan_plan.loan_date,
        installment_amount=loan_plan.installment, installment_duration=loan_plan.tenor,
        total_due=loan_plan.total_due, loan_amount=loan_plan.principal, admin_fee=fee,
        disbursed_amount=loan_plan.principal - fee, legacy_contract_no=loan_plan.key,
        notes='; '.join(filter(None, (f'Impor kartu sisa mingguan, baris Excel {loan_plan.row.excel_row}', loan_plan.notes))),
    )
    try:
        loan.save()
    except ValidationError as exc:
        raise ValidationError(f'{loan_plan.key} (baris {loan_plan.row.excel_row}): {"; ".join(exc.messages)}') from exc
    created['loans'] += 1
    importer._write_moved(member, loan_plan, created)
    importer.write_payments(loan, loan_plan, created)


def make_plan(path, book_path, decisions=None, accept_suggestions=False, today=None, expected=None):
    card, other, problems = read_card(path)
    book, _ = buku.read_sheet(book_path)
    return build_plan(card, other, problems, book, importer.existing_keys(), anggota.load_people(), decisions,
                      today or timezone.localdate(), accept_suggestions, expected)


def run(path, book_path, commit, decisions=None, accept_suggestions=False, backup=None, expected=None):
    importer.require_total(commit, expected)
    return importer.execute(make_plan(path, book_path, decisions, accept_suggestions, expected=expected), commit, backup,
                            write_plan, importer.finish_loans)


def report_lines(plan):
    """Baris yang tidak masuk (uang yang hilang dari catatan bila dibiarkan) dan daftar nomor."""
    skipped = [loan for loan in plan.loans if loan.skip_reason]
    lines = ['', '== Baris yang tidak diimpor ==',
             f'{len(skipped)} baris, sisa {_money(sum((loan.row.remaining or ZERO for loan in skipped), ZERO))}']
    lines += [f'  baris {loan.row.excel_row} ({loan.row.raw_no} {loan.row.name}): {loan.skip_reason}; sisa '
              f'{_money(loan.row.remaining or ZERO)}' for loan in skipped]
    only_book = [m for m in plan.members if not m.borrower.card]
    lines += ['', '== Nomor mingguan ==',
              f'{len(plan.members)} orang: {len(plan.members) - len(only_book)} di kartu, {len(only_book)} hanya di buku lama '
              '(dibuat tanpa pinjaman).']
    if plan.next_number:
        lines.append(f'Nomor untuk peminjam baru berikutnya: {plan.next_number:03d}')
    lines += [f'  {getattr(m, "id_week", None) or "tanpa nomor"}: {m.name} (hanya di buku lama)' for m in only_book]
    lines += [f'  {getattr(m, "id_week", None) or "tanpa nomor"}: {m.name} (di Excel bernomor {m.borrower.number:03d})'
              for m in plan.members if m.borrower.card and m.borrower.final != m.borrower.number]
    return lines
