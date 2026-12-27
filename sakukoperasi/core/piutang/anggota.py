"""
Menghubungkan nama di Excel dengan anggota yang sudah ada, dipakai impor mingguan dan tabungan.

Nama yang sama atau mirip TIDAK dihubungkan otomatis dan tidak diberi saran: pengurus memilih
"hubungkan:<penunjuk>" atau "anggota-baru" di tinjauan.

Penunjuk yang stabil: `kontrak-1420` (pemilik kontrak itu) dan `mingguan-067` (pemilik nomor mingguan itu). ID anggota
(`IMP-0012`) juga diterima, tetapi bergeser bila keputusan penggabungan di impor bulanan berubah.
"""

import difflib
import re
from dataclasses import dataclass, field

from core.models import Loan, Member, Savings, SavingsProduct

from .reader import normalize_text

NEW = 'anggota-baru'
LINK = 'hubungkan:'
SKIP = 'lewati'
EXCEL_NAME = 'Nama di Excel: '  # di catatan pinjaman, bila anggotanya memakai nama dari kontrak lain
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
    contracts: list = field(default_factory=list)  # nomor kontrak bulanan, lalu pengenal pinjaman mingguan; terbaru dulu
    aliases: list = field(default_factory=list)  # nama lain orang ini di Excel
    has_weekly: bool = False
    has_voluntary: bool = False

    @property
    def pointer(self):
        """Penunjuk yang tetap menunjuk orang ini walau impor sebelumnya diulang dengan keputusan lain."""
        if self.contracts and not (self.id_week and self.contracts[0].startswith('M')):
            return f'kontrak-{self.contracts[0]}'
        return f'mingguan-{self.id_week:03d}' if self.id_week else self.id_member

    def matches(self, pointer):
        kind, _, value = pointer.upper().partition('-')
        if kind == 'KONTRAK':
            return value in (contract.upper() for contract in self.contracts)
        if kind == 'MINGGUAN':
            return value.isdigit() and int(value) == self.id_week
        return pointer.upper() == self.id_member.upper()

    def describe(self):
        details = [self.address or 'tanpa alamat', *(f'juga tercatat "{name}"' for name in self.aliases), 'pinjaman ' + ', '.join(self.loans) if self.loans else 'tanpa pinjaman']
        if not self.is_active:
            details.append('nonaktif')
        return f'{self.id_member} "{self.name}" ({"; ".join(details)})'


def load_people():
    loans, weekly, contracts, aliases = {}, set(), {}, {}
    for loan in Loan.objects.order_by('loan_date', 'pk'):
        labels = loans.setdefault(loan.member_id, [])
        if loan.legacy_contract_no:
            is_weekly = loan.loan_type == Loan.LoanType.WEEKLY
            contracts.setdefault(loan.member_id, {}).setdefault(is_weekly, []).insert(0, loan.legacy_contract_no)
        for note in loan.notes.split('; '):
            names = aliases.setdefault(loan.member_id, [])
            if note.startswith(EXCEL_NAME) and note[len(EXCEL_NAME):] not in names:
                names.append(note[len(EXCEL_NAME):])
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
               [number for is_weekly in (False, True) for number in contracts.get(m.pk, {}).get(is_weekly, [])],
               aliases.get(m.pk, []), m.pk in weekly, m.pk in voluntary)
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
    return [person for person in people if any(is_similar(name, other) for name in names for other in (person.name, *person.aliases))]


def _pointer_problem(pointer, target, people, linkable, blocked, blocked_reason):
    """Alasan penunjuk ditolak; kosong bila menunjuk salah satu calon."""
    owner = target or next((p for p in people if p.matches(pointer)), None)
    if owner is None:
        kind, _, value = pointer.partition('-')
        what = {'kontrak': f'tidak ada anggota dengan nomor kontrak {value}',
                'mingguan': f'tidak ada anggota dengan nomor mingguan {value}'}.get(
                    kind.lower(), f'anggota "{pointer}" tidak ditemukan')
        return f'{what}.'
    if owner in linkable:
        return ''
    reason = blocked_reason if owner in blocked else 'namanya tidak mirip, atau sudah dihubungkan ke baris lain'
    return f'{owner.id_member} "{owner.name}" bukan calon di item ini ({reason}).'


def ask(items, key, rows, name, address, people, linkable, blocked=(), blocked_reason='', taken=''):
    """
    Item tinjauan `hubungkan-anggota`. Mengembalikan (anggota yang dipilih atau None, dilewati?).
    `blocked`: mirip tetapi tidak bisa dihubungkan; ditampilkan agar tidak menjadi anggota kedua diam-diam.
    `people`: semua anggota, untuk menjelaskan penunjuk yang salah.
    `taken`: alasan anggota baru tidak mungkin (nomornya sudah dimiliki orang lain di aplikasi).
    """
    decision = items.decision(key)
    pointer = decision[len(LINK):] if decision.startswith(LINK) else ''
    if not linkable and not blocked and not pointer:
        return None, False
    issue = f'"{name}" ({address or "tanpa alamat"}) '
    if linkable or blocked:
        issue += 'mirip dengan anggota yang sudah ada: '
        issue += '; '.join(person.describe() for person in [*linkable, *blocked]) + '.'
    else:  # keputusan lama tidak boleh hilang diam-diam dan menjadi anggota baru
        issue += 'tidak mirip dengan anggota mana pun, tetapi diputuskan untuk dihubungkan.'
    if blocked:
        issue += f' Tidak bisa dihubungkan: {", ".join(p.id_member for p in blocked)} ({blocked_reason}).'
    if taken:
        issue += f' {taken}'
    others = [*([] if taken else [NEW]), *([SKIP] if blocked or taken else [])]
    target = next((p for p in linkable if p.matches(pointer)), None) if pointer else None
    problem = _pointer_problem(pointer, target, people, linkable, blocked, blocked_reason) if pointer else ''
    choice = items.add(
        'hubungkan-anggota', key, rows, name, issue, '', True, '|'.join([re.escape(LINK) + '.+', *others]),
        label=' / '.join([*(LINK + person.pointer for person in linkable), *others]), problem=problem)
    return (None if problem else target), choice == SKIP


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
