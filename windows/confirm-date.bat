@echo off
setlocal
for %%i in ("%~dp0..") do set "ROOT=%%~fi"
set "PY=%ROOT%\venv\Scripts\python.exe"
if not exist "%PY%" (
    echo Belum di-install. Jalankan dulu windows\install.bat
    pause
    exit /b 1
)
"%PY%" "%ROOT%\sakukoperasi\lokal.py" confirm-date %*
set "HASIL=%ERRORLEVEL%"
rem Jendela ditahan agar pesan (termasuk peringatan backup) sempat dibaca.
pause
exit /b %HASIL%
