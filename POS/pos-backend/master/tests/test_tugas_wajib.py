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
        # Sesi: Gudang B tidak dihitung, jadi barangnya tetap di daftar belum dihitung (tidak diubah saat ACC).
        r = svc.rekap(self.sesi)
        self.assertTrue([x for x in r["belum"] if x["lokasi"].id == self.gb.id])
        per = {x["lokasi"].id: (x["dihitung"], x["belum"]) for x in r["per_lokasi"]}
        self.assertEqual((per[self.ga.id], per[self.gb.id][0]), ((1, 0), 0))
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

    def test_sesi_acc_yang_belum_dihitung_tidak_diubah_dan_perlu_dicek(self):
        from master.layanan import lokasi
        from master.models import SesiCek
        from pos.models import Item
        lokasi.pindah(self.admin, self.kecil, dari=self.toko, ke=self.gb, jumlah=5, hak=SEMUA_HAK)
        total_awal = Item.objects.get(item_name="Palu", variant="Kecil").in_stock
        toko_awal = stok_di(self.kecil, self.toko)
        _, (a, b) = self._buka()                                           # wajib, Gudang B tidak dihitung
        svc.simpan(self.gudang, a, [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "4"}])
        self._lewat_batas(a)
        self.client.force_login(self.admin)
        url = reverse("master:opname_sesi", args=[self.sesi.id])
        r = self.client.get(url)
        self.assertNotContains(r, "Lewati lokasi")
        self.assertContains(r, "belum dihitung, tidak diubah")
        r = self.client.post(url, {"aksi": "acc"}, follow=True)
        self.assertContains(r, "belum dihitung tidak diubah dan masuk daftar Perlu dicek")
        self.sesi.refresh_from_db()
        self.assertEqual(self.sesi.status, "disetujui")
        # Yang dihitung dipakai (Gudang A, total ikut naik); yang tidak dihitung tetap (Gudang B, Toko).
        self.assertEqual((stok_di(self.kecil, self.ga), stok_di(self.kecil, self.gb), stok_di(self.kecil, self.toko)),
                         (4, 5, toko_awal))
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, total_awal + 4)
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.status, b.status), ("selesai", "dilewati"))       # lewat batas tanpa hitungan
        cek = {(c.varian_id, c.lokasi_id): c for c in SesiCek.objects.filter(sesi=self.sesi)}
        self.assertEqual((cek[(self.kecil.id, self.gb.id)].sistem, cek[(self.kecil.id, self.toko.id)].sistem), (5, toko_awal))
        self.assertNotIn((self.kecil.id, self.ga.id), cek)
        # Daftar perlu dicek jadi tugas hitung biasa, satu tempat per lokasi, satu tugas.
        r = self.client.get(url)
        self.assertContains(r, f"Perlu dicek <span")
        pilih = [cek[(self.kecil.id, self.gb.id)].id, cek[(self.kecil.id, self.toko.id)].id]
        r = self.client.post(url, {"aksi": "tugas_cek", "pilih": pilih, "untuk": self.gudang.id}, follow=True)
        self.assertContains(r, "Tugas cek #")
        baru = list(Tiket.objects.filter(tujuan__startswith="Cek barang").order_by("id"))
        self.assertEqual(len(baru), 2)
        self.assertEqual({t.grup for t in baru}, {baru[0].id})
        self.assertEqual({t.sesi_id for t in baru}, {None})
        self.assertEqual([t.saring["varian"] for t in baru], [[self.kecil.id], [self.kecil.id]])
        self.assertEqual(set(SesiCek.objects.filter(pk__in=pilih).values_list("tiket__grup", flat=True)), {baru[0].id})
        self.assertContains(self.client.get(url), reverse("master:tiket_detail", args=[baru[0].id]))

    def test_sesi_lepas_tempat(self):
        _, (a, b) = self._buka()
        self.client.force_login(self.admin)
        url = reverse("master:opname_sesi", args=[self.sesi.id])
        r = self.client.get(url)
        self.assertContains(r, "Lepas dari tugas", count=2)                  # dua tempat, belum ada hitungan
        svc.simpan(self.gudang, a, [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "4"}])
        r = self.client.post(url, {"aksi": "lepas_tempat", "tiket": b.id}, follow=True)
        self.assertContains(r, "Gudang B dilepas dari tugas")
        self.assertEqual(Tiket.objects.get(pk=b.id).status, "dilewati")
        self.assertContains(r, "Buka lagi 4 jam", count=2)                   # a terbuka + b yang dilepas
        self.assertTrue(self._kirim(a, [a.id]).json()["ok"])                 # karyawan kirim tempat lain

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

    def test_acc_rak_di_lokasi_yang_tidak_dihitung_tetap(self):
        from master.models import VarianInfo, VarianRak
        Rak.objects.create(kode="T1", nama="Display 1", tempat=self.toko)
        Rak.objects.create(kode="T2", nama="Display 2", tempat=self.toko)
        VarianInfo.objects.filter(pk=self.kecil.pk).update(rak_id="T1")
        VarianRak.objects.create(varian=self.kecil, rak_id="T2")
        _, (a,) = self._buka(lokasi=[self.ga.id])
        svc.simpan(self.gudang, a, [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "4"}])
        svc.kirim(self.gudang, a)
        svc.acc(self.admin, self.sesi, hak=SEMUA_HAK)
        self.kecil.refresh_from_db()
        self.assertEqual(self.kecil.rak_id, "T1")                            # rak display toko tetap rak utama
        self.assertEqual(sorted(VarianRak.objects.filter(varian=self.kecil).values_list("rak_id", flat=True)), ["A3", "T2"])

    def test_label_grup_tidak_tertukar(self):
        from master.layanan import tiket as svc_tiket
        _, (a, b) = self._buka()
        svc_tiket.lewati(self.admin, a, oleh_pemilik=True, hak=SEMUA_HAK)   # tempat pertama tidak dihitung
        self._lewat_batas(a)
        (g,) = svc_tiket.satukan_baris(list(Tiket.objects.filter(grup=a.grup).order_by("id")), jumlah="n")
        self.assertEqual((g.wakil.id, g.jumlah_wakil), (b.id, 1))           # wakil = yang lewat batas, bukan yang dilewati

    # ------------------------------------------------------------------
    # Lanjutan & terakhir diperbarui (23 Des 2026)
    # ------------------------------------------------------------------

    def _sesi_satu_acc(self):
        """Sesi pertama: Gudang A dihitung (Palu Kecil 4) lalu di-ACC."""
        _, (a,) = self._buka(lokasi=[self.ga.id])
        svc.simpan(self.gudang, a, [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "4"}])
        svc.kirim(self.gudang, a)
        svc.acc(self.admin, self.sesi, hak=SEMUA_HAK)

    def _sesi_dua(self, sejak=True):
        from master.models import SesiOpname
        hari_ini = timezone.localdate()
        self.client.force_login(self.admin)
        self.client.post(reverse("master:opname_sesi_buka"), {"nama": "Lanjutan",
                                                               "dihitung_sejak": f"{hari_ini:%Y-%m-%d}" if sejak else ""})
        self.sesi = SesiOpname.objects.get(status="buka")
        return self.sesi

    def test_lanjutan_sudah_dihitung_tidak_masuk_belum_dan_perlu_dicek(self):
        from master.models import SesiCek
        self._sesi_satu_acc()
        hari_ini = timezone.localdate()
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:opname"))
        self.assertContains(r, f'name="dihitung_sejak" value="{hari_ini:%Y-%m-%d}"')      # saran: sesi yang baru di-ACC
        s2 = self._sesi_dua()
        self.assertEqual(s2.dihitung_sejak, hari_ini)
        kunci = (self.kecil.id, self.ga.id)
        r2 = svc.rekap(s2)
        self.assertNotIn(kunci, {(b["v"].id, b["lokasi"].id) for b in r2["belum"]})
        sudah = {(b["v"].id, b["lokasi"].id): b for b in r2["sudah"]}
        self.assertEqual((sudah[kunci]["terakhir"]["sumber"], sudah[kunci]["terakhir"]["jumlah"]), ("Opname Desember", 4))
        url = reverse("master:opname_sesi", args=[s2.id])
        r = self.client.get(url)
        self.assertContains(r, "Sudah dihitung sebelumnya")
        self.assertContains(r, "1 sudah dihitung sebelumnya")
        # Dikosongkan: semua dihitung dari awal; barang itu kembali ke Belum dihitung, tanggal terakhirnya tampil.
        self.client.post(url, {"aksi": "dihitung_sejak", "tanggal": ""})
        s2.refresh_from_db()
        self.assertIsNone(s2.dihitung_sejak)
        self.assertIn(kunci, {(b["v"].id, b["lokasi"].id) for b in svc.rekap(s2)["belum"]})
        self.assertContains(self.client.get(url + "?tab=belum"), "· Opname Desember")
        self.client.post(url, {"aksi": "dihitung_sejak", "tanggal": f"{hari_ini:%Y-%m-%d}"})
        # ACC sesi lanjutan (Gudang B dihitung): yang sudah dihitung sebelumnya tidak masuk Perlu dicek.
        _, semua = self._buka(lokasi=[self.gb.id])
        b = [t for t in semua if t.sesi_id == s2.id][0]
        svc.simpan(self.gudang, b, [{"kunci": "k", "varian": self.kecil.id, "rak": "B1", "jumlah": "2"}])
        svc.kirim(self.gudang, b)
        s2.refresh_from_db()
        svc.acc(self.admin, s2, hak=SEMUA_HAK)
        cek = set(SesiCek.objects.filter(sesi=s2).values_list("varian_id", "lokasi_id"))
        self.assertNotIn(kunci, cek)
        self.assertIn((self.kecil.id, self.toko.id), cek)
        self.assertEqual((stok_di(self.kecil, self.ga), stok_di(self.kecil, self.gb)), (4, 2))
        r = self.client.get(url)
        self.assertContains(r, "Terakhir diperbarui")

    def test_lanjutan_dihitung_lagi_ditandai_menggantikan(self):
        self._sesi_satu_acc()
        s2 = self._sesi_dua()
        _, semua = self._buka(lokasi=[self.ga.id])
        b = [t for t in semua if t.sesi_id == s2.id][0]
        svc.simpan(self.gudang, b, [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "3"}])
        r2 = svc.rekap(s2)
        self.assertEqual([(x["v"].id, x["lokasi"].id) for x in r2["lagi"]], [(self.kecil.id, self.ga.id)])
        url = reverse("master:opname_sesi", args=[s2.id])
        self.assertContains(self.client.get(url), "1 dihitung lagi, menggantikan hitungan sebelumnya")
        self.assertContains(self.client.get(url + "?tab=semua"), "hitungan sesi ini menggantikan, bukan menambah")

    def test_terakhir_diperbarui_dari_tugas_hitung_biasa(self):
        from master.layanan import opname as svc_op
        _, (t,) = self._buka(sesi=False, lokasi=[self.gb.id])
        self._hitung_biasa(t, "B1", "6")
        self.client.force_login(self.gudang)
        r = self.client.post(self.url_kirim, json.dumps({"dihitung_oleh": "Andi", "id": t.id}), content_type="application/json")
        self.assertTrue(r.json()["ok"], r.json())
        op = Opname.objects.get(tiket=t)
        svc_op.acc(self.admin, op, [x.id for x in op.baris.all()], hak=SEMUA_HAK)
        x = svc.riwayat_hitung({self.kecil.id})[(self.kecil.id, self.gb.id)]
        self.assertEqual((x["sumber"], x["jumlah"]), (f"Stok opname #{op.id}", 6))
