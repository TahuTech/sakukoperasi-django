@echo off
setlocal
for %%i in ("%~dp0..") do set "ROOT=%%~fi"
set "PY=%ROOT%\venv\Scripts\python.exe"
set "TARGET=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\SakuKoperasi.bat"

if /i "%~1"=="off" (
    if exist "%TARGET%" del "%TARGET%"
    echo Autostart dimatikan.
    pause
    exit /b 0
)
if not exist "%PY%" (
    echo Belum di-install. Jalankan dulu windows\install.bat
    pause
    exit /b 1
)
> "%TARGET%" echo @start "SakuKoperasi" /min "%ROOT%\windows\start.bat"
if errorlevel 1 (
    echo Gagal membuat autostart.
    pause
    exit /b 1
)
echo Autostart aktif: aplikasi jalan setiap kali pengguna ini login ke Windows.
pause
