@echo off
setlocal
for %%i in ("%~dp0..") do set "ROOT=%%~fi"
set "PY=%ROOT%\venv\Scripts\python.exe"

set "BASEPY="
py -3 -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>&1 && set "BASEPY=py -3"
if not defined BASEPY python -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>&1 && set "BASEPY=python"
if not defined BASEPY (
    echo Butuh Python 3.12 atau lebih baru. Unduh di https://www.python.org/downloads/
    goto :gagal
)

if not exist "%PY%" %BASEPY% -m venv "%ROOT%\venv"
if not exist "%PY%" goto :gagal

rem Folder vendor berisi paket yang sudah diunduh: install tanpa internet.
if exist "%ROOT%\vendor\" (
    "%PY%" -m pip install --no-index --find-links "%ROOT%\vendor" -r "%ROOT%\sakukoperasi\requirements-local.txt"
) else (
    "%PY%" -m pip install -r "%ROOT%\sakukoperasi\requirements-local.txt"
)
if errorlevel 1 goto :gagal

if not exist "%ROOT%\.env" copy "%ROOT%\.env.lokal.example" "%ROOT%\.env" >nul
"%PY%" "%ROOT%\sakukoperasi\lokal.py" setup
if errorlevel 1 goto :gagal

echo.
echo Selesai. Jalankan aplikasi dengan windows\start.bat
pause
exit /b 0

:gagal
echo.
echo Install gagal. Baca pesan di atas.
pause
exit /b 1
