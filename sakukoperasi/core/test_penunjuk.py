"""Penunjuk "hubungkan:" yang tetap sama walau impor bulanan diulang dengan keputusan lain. Semua data fiktif."""

import tempfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from django.db import transaction
from django.test import TestCase

from core import tabungan_impor
from core.models import Loan, Member
from core.piutang import importer, mingguan

from .test_impor_mingguan import build_book, build_card, card
from .test_impor_tabungan import build as build_savings
from .test_piutang import build_workbook, loan_row

MERGE = 'alamat:nani fiktif'
WEEKLY = 'anggota:67:budi fiktif'


class PointerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.monthly, cls.card, cls.book, cls.savings = (
            Path(tmp.name) / name for name in ('bulanan.xlsx', 'kartu.xlsx', 'buku.xlsx', 'tabungan.xlsx'))

        def paid(no, year, addr, name):
            return loan_row(no, name, datetime(year, 1, 1), addr, pay=[(1, 1120000, None)])

        build_workbook(cls.monthly, [
            paid(821, 2019, 'Dusun Mawar', 'Nani Fiktif'), paid(822, 2020, 'Perumahan Z', 'Nani Fiktif'),
            paid(823, 2021, 'Gang Kenanga', 'Nani Fiktif'), paid(901, 2022, 'Dusun Melati', 'Budy Fiktif')])
        build_card(cls.card, [card(67, 'Budi Fiktif', 500000)])
        build_book(cls.book, [])
        build_savings(cls.savings, [('Nani Fiktif', 100, 0, 0, 100)],
                      [('Nani Fiktif', 100, None, None, 100), ('Budi Fiktif', 50, None, None, 50)])

    def import_monthly(self, merge):
        importer.write_plan(importer.make_plan(self.monthly, {MERGE: merge}))
        return Loan.objects.get(legacy_contract_no='901').member

    def weekly(self, pointer=''):
        return mingguan.make_plan(self.card, self.book, {WEEKLY: pointer})

    def item(self, plan, name='Budi Fiktif'):
        return next(i for i in plan.items if i.code == 'hubungkan-anggota' and i.name == name)

    def savings_plan(self, **pointers):
        rows = tabungan_impor.read_blocks(self.savings)
        keys = {i.name: i.key for i in tabungan_impor.build_plan(rows, {}).items if i.code == 'hubungkan-anggota'}
        return tabungan_impor.build_plan(rows, {keys[f'{name} Fiktif']: value for name, value in pointers.items()})

    def test_same_decisions_reach_the_same_people_after_other_merges(self):
        codes, owners = set(), set()
        for merge in ('gabung', 'pisah', 'gabung:821+823'):
            with self.subTest(merge), transaction.atomic():
                budi = self.import_monthly(merge)
                codes.add(budi.id_member)
                plan = self.weekly('hubungkan:kontrak-901')
                self.assertEqual((plan.unresolved, plan.members[0].member_id), ([], budi.pk))
                mingguan.write_plan(plan)
                budi.refresh_from_db()
                self.assertEqual(budi.id_week, '067')

                plan = self.savings_plan(Nani='hubungkan:kontrak-823', Budi='hubungkan:mingguan-067')
                self.assertEqual(plan.unresolved, [])
                nani = Loan.objects.get(legacy_contract_no='823').member
                self.assertEqual({a.row.name: a.member_id for a in plan.accounts},
                                 {'Nani Fiktif': nani.pk, 'Budi Fiktif': budi.pk})
                owners.add(nani.id_member)
                transaction.set_rollback(True)
        self.assertGreater(len(codes), 1)  # kode IMP memang bergeser

    def test_review_shows_stable_pointers_and_still_accepts_member_codes(self):
        budi = self.import_monthly('pisah')
        self.assertEqual(self.item(self.weekly()).choices, 'hubungkan:kontrak-901 / anggota-baru')
        for pointer in (budi.id_member, budi.id_member.lower(), ' Kontrak-901 '):
            plan = self.weekly('hubungkan:' + pointer)
            self.assertEqual((plan.unresolved, plan.members[0].member_id), ([], budi.pk), pointer)

        Loan.objects.filter(legacy_contract_no='901').update(legacy_contract_no='')
        self.assertEqual(self.item(self.weekly()).choices, f'hubungkan:{budi.id_member} / anggota-baru')
        Member.objects.filter(pk=budi.pk).update(id_week='067')
        self.assertEqual(self.item(self.savings_plan()).choices, 'hubungkan:mingguan-067 / anggota-baru')
        self.assertEqual(self.savings_plan(Budi='hubungkan:mingguan-67').accounts[-1].member_id, budi.pk)

    def test_wrong_pointers_are_refused_with_the_reason(self):
        self.import_monthly('gabung')
        for pointer, message in (
            ('kontrak-999', 'tidak ada anggota dengan nomor kontrak 999'),
            ('mingguan-067', 'tidak ada anggota dengan nomor mingguan 067'),
            ('IMP-0099', 'anggota "IMP-0099" tidak ditemukan'),
            ('kontrak-821', '"Nani Fiktif" bukan calon di item ini'),
            ('901', 'anggota "901" tidak ditemukan'),
            ('', 'tidak valid'),
        ):
            item, = [i for i in self.weekly(f'hubungkan:{pointer}').unresolved if i.code == 'hubungkan-anggota']
            self.assertIn(message, item.error)
            self.assertIn('hubungkan:kontrak-901 / anggota-baru', item.error)
        with self.assertRaises(importer.ImportBlocked):
            mingguan.run(self.card, self.book, True, {WEEKLY: 'hubungkan:kontrak-821'}, expected=Decimal(500000))

    def test_blocked_member_is_refused_with_the_reason(self):
        budi = self.import_monthly('gabung')
        Member.objects.filter(pk=budi.pk).update(id_week='050')
        item = self.item(self.weekly('hubungkan:kontrak-901'))
        self.assertTrue(item.unresolved)
        self.assertIn('sudah punya nomor mingguan lain', item.error)

    def test_decision_without_any_candidate_is_not_dropped_silently(self):
        self.import_monthly('gabung')
        Member.objects.filter(name='Budy Fiktif').update(name='Zulaikha')
        item = self.item(self.weekly('hubungkan:kontrak-901'))
        self.assertTrue(item.unresolved)
        self.assertIn('bukan calon', item.error)
        self.assertEqual(self.weekly().members[0].member_id, None)

    def test_name_from_an_older_merged_contract_is_still_recognised(self):
        # Digabung lewat keputusan: anggota memakai nama kontrak terbaru, nama lamanya dicatat di pinjaman.
        plan = importer.make_plan(self.monthly, {MERGE: 'pisah'})
        budi = next(m for m in plan.members if m.name == 'Budy Fiktif')
        budi.name = 'Zulaikha'
        importer.write_plan(plan)
        loan = Loan.objects.get(legacy_contract_no='901')
        self.assertEqual((loan.member.name, loan.notes), ('Zulaikha', 'Nama di Excel: Budy Fiktif'))
        self.assertIn('juga tercatat "Budy Fiktif"', self.item(self.weekly()).issue)
        self.assertEqual(self.weekly('hubungkan:kontrak-901').members[0].member_id, loan.member_id)
