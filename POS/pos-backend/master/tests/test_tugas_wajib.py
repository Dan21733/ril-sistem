"""Tugas banyak tempat wajib / tidak wajib (23 Des 2026).

- Formulir: "Semua tempat wajib dihitung" (bawaan tercentang), disimpan di semua tempat satu tugas.
- Tidak wajib: karyawan bisa kirim walau ada tempat yang belum dihitung; tempat itu ditutup ("dilewati"), tidak ada
  yang dicatat. Wajib: ditahan sampai dihitung atau dilepas pemilik.
- Pemilik, wajib atau tidak: sebelum batas melepas tempat yang belum dihitung; setelah batas memilih tempat yang
  diteruskan (tugas biasa) atau melewati lokasi saat ACC sesi (stoknya tidak diubah).
"""
import json
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from master.akun.akses import SEMUA_HAK
from master.layanan import sesi_opname as svc
from master.layanan.lokasi import stok_di
from master.models import Opname, Rak, SesiOpname, Tiket
from master.tests.dasar import Dasar
from master.tests.test_hp import masuk_hp


class TugasWajibTest(Dasar):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from master.layanan import lokasi
        cls.toko = lokasi.lokasi_toko()
        cls.ga = lokasi.simpan_lokasi(cls.admin, hak=SEMUA_HAK, kode="GA", nama="Gudang A")
        cls.gb = lokasi.simpan_lokasi(cls.admin, hak=SEMUA_HAK, kode="GB", nama="Gudang B")
        Rak.objects.create(kode="A3", nama="Rak 3", tempat=cls.ga)
        Rak.objects.create(kode="B1", nama="Rak B1", tempat=cls.gb)

    def setUp(self):
        self.kecil = self.info("Palu", "Kecil")
        self.sesi = svc.buka(self.admin, "Opname Desember", hak=SEMUA_HAK)
        self.url_kirim = reverse("gudang:opname_serahkan")

    def _buka(self, *, wajib=True, sesi=True, lokasi=None):
        self.client.force_login(self.admin)
        isi = {"jenis": "hitung", "untuk": self.gudang.id, "tujuan": "Hitung stok", "tujuan_auto": "1",
               "lokasi": lokasi or [self.ga.id, self.gb.id], "wajib": ["0", "1"] if wajib else ["0"],
               "batas": (timezone.localtime() + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")}
        if sesi:
            isi["sesi"] = self.sesi.id
        r = self.client.post(reverse("master:tiket_baru"), isi, follow=True)
        return r, list(Tiket.objects.filter(untuk=self.gudang).order_by("id"))

    def _kirim(self, a, ids):
        self.client.force_login(self.gudang)
        return self.client.post(self.url_kirim, json.dumps({"dihitung_oleh": "Andi", "grup": a.id, "ids": ids}),
                                content_type="application/json")

    def _hitung_biasa(self, t, rak, jumlah="3"):
        self.client.force_login(self.gudang)
        r = self.client.post(reverse("gudang:opname_simpan"), json.dumps({"tugas": [
            {"id": t.id, "entri": [{"kunci": f"k{t.id}", "varian": self.kecil.id, "rak": rak, "jumlah": jumlah}]}]}),
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)

    def _lewat_batas(self, a):
        Tiket.objects.filter(grup=a.grup).update(batas=timezone.now() - timedelta(minutes=1))

    def test_formulir_menyimpan_wajib(self):
        r, (a, b) = self._buka()
        self.assertEqual((a.wajib, b.wajib), (True, True))
        self.assertNotContains(r, "boleh dilewati")
        Tiket.objects.all().delete()
        r, (a, b) = self._buka(wajib=False)
        self.assertEqual((a.wajib, b.wajib), (False, False))
        self.assertContains(r, "Tempat yang tidak sempat dihitung boleh dilewati.")
        Tiket.objects.all().delete()
        _, (satu,) = self._buka(wajib=False, lokasi=[self.ga.id])      # satu tempat: tidak berlaku
        self.assertTrue(satu.wajib)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("master:tiket_baru")), "Semua tempat wajib dihitung")
        self.client.force_login(self.gudang)
        d = self.client.get(reverse("gudang:opname_data")).json()
        self.assertEqual([t["wajib"] for t in d["tugas"]], [True])

    def test_tidak_wajib_tempat_kosong_dilewati_tanpa_dicatat(self):
        from master.layanan import lokasi
        lokasi.pindah(self.admin, self.kecil, dari=self.toko, ke=self.gb, jumlah=5, hak=SEMUA_HAK)
        _, (a, b) = self._buka(wajib=False)
        svc.simpan(self.gudang, a, [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "4"}])
        r = self._kirim(a, [a.id, b.id])
        self.assertTrue(r.json()["ok"], r.json())
        self.assertEqual((r.json()["terkirim"], r.json()["dilewati"]), ([a.id], [b.id]))
        self.assertIn("Gudang B tidak dihitung", r.json()["pesan"])
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.status, b.status), ("dikirim", "dilewati"))
        self.assertEqual(self.client.get(reverse("gudang:opname_data")).json()["tugas"], [])
        self.assertContains(self.client.get(reverse("gudang:riwayat")), "Tidak dihitung")
        # Sesi: lokasi tempat yang dilewati tidak ikut ACC (tidak ada hitungan atau tugas lain di sana).
        self.sesi.refresh_from_db()
        self.assertEqual(self.sesi.lokasi_lewati, [self.gb.id])
        r = svc.rekap(self.sesi)
        self.assertFalse([x for x in r["belum"] if x["lokasi"].id == self.gb.id])
        self.assertEqual([x["lokasi"].nama for x in r["per_lokasi"] if x["lewati"]], ["Gudang B"])
        # Semua kosong: tetap ditolak.
        Tiket.objects.all().delete()
        _, (c, d) = self._buka(wajib=False)
        r = self._kirim(c, [c.id, d.id])
        self.assertEqual(r.status_code, 409)
        self.assertIn("Belum ada barang yang dihitung", r.json()["pesan"])

    def test_wajib_ditahan_sampai_pemilik_melepas(self):
        _, (a, b) = self._buka(sesi=False)
        self._hitung_biasa(a, "A3")
        r = self._kirim(a, [a.id, b.id])
        self.assertEqual(r.status_code, 409)
        self.assertIn("Gudang B wajib dihitung", r.json()["pesan"])
        self.assertIn("minta pemilik melepas", r.json()["pesan"])
        self.assertEqual(r.json()["tempat"], [b.id])
        self.assertEqual(set(Tiket.objects.values_list("status", flat=True)), {"terbuka"})
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:tiket_detail", args=[a.id]))
        self.assertContains(r, "Semua tempat wajib dihitung; lepas tempat")
        self.assertContains(r, "3 barang dihitung".replace("3", "1"))
        self.assertContains(r, "Lepas dari tugas", count=1)               # hanya tempat yang belum dihitung
        r = self.client.post(reverse("master:tiket_detail", args=[a.id]), {"aksi": "lepas", "tempat": b.id}, follow=True)
        self.assertContains(r, "Gudang B dilepas dari tugas")
        self.assertEqual(Tiket.objects.get(pk=b.id).status, "dilewati")
        r = self._kirim(a, [a.id])
        self.assertTrue(r.json()["ok"], r.json())
        self.assertEqual(Opname.objects.get(tiket=a).status, "diajukan")
        self.assertFalse(Opname.objects.filter(tiket=b).exclude(status="draf").exists())
        # Tempat yang sudah ada hitungannya tidak bisa dilepas.
        Tiket.objects.all().delete()
        _, (c, d) = self._buka(sesi=False)
        self._hitung_biasa(d, "B1")
        self.client.force_login(self.admin)
        r = self.client.post(reverse("master:tiket_detail", args=[c.id]), {"aksi": "lepas", "tempat": d.id}, follow=True)
        self.assertContains(r, "sudah ada hitungannya")
        self.assertEqual(Tiket.objects.get(pk=d.id).status, "terbuka")

    def test_lewat_batas_pemilik_memilih_tempat_yang_diteruskan(self):
        _, (a, b) = self._buka(sesi=False)
        self._hitung_biasa(a, "A3")
        self._lewat_batas(a)
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:tiket_detail", args=[b.id]))        # dibuka dari tempat yang kosong pun bisa
        self.assertContains(r, "Teruskan yang dicentang ke Stok opname")
        self.assertContains(r, f'name="ambil" value="{a.id}" checked')
        self.assertNotContains(r, f'name="ambil" value="{b.id}"')
        self.assertContains(r, "belum ada hitungan, ikut ditutup")
        r = self.client.post(reverse("master:tiket_detail", args=[b.id]), {"aksi": "teruskan_grup", "ambil": [a.id]})
        op = Opname.objects.get(tiket=a)
        self.assertRedirects(r, reverse("master:opname_detail", args=[op.id]), fetch_redirect_response=False)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((op.status, a.status, b.status), ("diajukan", "dikirim", "dilewati"))
        # Ada hitungan tapi tidak dicentang: batal, hitungannya tidak dipakai.
        Tiket.objects.all().delete()
        _, (c, d) = self._buka(sesi=False)
        self._hitung_biasa(c, "A3")
        self._hitung_biasa(d, "B1")
        self._lewat_batas(c)
        self.client.force_login(self.admin)
        r = self.client.post(reverse("master:tiket_detail", args=[c.id]), {"aksi": "teruskan_grup", "ambil": []}, follow=True)
        self.assertContains(r, "Tidak ada yang diteruskan.")
        self.assertEqual(set(Tiket.objects.filter(pk__in=[c.id, d.id]).values_list("status", flat=True)), {"batal"})
        self.assertFalse(Opname.objects.filter(tiket__in=[c, d]).exclude(status="draf").exists())

    def test_belum_lewat_batas_tidak_bisa_diteruskan(self):
        _, (a, b) = self._buka(sesi=False)
        self._hitung_biasa(a, "A3")
        self.client.force_login(self.admin)
        r = self.client.post(reverse("master:tiket_detail", args=[a.id]), {"aksi": "teruskan_grup", "ambil": [a.id]}, follow=True)
        self.assertContains(r, "Batas waktu tugas ini belum lewat")
        self.assertEqual(Tiket.objects.get(pk=a.id).status, "terbuka")

    def test_sesi_acc_dengan_lokasi_dilewati(self):
        from master.layanan import lokasi
        lokasi.pindah(self.admin, self.kecil, dari=self.toko, ke=self.gb, jumlah=5, hak=SEMUA_HAK)
        _, (a, b) = self._buka()                                           # wajib
        svc.simpan(self.gudang, a, [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "4"}])
        self._lewat_batas(a)
        self.client.force_login(self.admin)
        url = reverse("master:opname_sesi", args=[self.sesi.id])
        r = self.client.get(url)
        self.assertContains(r, "Lewati lokasi ini")
        with self.assertRaisesMessage(Exception, "belum dihitung"):
            svc.acc(self.admin, self.sesi, hak=SEMUA_HAK)
        toko_awal = stok_di(self.kecil, self.toko)
        for l in (self.gb, self.toko):
            r = self.client.post(url, {"aksi": "lewati_lokasi", "lokasi": l.id}, follow=True)
            self.assertContains(r, f"{l.nama} dilewati: stoknya tidak diubah saat ACC.")
        r = self.client.get(url)
        self.assertContains(r, "Ikutkan lagi", count=2)
        self.assertContains(r, "Dilewati, stoknya tidak diubah: ")
        r = self.client.post(url, {"aksi": "acc"}, follow=True)
        self.assertContains(r, "dilewati (stok tidak diubah)")
        self.sesi.refresh_from_db()
        self.assertEqual(self.sesi.status, "disetujui")
        self.assertEqual((stok_di(self.kecil, self.ga), stok_di(self.kecil, self.gb), stok_di(self.kecil, self.toko)),
                         (4, 5, toko_awal))
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.status, b.status), ("selesai", "dilewati"))

    def test_sesi_ikutkan_lagi_dan_lepas_tempat(self):
        _, (a, b) = self._buka()
        self.client.force_login(self.admin)
        url = reverse("master:opname_sesi", args=[self.sesi.id])
        r = self.client.get(url)
        self.assertContains(r, "Lepas dari tugas", count=2)                  # dua tempat, belum ada hitungan
        svc.simpan(self.gudang, a, [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "4"}])
        r = self.client.post(url, {"aksi": "lepas_tempat", "tiket": b.id}, follow=True)
        self.assertContains(r, "Gudang B dilepas dari tugas")
        self.assertContains(r, "Lokasinya dilewati sesi ini.")
        self.sesi.refresh_from_db()
        self.assertEqual(self.sesi.lokasi_lewati, [self.gb.id])
        self.assertContains(r, "Buka lagi 4 jam", count=2)                   # a terbuka + b yang dilewati
        # Karyawan kirim tempat lain tanpa menunggu.
        self.assertTrue(self._kirim(a, [a.id]).json()["ok"])
        # Tugas baru di lokasi yang dilewati: lokasinya ikut lagi.
        self._buka(lokasi=[self.gb.id])
        self.sesi.refresh_from_db()
        self.assertEqual(self.sesi.lokasi_lewati, [])

    def test_hp_lepas_dan_teruskan(self):
        _, (a, b) = self._buka(sesi=False)
        self._hitung_biasa(a, "A3")
        masuk_hp(self.client, self.admin)
        url = reverse("hp:tugas_detail", args=[a.id])
        r = self.client.get(url)
        self.assertContains(r, "Lepas Gudang B dari tugas")
        self.assertContains(r, "1 barang dihitung")
        r = self.client.post(url, {"aksi": "lepas", "tempat": b.id})
        self.assertTrue(r.json()["ok"], r.json())
        self.assertEqual(Tiket.objects.get(pk=b.id).status, "dilewati")
        Tiket.objects.all().delete()
        _, (c, d) = self._buka(sesi=False)
        self._hitung_biasa(c, "A3")
        self._hitung_biasa(d, "B1")
        self._lewat_batas(c)
        masuk_hp(self.client, self.admin)
        url = reverse("hp:tugas_detail", args=[d.id])
        r = self.client.get(url)
        self.assertContains(r, "Teruskan yang dicentang")
        r = self.client.post(url, {"aksi": "teruskan_grup", "ambil": f"{c.id},{d.id}"})
        self.assertTrue(r.json()["ok"], r.json())
        self.assertIn("2 tempat diteruskan", r.json()["pesan"])
        self.assertEqual(set(Opname.objects.filter(tiket__in=[c, d]).values_list("status", flat=True)), {"diajukan"})

    def test_sesi_tugas_di_lokasi_dilewati_tidak_menahan_acc(self):
        _, (a, b) = self._buka()
        svc.simpan(self.gudang, a, [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "4"}])
        self.client.force_login(self.gudang)
        self.assertTrue(self._kirim(a, [a.id]).status_code == 409)       # b wajib, masih dihitung
        Tiket.objects.filter(pk=a.id).update(status="dikirim")
        with self.assertRaisesMessage(Exception, "sedang dihitung"):
            svc.acc(self.admin, self.sesi, hak=SEMUA_HAK)
        for l in (self.gb, self.toko):
            svc.lewati_lokasi(self.admin, self.sesi, l.id, hak=SEMUA_HAK)
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:opname_sesi", args=[self.sesi.id]))
        self.assertContains(r, 'Tugas berjalan</div><div style="font-size:22px;font-weight:600">0 ')
        svc.acc(self.admin, self.sesi, hak=SEMUA_HAK)
        self.assertEqual(Tiket.objects.get(pk=b.id).status, "dilewati")
        self.assertEqual(stok_di(self.kecil, self.ga), 4)
