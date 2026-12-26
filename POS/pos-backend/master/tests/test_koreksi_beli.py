"""Koreksi barang di pembelian yang sudah di-ACC (26 Des 2026)."""
import json
import random
import uuid
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from pos.models import Item, MutasiKasir

from master.akun.akses import SEMUA_HAK
from master.layanan import inti as layanan
from master.layanan import koreksi_beli as kb
from master.layanan import pembelian as svc
from master.layanan.inti import Tolak
from master.models import KoreksiPembelian, Log, Lokasi, MutasiStok, Pembelian, StokLokasi, Supplier, Toko, VarianInfo
from master.tests.dasar import Dasar, buat_item

HAK = frozenset(SEMUA_HAK)


class DasarKoreksi(Dasar):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.supplier = Supplier.objects.create(nama="PT Sumber")
        buat_item("Toilet A", modal=2000000, jual=3000000, floor=2500000, stok=1)
        buat_item("Shower B", modal=400000, jual=600000, floor=500000, stok=3)
        layanan.sinkron_info()

    def beli(self, *baris, acc=True, **isi):
        """PO jadi: baris (nama, jumlah, harga). Lewat alur yang sama dengan form: buat, datang, ACC."""
        po = svc.buat(self.admin, supplier_id=self.supplier.id, tanggal_pesan="2026-12-20", toko=isi.pop("toko", None))
        for nama, qty, harga in baris:
            svc.tambah_baris(po, varian_id=self.info(nama).id, jumlah=qty, harga=harga)
        lokasi = isi.pop("lokasi", {})
        data = {"mode_ppn": "tanpa", "tanggal_terima": "2026-12-20", **isi}
        for b in po.baris.all():
            data.update({f"terima_{b.id}": b.jumlah_pesan, f"harga_{b.id}": b.harga,
                         f"lokasi_{b.id}": lokasi.get(b.item_name, "")})
        svc.catat_datang(self.admin, po, data)
        if acc:
            svc.acc(self.admin, po)
        po.refresh_from_db()
        return po

    def jual(self, nama, n):
        i = Item.objects.get(item_name=nama)
        Item.objects.filter(item_name=nama).update(in_stock=i.in_stock - n)
        MutasiKasir.objects.create(sync_id=uuid.uuid4(), item_name=nama, variant=i.variant, jumlah=-n,
                                   stok_sebelum=i.in_stock, stok_sesudah=i.in_stock - n)

    def baris(self, po, nama):
        return po.baris.get(item_name=nama)

    def koreksi(self, po, *baris, alasan="salah input", **lain):
        po.refresh_from_db()
        return kb.simpan(self.admin, po, {"baris_json": json.dumps(list(baris)), "alasan": alasan,
                                          "versi": kb.versi(po), **lain}, hak=HAK)

    def rencana(self, po, *baris, **lain):
        po.refresh_from_db()
        return kb.rencana(po, {"baris_json": json.dumps(list(baris)), **lain})

    def keadaan(self, nama):
        i = Item.objects.get(item_name=nama)
        return i.in_stock, i.cost_amount, self.info(nama).modal_rata


class KoreksiBeliTest(DasarKoreksi):
    def test_shower_terjumlah_di_harga_toilet(self):
        """Kasus Daniel: harga shower ikut di harga toilet, showernya tidak ada di PO. Total nota sama."""
        po = self.beli(("Toilet A", 2, 2450000))
        self.assertEqual(self.keadaan("Toilet A"), (3, 2450000, 2300000))
        b = self.baris(po, "Toilet A")
        isi = [{"id": b.id, "harga": "2.000.000"},
               {"varian_id": self.info("Shower B").id, "qty": "2", "harga": "450.000", "diskon": ""}]
        r = self.rencana(po, *isi)
        self.assertEqual((r["total"], r["sisa"]), ([4900000, 4900000], [4900000, 4900000]))
        self.assertEqual([(x["nama"], x["jenis"], x["stok"], x["terakhir"]) for x in r["baris"]], [
            ("Toilet A", "ubah", ["3", "3"], ["2.450.000", "2.000.000"]),
            ("Shower B", "tambah", ["3", "5"], ["400.000", "450.000"])])
        self.assertEqual(self.keadaan("Shower B"), (3, 400000, 400000))      # pratinjau tidak menyimpan apa pun
        self.assertFalse(KoreksiPembelian.objects.exists())

        k = self.koreksi(po, *isi, alasan="shower ikut terjumlah di toilet")
        po.refresh_from_db()
        self.assertEqual((po.total, po.sisa, po.status), (4900000, 4900000, "diterima"))
        self.assertEqual(self.keadaan("Toilet A"), (3, 2000000, 2000000))    # sama dengan kalau benar dari awal
        self.assertEqual(self.keadaan("Shower B"), (5, 450000, 420000))      # (3x400rb + 2x450rb) / 5
        m = MutasiStok.objects.get(jenis="koreksi_beli")
        self.assertEqual((m.item_name, m.jumlah, m.stok_sebelum, m.stok_sesudah), ("Shower B", 2, 3, 5))
        self.assertIn("shower ikut terjumlah", m.catatan)
        self.assertEqual((k.total_lama, k.total_baru, k.oleh), (4900000, 4900000, "admin"))
        self.assertEqual([x["jenis"] for x in k.rincian], ["ubah", "tambah"])
        self.assertTrue(Log.objects.filter(kolom="koreksi", catatan__contains="shower ikut terjumlah").exists())
        self.assertEqual([(x.item_name, x.jumlah_pesan, x.jumlah_terima, x.dpp) for x in po.baris.all()],
                         [("Toilet A", 2, 2, 4000000), ("Shower B", 2, 2, 900000)])

    def test_hapus_dan_ubah_jumlah(self):
        po = self.beli(("Toilet A", 2, 2450000), ("Shower B", 5, 450000))
        self.koreksi(po, {"id": self.baris(po, "Toilet A").id, "hapus": True}, {"id": self.baris(po, "Shower B").id, "qty": "4"})
        po.refresh_from_db()
        self.assertEqual(self.keadaan("Toilet A"), (1, 2000000, 2000000))    # kembali seperti sebelum PO
        self.assertEqual(self.keadaan("Shower B"), (7, 450000, 428571))
        self.assertEqual((po.total, po.baris.count()), (1800000, 1))
        b = self.baris(po, "Shower B")
        self.assertEqual((b.jumlah_pesan, b.jumlah_terima), (4, 4))
        with self.assertRaisesMessage(Tolak, "Sisakan minimal satu barang"):
            self.koreksi(po, {"id": b.id, "hapus": True})
        with self.assertRaisesMessage(Tolak, "hapus barisnya"):
            self.koreksi(po, {"id": b.id, "qty": "0"})

    def test_sudah_terjual_modal_sisa_tetap_benar(self):
        po = self.beli(("Toilet A", 9, 2450000))
        self.jual("Toilet A", 8)
        r = self.rencana(po, {"id": self.baris(po, "Toilet A").id, "harga": "2.000.000"})
        self.assertIn("8 sudah terjual sejak ACC", " ".join(r["baris"][0]["catatan"]))
        self.koreksi(po, {"id": self.baris(po, "Toilet A").id, "harga": "2.000.000"})
        # Bukan seluruh selisih (9 x 450rb) dibebankan ke 2 yang tersisa.
        self.assertEqual(self.keadaan("Toilet A"), (2, 2000000, 2000000))

    def test_pembelian_lebih_baru_dan_modal_diatur_tangan(self):
        po = self.beli(("Toilet A", 2, 2450000), ("Shower B", 2, 500000))
        baru = self.beli(("Toilet A", 3, 2100000))
        layanan.ubah_varian(self.admin, self.info("Shower B"), "cost_amount", 430000, hak=HAK)
        layanan.ubah_varian(self.admin, self.info("Shower B"), "modal_rata", 420000, hak=HAK)
        isi = [{"id": self.baris(po, "Toilet A").id, "harga": "2.000.000"}, {"id": self.baris(po, "Shower B").id, "harga": "450.000"}]
        r = self.rencana(po, *isi)
        self.assertIn(baru.nomor, " ".join(r["baris"][0]["catatan"]))
        self.assertIn("oleh admin", " ".join(r["baris"][1]["catatan"]))
        self.koreksi(po, *isi)
        self.assertEqual(self.keadaan("Toilet A"), (6, 2100000, 2050000))    # (3 x 2jt + 3 x 2,1jt) / 6
        self.assertEqual(self.keadaan("Shower B"), (5, 430000, 420000))      # angka yang diatur tangan tidak ditimpa

    def test_barang_yang_sudah_dihitung_tidak_ditambah_dua_kali(self):
        po = self.beli(("Toilet A", 2, 2450000))
        # Showernya sudah di toko; waktu dihitung ketemu 5, sistem 3, jadi stok dibetulkan ke 5.
        layanan.sesuaikan_stok(self.admin, self.info("Shower B"), cara="tetapkan", angka=5, jenis="hitung", hak=HAK)
        isi = {"varian_id": self.info("Shower B").id, "qty": "2", "harga": "450.000"}
        r = self.rencana(po, isi)["baris"][0]
        self.assertEqual((r["stok"], r["delta"], r["paksa"]), (["5", "5"], "2", False))
        self.assertIn("hitung ulang", r["tahan"])
        paksa = self.rencana(po, isi, stok_paksa=[str(self.info("Shower B").id)])["baris"][0]
        self.assertEqual(paksa["stok"], ["5", "7"])
        k = self.koreksi(po, isi)
        self.assertEqual(self.keadaan("Shower B"), (5, 450000, 420000))      # stok tetap, modal & hutang ikut
        self.assertIn("stok tidak diubah", k.rincian[0]["catatan"][0])
        self.assertFalse(MutasiStok.objects.filter(jenis="koreksi_beli").exists())
        po.refresh_from_db()
        self.assertEqual(po.total, 5800000)

    def test_hitungan_yang_masih_menunggu_acc_dan_tempat_lain(self):
        from master.layanan import opname
        gudang = Lokasi.objects.create(kode="G1", nama="Gudang 1", jenis="gudang")
        po = self.beli(("Toilet A", 2, 2450000))
        sb = self.info("Shower B")
        op = opname.draf(self.admin)
        op.baris.create(varian=sb, item_name="Shower B", variant="N/A", hitung=5, stok_saat_hitung=3, waktu_hitung=timezone.now())
        isi = {"varian_id": sb.id, "qty": "2", "harga": "450.000"}
        self.assertIn("menunggu ACC", self.rencana(po, isi)["baris"][0]["tahan"])
        # Dihitung di Toko, tapi barang ini datang ke Gudang 1: hitungan itu tidak memuatnya, stok ditambah.
        r = self.rencana(po, {**isi, "lokasi": gudang.id})["baris"][0]
        self.assertEqual((r["tahan"], r["stok"]), ("", ["3", "5"]))
        self.koreksi(po, {**isi, "lokasi": gudang.id})
        self.assertEqual(StokLokasi.objects.get(varian=sb, lokasi=gudang).jumlah, 2)
        self.assertEqual(MutasiStok.objects.get(jenis="koreksi_beli").lokasi, gudang)

    def test_retur_mengunci_baris_dan_lebih_bayar(self):
        po = self.beli(("Toilet A", 2, 2450000), ("Shower B", 4, 450000))
        b = self.baris(po, "Shower B")
        svc.retur(self.admin, po, {f"retur_{b.id}": "1", "tanggal": "2026-12-21", "alasan": "pecah"})
        for isi in ({"qty": "3"}, {"harga": "400.000"}, {"hapus": True}):
            with self.assertRaisesMessage(Tolak, "sudah pernah diretur"):
                self.rencana(po, {"id": b.id, **isi})
        po.refresh_from_db()
        svc.bayar(self.admin, po, tanggal="2026-12-22", jumlah=po.sisa, cara="tunai")
        r = self.rencana(po, {"id": self.baris(po, "Toilet A").id, "harga": "2.000.000"})
        self.assertIn("lebih 900.000", " ".join(r["peringatan"]))
        self.koreksi(po, {"id": self.baris(po, "Toilet A").id, "harga": "2.000.000"})
        po.refresh_from_db()
        self.assertEqual((po.lebih_bayar, po.pembayaran.count(), po.diretur), (900000, 1, 450000))

    def test_ongkir_dibagi_ulang_dan_total_di_nota(self):
        po = self.beli(("Toilet A", 2, 1000000), ("Shower B", 2, 1000000), ongkir="400.000", total_faktur="4.400.500")
        self.assertEqual(self.baris(po, "Shower B").modal_satuan, 1100125)
        r = self.rencana(po, {"id": self.baris(po, "Toilet A").id, "harga": "3.000.000"}, total_faktur="8.400.000")
        self.assertEqual(r["total"], [4400500, 8400000])
        self.assertEqual([x["nama"] for x in r["geser"]], ["Shower B"])      # tidak diedit, tapi bagian ongkirnya berubah
        self.koreksi(po, {"id": self.baris(po, "Toilet A").id, "harga": "3.000.000"}, total_faktur="8.400.000")
        po.refresh_from_db()
        self.assertEqual((po.total, po.total_faktur, po.total_dpp), (8400000, 8400000, 8000000))
        self.assertEqual([b.modal_satuan for b in po.baris.all()], [3150000, 1050000])
        self.assertEqual(Item.objects.get(item_name="Shower B").cost_amount, 1050000)
        r = self.rencana(po, {"id": self.baris(po, "Toilet A").id, "harga": "2.000.000"})
        self.assertIn("Selisih 2.000.000", " ".join(r["peringatan"]))        # total nota lama tertinggal

    def test_ppn_dan_harga_berkoma(self):
        from datetime import date
        from master.models import TarifPPN
        TarifPPN.objects.create(mulai=date(2025, 1, 1), persen="11")
        po = self.beli(("Toilet A", 1, 1000000), ("Shower B", 2, 100000), mode_ppn="terpisah")
        self.assertEqual(po.total, 1332000)
        self.koreksi(po, {"id": self.baris(po, "Shower B").id, "harga": "331.455,2", "diskon": "50+10"})
        po.refresh_from_db()
        b = self.baris(po, "Shower B")
        self.assertEqual((b.harga_tepat, b.diskon), (Decimal("149154.84"), "50+10"))
        self.assertEqual((po.total_dpp, po.total_ppn, po.total), (1298310, 142814, 1441124))
        self.assertEqual(Item.objects.get(item_name="Shower B").cost_amount, 165562)    # belum PKP: PPN ikut modal

    def test_toko_tanpa_stok_kasir_hanya_hutang(self):
        lain = Toko.objects.create(kode="MAX", nama="Max", stok_di_kasir=False)
        po = self.beli(("Toilet A", 2, 2450000), toko=lain)
        self.koreksi(po, {"id": self.baris(po, "Toilet A").id, "qty": "3"})
        po.refresh_from_db()
        self.assertEqual(po.total, 7350000)
        self.assertEqual(self.keadaan("Toilet A"), (1, 2000000, 2000000))

    def test_barang_per_meter(self):
        from master.layanan import satuan
        buat_item("Fiber", modal=20000, jual=30000, floor=25000, stok=50)
        layanan.sinkron_info()
        satuan.atur(self.admin, "Fiber", "m", 10)
        po = self.beli(("Toilet A", 1, 2000000))
        self.koreksi(po, {"varian_id": self.info("Fiber").id, "qty": "12,5", "harga": "24.000"})
        self.assertEqual(self.keadaan("Fiber"), (625, 2400, 2080))
        po.refresh_from_db()
        self.assertEqual(po.total, 2300000)
        r = self.rencana(po, {"id": self.baris(po, "Fiber").id, "qty": "10"})["baris"][0]
        self.assertEqual((r["ubah"], r["stok"]), ([["jumlah", "12,5 m", "10 m"]], ["62,5 m", "60 m"]))
        # Satuannya diubah lagi sesudah ACC: jumlah di PO masih satuan lama, jadi dikunci.
        satuan.atur(self.admin, "Fiber", "m", 100)
        with self.assertRaisesMessage(Tolak, "satuan jualnya diubah"):
            self.rencana(po, {"id": self.baris(po, "Fiber").id, "qty": "10"})

    def test_penolakan(self):
        po = self.beli(("Toilet A", 2, 2450000))
        b = self.baris(po, "Toilet A")
        with self.assertRaisesMessage(Tolak, "Isi alasan"):
            self.koreksi(po, {"id": b.id, "qty": "3"}, alasan=" ")
        with self.assertRaisesMessage(Tolak, "Belum ada yang diubah"):
            self.koreksi(po, {"id": b.id, "qty": "2", "harga": "2.450.000"})
        with self.assertRaisesMessage(Tolak, "sudah ada di PO ini"):
            self.koreksi(po, {"varian_id": b.varian_id, "qty": "1", "harga": "1"})
        with self.assertRaisesMessage(Tolak, "sudah berubah"):
            self.koreksi(po, {"id": b.id, "qty": "3"}, versi="lama")
        with self.assertRaisesMessage(Tolak, "hanya untuk pemilik"):
            kb.simpan(self.finance, po, {"alasan": "x"}, hak=frozenset({"pembelian"}))
        menunggu = self.beli(("Shower B", 1, 450000), acc=False)
        with self.assertRaisesMessage(Tolak, "sudah di-ACC"):
            self.rencana(menunggu)
        self.assertFalse(KoreksiPembelian.objects.exists())
        self.assertEqual(self.keadaan("Toilet A"), (3, 2450000, 2300000))

    def test_barang_lain_di_po_sudah_dibuang(self):
        po = self.beli(("Toilet A", 2, 1000000), ("Shower B", 2, 1000000), ongkir="400.000")
        Item.objects.filter(item_name="Shower B").delete()
        with self.assertRaisesMessage(Tolak, "Pulihkan dulu"):
            self.koreksi(po, {"id": self.baris(po, "Shower B").id, "qty": "1"})
        self.koreksi(po, {"id": self.baris(po, "Toilet A").id, "harga": "3.000.000"})     # baris lain tetap bisa
        self.assertEqual(self.keadaan("Toilet A")[1], 3150000)

    def test_dihitung_di_sesi_opname_dan_pas(self):
        """Sesi opname yang hitungannya pas (selisih 0, tidak ada mutasi) tetap dianggap sudah menghitung barang itu."""
        from master.layanan.lokasi import lokasi_toko
        from master.models import SesiHasil, SesiOpname
        po = self.beli(("Toilet A", 2, 2450000))
        sesi = SesiOpname.objects.create(nama="Opname Toko", dibuka_oleh="admin", status="disetujui", diputus_waktu=timezone.now())
        SesiHasil.objects.create(sesi=sesi, varian=self.info("Shower B"), lokasi=lokasi_toko(), sistem=3, hitung=3, modal=400000)
        r = self.rencana(po, {"varian_id": self.info("Shower B").id, "qty": "2", "harga": "450.000"})["baris"][0]
        self.assertEqual(r["stok"], ["3", "3"])
        self.assertIn("Opname Toko", r["tahan"])

    def test_koreksi_kedua_dan_kembali_ke_awal(self):
        po = self.beli(("Toilet A", 2, 2450000))
        awal = self.keadaan("Toilet A"), self.keadaan("Shower B")
        b = self.baris(po, "Toilet A")
        self.koreksi(po, {"id": b.id, "qty": "5", "harga": "2.000.000"}, {"varian_id": self.info("Shower B").id, "qty": "2", "harga": "450.000"})
        self.jual("Toilet A", 1)
        self.koreksi(po, {"id": b.id, "qty": "2", "harga": "2.450.000"}, {"id": self.baris(po, "Shower B").id, "hapus": True})
        (stok, terakhir, rata), shower = awal
        self.assertEqual(self.keadaan("Toilet A"), (stok - 1, terakhir, rata))
        self.assertEqual(self.keadaan("Shower B"), shower)
        self.assertEqual(po.koreksi.count(), 2)


class HalamanKoreksiTest(DasarKoreksi):
    def setUp(self):
        self.po = self.beli(("Toilet A", 2, 2450000))
        self.url = reverse("master:pembelian_koreksi", args=[self.po.id])
        self.detail = reverse("master:pembelian_detail", args=[self.po.id])
        self.client.force_login(self.admin)

    def _data(self, *baris, **lain):
        self.po.refresh_from_db()
        return {"baris_json": json.dumps(list(baris)), "versi": kb.versi(self.po), "total_faktur": "", **lain}

    def test_pratinjau_simpan_dan_riwayat(self):
        self.assertContains(self.client.get(self.detail), "Koreksi barang")
        r = self.client.get(self.url)
        self.assertEqual(r.context["baris_awal"][0]["harga"], "2.450.000")
        self.assertEqual(r.context["tempat"]["pilihan"][0][1], "Toko (display)")
        isi = [{"id": self.baris(self.po, "Toilet A").id, "harga": "2.000.000"},
               {"varian_id": self.info("Shower B").id, "qty": "2", "harga": "450.000", "diskon": "", "lokasi": r.context["tempat"]["bawaan"]}]
        r = self.client.post(self.url, self._data(*isi, aksi="pratinjau"))
        self.assertContains(r, "Total nota tetap <b>Rp4.900.000</b>")
        self.assertContains(r, "harga 2.450.000 → <b>2.000.000</b>")
        self.assertContains(self.client.post(self.url, self._data(aksi="pratinjau")), "Belum ada yang diubah")
        self.assertContains(self.client.post(self.url, self._data({"varian_id": 0}, aksi="pratinjau")), "data-salah")
        self.assertFalse(KoreksiPembelian.objects.exists())
        kirim = self._data(*isi, aksi="simpan", alasan="shower ikut terjumlah")
        r = self.client.post(self.url, kirim)
        self.assertEqual((r.status_code, r.json()), (200, {"ok": True, "ke": self.detail}))
        # Terkirim dua kali (klik ganda / dua tab): yang kedua ditolak, stok tidak dobel.
        r = self.client.post(self.url, kirim)
        self.assertEqual((r.status_code, r.json()["ok"]), (400, False))
        self.assertEqual(self.keadaan("Shower B")[0], 5)
        r = self.client.get(self.detail)
        self.assertContains(r, "Riwayat koreksi")
        self.assertContains(r, "shower ikut terjumlah")
        self.assertContains(r, "stok 3 → 5")
        self.assertContains(self.client.get(reverse("master:stok_riwayat")), "Koreksi pembelian")

    def test_hanya_pemilik_dan_hanya_yang_sudah_acc(self):
        from master.models import HakAkun
        HakAkun.objects.create(user=self.finance, semua=False, hak=["master", "pembelian", "lihat_modal", "lihat_stok"])
        self.client.force_login(self.finance)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, self._data(aksi="simpan", alasan="x")).status_code, 403)
        self.assertNotContains(self.client.get(self.detail), self.url)
        self.client.force_login(self.admin)
        menunggu = self.beli(("Shower B", 1, 450000), acc=False)
        r = self.client.get(reverse("master:pembelian_koreksi", args=[menunggu.id]), follow=True)
        self.assertContains(r, "Kembalikan untuk diperbaiki")

    def test_laporan_pergerakan(self):
        from datetime import timedelta
        from master.layanan import pergerakan
        self.koreksi(self.po, {"id": self.baris(self.po, "Toilet A").id, "qty": "1"})
        kini = timezone.now()
        _, _, laporan, _ = pergerakan.ringkasan(kini - timedelta(hours=1), kini + timedelta(hours=1))
        self.assertEqual([(x["keluar"], x["kali"]) for x in laporan if x["kunci"] == "koreksi_beli"], [(1, 1)])


class SeolahBenarDariAwalTest(DasarKoreksi):
    """Uji acak: barang A salah di PO lalu dikoreksi, barang B benar sejak awal. Apa pun yang terjadi di antaranya
    (terjual, pembelian lain, retur, modal diatur tangan, PO lain dikoreksi), hasil akhirnya harus sama."""

    def _satu(self, acak, n, dus=False):
        a, b = f"Uji A{n}", f"Uji B{n}"
        modal, stok = acak.choice([None, 900, 1000, 1500]), acak.randint(-2, 12)
        for x in (a, b):
            buat_item(x, modal=modal, stok=stok)
        layanan.sinkron_info()
        h = lambda: acak.randint(500, 2000)
        if dus:
            from master.layanan import bukadus
            buat_item(f"Dus {n}", modal=acak.randint(5000, 20000), stok=50)
            layanan.sinkron_info()
            konversi = [bukadus.buat_konversi(self.admin, dari_id=self.info(f"Dus {n}").id, ke_id=self.info(x).id, isi="10",
                                              isi_tidak_tetap=False, catatan="") for x in (a, b)]
        benar = (acak.randint(1, 12), h())
        mulai = acak.choice(["ubah", "tambah", "hapus"])
        langkah = []
        teman = ("Toilet A", 1, 2000000)

        def beli(qa, ha, qb, hb):
            baris = [x for x in ((a, qa, ha), (b, qb, hb)) if x[1]]
            return self.beli(*baris, teman)

        dulu = beli(3, 1200, 3, 1200) if acak.random() < .4 else None      # PO lama yang nanti juga dikoreksi
        if mulai == "ubah":
            po = beli(acak.randint(1, 12), h(), *benar)
        elif mulai == "tambah":
            po = beli(0, 0, *benar)
        else:
            po = beli(acak.randint(1, 12), h(), 0, 0)
        lain = [dulu] if dulu else []
        for _ in range(acak.randint(0, 6)):
            apa = acak.choice(["jual", "jual", "beli", "retur", "atur", "koreksi_lain", "hitung"] + ["dus"] * (3 * dus))
            if "hitung" in langkah and apa == "koreksi_lain":
                continue        # dua PO dikoreksi dengan hitungan di antaranya: modal rata sengaja dibiarkan
            langkah.append(apa)
            if apa == "jual":
                k = acak.randint(1, 8)
                self.jual(a, k), self.jual(b, k)
            elif apa == "beli":
                q, hh = acak.randint(1, 10), h()
                lain.append(beli(q, hh, q, hh))
            elif apa == "retur" and lain:
                p = acak.choice(lain)
                sisa = svc.sisa_retur(p)
                ids = [p.baris.get(item_name=x).id for x in (a, b)]
                if min(sisa[i] for i in ids) > 0:
                    svc.retur(self.admin, p, {**{f"retur_{i}": "1" for i in ids}, "tanggal": "2026-12-22", "alasan": "rusak"})
            elif apa == "hitung":        # dihitung fisik: stok sistem dua-duanya jadi angka yang sama
                nyata = max(Item.objects.get(item_name=a).in_stock, 0) + 20
                for x in (a, b):
                    layanan.sesuaikan_stok(self.admin, self.info(x), cara="tetapkan", angka=nyata, jenis="hitung", hak=HAK)
            elif apa == "dus":
                for k in konversi:
                    bukadus.buka(self.admin, k, jumlah="1")
            elif apa == "atur":
                m = h()
                for x in (a, b):
                    layanan.ubah_varian(self.admin, self.info(x), "modal_rata", m, hak=HAK)
            elif apa == "koreksi_lain" and lain:
                p = acak.choice(lain)
                if not p.retur.exists():
                    q, hh = str(p.baris.get(item_name=a).jumlah_terima + acak.randint(1, 4)), str(h())
                    self.koreksi(p, *[{"id": p.baris.get(item_name=x).id, "qty": q, "harga": hh} for x in (a, b)])
        if mulai == "ubah":
            isi = {"id": self.baris(po, a).id, "qty": str(benar[0]), "harga": str(benar[1])}
        elif mulai == "tambah":
            isi = {"varian_id": self.info(a).id, "qty": str(benar[0]), "harga": str(benar[1])}
        else:
            isi = {"id": self.baris(po, a).id, "hapus": True}
        if kb.rencana(Pembelian.objects.get(pk=po.pk), {"baris_json": json.dumps([isi])})["ada"]:
            self.koreksi(po, isi)
        ket = (n, mulai, modal, stok, bool(dulu), langkah)
        if dus:         # nilai isi dus dibaca dari catatan yang sudah dibulatkan
            (s1, t1, r1), (s2, t2, r2) = self.keadaan(a), self.keadaan(b)
            self.assertEqual((s1, t1), (s2, t2), ket)
            self.assertLessEqual(abs((r1 or 0) - (r2 or 0)), 2, (ket, r1, r2))
        else:
            self.assertEqual(self.keadaan(a), self.keadaan(b), ket)

    def test_acak(self):
        import os
        acak = random.Random(int(os.getenv("UJI_BENIH", "20261226")))
        for n in range(int(os.getenv("UJI_ULANG", "16"))):
            self._satu(acak, n)

    def test_acak_dengan_buka_dus(self):
        import os
        acak = random.Random(int(os.getenv("UJI_BENIH", "20261226")))
        for n in range(int(os.getenv("UJI_ULANG", "16")) // 2):
            self._satu(acak, n, dus=True)
