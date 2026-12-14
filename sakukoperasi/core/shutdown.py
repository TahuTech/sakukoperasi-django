"""Menangkap penutupan aplikasi agar backup terakhir sempat dibuat."""

import os
import signal

# CTRL_CLOSE (jendela ditutup), CTRL_LOGOFF, CTRL_SHUTDOWN.
WINDOWS_CLOSE_EVENTS = (2, 5, 6)
_console_handler = None


def install_stop_handlers(on_console_close):
    """
    Sinyal stop (systemd, terminal ditutup, Ctrl+Break) diubah menjadi SystemExit, sehingga server
    berhenti rapi dan kode penutup jalan. Menutup jendela konsol Windows tidak mengirim sinyal dan
    proses langsung dimatikan, jadi `on_console_close` dijalankan dari handler konsol.
    """
    stop_signals = [getattr(signal, name) for name in ('SIGTERM', 'SIGHUP', 'SIGBREAK') if hasattr(signal, name)]

    def stop(signum, frame):
        for number in stop_signals:
            signal.signal(number, signal.SIG_IGN)  # sinyal kedua tidak boleh memotong backup
        raise SystemExit(0)

    for number in stop_signals:
        # Dijalankan dengan nohup: SIGHUP memang sengaja diabaikan.
        if signal.getsignal(number) != signal.SIG_IGN:
            signal.signal(number, stop)

    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes

        def handler(event):
            if event in WINDOWS_CLOSE_EVENTS:
                on_console_close()
            return False  # lanjutkan ke penanganan bawaan

        global _console_handler  # referensi harus tetap hidup selama proses jalan
        _console_handler = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)(handler)
        ctypes.windll.kernel32.SetConsoleCtrlHandler(_console_handler, True)
