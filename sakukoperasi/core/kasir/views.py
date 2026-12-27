"""Halaman kasir (/kasir/). Wajib login; tiap data dan aksi mengikuti permission model Django."""

import uuid
from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from ..clock import clock_problem
from ..models import KasirSubmission, Member
from . import data, forms
from . import tunggakan as arrears

ALREADY_SAVED = 'Transaksi ini sudah tersimpan sebelumnya, tidak dicatat dua kali.'


class Masuk(LoginView):
    # Bukan login admin: kasir tidak harus berstatus staff.
    template_name = 'kasir/login.html'
    redirect_authenticated_user = True
    next_page = reverse_lazy('kasir:beranda')


class Keluar(LogoutView):
    next_page = reverse_lazy('kasir:masuk')


def kasir_view(view):
    """Wajib login, dan halaman tidak disimpan browser (PC kasir dipakai bergantian)."""
    return never_cache(login_required(view, login_url=reverse_lazy('kasir:masuk')))


def admin_menu(user):
    """Menu header menuju admin; hanya tampil bila user boleh membuka halaman tujuannya."""
    if not user.is_staff:
        return []
    menu = []
    if user.has_perm('member.view_member'):
        menu.append(('Anggota', reverse('admin:member_member_changelist')))
    if any(user.has_perm(f'member.view_{model}') for model in ('loan', 'loanpayment', 'savingstransaction')):
        menu.append(('Laporan', reverse('admin:index')))
    for model in ('loanratetable', 'loanrule', 'savingsproduct', 'savingsduerate', 'savingsinterestrule'):
        if user.has_perm(f'member.view_{model}'):
            menu.append(('Pengaturan', reverse(f'admin:member_{model}_changelist')))
            break
    return menu


def page(request, template, context, status=200):
    context = {
        'menu': admin_menu(request.user),
        'today': timezone.localdate(),
        'cashier': request.user.get_full_name() or request.user.get_username(),
        'clock_problem': clock_problem() if settings.LOCAL_MODE else '',
        **context,
    }
    return render(request, template, context, status=status)


def denied(request):
    return page(request, 'kasir/tanpa_akses.html', {}, status=403)


def requires(*perms):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.has_perms(perms):
                return denied(request)
            return view(request, *args, **kwargs)
        return kasir_view(wrapper)
    return decorator


# --- Beranda & pencarian ---

def home_context(request, **extra):
    user = request.user
    query = request.GET.get('q', '')
    can_search = user.has_perm('member.view_member')
    return {
        'query': query,
        'can_search': can_search,
        'results': data.search_members(query) if can_search else [],
        'activity': data.today_activity(user),
        **extra,
    }


@kasir_view
def beranda(request):
    return page(request, 'kasir/beranda.html', home_context(request))


@requires('member.view_member')
def anggota(request, pk):
    member = get_object_or_404(Member, pk=pk)
    data.add_contracts([member])
    user = request.user
    loans = data.open_loans(member) if user.has_perm('member.view_loan') else None
    mandatory = data.mandatory_summary(member) if user.has_perm('member.view_membersavingsaccount') else None
    voluntary = data.voluntary_accounts(member) if user.has_perm('member.view_savings') else None
    # Total denda juga tampil di halaman pinjaman admin, jadi cukup izin melihat pinjaman.
    sees_penalties = user.has_perm('member.view_loan') or user.has_perm('member.view_loanpenalty')
    penalties = data.total_unpaid_penalties(member) if sees_penalties else 0

    badges = []
    if loans and any(loan.is_late for loan in loans):
        badges.append(('Angsuran telat', 'bahaya'))
    if mandatory and mandatory['tunggakan']:
        badges.append(('Simpanan menunggak', 'awas'))
    if penalties:
        badges.append(('Denda belum dibayar', 'bahaya'))
    # "Lancar" hanya bila semua sumber tagihan boleh dilihat.
    complete = loans is not None and user.has_perm('member.view_membersavingsaccount')
    if not badges and complete:
        badges.append(('Tidak ada tunggakan', 'baik'))

    return page(request, 'kasir/beranda.html', home_context(
        request,
        member=member,
        loans=loans,
        loan_total=sum((loan.remaining for loan in loans or []), data.ZERO),
        mandatory=mandatory,
        voluntary=voluntary,
        voluntary_total=sum((account.balance for account in voluntary or []), data.ZERO),
        penalties=penalties,
        badges=badges,
    ))


@requires('member.view_member')
@require_GET
def cari(request):
    """Potongan HTML hasil pencarian untuk pencarian langsung saat mengetik."""
    query = request.GET.get('q', '')
    return render(request, 'kasir/_hasil.html', {'query': query, 'results': data.search_members(query)})


@requires('member.view_loan')
@require_GET
def tunggakan(request):
    """Daftar tunggakan untuk menagih; hanya membaca."""
    user = request.user
    tab = request.GET.get('tab') if request.GET.get('tab') in arrears.TABS else 'semua'
    sort = request.GET.get('urut') if request.GET.get('urut') in arrears.SORTS else 'terbesar'
    query = request.GET.get('q', '').strip()
    sees_savings = user.has_perm('member.view_membersavingsaccount')
    return page(request, 'kasir/tunggakan.html', {
        **arrears.overview(tab, query, sort, sees_savings),
        'tab': tab, 'tab_label': arrears.TABS[tab], 'sort': sort, 'sorts': arrears.SORTS.items(), 'query': query,
        'tabs': [(code, label, '?' + urlencode({'tab': code, 'q': query, 'urut': sort}))
                 for code, label in arrears.TABS.items()],
        'savings_hidden': tab in ('semua', 'wajib') and not sees_savings,
        # Sama dengan izin halaman tujuannya.
        'can_pay': user.has_perms(['member.view_member', 'member.add_loanpayment']),
        'can_deposit': user.has_perms(
            ['member.view_member', 'member.view_savings', 'member.add_savingstransaction']),
    })


# --- Transaksi ---

def parse_token(value):
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError):
        return None


def save_once(token, form, user):
    """
    Simpan transaksi bersama tokennya dalam satu transaksi database.
    False bila token sudah dipakai; kegagalan simpan membatalkan token juga.
    """
    with transaction.atomic():
        try:
            with transaction.atomic():
                KasirSubmission.objects.create(token=token, user=user)
        except IntegrityError:
            return False
        form.save(user)
    return True


def transaction_flow(request, pk, form_class, template):
    """Isi form → layar konfirmasi (nama & nominal) → simpan sekali."""
    member = get_object_or_404(Member, pk=pk)
    back = reverse('kasir:anggota', args=[member.pk])
    saving = request.method == 'POST' and request.POST.get('langkah') == 'simpan'
    token = parse_token(request.POST.get('token')) if saving else None

    # Dicek sebelum validasi: setelah tersimpan, isian lama bisa saja sudah tidak valid lagi.
    if token and KasirSubmission.objects.filter(token=token).exists():
        messages.info(request, ALREADY_SAVED)
        return redirect(back)

    editing = request.method == 'POST' and request.POST.get('langkah') == 'ubah'
    if editing:
        form = form_class(initial=request.POST.dict(), member=member)
    else:
        form = form_class(request.POST or None, member=member)

    if form.is_bound and form.is_valid():
        if token:
            try:
                saved = save_once(token, form, request.user)
            except ValidationError as exc:
                # Keadaan berubah sejak konfirmasi (mis. sudah dibayar dari perangkat lain).
                form.add_error(None, exc)
            else:
                if saved:
                    messages.success(request, form.done_message())
                else:
                    messages.info(request, ALREADY_SAVED)
                return redirect(back)
        else:
            return page(request, 'kasir/konfirmasi.html', {
                'member': member, 'form': form, 'token': uuid.uuid4(), 'back': back, **form.confirmation(),
            })

    return page(request, template, {'member': member, 'form': form, 'back': back})


@requires('member.view_member', 'member.view_loan', 'member.add_loanpayment')
def angsuran(request, pk):
    return transaction_flow(request, pk, forms.PaymentForm, 'kasir/angsuran.html')


@requires('member.view_member', 'member.view_savings', 'member.add_savingstransaction')
def setor(request, pk):
    return transaction_flow(request, pk, forms.DepositForm, 'kasir/setor.html')


@requires('member.view_member', 'member.view_savings', 'member.add_savingstransaction')
def tarik(request, pk):
    return transaction_flow(request, pk, forms.WithdrawalForm, 'kasir/tarik.html')


@requires('member.view_member', 'member.view_loan', 'member.add_loan')
def pinjaman(request, pk):
    return transaction_flow(request, pk, forms.LoanForm, 'kasir/pinjaman.html')


@requires('member.view_member', 'member.view_loan', 'member.view_loanpenalty', 'member.change_loanpenalty')
def denda(request, pk):
    return transaction_flow(request, pk, forms.PenaltyForm, 'kasir/denda.html')
