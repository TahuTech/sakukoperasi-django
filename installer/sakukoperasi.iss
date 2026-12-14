; Installer Windows SakuKoperasi (Inno Setup 6.3+). Bangun hasil PyInstaller dulu, lalu:
;   ISCC /DAppVersion=1.0.0 installer\sakukoperasi.iss
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "SakuKoperasi"
#define AppExe "SakuKoperasi.exe"
; Data sengaja di luar folder program agar update dan uninstall tidak menghapusnya.
#define DataDir "{commonappdata}\SakuKoperasi"

[Setup]
; AppId tidak boleh diganti: dari sinilah installer mengenali pemasangan lama saat update.
AppId={{6E0B7C3A-9D4F-4B1E-8A57-2C91F0D4A6B8}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
; Admin dibutuhkan untuk Program Files dan aturan firewall.
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
OutputBaseFilename=SakuKoperasi-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExe}
; Aplikasi harus ditutup dulu sebelum update/uninstall (lihat core/server_lock.py).
AppMutex=SakuKoperasiServer,Global\SakuKoperasiServer

[Tasks]
Name: "autostart"; Description: "Jalankan otomatis setiap kali Windows dinyalakan (setelah login)"; Flags: unchecked

[InstallDelete]
; Buang modul versi lama agar tidak tercampur dengan versi baru.
Type: filesandordirs; Name: "{app}\_internal"
; Dibuat ulang di [Icons] bila opsinya dipilih (pilihan diingat saat update).
Type: files; Name: "{commonstartup}\{#AppName}.lnk"

[Files]
Source: "..\dist\SakuKoperasi\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\docs\PANDUAN-PENGURUS.md"; DestDir: "{app}"; DestName: "PANDUAN.txt"; Flags: ignoreversion
Source: "..\.env.lokal.example"; DestDir: "{#DataDir}"; DestName: ".env"; Flags: onlyifdoesntexist uninsneveruninstall

[Dirs]
; Semua akun Windows di PC ini harus bisa menulis database & backup.
Name: "{#DataDir}"; Permissions: users-modify; Flags: uninsneveruninstall

[Icons]
Name: "{commondesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Parameters: "start"; WorkingDir: "{app}"
Name: "{commondesktop}\Backup {#AppName}"; Filename: "{app}\{#AppExe}"; Parameters: "backup --pause"; WorkingDir: "{app}"
Name: "{commondesktop}\Restore {#AppName}"; Filename: "{app}\{#AppExe}"; Parameters: "restore --pause"; WorkingDir: "{app}"
Name: "{commonprograms}\{#AppName}\{#AppName}"; Filename: "{app}\{#AppExe}"; Parameters: "start"; WorkingDir: "{app}"
Name: "{commonprograms}\{#AppName}\Backup"; Filename: "{app}\{#AppExe}"; Parameters: "backup --pause"; WorkingDir: "{app}"
Name: "{commonprograms}\{#AppName}\Restore"; Filename: "{app}\{#AppExe}"; Parameters: "restore --pause"; WorkingDir: "{app}"
Name: "{commonprograms}\{#AppName}\Konfirmasi Tanggal"; Filename: "{app}\{#AppExe}"; Parameters: "confirm-date --pause"; WorkingDir: "{app}"
Name: "{commonprograms}\{#AppName}\Pengaturan"; Filename: "{sys}\notepad.exe"; Parameters: """{#DataDir}\.env"""
Name: "{commonprograms}\{#AppName}\Folder Data"; Filename: "{#DataDir}"
Name: "{commonprograms}\{#AppName}\Panduan"; Filename: "{sys}\notepad.exe"; Parameters: """{app}\PANDUAN.txt"""
Name: "{commonstartup}\{#AppName}"; Filename: "{app}\{#AppExe}"; Parameters: "start"; WorkingDir: "{app}"; Flags: runminimized; Tasks: autostart

[Run]
; Hapus dulu agar update tidak menumpuk aturan yang sama.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#AppName}"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""{#AppName}"" dir=in action=allow program=""{app}\{#AppExe}"" protocol=TCP localport=8000 profile=private"; Flags: runhidden; StatusMsg: "Memasang aturan firewall..."
; Start pertama meminta pembuatan akun admin.
Filename: "{app}\{#AppExe}"; Parameters: "start"; Description: "Jalankan {#AppName} sekarang (membuat akun admin)"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#AppName}"""; Flags: runhidden; RunOnceId: "FirewallRule"
