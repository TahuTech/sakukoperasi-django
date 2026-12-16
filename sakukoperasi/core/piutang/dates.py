"""
Membaca tanggal dari teks bebas di Excel: komentar sel pembayaran ("Administrator:\\n21 September 2024")
dan tanggal pinjam yang tertulis sebagai teks ("6-Mei-23"). Ejaan bulan Indonesia dan Inggris, termasuk
salah ketik ringan. Tanggal yang tidak bisa dipastikan TIDAK ditebak: hasilnya `unclear`.
"""

import difflib
import re
from dataclasses import dataclass
from datetime import date

MONTHS = {
    'januari': 1, 'january': 1, 'jan': 1,
    'februari': 2, 'pebruari': 2, 'february': 2, 'feb': 2,
    'maret': 3, 'march': 3, 'mar': 3,
    'april': 4, 'apr': 4,
    'mei': 5, 'may': 5,
    'juni': 6, 'june': 6, 'jun': 6,
    'juli': 7, 'july': 7, 'jul': 7,
    'agustus': 8, 'august': 8, 'agus': 8, 'agu': 8, 'ags': 8, 'aug': 8,
    'september': 9, 'sept': 9, 'sep': 9,
    'oktober': 10, 'october': 10, 'okt': 10, 'oct': 10,
    'november': 11, 'nopember': 11, 'nov': 11,
    'desember': 12, 'december': 12, 'des': 12, 'dec': 12,
}
_NAMES = list(MONTHS)
# hari + nama bulan + tahun (4 atau 2 digit), dengan atau tanpa pemisah: "21 September 2024", "6-Mei-23", "30sept 23".
_DATE = re.compile(r'(?<!\d)(\d{1,2})\s*[-/.]?\s*([A-Za-z]{3,})\.?\s*[-/.,]?\s*(\d{4}|\d{2})(?!\d)')
# Baris pertama komentar Excel berisi nama pengisi ("Administrator:"); tidak dipakai.
_AUTHOR = re.compile(r'^[^\d:\n]{1,40}:\s*$')


def month_number(token):
    """Nomor bulan dari ejaan `token`, atau None bila tidak ada satu bulan yang jelas."""
    token = token.lower()
    if token in MONTHS:
        return MONTHS[token]
    if len(token) < 3:
        return None
    months = {MONTHS[name] for name in difflib.get_close_matches(token, _NAMES, n=4, cutoff=0.75)}
    return months.pop() if len(months) == 1 else None


def find_dates(text):
    """(tanggal-tanggal valid yang berbeda, ada kandidat yang bukan tanggal nyata, potongan teks tanggal)."""
    found, invalid, spans, position = set(), False, [], 0
    while True:
        match = _DATE.search(text, position)
        if not match:
            break
        month = month_number(match.group(2))
        if month is None:
            position = match.start() + 1  # "5 Angsuran 25 Maret 2023": tanggalnya mulai di "25"
            continue
        year = int(match.group(3))
        year += 2000 if year < 100 else 0
        try:
            found.add(date(year, month, int(match.group(1))))
        except ValueError:
            invalid = True
        spans.append(match.span())
        position = match.end()
    return sorted(found), invalid, spans


@dataclass(frozen=True)
class Comment:
    kind: str  # 'none' | 'date' | 'unclear'
    date: date | None = None
    extra: str = ''  # isi komentar selain tanggal (mis. "Pelunasan"), untuk catatan pembayaran
    body: str = ''


def parse_comment(raw):
    """Komentar sel pembayaran → tanggal bayar. Tanpa komentar/hanya nama pengisi: `none` (tanpa tanggal)."""
    lines = [line.strip() for line in (raw or '').replace('\r', '').split('\n') if line.strip()]
    if lines and _AUTHOR.match(lines[0]) and 'lunas' not in lines[0].lower():
        lines = lines[1:]
    body = ' '.join(lines)
    if not body:
        return Comment('none')

    dates, invalid, spans = find_dates(body)
    rest = body
    for start, end in reversed(spans):
        rest = rest[:start] + ' ' + rest[end:]
    extra = body if re.sub(r'[\s:,.\-]+', '', rest) else ''
    if len(dates) == 1 and not invalid:
        return Comment('date', dates[0], extra, body)
    return Comment('unclear', None, extra, body)


def parse_date_text(text):
    """Tanggal dari teks seperti "6-Mei-23"; None bila tidak ada tepat satu tanggal yang jelas."""
    dates, invalid, _ = find_dates(str(text))
    return dates[0] if len(dates) == 1 and not invalid else None
