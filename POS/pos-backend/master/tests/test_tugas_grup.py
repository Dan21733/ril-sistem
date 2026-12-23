"""Satu tugas untuk banyak tempat (22 Des 2026): tiap tempat tetap satu tiket (laporan per lokasi tetap ada),
tampil satu tugas di gudang, di master, dan di HP pemilik; karyawan mengirim semua tempat sekaligus."""
import json
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from master.akun.akses import SEMUA_HAK
from master.layanan import push
from master.layanan import sesi_opname as svc
from master.models import Opname, Rak, Tiket
from master.tests.dasar import Dasar
from master.tests.test_hp import masuk_hp


class TugasGrupTest(Dasar):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Group
        from master.layanan import lokasi
        cls.toko = lokasi.lokasi_toko()
        cls.ga = lokasi.simpan_lokasi(cls.admin, hak=SEMUA_HAK, kode="GA", nama="Gudang A")
        Rak.objects.create(kode="A3", nama="Rak 3", tempat=cls.ga)
        Rak.objects.create(kode="P1", nama="Pajangan 1", tempat=cls.toko)
        cls.gudang2 = get_user_model().objects.create_user("gudang2", password="rahasia-123", first_name="Budi")
        cls.gudang2.groups.add(Group.objects.get(name="Gudang"))

    def setUp(self):
        self.kecil = self.info("Palu", "Kecil")
        self.sesi = svc.buka(self.admin, "Opname Desember", hak=SEMUA_HAK)
        self.url_kirim = reverse("gudang:opname_serahkan")

    def _buka_grup(self, sesi=True):
        """Lewat formulir pemilik: satu orang, dua tempat sekaligus."""
        self.client.force_login(self.admin)
        isi = {"jenis": "hitung", "untuk": self.gudang.id, "tujuan": "Hitung stok di Gudang A, Toko", "tujuan_auto": "1",
               "lokasi": [self.ga.id, self.toko.id],
               "batas": (timezone.localtime() + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")}
        if sesi:
            isi["sesi"] = self.sesi.id
        r = self.client.post(reverse("master:tiket_baru"), isi, follow=True)
        a, b = Tiket.objects.filter(untuk=self.gudang).order_by("id")
        return r, a, b

    def _kirim(self, **isi):
        return self.client.post(self.url_kirim, json.dumps({"dihitung_oleh": "Andi", **isi}), content_type="application/json")

    def _isi_dua(self, a, b):
        svc.simpan(self.gudang, a, [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "4"}])
        svc.simpan(self.gudang, b, [{"kunci": "k", "varian": self.kecil.id, "rak": "P1", "jumlah": "2"}])

    def test_buat_dua_tempat_jadi_satu_tugas(self):
        r, a, b = self._buka_grup()
        self.assertEqual((a.grup, b.grup), (a.id, a.id))
        self.assertEqual((a.saring["lokasi"], b.saring["lokasi"]), (self.ga.id, self.toko.id))   # tiket tetap per tempat
        self.assertContains(r, f"Tugas hitung #{a.id} dibuka untuk")
        self.assertContains(r, "2 tempat (Gudang A, ")
        # Satu tempat: tanpa grup, seperti dulu.
        satu = self.client.post(reverse("master:tiket_baru"), {
            "jenis": "hitung", "untuk": self.gudang2.id, "tujuan": "Cek A", "lokasi": [self.ga.id], "sesi": self.sesi.id,
            "batas": (timezone.localtime() + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")})
        self.assertEqual(satu.status_code, 302)
        self.assertIsNone(Tiket.objects.get(untuk=self.gudang2).grup)

    def test_gudang_satu_kartu_dan_kirim_semua_sekaligus(self):
        _, a, b = self._buka_grup()
        self.client.force_login(self.gudang)
        r = self.client.get(reverse("gudang:tiket"))
        self.assertContains(r, f"#{a.id} · ", count=1)
        self.assertNotContains(r, f"#{b.id} · ")
        self.assertContains(r, "Hitung stok di 2 tempat")
        self.assertContains(r, "Gudang A, ")
        self.assertContains(r, " · semua barang")
        d = self.client.get(reverse("gudang:opname_data")).json()
        self.assertEqual([(t["id"], t["grup"]) for t in d["tugas"]], [(a.id, a.id), (b.id, a.id)])
        # Satu tempat belum dihitung: ditolak semua, tidak ada yang terkirim.
        svc.simpan(self.gudang, a, [{"kunci": "k", "varian": self.kecil.id, "rak": "A3", "jumlah": "4"}])
        r = self._kirim(grup=a.id, ids=[a.id, b.id])
        self.assertEqual(r.status_code, 409)
        self.assertIn("Belum ada yang terkirim", r.json()["pesan"])
        self.assertIn("wajib dihitung", r.json()["pesan"])            # bawaan wajib (23 Des 2026)
        self.assertEqual(r.json()["tempat"], [b.id])
        self.assertEqual(set(Tiket.objects.filter(pk__in=[a.id, b.id]).values_list("status", flat=True)), {"terbuka"})
        svc.simpan(self.gudang, b, [{"kunci": "k", "varian": self.kecil.id, "rak": "P1", "jumlah": "2"}])
        r = self._kirim(grup=a.id, ids=[a.id, b.id])
        self.assertTrue(r.json()["ok"], r.json())
        self.assertEqual(r.json()["terkirim"], [a.id, b.id])
        self.assertIn(f"Tugas #{a.id} dikirim: 2 tempat, 2 hitungan", r.json()["pesan"])
        self.assertEqual(set(Tiket.objects.filter(pk__in=[a.id, b.id]).values_list("status", flat=True)), {"dikirim"})
        self.assertEqual(set(Tiket.objects.filter(pk__in=[a.id, b.id]).values_list("catatan_admin", flat=True)), {"Andi"})
        self.assertEqual(self.client.get(reverse("gudang:opname_data")).json()["tugas"], [])
        r = self.client.get(reverse("gudang:riwayat"))
        self.assertContains(r, f"#{a.id} · ", count=1)
        self.assertContains(r, "↳ ", count=2)

    def test_kirim_grup_ditolak_kalau_tablet_belum_tahu_semua_tempat(self):
        _, a, b = self._buka_grup()
        self._isi_dua(a, b)
        self.client.force_login(self.gudang)
        r = self._kirim(grup=a.id, ids=[a.id])            # tablet lama: belum tahu tempat b
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.json()["perbarui"])
        self.assertEqual(Tiket.objects.get(pk=a.id).status, "terbuka")
        self.client.force_login(self.gudang2)              # bukan miliknya
        r = self._kirim(grup=a.id, ids=[a.id, b.id])
        self.assertEqual(r.status_code, 409)
        self.assertEqual(Tiket.objects.get(pk=a.id).status, "terbuka")

    def test_master_dan_hp_satu_baris_lencana_satu(self):
        _, a, b = self._buka_grup()
        self._isi_dua(a, b)
        self.client.force_login(self.gudang)
        self.assertTrue(self._kirim(grup=a.id, ids=[a.id, b.id]).json()["ok"])
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:tiket"))
        self.assertContains(r, f'data-grup="{a.id}"', count=1)
        self.assertContains(r, f'data-induk="{a.id}"', count=2)          # rincian tiap tempat
        self.assertContains(r, reverse("master:tiket_detail", args=[b.id]))
        self.assertContains(r, 'Tugas karyawan<span class="angka-menu">1</span>')   # satu tugas, bukan dua
        r = self.client.get(reverse("master:opname_sesi", args=[self.sesi.id]))
        self.assertContains(r, f'data-grup="{a.id}"', count=1)
        self.assertContains(r, "Buka lagi 4 jam", count=2)               # aksi tetap per tempat
        # Notifikasi HP: satu permintaan ACC untuk satu tugas.
        tugas = [s for s in push.menunggu() if s[1] == "tugas"]
        self.assertEqual(len(tugas), 1)
        self.assertIn("(Gudang A, ", tugas[0][3])
        kunci = tugas[0][0]
        Tiket.objects.filter(pk=b.id).update(status="selesai")         # satu tempat di-ACC: tidak ada notifikasi baru
        self.assertEqual([s[0] for s in push.menunggu() if s[1] == "tugas"], [kunci])
        Tiket.objects.filter(pk=b.id).update(status="dikirim")
        masuk_hp(self.client, self.admin)
        r = self.client.get(reverse("hp:tugas"))
        self.assertContains(r, f"#{a.id} · ", count=1)
        self.assertNotContains(r, f"#{b.id} · ")
        r = self.client.get(reverse("hp:tugas_detail", args=[a.id]))
        self.assertContains(r, f"Tugas #{a.id} · 2 tempat")
        self.assertContains(r, reverse("hp:tugas_detail", args=[b.id]))

    def test_satu_tempat_dibuka_lagi_tetap_nomor_tugas_yang_sama(self):
        _, a, b = self._buka_grup()
        self._isi_dua(a, b)
        self.client.force_login(self.gudang)
        self._kirim(grup=a.id, ids=[a.id, b.id])
        svc.kembalikan(self.admin, b, hak=SEMUA_HAK)                 # pemilik minta Toko dihitung lagi
        r = self.client.get(reverse("gudang:tiket"))
        self.assertContains(r, f"#{a.id} · ", count=1)
        d = self.client.get(reverse("gudang:opname_data")).json()
        self.assertEqual([(t["id"], t["grup"]) for t in d["tugas"]], [(b.id, a.id)])
        r = self._kirim(grup=a.id, ids=[b.id])
        self.assertTrue(r.json()["ok"], r.json())
        self.assertIn(f"Tugas #{a.id} dikirim (1 hitungan)", r.json()["pesan"])

    def test_hitung_biasa_dua_tempat_laporan_per_lokasi(self):
        _, a, b = self._buka_grup(sesi=False)
        self.assertEqual((a.sesi_id, a.grup, b.grup), (None, a.id, a.id))
        self.client.force_login(self.gudang)
        simpan = lambda t, rak: self.client.post(reverse("gudang:opname_simpan"), json.dumps({"tugas": [
            {"id": t.id, "entri": [{"kunci": "k1", "varian": self.kecil.id, "rak": rak, "jumlah": "3"}]}]}),
            content_type="application/json")
        simpan(a, "A3")
        simpan(b, "P1")
        r = self._kirim(grup=a.id, ids=[a.id, b.id])
        self.assertTrue(r.json()["ok"], r.json())
        self.assertIn("Stok dan rak berubah setelah pemilik ACC", r.json()["pesan"])
        ops = list(Opname.objects.filter(tiket__in=[a, b]).order_by("tiket_id"))
        # Laporan per lokasi tetap terpisah (opname toko/display tercatat tanpa lokasi, seperti biasa).
        self.assertEqual([(o.status, o.lokasi_id) for o in ops], [("diajukan", self.ga.id), ("diajukan", None)])
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:opname_detail", args=[ops[0].id]))
        self.assertContains(r, f"Bagian dari tugas <b>#{a.id}</b> untuk 2 tempat")
        self.assertContains(r, reverse("master:opname_detail", args=[ops[1].id]))
        self.assertContains(r, "menunggu ACC")

    def test_hitung_ulang_banyak_lokasi_satu_tugas(self):
        from master.layanan import lokasi
        lokasi.pindah(self.admin, self.kecil, dari=self.toko, ke=self.ga, jumlah=5, hak=SEMUA_HAK)
        r = svc.rekap(self.sesi)
        pasang = [f"{x['v'].id}-{x['lokasi'].id}" for x in r["belum"] if x["v"].id == self.kecil.id]
        self.assertEqual(len(pasang), 2)
        hasil = svc.tugas_ulang(self.admin, self.sesi, pasang, untuk=self.gudang, hak=SEMUA_HAK)
        g = min(t.pk for t in hasil)
        self.assertEqual(set(Tiket.objects.filter(pk__in=[t.pk for t in hasil]).values_list("grup", flat=True)), {g})
