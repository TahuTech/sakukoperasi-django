"""
Pemeriksaan jam PC (mode lokal). Tanpa internet jam tidak terkoreksi otomatis, sedangkan bunga
yang sudah diposting tidak bisa dihapus. Jadi bunga hanya diposting bila tanggal PC masuk akal.
"""

import json
from datetime import date

from django.conf import settings
from django.db.models import Max
from django.utils import timezone

from .models import Loan, LoanPayment, LoanPenalty, SavingsTransaction

STATE_FILE = 'tanggal_terakhir.json'


def latest_record_date():
    """Tanggal transaksi/pencatatan terakhir di database, atau None bila belum ada."""
    dates = [SavingsTransaction.objects.aggregate(last=Max('transaction_date'))['last']]
    # created_at diisi jam PC saat dicatat; tanggal yang diketik petugas bisa salah ketik ke masa depan.
    for model in (SavingsTransaction, LoanPayment, LoanPenalty, Loan):
        created = model.objects.aggregate(last=Max('created_at'))['last']
        dates.append(timezone.localdate(created) if created else None)
    return max(filter(None, dates), default=None)


def _read_state():
    try:
        data = json.loads((settings.DATA_DIR / STATE_FILE).read_text(encoding='utf-8'))
        return {key: date.fromisoformat(value) for key, value in data.items() if value}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def trust_date(today=None):
    """Catat `today` sebagai tanggal yang benar; pembanding pada pemeriksaan berikutnya."""
    today = today or timezone.localdate()
    accepted = _read_state().get('diterima')
    record = latest_record_date()
    # Data bertanggal "masa depan" yang sudah diperiksa pengurus tidak diperingatkan lagi.
    if record and record > today:
        accepted = max(filter(None, (accepted, record)))
    state = {'tanggal': today.isoformat(), 'diterima': accepted.isoformat() if accepted else None}
    settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
    (settings.DATA_DIR / STATE_FILE).write_text(json.dumps(state), encoding='utf-8')


def clock_problem(today=None):
    """Alasan tanggal PC mencurigakan, atau string kosong bila wajar."""
    today = today or timezone.localdate()
    state = _read_state()
    trusted, accepted = state.get('tanggal'), state.get('diterima')
    record = latest_record_date()

    if record and record > today and not (accepted and record <= accepted):
        return f'Tanggal PC ({today:%d/%m/%Y}) lebih awal dari transaksi terakhir ({record:%d/%m/%Y}).'
    if trusted and today < trusted:
        return f'Tanggal PC ({today:%d/%m/%Y}) lebih awal dari saat aplikasi terakhir dipakai ({trusted:%d/%m/%Y}).'

    # Pembanding lompatan memakai tanggal tepercaya lebih dulu, agar transaksi yang dicatat dengan
    # jam yang salah tidak membuat lompatan itu tampak wajar.
    reference = trusted or record
    if reference and (today - reference).days > settings.MAX_CLOCK_JUMP_DAYS:
        return (
            f'Tanggal PC ({today:%d/%m/%Y}) melompat {(today - reference).days} hari '
            f'dari terakhir dipakai ({reference:%d/%m/%Y}).'
        )
    return ''
