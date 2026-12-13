from django.db import migrations

from ._vendor_sql import drop_guaranted_column, restore_guaranted_column


class Migration(migrations.Migration):

    dependencies = [
        ('member', '0007_add_jaminan_and_monthly_loan'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                drop_guaranted_column(reverse=restore_guaranted_column()),
            ],
            state_operations=[],
        ),
    ]
