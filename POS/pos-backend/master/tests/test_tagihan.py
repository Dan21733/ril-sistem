"""Jenis tagihan, tempo bawaan supplier (≈), lunasi dulu sebelum pesan lagi (15 Des 2026)."""
import json
from datetime import date, timedelta

from django.urls import reverse

from master.layanan import pembelian as svc
from master.layanan import supplier as svc_sup
from master.layanan.inti import Tolak
from master.models import Log, Supplier
from master.tests.dasar import Dasar


class TagihanTempoTest(Dasar):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.lama = Supplier.objects.create(nama="Toko Lama", tempo_bawaan=60, lunasi_dulu=True)
        cls.biasa = Supplier.objects.create(nama="PT Biasa")

    def _po_datang(self, sup, **lain):
        po = svc.buat(self.admin, supplier_id=sup.id, tanggal_pesan="2026-10-01")
        svc.tambah_baris(po, varian_id=self.info("Palu", "Kecil").id, jumlah=2, harga=5000)
        data = {"mode_ppn": "tanpa", "tanggal_terima": "2026-10-02", **lain}
        for b in po.baris.all():
            data[f"terima_{b.id}"] = b.jumlah_pesan
            data[f"harga_{b.id}"] = b.harga
        svc.catat_datang(self.admin, po, data)
        po.refresh_from_db()
        return po

    def test_jenis_tagihan_dibaca(self):
        self.assertEqual(svc.baca_jenis_tagihan("", "F-1"), "faktur")          # nomor tanpa jenis = faktur
        self.assertEqual(svc.baca_jenis_tagihan("", ""), "")
        self.assertEqual(svc.baca_jenis_tagihan("so", "SO-9"), "so")
        with self.assertRaises(Tolak):
            svc.baca_jenis_tagihan("belum", "F-1")
        with self.assertRaises(Tolak):
            svc.baca_jenis_tagihan("ngawur", "")

    def test_tempo_perkiraan_menunggu_tagihan_dan_ubah_sesudah_acc(self):
        po = self._po_datang(self.lama, jenis_tagihan="belum")
        self.assertEqual((po.jenis_tagihan, po.jatuh_tempo), ("belum", None))
        # Belum ACC: masuk daftar "Menunggu tagihan" tapi belum hutang.
        daftar = svc_sup.nota(supplier=self.lama)
        self.assertEqual(svc_sup.ringkas(daftar)["n"]["tagihan"], 1)
        self.assertEqual(len(svc_sup.saring_status(daftar, "tagihan")), 1)
        svc.acc(self.admin, po)
        po.refresh_from_db()
        self.assertEqual((po.tempo, po.tempo_kira), (date(2026, 10, 2) + timedelta(days=60), True))
        r = svc.ringkasan_hutang(hari_ini=date(2026, 12, 15))
        self.assertIn(po, r["lewat"])                                        # perkiraan ikut dihitung lewat tempo
        x = svc_sup.nota(supplier=self.lama)[0]
        self.assertTrue(x["tempo_kira"] and x["tunggu_tagihan"] and x["terlambat"])
        # Supplier tanpa tempo bawaan: tetap tanpa jatuh tempo (tidak ditebak).
        lain = self._po_datang(self.biasa)
        svc.acc(self.admin, lain)
        lain.refresh_from_db()
        self.assertEqual((lain.tempo, lain.tempo_kira, lain.jenis_tagihan), (None, False, ""))
        # Tagihan datang sesudah ACC: SO + jatuh tempo tertulis menggantikan perkiraan; hutang tetap.
        sisa = po.sisa
        with self.assertRaises(Tolak):
            svc.ubah_tagihan(self.admin, po, {"jenis_tagihan": "so", "nomor_faktur": "SO-77", "jatuh_tempo": "2026-09-01"})
        self.client.force_login(self.admin)
        self.client.post(reverse("master:pembelian_detail", args=[po.id]),
                         {"aksi": "tagihan", "jenis_tagihan": "so", "nomor_faktur": "SO-77", "jatuh_tempo": "2027-01-10"})
        po.refresh_from_db()
        self.assertEqual((po.jenis_tagihan, po.nomor_faktur, po.tempo, po.tempo_kira, po.sisa),
                         ("so", "SO-77", date(2027, 1, 10), False, sisa))
        self.assertTrue(Log.objects.filter(kolom="tagihan", catatan=po.nomor).exists())
        self.assertFalse(svc_sup.nota(supplier=self.lama)[0]["tunggu_tagihan"])

    def test_halaman_dan_peringatan_lunasi(self):
        po = self._po_datang(self.lama, jenis_tagihan="belum")
        svc.acc(self.admin, po)
        po.refresh_from_db()
        p = svc.peringatan_lunasi()
        self.assertEqual(list(p), [self.lama.id])
        self.assertEqual((p[self.lama.id]["sisa"], p[self.lama.id]["n"]), (po.sisa, 1))
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:pembelian_baru"))
        data = json.loads(r.context["peringatan_lunasi"])
        self.assertIn(str(self.lama.id), data)
        self.assertContains(r, 'id="peringatan-lunasi"')
        self.assertContains(self.client.get(reverse("master:hutang")), "≈ ")
        self.assertContains(self.client.get(reverse("master:supplier_nota", args=[self.lama.id]) + "?status=tagihan"),
                            "tagihan menyusul")
        self.assertContains(self.client.get(reverse("master:pembelian_detail", args=[po.id])), "Ubah data tagihan")
        self.assertEqual(self.client.get(reverse("master:pembelian")).status_code, 200)
        # Supplier: tempo bawaan + lunasi dulu dari form; angka ngawur ditolak.
        url = reverse("master:supplier")
        self.client.post(url, {"aksi": "simpan", "id": self.biasa.id, "nama": "PT Biasa", "tempo_bawaan": "30",
                               "lunasi_dulu": "1"})
        self.biasa.refresh_from_db()
        self.assertEqual((self.biasa.tempo_bawaan, self.biasa.lunasi_dulu), (30, True))
        self.client.post(url, {"aksi": "simpan", "id": self.biasa.id, "nama": "PT Biasa", "tempo_bawaan": "abc"})
        self.biasa.refresh_from_db()
        self.assertEqual(self.biasa.tempo_bawaan, 30)
        self.client.post(url, {"aksi": "simpan", "id": self.biasa.id, "nama": "PT Biasa", "tempo_bawaan": ""})
        self.biasa.refresh_from_db()
        self.assertEqual((self.biasa.tempo_bawaan, self.biasa.lunasi_dulu), (None, False))

    def test_gabung_beda_surat_jalan_semua_nomor_tersimpan(self):
        """2 surat jalan + 2 faktur yang datang bersamaan: digabung tanpa mengetik nomor -> dua-duanya tersimpan."""
        from master.models import Kiriman
        a = self._po_datang(self.biasa, nomor_faktur="F-1", nomor_surat_jalan="SJ-A")
        b = self._po_datang(self.biasa, nomor_faktur="F-2", nomor_surat_jalan="sj-a, SJ-B")
        self.client.force_login(self.admin)
        self.client.post(reverse("master:kiriman_gabung"), {"pilih": [a.id, b.id], "nomor_surat_jalan": "",
                                                            "ongkir": "", "bongkar": "", "cara_bagi": "nilai"})
        k = Kiriman.objects.get()
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual((k.nomor_surat_jalan, a.nomor_surat_jalan, b.nomor_surat_jalan), ("SJ-A, SJ-B",) * 3)
        r = self.client.get(reverse("master:pembelian") + "?q=SJ-B")
        self.assertContains(r, a.nomor)
        self.assertContains(r, b.nomor)

    def test_nomor_so_ikut_lanjutan_bisa_dicari_dan_form_datang(self):
        """15 Des 2026: SO punya tempat sendiri; barang yang tidak datang jadi PO lanjutan dengan SO yang sama."""
        po = svc.buat(self.admin, supplier_id=self.biasa.id, tanggal_pesan="2026-12-01")
        svc.tambah_baris(po, varian_id=self.info("Palu", "Kecil").id, jumlah=2, harga=5000)
        svc.tambah_baris(po, varian_id=self.info("Palu", "Besar").id, jumlah=3, harga=7000)
        self.client.force_login(self.admin)
        url = reverse("master:pembelian_detail", args=[po.id])
        r = self.client.get(url)
        self.assertContains(r, "tidak datang")
        self.assertContains(r, "Samakan dengan Tagihan 1")
        self.assertContains(r, 'name="nomor_so"')
        data = {"aksi": "datang", "mode_ppn": "tanpa", "tanggal_terima": "2026-12-02", "nomor_so": "SO-555",
                "jenis_tagihan": "nota", "nomor_faktur": "N-1", "catatan_terima": "Belum datang: Palu Besar."}
        for b in po.baris.all():
            data[f"terima_{b.id}"] = b.jumlah_pesan if b.variant == "Kecil" else 0
            data[f"harga_{b.id}"] = b.harga
        self.client.post(url, data)
        po.refresh_from_db()
        self.assertEqual((po.status, po.nomor_so, po.jenis_tagihan), ("menunggu", "SO-555", "nota"))
        r = self.client.get(url)
        self.assertContains(r, 'class="tidak-datang"')
        self.assertContains(r, 'value="tunggu" required checked')
        self.client.post(url, {"aksi": "acc", "sisa": "tunggu"})
        po.refresh_from_db()
        lanjut = po.lanjutan.get()
        self.assertEqual((po.status, lanjut.nomor_so), ("diterima", "SO-555"))
        self.assertContains(self.client.get(reverse("master:pembelian") + "?q=SO-555"), lanjut.nomor)
        self.assertEqual(len(svc_sup.nota(cari="SO-555")), 2)
        # Ubah tagihan sesudah ACC juga bisa mengubah SO; tercatat di log.
        self.client.post(url, {"aksi": "tagihan", "jenis_tagihan": "nota", "nomor_faktur": "N-1", "nomor_so": "SO-556"})
        po.refresh_from_db()
        self.assertEqual(po.nomor_so, "SO-556")
        self.assertTrue(Log.objects.filter(kolom="nomor SO", baru="SO-556").exists())

    def test_ubah_data_tagihan_sesudah_acc_tanggal_dan_surat_jalan(self):
        po = self._po_datang(self.biasa, nomor_faktur="F-9", nomor_surat_jalan="SJ-1")
        svc.acc(self.admin, po)
        po.refresh_from_db()
        total, tarif = po.total, po.tarif_ppn
        self.client.force_login(self.admin)
        self.client.post(reverse("master:pembelian_detail", args=[po.id]),
                         {"aksi": "tagihan", "jenis_tagihan": "nota", "nomor_faktur": "N-1, N-2", "tanggal_faktur": "2026-12-05",
                          "jatuh_tempo": "2027-01-19", "nomor_surat_jalan": "SJ-1, SJ-2", "nomor_so": "SO-1"})
        po.refresh_from_db()
        self.assertEqual((po.jenis_tagihan, po.nomor_faktur, po.tanggal_faktur, po.nomor_surat_jalan, po.nomor_so),
                         ("nota", "N-1, N-2", date(2026, 12, 5), "SJ-1, SJ-2", "SO-1"))
        self.assertEqual((po.total, po.tarif_ppn), (total, tarif))
        with self.assertRaises(Tolak):
            svc.ubah_tagihan(self.admin, po, {"nomor_faktur": "N-1", "tanggal_faktur": "2027-02-01", "jatuh_tempo": "2027-01-19"})

    def test_form_datang_ringkas_editor_dilipat_dan_pengirim_terakhir(self):
        """19 Des 2026: saat mencatat datang editor dilipat; Dikirim oleh ikut kedatangan terakhir supplier ini."""
        lama = self._po_datang(self.biasa, pengirim="ekspedisi", ekspedisi="JNE Trucking")
        self.assertEqual(lama.pengirim, "ekspedisi")
        po = svc.buat(self.admin, supplier_id=self.biasa.id, tanggal_pesan="2026-12-10")
        svc.tambah_baris(po, varian_id=self.info("Palu", "Kecil").id, jumlah=1, harga=5000)
        self.client.force_login(self.admin)
        url = reverse("master:pembelian_detail", args=[po.id])
        r = self.client.get(url)
        self.assertEqual(r.context["pengirim_terakhir"], ("ekspedisi", "JNE Trucking"))
        self.assertContains(r, '<option value="ekspedisi" selected>')
        self.assertContains(r, 'value="JNE Trucking"')
        self.assertContains(r, '<details id="pesanan" open>')
        self.assertNotContains(r, "{#")                                   # komentar template tidak bocor
        r = self.client.get(url + "?datang=1")
        self.assertContains(r, '<details id="pesanan">')
        self.assertContains(r, "Ubah pesanan")

    def test_bagian_toko_lain_tidak_masuk_stok_dan_catat_acc_sekali_klik(self):
        """19 Des 2026: sebagian langsung untuk toko lain (MAX) saat datang; Catat & ACC sekali klik untuk pemilik."""
        from pos.models import Item
        from master.models import Toko
        maks = Toko.objects.create(kode="MAX", nama="TK. Max Bangunan")
        po = svc.buat(self.admin, supplier_id=self.biasa.id, tanggal_pesan="2026-12-18")
        svc.tambah_baris(po, varian_id=self.info("Palu", "Kecil").id, jumlah=10, harga=5000)
        self.assertTrue(svc.stok_ikut(po))
        b = po.baris.get()
        stok0 = Item.objects.get(item_name="Palu", variant="Kecil").in_stock
        self.client.force_login(self.admin)
        url = reverse("master:pembelian_detail", args=[po.id])
        r = self.client.get(url + "?datang=1")
        for teks in ("TK. Max Bangunan", "data-lokasi-semua", "Catat &amp; ACC", "+ tempat/toko lain"):
            self.assertContains(r, teks)
        dasar = {"aksi": "datang", "mode_ppn": "tanpa", "tanggal_terima": "2026-12-19",
                 f"terima_{b.id}": 10, f"harga_{b.id}": 5000, f"toko_lain_{b.id}": maks.id}
        self.client.post(url, {**dasar, f"jumlah_tl_{b.id}": 11, "lanjut": "acc"})   # lebih dari yang datang
        po.refresh_from_db()
        self.assertEqual(po.status, "dibuat")
        self.client.post(url, {**dasar, f"jumlah_tl_{b.id}": 4, "lanjut": "acc"})
        po.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(po.status, "diterima")                                # catat + ACC sekali klik
        self.assertEqual((b.toko_lain, b.jumlah_toko_lain), (maks, 4))
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, stok0 + 6)   # hanya bagian toko ini
        self.assertEqual(po.total, 50000)                                       # faktur & hutang tetap utuh
        self.assertEqual(svc.sisa_retur(po)[b.id], 6)
        self.assertContains(self.client.get(url), "4 untuk TK. Max Bangunan")
        # Catat saja (tanpa lanjut=acc) tetap menunggu ACC.
        po2 = svc.buat(self.admin, supplier_id=self.biasa.id, tanggal_pesan="2026-12-18")
        svc.tambah_baris(po2, varian_id=self.info("Palu", "Kecil").id, jumlah=2, harga=5000)
        b2 = po2.baris.get()
        self.client.post(reverse("master:pembelian_detail", args=[po2.id]),
                         {"aksi": "datang", "mode_ppn": "tanpa", "tanggal_terima": "2026-12-19", f"terima_{b2.id}": 2, f"harga_{b2.id}": 5000})
        po2.refresh_from_db()
        self.assertEqual(po2.status, "menunggu")
