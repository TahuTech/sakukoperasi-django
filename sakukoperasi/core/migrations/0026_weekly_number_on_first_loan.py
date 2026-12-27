import django.core.validators
from django.db import migrations, models


def clear_unused(apps, schema_editor):
    """Nomor yang dulu diisi otomatis dikosongkan bagi yang belum pernah punya pinjaman mingguan."""
    Member = apps.get_model('member', 'Member')
    Loan = apps.get_model('member', 'Loan')
    borrowers = Loan.objects.filter(loan_type='weekly').values('member_id')
    Member.objects.exclude(pk__in=borrowers).update(id_week=None)


class Migration(migrations.Migration):

    dependencies = [
        ('member', '0025_loan_total_due'),
    ]

    operations = [
        migrations.AlterField(
            model_name='member',
            name='id_week',
            field=models.CharField(
                blank=True,
                help_text='Diberikan otomatis saat pinjaman mingguan pertama, lalu tetap. Kosong bila belum pernah meminjam.',
                max_length=3, null=True, unique=True,
                validators=[django.core.validators.RegexValidator(
                    '^\\d{3}$', 'ID mingguan harus tepat 3 digit (001-999).')],
                verbose_name='ID Mingguan',
            ),
        ),
        migrations.RunPython(clear_unused, migrations.RunPython.noop),
    ]
