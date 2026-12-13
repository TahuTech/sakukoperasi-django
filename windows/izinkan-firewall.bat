@echo off
rem Klik kanan file ini, pilih "Run as administrator".
netsh advfirewall firewall delete rule name="SakuKoperasi" >nul 2>&1
netsh advfirewall firewall add rule name="SakuKoperasi" dir=in action=allow protocol=TCP localport=8000 profile=private
if errorlevel 1 (
    echo Gagal. Pastikan dijalankan dengan "Run as administrator".
) else (
    echo Firewall sudah mengizinkan HP/laptop di jaringan Private.
)
pause
