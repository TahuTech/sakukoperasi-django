from django import template

from core.models import rupiah

register = template.Library()
register.filter('rupiah', rupiah)
