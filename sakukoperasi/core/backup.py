"""Backup & restore database SQLite (mode lokal)."""

import hashlib
import re
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

KEEP_BACKUPS = 30
# Backup berkala & saat ditutup. Hanya beberapa terbaru per hari yang disimpan, agar dalam 30 slot
# riwayat tetap mencakup banyak minggu, bukan habis oleh satu hari yang sibuk.
AUTO_LABEL = 'otomatis'
AUTO_KEEP_PER_DAY = 3
PREFIX = 'sakukoperasi-'
NAME_PATTERN = re.compile(rf'^{PREFIX}(\d{{8}}-\d{{6}})(?:-(\d+))?(?:-[a-z-]+)?\.sqlite3$')
REQUIRED_TABLES = {'django_migrations', 'member_member'}


class BackupError(Exception):
    pass


@dataclass
class BackupResult:
    path: Path
    warning: str = ''


def list_backups(folder):
    """File backup buatan aplikasi di `folder`, dari yang terlama ke terbaru."""
    found = []
    for path in Path(folder).glob(f'{PREFIX}*.sqlite3'):
        match = NAME_PATTERN.match(path.name)
        if match:
            found.append(((match[1], int(match[2] or 1)), path))
    return [path for _, path in sorted(found)]


def fingerprint(database):
    """
    Sidik isi data, untuk mengetahui apakah ada perubahan sejak backup terakhir.
    Sesi & waktu login diabaikan: orang yang hanya login tidak mengubah data koperasi.
    """
    digest = hashlib.sha256()
    with closing(sqlite3.connect(database, timeout=30)) as db:
        db.execute('BEGIN')  # satu snapshot untuk semua tabel
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        for table in tables:
            if table == 'django_session':
                continue
            columns = [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]
            if table == 'auth_user':
                columns.remove('last_login')
            selected = ', '.join(f'"{column}"' for column in columns)
            digest.update(table.encode())
            for row in db.execute(f'SELECT {selected} FROM "{table}" ORDER BY rowid'):
                digest.update(repr(row).encode())
    return digest.hexdigest()


def _new_path(folder, label):
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    suffix = f'-{label}' if label else ''
    # Nomor urut lanjut dari backup terakhir pada detik yang sama agar urutannya tetap benar.
    numbers = [
        int(match[2] or 1)
        for match in (NAME_PATTERN.match(path.name) for path in Path(folder).glob(f'{PREFIX}{stamp}*'))
        if match
    ]
    counter = f'-{max(numbers) + 1}' if numbers else ''
    return Path(folder) / f'{PREFIX}{stamp}{counter}{suffix}.sqlite3'


def _copy_database(source, destination):
    """Salin database dengan backup API SQLite (konsisten walau aplikasi sedang menulis)."""
    with closing(sqlite3.connect(source, timeout=30)) as src, closing(sqlite3.connect(destination)) as dst:
        src.backup(dst)
        # Hasil backup harus satu file utuh (tanpa -wal) agar aman dipindah lewat flashdisk.
        dst.execute('PRAGMA journal_mode=DELETE')
        if dst.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise BackupError(f'Hasil backup rusak: {destination}')


def _backup_into(source, folder, label):
    final = _new_path(folder, label)
    partial = final.with_suffix('.part')
    try:
        _copy_database(source, partial)
        partial.replace(final)
    finally:
        partial.unlink(missing_ok=True)
    return final


def _thin_auto(folder, newest):
    """Sisakan AUTO_KEEP_PER_DAY backup otomatis pada hari yang sama dengan `newest`."""
    day = NAME_PATTERN.match(newest.name)[1][:8]
    same_day = [
        path for path in list_backups(folder)
        if path != newest and path.name.endswith(f'-{AUTO_LABEL}.sqlite3') and NAME_PATTERN.match(path.name)[1][:8] == day
    ]
    for path in same_day[:max(len(same_day) - (AUTO_KEEP_PER_DAY - 1), 0)]:
        path.unlink(missing_ok=True)


def _prune(folder, keep, newest):
    if newest.name.endswith(f'-{AUTO_LABEL}.sqlite3'):
        _thin_auto(folder, newest)
    others = [path for path in list_backups(folder) if path != newest]
    # `newest` tidak pernah dihapus, sekalipun jam PC mundur sehingga namanya tampak paling lama.
    for path in others[:max(len(others) - (keep - 1), 0)]:
        path.unlink(missing_ok=True)


def create_backup(source, target_dir, fallback_dir, label='', keep=KEEP_BACKUPS):
    """
    Backup `source` ke `target_dir`. Bila folder itu tidak ada atau gagal ditulis, simpan di
    `fallback_dir` dan isi `warning`. Menyisakan `keep` backup terbaru di folder yang dipakai.
    """
    source, target_dir, fallback_dir = Path(source), Path(target_dir), Path(fallback_dir)
    if not source.is_file():
        raise BackupError(f'Database tidak ditemukan: {source}')

    warning = ''
    if target_dir != fallback_dir:
        # Folder tujuan tidak dibuat otomatis: bila flashdisk tidak terpasang, path-nya bisa saja
        # mengarah ke disk PC dan backup tampak "berhasil" padahal tidak ada di flashdisk.
        if not target_dir.is_dir():
            warning = f'Folder backup "{target_dir}" tidak ditemukan.'
        else:
            try:
                path = _backup_into(source, target_dir, label)
                _prune(target_dir, keep, path)
                return BackupResult(path)
            except (OSError, sqlite3.Error, BackupError) as exc:
                warning = f'Gagal menulis ke "{target_dir}": {exc}.'
        warning += f' Backup disimpan di PC ini: {fallback_dir}'

    try:
        fallback_dir.mkdir(parents=True, exist_ok=True)
        path = _backup_into(source, fallback_dir, label)
        _prune(fallback_dir, keep, path)
    except (OSError, sqlite3.Error) as exc:
        raise BackupError(f'Backup gagal: {exc}') from exc
    return BackupResult(path, warning)


def validate_backup(path):
    """Pastikan file adalah database SakuKoperasi yang utuh, tanpa mengubahnya."""
    path = Path(path)
    if not path.is_file():
        raise BackupError(f'File tidak ditemukan: {path}')
    try:
        with closing(sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)) as db:
            healthy = db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    except sqlite3.Error as exc:
        raise BackupError(f'File bukan database yang valid: {path} ({exc})') from exc
    if not healthy or not REQUIRED_TABLES <= tables:
        raise BackupError(f'File bukan backup SakuKoperasi yang utuh: {path}')


def restore_backup(backup_file, database, target_dir, fallback_dir):
    """
    Ganti `database` dengan isi `backup_file`. Data sekarang dibackup lebih dulu.
    Aplikasi harus dalam keadaan berhenti (dijaga oleh pemanggil).

    Mengembalikan BackupResult data sebelum restore, atau None bila belum ada database.
    """
    backup_file, database = Path(backup_file), Path(database)
    validate_backup(backup_file)
    database.parent.mkdir(parents=True, exist_ok=True)

    # Disalin dulu: backup "sebelum restore" bisa memicu penghapusan backup lama, termasuk sumbernya.
    staged = database.with_name(f'{database.name}.restore')
    shutil.copyfile(backup_file, staged)
    try:
        previous = None
        if database.exists():
            try:
                previous = create_backup(database, target_dir, fallback_dir, label='sebelum-restore')
            except BackupError as exc:
                # Database sekarang rusak: simpan file mentahnya, restore tetap dilanjutkan.
                previous = _keep_damaged(database, Path(fallback_dir), exc)

        for suffix in ('-wal', '-shm'):
            database.with_name(database.name + suffix).unlink(missing_ok=True)
        staged.replace(database)
    finally:
        staged.unlink(missing_ok=True)
    return previous


def _keep_damaged(database, folder, reason):
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    copy = folder / f'rusak-{stamp}.sqlite3'
    shutil.copyfile(database, copy)
    wal = database.with_name(f'{database.name}-wal')
    if wal.exists():
        shutil.copyfile(wal, copy.with_name(f'{copy.name}-wal'))
    return BackupResult(copy, f'{reason} Salinan mentah database lama disimpan di {copy}')
