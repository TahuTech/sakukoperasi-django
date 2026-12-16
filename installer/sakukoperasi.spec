# PyInstaller, mode folder. Jalankan dari root repo setelah `collectstatic`:
#   pyinstaller --noconfirm installer/sakukoperasi.spec
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

SOURCE = Path(SPECPATH).parent / 'sakukoperasi'
sys.path.insert(0, str(SOURCE))

if not (SOURCE / 'staticfiles' / 'staticfiles.json').is_file():
    raise SystemExit('Jalankan dulu: python manage.py collectstatic (dengan DJANGO_DEBUG=false).')

# Django memuat modul lewat nama (string), jadi tidak terdeteksi otomatis: kumpulkan seluruhnya.
hiddenimports = []
for package in ('django', 'rest_framework', 'django_filters', 'whitenoise', 'waitress', 'sakukoperasi', 'core', 'tzdata',
                'openpyxl', 'et_xmlfile'):
    hiddenimports += collect_submodules(
        package,
        # Test dan backend database yang tidak dipakai tidak ikut.
        filter=lambda name: not name.startswith(('core.test', 'django.db.backends.postgresql')),
    )

datas = []
for package in ('django', 'rest_framework', 'django_filters', 'tzdata', 'openpyxl'):
    datas += collect_data_files(package)
datas += [
    (str(SOURCE / 'core' / 'templates'), 'core/templates'),
    (str(SOURCE / 'staticfiles'), 'staticfiles'),
]

analysis = Analysis(
    [str(SOURCE / 'lokal.py')],
    pathex=[str(SOURCE)],
    hiddenimports=hiddenimports,
    datas=datas,
    excludes=['psycopg', 'psycopg_binary', 'gunicorn', 'tkinter'],
)
executable = EXE(
    PYZ(analysis.pure),
    analysis.scripts,
    exclude_binaries=True,
    name='SakuKoperasi',
    console=True,  # jendela ini menampilkan alamat akses dan peringatan
    upx=False,
)
COLLECT(executable, analysis.binaries, analysis.datas, name='SakuKoperasi', upx=False)
