from django.conf import settings
from django.core.management.base import CommandError


def require_sqlite():
    if not settings.LOCAL_MODE:
        raise CommandError('Perintah ini hanya untuk mode lokal (DB_ENGINE=sqlite). PostgreSQL: pakai pg_dump.')
