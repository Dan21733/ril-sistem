"""Opname satu halaman (21 Des 2026): semua tugas hitung di satu halaman, data tablet, antrean dikirim sekaligus."""
import json
from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from master.akun.akses import SEMUA_HAK
from master.layanan import sesi_opname as svc
from master.layanan import tiket
from master.models import HitungTempat, PerangkatOps, Rak
from master.tests.dasar import Dasar
from master.tests.test_ops import LOKAL


class OpnameHalamanTest(Dasar):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        from master.layanan import lokasi
        cls.toko = lokasi.lokasi_toko()
        cls.ga = lokasi.simpan_lokasi(cls.admin, hak=SEMUA_HAK, kode="GA", nama="Gudang A")
        Rak.objects.create(kode="A3", nama="Rak 3", tempat=cls.ga)
        Rak.objects.create(kode="A7", nama="Rak 7", tempat=cls.ga)
        Rak.objects.create(kode="P1", nama="Pajangan 1", tempat=cls.toko)
        cls.gudang2 = get_user_model().objects.create_user("gudang2", password="rahasia-123", first_name="Budi")
        cls.gudang2.groups.add(Group.objects.get(name="Gudang"))

    def setUp(self):
        self.kecil = self.info("Palu", "Kecil")
        self.sesi = svc.buka(self.admin, "Opname Desember", hak=SEMUA_HAK)
        self.client.force_login(self.gudang)

    def _tugas(self, untuk, lokasi, **kw):
        return tiket.buka(self.admin, untuk=untuk, tujuan="hitung", jenis="hitung", hak=SEMUA_HAK,
                          batas=timezone.now() + timedelta(hours=2), lokasi=lokasi.id, sesi=self.sesi, **kw)

    def _simpan(self, *tugas):
        return self.client.post(reverse("gudang:opname_simpan"), json.dumps({"tugas": list(tugas)}),
                                content_type="application/json")

    def test_halaman_dan_data_semua_tugas(self):
        a = self._tugas(self.gudang, self.ga)
        b = self._tugas(self.gudang, self.toko, kategori=["Paku"])
        self._tugas(self.gudang2, self.ga)                      # milik orang lain: tidak ikut
        r = self.client.get(reverse("gudang:opname"))
        self.assertContains(r, 'id="op-tugas"')
        self.assertContains(r, reverse("gudang:sw"))
        self.assertNotContains(r, "localStorage.setItem('gudang-pengguna', '")   # halaman simpanan tidak menulis jejak akun
        d = self.client.get(reverse("gudang:opname_data")).json()
        self.assertEqual(d["pengguna"], self.gudang.pk)
        self.assertEqual([t["id"] for t in d["tugas"]], [a.id, b.id])
        ta, tb = d["tugas"]
        self.assertEqual((ta["lokasi"]["nama"], ta["lingkup"], ta["sesi_nama"]), ("Gudang A", None, "Opname Desember"))
        self.assertIsInstance(tb["lingkup"], list)
        self.assertEqual([x["kode"] for x in ta["rak"] if x["di_lokasi"]], ["A3", "A7"])
        self.assertEqual([x["kode"] for x in tb["rak"] if x["di_lokasi"]], ["P1"])
        palu = next(x for x in d["barang"] if x["i"] == self.kecil.id)
        self.assertEqual(set(palu), {"i", "n", "v", "b", "c", "a", "r", "s", "k"})   # tanpa stok/harga/modal
        self.assertNotIn("stok", json.dumps(d["barang"]))
        # Versi sama: daftar barang tidak dikirim ulang (hemat kuota).
        d2 = self.client.get(reverse("gudang:opname_data") + "?versi=" + d["versi"]).json()
        self.assertEqual((d2["barang"], d2["versi"]), (None, d["versi"]))
        self.assertEqual(set(self.client.get(reverse("gudang:opname_data") + "?ringan=1").json()), {"csrf", "pengguna"})
        # Tugas di daftar Tugas membuka halaman satu halaman ini.
        self.assertContains(self.client.get(reverse("gudang:tiket")), f"{reverse('gudang:opname')}?tugas={a.id}")

    def test_simpan_banyak_tugas_sekaligus(self):
        a = self._tugas(self.gudang, self.ga)
        b = self._tugas(self.gudang, self.toko)
        lain = self._tugas(self.gudang2, self.ga)
        d = self._simpan(
            {"id": a.id, "entri": [{"kunci": "k1", "varian": self.kecil.id, "rak": "A3", "jumlah": "4"}],
             "selesai": [{"rak": "A3", "ya": True}]},
            {"id": b.id, "entri": [{"kunci": "k2", "varian": self.kecil.id, "rak": "P1", "jumlah": "2"},
                                   {"kunci": "k3", "varian": self.kecil.id, "rak": "A3", "jumlah": "1"}]},
            {"id": lain.id, "entri": [{"kunci": "k4", "varian": self.kecil.id, "rak": "A7", "jumlah": "9"}]},
        ).json()["tugas"]
        self.assertEqual((d[str(a.id)]["ok"], d[str(a.id)]["selesai_ok"]), (["k1"], ["A3"]))
        self.assertEqual(d[str(a.id)]["selesai"]["A3"]["milik"], True)
        self.assertEqual(d[str(b.id)]["ok"], ["k2"])
        self.assertEqual([g["kunci"] for g in d[str(b.id)]["gagal"]], ["k3"])    # A3 bukan rak di toko
        self.assertTrue(d[str(lain.id)]["hilang"])                               # bukan miliknya: tidak disentuh
        self.assertEqual(HitungTempat.objects.filter(tiket=a).count(), 1)
        self.assertEqual(HitungTempat.objects.filter(tiket=b).count(), 1)
        self.assertFalse(HitungTempat.objects.filter(tiket=lain).exists())
        # Hitungan tersimpan ikut di data berikutnya (tablet lain / setelah dibuka ulang).
        data = self.client.get(reverse("gudang:opname_data")).json()
        self.assertEqual(data["tugas"][0]["hitungan"], [{"varian": self.kecil.id, "rak": "A3", "jumlah": 4}])
        # Isi rusak: 400; isi satu tugas rusak: hanya tugas itu yang ditolak.
        self.assertEqual(self.client.post(reverse("gudang:opname_simpan"), "[]", content_type="application/json").status_code, 400)
        d = self._simpan({"id": a.id, "entri": "x"}, {"id": b.id, "entri": []}).json()["tugas"]
        self.assertEqual(d[str(a.id)]["pesan"], "Isi kiriman tidak terbaca.")
        self.assertEqual(d[str(b.id)]["ok"], [])

    def test_serahkan_ke_pemilik(self):
        a = self._tugas(self.gudang, self.ga)
        url = reverse("gudang:opname_serahkan")
        kirim = lambda t, **kw: self.client.post(url, json.dumps({"id": t.id, **kw}), content_type="application/json")
        self.assertEqual(kirim(a, dihitung_oleh="Andi").status_code, 409)       # belum ada hitungan
        svc.simpan(self.gudang, a, [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "4"}])
        self.assertTrue(kirim(a, dihitung_oleh="Andi").json()["ok"])
        a.refresh_from_db()
        self.assertEqual((a.status, a.catatan_admin), ("dikirim", "Andi"))
        # Sudah dikirim: hilang dari halaman, antrean yang terlambat ditolak dengan pesan (antrean tetap di tablet).
        self.assertEqual(self.client.get(reverse("gudang:opname_data")).json()["tugas"], [])
        self.assertIn("pesan", self._simpan({"id": a.id, "entri": []}).json()["tugas"][str(a.id)])
        self.assertEqual(kirim(self._tugas(self.gudang2, self.ga)).status_code, 404)

    def test_tugas_hitung_biasa_ikut(self):
        t = tiket.buka(self.admin, untuk=self.gudang, tujuan="Cek palu", jenis="hitung", hak=SEMUA_HAK,
                       batas=timezone.now() + timedelta(hours=2), lokasi=self.ga.id, varian=[self.kecil.id])
        x = next(y for y in self.client.get(reverse("gudang:opname_data")).json()["tugas"] if y["id"] == t.id)
        self.assertEqual((x["sesi"], x["lingkup"], x["pindah_rak"], x["boleh_tambah_rak"]), (None, [self.kecil.id], True, False))
        h = self._simpan({"id": t.id, "entri": [{"kunci": "k1", "varian": self.kecil.id, "rak": "A3", "jumlah": "3"}]}).json()
        self.assertEqual(h["tugas"][str(t.id)]["ok"], ["k1"])
        x = next(y for y in self.client.get(reverse("gudang:opname_data")).json()["tugas"] if y["id"] == t.id)
        self.assertEqual([(y["varian"], y["rak"], float(y["jumlah"])) for y in x["hitungan"]], [(self.kecil.id, "A3", 3.0)])

    def test_tugas_lewat_batas_tetap_tampil_tapi_ditolak(self):
        a = self._tugas(self.gudang, self.ga)
        a.batas = timezone.now() - timedelta(minutes=1)
        a.save()
        x = self.client.get(reverse("gudang:opname_data")).json()["tugas"]
        self.assertEqual([y["id"] for y in x], [a.id])                          # tablet menampilkan "lewat batas"
        h = self._simpan({"id": a.id, "entri": [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "1"}]}).json()
        self.assertIn("pesan", h["tugas"][str(a.id)])
        self.assertFalse(HitungTempat.objects.filter(tiket=a).exists())

    def test_tambah_rak_dari_dalam_tugas(self):
        """22 Des 2026: rak ditambah dari dalam tugas hitung opname, tidak lagi lewat menu Rak di tab atas."""
        from master.models import Ruang
        ruang = Ruang.objects.create(lokasi=self.ga, nama="Depan")
        a = self._tugas(self.gudang, self.ga)
        biasa = tiket.buka(self.admin, untuk=self.gudang, tujuan="Cek", jenis="hitung", hak=SEMUA_HAK,
                           batas=timezone.now() + timedelta(hours=2), lokasi=self.ga.id, varian=[self.kecil.id])
        data = self.client.get(reverse("gudang:opname_data")).json()
        d = {t["id"]: t for t in data["tugas"]}
        self.assertEqual((d[a.id]["boleh_tambah_rak"], d[a.id]["ruang"]), (True, [{"id": ruang.id, "nama": "Depan", "urut": 0}]))
        # Ruangan yang belum punya rak tetap ada di data denah (22 Des 2026): pemilih rak menggambarnya dan,
        # untuk yang boleh menambah rak, menawarkan "+ Rak di Depan".
        self.assertEqual((data["denah"]["Gudang A"]["ruang"]["Depan"]["blok"], data["denah"]["Gudang A"]["ruang"]["Depan"]["urut"]), ([], 0))
        self.assertEqual((d[biasa.id]["boleh_tambah_rak"], d[biasa.id]["ruang"]), (False, []))
        kirim = lambda **kw: self.client.post(reverse("gudang:opname_rak"), json.dumps(kw), content_type="application/json")
        r = kirim(tugas=a.id, jenis="rak", ruang=ruang.id, baris=3, kolom=1)
        self.assertEqual((r.json()["kode"], r.json()["pendek"]), ("GA-R1", "R1"))
        baru = [x for x in r.json()["rak"] if x["induk"] == "GA-R1"]
        self.assertEqual(sorted(x["kode"] for x in baru), ["GA-R1-1", "GA-R1-2", "GA-R1-3"])
        self.assertTrue(all(x["di_lokasi"] and x["ruang"] == "Depan" for x in baru))
        self.assertEqual(Rak.objects.get(kode="GA-R1-1").pic, self.gudang)              # dipegang pembuatnya
        self.assertEqual(kirim(tugas=a.id, jenis="lantai", nama="dekat pintu").json()["kode"], "GA-L1")
        self.assertEqual(kirim(tugas=a.id, jenis="rak", baris=0).status_code, 409)       # ukuran salah: ditolak
        self.assertEqual(kirim(tugas=biasa.id, jenis="rak", baris=2).status_code, 409)   # hitung biasa: tidak bisa
        self.assertEqual(kirim(tugas=self._tugas(self.gudang2, self.ga).id, jenis="rak", baris=2).status_code, 404)
        # Menu Rak tidak lagi di tab atas aplikasi gudang.
        self.assertNotContains(self.client.get(reverse("gudang:tiket")), f'href="{reverse("gudang:rak")}"')

    def test_rak_tanpa_sinyal_pakai_kode_cadangan(self):
        """22 Des 2026: tiap akun yang boleh menambah rak memegang kode cadangan, jadi tablet bisa membuat rak tanpa
        sinyal dengan kode final; dua tablet tidak pernah memakai kode yang sama."""
        from master.layanan import rak as svc_rak
        from master.models import KodeRakCadangan, Ruang
        ruang = Ruang.objects.create(lokasi=self.ga, nama="Belakang")
        a = self._tugas(self.gudang, self.ga)
        lid = str(self.ga.id)
        c = self.client.get(reverse("gudang:opname_data")).json()["cadangan"][lid]
        self.assertEqual(c, {"R": ["GA-R1", "GA-R2", "GA-R3"], "L": ["GA-L1", "GA-L2"]})
        self.assertEqual(self.client.get(reverse("gudang:opname_data")).json()["cadangan"][lid], c)    # tidak bertambah
        # Akun lain di lokasi yang sama memegang nomor sesudahnya.
        b = self._tugas(self.gudang2, self.ga)
        self.client.force_login(self.gudang2)
        self.assertEqual(self.client.get(reverse("gudang:opname_data")).json()["cadangan"][lid]["R"], ["GA-R4", "GA-R5", "GA-R6"])
        kirim = lambda **kw: self.client.post(reverse("gudang:opname_rak"), json.dumps(kw), content_type="application/json").json()
        # Kode cadangan akun lain tidak dipakai: rak dibuat dengan kode bebas berikutnya, tablet diberi tahu.
        r = kirim(tugas=b.id, jenis="rak", kode="GA-R1", baris=2, kolom=1)
        self.assertEqual((r["kode"], r["ganti_dari"]), ("GA-R7", "GA-R1"))
        # Kode cadangan sendiri: dipakai apa adanya (stiker yang sudah ditempel benar); kiriman ulang tidak dobel.
        self.client.force_login(self.gudang)
        r = kirim(tugas=a.id, jenis="rak", kode="GA-R1", ruang=ruang.id, baris=3, kolom=1)
        self.assertEqual(r["kode"], "GA-R1")
        self.assertNotIn("ganti_dari", r)
        self.assertEqual(sorted(Rak.objects.filter(induk="GA-R1").values_list("kode", flat=True)), ["GA-R1-1", "GA-R1-2", "GA-R1-3"])
        self.assertEqual(Rak.objects.get(kode="GA-R1-1").ruang, ruang)
        r = kirim(tugas=a.id, jenis="rak", kode="GA-R1", ruang=ruang.id, baris=3, kolom=1)
        self.assertEqual((r["kode"], Rak.objects.filter(induk="GA-R1").count()), ("GA-R1", 3))
        self.assertEqual(r["cadangan"][lid]["R"], ["GA-R2", "GA-R3", "GA-R8"])       # diisi lagi, melewati kode terpakai
        self.assertEqual(kirim(tugas=a.id, jenis="lantai", kode="GA-L1", nama="dekat pintu")["kode"], "GA-L1")
        # Penomoran otomatis (mis. dari master) melewati kode yang dicadangkan.
        self.assertNotIn(svc_rak._kode_berikut(self.ga, "R"), {"GA-R2", "GA-R3", "GA-R4", "GA-R5", "GA-R6", "GA-R8"})
        # Kode cadangan ternyata sudah dipakai rak lain (dibuat manual): rak dapat kode lain, tablet memindahkan hitungan.
        svc_rak.ubah_ukuran(self.admin, induk="GA-R2", baris=1, kolom=1, tempat=self.ga)
        r = kirim(tugas=a.id, jenis="rak", kode="GA-R2", baris=1, kolom=1)
        self.assertEqual(r["ganti_dari"], "GA-R2")
        self.assertNotEqual(r["kode"], "GA-R2")
        # Dilepas saat tugas dikirim (tidak ada tugas terbuka lagi di lokasi itu) dan saat sesi ditutup.
        svc.simpan(self.gudang, a, [{"kunci": "k", "varian": self.kecil.id, "rak": "GA-R1-1", "jumlah": "4"}])
        self.client.post(reverse("gudang:opname_serahkan"), json.dumps({"id": a.id, "dihitung_oleh": "Andi"}),
                         content_type="application/json")
        self.assertFalse(KodeRakCadangan.objects.filter(untuk=self.gudang).exists())
        self.assertTrue(KodeRakCadangan.objects.filter(untuk=self.gudang2).exists())
        svc.batal(self.admin, self.sesi, hak=SEMUA_HAK)
        self.assertFalse(KodeRakCadangan.objects.exists())

    @override_settings(OPS_WAJIB_PERANGKAT=True, CACHES=LOKAL)
    def test_sw_tanpa_login_dan_tanpa_gerbang(self):
        self.client.logout()
        n = PerangkatOps.objects.count()
        r = self.client.get("/gudang/sw.js")
        self.assertEqual(r.status_code, 200)
        self.assertIn("javascript", r["Content-Type"])
        self.assertEqual(r["Service-Worker-Allowed"], "/gudang/")
        self.assertContains(r, "'/gudang/opname/'")
        self.assertEqual(PerangkatOps.objects.count(), n)                       # tidak tercatat sebagai perangkat baru
        self.assertEqual(self.client.get("/gudang/opname/").status_code, 403)    # halaman tetap lewat gerbang
