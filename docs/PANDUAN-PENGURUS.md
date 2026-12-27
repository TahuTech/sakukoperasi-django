# Panduan SakuKoperasi untuk Pengurus

Aplikasi berjalan di **satu PC koperasi**, tanpa internet. HP dan laptop lain membukanya lewat
**WiFi yang sama**. PC cukup dinyalakan hari Sabtu.

## 1. Pemasangan (sekali saja)

### Windows: pakai installer (disarankan)

Tidak perlu memasang Python dan tidak perlu internet.

1. Salin `SakuKoperasi-Setup.exe` ke PC, lalu klik dua kali. Bila muncul *Windows protected your PC*,
   klik **More info → Run anyway** (installer belum bertanda tangan digital). Pakai hanya file dari
   pengelola aplikasi.
2. Centang **Jalankan otomatis** bila diinginkan.
3. Di akhir pemasangan, biarkan **Jalankan SakuKoperasi sekarang** tercentang. Di jendela yang muncul,
   ketik nama pengguna dan password admin Anda sendiri.
4. Pastikan WiFi berprofil **Private** (lihat bagian Firewall). Aturan firewall sudah dipasang otomatis.

Di desktop ada shortcut **SakuKoperasi**, **Backup SakuKoperasi**, dan **Restore SakuKoperasi**.
*Konfirmasi Tanggal*, *Pengaturan*, *Folder Data*, dan *Panduan* ada di Start Menu → SakuKoperasi.
Di mana pun panduan ini menyebut `start.bat`, `backup.bat`, `restore.bat`, atau `confirm-date.bat`,
pakai shortcut yang sesuai.

**Data** (database, backup, kunci, pengaturan `.env`) ada di `C:\ProgramData\SakuKoperasi`, terpisah dari
program. Update maupun uninstall **tidak menghapusnya**.

**Update:** tutup aplikasi, lalu jalankan installer yang baru. Tidak perlu uninstall.

**Sebelumnya memasang lewat `install.bat`?** Jalankan backup, matikan autostart lama
(`windows\autostart.bat off`), pasang dengan installer, lalu **Restore** dari file backup tadi.

### Tanpa installer (Windows atau Linux)

Kebutuhan: Windows 10 ke atas atau Linux, dan **Python 3.12 atau lebih baru**.

**Windows**

1. Pasang Python dari <https://www.python.org/downloads/>. Saat memasang, centang **Add python.exe to PATH**.
2. Salin folder aplikasi ke PC, mis. `C:\SakuKoperasi`. Jangan taruh di flashdisk atau folder OneDrive.
3. Klik dua kali `windows\install.bat`, lalu buat akun admin saat diminta.
4. Klik kanan `windows\izinkan-firewall.bat` → **Run as administrator** (lihat bagian Firewall).

**Linux** (terminal, di folder aplikasi)

```bash
linux/install.sh
```

Debian/Ubuntu mungkin perlu `sudo apt install python3-venv` lebih dulu.

**Pemasangan tanpa internet.** Pemasangan mengunduh beberapa paket Python. Bila PC koperasi tidak
pernah tersambung internet, siapkan paketnya di komputer lain yang **sistem operasi dan versi Python-nya
sama**, dari folder aplikasi:

```bash
python -m pip download -d vendor -r sakukoperasi/requirements-local.txt
```

Salin seluruh folder aplikasi (termasuk folder `vendor`) ke PC koperasi, lalu jalankan install seperti biasa.

## 2. Rutinitas hari Sabtu

1. Nyalakan PC. **Periksa tanggal dan jam PC.** Tanpa internet jam tidak terkoreksi otomatis, dan tanggal
   yang salah membuat status telat serta bunga salah hitung (transaksi bunga tidak bisa dihapus).
2. Jalankan `windows\start.bat` (Linux: `linux/start.sh`), kecuali sudah jalan otomatis.
3. Biarkan jendelanya terbuka selama dipakai.
4. **Selesai bertugas: tutup aplikasi** (tekan `Ctrl+C` atau tutup jendelanya), tunggu sebentar, baru
   matikan PC. Saat ditutup, aplikasi membuat backup bila ada perubahan.

Setiap kali dijalankan, aplikasi otomatis: membuat backup, memperbarui basis data, memperbarui status
pinjaman telat, dan memposting bunga simpanan untuk semua bulan yang terlewat (tidak akan dobel).

Selama aplikasi jalan, backup otomatis juga dibuat tiap 30 menit bila ada perubahan data. Jadi bila
listrik padam, yang tidak ikut terbackup paling banyak pekerjaan 30 menit terakhir.

> Di Windows, jangan langsung *Shut down* selagi jendela aplikasi masih terbuka: tutup aplikasinya dulu,
> supaya backup terakhir pasti terbuat.

### Peringatan jam

Bila muncul **PERINGATAN JAM** (di jendela aplikasi dan di dasbor), aplikasi tetap bisa dipakai tetapi
**bunga simpanan ditahan**. Ini terjadi bila tanggal PC lebih awal dari transaksi terakhir, atau lebih
dari 35 hari sejak terakhir dipakai.

1. **Jangan input transaksi dulu.** Cek tanggal dan jam PC.
2. Bila **salah**: betulkan, lalu tutup dan jalankan lagi aplikasinya.
3. Bila **benar** (misalnya koperasi memang lama libur): jalankan `windows\confirm-date.bat`
   (`linux/confirm-date.sh`) dan ketik `YA`. Bunga semua bulan yang terlewat lalu diposting.

### Halaman kasir

Transaksi harian dikerjakan di halaman kasir (`http://localhost:8000/` di PC koperasi):

1. Ketik nama, ID, nomor mingguan, atau nomor kontrak di **Cari anggota**, lalu pilih orangnya.
2. Pilih **Bayar angsuran**, **Setor simpanan**, **Tarik sukarela**, **Bayar denda**, atau **Pinjaman baru**.
   Tombol **Bayar denda** muncul bila ada denda belum dibayar; satu denda dibayar penuh sekali simpan
   dan tidak dapat dibatalkan.

Daftar transaksi hari ini menampilkan jam dan petugas. Untuk denda, petugas yang menerima dan jam bayar
dicatat otomatis (dari kasir maupun admin); denda yang dibayar sebelum pembaruan ini tidak punya
keduanya. Pencairan pinjaman tidak mencatat petugas.
3. Tekan **Simpan**, periksa nama dan nominal di layar konfirmasi, lalu **Ya, simpan**.

**Daftar tunggakan.** Tombol **Daftar tunggakan** di beranda kasir menampilkan siapa yang harus ditagih: pinjaman
dikelompokkan menurut lama telat (dihitung dari jatuh tempo terlama yang belum dibayar), dan simpanan wajib terpisah.
"Bayar terakhir" berisi **Tidak tercatat** bila yang ada hanya saldo awal dari Excel tanpa tanggal.
Bisa dicari menurut nama atau alamat, lalu dicetak di kertas A4 (mendatar) dengan tombol **Cetak**; yang tercetak adalah
yang sedang tampil. Halaman ini hanya membaca. Pinjaman yang angsurannya tidak menunggak tetapi masih punya denda, dan
Tanggungan, tidak ada di sini.

Menambah anggota, membuka akun/rekening simpanan, mendaftarkan jaminan, menginput denda,
serta mengatur tarif tetap lewat admin (`/admin/`).

**Akun petugas.** Buat di admin → *Users*, lalu beri izin sesuai tugas. Kasir tidak perlu *Staff status*;
centang itu hanya untuk yang boleh membuka admin (menu Anggota, Laporan, Pengaturan).

| Yang dikerjakan | Izin |
|---|---|
| Mencari anggota | view member |
| Bayar angsuran | view loan, add loan payment |
| Daftar tunggakan | view loan (simpanan wajib: view member savings account) |
| Bayar denda | view loan, view loan penalty, change loan penalty |
| Setor / tarik simpanan | view savings, add savings transaction |
| Pinjaman baru | view loan, add loan |
| Melihat saldo pokok & wajib | view member savings account |
| Melihat denda | view loan penalty |
| Melihat transaksi hari ini | view loan payment, view savings transaction, view loan, view loan penalty |

### Tanggungan (hanya admin)

Admin → *Tanggungan* mencatat kewajiban di luar pinjaman: anggota atau nama, tanggal, jumlah awal, keterangan, dan
riwayat pembayaran (tidak bisa diubah atau dihapus; petugas dan jam tercatat). Tanpa tenor, bunga, denda, atau jatuh
tempo, dan tidak menghalangi anggota meminjam. Hanya akun *Superuser status* yang bisa melihatnya; petugas lain tidak bisa
walau diberi semua izin. Totalnya tampil di dasbor admin, terpisah dari sisa pinjaman, dan tidak tampil di kasir.

### Impor piutang dari Excel (sekali jalan, oleh pengurus teknis)

Memindahkan berkas `piutang bulanan.xlsx` (sheet "Sekarang (2)") ke aplikasi. Berkas Excel dan laporannya berisi
data anggota: **jangan dimasukkan ke repo/GitHub** (sudah diabaikan oleh `.gitignore`).

```
SakuKoperasi.exe impor-piutang "piutang bulanan.xlsx" --dry-run --keluaran laporan-impor
```

(Tanpa installer: `python sakukoperasi/lokal.py impor-piutang ...`. Di bawah, perintah ditulis singkat sebagai
`impor-piutang`.)

1. **Dry-run** tidak menyimpan apa pun. Hasilnya `laporan.txt` (jumlah anggota/pinjaman/pembayaran, sisa tagihan per
   tahun, penyesuaian, pinjaman telat), `tinjauan.csv` (hal yang perlu diputuskan), dan `pinjaman.csv` (per kontrak).
2. Buka `tinjauan.csv`. Untuk baris "perlu_keputusan = ya" (nomor ganda, nama sama beda alamat, nama mirip, tanggal
   bayar tidak jelas, kontrak lama yang masih bersisa padahal ada kontrak baru, dsb.) isi kolom `keputusan` dengan salah
   satu `pilihan`. Kolom `saran` adalah tindakan bila Anda tidak memutuskan.
   `sisa-manual` (sisa di Excel berbeda dari total - angsuran): `hitung` memakai hasil hitungan, `excel` memakai sisa yang
   diketik dan mencatat selisihnya sebagai penyesuaian. Yang tanpa saran harus Anda isi sendiri.
   `tumpang-tindih` (kontrak lama masih bersisa padahal ada yang baru; tanpa saran): `tetap-ditagih` memindah sisanya ke
   Tanggungan, `beda-orang` membuat anggota terpisah dan pinjamannya tetap berjalan, `tutup-lama` menganggapnya lunas,
   `lewati-lama` tidak mengimpornya. `alamat-beda` / `nama-mirip`: `gabung`, `pisah`, atau sebagian saja, mis.
   `gabung:101+150` (hanya kontrak itu yang menjadi satu orang; beberapa kelompok dipisah koma: `gabung:101+150,102+160`).
3. Jalankan ulang dry-run dengan `--keputusan tinjauan.csv` sampai laporan menyatakan "Siap di-commit".
4. `impor-piutang "piutang bulanan.xlsx" --commit --keputusan tinjauan.csv`: backup otomatis dibuat
   dulu (SQLite; di PostgreSQL buat dengan `pg_dump` lalu tambah `--sudah-backup`), lalu semua masuk dalam **satu
   transaksi**. Bila masih ada item belum diputuskan atau ada kesalahan, tidak ada data yang masuk. Mengulang perintah
   aman: kontrak yang sudah masuk (dikenali dari nomor kontrak) dilewati.

Total tagihan tiap pinjaman sama persis dengan kolom total di Excel. Angsuran bulanan dibulatkan ke atas ke Rp1.000 dan
angsuran terakhir menyesuaikan sisanya.

Catatan: nomor di kolom A adalah **nomor kontrak**, disimpan di pinjaman dan bisa dicari di
kasir/admin. Pinjaman bulanan baru mendapat nomor berikutnya otomatis (mulai 1434); nomor melekat pada pinjaman, bukan
anggota. Mulai nomor 1306 kolom nama dan alamat di Excel tertukar dan dibalik otomatis; bila masih ada nama yang sama
dengan nama desa, commit ditolak. Anggota baru diberi ID `IMP-0001`, dst., telepon kosong. Denda (kolom Y) tidak diimpor, hanya dilaporkan.
Baris nomor 0 (tutup tahun) masuk ke **Tanggungan**, bukan pinjaman.
Simpanan tidak dibuat. Status pinjaman dihitung aturan aplikasi seperti biasa (total dibayar dibanding angsuran jatuh
tempo): pinjaman yang masih bersisa lewat jatuh tempo akan berstatus telat walau riwayat bayarnya tanpa tanggal.

#### Urutan impor: bulanan, mingguan, tabungan

1. `impor-piutang` (bulanan) sampai `--commit` selesai.
2. `impor-mingguan`, lalu commit.
3. `impor-tabungan`, lalu commit.

Jalankan dry-run mingguan **sesudah** bulanan di-commit, dan dry-run tabungan sesudah mingguan di-commit. Hanya dengan
urutan itu aplikasi bisa menawarkan anggota yang sudah ada, supaya satu orang tidak menjadi dua anggota. Di luar urutan,
tinjauan memuat `urutan-impor` dan commit ditolak sampai diisi `lanjut`.

`hubungkan-anggota` (mingguan dan tabungan) muncul bila nama di Excel sama atau mirip dengan anggota yang sudah ada;
alamat dan nomor pinjaman calonnya ditampilkan. Tidak ada saran, jadi harus diputuskan: `hubungkan:kontrak-1420` (pemilik
kontrak bulanan itu) atau `hubungkan:mingguan-067` (pemilik nomor mingguan itu) bila orang yang sama, `anggota-baru` bila
orang lain. Semua nomor kontrak milik calon boleh dipakai. `hubungkan:IMP-0012` juga diterima, tetapi kode IMP bergeser
bila keputusan impor bulanan berubah. Penunjuk yang tidak ditemukan atau bukan calon di item itu ditolak. Yang tidak mirip siapa pun dibuatkan anggota baru. Tiap nasabah tabungan terhubung ke
satu anggota sehingga bisa dicari, setor, dan tarik di kasir. Akun simpanan pokok/wajib tidak dibuat otomatis.

#### Piutang mingguan dan tabungan

Langkahnya sama (dry-run, isi `tinjauan.csv`, ulangi, lalu `--commit --keputusan tinjauan.csv`):

```
SakuKoperasi.exe impor-mingguan "Kartu Sisa Piutang Mingguan 2027.xlsx" --buku "Buku Piutang Mingguan 2025.xlsx" --dry-run --total-harapan 1.000.000 --keluaran laporan-impor-mingguan
SakuKoperasi.exe impor-tabungan "Tabungan Nasabah 2025.xlsx" --dry-run --total-harapan 1.000.000 --keluaran laporan-impor-tabungan
```

`--total-harapan` diisi total menurut Excel (angka di atas hanya contoh) dan **wajib untuk commit**. Mingguan: jumlah SISA di
semua baris kartu, termasuk yang dilewati. Tabungan: total saldo akhir nasabah yang diimpor. Bila tidak sama, commit
ditolak walau memakai `--terima-saran`.

**Mingguan** memakai dua berkas:

- **Kartu sisa** (header di baris 4: No, NAMA, ALAMAT, TANGGAL, PINJAMAN, PEMBAYARAN, SISA): sumber pinjaman dan sisanya.
  PEMBAYARAN menjadi satu saldo awal tanpa tanggal. Baris tanpa nomor ("Tutup Tahun ...") dilewati. Bila PINJAMAN -
  PEMBAYARAN tidak sama dengan SISA, commit ditolak: betulkan Excel-nya.
- **Buku lama** (`--buku`): hanya untuk daftar orang dan nomornya. Yang tidak ada di kartu dibuat sebagai anggota dengan
  nomornya, tanpa pinjaman.

**Nomor mingguan melekat pada orang**, tetap selamanya, dan tidak dipakai ulang. Anggota baru tidak punya nomor sampai
pinjaman mingguan pertamanya; setelah ada, nomor tidak bisa diubah dan anggotanya tidak bisa dihapus (hanya
dinonaktifkan). Nomor baru melanjutkan yang terbesar di bawah 400; seri 401-441 khusus peminjam lama.

`nomor-dua-orang` muncul bila satu nomor tercatat atas nama dua orang (beda ejaan seperti Feny/Feni dianggap satu orang).
Tidak ada saran. Orangnya ditandai A dan B di kolom `masalah`; isi `keputusan` dengan pemilik nomor itu, lalu nomor untuk
yang lain:

| Keputusan | Artinya |
|---|---|
| `A B=baru` | A memakai nomor itu, B mendapat nomor berikutnya |
| `B A=kosong` | B memakai nomor itu, A tanpa nomor (hanya bila pinjaman terakhir A lebih dari setahun lalu) |
| `A B=30` | A memakai nomor itu, B memakai nomor 30. Bila B memang tercatat di nomor 30, keduanya disatukan |
| `sama` | A dan B satu orang |

Nomor lama orang yang berganti nomor dicatat di catatan pinjamannya.

**Tabungan** (blok "KARTU SIMPANAN TAHUN 2026"): tiap nasabah mendapat rekening `SJ-001` dst. berisi saldo awal per
1 Januari 2026, lalu satu setoran dan satu penarikan ringkasan bertanggal hari impor.
"Kas Jaga" tidak diimpor. Nasabah bersaldo akhir 0, atau yang namanya hanya ada di kartu 2025, dianggap
sudah tutup dan tidak dibuatkan rekening; `--perlu-dicek "Nama"` tetap mengimpornya dengan saldo 2025 dan tanda
"PERLU DICEK".

## 3. Membuka dari HP atau laptop lain

1. Sambungkan HP ke **WiFi yang sama** dengan PC koperasi.
2. Lihat alamat di jendela aplikasi pada PC, mis. `HP/laptop (WiFi): http://192.168.1.10:8000/kasir/`.
3. Ketik alamat itu di browser HP (lengkap dengan `http://`, bukan `https://`), lalu masuk.

Tips:

- Bila WiFi tanpa internet, HP bisa menawarkan pindah jaringan: pilih **tetap tersambung**. Bila halaman
  tidak terbuka, matikan data seluler sebentar.
- Alamat PC bisa berubah. Minta pengelola router mengunci alamat PC (*DHCP reservation*), lalu simpan
  alamatnya sebagai bookmark di HP.

**Keamanan.** Sambungan di WiFi ini tidak terenkripsi (HTTP). Pakai WiFi yang berpassword, jangan WiFi
umum atau WiFi tamu, beri setiap petugas akun sendiri, dan keluar (logout) setelah selesai di HP.

## 4. Backup

- Otomatis: saat aplikasi dijalankan, tiap 30 menit bila ada perubahan data, dan saat ditutup.
- Manual: jalankan `windows\backup.bat` / `linux/backup.sh` kapan saja, boleh saat aplikasi dipakai.
- Nama file berisi tanggal dan jam: `sakukoperasi-20261212-083000.sqlite3`.
- Disimpan **30 backup terbaru**; yang lebih lama dihapus otomatis. Backup berkala berakhiran
  `-otomatis`, dan hanya 3 terbaru per hari yang disimpan.
- Tanpa pengaturan, backup ada di folder `backup` di PC. **Disarankan ke flashdisk**, agar data selamat
  bila PC rusak:
  1. Buat folder di flashdisk, mis. `BackupKoperasi`.
  2. Buka file `.env` di folder aplikasi dengan Notepad, isi `BACKUP_DIR`:
     - Windows: `BACKUP_DIR=E:\BackupKoperasi`
     - Linux: `BACKUP_DIR=/run/media/NAMA/FLASHDISK/BackupKoperasi`
  3. Tutup dan jalankan lagi aplikasinya.
- Bila flashdisk tidak terpasang, muncul **PERINGATAN** dan backup disimpan di PC. Pasang flashdisk, lalu
  jalankan backup lagi.
- File backup berisi **seluruh data anggota**. Simpan flashdisk di tempat terkunci.

Di PC yang jarang dicek, sesekali buka folder backup dan pastikan ada file bertanggal Sabtu terakhir.

## 5. Restore (mengembalikan data)

Restore **mengganti seluruh data** dengan isi backup. Semua input setelah waktu backup itu hilang.

1. **Tutup aplikasi** (tutup jendelanya). Bila memakai autostart Linux: `systemctl --user stop sakukoperasi`.
2. Jalankan `windows\restore.bat` / `linux/restore.sh`.
3. Pilih nomor backup, lalu ketik `YA`.
4. Jalankan lagi aplikasinya (autostart Linux: `systemctl --user start sakukoperasi`).

Data sebelum restore otomatis dibackup dengan nama berakhiran `-sebelum-restore`, jadi salah pilih masih
bisa dibatalkan dengan restore file tersebut.

Restore dari file lain: `windows\restore.bat "D:\file.sqlite3"` atau `linux/restore.sh /path/file.sqlite3`.

**Pindah ke PC baru:** pasang aplikasi di PC baru, salin file backup terbaru, lalu restore. Akun dan
password ikut kembali.

## 6. Izin firewall

Bila aplikasi bisa dibuka di PC tetapi tidak dari HP, biasanya firewall.

**Windows**

1. Pastikan WiFi berprofil **Private**: Settings → Network & Internet → Wi-Fi → nama WiFi → **Private network**.
2. Klik kanan `windows\izinkan-firewall.bat` → **Run as administrator**.
3. Masih gagal? Mungkin dulu pernah menekan *Cancel* pada jendela izin firewall. Buka *Windows Defender
   Firewall with Advanced Security* → *Inbound Rules*, hapus aturan **Block** bernama *Python*.

**Linux**

```bash
# Ubuntu dan turunannya (ufw)
sudo ufw allow from 192.168.0.0/16 to any port 8000 proto tcp
# Fedora dan turunannya (firewalld)
sudo firewall-cmd --permanent --add-port=8000/tcp && sudo firewall-cmd --reload
```

Sesuaikan `192.168.0.0/16` bila alamat WiFi diawali `10.` (`10.0.0.0/8`).

Pastikan juga router tidak mengaktifkan *AP/Client Isolation*.

## 7. Jalan otomatis saat PC menyala

**Windows:** klik dua kali `windows\autostart.bat`. Aplikasi jalan (jendela diminimalkan) setiap kali
pengguna Windows itu login. Agar tanpa mengetik password, aktifkan login otomatis Windows hanya bila PC
berada di tempat aman. Mematikan: `windows\autostart.bat off`.

**Linux** (systemd):

```bash
linux/autostart.sh
sudo loginctl enable-linger $USER   # agar jalan tanpa perlu login
```

Mematikan: `linux/autostart.sh off`.

Bila folder aplikasi dipindahkan, jalankan autostart sekali lagi.

## 8. Bila ada masalah

| Gejala | Yang dilakukan |
|---|---|
| "SakuKoperasi sedang berjalan" | Aplikasi sudah aktif (cek taskbar). Tidak perlu dijalankan dua kali. |
| "Port 8000 tidak bisa dipakai" | Program lain memakai port itu. Restart PC. |
| HP tidak bisa membuka | Cek WiFi sama, alamat benar, `http://`, lalu bagian Firewall. |
| "PERINGATAN: posting bunga gagal" | Aplikasi tetap bisa dipakai. Foto pesannya, hubungi pengelola. |
| Lupa password admin | Hubungi pengelola: `python sakukoperasi/manage.py changepassword NAMA` dari venv. |

**Jangan** menghapus atau menyalin manual folder `data`: di situ database dan kunci aplikasi.
Gunakan backup dan restore.
