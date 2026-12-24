from decimal import Decimal

from django.db import migrations

MAX_LOAN = Decimal('2000000')
INSTALLMENTS = 10
AMOUNTS = (200_000, 500_000, 800_000, 1_000_000, 1_200_000, 1_500_000, 2_000_000)


def add_weekly_rates(apps, schema_editor):
    """
    Database yang sudah dipakai: naikkan batas pinjaman mingguan dan lengkapi tarifnya (biaya admin 10% dipotong
    di muka, 10 angsuran = pinjaman/10). Batas yang lebih tinggi dan tarif yang sudah ada tidak diubah.
    Database baru belum punya aturan; diisi oleh `seed_loan_rules`.
    """
    LoanRule = apps.get_model('member', 'LoanRule')
    LoanRateTable = apps.get_model('member', 'LoanRateTable')
    rule = LoanRule.objects.filter(loan_type='weekly').first()
    if rule is None:
        return
    rule.max_loan_amount = max(rule.max_loan_amount, MAX_LOAN)
    rule.max_installments = max(rule.max_installments, INSTALLMENTS)
    rule.save(update_fields=['max_loan_amount', 'max_installments'])
    for amount in AMOUNTS:
        LoanRateTable.objects.get_or_create(
            loan_rule=rule, loan_amount=amount, installment_count=INSTALLMENTS,
            defaults={'installment_amount': amount // 10, 'admin_fee': amount // 10},
        )


class Migration(migrations.Migration):

    dependencies = [
        ('member', '0021_loan_legacy_contract'),
    ]

    operations = [
        # Tidak dibatalkan saat mundur: tarif bisa sudah dipakai pinjaman.
        migrations.RunPython(add_weekly_rates, migrations.RunPython.noop),
    ]
