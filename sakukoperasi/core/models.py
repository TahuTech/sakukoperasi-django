import calendar
import re
from datetime import timedelta
from decimal import ROUND_CEILING, Decimal

from django.conf import settings
from django.db import IntegrityError, models, transaction
from django.db.models import IntegerField, Max, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Cast, Coalesce
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.utils import timezone


# Jumlah percobaan ulang saat ID otomatis bentrok karena request bersamaan.
ID_GENERATION_RETRIES = 10


def save_with_generated_ids(generate_ids, do_save):
    """
    Simpan instance yang memiliki ID berurutan hasil `Max() + 1`.

    Dua request bersamaan bisa menghasilkan ID yang sama; constraint unique di DB
    akan menolak salah satunya (IntegrityError). Dalam kasus itu ID dihitung ulang
    dan penyimpanan dicoba lagi. `generate_ids` mengembalikan True jika ada ID yang
    dibuat otomatis; jika tidak, bentrok bukan berasal dari generator sehingga tidak di-retry.
    """
    for attempt in range(ID_GENERATION_RETRIES):
        has_generated_ids = generate_ids()
        try:
            # Savepoint agar transaksi luar tetap bisa dipakai setelah IntegrityError.
            with transaction.atomic():
                do_save()
            return
        except IntegrityError:
            if not has_generated_ids or attempt == ID_GENERATION_RETRIES - 1:
                raise


def next_sequence(queryset, field):
    """Nilai numerik terbesar dari `field` (CharField berisi angka) + 1."""
    max_id = (
        queryset.filter(**{f'{field}__regex': r'^\d+$'})
        .annotate(id_num=Cast(field, IntegerField()))
        .aggregate(max_id=Max('id_num'))['max_id']
        or 0
    )
    return max_id + 1


OLD_WEEKLY_NUMBERS = range(401, 442)  # peminjam lama; tidak pernah diberikan ke orang baru


def next_weekly_number(reserved=()):
    """
    Nomor mingguan berikutnya: lanjut dari yang terbesar di bawah 400, melewati yang sudah dipakai. Nomor melekat
    pada orang dan tidak dipakai ulang, jadi nomor di pinjaman lama juga dianggap terpakai.
    """
    used = set(reserved)
    for values in (
        Member.objects.filter(id_week__isnull=False).values_list('id_week', flat=True),
        Loan.objects.filter(loan_type=Loan.LoanType.WEEKLY).exclude(loan_number='').values_list('loan_number', flat=True),
    ):
        used.update(int(value) for value in values)
    start = max((number for number in used if number < 400), default=0) + 1
    for number in range(start, 1000):
        if number not in used and number not in OLD_WEEKLY_NUMBERS:
            return number
    raise ValidationError('Nomor mingguan sudah mencapai batas maksimal 999.')


def add_months(value, months):
    """Tambah `months` bulan; tanggal di-clamp ke akhir bulan (31 Jan + 1 bulan = 28/29 Feb)."""
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


MONTHLY_INTEREST = Decimal('2')  # persen per bulan, flat


def monthly_total(amount, months):
    """Total tagihan pinjaman bulanan: pinjaman × (1 + tenor × 2%)."""
    return Decimal(amount) * (100 + months * MONTHLY_INTEREST) / 100


def monthly_installment(total, months):
    """Angsuran bulanan dibulatkan ke atas ke Rp1.000; angsuran terakhir menyesuaikan sisanya."""
    return (Decimal(total) / months / 1000).to_integral_value(rounding=ROUND_CEILING) * 1000


def rupiah(amount):
    """Format Rupiah Indonesia: Rp 1.250.000 (pemisah ribuan titik)."""
    if amount is None:
        return '-'
    return f"Rp {amount:,.0f}".replace(',', '.')


def positive_amount_validator(label):
    return MinValueValidator(Decimal('0.01'), f'{label} harus lebih dari 0.')


class Member(models.Model):
    id_member = models.CharField(max_length=50, unique=True, verbose_name='ID Anggota')
    id_week = models.CharField(
        max_length=3,
        unique=True,
        null=True,
        blank=True,
        verbose_name='ID Mingguan',
        help_text='Diberikan otomatis saat pinjaman mingguan pertama, lalu tetap. Kosong bila belum pernah meminjam.',
        validators=[RegexValidator(r'^\d{3}$', 'ID mingguan harus tepat 3 digit (001-999).')],
    )
    id_month = models.CharField(
        max_length=4,
        unique=True,
        blank=True,
        verbose_name='ID Bulanan',
        validators=[RegexValidator(r'^\d{4}$', 'ID bulanan harus tepat 4 digit (0001-9999).')],
    )
    name = models.CharField(max_length=255, verbose_name='Nama')
    address = models.TextField(verbose_name='Alamat')
    phone_number = models.CharField(max_length=20, verbose_name='Nomor Telepon')
    # Anggota yang keluar dinonaktifkan, bukan dihapus, agar riwayat keuangan tetap utuh.
    is_active = models.BooleanField(default=True, verbose_name='Aktif')
    inactive_date = models.DateField(null=True, blank=True, verbose_name='Tanggal Nonaktif')

    def __str__(self):
        return f"{self.id_member} - {self.name}"

    class Meta:
        verbose_name = 'Anggota'
        verbose_name_plural = 'Anggota'

    def _check_weekly_number(self):
        if self._state.adding:
            return
        current = Member.objects.filter(pk=self.pk).values_list('id_week', flat=True).first()
        if current and current != self.id_week:
            raise ValidationError({'id_week': f'Nomor mingguan {current} melekat pada anggota ini dan tidak dapat diubah.'})

    def clean(self):
        if self.id_week and str(self.id_week).isdigit():
            self.id_week = f'{int(self.id_week):03d}'
        self.id_week = self.id_week or None
        self._check_weekly_number()

    def delete(self, *args, **kwargs):
        if self.id_week:
            raise models.ProtectedError('Anggota yang punya nomor mingguan tidak dapat dihapus; nonaktifkan saja.', {self})
        return super().delete(*args, **kwargs)

    def deactivate(self, on_date=None):
        self.is_active = False
        self.inactive_date = on_date or timezone.localdate()
        self.save(update_fields=['is_active', 'inactive_date'])

    def save(self, *args, **kwargs):
        self.id_week = self.id_week or None  # kosong = NULL, supaya tidak dianggap nomor ganda
        auto_month = not self.id_month

        if self.id_week:
            if not str(self.id_week).isdigit():
                raise ValidationError({'id_week': 'ID mingguan harus berisi hanya angka.'})
            normalized = int(self.id_week)
            if normalized < 1 or normalized > 999:
                raise ValidationError({'id_week': 'ID mingguan harus antara 001 dan 999.'})
            self.id_week = f"{normalized:03d}"
        self._check_weekly_number()

        if not auto_month:
            if not str(self.id_month).isdigit():
                raise ValidationError({'id_month': 'ID bulanan harus berisi hanya angka.'})
            normalized_month = int(self.id_month)
            if normalized_month < 1 or normalized_month > 9999:
                raise ValidationError({'id_month': 'ID bulanan harus antara 0001 dan 9999.'})
            self.id_month = f"{normalized_month:04d}"

        def generate_ids():
            if auto_month:
                next_month = next_sequence(Member.objects.all(), 'id_month')
                if next_month > 9999:
                    raise ValidationError({'id_month': 'ID bulanan sudah mencapai batas maksimal 9999.'})
                self.id_month = f"{next_month:04d}"
            return auto_month

        save_with_generated_ids(generate_ids, lambda: super(Member, self).save(*args, **kwargs))


class LoanRule(models.Model):
    class LoanType(models.TextChoices):
        WEEKLY = 'weekly', 'Mingguan'
        MONTHLY = 'monthly', 'Bulanan'

    loan_type = models.CharField(
        max_length=10,
        choices=LoanType.choices,
        unique=True,
    )
    max_loan_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        help_text='Maksimal jumlah pinjaman',
    )
    max_installments = models.PositiveIntegerField(
        help_text='Jumlah maksimal cicilan',
    )
    interest_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        help_text='Bunga pinjaman dalam persen (%)',
    )

    def __str__(self):
        return f"{self.get_loan_type_display()} - Maks {self.max_loan_amount} / {self.max_installments}x cicilan"
    
    class Meta:
        verbose_name = 'Aturan Pinjaman'
        verbose_name_plural = 'Aturan Pinjaman'


class LoanRateTable(models.Model):
    loan_rule = models.ForeignKey(
        LoanRule,
        on_delete=models.CASCADE,
        related_name='rate_tables',
        help_text='Aturan pinjaman (mingguan atau bulanan)',
    )
    loan_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        help_text='Jumlah pokok pinjaman',
    )
    installment_count = models.PositiveIntegerField(
        help_text='Jumlah cicilan (minggu untuk pinjaman mingguan, bulan untuk bulanan)',
    )
    installment_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        help_text='Besar angsuran per periode (minggu/bulan)',
    )
    admin_fee = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=0,
        help_text='Biaya administrasi',
    )

    class Meta:
        unique_together = ('loan_rule', 'loan_amount', 'installment_count')
        verbose_name = 'Tabel Tarif Pinjaman'
        verbose_name_plural = 'Tabel Tarif Pinjaman'

    def __str__(self):
        return (
            f"{self.loan_rule.get_loan_type_display()} {self.loan_amount} / {self.installment_count}x "
            f"→ angsuran {self.installment_amount}, admin {self.admin_fee}"
        )

    def clean(self):
        if not self.loan_rule_id:
            return
        rule = self.loan_rule
        errors = {}
        if self.loan_amount is not None and self.loan_amount > rule.max_loan_amount:
            errors['loan_amount'] = f'Melebihi maksimal pinjaman {rule.get_loan_type_display().lower()} ({rule.max_loan_amount}).'
        if self.installment_count is not None and self.installment_count > rule.max_installments:
            errors['installment_count'] = f'Melebihi maksimal cicilan ({rule.max_installments}x).'
        if self.admin_fee is not None and self.loan_amount is not None and self.admin_fee >= self.loan_amount:
            errors['admin_fee'] = 'Biaya admin harus lebih kecil dari jumlah pinjaman.'
        if errors:
            raise ValidationError(errors)


class Jaminan(models.Model):
    class JenisPenjamin(models.TextChoices):
        BPKB = 'bpkb', 'BPKB'
        SURAT_TANAH = 'surat_tanah', 'Surat Tanah'
        LAINNYA = 'lainnya', 'Lainnya'

    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name='jaminan',
        verbose_name='Nomor Anggota',
    )
    jenis_penjamin = models.CharField(
        max_length=20,
        choices=JenisPenjamin.choices,
        verbose_name='Jenis Penjamin',
    )
    keterangan = models.TextField(
        blank=True,
        verbose_name='Keterangan',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.member.id_member} - {self.get_jenis_penjamin_display()}"

    class Meta:
        verbose_name = 'Jaminan'
        verbose_name_plural = 'Jaminan'


LAST_EXCEL_CONTRACT = 1433  # nomor kontrak bulanan terakhir di Excel; aplikasi melanjutkan dari sini


def next_contract_no():
    """Nomor kontrak bulanan terbesar + 1. Akhiran seperti "1237A" atau "1051-2" dihitung sebagai 1237 / 1051."""
    used = (
        Loan.objects.filter(loan_type=LoanRule.LoanType.MONTHLY)
        .exclude(legacy_contract_no='')
        .values_list('legacy_contract_no', flat=True)
    )
    numbers = [int(match.group()) for match in (re.match(r'\d+', number) for number in used) if match]
    return str(max(numbers + [LAST_EXCEL_CONTRACT]) + 1)


class LoanQuerySet(models.QuerySet):
    def with_totals(self):
        """Anotasi total pembayaran & denda belum dibayar (subquery, aman dari duplikasi join)."""
        zero = Value(Decimal('0'), output_field=models.DecimalField(max_digits=15, decimal_places=2))

        def total(model, extra=None):
            rows = model.objects.filter(loan=OuterRef('pk'), **(extra or {}))
            return Coalesce(
                Subquery(rows.values('loan').annotate(total=Sum('amount')).values('total')[:1]),
                zero,
            )

        return self.annotate(
            annotated_total_paid=total(LoanPayment),
            annotated_unpaid_penalties=total(LoanPenalty, {'is_paid': False}),
        )


class Loan(models.Model):
    """
    Pinjaman mingguan atau bulanan.

    Nilai pinjaman di-snapshot dari LoanRateTable saat dibuat, sehingga perubahan tarif
    tidak mengubah pinjaman yang sudah berjalan. Pembayaran bebas nominal; status dihitung
    dari total pembayaran dibanding angsuran yang sudah jatuh tempo.
    """

    LoanType = LoanRule.LoanType

    class LoanStatus(models.TextChoices):
        PROSES = 'proses', 'Proses'
        LUNAS = 'lunas', 'Lunas'
        TELAT = 'telat', 'Telat'

    # Nomor pinjaman = ID anggota sesuai jenis (mingguan 3 digit, bulanan 4 digit).
    # Unik di antara pinjaman aktif karena tiap anggota maks 1 pinjaman aktif per jenis;
    # pinjaman berikutnya setelah lunas memakai nomor yang sama dengan urutan `sequence` berbeda.
    loan_number = models.CharField(
        max_length=4,
        editable=False,
        db_index=True,
        verbose_name='Nomor Pinjaman',
        help_text='Mingguan: ID Mingguan anggota. Bulanan: ID Bulanan anggota.',
    )
    sequence = models.PositiveIntegerField(
        default=1,
        editable=False,
        verbose_name='Pinjaman ke-',
        help_text='Urutan pinjaman anggota untuk jenis yang sama.',
    )
    loan_type = models.CharField(
        max_length=10,
        choices=LoanType.choices,
        default=LoanType.MONTHLY,
        editable=False,
        verbose_name='Jenis Pinjaman',
        help_text='Otomatis mengikuti jenis aturan pada tarif pinjaman.',
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name='loans',
        verbose_name='Nomor Anggota',
    )
    # Kosong hanya untuk pinjaman hasil impor (nilainya dari Excel, bukan dari tabel tarif).
    # Pinjaman biasa tetap wajib memilih tarif: dijaga di `clean()`.
    loan_rate_table = models.ForeignKey(
        LoanRateTable,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='loans',
        verbose_name='Tarif Pinjaman',
    )
    # Nomor kontrak melekat pada pinjaman, bukan anggota. Dari Excel untuk pinjaman hasil impor; pinjaman
    # bulanan baru mendapat nomor berikutnya otomatis (`next_contract_no`). Mingguan memakai id_week.
    legacy_contract_no = models.CharField(
        max_length=20,
        blank=True,
        editable=False,
        db_index=True,
        verbose_name='Nomor Kontrak',
    )
    notes = models.TextField(blank=True, verbose_name='Catatan')
    jaminan = models.ForeignKey(
        Jaminan,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='loans',
        verbose_name='ID Jaminan',
        help_text='Wajib untuk pinjaman bulanan.',
    )
    loan_date = models.DateField(verbose_name='Tanggal Peminjaman')
    installment_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        editable=False,
        verbose_name='Jumlah Angsuran',
    )
    loan_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        editable=False,
        verbose_name='Jumlah Pinjaman',
    )
    installment_duration = models.PositiveIntegerField(
        editable=False,
        verbose_name='Lama Angsuran',
    )
    admin_fee = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=0,
        editable=False,
        verbose_name='Biaya Admin',
    )
    disbursed_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=0,
        editable=False,
        verbose_name='Jumlah Dicairkan',
        help_text='Jumlah pinjaman dikurangi biaya admin.',
    )
    # Disimpan, bukan angsuran × tenor: angsuran dibulatkan, totalnya tidak.
    total_due = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        editable=False,
        validators=[positive_amount_validator('Total tagihan')],
        verbose_name='Total Tagihan',
        help_text='Pokok + bunga. Angsuran terakhir menyesuaikan sisanya.',
    )
    status = models.CharField(
        max_length=10,
        choices=LoanStatus.choices,
        default=LoanStatus.PROSES,
        editable=False,
        verbose_name='Status Pinjaman',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = LoanQuerySet.as_manager()

    class Meta:
        ordering = ['-loan_date', '-created_at']
        verbose_name = 'Pinjaman'
        verbose_name_plural = 'Pinjaman'
        constraints = [
            # Backstop di level DB untuk aturan di clean(), aman terhadap request bersamaan.
            models.UniqueConstraint(
                fields=['member', 'loan_type'],
                condition=~Q(status='lunas'),
                name='unique_active_loan_per_member_type',
                violation_error_message='Anggota masih memiliki pinjaman sejenis yang belum lunas.',
            ),
            models.UniqueConstraint(
                fields=['jaminan'],
                condition=Q(jaminan__isnull=False) & ~Q(status='lunas'),
                name='unique_jaminan_per_active_loan',
                violation_error_message='Jaminan masih dipakai pinjaman lain yang belum lunas.',
            ),
            models.UniqueConstraint(
                fields=['member', 'loan_type', 'sequence'],
                name='unique_loan_sequence_per_member_type',
            ),
            models.UniqueConstraint(
                fields=['legacy_contract_no'],
                condition=~Q(legacy_contract_no=''),
                name='unique_legacy_contract_no',
                violation_error_message='Nomor kontrak sudah dipakai pinjaman lain.',
            ),
        ]

    def __str__(self):
        return f"{self.number_label} - {self.member.id_member} - {self.get_status_display()}"

    @property
    def formatted_number(self):
        return self.loan_number or None

    @property
    def number_label(self):
        """Nomor untuk tampilan riwayat, mis. `007` atau `007 (ke-2)`."""
        if not self.loan_number:
            return '-'
        return self.loan_number if self.sequence <= 1 else f"{self.loan_number} (ke-{self.sequence})"

    @property
    def full_label(self):
        """Untuk kasir: mingguan memakai nomor orangnya, bulanan memakai nomor kontrak pinjamannya."""
        label = self.get_loan_type_display()
        if self.loan_type == self.LoanType.MONTHLY and self.legacy_contract_no:
            return f'{label} · Kontrak {self.legacy_contract_no}'
        if self.loan_type == self.LoanType.WEEKLY and self.loan_number:
            return f'{label} {self.number_label}'
        return label if self.sequence <= 1 else f'{label} (ke-{self.sequence})'

    # --- Ringkasan keuangan ---

    @property
    def total_paid(self):
        if not self.pk:
            return Decimal('0')
        if 'annotated_total_paid' in self.__dict__:
            return self.annotated_total_paid
        return self.payments.aggregate(total=Sum('amount'))['total'] or Decimal('0')

    @property
    def remaining(self):
        # Kosong hanya di form pinjaman baru, sebelum tarif dipilih.
        return max((self.total_due or Decimal('0')) - self.total_paid, Decimal('0'))

    @property
    def unpaid_penalties(self):
        if not self.pk:
            return Decimal('0')
        if 'annotated_unpaid_penalties' in self.__dict__:
            return self.annotated_unpaid_penalties
        return self.penalties.filter(is_paid=False).aggregate(total=Sum('amount'))['total'] or Decimal('0')

    # --- Jadwal & status ---

    def due_dates(self):
        """Tanggal jatuh tempo tiap angsuran, dihitung dari tanggal pinjam (tanpa akumulasi pergeseran)."""
        for period in range(1, (self.installment_duration or 0) + 1):
            if self.loan_type == self.LoanType.WEEKLY:
                yield self.loan_date + timedelta(weeks=period)
            else:
                yield add_months(self.loan_date, period)

    def periods_due(self, as_of):
        return sum(1 for due_date in self.due_dates() if due_date <= as_of)

    def due_after(self, periods):
        """Jumlah angsuran s.d. periode ke-n; tidak pernah melebihi total tagihan."""
        if periods >= self.installment_duration:
            return self.total_due
        return min(self.installment_amount * periods, self.total_due)

    def arrears_on(self, as_of):
        """Angsuran yang sudah jatuh tempo tetapi belum dibayar."""
        return max(self.due_after(self.periods_due(as_of)) - self.total_paid, Decimal('0'))

    def next_due_date(self):
        """Jatuh tempo terlama yang belum tertutup pembayaran; None bila sudah lunas."""
        paid = self.total_paid
        for period, due_date in enumerate(self.due_dates(), start=1):
            if self.due_after(period) > paid:
                return due_date
        return None

    @property
    def installment_plan(self):
        """Mis. "Rp 517.000 × 11 bulan, terakhir Rp 513.000"."""
        unit = 'minggu' if self.loan_type == self.LoanType.WEEKLY else 'bulan'
        full = min(int(self.total_due // self.installment_amount), self.installment_duration)
        rest = self.total_due - self.installment_amount * full
        if rest and full == self.installment_duration:  # tarif khusus: angsuran terakhir lebih besar
            full, rest = full - 1, rest + self.installment_amount
        label = f'{rupiah(self.installment_amount)} × {full} {unit}'
        return f'{label}, terakhir {rupiah(rest)}' if rest else label

    def compute_status(self, as_of=None):
        as_of = as_of or timezone.localdate()
        paid = self.total_paid
        if paid >= self.total_due and self.unpaid_penalties == 0:
            return self.LoanStatus.LUNAS
        if self.arrears_on(as_of):
            return self.LoanStatus.TELAT
        return self.LoanStatus.PROSES

    def refresh_status(self, as_of=None):
        """Hitung ulang status dan simpan hanya kolom status (tanpa validasi ulang seluruh pinjaman)."""
        new_status = self.compute_status(as_of)
        if new_status != self.status:
            Loan.objects.filter(pk=self.pk).update(status=new_status, updated_at=timezone.now())
            self.status = new_status
        return new_status

    # --- Validasi & penyimpanan ---

    def apply_rate_table(self):
        rate = self.loan_rate_table
        self.loan_type = rate.loan_rule.loan_type
        self.loan_amount = rate.loan_amount
        self.installment_amount = rate.installment_amount
        self.installment_duration = rate.installment_count
        self.admin_fee = rate.admin_fee
        self.disbursed_amount = rate.loan_amount - rate.admin_fee
        if self.loan_type == self.LoanType.MONTHLY:
            self.total_due = monthly_total(rate.loan_amount, rate.installment_count)
        else:
            self.total_due = rate.installment_amount * rate.installment_count

    def clean(self):
        adding = self._state.adding
        if adding and self.loan_rate_table_id:
            self.apply_rate_table()
        elif not adding:
            original = Loan.objects.only('member_id', 'loan_rate_table_id').get(pk=self.pk)
            if (original.member_id, original.loan_rate_table_id) != (self.member_id, self.loan_rate_table_id):
                raise ValidationError('Anggota dan tarif pinjaman tidak dapat diubah setelah pinjaman dibuat.')

        errors = {}
        imported = bool(self.legacy_contract_no) and not self.loan_rate_table_id
        if adding and not self.loan_rate_table_id and not imported:
            errors['loan_rate_table'] = 'Tarif pinjaman wajib dipilih.'
        if self.loan_type == self.LoanType.MONTHLY and not self.jaminan_id and not imported:
            errors['jaminan'] = 'Pinjaman bulanan wajib memakai jaminan.'
        elif self.member_id and self.jaminan_id and self.jaminan.member_id != self.member_id:
            errors['jaminan'] = 'ID jaminan harus milik anggota yang sama dengan nomor anggota pinjaman.'
        elif (
            self.jaminan_id
            and self.status != self.LoanStatus.LUNAS
            and Loan.objects.exclude(pk=self.pk)
            .filter(jaminan_id=self.jaminan_id)
            .exclude(status=self.LoanStatus.LUNAS)
            .exists()
        ):
            errors['jaminan'] = 'Jaminan masih dipakai pinjaman lain yang belum lunas.'

        if adding and self.member_id:
            if not self.member.is_active:
                errors['member'] = 'Anggota nonaktif tidak dapat mengajukan pinjaman.'
            elif (
                Loan.objects.filter(member_id=self.member_id, loan_type=self.loan_type)
                .exclude(status=self.LoanStatus.LUNAS)
                .exists()
            ):
                errors['member'] = (
                    f'Anggota masih memiliki pinjaman {self.get_loan_type_display().lower()} yang belum lunas.'
                )

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        adding = self._state.adding
        new_week = None

        def generate_ids():
            nonlocal new_week
            if not (adding and self.member_id and self.loan_rate_table_id):
                return False
            # Jenis harus diketahui dulu untuk menentukan ID anggota yang dipakai.
            self.apply_rate_table()
            member = self.member
            if self.loan_type == self.LoanType.WEEKLY:
                # Pinjaman mingguan pertama: orangnya diberi nomor, yang seterusnya dipakai lagi.
                current = Member.objects.values_list('id_week', flat=True).get(pk=self.member_id)
                new_week = None if current else f'{next_weekly_number():03d}'
                self.loan_number = current or new_week
            else:
                self.loan_number = member.id_month
            last_sequence = (
                Loan.objects.filter(member_id=self.member_id, loan_type=self.loan_type)
                .aggregate(last=Max('sequence'))['last']
                or 0
            )
            self.sequence = last_sequence + 1
            if self.loan_type == self.LoanType.MONTHLY:
                self.legacy_contract_no = next_contract_no()
            return True

        def do_save():
            # Nomor kontrak buatan sendiri dijaga constraint DB saja: bila kasir lain mendahului,
            # IntegrityError memicu nomor baru. full_clean() akan menolaknya tanpa mencoba lagi.
            generated = adding and self.loan_rate_table_id
            self.full_clean(exclude={'legacy_contract_no'} if generated else None)
            if new_week:
                Member.objects.filter(pk=self.member_id).update(id_week=new_week)
            super(Loan, self).save(*args, **kwargs)

        save_with_generated_ids(generate_ids, do_save)
        if new_week:
            self.member.id_week = new_week


class LoanPayment(models.Model):
    """Pembayaran pinjaman bebas nominal. Append-only: koreksi dilakukan oleh admin di level DB/akuntansi."""

    IMMUTABLE_MESSAGE = 'Pembayaran pinjaman tidak dapat diubah atau dihapus.'

    loan = models.ForeignKey(
        Loan,
        on_delete=models.PROTECT,
        related_name='payments',
        verbose_name='Pinjaman',
    )
    amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        validators=[positive_amount_validator('Jumlah pembayaran')],
        verbose_name='Jumlah Bayar',
    )
    payment_date = models.DateField(default=timezone.localdate, verbose_name='Tanggal Bayar')
    # Saldo awal & penyesuaian impor: `payment_date` hanya pengisi, bukan tanggal orang membayar.
    undated = models.BooleanField(default=False, editable=False, verbose_name='Tanggal Tidak Tercatat')
    notes = models.TextField(blank=True, verbose_name='Catatan')
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name='+',
        verbose_name='Dicatat oleh',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-payment_date', '-created_at']
        verbose_name = 'Pembayaran Pinjaman'
        verbose_name_plural = 'Pembayaran Pinjaman'

    def __str__(self):
        return f"{self.loan.formatted_number} - {rupiah(self.amount)} ({self.payment_date})"

    def clean(self):
        """Validasi awal untuk form; pengecekan final tetap di save() dengan row lock."""
        if not self._state.adding:
            raise ValidationError(self.IMMUTABLE_MESSAGE)
        if self.loan_id and self.amount and self.amount > self.loan.remaining:
            raise ValidationError({'amount': f'Melebihi sisa pinjaman ({rupiah(self.loan.remaining)}).'})

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError(self.IMMUTABLE_MESSAGE)
        if Decimal(self.amount) <= 0:
            raise ValidationError({'amount': 'Jumlah pembayaran harus lebih dari 0.'})

        with transaction.atomic():
            # Kunci pinjaman agar pembayaran bersamaan tidak melebihi sisa tagihan.
            loan = Loan.objects.select_for_update().get(pk=self.loan_id)
            if Decimal(self.amount) > loan.remaining:
                raise ValidationError({'amount': f'Melebihi sisa pinjaman ({rupiah(loan.remaining)}).'})
            super().save(*args, **kwargs)
            loan.refresh_status()
        self.loan = loan

    def delete(self, *args, **kwargs):
        raise ValidationError(self.IMMUTABLE_MESSAGE)


class LoanPenalty(models.Model):
    """Denda keterlambatan yang diinput manual petugas (aturan denda berbeda per anggota)."""

    loan = models.ForeignKey(
        Loan,
        on_delete=models.PROTECT,
        related_name='penalties',
        verbose_name='Pinjaman',
    )
    amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        validators=[positive_amount_validator('Jumlah denda')],
        verbose_name='Jumlah Denda',
    )
    penalty_date = models.DateField(default=timezone.localdate, verbose_name='Tanggal Denda')
    reason = models.TextField(verbose_name='Alasan')
    is_paid = models.BooleanField(default=False, verbose_name='Sudah Dibayar')
    paid_date = models.DateField(null=True, blank=True, verbose_name='Tanggal Dibayar')
    # Jejak pembayaran: diisi sekali saat denda ditandai dibayar; kosong untuk data lama.
    # `paid_by` diisi pemanggil (kasir, admin, API) sebelum `save()`.
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name='+',
        verbose_name='Diterima oleh',
    )
    paid_at = models.DateTimeField(null=True, blank=True, editable=False, verbose_name='Waktu Dibayar')
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name='+',
        verbose_name='Dicatat oleh',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    # Setelah dibuat, hanya status pembayaran denda yang boleh berubah.
    IMMUTABLE_FIELDS = ('loan_id', 'amount', 'penalty_date', 'reason')

    class Meta:
        ordering = ['-penalty_date', '-created_at']
        verbose_name = 'Denda Pinjaman'
        verbose_name_plural = 'Denda Pinjaman'

    def __str__(self):
        status = 'lunas' if self.is_paid else 'belum dibayar'
        return f"{self.loan.formatted_number} - Denda {rupiah(self.amount)} ({status})"

    def clean(self):
        original = None
        if self._state.adding:
            if self.loan_id and self.loan.status == Loan.LoanStatus.LUNAS:
                raise ValidationError('Pinjaman sudah lunas; denda tidak dapat ditambahkan.')
        else:
            original = LoanPenalty.objects.get(pk=self.pk)
            if any(getattr(original, field) != getattr(self, field) for field in self.IMMUTABLE_FIELDS):
                raise ValidationError('Hanya status pembayaran denda yang dapat diubah.')
            if original.is_paid and not self.is_paid:
                raise ValidationError('Denda yang sudah dibayar tidak dapat dibatalkan.')

        if original and original.is_paid:
            # Sudah dibayar: jejak tidak berubah, siapa pun yang menyimpan ulang.
            self.paid_by_id, self.paid_at = original.paid_by_id, original.paid_at
            # Simpan ulang tanpa tanggal (mis. dari layar lama) tidak boleh menggeser tanggal bayar.
            self.paid_date = self.paid_date or original.paid_date
        elif self.is_paid:
            self.paid_at = timezone.now()
        else:
            self.paid_by_id, self.paid_at = None, None

        if self.is_paid and not self.paid_date:
            self.paid_date = timezone.localdate()
        if not self.is_paid:
            self.paid_date = None

    def save(self, *args, **kwargs):
        with transaction.atomic():
            loan = Loan.objects.select_for_update().get(pk=self.loan_id)
            self.full_clean()
            super().save(*args, **kwargs)
            loan.refresh_status()

    def delete(self, *args, **kwargs):
        if self.is_paid:
            raise ValidationError('Denda yang sudah dibayar tidak dapat dihapus.')
        with transaction.atomic():
            loan = Loan.objects.select_for_update().get(pk=self.loan_id)
            result = super().delete(*args, **kwargs)
            loan.refresh_status()
        return result


class Tanggungan(models.Model):
    """
    Tanggungan di luar pinjaman (mis. selisih tutup tahun): tanpa tenor, bunga, denda, atau jatuh tempo.
    Tidak menghalangi pinjaman dan tidak ikut total piutang pinjaman.
    """

    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='tanggungan',
        verbose_name='Anggota',
        help_text='Kosongkan bila bukan anggota, lalu isi nama.',
    )
    name = models.CharField(
        max_length=255, blank=True, verbose_name='Nama', help_text='Bila kosong, disalin dari anggota.',
    )
    date = models.DateField(default=timezone.localdate, verbose_name='Tanggal')
    initial_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        validators=[positive_amount_validator('Jumlah awal')],
        verbose_name='Jumlah Awal',
    )
    notes = models.TextField(blank=True, verbose_name='Keterangan')
    # Asal baris impor, agar impor ulang tidak menggandakan; kosong untuk yang diinput manual.
    import_key = models.CharField(max_length=40, blank=True, editable=False)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name='+',
        verbose_name='Dicatat oleh',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-created_at']
        verbose_name = 'Tanggungan'
        verbose_name_plural = 'Tanggungan'
        # Tidak ada izin yang bisa diberikan ke petugas: hanya superuser yang lolos has_perm().
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=['import_key'], condition=~Q(import_key=''), name='unique_tanggungan_import_key',
            ),
        ]

    def __str__(self):
        return f'Tanggungan {self.name}'

    @property
    def total_paid(self):
        if not self.pk:
            return Decimal('0')
        return self.payments.aggregate(total=Sum('amount'))['total'] or Decimal('0')

    @property
    def remaining(self):
        return (self.initial_amount or Decimal('0')) - self.total_paid

    def clean(self):
        if not self.name.strip():
            if not self.member_id:
                raise ValidationError('Isi anggota atau nama.')
            self.name = self.member.name
        if self.initial_amount and self.remaining < 0:
            raise ValidationError({
                'initial_amount': f'Tidak boleh kurang dari yang sudah dibayar ({rupiah(self.total_paid)}).'
            })

    def save(self, *args, **kwargs):
        with transaction.atomic():
            if self.pk:  # kunci agar pembayaran bersamaan tidak melebihi jumlah yang sedang diubah
                Tanggungan.objects.select_for_update().filter(pk=self.pk).first()
            self.full_clean()
            super().save(*args, **kwargs)


class TanggunganPayment(models.Model):
    """Pembayaran tanggungan. Append-only seperti pembayaran pinjaman."""

    IMMUTABLE_MESSAGE = 'Pembayaran tanggungan tidak dapat diubah atau dihapus.'

    tanggungan = models.ForeignKey(
        Tanggungan, on_delete=models.PROTECT, related_name='payments', verbose_name='Tanggungan',
    )
    amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        validators=[positive_amount_validator('Jumlah pembayaran')],
        verbose_name='Jumlah Bayar',
    )
    payment_date = models.DateField(default=timezone.localdate, verbose_name='Tanggal Bayar')
    notes = models.TextField(blank=True, verbose_name='Catatan')
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name='+',
        verbose_name='Petugas',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Dicatat pada')

    class Meta:
        ordering = ['-payment_date', '-created_at']
        verbose_name = 'Pembayaran Tanggungan'
        verbose_name_plural = 'Pembayaran Tanggungan'
        default_permissions = ()

    def __str__(self):
        return f'{rupiah(self.amount)} ({self.payment_date})'

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError(self.IMMUTABLE_MESSAGE)
        with transaction.atomic():
            tanggungan = Tanggungan.objects.select_for_update().get(pk=self.tanggungan_id)
            self.full_clean()
            if self.amount > tanggungan.remaining:
                raise ValidationError({'amount': f'Melebihi sisa tanggungan ({rupiah(tanggungan.remaining)}).'})
            super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(self.IMMUTABLE_MESSAGE)


class SavingsProduct(models.Model):
    """
    Jenis simpanan (saat ini: sukarela). Simpanan pokok/wajib nanti ditambahkan sebagai
    jenis baru dengan aturannya sendiri, tanpa mengubah struktur rekening & transaksi.
    """

    VOLUNTARY = 'sukarela'
    PRINCIPAL = 'pokok'
    MANDATORY = 'wajib'

    class Billing(models.TextChoices):
        NONE = 'none', 'Bebas (tanpa kewajiban)'
        ONCE = 'once', 'Sekali (boleh dicicil)'
        MONTHLY = 'monthly', 'Tiap bulan'

    code = models.SlugField(max_length=30, unique=True, verbose_name='Kode')
    name = models.CharField(max_length=100, verbose_name='Nama')
    min_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal('0'))],
        verbose_name='Saldo Minimum Mengendap',
        help_text='Saldo yang harus tersisa setelah penarikan.',
    )
    allow_withdrawal = models.BooleanField(default=True, verbose_name='Boleh Ditarik')
    withdraw_only_on_exit = models.BooleanField(
        default=False,
        verbose_name='Tarik Hanya Saat Keluar',
        help_text='Penarikan hanya diizinkan bila anggota pemilik sudah nonaktif (keluar).',
    )
    billing = models.CharField(
        max_length=10,
        choices=Billing.choices,
        default=Billing.NONE,
        verbose_name='Kewajiban Setor',
        help_text='Nominal kewajiban diatur di menu Nominal Simpanan.',
    )
    is_active = models.BooleanField(default=True, verbose_name='Aktif')

    class Meta:
        verbose_name = 'Jenis Simpanan'
        verbose_name_plural = 'Jenis Simpanan'

    def __str__(self):
        return self.name


class SavingsDueRate(models.Model):
    """Nominal kewajiban simpanan (pokok sekali / wajib per bulan), berversi per tanggal berlaku."""

    product = models.ForeignKey(
        SavingsProduct,
        on_delete=models.PROTECT,
        related_name='due_rates',
        verbose_name='Jenis Simpanan',
    )
    effective_from = models.DateField(verbose_name='Berlaku Mulai')
    amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0'))],
        verbose_name='Nominal',
    )
    notes = models.TextField(blank=True, verbose_name='Catatan')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['product', '-effective_from']
        verbose_name = 'Nominal Simpanan'
        verbose_name_plural = 'Nominal Simpanan'
        constraints = [
            models.UniqueConstraint(
                fields=['product', 'effective_from'],
                name='unique_due_rate_per_product_date',
                violation_error_message='Sudah ada nominal untuk jenis simpanan & tanggal berlaku ini.',
            ),
        ]

    def __str__(self):
        return f"{self.product} {rupiah(self.amount)} mulai {self.effective_from}"

    def clean(self):
        if self.product_id and self.product.billing == SavingsProduct.Billing.NONE:
            raise ValidationError({'product': 'Jenis simpanan ini tidak memiliki kewajiban setor.'})

    @classmethod
    def amount_for(cls, product, on_date):
        """Nominal yang berlaku pada tanggal tertentu; 0 bila belum diatur."""
        rate = cls.objects.filter(product=product, effective_from__lte=on_date).order_by('-effective_from').first()
        return rate.amount if rate else Decimal('0')


class Nasabah(models.Model):
    """Pemilik rekening simpanan; bisa anggota koperasi atau masyarakat umum."""

    name = models.CharField(max_length=255, verbose_name='Nama Nasabah')
    nik = models.CharField(max_length=20, blank=True, verbose_name='NIK')
    address = models.TextField(blank=True, verbose_name='Alamat')
    phone_number = models.CharField(max_length=20, blank=True, verbose_name='Nomor Telepon')
    member = models.OneToOneField(
        Member,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='nasabah',
        verbose_name='Anggota',
        help_text='Kosongkan jika nasabah bukan anggota koperasi.',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'Nasabah'
        verbose_name_plural = 'Nasabah'
        constraints = [
            models.UniqueConstraint(
                fields=['nik'],
                condition=~Q(nik=''),
                name='unique_nasabah_nik',
                violation_error_message='NIK sudah terdaftar sebagai nasabah.',
            ),
        ]

    def __str__(self):
        if self.member_id:
            return f"{self.name} (anggota {self.member.id_member})"
        return self.name

    def fill_from_member(self):
        """Lengkapi data kosong dari data anggota."""
        if not self.member_id:
            return
        member = self.member
        self.name = self.name or member.name
        self.address = self.address or member.address
        self.phone_number = self.phone_number or member.phone_number

    def clean(self):
        self.fill_from_member()
        if not self.name:
            raise ValidationError({'name': 'Nama nasabah wajib diisi (atau pilih anggota).'})

    def save(self, *args, **kwargs):
        self.fill_from_member()
        super().save(*args, **kwargs)


class SavingsInterestRule(models.Model):
    """
    Aturan bunga berversi per jenis simpanan. Perubahan aturan dilakukan dengan menambah
    aturan baru (tanggal berlaku baru), sehingga riwayat perhitungan bunga tetap bisa ditelusuri.
    """

    class Basis(models.TextChoices):
        LOWEST_BALANCE = 'lowest_balance', 'Saldo terendah dalam periode'
        END_BALANCE = 'end_balance', 'Saldo akhir periode'
        AVERAGE_DAILY_BALANCE = 'average_daily_balance', 'Rata-rata saldo harian'

    product = models.ForeignKey(
        SavingsProduct,
        on_delete=models.PROTECT,
        related_name='interest_rules',
        verbose_name='Jenis Simpanan',
    )
    effective_from = models.DateField(verbose_name='Berlaku Mulai')
    annual_rate = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        validators=[MinValueValidator(Decimal('0'))],
        verbose_name='Bunga (% per tahun)',
    )
    basis = models.CharField(
        max_length=30,
        choices=Basis.choices,
        default=Basis.LOWEST_BALANCE,
        verbose_name='Dasar Perhitungan',
    )
    min_balance_for_interest = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal('0'))],
        verbose_name='Saldo Minimum Dapat Bunga',
    )
    notes = models.TextField(blank=True, verbose_name='Catatan')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['product', '-effective_from']
        verbose_name = 'Aturan Bunga Simpanan'
        verbose_name_plural = 'Aturan Bunga Simpanan'
        constraints = [
            models.UniqueConstraint(
                fields=['product', 'effective_from'],
                name='unique_interest_rule_per_product_date',
                violation_error_message='Sudah ada aturan bunga untuk jenis simpanan & tanggal berlaku ini.',
            ),
        ]

    def __str__(self):
        return f"{self.product} {self.annual_rate}%/thn mulai {self.effective_from} ({self.get_basis_display()})"

    @classmethod
    def rule_for(cls, product, on_date):
        """Aturan yang berlaku pada tanggal tertentu (tanggal berlaku terakhir ≤ on_date)."""
        return cls.objects.filter(product=product, effective_from__lte=on_date).order_by('-effective_from').first()

    def clean(self):
        if self.pk and self.postings.exists():
            raise ValidationError(
                'Aturan ini sudah dipakai untuk posting bunga. Buat aturan baru dengan tanggal berlaku baru.'
            )


class Savings(models.Model):
    """Rekening simpanan nasabah (nomor rekening diisi manual oleh petugas)."""

    account_number = models.CharField(
        max_length=30,
        unique=True,
        verbose_name='Nomor Rekening',
    )
    member_account = models.ForeignKey(
        'MemberSavingsAccount',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        editable=False,
        related_name='sub_accounts',
        verbose_name='Akun Simpanan Anggota',
        help_text='Terisi untuk sub-rekening simpanan pokok & wajib.',
    )
    nasabah = models.ForeignKey(
        Nasabah,
        on_delete=models.PROTECT,
        related_name='rekening',
        verbose_name='Nasabah',
    )
    product = models.ForeignKey(
        SavingsProduct,
        on_delete=models.PROTECT,
        related_name='accounts',
        verbose_name='Jenis Simpanan',
    )
    balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=0,
        editable=False,
        verbose_name='Saldo',
        help_text='Saldo tabungan saat ini',
    )
    is_active = models.BooleanField(default=True, editable=False, verbose_name='Aktif')
    opened_date = models.DateField(default=timezone.localdate, verbose_name='Tanggal Buka')
    closed_date = models.DateField(null=True, blank=True, editable=False, verbose_name='Tanggal Tutup')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['account_number']
        verbose_name = 'Rekening Simpanan'
        verbose_name_plural = 'Rekening Simpanan'
        constraints = [
            models.UniqueConstraint(
                fields=['nasabah', 'product'],
                name='unique_account_per_nasabah_product',
                violation_error_message='Nasabah sudah memiliki rekening untuk jenis simpanan ini.',
            ),
        ]

    def __str__(self):
        return f"{self.account_number} - {self.nasabah.name} ({rupiah(self.balance)})"

    def clean(self):
        self.account_number = (self.account_number or '').strip()
        if self.product_id and self._state.adding and not self.product.is_active:
            raise ValidationError({'product': 'Jenis simpanan ini sedang tidak aktif.'})

    def close(self, on_date=None):
        """Tutup rekening; hanya boleh bila saldo sudah 0."""
        with transaction.atomic():
            locked = Savings.objects.select_for_update().get(pk=self.pk)
            if locked.balance != 0:
                raise ValidationError(f'Rekening masih bersaldo {rupiah(locked.balance)}; tarik saldo dulu sebelum ditutup.')
            locked.is_active = False
            locked.closed_date = on_date or timezone.localdate()
            locked.save(update_fields=['is_active', 'closed_date', 'updated_at'])
        self.is_active, self.closed_date = locked.is_active, locked.closed_date


class SavingsTransaction(models.Model):
    """Mutasi rekening simpanan: setor, tarik, atau bunga (bunga hanya diposting sistem)."""

    class TransactionType(models.TextChoices):
        DEPOSIT = 'deposit', 'Setor'
        WITHDRAWAL = 'withdrawal', 'Ambil'
        INTEREST = 'interest', 'Bunga'

    savings = models.ForeignKey(
        Savings,
        on_delete=models.PROTECT,
        related_name='transactions',
        verbose_name='Rekening',
    )
    transaction_type = models.CharField(
        max_length=20,
        choices=TransactionType.choices,
        verbose_name='Jenis Transaksi',
    )
    amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'), 'Jumlah transaksi harus lebih dari 0.')],
        help_text='Jumlah uang transaksi',
    )
    balance_before = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        help_text='Saldo sebelum transaksi',
    )
    balance_after = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        help_text='Saldo sesudah transaksi',
    )
    transaction_date = models.DateField(
        default=timezone.localdate,
        help_text='Tanggal transaksi',
    )
    notes = models.TextField(
        blank=True,
        help_text='Catatan transaksi (opsional)',
    )
    # Diisi hanya untuk posting bunga oleh sistem.
    interest_period = models.DateField(null=True, blank=True, editable=False, verbose_name='Periode Bunga')
    interest_rule = models.ForeignKey(
        SavingsInterestRule,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        editable=False,
        related_name='postings',
        verbose_name='Aturan Bunga',
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name='+',
        verbose_name='Dicatat oleh',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    IMMUTABLE_MESSAGE = 'Transaksi tabungan tidak dapat diubah atau dihapus. Buat transaksi koreksi.'

    class Meta:
        ordering = ['-transaction_date', '-created_at']
        verbose_name = 'Transaksi Simpanan'
        verbose_name_plural = 'Transaksi Simpanan'
        constraints = [
            # Posting bunga aman dijalankan ulang: maksimal satu per rekening per periode.
            models.UniqueConstraint(
                fields=['savings', 'interest_period'],
                condition=Q(transaction_type='interest'),
                name='unique_interest_posting_per_period',
            ),
        ]

    @property
    def signed_amount(self):
        return -self.amount if self.transaction_type == self.TransactionType.WITHDRAWAL else self.amount

    def _validate_against(self, savings):
        """Aturan bisnis yang sama untuk validasi form (clean) dan penyimpanan final (save, dengan lock)."""
        if not savings.is_active:
            raise ValidationError('Rekening sudah ditutup; transaksi tidak dapat dilakukan.')

        if self.transaction_type == self.TransactionType.INTEREST:
            if not self.interest_period:
                raise ValidationError({'transaction_type': 'Bunga hanya dapat diposting oleh sistem.'})
            return

        if self.transaction_date and self.transaction_date > timezone.localdate():
            raise ValidationError({'transaction_date': 'Tanggal transaksi tidak boleh di masa depan.'})
        if self.transaction_date and self.transaction_date < savings.opened_date:
            raise ValidationError({'transaction_date': f'Tanggal tidak boleh sebelum rekening dibuka ({savings.opened_date}).'})
        last_date = savings.transactions.aggregate(last=Max('transaction_date'))['last']
        if self.transaction_date and last_date and self.transaction_date < last_date:
            # Riwayat saldo per tanggal harus berurutan agar perhitungan bunga konsisten.
            raise ValidationError({'transaction_date': f'Tanggal tidak boleh sebelum transaksi terakhir ({last_date}).'})

        if self.transaction_type == self.TransactionType.WITHDRAWAL and self.amount:
            product = savings.product
            if not product.allow_withdrawal:
                raise ValidationError({'transaction_type': f'{product} tidak dapat ditarik.'})
            owner = savings.nasabah.member
            if product.withdraw_only_on_exit and (owner is None or owner.is_active):
                raise ValidationError({'transaction_type': f'{product} hanya dapat ditarik saat anggota keluar.'})
            available = max(savings.balance - product.min_balance, Decimal('0'))
            if Decimal(self.amount) > available:
                raise ValidationError({'amount': (
                    f'Saldo tidak cukup. Saldo dapat ditarik: {rupiah(available)} '
                    f'(saldo {rupiah(savings.balance)}, saldo mengendap {rupiah(product.min_balance)}).'
                )})

    def clean(self):
        """Validasi awal untuk form (admin). Pengecekan final tetap di save() dengan row lock."""
        if not self._state.adding:
            raise ValidationError(self.IMMUTABLE_MESSAGE)
        if self.savings_id:
            self._validate_against(self.savings)

    def save(self, *args, **kwargs):
        """
        Catat transaksi dan perbarui saldo secara atomik.

        Transaksi bersifat append-only: koreksi dilakukan dengan transaksi pembalik,
        sehingga riwayat balance_before/balance_after selalu konsisten dengan saldo.
        """
        if not self._state.adding:
            raise ValidationError(self.IMMUTABLE_MESSAGE)

        amount = Decimal(self.amount)
        if amount <= 0:
            raise ValidationError({'amount': 'Jumlah transaksi harus lebih dari 0.'})
        if self.transaction_type not in self.TransactionType.values:
            raise ValidationError({'transaction_type': 'Jenis transaksi tidak valid.'})

        with transaction.atomic():
            # Kunci rekening agar transaksi bersamaan tidak saling menimpa saldo.
            savings = Savings.objects.select_for_update().get(pk=self.savings_id)
            self._validate_against(savings)
            self.balance_before = savings.balance
            self.balance_after = self.balance_before + (-amount if self.transaction_type == self.TransactionType.WITHDRAWAL else amount)

            super().save(*args, **kwargs)

            savings.balance = self.balance_after
            savings.save(update_fields=['balance', 'updated_at'])

        self.savings = savings

    def delete(self, *args, **kwargs):
        raise ValidationError(self.IMMUTABLE_MESSAGE)

    def __str__(self):
        return (
            f"{self.get_transaction_type_display()} - "
            f"{self.savings.account_number} - "
            f"{rupiah(self.amount)} ({self.transaction_date})"
        )


class MemberSavingsAccount(models.Model):
    """
    Akun simpanan anggota (ID diisi manual) yang menampung simpanan pokok & wajib.

    Saldo tiap jenis disimpan di sub-rekening `Savings` (<ID>-POKOK, <ID>-WAJIB) sehingga
    validasi, transaksi append-only, dan riwayat saldo memakai mekanisme rekening yang sama.
    """

    SUB_ACCOUNT_PRODUCTS = (SavingsProduct.PRINCIPAL, SavingsProduct.MANDATORY)

    account_number = models.CharField(max_length=20, unique=True, verbose_name='ID Akun Simpanan')
    member = models.OneToOneField(
        Member,
        on_delete=models.PROTECT,
        related_name='akun_simpanan',
        verbose_name='Anggota',
    )
    opened_date = models.DateField(
        default=timezone.localdate,
        verbose_name='Tanggal Buka',
        help_text='Simpanan wajib ditagih mulai bulan ini.',
    )
    is_active = models.BooleanField(default=True, editable=False, verbose_name='Aktif')
    closed_date = models.DateField(null=True, blank=True, editable=False, verbose_name='Tanggal Tutup')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['account_number']
        verbose_name = 'Akun Simpanan Anggota'
        verbose_name_plural = 'Akun Simpanan Anggota'

    def __str__(self):
        return f"{self.account_number} - {self.member.name}"

    @staticmethod
    def sub_account_number(account_number, product_code):
        return f"{account_number}-{product_code.upper()}"

    def sub_account(self, product_code):
        return self.sub_accounts.get(product__code=product_code)

    def clean(self):
        self.account_number = (self.account_number or '').strip()
        if self._state.adding and self.member_id and not self.member.is_active:
            raise ValidationError({'member': 'Anggota nonaktif tidak dapat dibuatkan akun simpanan.'})
        if not self._state.adding:
            original = MemberSavingsAccount.objects.only('member_id', 'opened_date').get(pk=self.pk)
            if original.member_id != self.member_id:
                raise ValidationError({'member': 'Anggota tidak dapat diubah setelah akun dibuat.'})

    def save(self, *args, **kwargs):
        adding = self._state.adding
        with transaction.atomic():
            super().save(*args, **kwargs)
            if adding:
                self._create_sub_accounts()
            else:
                # ID akun diganti → nomor sub-rekening ikut menyesuaikan.
                for sub in self.sub_accounts.select_related('product'):
                    expected = self.sub_account_number(self.account_number, sub.product.code)
                    if sub.account_number != expected:
                        sub.account_number = expected
                        sub.save(update_fields=['account_number', 'updated_at'])

    def _create_sub_accounts(self):
        nasabah, _ = Nasabah.objects.get_or_create(member=self.member)
        for code in self.SUB_ACCOUNT_PRODUCTS:
            product = SavingsProduct.objects.get(code=code)
            Savings.objects.create(
                account_number=self.sub_account_number(self.account_number, code),
                member_account=self,
                nasabah=nasabah,
                product=product,
                opened_date=self.opened_date,
            )


class KasirSubmission(models.Model):
    """
    Token sekali pakai dari layar konfirmasi kasir. Disimpan dalam transaksi database yang sama dengan
    transaksinya, sehingga satu konfirmasi tidak mungkin tercatat dua kali (klik ganda, koneksi ulang).
    """

    token = models.UUIDField(primary_key=True, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
