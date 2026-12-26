"""Laporan dry-run/commit: ringkasan teks, daftar tinjauan (CSV), dan daftar pinjaman (CSV)."""

import csv
from collections import Counter, defaultdict

from .plan import ZERO, _money, total_line

REVIEW_COLUMNS = ['kunci', 'kode', 'baris_excel', 'no_kontrak', 'nama', 'masalah', 'perlu_keputusan',
                  'pilihan', 'saran', 'keputusan']
LOAN_COLUMNS = ['no_kontrak', 'baris_excel', 'nama', 'tanggal_pinjam', 'tenor', 'pinjaman', 'total_tagihan',
                'angsuran', 'dibayar', 'sisa', 'status', 'saldo_awal_tanpa_tanggal', 'pembayaran_bertanggal',
                'kelebihan_dipotong', 'pembulatan_ditambahkan', 'ditutup_saat_impor', 'dipindah_ke_tanggungan', 'penyesuaian_sisa', 'sisa_hitung_excel', 'sisa_kolom_excel', 'dilewati']


def write_review_csv(plan, path):
    with open(path, 'w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.writer(handle)
        writer.writerow(REVIEW_COLUMNS)
        for item in plan.items:
            writer.writerow([
                item.key, item.code, ' '.join(map(str, item.rows)), item.contracts, item.name, item.issue,
                'ya' if item.needs_decision else 'tidak (info)', item.choices if item.needs_decision else '',
                item.suggestion, item.decision,
            ])


def write_loans_csv(plan, path):
    with open(path, 'w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.writer(handle)
        writer.writerow(LOAN_COLUMNS)
        for loan in plan.loans:
            opening = sum((p.amount for p in loan.payments if p.undated), ZERO)
            dated = sum(1 for p in loan.payments if not p.undated and not p.closing)
            writer.writerow([
                loan.row.raw_no, loan.row.excel_row, loan.row.name, loan.loan_date, loan.tenor, loan.principal,
                loan.total_due, loan.installment, loan.paid, loan.final_remaining if loan.final_status else loan.remaining,
                loan.final_status, opening, dated, loan.excess, loan.dust, loan.closed_amount,
                loan.moved_amount, loan.adjusted, loan.row.calculated, loan.row.remaining, loan.skip_reason,
            ])


def excel_check(plan):
    """Angka mentah Excel untuk dicocokkan, sebelum keputusan tinjauan apa pun diterapkan."""
    def positive(plans):
        return [p.row.calculated for p in plans if p.row.calculated and p.row.calculated > 0]

    loans, tanggungan = positive(plan.loans), positive(plan.tanggungan)
    lines = [
        f'Baris terbaca: {plan.rows_read}',
        f'Sisa pinjaman {plan.kind} (total - angsuran yang masih positif): {_money(sum(loans, ZERO))} '
        f'dari {len(loans)} pinjaman',
    ]
    if plan.kind != 'bulanan':
        return [*lines, total_line(sum(loans, ZERO), plan.expected)]
    return lines + [
        f'Sisa Tanggungan: {_money(sum(tanggungan, ZERO))}',
        f'Jumlah keduanya: {_money(sum(loans + tanggungan, ZERO))}',
    ]


def overlap_totals(plan):
    """Nasib kontrak lama yang masih bersisa: dipindah, ditutup, dipisah, dilewati, atau belum diputuskan."""
    rows = (
        ('Dipindah ke Tanggungan (tetap-ditagih)', [loan.moved_amount for loan in plan.loans if loan.moved_amount]),
        ('Ditutup, dianggap lunas (tutup-lama)', [loan.closed_amount for loan in plan.loans if loan.closed_amount]),
        ('Tetap berjalan sebagai anggota terpisah (beda-orang)', [loan.remaining for loan in plan.loans if loan.split]),
        ('Belum diputuskan, tidak ikut dihitung di bawah', [loan.remaining for loan in plan.loans if loan.pending]),
    )
    return [f'{label}: {len(amounts)} pinjaman, {_money(sum(amounts, ZERO))}' for label, amounts in rows]


def summary(plan, counts, committed, backup_path='', title='LAPORAN IMPOR PIUTANG BULANAN', extra=()):
    creatable = plan.creatable_loans()
    lines = [title, f'Mode: {"COMMIT (data masuk)" if committed else "DRY-RUN (tidak ada yang disimpan)"}']
    if backup_path:
        lines.append(f'Backup sebelum commit: {backup_path}')
    lines += ['', '== Cocokkan dengan Excel (sebelum keputusan tinjauan) =='] + excel_check(plan)
    if plan.swapped_from_row:
        lines.append(f'Kolom nama dan alamat ditukar mulai baris {plan.swapped_from_row} sampai akhir.')
    if plan.blockers:
        lines += ['', '== COMMIT DITOLAK: berkas tidak terbaca dengan benar ==', *plan.blockers]
    lines += ['', '== Kontrak lama yang masih bersisa (tumpang tindih) =='] + overlap_totals(plan)
    skipped = [loan for loan in plan.loans if loan.skip_reason]
    existing = [loan for loan in plan.loans if loan.existing]
    lines += [
        '',
        '== Ringkasan ==',
        f'Baris kontrak dibaca: {plan.rows_read} (baris kosong dilewati: {plan.blank_rows}, '
        f'baris tanpa nomor kontrak: {len(plan.skipped)})',
        f'Anggota baru: {counts["members"] if counts else "-"}  | kelompok memakai anggota yang sudah ada: '
        f'{sum(1 for m in plan.members if m.member_id)}',
        f'Pinjaman diimpor: {len(creatable)}  | sudah ada (dilewati): {len(existing)}  | dilewati: {len(skipped)}',
        f'Jaminan dibuat: {counts["jaminan"] if counts else "-"}',
        f'Pembayaran dibuat: {counts["payments"] if counts else "-"}',
    ]
    opening_loans = [loan for loan in creatable if loan.has_opening_balance]
    opening_total = sum((p.amount for loan in creatable for p in loan.payments if p.undated), ZERO)
    dated = [p for loan in creatable for p in loan.payments if not p.undated and not p.closing]
    lines += [
        f'  - pembayaran bertanggal: {len(dated)} ({_money(sum((p.amount for p in dated), ZERO))})',
        f'  - saldo awal tanpa tanggal: {len(opening_loans)} pinjaman ({_money(opening_total)})',
    ]

    lines += extra
    lines += ['', '== Sisa tagihan per tahun pinjam ==']
    per_year = defaultdict(lambda: [0, ZERO])
    for loan in creatable:
        remaining = loan.final_remaining if loan.final_status else loan.remaining
        per_year[loan.loan_date.year][0] += 1
        per_year[loan.loan_date.year][1] += remaining
    for year in sorted(per_year):
        lines.append(f'{year}: {per_year[year][0]:>4} pinjaman, sisa {_money(per_year[year][1])}')
    lines.append(f'Total sisa: {_money(sum((v[1] for v in per_year.values()), ZERO))}')
    if plan.unresolved:
        lines.append('(sementara: item yang belum diputuskan dihitung memakai saran)')
    moved = [(member, loan) for member in plan.members for loan in member.loans if loan.moved_amount]
    if plan.tanggungan or moved:
        lines += ['', '== Tanggungan (terpisah dari pinjaman) ==']
    for item in plan.tanggungan:
        lines.append(f'{item.row.name}: {item.notes}, jumlah awal {_money(item.principal)}, sudah dibayar '
                     f'{_money(item.paid)}, sisa {_money(item.remaining)}{" (sudah ada, dilewati)" if item.existing else ""}')
    for member, loan in moved:
        lines.append(f'{member.name}: sisa pinjaman lama, nomor kontrak {loan.key}, {_money(loan.moved_amount)}')
    if plan.tanggungan or moved:
        total = sum([item.remaining for item in plan.tanggungan] + [loan.moved_amount for _, loan in moved], ZERO)
        lines.append(f'Total sisa Tanggungan: {_money(total)}')

    statuses = Counter(loan.final_status for loan in creatable if loan.final_status)
    lines += ['', '== Status akhir (aturan aplikasi, dihitung dari total dibayar vs angsuran jatuh tempo) =='] + [
        f'{status}: {total}' for status, total in sorted(statuses.items())
    ]
    late = [loan for loan in creatable if loan.final_status == 'telat']
    late_open = [loan for loan in late if loan.has_opening_balance]
    late_none = [loan for loan in late if not loan.payments]
    lines += [
        f'Telat: {len(late)}; di antaranya punya saldo awal tanpa tanggal: {len(late_open)}, tanpa riwayat bayar sama '
        f'sekali: {len(late_none)}.',
        'CATATAN: status telat hanya melihat total dibayar dibanding angsuran jatuh tempo, bukan tanggal bayar. '
        'Riwayat tanpa tanggal tidak membuat telat; pinjaman yang masih bersisa lewat jatuh tempo memang telat '
        'menurut aturan aplikasi. Daftar lengkap: pinjaman.csv.',
    ]

    excess = [loan for loan in creatable if loan.excess > 0]
    dust = [loan for loan in creatable if loan.dust > 0]
    adjusted = [loan for loan in creatable if loan.adjusted > 0]
    lines += [
        '', '== Penyesuaian ==',
        f'Dibayar melebihi tagihan di Excel (dipotong sampai lunas): {len(excess)} pinjaman, selisih '
        f'{_money(sum((loan.excess for loan in excess), ZERO))}',
        f'Lunas di Excel tetapi tersisa pembulatan angsuran (ditambahkan ke pembayaran terakhir): {len(dust)} '
        f'pinjaman, {_money(sum((loan.dust for loan in dust), ZERO))}',
        f'Disesuaikan ke sisa yang diketik di Excel: {len(adjusted)} pinjaman, '
        f'{_money(sum((loan.adjusted for loan in adjusted), ZERO))}',
    ]

    blocking = [item for item in plan.items if item.needs_decision]
    lines += ['', '== Tinjauan =='] + [
        f'{code}: {total}' for code, total in sorted(Counter(item.code for item in plan.items).items())
    ]
    lines.append(f'Butuh keputusan: {len(blocking)}; belum diputuskan/tidak valid: {len(plan.unresolved)}')
    for item in plan.unresolved[:50]:
        lines.append(f'  [{item.code}] baris {" ".join(map(str, item.rows))}: {item.issue} '
                     f'{item.error or "(belum ada keputusan)"}')
    if len(plan.unresolved) > 50:
        lines.append(f'  ... dan {len(plan.unresolved) - 50} lainnya (lihat tinjauan.csv)')
    if plan.skipped:
        lines += ['', '== Baris tanpa nomor kontrak =='] + [f'baris {s.excel_row}: {s.reason}' for s in plan.skipped]
    lines.append('')
    lines.append(
        'COMMIT DITOLAK: berkas tidak terbaca dengan benar, lihat daftar di atas.' if plan.blockers else
        'COMMIT DITOLAK sampai semua item "butuh keputusan" diisi di kolom keputusan (atau pakai --terima-saran; item tanpa saran tetap harus diputuskan sendiri).'
        if plan.unresolved else 'COMMIT DITOLAK sampai --total-harapan diberikan.'
        if plan.kind != 'bulanan' and plan.expected is None else 'Siap di-commit.'
    )
    return '\n'.join(lines) + '\n'
