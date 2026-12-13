"""Uji: Supplier, pembelian (PO), retur, ongkir, faktur tanpa PO."""
from datetime import date
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import QueryDict
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from pos.models import Item

from master.layanan.inti import Tolak
from master.models import Log
from master.tests.dasar import Dasar, PENYIMPANAN_UJI


class SupplierTest(Dasar):
    def test_tambah_ubah_dan_hak(self):
        from master.models import Supplier
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get(reverse("master:supplier")).status_code, 403)
        self.client.force_login(self.admin)
        self.client.post(reverse("master:supplier"), {"aksi": "tambah", "nama": "PT Sumber Jaya", "pkp": "1", "npwp": "01.234"})
        s = Supplier.objects.get()
        self.assertEqual((s.nama, s.pkp, s.npwp), ("PT Sumber Jaya", True, "01.234"))
        self.client.post(reverse("master:supplier"), {"aksi": "tambah", "nama": "pt sumber jaya"})
        self.assertEqual(Supplier.objects.count(), 1)
        self.client.post(reverse("master:supplier"), {"aksi": "simpan", "id": s.id, "nama": "PT Sumber Jaya Abadi", "pkp": "0"})
        s.refresh_from_db()
        self.assertEqual((s.nama, s.pkp), ("PT Sumber Jaya Abadi", False))
        self.assertEqual(self.client.get(reverse("master:supplier") + "?buka=%d" % s.id).status_code, 200)

    def test_nama_lain(self):
        from master.layanan import pemasok, supplier as svc
        from master.models import ItemInfo, Supplier
        self.client.force_login(self.admin)
        url = reverse("master:supplier")
        self.client.post(url, {"aksi": "tambah", "nama": "CV Sumber Jaya", "alias": "Ko Ahong ; SJ, sj,  Pak Budi sales"})
        s = Supplier.objects.get()
        self.assertEqual(s.alias, "Ko Ahong, SJ, Pak Budi sales")
        self.assertEqual(s.nama_lengkap, "CV Sumber Jaya (Ko Ahong, SJ, Pak Budi sales)")
        # Cari pakai nama lain.
        self.assertContains(self.client.get(url + "?q=ahong"), "CV Sumber Jaya")
        self.assertNotContains(self.client.get(url + "?q=tidakada"), "juga: Ko Ahong")
        # Nama lain tidak boleh dipakai dua supplier.
        self.client.post(url, {"aksi": "tambah", "nama": "Toko Lain", "alias": "sj"})
        self.assertFalse(Supplier.objects.filter(nama="Toko Lain").exists())
        self.client.post(url, {"aksi": "tambah", "nama": "ko ahong"})
        self.assertEqual(Supplier.objects.count(), 1)
        # Mengetik nama lain di panel barang memakai supplier yang sama, bukan membuat baru.
        self.assertEqual(svc.cari_persis("ko AHONG"), s)
        palu = ItemInfo.objects.get(item_name="Palu")
        self.client.post(reverse("master:item", args=[palu.id]), {"aksi": "pemasok_tambah", "supplier": "SJ", "catatan": ""})
        self.assertEqual(Supplier.objects.count(), 1)
        self.assertEqual(palu.pemasok.get().supplier, s)
        self.assertContains(self.client.get(reverse("master:item_panel", args=[palu.id])), 'label="= CV Sumber Jaya"')
        # Simpan ulang dengan alias sendiri tidak dianggap bentrok.
        self.client.post(url, {"aksi": "simpan", "id": s.id, "nama": "CV Sumber Jaya", "alias": "Ko Ahong, SJ"})
        s.refresh_from_db()
        self.assertEqual(s.alias, "Ko Ahong, SJ")


class PembelianTest(Dasar):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from datetime import date
        from master.models import Supplier, TarifPPN
        cls.supplier = Supplier.objects.create(nama="PT Sumber", pkp=True)
        TarifPPN.objects.create(mulai=date(2025, 1, 1), persen="11")

    def _po(self, baris=(("Palu", "Kecil", 10, 1110),)):
        from master.layanan import pembelian as svc
        po = svc.buat(self.admin, supplier_id=self.supplier.id, tanggal_pesan="2026-10-01")
        for nama, varian, qty, harga in baris:
            svc.tambah_baris(po, varian_id=self.info(nama, varian).id, jumlah=qty, harga=harga)
        return po

    def _datang(self, po, mode="termasuk", terima=None, catatan="", **lain):
        from master.layanan import pembelian as svc
        data = {"mode_ppn": mode, "tanggal_terima": "2026-10-02", "catatan_terima": catatan, **lain}
        for b in po.baris.all():
            data[f"terima_{b.id}"] = (terima or {}).get(b.item_name, b.jumlah_pesan)
            data[f"harga_{b.id}"] = b.harga
        svc.catat_datang(self.admin, po, data)
        po.refresh_from_db()
        return po

    def test_pisah_pajak(self):
        from master.layanan import pembelian as svc
        self.assertEqual(svc.pisah_pajak(111000, "termasuk", 11), (100000, 11000))
        self.assertEqual(svc.pisah_pajak(100000, "terpisah", 11), (100000, 11000))
        self.assertEqual(svc.pisah_pajak(100000, "tanpa", 11), (100000, 0))
        dpp, ppn = svc.pisah_pajak(100000, "termasuk", 11)
        self.assertEqual(dpp + ppn, 100000)

    def test_nomor_berurutan(self):
        a, b = self._po(), self._po()
        self.assertEqual((a.nomor, b.nomor), ("PO-2610-0001", "PO-2610-0002"))

    def test_sebelum_acc_tidak_ada_yang_berubah(self):
        from master.models import MutasiStok
        po = self._datang(self._po())
        self.assertEqual(po.status, "menunggu")
        barang = Item.objects.get(item_name="Palu", variant="Kecil")
        self.assertEqual((barang.in_stock, barang.cost_amount), (10, 800))
        self.assertEqual(MutasiStok.objects.count(), 0)
        self.assertEqual(po.total, 0)

    def test_acc_mengubah_stok_modal_dan_hutang(self):
        from master.layanan import pembelian as svc
        from master.models import MutasiStok
        po = svc.acc(self.admin, self._datang(self._po()))
        barang = Item.objects.get(item_name="Palu", variant="Kecil")
        # Belum PKP: PPN ikut modal, jadi modal terakhir = harga faktur 1.110.
        self.assertEqual((barang.in_stock, barang.cost_amount), (20, 1110))
        # Modal rata: (10 x 800 + 10 x 1110) / 20 = 955
        self.assertEqual(self.info("Palu", "Kecil").modal_rata, 955)
        self.assertEqual((po.status, po.total_dpp, po.total_ppn, po.total, po.sisa), ("diterima", 10000, 1100, 11100, 11100))
        m = MutasiStok.objects.get()
        self.assertEqual((m.jenis, m.jumlah, m.stok_sebelum, m.stok_sesudah, m.catatan), ("beli", 10, 10, 20, po.nomor))
        self.assertTrue(Log.objects.filter(kolom="cost_amount", sumber="pembelian", rahasia=True).exists())

    def test_acc_dua_kali_ditolak(self):
        from master.layanan import pembelian as svc
        po = svc.acc(self.admin, self._datang(self._po()))
        with self.assertRaises(Tolak):
            svc.acc(self.admin, po)
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 20)

    def test_toko_pkp_ppn_tidak_masuk_modal(self):
        from datetime import date
        from master.layanan import pembelian as svc
        from master.models import Toko
        Toko.objects.filter(stok_di_kasir=True).update(pkp=True, pkp_mulai=date(2026, 1, 1))
        po = svc.acc(self.admin, self._datang(self._po()))
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").cost_amount, 1000)
        self.assertEqual((po.toko_pkp, po.total), (True, 11100))

    def test_ppn_terpisah_dan_tanpa(self):
        from master.layanan import pembelian as svc
        po = svc.acc(self.admin, self._datang(self._po(), mode="terpisah"))
        self.assertEqual((po.total_dpp, po.total_ppn, po.total), (11100, 1221, 12321))
        po2 = svc.acc(self.admin, self._datang(self._po(), mode="tanpa"))
        self.assertEqual((po2.total_ppn, po2.total, po2.tarif_ppn), (0, 11100, 0))

    def test_datang_kurang_wajib_catatan(self):
        from master.layanan import pembelian as svc
        po = self._po()
        with self.assertRaises(Tolak):
            self._datang(po, terima={"Palu": 6})
        po.refresh_from_db()
        self.assertEqual(po.status, "dibuat")
        po = self._datang(po, terima={"Palu": 6}, catatan="kurang 4, menyusul")
        with self.assertRaises(Tolak):   # kiriman sebagian: sisanya wajib diputuskan
            svc.acc(self.admin, po)
        po = svc.acc(self.admin, po, sisa="batal")
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 16)
        self.assertEqual(po.total, 6660)
        self.assertFalse(po.lanjutan.exists())

    def test_kiriman_sebagian_ditunggu_jadi_po_lanjutan(self):
        from master.layanan import pembelian as svc
        po = self._po((("Palu", "Kecil", 10, 1110), ("Palu", "Besar", 4, 2000)))
        po = self._datang(po, terima={"Palu": 6}, catatan="sisanya minggu depan")  # Kecil kurang 4, Besar lebih 2
        po = svc.acc(self.admin, po, sisa="tunggu")
        baru = po.lanjutan.get()
        self.assertEqual((baru.status, baru.supplier_id, baru.catatan), ("dibuat", self.supplier.id, f"Sisa dari {po.nomor}"))
        self.assertEqual([(b.variant, b.jumlah_pesan, b.harga) for b in baru.baris.all()], [("Kecil", 4, 1110)])
        self.assertEqual(po.lanjutan_baru, baru)
        r = svc.ringkas_pesanan(svc.akar_pesanan(baru))                                # 13 Des: kelompok per pesanan
        self.assertEqual((r["faktur"], r["barang"], r["lengkap"], r["tunggu"]), (2, 2, 1, 1))

    def test_stok_minus_dianggap_nol_untuk_modal_rata(self):
        from master.layanan import pembelian as svc
        Item.objects.filter(item_name="Palu", variant="Kecil").update(in_stock=-5)
        svc.acc(self.admin, self._datang(self._po()))
        self.assertEqual(self.info("Palu", "Kecil").modal_rata, 1110)
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 5)

    def test_tanpa_tarif_ppn_ditolak(self):
        from master.models import TarifPPN
        TarifPPN.objects.all().delete()
        po = self._po()
        with self.assertRaises(Tolak):
            self._datang(po, mode="termasuk")
        self._datang(po, mode="tanpa")

    def test_bayar_cicil_dan_lunas(self):
        from master.layanan import pembelian as svc
        po = svc.acc(self.admin, self._datang(self._po()))
        with self.assertRaises(Tolak):
            svc.bayar(self.admin, po, tanggal="2026-10-03", jumlah="99.999.999", cara="transfer")
        po = svc.bayar(self.admin, po, tanggal="2026-10-03", jumlah="5.000", cara="tunai")
        self.assertEqual((po.terbayar, po.sisa, po.lunas), (5000, 6100, False))
        po = svc.bayar(self.admin, po, tanggal="2026-10-10", jumlah="6100", cara="transfer")
        self.assertEqual((po.sisa, po.lunas), (0, True))
        with self.assertRaises(Tolak):
            svc.bayar(self.admin, po, tanggal="2026-10-11", jumlah="1", cara="transfer")

    def test_bayar_sebelum_acc_ditolak_dan_batal(self):
        from master.layanan import pembelian as svc
        po = self._datang(self._po())
        with self.assertRaises(Tolak):
            svc.bayar(self.admin, po, tanggal="2026-10-03", jumlah="1", cara="transfer")
        svc.batal(self.admin, po, "salah supplier")
        po.refresh_from_db()
        self.assertEqual(po.status, "batal")
        with self.assertRaises(Tolak):
            svc.acc(self.admin, po)
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 10)

    def test_barang_kembar_dan_edit_setelah_datang_ditolak(self):
        from master.layanan import pembelian as svc
        po = self._po()
        with self.assertRaises(Tolak):
            svc.tambah_baris(po, varian_id=self.info("Palu", "Kecil").id, jumlah=1, harga=1)
        self._datang(po)
        with self.assertRaises(Tolak):
            svc.tambah_baris(po, varian_id=self.info("Kikir").id, jumlah=1, harga=1)
        svc.kembalikan(self.admin, po)
        po.refresh_from_db()
        svc.tambah_baris(po, varian_id=self.info("Kikir").id, jumlah=1, harga=500)

    def test_faktur_berkoma_dibulatkan_di_akhir(self):
        # 3 Des 2026: harga x diskon berkoma tidak dibulatkan per baris; total faktur dibulatkan sekali.
        from master.layanan import pembelian as svc
        po = self._po((("Palu", "Kecil", 10, 634000), ("Kikir", "N/A", 15, 507000)))
        data = {"mode_ppn": "terpisah", "tanggal_terima": "2026-10-02"}
        for b in po.baris.all():
            data.update({f"terima_{b.id}": b.jumlah_pesan, f"harga_{b.id}": "634.000" if b.item_name == "Palu" else "507.000",
                         f"diskon_{b.id}": "47,72"})
        svc.catat_datang(self.admin, po, data)
        po.refresh_from_db()
        palu = po.baris.get(item_name="Palu")
        self.assertEqual((palu.harga, str(palu.harga_tepat), palu.diskon), (331455, "331455.20000000", "47,72"))
        h = svc.hitung(po, tarif=11, toko_pkp=False)
        self.assertEqual((h["total_dpp"], h["total_ppn"], h["total"]), (7290446, 801949, 8092395))   # per baris: 7290450
        self.assertEqual(sum(x["jumlah"] for x in h["baris"]), h["total"])
        # Total akhir di faktur beda Rp1 (pembulatan supplier): hutang ikut faktur, selisih ke modal.
        data2 = {"mode_ppn": "terpisah", "total_faktur": "8.092.396"}
        for b in po.baris.all():
            data2.update({f"harga_{b.id}": str(b.harga_faktur).replace(".", ","), f"diskon_{b.id}": b.diskon})
        svc.lengkapi_faktur(self.admin, po, data2)
        po.refresh_from_db()
        h = svc.hitung(po, tarif=11, toko_pkp=False)
        self.assertEqual((h["total"], h["pembulatan"]), (8092396, 1))
        # diskon bertingkat 53+5 dan harga berkoma
        self.assertEqual(svc.baca_diskon("53+5"), [53, 5])
        self.assertEqual(svc.baca_desimal("331.455,2"), Decimal("331455.2"))
        with self.assertRaises(Tolak):
            svc.baca_diskon("120")

    def test_kiriman_bertahap_dan_ongkir_gabungan(self):
        # 3 Des 2026: satu pesanan datang bertahap (PO lanjutan) + satu ongkir untuk beberapa PO.
        from master.layanan import pembelian as svc
        po = self._po((("Palu", "Kecil", 600, 1000),))
        b = po.baris.get()
        svc.catat_datang(self.admin, po, {"mode_ppn": "tanpa", "tanggal_terima": "2026-10-02", "catatan_terima": "truk 1",
                                          f"terima_{b.id}": 250, f"harga_{b.id}": "1.000", f"diskon_{b.id}": "5",
                                          "ongkir": "450.000", "bongkar": "100.000"})
        po.refresh_from_db()
        hasil = svc.acc(self.admin, po, sisa="tunggu")
        lanjut = hasil.lanjutan_baru
        lb = lanjut.baris.get()
        self.assertEqual((lb.jumlah_pesan, lb.diskon, lb.harga), (350, "5", 950))
        r = svc.riwayat_kedatangan(lanjut)
        self.assertEqual((r["barang"][0]["pesan"], r["barang"][0]["datang"], r["ongkir"], len(r["tunggu"])), (600, 250, 450000, 1))
        # kedatangan ke-2 ongkirnya dibagi dengan PO lain dari supplier yang sama
        lain = self._po((("Kikir", "N/A", 10, 15000),))                                  # nilai 150.000
        data = {"mode_ppn": "tanpa", "tanggal_terima": "2026-10-05", "catatan_terima": "truk 2",
                f"terima_{lb.id}": 150, f"harga_{lb.id}": "1.000", f"diskon_{lb.id}": "5", "ongkir": "300.000"}
        q = QueryDict(mutable=True); q.update(data); q.setlist("ongkir_bersama", [str(lain.id)])
        svc.catat_datang(self.admin, lanjut, q)
        lanjut.refresh_from_db(); lain.refresh_from_db()
        self.assertEqual(lanjut.ongkir + lain.ongkir, 300000)
        self.assertEqual((lanjut.ongkir, lain.ongkir), (146154, 153846))                # 142.500 : 150.000
        self.assertIn("ongkir gabungan", lain.ongkir_ket)
        r = svc.riwayat_kedatangan(po)
        self.assertEqual((r["barang"][0]["datang"], r["ongkir"], len(r["kedatangan"])), (400, 450000 + 146154, 2))
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("master:pembelian_detail", args=[po.id])), "Kiriman bertahap")

    def test_pesanan_harga_beli_berkoma(self):
        import json
        from master.layanan import pembelian as svc
        from master.views.pembelian import _baris_editor
        palu = self.info("Palu", "Kecil")
        data = {"supplier": self.supplier.id, "tanggal_pesan": "2026-10-01",
                "baris_json": json.dumps([{"varian_id": palu.id, "qty": "10", "harga": "331.455,2"}])}
        po = svc.simpan_pesanan(self.admin, None, data)
        b = po.baris.get()
        self.assertEqual((b.harga, str(b.harga_tepat)), (331455, "331455.20000000"))
        self.assertEqual(_baris_editor(po)[0]["harga"], "331.455,2")
        self.assertEqual(svc.hitung(po, tarif=0, toko_pkp=False)["total"], 3314552)
        svc.simpan_pesanan(self.admin, po, {**data, "baris_json": json.dumps([{"varian_id": palu.id, "qty": "10", "harga": "300.000"}])})
        b.refresh_from_db()
        self.assertEqual((b.harga, b.harga_tepat), (300000, None))

    def test_harga_jual_dari_po_langsung_berlaku(self):
        # 3 Des 2026: harga jual bisa diisi di tabel PO dan langsung berlaku di kasir (perlu hak ubah_harga).
        from master.layanan import pembelian as svc
        from master.models import MutasiStok
        semua = {"ubah_harga"}
        po = self._po()
        svc.tambah_baris(po, varian_id=self.info("Kikir").id, jumlah=2, harga=500, jual="900",
                         pengguna=self.admin, hak=semua)
        self.assertEqual(Item.objects.get(item_name="Kikir").max_price, 900)
        jual = svc.harga_jual_baris(po)
        self.assertEqual(sorted(x["jual"] for x in jual.values()), [900, Item.objects.get(item_name="Palu", variant="Kecil").max_price])
        data = {}
        for b in po.baris.all():
            data.update({f"qty_{b.id}": b.jumlah_pesan, f"harga_{b.id}": b.harga,
                         f"jual_{b.id}": jual[b.id]["jual"], f"floor_{b.id}": jual[b.id]["floor"]})
        kikir = po.baris.get(item_name="Kikir")
        self.assertEqual(svc.simpan_baris(po, data, pengguna=self.admin, hak=semua), 0)     # tidak ada yang berubah
        data[f"jual_{kikir.id}"] = "1.200"
        with self.assertRaises(Tolak):                                                     # tanpa hak ubah_harga
            svc.simpan_baris(po, data, pengguna=self.admin, hak=set())
        self.assertEqual(svc.simpan_baris(po, data, pengguna=self.admin, hak=semua), 1)
        self.assertEqual(Item.objects.get(item_name="Kikir").max_price, 1200)
        data[f"jual_{kikir.id}"] = ""                                                       # kosong = tetap
        self.assertEqual(svc.simpan_baris(po, data, pengguna=self.admin, hak=semua), 0)
        data[f"floor_{kikir.id}"] = "1.300"                                                 # floor > harga jual
        with self.assertRaises(Tolak):
            svc.simpan_baris(po, data, pengguna=self.admin, hak=semua)
        data[f"floor_{kikir.id}"] = "1.000"
        self.assertEqual(svc.simpan_baris(po, data, pengguna=self.admin, hak=semua), 1)
        self.assertEqual(Item.objects.get(item_name="Kikir").min_price, 1000)
        self.client.force_login(self.admin)
        h = self.client.get(reverse("master:pembelian_detail", args=[po.id]))
        self.assertContains(h, '"jual": "1.200", "floor": "1.000"')
        r = self.client.post(reverse("master:pembelian_detail", args=[po.id]),
                             {"aksi": "simpan_baris", **data, f"jual_{kikir.id}": "1.500"}, follow=True)
        self.assertContains(r, "Harga jual/floor 1 barang diperbarui")
        self.assertEqual(Item.objects.get(item_name="Kikir").max_price, 1500)

    def test_supplier_baru_lewat_panel_tanpa_pindah_halaman(self):
        from master.models import Supplier
        self.client.force_login(self.admin)
        r = self.client.post(reverse("master:supplier"), {"aksi": "tambah", "nama": "PT Panel Jaya", "pkp": "1"}, HTTP_X_PANEL="1")
        d = r.json()
        self.assertEqual((d["ok"], d["id"], d["nama"]), (True, Supplier.objects.get(nama="PT Panel Jaya").id, "PT Panel Jaya · PKP"))
        r = self.client.post(reverse("master:supplier"), {"aksi": "tambah", "nama": "PT Panel Jaya"}, HTTP_X_PANEL="1")
        self.assertEqual(r.json()["ok"], False)

    def test_halaman_pesanan_satu_kali_simpan(self):
        # 3 Des 2026: pesanan baru + barang + harga jual/floor + PIC disimpan sekali; tanpa draf kosong.
        import json
        from master.models import Pembelian
        self.client.force_login(self.admin)
        h = self.client.get(reverse("master:pembelian_baru"))
        self.assertContains(h, 'id="po-editor"'); self.assertNotContains(h, 'name="hapus_')
        palu, kikir = self.info("Palu", "Kecil"), self.info("Kikir")
        baris = [{"varian_id": palu.id, "qty": "10", "harga": "1.110", "jual": "", "floor": ""},
                 {"varian_id": kikir.id, "qty": "2", "harga": "500", "jual": "900", "floor": "700"}]
        data = {"supplier": self.supplier.id, "tanggal_pesan": "2026-10-01", "penerima": "otomatis", "catatan": "cepat"}
        r = self.client.post(reverse("master:pembelian_baru"), {**data, "baris_json": "[]"})
        self.assertContains(r, "minimal satu barang")                                   # gagal: isian tidak hilang
        self.assertEqual(Pembelian.objects.count(), 0)
        r = self.client.post(reverse("master:pembelian_baru"), {**data, "baris_json": json.dumps(baris), "lanjut": "datang"})
        po = Pembelian.objects.get()
        self.assertRedirects(r, reverse("master:pembelian_detail", args=[po.id]) + "?datang=1#datang", fetch_redirect_response=False)
        self.assertEqual((po.baris.count(), po.catatan), (2, "cepat"))
        k = Item.objects.get(item_name="Kikir")
        self.assertEqual((k.max_price, k.min_price), (900, 700))
        h = self.client.get(reverse("master:pembelian_detail", args=[po.id]) + "?datang=1")
        self.assertContains(h, 'id="datang" style="margin-top:22px" open')
        # ubah: hapus Palu, ganti jumlah Kikir; supplier diganti
        from master.models import Supplier
        lain = Supplier.objects.create(nama="CV Lain")
        baris = [{"varian_id": kikir.id, "qty": "5", "harga": "500", "jual": "900", "floor": "700"}]
        self.client.post(reverse("master:pembelian_detail", args=[po.id]),
                         {"aksi": "simpan_pesanan", **data, "supplier": lain.id, "baris_json": json.dumps(baris)})
        po.refresh_from_db()
        self.assertEqual((po.supplier_id, [b.jumlah_pesan for b in po.baris.all()]), (lain.id, [5]))
        # dobel barang ditolak, isian tetap tampil
        r = self.client.post(reverse("master:pembelian_detail", args=[po.id]),
                             {"aksi": "simpan_pesanan", **data, "baris_json": json.dumps(baris * 2)})
        self.assertContains(r, "ada dua kali")
        self.assertEqual(po.baris.count(), 1)

    def test_patokan_harga_beli_terakhir_di_editor(self):
        """13 Des 2026: isian harga beli menampilkan harga beli terakhir (+ tanggal, supplier) sebagai patokan."""
        from master.layanan import pembelian as svc
        self.client.force_login(self.admin)
        cari = lambda: {h["varian"]: h for h in self.client.get(reverse("master:pembelian_cari") + "?q=palu").json()["hasil"]}
        self.assertEqual(cari()["Kecil"]["lama"], "terakhir 800 · modal di kasir")     # belum pernah beli
        po = self._datang(self._po(), tanggal_faktur="2026-10-02")
        svc.acc(self.admin, po)
        self.assertEqual(cari()["Kecil"]["lama"], "terakhir 1.110 · 2 Okt 26 · PT Sumber")
        baru = self._po(baris=(("Palu", "Kecil", 5, 1300),))
        r = self.client.get(reverse("master:pembelian_detail", args=[baru.id]))
        self.assertContains(r, "terakhir 1.110 \\u00b7 2 Okt 26 \\u00b7 PT Sumber")      # di json_script

    def test_alur_lewat_layar_dan_hak(self):
        from master.models import Pembelian
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get(reverse("master:pembelian")).status_code, 403)
        self.assertEqual(self.client.get(reverse("master:pengaturan")).status_code, 403)
        self.client.force_login(self.admin)
        self.client.post(reverse("master:pembelian_baru"), {"supplier": self.supplier.id, "tanggal_pesan": "2026-10-01"})
        po = Pembelian.objects.get()
        alamat = reverse("master:pembelian_detail", args=[po.id])
        hasil = self.client.get(reverse("master:pembelian_cari") + "?q=palu").json()["hasil"]
        self.assertEqual([h["varian"] for h in hasil], ["Besar", "Kecil"])
        self.assertEqual(hasil[1]["harga"], 800)
        self.client.post(alamat, {"aksi": "tambah_baris", "varian_id": hasil[1]["id"], "jumlah": "10", "harga": "1.110"})
        b = po.baris.get()
        self.assertEqual(self.client.get(alamat).status_code, 200)
        self.client.post(alamat, {"aksi": "datang", "mode_ppn": "termasuk", "tanggal_terima": "2026-10-02",
                                  f"terima_{b.id}": "10", f"harga_{b.id}": "1.110", "jatuh_tempo": "2026-10-20"})
        self.assertIn("Menunggu ACC", self.client.get(alamat).content.decode())
        self.client.post(alamat, {"aksi": "acc"})
        self.client.post(alamat, {"aksi": "bayar", "tanggal": "2026-10-03", "jumlah": "11.100", "cara": "transfer"})
        po.refresh_from_db()
        self.assertTrue(po.lunas)
        for a in [alamat, reverse("master:pembelian"), reverse("master:pembelian") + "?status=hutang",
                  reverse("master:pengaturan"), reverse("master:dashboard"), reverse("master:stok_riwayat")]:
            self.assertEqual(self.client.get(a).status_code, 200, a)

    def test_pengaturan_tarif_dan_pkp_per_toko(self):
        from master.models import TarifPPN, Toko
        self.client.force_login(self.admin)
        self.client.post(reverse("master:pengaturan"), {"aksi": "tarif", "mulai": "2027-01-01", "persen": "12"})
        self.assertEqual(TarifPPN.objects.count(), 2)
        t = Toko.objects.get(stok_di_kasir=True)
        isi = {"aksi": "simpan", "id": t.id, "kode": t.kode, "nama": t.nama, "pkp": "1"}
        self.client.post(reverse("master:toko"), isi)
        t.refresh_from_db(); self.assertFalse(t.pkp)          # tanpa tanggal mulai ditolak
        self.client.post(reverse("master:toko"), {**isi, "pkp_mulai": "2027-01-01"})
        t.refresh_from_db(); self.assertTrue(t.pkp)


class ReturOngkirTest(Dasar):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from master.models import Supplier, TarifPPN
        cls.supplier = Supplier.objects.create(nama="PT Sumber", pkp=True)
        TarifPPN.objects.create(mulai=date(2025, 1, 1), persen="11")

    _po = PembelianTest._po
    _datang = PembelianTest._datang

    def _acc(self, baris=(("Palu", "Kecil", 10, 1000),), mode="tanpa", **lain):
        from master.layanan import pembelian as svc
        return svc.acc(self.admin, self._datang(self._po(baris), mode=mode, **lain))

    def test_ongkir_dibagi_menurut_nilai_dan_masuk_modal(self):
        # Kecil 10 x 1.000 = 10.000, Besar 10 x 3.000 = 30.000. Ongkir 4.000 dibagi 1.000 : 3.000.
        po = self._acc((("Palu", "Kecil", 10, 1000), ("Palu", "Besar", 10, 3000)), ongkir="4.000")
        kecil, besar = po.baris.order_by("id")
        self.assertEqual((kecil.ongkir, besar.ongkir), (1000, 3000))
        self.assertEqual((kecil.modal_satuan, besar.modal_satuan), (1100, 3300))
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").cost_amount, 1100)
        # Ditagih supplier: ikut hutang.
        self.assertEqual((po.total, po.sisa), (44000, 44000))

    def test_ongkir_ekspedisi_masuk_modal_tapi_bukan_hutang(self):
        po = self._acc(ongkir="500", ongkir_tagihan="terpisah")
        self.assertEqual(po.baris.get().modal_satuan, 1050)
        self.assertEqual(po.total, 10000)

    def test_ongkir_pembulatan_tidak_hilang(self):
        po = self._acc((("Palu", "Kecil", 3, 1000), ("Palu", "Besar", 3, 1000), ("Kikir", "N/A", 3, 1000)), ongkir="1.000")
        self.assertEqual(sum(b.ongkir for b in po.baris.all()), 1000)

    def test_tanpa_ongkir_sama_seperti_dulu(self):
        po = self._acc()
        self.assertEqual((po.ongkir, po.baris.get().modal_satuan, po.total), (0, 1000, 10000))

    def _datang_biaya(self, baris, per_baris=None, **lain):
        """Barang datang dengan isian ongkir per baris: per_baris {nama varian: {"berat": .., "ongkir": ..}}."""
        po = self._po(baris)
        isi = {}
        for b in po.baris.all():
            for k, v in (per_baris or {}).get(b.variant, {}).items():
                isi[f"{k}_{b.id}"] = v
        return self._datang(po, mode="tanpa", **isi, **lain)

    def test_ongkir_bongkar_dibagi_menurut_berat_dan_berat_diingat(self):
        """24 Nov 2026: besi 8 (1 kg) x10 dan besi 10 (2 kg) x10 -> ongkir & bongkar dibagi 1/3 : 2/3."""
        from master.layanan import pembelian as svc
        baris = (("Palu", "Kecil", 10, 1000), ("Palu", "Besar", 10, 3000))
        po = self._datang_biaya(baris, {"Kecil": {"berat": "1"}, "Besar": {"berat": "2"}}, ongkir="90.000",
                                bongkar="30.000", cara_bagi="berat", nomor_surat_jalan="SJ-7")
        self.assertEqual((po.cara_bagi, po.bongkar, po.nomor_surat_jalan), ("berat", 30000, "SJ-7"))
        po = svc.acc(self.admin, po)
        kecil, besar = po.baris.get(variant="Kecil"), po.baris.get(variant="Besar")
        self.assertEqual((kecil.ongkir, kecil.bongkar, besar.ongkir, besar.bongkar), (30000, 10000, 60000, 20000))
        self.assertEqual((kecil.modal_satuan, besar.modal_satuan), (5000, 11000))
        self.assertEqual(svc.hitung(po)["total"], 40000 + 90000)          # bongkar tidak ikut hutang
        self.assertEqual((self.info("Palu", "Kecil").berat, self.info("Palu", "Besar").berat), (1, 2))
        r = svc.rincian_modal({("Palu", "Kecil"), ("Palu", "Besar")})
        self.assertEqual((r[("Palu", "Kecil")]["barang"], r[("Palu", "Kecil")]["kirim"]), (1000, 4000))
        self.client.force_login(self.admin)
        h = self.client.get(reverse("master:pembelian_detail", args=[po.id]))
        self.assertContains(h, "Ongkos bongkar"); self.assertContains(h, "SJ-7"); self.assertContains(h, "1.000 + kirim 4.000")
        self.assertContains(self.client.get(reverse("master:harga") + "?q=Palu"), "1.000 + kirim 4.000")
        # Pembelian berikutnya: berat terisi otomatis dari yang diingat.
        po2 = self._po(baris)
        self.assertContains(self.client.get(reverse("master:pembelian_detail", args=[po2.id])), 'placeholder="kg" value="2"')

    def test_po_bisa_buat_barang_baru(self):
        """24 Nov 2026: barang yang belum ada dibuat dari halaman PO (panel sama dengan nota tulis tangan)."""
        import json
        from master.models import ItemInfo
        po = self._po((("Palu", "Kecil", 1, 1000),))
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:pembelian_detail", args=[po.id]))
        self.assertContains(r, "Buat barang baru"); self.assertContains(r, 'id="bb-laci"')
        d = self.client.post(reverse("master:barang_baru"), json.dumps({
            "dari": "pembelian", "item_name": "Keramik Kansas", "category": "Keramik",
            "varian": [{"variant": "40x40", "min_price": "", "max_price": "75000", "in_stock": "0"}]}),
            content_type="application/json").json()
        self.assertTrue(d["ok"]); self.assertTrue(ItemInfo.objects.filter(item_name="Keramik Kansas").exists())
        hasil = self.client.get(reverse("master:pembelian_cari") + "?q=Keramik Kansas").json()["hasil"]
        self.assertEqual([(h["nama"], h["varian"]) for h in hasil], [("Keramik Kansas", "40x40")])

    def test_ongkir_berat_kosong_ditolak_saat_acc(self):
        from master.layanan import pembelian as svc
        po = self._datang_biaya((("Palu", "Kecil", 10, 1000), ("Palu", "Besar", 10, 3000)), {"Kecil": {"berat": "1"}},
                                ongkir="9.000", cara_bagi="berat")
        with self.assertRaises(svc.Tolak):
            svc.acc(self.admin, po)

    def test_ongkir_rata_dan_manual(self):
        from master.layanan import pembelian as svc
        baris = (("Palu", "Kecil", 10, 1000), ("Palu", "Besar", 30, 3000))
        po = svc.acc(self.admin, self._datang_biaya(baris, ongkir="4.000", cara_bagi="rata"))
        self.assertEqual([b.ongkir for b in po.baris.order_by("variant")], [3000, 1000])   # Besar 30, Kecil 10
        po = self._datang_biaya(baris, {"Kecil": {"ongkir": "5.000"}, "Besar": {"ongkir": "15.000"}},
                                ongkir="999", bongkar="4.000", cara_bagi="manual")
        self.assertEqual(po.ongkir, 20000)                                                # total = isian per baris
        po = svc.acc(self.admin, po)
        self.assertEqual([(b.ongkir, b.bongkar) for b in po.baris.order_by("variant")], [(15000, 3000), (5000, 1000)])

    def test_retur_mengurangi_stok_hutang_dan_mengembalikan_modal_rata(self):
        from master.layanan import pembelian as svc
        from master.models import MutasiStok
        po = self._acc()
        info = self.info("Palu", "Kecil")
        self.assertEqual(info.modal_rata, 900)          # (10 x 800 + 10 x 1.000) / 20
        b = po.baris.get()
        svc.retur(self.admin, po, {f"retur_{b.id}": "4", "tanggal": "2026-10-03", "alasan": "pecah"})
        po.refresh_from_db(); info.refresh_from_db()
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 16)
        self.assertEqual((po.diretur, po.sisa), (4000, 6000))
        self.assertEqual(info.modal_rata, 875)          # (20 x 900 - 4 x 1.000) / 16
        m = MutasiStok.objects.filter(jenis="retur_beli").get()
        self.assertEqual((m.jumlah, m.stok_sebelum, m.stok_sesudah), (-4, 20, 16))
        # Retur semua sisanya: modal rata kembali ke sebelum pembelian.
        svc.retur(self.admin, po, {f"retur_{b.id}": "6", "tanggal": "2026-10-03", "alasan": "sisanya"})
        po.refresh_from_db(); info.refresh_from_db()
        self.assertEqual((po.diretur, po.sisa, info.modal_rata), (10000, 0, 800))

    def test_retur_tidak_boleh_melebihi_yang_diterima(self):
        from master.layanan import pembelian as svc
        from master.models import Retur
        po = self._acc()
        b = po.baris.get()
        svc.retur(self.admin, po, {f"retur_{b.id}": "7", "tanggal": "2026-10-03", "alasan": "x"})
        with self.assertRaises(Tolak):
            svc.retur(self.admin, po, {f"retur_{b.id}": "4", "tanggal": "2026-10-03", "alasan": "x"})
        self.assertEqual(Retur.objects.count(), 1)
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 13)

    def test_retur_wajib_alasan_dan_jumlah(self):
        from master.layanan import pembelian as svc
        from master.models import Retur
        po = self._acc()
        b = po.baris.get()
        with self.assertRaises(Tolak):
            svc.retur(self.admin, po, {f"retur_{b.id}": "1", "tanggal": "2026-10-03", "alasan": " "})
        with self.assertRaises(Tolak):
            svc.retur(self.admin, po, {"tanggal": "2026-10-03", "alasan": "x"})
        self.assertEqual(Retur.objects.count(), 0)

    def test_retur_sebelum_acc_ditolak(self):
        from master.layanan import pembelian as svc
        po = self._datang(self._po(), mode="tanpa")
        with self.assertRaises(Tolak):
            svc.retur(self.admin, po, {f"retur_{po.baris.get().id}": "1", "tanggal": "2026-10-03", "alasan": "x"})

    def test_retur_dengan_ppn_nilainya_pas(self):
        from master.layanan import pembelian as svc
        po = self._acc((("Palu", "Kecil", 3, 1110),), mode="termasuk")
        b = po.baris.get()
        for _ in range(3):
            svc.retur(self.admin, po, {f"retur_{b.id}": "1", "tanggal": "2026-10-03", "alasan": "x"})
        po.refresh_from_db()
        self.assertEqual((po.diretur, po.sisa), (po.total, 0))

    def test_retur_setelah_lunas_lalu_uang_kembali(self):
        from master.layanan import pembelian as svc
        po = self._acc()
        svc.bayar(self.admin, po, tanggal="2026-10-03", jumlah="10.000", cara="transfer")
        b = po.baris.get()
        svc.retur(self.admin, po, {f"retur_{b.id}": "2", "tanggal": "2026-10-04", "alasan": "cacat"})
        po.refresh_from_db()
        self.assertEqual((po.sisa, po.lebih_bayar), (-2000, 2000))
        with self.assertRaises(Tolak):
            svc.uang_kembali(self.admin, po, tanggal="2026-10-05", jumlah="2.001", cara="tunai")
        po = svc.uang_kembali(self.admin, po, tanggal="2026-10-05", jumlah="2.000", cara="tunai")
        self.assertEqual((po.terbayar, po.sisa, po.lebih_bayar), (8000, 0, 0))

    def test_retur_saat_stok_sudah_habis_tidak_mengacak_modal(self):
        from master.layanan import pembelian as svc
        po = self._acc()
        Item.objects.filter(item_name="Palu", variant="Kecil").update(in_stock=2)
        b = po.baris.get()
        svc.retur(self.admin, po, {f"retur_{b.id}": "5", "tanggal": "2026-10-03", "alasan": "x"})
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, -3)
        self.assertEqual(self.info("Palu", "Kecil").modal_rata, 900)

    def test_halaman_retur(self):
        po = self._acc(ongkir="500")
        self.client.force_login(self.admin)
        b = po.baris.get()
        r = self.client.post(f"/master/pembelian/{po.id}/", {"aksi": "retur", f"retur_{b.id}": "1", "tanggal": "2026-10-03", "alasan": "pecah"}, follow=True)
        self.assertContains(r, "Retur dicatat")
        self.assertContains(r, "pecah")
        self.assertContains(r, "Ongkir")


@override_settings(STORAGES=PENYIMPANAN_UJI)
class FakturManualTest(Dasar):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from master.models import Supplier
        cls.supplier = Supplier.objects.create(nama="PT Sumber")

    def _data(self, **lain):
        return {"supplier": "PT Sumber", "nomor_faktur": "INV-001", "tanggal_faktur": "2026-09-01",
                "jatuh_tempo": "2026-10-01", "total": "1.250.000", "keterangan": "Semen 20 sak\nPaku 2 dus", **lain}

    def _foto(self, nama="faktur.jpg", jenis="image/jpeg", isi=b"\xff\xd8\xff gambar"):
        return SimpleUploadedFile(nama, isi, content_type=jenis)

    def test_buat_hanya_hutang_stok_dan_modal_tidak_berubah(self):
        from master.layanan import faktur
        from master.models import MutasiStok
        sebelum = list(Item.objects.order_by("item_name", "variant").values_list("in_stock", "cost_amount"))
        f = faktur.buat(self.admin, self._data(), [self._foto()])
        self.assertEqual((f.total, f.sisa, f.supplier, f.foto.count()), (1250000, 1250000, self.supplier, 1))
        self.assertEqual(list(Item.objects.order_by("item_name", "variant").values_list("in_stock", "cost_amount")), sebelum)
        self.assertEqual(MutasiStok.objects.count(), 0)
        self.assertTrue(Log.objects.filter(objek="faktur_manual").exists())

    def test_supplier_dari_panel_dan_pesanan_baru(self):
        """30 Nov 2026: Tambah supplier lewat tombol atas (panel); dari Pesanan baru kembali dengan supplier terpilih."""
        from master.models import Supplier
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:supplier"))
        self.assertContains(r, 'data-buka-laci="laci-supplier"'); self.assertContains(r, 'id="laci-supplier"')
        r = self.client.post(reverse("master:supplier"), {"aksi": "tambah", "nama": "CV Baru Jaya", "pkp": "0",
                                                         "kembali": "pembelian_baru"})
        baru = Supplier.objects.get(nama="CV Baru Jaya")
        self.assertRedirects(r, reverse("master:pembelian_baru") + f"?supplier={baru.id}", fetch_redirect_response=False)
        h = self.client.get(reverse("master:pembelian_baru") + f"?supplier={baru.id}")
        self.assertContains(h, f'value="{baru.id}" selected'); self.assertContains(h, 'data-cari-tambah="laci-supplier"')
        r = self.client.post(reverse("master:supplier"), {"aksi": "tambah", "nama": "CV Baru Jaya", "kembali": "pembelian_baru"})
        self.assertIn("tambah=laci-supplier", r["Location"])                                   # gagal: panel dibuka lagi
        self.assertContains(self.client.get(reverse("master:supplier") + f"?buka={baru.id}"), "Ubah CV Baru Jaya")

    def test_supplier_baru_dibuat_otomatis(self):
        from master.layanan import faktur
        from master.models import Supplier
        f = faktur.buat(self.admin, self._data(supplier="  toko baru jaya "))
        self.assertEqual(f.supplier.nama, "toko baru jaya")
        self.assertEqual(Supplier.objects.count(), 2)
        faktur.buat(self.admin, self._data(supplier="PT SUMBER", nomor_faktur="X-2"))
        self.assertEqual(Supplier.objects.count(), 2)

    def test_isian_wajib_dan_tolak_ganda(self):
        from master.layanan import faktur
        from master.models import FakturManual
        for salah in ({"nomor_faktur": " "}, {"keterangan": ""}, {"total": "0"}, {"tanggal_faktur": ""},
                      {"jatuh_tempo": "2026-08-01"}, {"supplier": ""}):
            with self.assertRaises(Tolak):
                faktur.buat(self.admin, self._data(**salah))
        faktur.buat(self.admin, self._data())
        with self.assertRaises(Tolak):
            faktur.buat(self.admin, self._data(nomor_faktur="inv-001"))
        self.assertEqual(FakturManual.objects.count(), 1)

    def test_tolak_kalau_faktur_sudah_ada_di_po(self):
        from master.layanan import faktur
        from master.layanan import pembelian as svc
        po = svc.buat(self.admin, supplier_id=self.supplier.id, tanggal_pesan="2026-09-01")
        po.nomor_faktur = "INV-001"
        po.save()
        with self.assertRaisesMessage(Tolak, po.nomor):
            faktur.buat(self.admin, self._data())

    def test_berkas_dibatasi(self):
        from master.layanan import faktur
        with self.assertRaises(Tolak):
            faktur.buat(self.admin, self._data(), [self._foto("a.exe", "application/octet-stream")])
        with self.assertRaises(Tolak):
            faktur.buat(self.admin, self._data(), [self._foto(f"{i}.jpg") for i in range(7)])

    def test_faktur_lama_langsung_lunas(self):
        from master.layanan import faktur
        f = faktur.buat(self.admin, self._data(sudah_lunas="1", tanggal_lunas="2026-09-05", cara_lunas="tunai"))
        b = f.pembayaran.get()
        self.assertEqual((f.sisa, b.jumlah, str(b.tanggal), b.cara), (0, 1250000, "2026-09-05", "tunai"))
        self.assertEqual(f.pembayaran.count(), 1)

    def test_cicil_lalu_lunas_dan_masuk_ringkasan_hutang(self):
        from datetime import date
        from master.layanan import faktur
        from master.layanan import pembelian as svc
        f = faktur.buat(self.admin, self._data())
        r = svc.ringkasan_hutang(date(2026, 10, 5))
        self.assertEqual((r["total"], r["jumlah"], len(r["lewat"])), (1250000, 1, 1))
        faktur.bayar(self.admin, f, tanggal="2026-10-02", jumlah="250.000", cara="transfer")
        with self.assertRaises(Tolak):
            faktur.bayar(self.admin, f, tanggal="2026-10-02", jumlah="1.000.001", cara="transfer")
        f = faktur.bayar(self.admin, f, tanggal="2026-10-03", jumlah="1.000.000", cara="tunai")
        self.assertTrue(f.lunas)
        self.assertEqual(svc.ringkasan_hutang()["jumlah"], 0)

    def test_ubah_dan_hapus(self):
        from master.layanan import faktur
        from master.models import FakturManual
        f = faktur.buat(self.admin, self._data())
        faktur.bayar(self.admin, f, tanggal="2026-10-02", jumlah="500.000", cara="transfer")
        f.refresh_from_db()
        with self.assertRaises(Tolak):
            faktur.ubah(self.admin, f, self._data(total="400.000"))
        self.assertTrue(faktur.ubah(self.admin, f, self._data(total="1.300.000", catatan="dipesan ibu")))
        f.refresh_from_db()
        self.assertEqual((f.total, f.sisa, f.catatan), (1300000, 800000, "dipesan ibu"))
        with self.assertRaises(Tolak):
            faktur.hapus(self.admin, f)
        g = faktur.buat(self.admin, self._data(nomor_faktur="SALAH"), [self._foto()])
        faktur.hapus(self.admin, g)
        self.assertEqual(FakturManual.objects.count(), 1)

    def test_lewat_layar(self):
        from master.models import FakturManual
        self.client.force_login(self.admin)
        r = self.client.post(reverse("master:faktur_baru"), {**self._data(), "foto": self._foto()}, follow=True)
        self.assertContains(r, "Faktur INV-001 tersimpan")
        f = FakturManual.objects.get()
        self.assertContains(r, "Semen 20 sak")
        foto = f.foto.get()
        isi = self.client.get(reverse("master:faktur_foto", args=[foto.id]))
        self.assertEqual((isi.status_code, isi["Content-Type"]), (200, "image/jpeg"))
        self.assertContains(self.client.get(reverse("master:faktur") + "?q=semen"), "INV-001")
        self.assertContains(self.client.get(reverse("master:hutang")), "Di luar PO")
        self.assertContains(self.client.get(reverse("master:dashboard")), "1.250.000")
        self.client.post(reverse("master:faktur_detail", args=[f.id]), {"aksi": "bayar", "tanggal": "2026-10-02",
                                                                         "jumlah": "1.250.000", "cara": "transfer"})
        self.assertContains(self.client.get(reverse("master:hutang")), "Semua lunas")

    def test_gudang_dan_finance_tidak_bisa_membuka(self):
        from master.layanan import faktur
        f = faktur.buat(self.admin, self._data(), [self._foto()])
        self.client.force_login(self.finance)
        for url in (reverse("master:faktur"), reverse("master:faktur_detail", args=[f.id]),
                    reverse("master:faktur_foto", args=[f.foto.get().id]), reverse("master:hutang")):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.gudang)
        self.assertRedirects(self.client.get(reverse("master:faktur")), reverse("gudang:beranda"))


class NotaSupplierTest(Dasar):
    """3 Des 2026: nota per supplier (PO + faktur catat langsung) di master dan HP; foto boleh ditambah walau lunas."""
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from master.models import Supplier
        cls.supplier = Supplier.objects.create(nama="PT Sumber")

    _data = FakturManualTest._data
    _foto = FakturManualTest._foto

    def _po(self, harga=1000):
        from master.layanan import pembelian as svc
        po = svc.buat(self.admin, supplier_id=self.supplier.id, tanggal_pesan="2026-10-01")
        svc.tambah_baris(po, varian_id=self.info("Palu", "Kecil").id, jumlah=3, harga=harga)
        return po

    def test_urutkan_nota_dan_supplier_di_hp(self):
        """13 Des 2026: urutan Tanggal nota / Terakhir diinput / Jatuh tempo di HP."""
        from datetime import timedelta
        from master.layanan import faktur
        from master.layanan import supplier as svc_sup
        from master.models import FakturManual, Supplier
        from master.tests.test_hp import masuk_hp
        lama = faktur.buat(self.admin, self._data(nomor_faktur="LAMA", tanggal_faktur="2026-11-01", jatuh_tempo="2026-12-30"))
        baru = faktur.buat(self.admin, self._data(nomor_faktur="BARU", tanggal_faktur="2026-09-01", jatuh_tempo="2026-12-20"))
        FakturManual.objects.filter(pk=lama.pk).update(dibuat_waktu=timezone.now() - timedelta(days=3))
        semua = svc_sup.nota(supplier=self.supplier)
        urut = lambda u: [x["nomor"] for x in svc_sup.urutkan(svc_sup.saring_status(semua, ""), u)]
        self.assertEqual(urut("tanggal"), ["LAMA", "BARU"])          # tanggal nota terbaru dulu
        self.assertEqual(urut("input"), ["BARU", "LAMA"])            # yang terakhir dicatat dulu
        self.assertEqual(urut("tempo"), ["BARU", "LAMA"])            # jatuh tempo terdekat dulu
        lain = Supplier.objects.create(nama="CV Kemarin")
        faktur.buat(self.admin, self._data(supplier="CV Kemarin", nomor_faktur="K1", jatuh_tempo="2026-12-15"))
        masuk_hp(self.client, self.admin)
        r = self.client.get(reverse("hp:supplier") + "?urut=tempo")
        self.assertEqual([s.nama for s in r.context["daftar"]][:2], ["CV Kemarin", "PT Sumber"])
        self.assertContains(r, "tempo 15 Des")
        r = self.client.get(reverse("hp:supplier_nota", args=[self.supplier.id]) + "?urut=input&status=belum_bayar")
        self.assertEqual([x["nomor"] for x in r.context["daftar"]], ["BARU", "LAMA"])
        self.assertContains(r, "diinput ")

    def test_daftar_gabungan_dan_status(self):
        from master.layanan import faktur
        from master.layanan import supplier as svc_sup
        f = faktur.buat(self.admin, self._data())
        po = self._po()
        semua = svc_sup.nota(supplier=self.supplier)
        st = {(x["jenis"], x["id"]): (x["status"], x["total"], x["sisa"]) for x in semua}
        self.assertEqual(st[("faktur", f.id)], ("belum_bayar", 1250000, 1250000))
        self.assertEqual(st[("po", po.id)], ("dipesan", 3000, 0))
        r = svc_sup.ringkas(semua)
        self.assertEqual((r["hutang"], r["n"]["dipesan"], r["semua"]), (1250000, 1, 2))
        self.assertEqual([x["id"] for x in svc_sup.nota(supplier=self.supplier, cari="INV-001")], [f.id])
        faktur.bayar(self.admin, f, tanggal="2026-10-02", jumlah="1.250.000", cara="transfer")
        self.assertEqual(svc_sup.saring_status(svc_sup.nota(supplier=self.supplier), "lunas")[0]["id"], f.id)

    def test_halaman_master_dan_hp(self):
        from master.layanan import faktur
        from master.tests.test_hp import masuk_hp
        f = faktur.buat(self.admin, self._data())
        faktur.bayar(self.admin, f, tanggal="2026-10-02", jumlah="1.250.000", cara="transfer")
        po = self._po()
        self.client.force_login(self.admin)
        h = self.client.get(reverse("master:supplier_nota", args=[self.supplier.id]))
        self.assertContains(h, "INV-001"); self.assertContains(h, po.nomor)
        h = self.client.get(reverse("master:supplier_nota_semua") + "?status=lunas")
        self.assertContains(h, "INV-001"); self.assertNotContains(h, po.nomor)
        self.assertRedirects(self.client.get(reverse("master:supplier_nota_semua") + f"?supplier={self.supplier.id}"),
                             reverse("master:supplier_nota", args=[self.supplier.id]))
        masuk_hp(self.client, self.admin)
        self.assertContains(self.client.get(reverse("hp:supplier")), "PT Sumber")
        self.assertContains(self.client.get(reverse("hp:supplier_nota", args=[self.supplier.id])), "INV-001")
        alamat = reverse("hp:nota_supplier", args=["faktur", f.id])
        self.assertContains(self.client.get(alamat), "Lunas")
        r = self.client.post(alamat, {"foto": self._foto()})                       # faktur lunas tetap bisa ditambah foto
        self.assertEqual((r.status_code, r.json()["ok"]), (200, True))
        self.assertEqual(f.foto.count(), 1)
        alamat = reverse("hp:nota_supplier", args=["po", po.id])
        self.assertContains(self.client.get(alamat), "Palu")
        self.assertEqual(self.client.post(alamat, {"foto": self._foto()}).json()["ok"], True)
        self.assertEqual(po.foto.count(), 1)
        self.assertEqual(self.client.post(alamat, {}).status_code, 400)
        masuk_hp(self.client, self.gudang)
        self.assertNotEqual(self.client.get(reverse("hp:supplier")).status_code, 200)


class TandaTerimaTest(Dasar):
    """3 Des 2026: TT dari kolektor supplier: centang faktur, cocokkan total, bayar sekaligus."""
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from master.models import Supplier
        cls.supplier = Supplier.objects.create(nama="PT Sumber")

    _data, _foto, _po = FakturManualTest._data, FakturManualTest._foto, NotaSupplierTest._po

    def _faktur(self, nomor, total):
        from master.layanan import faktur
        return faktur.buat(self.admin, self._data(nomor_faktur=nomor, total=total))

    def test_buat_cocok_bayar(self):
        from django.http import QueryDict
        from master.layanan import tt as svc_tt
        from master.models import Supplier
        a, b = self._faktur("INV-A", "1.000.000"), self._faktur("INV-B", "500.000")
        po = self._po()                                             # belum di-ACC: tidak boleh masuk TT
        q = QueryDict(mutable=True); q.setlist("nota", [f"faktur:{a.id}", f"faktur:{b.id}"])
        q.update({"nomor": "TT-77", "tanggal": "2026-12-03", "tanggal_tagih": "2026-12-10", "total_tt": "1.600.000"})
        tt = svc_tt.buat(self.admin, self.supplier, q)
        h = svc_tt.hitung(tt)
        self.assertEqual((h["sisa"], h["selisih"], len(h["daftar"])), (1500000, 100000, 2))
        q2 = QueryDict(mutable=True); q2.setlist("nota", [f"faktur:{a.id}"]); q2.update({"tanggal": "2026-12-03"})
        with self.assertRaises(Tolak):                              # sudah ada di TT aktif
            svc_tt.buat(self.admin, self.supplier, q2)
        q2.setlist("nota", [f"po:{po.id}"])
        with self.assertRaises(Tolak):
            svc_tt.buat(self.admin, self.supplier, q2)
        lain = Supplier.objects.create(nama="CV Lain")
        q2.setlist("nota", [f"faktur:{b.id}"])
        with self.assertRaises(Tolak):
            svc_tt.buat(self.admin, lain, q2)
        self.assertEqual(svc_tt.bayar(self.admin, tt, tanggal="2026-12-10", cara="transfer"), 1500000)
        a.refresh_from_db(); b.refresh_from_db(); tt.refresh_from_db()
        self.assertTrue(a.lunas and b.lunas)
        self.assertEqual((tt.status, a.pembayaran.get().catatan.startswith("TT TT-77")), ("lunas", True))
        with self.assertRaises(Tolak):
            svc_tt.batal(self.admin, tt)

    def test_layar_master_dan_hp(self):
        from master.models import TandaTerima
        from master.tests.test_hp import masuk_hp
        a, b = self._faktur("INV-A", "1.000.000"), self._faktur("INV-B", "500.000")
        self.client.force_login(self.admin)
        h = self.client.get(reverse("master:supplier_nota", args=[self.supplier.id]))
        self.assertContains(h, f'value="faktur:{a.id}"'); self.assertContains(h, 'id="form-tt"')
        r = self.client.post(reverse("master:tt_baru", args=[self.supplier.id]),
                             {"nota": [f"faktur:{a.id}", f"faktur:{b.id}"], "nomor": "TT-1", "tanggal": "2026-12-03",
                              "total_tt": "1.500.000", "foto": self._foto()})
        tt = TandaTerima.objects.get()
        self.assertRedirects(r, reverse("master:tt_detail", args=[tt.id]))
        h = self.client.get(reverse("master:tt_detail", args=[tt.id]))
        self.assertContains(h, "Cocok"); self.assertContains(h, "INV-B")
        self.client.post(reverse("master:tt_detail", args=[tt.id]), {"aksi": "keluarkan", "nota": f"faktur:{b.id}"})
        self.assertEqual(tt.faktur.count(), 1)
        self.client.post(reverse("master:tt_detail", args=[tt.id]), {"aksi": "tambahkan", "nota": f"faktur:{b.id}"})
        self.assertEqual(tt.faktur.count(), 2)
        self.assertContains(self.client.get(reverse("master:supplier_nota", args=[self.supplier.id])), "TT TT-1")
        masuk_hp(self.client, self.admin)
        self.assertContains(self.client.get(reverse("hp:supplier_nota", args=[self.supplier.id])), "TT belum dibayar")
        self.assertContains(self.client.get(reverse("hp:tt_detail", args=[tt.id])), "INV-A")
        r = self.client.post(reverse("hp:tt_detail", args=[tt.id]), {"aksi": "bayar", "cara": "transfer"})
        self.assertEqual(r.json()["ok"], True)
        tt.refresh_from_db(); self.assertEqual(tt.status, "lunas")
        c = self._faktur("INV-C", "200.000")
        self.assertContains(self.client.get(reverse("hp:tt_baru", args=[self.supplier.id])), "INV-C")
        r = self.client.post(reverse("hp:tt_baru", args=[self.supplier.id]), {"nota": [f"faktur:{c.id}"], "tanggal": "2026-12-03"})
        self.assertEqual(r.json()["ok"], True)


class SuratJalanTest(Dasar):
    """13 Des 2026: satu surat jalan untuk beberapa faktur (boleh beda supplier); ongkir & bongkar dibagi."""
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from datetime import date
        from master.models import Supplier, TarifPPN
        cls.sup_a = Supplier.objects.create(nama="PT Kinarya")
        cls.sup_b = Supplier.objects.create(nama="CV Metro")
        TarifPPN.objects.create(mulai=date(2025, 1, 1), persen="11")

    def _po(self, sup, baris):
        from master.layanan import pembelian as svc
        po = svc.buat(self.admin, supplier_id=sup.id, tanggal_pesan="2026-12-10")
        for nama, varian, qty, harga in baris:
            svc.tambah_baris(po, varian_id=self.info(nama, varian).id, jumlah=qty, harga=harga)
        return po

    def _data(self, po, **lain):
        d = {"mode_ppn": "tanpa", "tanggal_terima": "2026-12-12", "catatan_terima": "", "ongkir_tagihan": "terpisah", **lain}
        for b in po.baris.all():
            d[f"terima_{b.id}"] = b.jumlah_pesan
            d[f"harga_{b.id}"] = b.harga
        return d

    def _datang(self, po, **lain):
        from master.layanan import pembelian as svc
        svc.catat_datang(self.admin, po, self._data(po, **lain))
        po.refresh_from_db()
        return po

    def test_gabung_dua_supplier_ongkir_dibagi_lalu_acc(self):
        from master.layanan import pembelian as svc
        from master.models import Kiriman
        a = self._datang(self._po(self.sup_a, [("Palu", "Kecil", 10, 3000)]))          # nilai 30.000
        b = self._datang(self._po(self.sup_b, [("Palu", "Besar", 10, 6000)]))          # nilai 60.000
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:pembelian"))
        self.assertContains(r, 'form="form-sj"')
        r = self.client.post(reverse("master:kiriman_gabung"), {"pilih": [a.id, b.id], "nomor_surat_jalan": "SJ-77",
                                                                "ongkir": "30.000", "bongkar": "9.000", "cara_bagi": "nilai"})
        k = Kiriman.objects.get()
        self.assertRedirects(r, reverse("master:kiriman_detail", args=[k.id]))
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.ongkir_kiriman, b.ongkir_kiriman, a.bongkar_kiriman, b.bongkar_kiriman), (10000, 20000, 3000, 6000))
        self.assertEqual((a.nomor_surat_jalan, b.nomor_surat_jalan), ("SJ-77", "SJ-77"))
        self.assertContains(self.client.get(reverse("master:kiriman_detail", args=[k.id])), "CV Metro")
        svc.acc(self.admin, a)
        a.refresh_from_db()
        self.assertEqual(a.total, 30000)                                                  # ongkir surat jalan tidak masuk hutang
        self.assertEqual(a.baris.get().modal_satuan, 3000 + 1300)                         # (10.000 + 3.000) / 10
        # Ongkir diubah setelah faktur A di-ACC: bagian A beku, sisanya ke B.
        self.client.post(reverse("master:kiriman_detail", args=[k.id]), {"aksi": "ubah", "nomor_surat_jalan": "SJ-77",
                                                                       "ongkir": "40.000", "bongkar": "9.000", "cara_bagi": "nilai"})
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.ongkir_kiriman, b.ongkir_kiriman), (10000, 30000))
        svc.acc(self.admin, b)
        b.refresh_from_db()
        self.assertEqual(b.baris.get().modal_satuan, 6000 + 3600)
        r = self.client.post(reverse("master:kiriman_detail", args=[k.id]), {"aksi": "ubah", "ongkir": "50.000", "bongkar": "9.000",
                                                                           "cara_bagi": "nilai"}, follow=True)
        self.assertContains(r, "sudah di-ACC")

    def test_pecah_faktur_saat_barang_datang(self):
        from master.models import Kiriman, Pembelian
        po = self._po(self.sup_a, [("Palu", "Kecil", 10, 3000), ("Palu", "Besar", 5, 6000)])
        besar = po.baris.get(variant="Besar")
        d = self._data(po, nomor_faktur="F-1", nomor_surat_jalan="SJ-9", ongkir="12.000", bongkar="6.000",
                       cara_bagi="nilai", jatuh_tempo="2027-01-10")
        d.update({f"faktur_{besar.id}": "1", "nomor_faktur_1": "F-2", "jatuh_tempo_1": "2027-01-20", "mode_ppn_1": "tanpa"})
        self.client.force_login(self.admin)
        r = self.client.post(reverse("master:pembelian_detail", args=[po.id]), {"aksi": "datang", **d}, follow=True)
        self.assertContains(r, "2 faktur dalam satu surat jalan")
        po.refresh_from_db()
        lain = Pembelian.objects.exclude(pk=po.pk).get()
        k = Kiriman.objects.get()
        self.assertEqual((po.kiriman_id, lain.kiriman_id, k.nomor_surat_jalan, k.ongkir, k.bongkar), (k.id, k.id, "SJ-9", 12000, 6000))
        self.assertEqual((po.nomor_faktur, lain.nomor_faktur, str(lain.jatuh_tempo), lain.status), ("F-1", "F-2", "2027-01-20", "menunggu"))
        self.assertEqual((po.ongkir, po.bongkar), (0, 0))                                    # pindah ke surat jalan
        self.assertEqual(list(lain.baris.values_list("variant", flat=True)), ["Besar"])
        self.assertEqual((po.ongkir_kiriman, lain.ongkir_kiriman), (6000, 6000))              # nilai 30.000 : 30.000
        self.assertContains(self.client.get(reverse("master:pembelian_detail", args=[po.id])), "surat jalan")
        self.assertEqual(lain.pesanan_asal_id, po.id)                                      # 13 Des: induk pesanan
        r = self.client.get(reverse("master:pembelian"))
        self.assertContains(r, "Grup PO")
        self.assertContains(r, "2 faktur")
        # 14 Des: ongkir surat jalan diubah langsung dari halaman faktur
        f = self._data(lain, nomor_faktur="F-2", jatuh_tempo="2027-01-20")
        f.update({"aksi": "faktur", "sj_ongkir": "20.000", "sj_bongkar": "6.000", "sj_cara_bagi": "nilai"})
        self.client.post(reverse("master:pembelian_detail", args=[lain.id]), f, follow=True)
        k.refresh_from_db(); po.refresh_from_db(); lain.refresh_from_db()
        self.assertEqual((k.ongkir, po.ongkir_kiriman, lain.ongkir_kiriman), (20000, 10000, 10000))

    def test_gabung_sesudah_acc_hanya_pemilik_dan_lepas(self):
        from django.contrib.auth import get_user_model
        from master.layanan import kiriman
        from master.layanan import pembelian as svc
        from master.models import HakAkun
        a = self._datang(self._po(self.sup_a, [("Palu", "Kecil", 10, 3000)]))
        svc.acc(self.admin, a)
        b = self._datang(self._po(self.sup_b, [("Palu", "Besar", 10, 6000)]))
        c = self._datang(self._po(self.sup_b, [("Palu", "Besar", 5, 6000)]))
        admin_keu = get_user_model().objects.create_user("keu", password="rahasia-123")
        HakAkun.objects.create(user=admin_keu, hak=["master", "pembelian", "lihat_modal"])
        from master.akun.akses import SEMUA_HAK, hak_pengguna
        with self.assertRaises(Tolak):
            kiriman.gabung(admin_keu, [a.id, b.id], {}, hak=hak_pengguna(admin_keu))
        k = kiriman.gabung(self.admin, [a.id, b.id, c.id], {"ongkir": "15.000", "cara_bagi": "nilai"}, hak=set(SEMUA_HAK))
        a.refresh_from_db(); b.refresh_from_db(); c.refresh_from_db()
        self.assertEqual((a.ongkir_kiriman, b.ongkir_kiriman, c.ongkir_kiriman), (0, 10000, 5000))   # yang sudah ACC tidak kebagian
        kiriman.lepas(self.admin, c, hak=set(SEMUA_HAK))
        b.refresh_from_db(); c.refresh_from_db()
        self.assertEqual((b.ongkir_kiriman, c.ongkir_kiriman, c.kiriman_id), (15000, 0, None))
        with self.assertRaises(Tolak):
            kiriman.lepas(self.admin, a, hak=set(SEMUA_HAK))
        svc.batal(self.admin, b, "tidak jadi")
        b.refresh_from_db()
        self.assertEqual(b.ongkir_kiriman, 0)
        self.assertEqual(k.faktur.count(), 2)

    def test_ekspedisi(self):
        """13 Des 2026: nama ekspedisi di surat jalan; faktur dalam satu surat jalan ikut ekspedisinya."""
        from master.layanan import kiriman
        from master.akun.akses import SEMUA_HAK
        a = self._datang(self._po(self.sup_a, [("Palu", "Kecil", 10, 3000)]), ekspedisi="JNE Trucking", nomor_surat_jalan="SJ-1")
        self.assertEqual(a.ekspedisi, "JNE Trucking")
        b = self._datang(self._po(self.sup_b, [("Palu", "Besar", 10, 6000)]))
        k = kiriman.gabung(self.admin, [a.id, b.id], {}, hak=set(SEMUA_HAK))
        b.refresh_from_db()
        self.assertEqual((k.ekspedisi, b.ekspedisi, b.nomor_surat_jalan), ("JNE Trucking", "JNE Trucking", "SJ-1"))
        kiriman.ubah(self.admin, k, {"ekspedisi": "Sopir Kinarya", "ongkir": "0", "bongkar": "0"}, hak=set(SEMUA_HAK))
        a.refresh_from_db()
        self.assertEqual(a.ekspedisi, "Sopir Kinarya")
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("master:pembelian") + "?q=kinarya"), a.nomor)
        self.assertContains(self.client.get(reverse("master:kiriman_detail", args=[k.id])), 'list="daftar-ekspedisi"')

    def test_pengirim(self):
        """13 Des 2026: dikirim oleh supplier / ekspedisi / sopir panggilan; gabungan beda supplier bukan "diantar supplier"."""
        from master.layanan import kiriman
        from master.akun.akses import SEMUA_HAK
        a = self._datang(self._po(self.sup_a, [("Palu", "Kecil", 10, 3000)]), pengirim="supplier")
        self.assertEqual(a.pengirim_teks, "Diantar PT Kinarya")
        b = self._datang(self._po(self.sup_b, [("Palu", "Besar", 10, 6000)]), pengirim="sopir", ekspedisi="Pak Udin")
        self.assertEqual(b.pengirim_teks, "Sopir Pak Udin")
        with self.assertRaises(Tolak):
            kiriman.gabung(self.admin, [a.id, b.id], {"pengirim": "supplier"}, hak=set(SEMUA_HAK))
        k = kiriman.gabung(self.admin, [a.id, b.id], {"pengirim": "ekspedisi", "ekspedisi": "JNE", "ongkir": "10.000"},
                           hak=set(SEMUA_HAK))
        a.refresh_from_db()
        self.assertEqual((k.pengirim_teks, a.pengirim, a.ekspedisi), ("Ekspedisi JNE", "ekspedisi", "JNE"))
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("master:pembelian")), "Ekspedisi JNE")
        with self.assertRaises(Tolak):
            self._datang(self._po(self.sup_a, [("Palu", "Kecil", 1, 3000)]), pengirim="kapal")

    def test_tanggal_datang_dari_surat_jalan(self):
        """13 Des 2026: surat jalan = barang sudah sampai; tanggal datang faktur di dalamnya ikut surat jalan."""
        from datetime import date
        from master.layanan import kiriman
        from master.akun.akses import SEMUA_HAK
        a = self._po(self.sup_a, [("Palu", "Kecil", 10, 3000)])                       # masih dipesan
        b = self._datang(self._po(self.sup_b, [("Palu", "Besar", 10, 6000)]))         # datang 12 Des
        k = kiriman.gabung(self.admin, [a.id, b.id], {"tanggal": "2026-12-11"}, hak=set(SEMUA_HAK))
        b.refresh_from_db()
        self.assertEqual((k.tanggal, b.tanggal_terima), (date(2026, 12, 11), date(2026, 12, 11)))
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("master:pembelian_detail", args=[a.id])), 'value="2026-12-11"')
