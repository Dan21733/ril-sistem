"""PIC membuat rak / posisi lantai dari tablet gudang (21 Des 2026)."""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from master.akun.akses import SEMUA_HAK
from master.layanan import sesi_opname, tiket

from master.layanan import rak as svc_rak
from master.layanan.inti import Tolak
from master.models import HakAkun, Lokasi, Rak, Ruang
from master.tests.dasar import Dasar


class RakPicTest(Dasar):
    def setUp(self):
        self.kr = Lokasi.objects.create(kode="KR-1", nama="Gudang Keramik 1", pic=self.gudang)
        self.lain = Lokasi.objects.create(kode="KR-2", nama="Gudang Keramik 2")
        self.ruang = Ruang.objects.create(lokasi=self.kr, nama="Depan")
        self._hak(self.gudang, ["gudang", "gudang_hitung", "pic"])   # PIC gudang (hak "pic")
        # Rak baru hanya saat stock opname (21 Des 2026): tugas hitung sesi di Gudang Keramik 1.
        self.sesi = sesi_opname.buka(self.admin, "Uji coba", hak=SEMUA_HAK)
        self.tugas = tiket.buka(self.admin, untuk=self.gudang, tujuan="hitung", jenis="hitung", hak=SEMUA_HAK,
                                batas=timezone.now() + timedelta(hours=2), lokasi=self.kr.id, sesi=self.sesi)

    def _hak(self, user, hak):
        HakAkun.objects.update_or_create(user=user, defaults={"hak": hak})
        user.__dict__.pop("_hak_master", None)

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
        self.assertEqual(Rak.objects.get(kode="KR1-R1-3-2").pic, self.gudang)              # dipegang pembuatnya
        with self.assertRaises(Tolak):                                                    # bukan lokasi tugas opname-nya
            svc_rak.buat_oleh_pic(self.gudang, self.lain, jenis="rak", baris=1, kolom=1)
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
        # Dari halaman hitung opname: tombol + Rak ke lokasi tugas, lalu kembali ke hitung.
        hitung = self.client.get(reverse("gudang:tiket_hitung", args=[self.tugas.id]))
        self.assertContains(hitung, f"?lokasi={self.kr.id}&amp;kembali=")
        self.assertContains(self.client.get(reverse("gudang:rak") + f"?lokasi={self.kr.id}&kembali=/gudang/tiket/{self.tugas.id}/hitung/"),
                            "Kembali ke hitung")
        self.assertContains(self.client.get(reverse("gudang:ajukan")), '<optgroup label="')   # lokasi berkelompok
        self.client.force_login(self.admin)
        isi = self.client.get(reverse("master:rak") + f"?lokasi={self.kr.id}").content.decode()
        self.assertIn("baru dari PIC", isi)
        self.client.post(reverse("master:rak") + f"?lokasi={self.kr.id}", {"aksi": "sudah_cek", "kode": "KR1-R1"})
        self.assertFalse(Rak.objects.filter(induk="KR1-R1", dari_pic=True).exists())

    def test_tanpa_stock_opname_tidak_bisa_tambah_rak(self):
        sesi_opname.batal(self.admin, self.sesi, hak=SEMUA_HAK)                          # di luar opname
        with self.assertRaises(Tolak):
            svc_rak.buat_oleh_pic(self.gudang, self.kr, jenis="lantai")
        self.client.force_login(self.gudang)
        self.assertRedirects(self.client.get(reverse("gudang:rak")), reverse("gudang:beranda"), fetch_redirect_response=False)

    def test_super_admin_kasir_boleh_di_semua_lokasi(self):
        from pos import pengaturan
        from master.layanan import akun_karyawan
        from master.models import AkunKaryawan
        from pos.models import Worker
        Worker.objects.get_or_create(id="ID009", defaults={"name": "Daniel", "pin": "x"})
        AkunKaryawan.objects.create(user=self.finance, worker_id="ID009")
        with self.assertRaises(Tolak):
            svc_rak.buat_oleh_pic(self.finance, self.lain, jenis="lantai")
        pengaturan.simpan(super_kasir="ID009")
        pengaturan.lupakan_cache()
        try:
            self.assertEqual(svc_rak.buat_oleh_pic(self.finance, self.lain, jenis="lantai"), "KR2-L1")
            self.assertGreaterEqual(len(svc_rak.lokasi_pic(self.finance)), 2)
        finally:
            pengaturan.simpan(super_kasir="")
            pengaturan.lupakan_cache()

    def test_pic_ruangan_di_antara_rak_dan_lokasi(self):
        """Yang paling dekat dipakai: PIC rak, lalu PIC ruangan, lalu PIC lokasi (21 Des 2026)."""
        from django.contrib.auth import get_user_model
        b = get_user_model().objects.create_user("sari", password="x", first_name="Sari")
        self._hak(b, ["gudang", "pic"])
        svc_rak.buat(self.admin, induk="DP", nama="Rak DP", baris=2, kolom=1, tempat=self.kr)
        Rak.objects.filter(induk="DP").update(ruang=self.ruang)
        rak = lambda: Rak.objects.select_related("ruang", "tempat").get(kode="DP-1")
        self.assertEqual(rak().pic_efektif_id, self.gudang.pk)                           # ikut lokasi
        self.client.force_login(self.admin)
        self.client.post(reverse("master:rak") + f"?lokasi={self.kr.id}",
                         {"aksi": "ruang_ubah", "id": self.ruang.id, "nama": "Depan", "pic": b.id})
        self.assertEqual(rak().pic_efektif_id, b.pk)                                     # ikut ruangan
        isi = self.client.get(reverse("master:rak") + f"?lokasi={self.kr.id}&buka=DP").content.decode()
        self.assertIn("ikut ruangan (Sari)", isi)
        Rak.objects.filter(induk="DP").update(pic=self.gudang)
        self.assertEqual(rak().pic_efektif_id, self.gudang.pk)                           # rak sendiri menang
        self.client.post(reverse("master:rak") + f"?lokasi={self.kr.id}",
                         {"aksi": "ruang_ubah", "id": self.ruang.id, "nama": "Depan", "pic": ""})
        self.ruang.refresh_from_db()
        self.assertIsNone(self.ruang.pic)
