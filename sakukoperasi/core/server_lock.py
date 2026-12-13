"""Kunci proses: hanya satu server per folder data, dan restore ditolak selama server jalan."""

import os
from contextlib import contextmanager
from pathlib import Path


class AlreadyRunning(Exception):
    pass


# Dikenali installer Windows (AppMutex) agar update/uninstall tidak menimpa aplikasi yang sedang jalan.
MUTEX_NAME = 'SakuKoperasiServer'
_mutexes = []


def announce_running():
    """Windows: buat mutex bernama yang hidup selama proses ini."""
    if os.name != 'nt':
        return
    import ctypes

    for name in (MUTEX_NAME, f'Global\\{MUTEX_NAME}'):
        _mutexes.append(ctypes.windll.kernel32.CreateMutexW(None, False, name))


@contextmanager
def server_lock(data_dir):
    """Kunci tingkat OS; otomatis lepas bila proses mati, jadi tidak ada file kunci "nyangkut"."""
    path = Path(data_dir) / 'server.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a+b') as handle:
        try:
            if os.name == 'nt':
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise AlreadyRunning('SakuKoperasi sedang berjalan. Tutup dulu aplikasinya.') from exc
        yield
