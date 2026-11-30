"""Nama barang dengan karakter rusak (30 Nov 2026)."""
from django.urls import reverse

from master.layanan import nama_rusak as svc
from master.models import ItemInfo, VarianInfo
from master.tests.dasar import Dasar
from pos.models import Item


class NamaRusakTest(Dasar):
    def test_usulan(self):
        self.assertEqual(svc.usulan("Paku Beton Malvin 4ï¿½½"), "Paku Beton Malvin 4½")
        self.assertEqual(svc.usulan("Pipa 1Â½ inch"), "Pipa 1½ inch")
        self.assertEqual(svc.usulan("CafÃ© Lantai"), "Café Lantai")
        self.assertEqual(svc.usulan("Kran � Tembok"), "Kran Tembok")
        self.assertFalse(svc.rusak("Paku Beton 4½"))

    def test_halaman_betulkan_barang_dan_varian(self):
        palu = self.info("Palu", "Kecil")
        from master.akun.akses import SEMUA_HAK
        from master.layanan import inti
        inti.ganti_nama_varian(self.admin, palu, "4ï¿½½", hak=SEMUA_HAK)          # meniru data impor lama
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:nama_rusak"))
        self.assertContains(r, 'value="4½"')
        self.client.post(reverse("master:nama_rusak"), {"pilih": [f"varian:{palu.pk}"], f"baru_varian:{palu.pk}": "4½"})
        self.assertTrue(VarianInfo.objects.filter(item_name="Palu", variant="4½").exists())
        self.assertTrue(Item.objects.filter(item_name="Palu", variant="4½").exists())
        self.assertContains(self.client.get(reverse("master:nama_rusak")), "Tidak ada nama yang rusak")
