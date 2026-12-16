# Uji installer di Windows (dijalankan CI, butuh hak admin):
# pasang diam-diam → jalankan → login → pasang ulang (update) → data tetap ada → uninstall.
# JANGAN dijalankan di PC koperasi: skrip ini membuat data uji dan meng-uninstall aplikasi.
param([string]$Setup = 'dist\SakuKoperasi-Setup.exe')

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Setup = (Resolve-Path $Setup).Path
$App = Join-Path $env:ProgramFiles 'SakuKoperasi'
$Exe = Join-Path $App 'SakuKoperasi.exe'
$Data = Join-Path $env:ProgramData 'SakuKoperasi'
$Base = 'http://127.0.0.1:8000'
$Password = 'Uji-Installer-2026'
$Logs = New-Item -ItemType Directory -Force 'test-logs'
$EmptyInput = Join-Path $Logs 'kosong.txt'
Set-Content -Path $EmptyInput -Value $null

$Desktop = [Environment]::GetFolderPath('CommonDesktopDirectory')
$Startup = Join-Path ([Environment]::GetFolderPath('CommonStartup')) 'SakuKoperasi.lnk'

function Check($Condition, $Message) {
    if (-not $Condition) { throw "GAGAL: $Message" }
    Write-Host "ok   $Message"
}

function Install($Name, [string[]]$Extra = @()) {
    $arguments = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=$Logs\$Name.log") + $Extra
    (Start-Process $Setup -ArgumentList $arguments -PassThru -Wait).ExitCode
}

function FirewallRules { @(Get-NetFirewallRule -DisplayName 'SakuKoperasi' -ErrorAction SilentlyContinue) }

function Start-App($Name) {
    # Tanpa Python di PATH: membuktikan program tidak bergantung pada Python di PC.
    $path = $env:PATH
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
    try {
        $process = Start-Process $Exe -ArgumentList 'start' -PassThru -RedirectStandardInput $EmptyInput `
            -RedirectStandardOutput "$Logs\$Name.out" -RedirectStandardError "$Logs\$Name.err"
    } finally { $env:PATH = $path }

    foreach ($attempt in 1..90) {
        if ($process.HasExited) { break }
        try {
            Invoke-WebRequest "$Base/admin/login/" -TimeoutSec 5 | Out-Null
            return $process
        } catch { Start-Sleep -Seconds 1 }
    }
    Get-Content "$Logs\$Name.out", "$Logs\$Name.err" | Write-Host
    throw "GAGAL: aplikasi tidak bisa dibuka ($Name)"
}

function Stop-App($Process) {
    Stop-Process -Id $Process.Id -Force
    $Process.WaitForExit()
}

function Get-Token {
    $body = @{ username = 'admin'; password = $Password } | ConvertTo-Json
    (Invoke-RestMethod "$Base/api/auth/token/" -Method Post -ContentType 'application/json' -Body $body).token
}

function Test-LoginPage {
    $page = Invoke-WebRequest "$Base/admin/login/" -SessionVariable session
    Check ($page.Content -match 'login-card') 'halaman login tampil'
    $css = [regex]::Match($page.Content, '/static/core/admin-theme[^"]*').Value
    Check ((Invoke-WebRequest "$Base$css").StatusCode -eq 200) "file statis tersaji ($css)"
    $token = $session.Cookies.GetCookies($Base)['csrftoken'].Value
    $form = @{ csrfmiddlewaretoken = $token; username = 'admin'; password = $Password; next = '/admin/' }
    $result = Invoke-WebRequest "$Base/admin/login/" -Method Post -Body $form -WebSession $session `
        -Headers @{ Referer = "$Base/admin/login/"; Origin = $Base }
    Check ($result.Content -match 'sk-card') 'login admin lewat HTTP berhasil'
}

function Test-Kasir {
    $login = Invoke-WebRequest "$Base/" -SessionVariable kasir
    Check ($login.Content -match 'Masuk kasir') '"/" mengarah ke halaman masuk kasir'
    foreach ($asset in 'kasir\.[^"]*css', 'kasir\.[^"]*js') {
        $path = [regex]::Match($login.Content, "/static/kasir/$asset").Value
        Check ($path -and (Invoke-WebRequest "$Base$path").StatusCode -eq 200) "aset kasir tersaji ($path)"
    }
    $cssPath = [regex]::Match($login.Content, '/static/kasir/kasir\.[^"]*css').Value
    $css = (Invoke-WebRequest "$Base$cssPath").Content
    $font = [regex]::Match($css, 'fonts/[^"]+\.woff2').Value
    Check ($font -and (Invoke-WebRequest "$Base/static/kasir/$font").StatusCode -eq 200) "font lokal tersaji ($font)"
    $token = $kasir.Cookies.GetCookies($Base)['csrftoken'].Value
    $form = @{ csrfmiddlewaretoken = $token; username = 'admin'; password = $Password }
    $beranda = Invoke-WebRequest "$Base/kasir/masuk/" -Method Post -Body $form -WebSession $kasir `
        -Headers @{ Referer = "$Base/kasir/masuk/"; Origin = $Base }
    Check ($beranda.Content -match 'Uang masuk hari ini') 'login kasir dan beranda tampil'
}

Write-Host '--- pasang'
Check ((Install 'pasang' @('/TASKS=autostart')) -eq 0) 'installer selesai'
Check (Test-Path $Exe) 'program terpasang di Program Files'
Check (Test-Path "$Data\.env") 'file pengaturan dibuat di ProgramData'
foreach ($name in 'SakuKoperasi', 'Backup SakuKoperasi', 'Restore SakuKoperasi') {
    Check (Test-Path (Join-Path $Desktop "$name.lnk")) "shortcut desktop: $name"
}
Check (Test-Path $Startup) 'shortcut jalan otomatis dibuat'
$rules = FirewallRules
Check ($rules.Count -eq 1) 'satu aturan firewall'
Check ("$($rules[0].Profile)" -eq 'Private') 'aturan firewall hanya untuk jaringan private'
Check (($rules[0] | Get-NetFirewallPortFilter).LocalPort -eq '8000') 'aturan firewall port 8000'

Write-Host '--- jalankan pertama kali'
$env:DEFAULT_ADMIN_PASSWORD = $Password
$process = Start-App 'pertama'
$env:DEFAULT_ADMIN_PASSWORD = $null
Test-LoginPage
Test-Kasir
$lan = (Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' } | Select-Object -First 1).IPAddress
Check ((Invoke-WebRequest "http://${lan}:8000/admin/login/").StatusCode -eq 200) "bisa dibuka lewat IP jaringan ($lan)"

$headers = @{ Authorization = "Token $(Get-Token)" }
$member = @{ id_member = 'CI-1'; name = 'Anggota Uji Installer'; address = 'x'; phone_number = '1' } | ConvertTo-Json
Invoke-RestMethod "$Base/api/members/" -Method Post -ContentType 'application/json' -Headers $headers -Body $member | Out-Null
Check (Test-Path "$Data\data\sakukoperasi.sqlite3") 'database ada di luar folder program'
Check (-not (Test-Path "$App\data")) 'tidak ada data di folder program'

Write-Host '--- update saat aplikasi masih jalan'
Check ((Install 'saat-jalan') -ne 0) 'installer menolak menimpa aplikasi yang sedang jalan'
Check ((Invoke-WebRequest "$Base/admin/login/").StatusCode -eq 200) 'aplikasi tetap jalan'
Stop-App $process

Write-Host '--- update dengan pasang ulang'
Add-Content "$Data\.env" '# penanda-ubahan-pengurus'
$secret = (Get-FileHash "$Data\data\secret_key").Hash
Check ((Install 'update') -eq 0) 'update selesai'
Check ((Get-FileHash "$Data\data\secret_key").Hash -eq $secret) 'SECRET_KEY tidak berubah'
Check ((Get-Content "$Data\.env") -contains '# penanda-ubahan-pengurus') '.env tidak ditimpa'
Check (Test-Path $Startup) 'pilihan jalan otomatis diingat'
Check ((FirewallRules).Count -eq 1) 'aturan firewall tidak dobel'

$process = Start-App 'sesudah-update'
Test-LoginPage
Test-Kasir
$headers = @{ Authorization = "Token $(Get-Token)" }
$found = Invoke-RestMethod "$Base/api/members/?search=CI-1" -Headers $headers
Check ($found.count -eq 1) 'data anggota tetap ada sesudah update'
Stop-App $process

Write-Host '--- impor Excel dari program terpasang (membuktikan openpyxl ikut terpasang)'
$xlsx = Join-Path $env:TEMP 'impor-uji.xlsx'
$script = "import openpyxl; wb = openpyxl.Workbook(); wb.active.title = 'Sekarang (2)'; ws = wb.active; " +
    "ws.append(['no anggota', 'tanggal', 'alamat', 'nama', 'cicilan', 'pinjaman', 'bunga', 'total'] + ['p%d' % i for i in range(1, 13)]); " +
    "import datetime; ws.append([9001, datetime.datetime(2024, 1, 1), 'Dusun Uji', 'Uji Impor', 6, 600000, None, 672000]); wb.save(r'$xlsx')"
python -c $script
Check ($LASTEXITCODE -eq 0) 'berkas Excel uji dibuat'
$report = Join-Path $env:TEMP 'impor-uji-laporan'
$null | & $Exe impor-piutang $xlsx --dry-run --keluaran $report
Check ($LASTEXITCODE -eq 0) 'perintah impor-piutang (dry-run) berhasil'
Check (Test-Path (Join-Path $report 'laporan.txt')) 'laporan impor dibuat'

Write-Host '--- backup dan restore dari program terpasang'
$null | & $Exe backup
Check ($LASTEXITCODE -eq 0) 'perintah backup berhasil'
$latest = Get-ChildItem "$Data\backup\*.sqlite3" | Sort-Object Name | Select-Object -Last 1
Check ($null -ne $latest) 'file backup ada di ProgramData'
$null | & $Exe restore --yes $latest.FullName
Check ($LASTEXITCODE -eq 0) 'perintah restore berhasil'

Write-Host '--- uninstall'
Start-Process "$App\unins000.exe" -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART' -Wait
# Uninstaller melanjutkan kerja dari salinannya di folder temp, jadi ditunggu.
foreach ($attempt in 1..60) { if (-not (Test-Path $Exe)) { break }; Start-Sleep -Seconds 1 }
Check (-not (Test-Path $Exe)) 'program terhapus'
Check (-not (Test-Path (Join-Path $Desktop 'SakuKoperasi.lnk'))) 'shortcut terhapus'
Check (-not (Test-Path $Startup)) 'jalan otomatis terhapus'
Check ((FirewallRules).Count -eq 0) 'aturan firewall terhapus'
Check (Test-Path "$Data\data\sakukoperasi.sqlite3") 'database tetap ada'
Check (Test-Path "$Data\data\secret_key") 'SECRET_KEY tetap ada'
Check (Test-Path "$Data\.env") '.env tetap ada'
Check (@(Get-ChildItem "$Data\backup\*.sqlite3").Count -gt 0) 'backup tetap ada'

Write-Host 'SEMUA UJI INSTALLER LULUS'
exit 0
