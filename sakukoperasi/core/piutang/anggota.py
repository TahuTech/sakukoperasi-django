"""
Menghubungkan nama di Excel dengan anggota yang sudah ada, dipakai impor mingguan dan tabungan.

Nama yang sama atau mirip TIDAK dihubungkan otomatis dan tidak diberi saran: pengurus memilih
"hubungkan:<id_member>" atau "anggota-baru" di tinjauan.
"""

import difflib
import re
from dataclasses import dataclass, field

from core.models import Loan, Member, Savings, SavingsProduct

from .reader import normalize_text

NEW = 'anggota-baru'
LINK = 'hubungkan:'
SKIP = 'lewati'
CLOSE_WORD = 0.82
# Sapaan dan awalan umum yang sering ada di satu buku tetapi tidak di buku lain.
NOISE = {'h', 'hj', 'haji', 'hajah', 'pak', 'bapak', 'bu', 'ibu', 'mas', 'mbak', 'moch', 'moh', 'much', 'muh',
         'mochamad', 'mohammad', 'muhammad', 'muhamad'}


@dataclass
class Person:
    """Anggota yang sudah ada di aplikasi."""
    pk: int
    id_member: str
    id_week: int | None
    name: str
    address: str = ''
    is_active: bool = True
    loans: list = field(default_factory=list)  # label pinjaman, untuk membantu pengurus mengenali orangnya
    has_weekly: bool = False
    has_voluntary: bool = False

    def describe(self):
        details = [self.address or 'tanpa alamat', 'pinjaman ' + ', '.join(self.loans) if self.loans else 'tanpa pinjaman']
        if not self.is_active:
            details.append('nonaktif')
        return f'{self.id_member} "{self.name}" ({"; ".join(details)})'


def load_people():
    loans, weekly = {}, set()
    for loan in Loan.objects.order_by('loan_date', 'pk'):
        labels = loans.setdefault(loan.member_id, [])
        if loan.loan_type != Loan.LoanType.WEEKLY:
            labels.append(f'bulanan {loan.legacy_contract_no or loan.number_label}')
        elif loan.member_id not in weekly:  # semua pinjaman mingguan seorang anggota bernomor sama
            weekly.add(loan.member_id)
            labels.append(f'mingguan {loan.loan_number or "tanpa nomor"}')
    voluntary = set(
        Savings.objects.filter(product__code=SavingsProduct.VOLUNTARY, nasabah__member__isnull=False)
        .values_list('nasabah__member_id', flat=True)
    )
    return [
        Person(m.pk, m.id_member, int(m.id_week) if m.id_week else None, m.name, m.address, m.is_active, loans.get(m.pk, []),
               m.pk in weekly, m.pk in voluntary)
        for m in Member.objects.order_by('id_member')
    ]


def _variants(name):
    """Kata-kata nama tanpa sapaan; "Budi / Ani" juga dibandingkan sebagai "Budi" dan "Ani"."""
    result = []
    for part in {name, *re.split(r'[/,&]|\bdan\b', name)}:
        words = normalize_text(part).split()
        words = [word for word in words if len(word) > 1 and word not in NOISE] or words
        if words:
            result.append(words)
    return result


def _close(a, b):
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= CLOSE_WORD


def is_similar(a, b):
    """Sama, salah ketik ringan, atau semua kata nama yang lebih pendek ada di nama yang lebih panjang."""
    for x in _variants(a):
        for y in _variants(b):
            short, long = sorted((x, y), key=len)
            if _close(''.join(x), ''.join(y)) or all(any(_close(word, other) for other in long) for word in short):
                return True
    return False


def similar_people(names, people):
    return [person for person in people if any(is_similar(name, person.name) for name in names)]


def ask(items, key, rows, name, address, linkable, blocked=(), blocked_reason='', taken=''):
    """
    Item tinjauan `hubungkan-anggota`. Mengembalikan (anggota yang dipilih atau None, dilewati?).
    `blocked`: mirip tetapi tidak bisa dihubungkan; ditampilkan agar tidak menjadi anggota kedua diam-diam.
    `taken`: alasan anggota baru tidak mungkin (nomornya sudah dimiliki orang lain di aplikasi).
    """
    if not linkable and not blocked:
        return None, False
    issue = f'"{name}" ({address or "tanpa alamat"}) mirip dengan anggota yang sudah ada: '
    issue += '; '.join(person.describe() for person in [*linkable, *blocked]) + '.'
    if blocked:
        issue += f' Tidak bisa dihubungkan: {", ".join(p.id_member for p in blocked)} ({blocked_reason}).'
    if taken:
        issue += f' {taken}'
    allowed = [*(re.escape(LINK + person.id_member) for person in linkable), *([] if taken else [NEW]),
               *([SKIP] if blocked or taken else [])]
    choice = items.add('hubungkan-anggota', key, rows, name, issue, '', True, '|'.join(allowed))
    return next((p for p in linkable if choice == LINK + p.id_member), None), choice == SKIP


def imported_before(*kinds):
    """True bila semua jenis impor (`monthly`/`weekly`) sudah pernah masuk."""
    done = set(
        Loan.objects.filter(loan_rate_table__isnull=True).exclude(legacy_contract_no='')
        .values_list('loan_type', flat=True).distinct()
    )
    return set(kinds) <= done


def check_order(items, *kinds):
    """Urutan impor: bulanan, mingguan, tabungan. Di luar urutan, orang yang sama bisa menjadi dua anggota."""
    missing = [label for kind, label in (('monthly', 'bulanan'), ('weekly', 'mingguan'))
               if kind in kinds and not imported_before(kind)]
    if missing:
        items.add('urutan-impor', 'urutan', [], '',
                  f'Impor {" dan ".join(missing)} belum masuk. Urutannya bulanan, mingguan, tabungan, supaya satu orang '
                  'tidak menjadi dua anggota.', '', True, r'lanjut')
