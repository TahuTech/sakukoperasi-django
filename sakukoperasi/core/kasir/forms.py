"""
Form transaksi kasir. Validasi bisnis dipinjam dari `clean()`/`save()` model yang sudah ada,
sehingga aturannya sama persis dengan admin dan API.
"""

import re
from decimal import Decimal

from django import forms
from django.db import transaction
from django.utils import timezone

from ..member_savings import deposit
from ..models import (
    Jaminan,
    Loan,
    LoanPayment,
    LoanPenalty,
    LoanRateTable,
    MemberSavingsAccount,
    SavingsTransaction,
    rupiah,
)
from . import data

# "1250000" atau "1.250.000", opsional sen setelah koma. "1.5" ditolak karena bermakna ganda.
AMOUNT_PATTERN = re.compile(r'^(\d{1,13}|\d{1,3}(\.\d{3}){1,4})(,\d{1,2})?$')


def plain_amount(value):
    """Nominal untuk isian form: 125.000 (atau 125.000,50)."""
    text = f'{value:,.2f}'.replace(',', ' ').replace('.', ',').replace(' ', '.')
    return text.removesuffix(',00')


class AmountField(forms.CharField):
    def __init__(self, **kwargs):
        kwargs.setdefault('label', 'Nominal')
        kwargs.setdefault('widget', forms.TextInput(attrs={
            'inputmode': 'numeric', 'autocomplete': 'off', 'class': 'nominal', 'data-nominal': '',
        }))
        super().__init__(**kwargs)

    def to_python(self, value):
        text = super().to_python(value).replace('Rp', '').replace(' ', '')
        if not text:
            return None
        if not AMOUNT_PATTERN.match(text):
            raise forms.ValidationError('Tulis nominal dengan angka, mis. 125000 atau 125.000.')
        amount = Decimal(text.replace('.', '').replace(',', '.'))
        if amount <= 0:
            raise forms.ValidationError('Nominal harus lebih dari 0.')
        if amount >= Decimal('10') ** 13:
            raise forms.ValidationError('Nominal terlalu besar.')
        return amount


class NotesField(forms.CharField):
    def __init__(self, **kwargs):
        super().__init__(required=False, max_length=500, label='Catatan (opsional)', **kwargs)


class TransactionForm(forms.Form):
    """
    Turunan mengisi `build()` (objek model yang belum disimpan) dan `confirmation()`.
    `member` adalah anggota yang sedang dilayani; pilihan form dibatasi pada miliknya.
    """

    def __init__(self, *args, member, **kwargs):
        super().__init__(*args, **kwargs)
        self.member = member

    def clean(self):
        cleaned = super().clean()
        if not self.errors:
            self.instance = self.build(cleaned)
            self.validate_instance(self.instance)
        return cleaned

    def validate_instance(self, instance):
        instance.clean()

    def add_error(self, field, error):
        # Error model bisa menunjuk field yang tidak ada di form ini; tampilkan sebagai error umum.
        if field is None and hasattr(error, 'error_dict'):
            for name, errors in error.error_dict.items():
                super().add_error(name if name in self.fields else None, errors)
            return
        super().add_error(field if field in self.fields else None, error)

    def hidden_values(self):
        """Isian yang diteruskan dari layar konfirmasi ke penyimpanan."""
        return [(name, self.data.get(name, '')) for name in self.fields]

    def save(self, user):
        self.instance.recorded_by = user
        self.instance.save()
        return self.instance


class PaymentForm(TransactionForm):
    loan = forms.ChoiceField(label='Pinjaman', widget=forms.RadioSelect)
    amount = AmountField()
    notes = NotesField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.loans = [loan for loan in data.open_loans(self.member) if loan.remaining > 0]
        self.fields['loan'].choices = [(str(loan.pk), loan.full_label) for loan in self.loans]
        if self.loans and not self.is_bound and not self.initial:
            first = next((loan for loan in self.loans if loan.is_late), self.loans[0])
            self.initial = {'loan': str(first.pk), 'amount': plain_amount(first.default_payment)}

    @property
    def selected_loan_id(self):
        return str(self['loan'].value() or '')

    def build(self, cleaned):
        self.loan_obj = next(loan for loan in self.loans if str(loan.pk) == cleaned['loan'])
        return LoanPayment(loan=self.loan_obj, amount=cleaned['amount'], notes=cleaned['notes'])

    def confirmation(self):
        loan, amount = self.loan_obj, self.cleaned_data['amount']
        rows = [
            ('Pinjaman', loan.full_label),
            ('Sisa sekarang', rupiah(loan.remaining)),
            ('Sisa setelah bayar', rupiah(loan.remaining - amount)),
        ]
        warnings = []
        if loan.unpaid_penalties:
            warnings.append(f'Denda {rupiah(loan.unpaid_penalties)} belum dibayar dan tidak termasuk pembayaran ini.')
        if data.paid_today(loan, amount):
            warnings.append(f'Angsuran {rupiah(amount)} untuk pinjaman ini sudah dicatat hari ini. Pastikan tidak dobel.')
        return {'title': 'Bayar angsuran', 'amount': amount, 'rows': rows, 'warnings': warnings}

    def done_message(self):
        return (f'Angsuran {rupiah(self.instance.amount)} dari {self.member.name} tersimpan. '
                f'Sisa pinjaman {rupiah(self.instance.loan.remaining)}.')


class DepositForm(TransactionForm):
    """Setor pokok, wajib (lewat `member_savings.deposit`), atau sukarela."""

    savings = forms.ChoiceField(label='Setor ke', widget=forms.RadioSelect)
    amount = AmountField()
    notes = NotesField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.options = []
        summary = data.mandatory_summary(self.member)
        if summary and summary['account'].is_active:
            for code in MemberSavingsAccount.SUB_ACCOUNT_PRODUCTS:
                row = summary[code]
                account = summary['account'].sub_account(code)
                self.options.append({
                    'savings': account, 'balance': row['saldo'],
                    'bill': row['tunggakan'] + row['tagihan_bulan_ini'], 'arrears': row['tunggakan'],
                })
        self.options += [
            {'savings': account, 'balance': account.balance, 'bill': 0, 'arrears': 0}
            for account in data.voluntary_accounts(self.member)
        ]
        for option in self.options:
            option['value'] = str(option['savings'].pk)
        self.fields['savings'].choices = [(o['value'], o['savings'].account_number) for o in self.options]
        if self.options and not self.is_bound and not self.initial:
            first = next((o for o in self.options if o['bill']), self.options[0])
            self.initial = {'savings': first['value'], 'amount': plain_amount(first['bill']) if first['bill'] else ''}

    @property
    def selected_savings(self):
        return str(self['savings'].value() or '')

    def build(self, cleaned):
        self.option = next(o for o in self.options if o['value'] == cleaned['savings'])
        return SavingsTransaction(
            savings=self.option['savings'], transaction_type=SavingsTransaction.TransactionType.DEPOSIT,
            amount=cleaned['amount'], notes=cleaned['notes'],
        )

    def confirmation(self):
        savings, amount = self.option['savings'], self.cleaned_data['amount']
        warnings = []
        if data.transaction_today(savings, SavingsTransaction.TransactionType.DEPOSIT, amount):
            warnings.append(f'Setoran {rupiah(amount)} ke rekening ini sudah dicatat hari ini. Pastikan tidak dobel.')
        rows = [
            ('Jenis', savings.product.name),
            ('Rekening', savings.account_number),
            ('Saldo setelah setor', rupiah(self.option['balance'] + amount)),
        ]
        return {'title': 'Setor simpanan', 'amount': amount, 'rows': rows, 'warnings': warnings}

    def save(self, user):
        savings = self.option['savings']
        if savings.member_account is None:
            return super().save(user)
        self.instance = deposit(
            savings.member_account, savings.product.code, amount=self.cleaned_data['amount'],
            notes=self.cleaned_data['notes'], user=user,
        )
        return self.instance

    def done_message(self):
        return (f'{self.instance.savings.product.name} {rupiah(self.instance.amount)} dari {self.member.name} '
                f'tersimpan. Saldo {rupiah(self.instance.balance_after)}.')


class WithdrawalForm(TransactionForm):
    savings = forms.ChoiceField(label='Rekening', widget=forms.RadioSelect)
    amount = AmountField()
    notes = NotesField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.accounts = [
            account for account in data.voluntary_accounts(self.member)
            if account.product.allow_withdrawal and not account.product.withdraw_only_on_exit
        ]
        self.fields['savings'].choices = [(str(a.pk), a.account_number) for a in self.accounts]
        if self.accounts and not self.is_bound and not self.initial:
            self.initial = {'savings': str(self.accounts[0].pk)}

    @property
    def selected_savings(self):
        return str(self['savings'].value() or '')

    def build(self, cleaned):
        self.account = next(a for a in self.accounts if str(a.pk) == cleaned['savings'])
        return SavingsTransaction(
            savings=self.account, transaction_type=SavingsTransaction.TransactionType.WITHDRAWAL,
            amount=cleaned['amount'], notes=cleaned['notes'],
        )

    def confirmation(self):
        account, amount = self.account, self.cleaned_data['amount']
        warnings = []
        if data.transaction_today(account, SavingsTransaction.TransactionType.WITHDRAWAL, amount):
            warnings.append(f'Penarikan {rupiah(amount)} dari rekening ini sudah dicatat hari ini. Pastikan tidak dobel.')
        rows = [
            ('Rekening', account.account_number),
            ('Saldo sekarang', rupiah(account.balance)),
            ('Saldo setelah tarik', rupiah(account.balance - amount)),
        ]
        return {'title': 'Tarik sukarela', 'amount': amount, 'rows': rows, 'warnings': warnings}

    def done_message(self):
        return (f'Penarikan {rupiah(self.instance.amount)} oleh {self.member.name} tersimpan. '
                f'Saldo {rupiah(self.instance.balance_after)}.')


class LoanForm(TransactionForm):
    """Pinjaman baru bertanggal hari ini; nilainya disalin model dari tabel tarif."""

    rate = forms.ModelChoiceField(
        label='Tarif pinjaman', queryset=LoanRateTable.objects.none(), empty_label='Pilih tarif',
    )
    jaminan = forms.ModelChoiceField(
        label='Jaminan (wajib untuk bulanan)', queryset=Jaminan.objects.none(), required=False,
        empty_label='Tanpa jaminan',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        unpaid = Loan.objects.exclude(status=Loan.LoanStatus.LUNAS)
        busy_types = set(unpaid.filter(member=self.member).values_list('loan_type', flat=True))
        rates = (
            LoanRateTable.objects.select_related('loan_rule')
            .exclude(loan_rule__loan_type__in=busy_types)
            .order_by('loan_rule__loan_type', 'loan_amount', 'installment_count')
        )
        self.busy_types = [Loan.LoanType(value).label.lower() for value in sorted(busy_types)]
        self.available = self.member.is_active and rates.exists()

        rate_field = self.fields['rate']
        rate_field.queryset = rates
        groups = {}
        for rate in rates:
            period = 'minggu' if rate.loan_rule.loan_type == Loan.LoanType.WEEKLY else 'bulan'
            groups.setdefault(rate.loan_rule.get_loan_type_display(), []).append((
                rate.pk,
                f'{rupiah(rate.loan_amount)} · {rate.installment_count} {period} · '
                f'angsuran {rupiah(rate.installment_amount)}',
            ))
        rate_field.widget.choices = [('', rate_field.empty_label), *groups.items()]

        jaminan_field = self.fields['jaminan']
        jaminan_field.queryset = (
            Jaminan.objects.filter(member=self.member)
            .exclude(pk__in=unpaid.filter(jaminan__isnull=False).values('jaminan_id'))
            .order_by('pk')
        )
        jaminan_field.label_from_instance = lambda j: ' · '.join(
            filter(None, (j.get_jenis_penjamin_display(), j.keterangan[:60])),
        )

    def build(self, cleaned):
        return Loan(
            member=self.member, loan_rate_table=cleaned['rate'], jaminan=cleaned['jaminan'],
            loan_date=timezone.localdate(),
        )

    def validate_instance(self, instance):
        # Sama dengan yang dijalankan `Loan.save()`: maks satu pinjaman aktif, jaminan, anggota aktif.
        instance.full_clean()

    def confirmation(self):
        loan = self.instance
        period = 'minggu' if loan.loan_type == Loan.LoanType.WEEKLY else 'bulan'
        rows = [
            ('Jenis', loan.get_loan_type_display()),
            ('Biaya admin (dipotong)', rupiah(loan.admin_fee)),
            ('Uang diserahkan', rupiah(loan.disbursed_amount)),
            ('Angsuran', f'{rupiah(loan.installment_amount)} × {loan.installment_duration} {period}'),
            ('Total harus dibayar', rupiah(loan.total_due)),
            ('Angsuran pertama', next(loan.due_dates()).strftime('%d/%m/%Y')),
        ]
        if loan.jaminan:
            rows.append(('Jaminan', loan.jaminan.get_jenis_penjamin_display()))
        return {'title': 'Pinjaman baru', 'amount': loan.loan_amount, 'rows': rows, 'warnings': []}

    def save(self, user):
        self.instance.save()
        return self.instance

    def done_message(self):
        contract = self.instance.legacy_contract_no
        return (f'Pinjaman {rupiah(self.instance.loan_amount)} untuk {self.member.name} tersimpan. '
                + (f'Nomor kontrak {contract}. ' if contract else '') +
                f'Serahkan {rupiah(self.instance.disbursed_amount)}.')


class PenaltyForm(TransactionForm):
    """Tandai satu denda sebagai dibayar (penuh); hanya status pembayarannya yang berubah."""

    PAID_ELSEWHERE = 'Denda ini sudah dibayar atau tidak ditemukan.'

    penalty = forms.ChoiceField(
        label='Denda', widget=forms.RadioSelect, error_messages={'invalid_choice': PAID_ELSEWHERE},
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.penalties = data.unpaid_penalties(self.member)
        self.fields['penalty'].choices = [(str(p.pk), p.reason) for p in self.penalties]
        if self.penalties and not self.is_bound and not self.initial:
            self.initial = {'penalty': str(self.penalties[0].pk)}

    @property
    def selected_penalty(self):
        return str(self['penalty'].value() or '')

    def build(self, cleaned):
        penalty = next(p for p in self.penalties if str(p.pk) == cleaned['penalty'])
        penalty.is_paid = True
        return penalty

    def confirmation(self):
        penalty = self.instance
        others = sum((p.amount for p in self.penalties if p.pk != penalty.pk), data.ZERO)
        rows = [
            ('Pinjaman', penalty.loan.full_label),
            ('Tanggal denda', penalty.penalty_date.strftime('%d/%m/%Y')),
            ('Alasan', penalty.reason),
            ('Denda lain yang belum dibayar', rupiah(others)),
        ]
        warnings = ['Pembayaran denda tidak dapat dibatalkan.']
        return {'title': 'Bayar denda', 'amount': penalty.amount, 'rows': rows, 'warnings': warnings}

    def save(self, user):
        with transaction.atomic():
            # Kunci pinjaman (urutan sama dengan `LoanPenalty.save`) lalu baca ulang: model mengizinkan
            # denda lunas disimpan lagi, padahal kasir tidak boleh menganggapnya pembayaran baru.
            Loan.objects.select_for_update().get(pk=self.instance.loan_id)
            penalty = LoanPenalty.objects.select_related('loan').get(pk=self.instance.pk)
            if penalty.is_paid:
                raise forms.ValidationError(self.PAID_ELSEWHERE)
            penalty.is_paid = True
            penalty.paid_by = user
            penalty.save()
        self.instance = penalty
        return penalty

    def done_message(self):
        message = f'Denda {rupiah(self.instance.amount)} dari {self.member.name} dibayar.'
        if Loan.objects.filter(pk=self.instance.loan_id, status=Loan.LoanStatus.LUNAS).exists():
            message += ' Pinjaman lunas.'
        return message
