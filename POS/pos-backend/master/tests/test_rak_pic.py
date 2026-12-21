"""PIC membuat rak / posisi lantai dari tablet gudang (21 Des 2026)."""
from django.urls import reverse

from master.layanan import rak as svc_rak
from master.layanan.inti import Tolak
from master.models import Lokasi, Rak, Ruang
from master.tests.dasar import Dasar


class RakPicTest(Dasar):
    def setUp(self):
        self.kr = Lokasi.objects.create(kode="KR-1", nama="Gudang Keramik 1", pic=self.gudang)
        self.lain = Lokasi.objects.create(kode="KR-2", nama="Gudang Keramik 2")
        self.ruang = Ruang.objects.create(lokasi=self.kr, nama="Depan")

    def test_kode_otomatis_dan_hanya_pic(self):
        k1 = svc_rak.buat_oleh_pic(self.gudang, self.kr, jenis="rak", ruang_id=self.ruang.id, baris=3, kolom=2)
        self.assertEqual(k1, "KR1-R1")
        kotak = Rak.objects.filter(induk="KR1-R1")
        self.assertEqual(kotak.count(), 6)
        self.assertEqual(set(kotak.values_list("ruang_id", "dari_pic", "tempat_id").distinct()), {(self.ruang.id, True, self.kr.id)})
        self.assertTrue(Rak.objects.filter(kode="KR1-R1-3-2").exists())
        self.assertEqual(svc_rak.buat_oleh_pic(self.gudang, self.kr, jenis="rak", baris=4, kolom=1), "KR1-R2")
        self.assertTrue(Rak.objects.filter(kode="KR1-R2-4").exists())                     # satu kolom: R2-1..R2-4
        l1 = svc_rak.buat_oleh_pic(self.gudang, self.kr, jenis="lantai", ruang_id=self.ruang.id, nama="dekat pintu")
        self.assertEqual(l1, "KR1-L1")
        self.assertEqual(Rak.objects.get(kode="KR1-L1").jenis, "lantai")
        with self.assertRaises(Tolak):
            svc_rak.buat_oleh_pic(self.gudang, self.lain, jenis="rak", baris=1, kolom=1)   # bukan PIC-nya
        with self.assertRaises(Tolak):
            svc_rak.buat_oleh_pic(self.gudang, self.kr, jenis="rak", baris=0, kolom=1)
        Rak.objects.filter(induk="KR1-R1").delete()                                       # nomor kosong dipakai lagi
        self.assertEqual(svc_rak.buat_oleh_pic(self.gudang, self.kr, jenis="rak", baris=1, kolom=1), "KR1-R1")

    def test_halaman_tablet_dan_tanda_di_master(self):
        self.client.force_login(self.gudang)
        r = self.client.get(reverse("gudang:rak"))
        self.assertContains(r, "+ Rak")
        r = self.client.post(reverse("gudang:rak"), {"jenis": "rak", "lokasi": self.kr.id, "ruang": self.ruang.id,
                                                    "baris": "2", "kolom": "3"}, follow=True)
        self.assertContains(r, "Rak R1 dibuat")
        self.assertContains(r, "R1-2-3 (atas kanan)")
        self.client.force_login(self.admin)
        isi = self.client.get(reverse("master:rak") + f"?lokasi={self.kr.id}").content.decode()
        self.assertIn("baru dari PIC", isi)
        self.client.post(reverse("master:rak") + f"?lokasi={self.kr.id}", {"aksi": "sudah_cek", "kode": "KR1-R1"})
        self.assertFalse(Rak.objects.filter(induk="KR1-R1", dari_pic=True).exists())

    def test_bukan_pic_tidak_ada_menu(self):
        self.kr.pic = None
        self.kr.save()
        self.client.force_login(self.gudang)
        self.assertRedirects(self.client.get(reverse("gudang:rak")), reverse("gudang:beranda"), fetch_redirect_response=False)
