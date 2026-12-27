from decimal import Decimal

import django.core.validators
from django.db import migrations, models
from django.db.models import ExpressionWrapper, F, Q

# Tarif bulanan bawaan yang tidak sesuai aturan (pinjaman, tenor, angsuran lama, angsuran seharusnya).
RATE_FIXES = (
    (1_750_000, 6, 372_000, 327_000),
    (2_250_000, 12, 232_500, 233_000),
    (3_750_000, 12, 387_500, 388_000),
    (4_500_000, 6, 850_000, 840_000),
)


def fill(apps, schema_editor):
    """
    Pinjaman yang sudah ada tetap memakai total lamanya (angsuran × tenor), karena itu yang disepakati.
    Tarif hanya dibetulkan bila masih berisi angka bawaan yang lama.
    """
    Loan = apps.get_model('member', 'Loan')
    Loan.objects.update(total_due=ExpressionWrapper(
        F('installment_amount') * F('installment_duration'),
        output_field=models.DecimalField(max_digits=15, decimal_places=2),
    ))
    apps.get_model('member', 'LoanPayment').objects.filter(
        Q(notes='Saldo awal hasil impor (riwayat tanpa tanggal)') | Q(notes__endswith='(bukan uang masuk)'),
    ).update(undated=True)
    LoanRateTable = apps.get_model('member', 'LoanRateTable')
    for amount, months, old, new in RATE_FIXES:
        LoanRateTable.objects.filter(
            loan_rule__loan_type='monthly', loan_amount=amount, installment_count=months, installment_amount=old,
        ).update(installment_amount=new)


class Migration(migrations.Migration):

    dependencies = [
        ('member', '0024_weekly_rates'),
    ]

    operations = [
        migrations.AddField(
            model_name='loan',
            name='total_due',
            field=models.DecimalField(
                decimal_places=2, default=0, editable=False,
                help_text='Pokok + bunga. Angsuran terakhir menyesuaikan sisanya.', max_digits=15,
                validators=[django.core.validators.MinValueValidator(
                    Decimal('0.01'), 'Total tagihan harus lebih dari 0.')],
                verbose_name='Total Tagihan',
            ),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name='loanpayment',
            name='undated',
            field=models.BooleanField(default=False, editable=False, verbose_name='Tanggal Tidak Tercatat'),
        ),
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
