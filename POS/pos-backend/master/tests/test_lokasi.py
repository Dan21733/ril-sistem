"""Uji: Lokasi stok, alur per lokasi, tiket admin, pengambilan barang, selisih."""
import json

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from pos.models import Item

from master.layanan import inti as layanan
from master.akun.akses import PERAN, SEMUA_HAK
from master.layanan.inti import Tolak
from master.models import ItemInfo, Rak, VarianInfo
from master.tests.dasar import Dasar, buat_item


class LokasiTest(Dasar):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from master.layanan import lokasi
        from master.akun.akses import SEMUA_HAK
        cls.toko = lokasi.lokasi_toko()
        cls.ga = lokasi.simpan_lokasi(cls.admin, hak=SEMUA_HAK, kode="ga", nama="Gudang A")
        cls.gb = lokasi.simpan_lokasi(cls.admin, hak=SEMUA_HAK, kode="GB", nama="Gudang B")

    def test_pindah_toko_ke_gudang_dan_antar_gudang(self):
        from master.layanan import lokasi
        from master.models import MutasiLokasi
        info = self.info("Palu", "Kecil")  # total 10
        lokasi.pindah(self.admin, info, dari=self.toko, ke=self.ga, jumlah=6, hak=SEMUA_HAK)
        lokasi.pindah(self.admin, info, dari=self.ga, ke=self.gb, jumlah="2", hak=SEMUA_HAK)
        r = lokasi.rincian(info)
        self.assertEqual((r[self.toko.id], r[self.ga.id], r[self.gb.id]), (4, 4, 2))
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 10)  # total tetap
        self.assertEqual(MutasiLokasi.objects.count(), 2)
        self.assertEqual(self.ga.kode, "GA")

    def test_tidak_boleh_melebihi_stok_asal(self):
        from master.layanan import lokasi
        info = self.info("Palu", "Kecil")
        with self.assertRaises(Tolak):
            lokasi.pindah(self.admin, info, dari=self.toko, ke=self.ga, jumlah=11, hak=SEMUA_HAK)
        with self.assertRaises(Tolak):
            lokasi.pindah(self.admin, info, dari=self.ga, ke=self.toko, jumlah=1, hak=SEMUA_HAK)
        with self.assertRaises(Tolak):
            lokasi.pindah(self.finance, info, dari=self.toko, ke=self.ga, jumlah=1, hak=PERAN["Finance"])

    def test_toko_minus_kalau_terjual_tanpa_ambil_gudang(self):
        from master.layanan import lokasi
        info = self.info("Palu", "Kecil")
        lokasi.pindah(self.admin, info, dari=self.toko, ke=self.ga, jumlah=8, hak=SEMUA_HAK)
        Item.objects.filter(item_name="Palu", variant="Kecil").update(in_stock=5)  # kasir menjual 5
        self.assertEqual(lokasi.rincian(info)[self.toko.id], -3)
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:stok_lokasi") + "?toko=minus")
        self.assertContains(r, "Kecil")
        self.assertContains(r, "Gudang A")

    def test_gudang_berisi_tidak_bisa_dinonaktifkan(self):
        from master.layanan import lokasi
        lokasi.pindah(self.admin, self.info("Kikir"), dari=self.toko, ke=self.ga, jumlah=1, hak=SEMUA_HAK)
        with self.assertRaises(Tolak):
            lokasi.ubah_aktif(self.admin, self.ga, hak=SEMUA_HAK)
        lokasi.ubah_aktif(self.admin, self.gb, hak=SEMUA_HAK)
        self.gb.refresh_from_db()
        self.assertFalse(self.gb.aktif)

    def test_halaman(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("master:lokasi")), "Gudang A")
        # Kelompok (21 Des 2026): disimpan dari baris tabel, tampil sebagai judul kelompok, lokasi tanpa kelompok di bawah
        self.client.post(reverse("master:lokasi"), {"aksi": "simpan", "id": self.gb.id, "kode": self.gb.kode,
                                                    "nama": self.gb.nama, "urutan": "0", "kelompok": "  Pasar  "})
        self.gb.refresh_from_db()
        self.assertEqual(self.gb.kelompok, "Pasar")
        self.client.post(reverse("master:lokasi"), {"aksi": "simpan", "id": self.gb.id, "kode": self.gb.kode,
                                                    "nama": "Gudang B2", "urutan": "0"})
        self.gb.refresh_from_db()
        self.assertEqual((self.gb.nama, self.gb.kelompok), ("Gudang B2", "Pasar"))   # tanpa isian kelompok = tetap
        # Urutan lewat tarik (21 Des 2026): urutan = posisi tampil x 10; simpan baris tanpa urutan tidak mengubahnya
        r = self.client.post(reverse("master:lokasi"), {"aksi": "urutkan", "id": [self.gb.id, self.ga.id]},
                             HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(r.json(), {"ok": True})
        self.ga.refresh_from_db(); self.gb.refresh_from_db()
        self.assertEqual((self.gb.urutan, self.ga.urutan), (10, 20))
        self.client.post(reverse("master:lokasi"), {"aksi": "simpan", "id": self.ga.id, "kode": self.ga.kode, "nama": self.ga.nama})
        self.ga.refresh_from_db()
        self.assertEqual(self.ga.urutan, 20)
        isi = self.client.get(reverse("master:lokasi")).content.decode()
        self.assertIn('<option value="Pasar">', isi)
        self.assertLess(isi.index("> Pasar <"), isi.index("Tanpa kelompok"))
        rak = self.client.get(reverse("master:rak")).content.decode()           # pilihan lokasi di halaman Rak ikut berkelompok
        self.assertIn('<optgroup label="Pasar"><option value="%d"' % self.gb.id, rak)
        info = self.info("Palu", "Besar")
        r = self.client.post(reverse("master:stok_lokasi_pindah", args=[info.id]),
                             {"dari": self.toko.id, "ke": self.gb.id, "jumlah": "3"})
        self.assertEqual(r.status_code, 302)
        r = self.client.get(reverse("master:stok_lokasi_pindah", args=[info.id]))
        self.assertContains(r, "Riwayat pindah")
        r = self.client.get(reverse("master:stok_lokasi") + f"?lokasi={self.gb.id}")
        self.assertContains(r, "Besar")
        self.assertNotContains(r, "Kecil")
        self.client.post(reverse("master:rak"), {"aksi": "simpan", "kode": "TK-01", "nama": "Rak Hardware", "tempat": self.ga.id})
        self.assertEqual(Rak.objects.get(kode="TK-01").tempat, self.ga)
        self.assertContains(self.client.get(reverse("master:rak")), "Gudang A")
        # Halaman rak per lokasi (13 Nov 2026): satu lokasi sekali tampil, simpan pindah ke tab lokasi barunya.
        r = self.client.post(reverse("master:rak") + f"?lokasi={self.toko.id}",
                             {"aksi": "simpan", "kode": "TK-02", "nama": "Rak Toko Kanan", "tempat": self.toko.id})
        self.assertRedirects(r, reverse("master:rak") + f"?lokasi={self.toko.id}&buka=TK-02", fetch_redirect_response=False)
        r = self.client.get(reverse("master:rak") + f"?lokasi={self.toko.id}")
        self.assertContains(r, "Rak Toko Kanan")
        self.assertNotContains(r, "Rak Hardware")
        r = self.client.get(reverse("master:rak") + f"?lokasi={self.ga.id}")
        self.assertContains(r, "Rak Hardware")
        self.assertNotContains(r, "Rak Toko Kanan")
        r = self.client.post(reverse("master:rak") + f"?lokasi={self.toko.id}",
                             {"aksi": "simpan", "kode": "TK-02", "nama": "Rak Toko Kanan", "tempat": self.gb.id})
        self.assertRedirects(r, reverse("master:rak") + f"?lokasi={self.gb.id}&buka=TK-02", fetch_redirect_response=False)
        # Rak bertingkat sekaligus: TK1 x 3 -> TK1-1..TK1-3; tambah jadi 5 hanya membuat TK1-4, TK1-5.
        self.client.post(reverse("master:rak"), {"aksi": "bertingkat", "kode": "tk1", "tingkat": "3",
                                                 "nama": "Rak Toko Kanan", "tempat": self.toko.id})
        self.assertEqual(sorted(Rak.objects.filter(kode__startswith="TK1-").values_list("kode", flat=True)),
                         ["TK1-1", "TK1-2", "TK1-3"])
        r = self.client.post(reverse("master:rak"), {"aksi": "bertingkat", "kode": "TK1", "tingkat": "5",
                                                     "nama": "Rak Toko Kanan", "tempat": self.toko.id}, follow=True)
        self.assertContains(r, "Rak TK1: 2 kotak dibuat (TK1-4 sampai TK1-5). 3 kotak sudah ada, dilewati.")
        self.assertEqual(Rak.objects.get(kode="TK1-5").tempat, self.toko)
        # Rak bertingkat tampil dikelompokkan, dan bisa diubah sekaligus.
        r = self.client.get(reverse("master:rak") + f"?lokasi={self.toko.id}")
        self.assertContains(r, 'data-panel="TK1"', count=1)          # satu panel untuk seluruh rak (16 Nov 2026)
        self.assertContains(r, 'data-kotak="TK1-', count=5)          # 5 kotak di gambar, tanpa daftar kotak dobel
        self.client.post(reverse("master:rak") + f"?lokasi={self.toko.id}", {
            "aksi": "simpan_grup", "kode": "TK1", "kode_grup": [f"TK1-{i}" for i in range(1, 6)],
            "nama": "Rak Dekat Tangga", "tempat": "__tetap", "pic": "__tetap", "langsung": "1"})
        self.assertEqual(set(Rak.objects.filter(kode__startswith="TK1-").values_list("nama", "langsung", "tempat_id")),
                         {("Rak Dekat Tangga", True, self.toko.id)})
        # Rak baris x kolom (14 Nov 2026): A 3 baris x 2 kolom -> A-1-1 .. A-3-2; baris 1 = bawah.
        r = self.client.post(reverse("master:rak"), {"aksi": "grid", "kode": "a", "baris": "3", "kolom": "2",
                                                     "nama": "Rak dekat tangga", "tempat": self.ga.id}, follow=True)
        self.assertContains(r, "Rak A: 6 kotak dibuat (A-1-1 sampai A-3-2).")
        a32 = Rak.objects.get(kode="A-3-2")
        self.assertEqual((a32.induk, a32.baris, a32.kolom, a32.tempat), ("A", 3, 2, self.ga))
        self.assertContains(r, "3 baris × 2 kolom")
        self.assertContains(r, "<b>A-3-2</b>")
        # tambah kolom: hanya kotak baru
        r = self.client.post(reverse("master:rak"), {"aksi": "grid", "kode": "A", "baris": "3", "kolom": "3",
                                                     "nama": "Rak dekat tangga", "tempat": self.ga.id}, follow=True)
        self.assertContains(r, "Rak A: 3 kotak dibuat (A-1-3 sampai A-3-3). 6 kotak sudah ada, dilewati.")
        # kode bentrok dengan rak lain ditolak, tidak ada yang dibuat
        Rak.objects.create(kode="B-1-1", nama="lama")
        r = self.client.post(reverse("master:rak"), {"aksi": "grid", "kode": "B", "baris": "2", "kolom": "2",
                                                     "nama": "x"}, follow=True)
        self.assertContains(r, "Kode sudah dipakai rak lain: B-1-1")
        self.assertFalse(Rak.objects.filter(induk="B").exists())
        # tablet hitung memakai label yang mudah dibaca
        from master.layanan import rak as svc_rak
        self.assertEqual(svc_rak.label(a32), "Rak A · baris 3 · kolom 2")
        self.assertEqual(svc_rak.label(Rak.objects.get(kode="TK1-2")), "Rak TK1 · baris 2")
        # Ubah ukuran rak yang sudah ada: TK1 (5 baris x 1 kolom, kode TK1-n) jadi 5 x 2.
        from master.models import VarianRak
        v = self.info("Palu", "Kecil")
        VarianInfo.objects.filter(pk=v.pk).update(rak_id="TK1-2")
        VarianRak.objects.create(varian=v, rak_id="TK1-3")
        r = self.client.post(reverse("master:rak") + f"?lokasi={self.toko.id}",
                             {"aksi": "ukuran", "kode": "TK1", "baris": "5", "kolom": "2"}, follow=True)
        self.assertContains(r, "Rak TK1: 5 kotak baru, 5 kode diganti")
        self.assertFalse(Rak.objects.filter(kode="TK1-2").exists())
        v.refresh_from_db()
        self.assertEqual(v.rak_id, "TK1-2-1")                                   # barangnya ikut kode baru
        self.assertTrue(VarianRak.objects.filter(varian=v, rak_id="TK1-3-1").exists())
        self.assertEqual(Rak.objects.get(kode="TK1-2-1").nama, "Rak Dekat Tangga")
        self.assertTrue(Rak.objects.filter(kode="TK1-5-2", baris=5, kolom=2, tempat=self.toko).exists())
        # diperkecil: kotak berisi barang tidak boleh hilang
        r = self.client.post(reverse("master:rak"), {"aksi": "ukuran", "kode": "TK1", "baris": "1", "kolom": "1"}, follow=True)
        self.assertContains(r, "masih berisi barang atau hitungan: TK1-2-1, TK1-3-1")
        self.assertEqual(Rak.objects.filter(induk="TK1").count(), 10)
        # diperkecil yang kosong saja: 5 x 1 -> kode kembali pendek, barang tetap ikut
        r = self.client.post(reverse("master:rak"), {"aksi": "ukuran", "kode": "TK1", "baris": "5", "kolom": "1"}, follow=True)
        self.assertContains(r, "5 kotak kosong dihapus")
        v.refresh_from_db()
        self.assertEqual(v.rak_id, "TK1-2")
        # form tugas memilih satu rak utuh ("induk:A"), diuraikan jadi semua kotaknya
        from datetime import timedelta
        from master.layanan import opname, tiket
        self.assertIn({"nilai": "induk:A", "n": 9}, [{"nilai": x["nilai"], "n": x["n"]} for x in svc_rak.pilihan_tugas()])
        t = tiket.buka(self.admin, untuk=self.gudang, tujuan="hitung rak A", jenis="hitung", hak=SEMUA_HAK,
                       batas=timezone.now() + timedelta(hours=1), lokasi=self.ga.id, rak=["induk:A"])
        self.assertEqual(len(t.saring["rak"]), 9)
        self.assertIn("rak A (semua 9 kotak)", opname.lingkup_teks(t))
        self.client.post(reverse("master:rak"), {"aksi": "grid", "kode": "X", "baris": "31", "nama": "x"})
        self.assertFalse(Rak.objects.filter(kode__startswith="X-").exists())

    def test_jalan_ke_pindah_dari_daftar_barang_dan_stok_kosong(self):
        self.client.force_login(self.admin)
        info = self.info("Palu", "Kecil")
        url = reverse("master:stok_lokasi_pindah", args=[info.id])
        r = self.client.get(reverse("master:item", args=[ItemInfo.objects.get(item_name="Palu").id]))
        self.assertContains(r, url)                                   # angka stok di panel barang bisa diklik
        r = self.client.get(reverse("master:stok_lokasi") + "?q=palu")
        self.assertContains(r, url)
        Item.objects.filter(item_name="Palu", variant="Kecil").update(in_stock=0)
        r = self.client.get(url)
        self.assertContains(r, "masih 0")
        self.assertNotContains(r, "<h3>Pindahkan</h3>", html=False)

    def test_sampah_dengan_stok_gudang_tidak_bisa_hapus_permanen(self):
        from master.layanan import lokasi
        from master.layanan import sampah
        from master.models import Sampah
        info = self.info("Kikir")
        lokasi.pindah(self.admin, info, dari=self.toko, ke=self.ga, jumlah=2, hak=SEMUA_HAK)
        sampah.buang(self.admin, info, hak=SEMUA_HAK)
        with self.assertRaises(Tolak) as e:
            sampah.hapus_permanen(self.admin, Sampah.objects.get(varian=info), hak=SEMUA_HAK, password="rahasia-123")
        self.assertIn("gudang", str(e.exception))


class LokasiAlurTest(Dasar):
    """Tahap 2: barang datang, opname, buka dus, dan hitung acak per lokasi."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from master.layanan import lokasi
        from master.models import Supplier
        cls.toko = lokasi.lokasi_toko()
        cls.ga = lokasi.simpan_lokasi(cls.admin, hak=SEMUA_HAK, kode="GA", nama="Gudang A")
        cls.supplier = Supplier.objects.create(nama="PT A")
        Group.objects.get_or_create(name="Gudang")

    def _gudang(self):
        from master.models import StokLokasi
        return {(s.varian.variant, s.lokasi.kode): s.jumlah for s in StokLokasi.objects.select_related("varian", "lokasi")}

    def test_barang_datang_ke_gudang(self):
        from master.layanan import pembelian as svc
        from master.models import MutasiStok
        po = svc.buat(self.admin, supplier_id=self.supplier.id, tanggal_pesan="2026-10-01")
        svc.tambah_baris(po, varian_id=self.info("Palu", "Kecil").id, jumlah=6, harga=900)
        svc.tambah_baris(po, varian_id=self.info("Palu", "Besar").id, jumlah=2, harga=2000)
        kecil, besar = po.baris.order_by("id")
        self.client.force_login(self.gudang)
        # Belum ditugaskan: tidak muncul dan tidak bisa dibuka (9 Nov 2026).
        self.assertEqual(self.client.get(reverse("gudang:datang_detail", args=[po.id])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("gudang:tiket")), po.nomor)
        svc.atur_penerima(self.admin, po, penerima=str(self.gudang.id))
        self.assertContains(self.client.get(reverse("gudang:tiket")), po.nomor)
        r = self.client.get(reverse("gudang:datang_detail", args=[po.id]))
        self.assertContains(r, ">Gudang A</option>")
        self.client.post(reverse("gudang:datang_detail", args=[po.id]), {
            f"terima_{kecil.id}": "6", f"terima_{besar.id}": "2", "tanggal_terima": "2026-10-02",
            f"lokasi_{kecil.id}": self.ga.id, f"lokasi_{besar.id}": self.toko.id})
        po.refresh_from_db()
        self.assertEqual(po.status, "menunggu")
        self.assertEqual(self._gudang(), {})  # stok baru berubah saat ACC
        svc.acc(self.admin, po)
        self.assertEqual(self._gudang(), {("Kecil", "GA"): 6})
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 16)
        self.assertEqual(MutasiStok.objects.get(jenis="beli", variant="Kecil").lokasi, self.ga)
        self.assertIsNone(MutasiStok.objects.get(jenis="beli", variant="Besar").lokasi)

    def test_barang_datang_dibagi_dua_tempat(self):
        """25 Nov 2026: 100 datang, 25 ditaruh di toko dan 75 di gudang, tanpa input barang dua kali."""
        from master.layanan import pembelian as svc
        from master.models import MutasiStok
        po = svc.buat(self.admin, supplier_id=self.supplier.id, tanggal_pesan="2026-10-01")
        svc.tambah_baris(po, varian_id=self.info("Palu", "Kecil").id, jumlah=100, harga=900)
        b = po.baris.get()
        self.client.force_login(self.admin)
        url = reverse("master:pembelian_detail", args=[po.id])
        self.assertContains(self.client.get(url), f'name="jumlah2_{b.id}"')
        isi = {"aksi": "datang", f"terima_{b.id}": "100", f"harga_{b.id}": "900", "tanggal_terima": "2026-10-02",
               "mode_ppn": "tanpa", f"lokasi_{b.id}": self.toko.id, f"jumlah2_{b.id}": "75", f"lokasi2_{b.id}": self.ga.id}
        self.client.post(url, isi)
        b.refresh_from_db()
        self.assertEqual((b.lokasi_id, b.lokasi2_id, b.jumlah_lokasi2), (None, self.ga.id, 75))
        po.refresh_from_db()
        svc.acc(self.admin, po)
        self.assertEqual(self._gudang(), {("Kecil", "GA"): 75})
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 110)
        self.assertEqual(sorted((m.lokasi_id or 0, m.jumlah) for m in MutasiStok.objects.filter(jenis="beli")),
                         [(0, 25), (self.ga.id, 75)])
        self.assertContains(self.client.get(url), "75 di Gudang A")

    def test_opname_di_gudang_mengubah_gudang_dan_total(self):
        from master.layanan import lokasi
        from master.layanan import opname
        info = self.info("Palu", "Kecil")  # total 10
        lokasi.pindah(self.admin, info, dari=self.toko, ke=self.ga, jumlah=7, hak=SEMUA_HAK)
        opname.simpan_hitungan(self.gudang, {f"hitung_{info.id}": "5"}, lokasi=self.ga)
        op = opname.ajukan(self.gudang, lokasi=self.ga)
        b = op.baris.get()
        self.assertEqual((op.lokasi, b.stok_saat_hitung, b.selisih), (self.ga, 7, -2))
        opname.acc(self.admin, op, [b.id], hak=SEMUA_HAK)
        self.assertEqual(self._gudang(), {("Kecil", "GA"): 5})
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 8)
        self.assertEqual(lokasi.rincian(info)[self.toko.id], 3)  # toko tidak tersentuh

    def test_opname_toko_memakai_stok_toko(self):
        from master.layanan import lokasi
        from master.layanan import opname
        info = self.info("Palu", "Kecil")
        lokasi.pindah(self.admin, info, dari=self.toko, ke=self.ga, jumlah=7, hak=SEMUA_HAK)
        opname.simpan_hitungan(self.gudang, {f"hitung_{info.id}": "3"})
        b = opname.ajukan(self.gudang).baris.get()
        self.assertEqual((b.stok_saat_hitung, b.selisih), (3, 0))

    def test_halaman_hitung_per_lokasi_tidak_bocor(self):
        from master.layanan import lokasi
        info = self.info("Palu", "Kecil")
        Rak.objects.filter(kode="TK-01").update(tempat=self.ga)
        VarianInfo.objects.filter(pk=info.pk).update(rak_id="TK-01")
        lokasi.pindah(self.admin, info, dari=self.toko, ke=self.ga, jumlah=7, hak=SEMUA_HAK)
        from datetime import timedelta
        from master.layanan import tiket
        t = tiket.buka(self.admin, untuk=self.gudang, tujuan="hitung gudang A", jenis="hitung", hak=SEMUA_HAK,
                       batas=timezone.now() + timedelta(hours=1), lokasi=self.ga.id, rak=["TK-01"])
        self.client.force_login(self.gudang)
        url = reverse("gudang:tiket_hitung", args=[t.id])
        r = self.client.get(url)
        self.assertContains(r, "di Gudang A")
        self.assertContains(r, "Kecil")
        self.assertNotContains(r, '"in_stock"')  # stok sistem tidak dikirim ke tablet
        self.assertNotContains(r, "Sistem")
        besar = self.info("Palu", "Besar")
        r = self.client.post(url, json.dumps({"entri": [
            {"kunci": "a", "varian": info.id, "rak": "TK-01", "jumlah": "7"},
            {"kunci": "b", "varian": besar.id, "rak": "TK-01", "jumlah": "2"}]}), content_type="application/json")
        d = r.json()
        self.assertEqual(d["ok"], ["a"])
        self.assertIn("di luar lingkup", d["gagal"][0]["pesan"])     # di luar rak yang ditugaskan
        from master.models import Opname
        op = Opname.objects.get(status="draf")
        self.assertEqual((op.lokasi, op.tiket_id, op.baris.count()), (self.ga, t.id, 1))
        self.assertEqual(op.baris.get().stok_saat_hitung, 7)

    def test_stok_ditutup_di_kasir_selama_tugas_hitung(self):
        from datetime import timedelta
        from master.layanan import tiket
        from master.models import Tiket
        from pos import data_master
        buat_item("Cat Avian", "Putih", kategori="Cat", stok=5)
        layanan.sinkron_info()
        VarianInfo.objects.filter(item_name="Palu", variant="Kecil").update(rak_id="TK-01")

        def stok():
            return {(i.item_name, i.variant): i.in_stock for i in data_master.tutup_stok(list(Item.objects.all()))}
        self.assertEqual(stok()[("Palu", "Kecil")], 10)                          # tanpa tugas: tampil
        t = tiket.buka(self.admin, untuk=self.gudang, tujuan="hitung rak", jenis="hitung", hak=SEMUA_HAK,
                       batas=timezone.now() + timedelta(hours=1), lokasi=self.ga.id, rak=["TK-01"])
        s = stok()
        self.assertIsNone(s[("Palu", "Kecil")])                                 # sedang dihitung
        self.assertEqual((s[("Palu", "Besar")], s[("Cat Avian", "Putih")]), (10, 5))
        # lewat batas: tampil lagi
        self.assertEqual({(i.item_name, i.variant): i.in_stock for i in data_master.tutup_stok(
            list(Item.objects.all()), sekarang=timezone.now() + timedelta(hours=2))}[("Palu", "Kecil")], 10)
        Tiket.objects.filter(pk=t.pk).update(status="dikirim")                  # sudah dikirim: tampil lagi
        self.assertEqual(stok()[("Palu", "Kecil")], 10)
        tiket.buka(self.admin, untuk=self.gudang, tujuan="hitung cat", jenis="hitung", hak=SEMUA_HAK,
                   batas=timezone.now() + timedelta(hours=1), lokasi=self.ga.id, kategori=["Cat"])
        s = stok()
        self.assertIsNone(s[("Cat Avian", "Putih")])
        self.assertEqual(s[("Palu", "Kecil")], 10)

    def test_buka_dus_dari_gudang_ke_toko(self):
        from master.layanan import bukadus
        from master.layanan import lokasi
        buat_item("Semen", "50 Kg", stok=10)
        buat_item("Semen", "Per Kg", stok=0)
        layanan.sinkron_info()
        dus, kg = self.info("Semen", "50 Kg"), self.info("Semen", "Per Kg")
        lokasi.pindah(self.admin, dus, dari=self.toko, ke=self.ga, jumlah=8, hak=SEMUA_HAK)
        k = bukadus.buat_konversi(self.admin, dari_id=dus.id, ke_id=kg.id, isi=50)
        bukadus.buka(self.gudang, k, jumlah=2, lokasi_dari=self.ga, lokasi_ke=self.toko)
        self.assertEqual(self._gudang(), {("50 Kg", "GA"): 6})
        self.assertEqual(lokasi.rincian(kg)[self.toko.id], 100)
        self.assertEqual(lokasi.rincian(dus)[self.toko.id], 2)

    def test_hitung_acak(self):
        from master.layanan import hitung_acak
        from master.layanan import lokasi
        info = self.info("Palu", "Kecil")
        lokasi.pindah(self.admin, info, dari=self.toko, ke=self.ga, jumlah=7, hak=SEMUA_HAK)
        h = hitung_acak.mulai(self.admin, lokasi=self.ga, jumlah=5, hak=SEMUA_HAK)
        b = h.baris.get()  # hanya satu barang yang punya stok di Gudang A
        self.assertEqual(b.varian, info)
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:hitung_acak_detail", args=[h.id]))
        self.assertNotContains(r, ">7<")  # angka sistem disembunyikan selama menghitung
        with self.assertRaises(Tolak):
            hitung_acak.selesai(self.admin, h, {})
        hitung_acak.selesai(self.admin, h, {f"hitung_{b.id}": "5"})
        b.refresh_from_db()
        self.assertEqual((b.stok_sistem, b.selisih), (7, -2))
        hitung_acak.terapkan(self.admin, h, [b.id], hak=SEMUA_HAK)
        self.assertEqual(self._gudang(), {("Kecil", "GA"): 5})
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 8)
        r = self.client.get(reverse("master:hitung_acak"))
        self.assertContains(r, "Gudang A")
        with self.assertRaises(Tolak):
            hitung_acak.mulai(self.finance, lokasi=self.ga, hak=PERAN["Finance"])


class LokasiKeluarTest(Dasar):
    """Transfer, nota manual, retur, dan ubah stok manual per lokasi."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from master.layanan import lokasi
        from master.models import Toko
        cls.toko = lokasi.lokasi_toko()
        cls.ga = lokasi.simpan_lokasi(cls.admin, hak=SEMUA_HAK, kode="GA", nama="Gudang A")
        cls.t1 = Toko.objects.get(stok_di_kasir=True)
        cls.t2 = Toko.objects.create(kode="T2", nama="Toko Dua")

    def setUp(self):
        from master.layanan import lokasi
        self.info_k = self.info("Palu", "Kecil")  # total 10
        lokasi.pindah(self.admin, self.info_k, dari=self.toko, ke=self.ga, jumlah=8, hak=SEMUA_HAK)

    def _ga(self):
        from master.models import StokLokasi
        return StokLokasi.objects.get(varian=self.info_k, lokasi=self.ga).jumlah

    def test_transfer_keluar_dari_gudang_dan_batal(self):
        from master.layanan import transfer
        tr = transfer.buat(self.admin, dari_id=self.t1.id, ke_id=self.t2.id, tanggal="2026-10-09")
        b = transfer.tambah_baris(tr, varian_id=self.info_k.id, jumlah=3)
        transfer.simpan_baris(tr, {f"qty_{b.id}": "3", f"lokasi_{b.id}": str(self.ga.id)})
        transfer.kirim(self.admin, tr)
        from master.layanan import ambil
        from master.layanan import lokasi
        p = tr.permintaan.get()
        self.assertEqual((self._ga(), p.jumlah, p.status), (8, 3, "menunggu"))  # gudang belum berkurang
        self.assertEqual(lokasi.rincian(self.info_k)[self.toko.id], 2)  # toko tidak jadi minus palsu
        ambil.konfirmasi(self.gudang, p)
        self.assertEqual(self._ga(), 5)
        transfer.batal(self.admin, tr, "salah kirim")
        self.assertEqual(self._ga(), 8)  # kembali ke gudang tempat diambil
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 10)

    def test_transfer_masuk_ke_gudang(self):
        from master.layanan import transfer
        tr = transfer.buat(self.admin, dari_id=self.t2.id, ke_id=self.t1.id, tanggal="2026-10-09")
        b = transfer.tambah_baris(tr, varian_id=self.info_k.id, jumlah=4)
        transfer.kirim(self.admin, tr)
        transfer.terima(self.admin, tr, {f"terima_{b.id}": "4", f"lokasi_{b.id}": str(self.ga.id)})
        self.assertEqual(self._ga(), 12)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("master:transfer_detail", args=[tr.id])).status_code, 200)

    def test_nota_manual_dari_gudang(self):
        from master.layanan import nota_manual
        n = nota_manual.buat(self.admin, {
            "tanggal": timezone.localdate().isoformat(), "cara_bayar": "cash", "lokasi": str(self.ga.id),
            "baris": json.dumps([{"id": self.info_k.id, "jumlah": 2, "harga": 1500}])})
        self.assertEqual(self._ga(), 8)  # menunggu diambil
        nota_manual.batalkan(self.admin, n, "salah")
        self.assertEqual(n.permintaan.get().status, "batal")
        self.assertEqual(self._ga(), 8)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("master:nota_manual_baru")), "Barang diambil dari")

    def test_retur_dari_lokasi_baris(self):
        from master.layanan import pembelian as svc
        from master.models import Supplier
        po = svc.buat(self.admin, supplier_id=Supplier.objects.create(nama="PT A").id, tanggal_pesan="2026-10-01")
        svc.tambah_baris(po, varian_id=self.info_k.id, jumlah=5, harga=900)
        b = po.baris.get()
        svc.catat_datang(self.admin, po, {"mode_ppn": "tanpa", "tanggal_terima": "2026-10-02", f"terima_{b.id}": "5",
                                          f"harga_{b.id}": "900", f"lokasi_{b.id}": str(self.ga.id)})
        svc.acc(self.admin, po)
        self.assertEqual(self._ga(), 13)
        svc.retur(self.admin, po, {"alasan": "pecah", "tanggal": "2026-10-03", f"retur_{b.id}": "2"})
        self.assertEqual(self._ga(), 11)

    def test_ubah_stok_per_lokasi(self):
        self.client.force_login(self.admin)
        r = self.client.post(reverse("master:stok_ubah"), json.dumps(
            {"id": self.info_k.id, "nilai": "6", "jenis": "hitung", "lokasi": str(self.ga.id)}), content_type="application/json")
        self.assertEqual(r.json(), {"ok": True, "stok": 8, "selisih": -2})
        self.assertEqual(self._ga(), 6)
        self.assertContains(self.client.get(reverse("master:stok")), "Gudang A saja")


class TiketTest(Dasar):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from datetime import timedelta
        from master.layanan import lokasi
        from master.models import HakAkun
        cls.toko = lokasi.lokasi_toko()
        cls.ga = lokasi.simpan_lokasi(cls.admin, hak=SEMUA_HAK, kode="GA", nama="Gudang A")
        cls.gb = lokasi.simpan_lokasi(cls.admin, hak=SEMUA_HAK, kode="GB", nama="Gudang B")
        cls.adm = get_user_model().objects.create_user("susi", password="rahasia-123")
        HakAkun.objects.create(user=cls.adm, hak=["gudang", "ops_lihat_stok", "ops_tiket_pindah", "ops_tiket_rak"])
        lokasi.pindah(cls.admin, cls.info(cls, "Palu", "Kecil"), dari=cls.toko, ke=cls.ga, jumlah=6, hak=SEMUA_HAK)
        lokasi.pindah(cls.admin, cls.info(cls, "Palu", "Besar"), dari=cls.toko, ke=cls.ga, jumlah=4, hak=SEMUA_HAK)
        VarianInfo.objects.filter(item_name="Palu").update(rak_id="TK-01")
        cls.batas = timezone.now() + timedelta(hours=2)

    def _tiket(self):
        from master.layanan import tiket
        return tiket.buka(self.admin, untuk=self.adm, tujuan="rotasi palu", batas=self.batas, hak=SEMUA_HAK)

    def test_di_luar_tiket_tidak_bisa_input(self):
        from datetime import timedelta
        from master.layanan import tiket
        t = self._tiket()
        lain = get_user_model().objects.create_user("lain", password="rahasia-123")
        with self.assertRaises(Tolak):
            tiket.tambah_pindah(lain, t, varian_id=self.info("Palu", "Kecil").id, dari=self.ga.id, ke=self.gb.id, jumlah=1)
        Tiket = t.__class__
        Tiket.objects.filter(pk=t.pk).update(batas=timezone.now() - timedelta(minutes=1))
        t.refresh_from_db()
        with self.assertRaises(Tolak):
            tiket.tambah_pindah(self.adm, t, varian_id=self.info("Palu", "Kecil").id, dari=self.ga.id, ke=self.gb.id, jumlah=1)
        with self.assertRaises(Tolak):
            tiket.buka(self.admin, untuk=self.finance, tujuan="x", batas=self.batas, hak=SEMUA_HAK)  # finance tak punya hak tiket

    def test_massal_lalu_acc_per_barang(self):
        from master.layanan import lokasi
        from master.layanan import tiket
        t = self._tiket()
        n = tiket.tambah_massal(self.adm, t, dari=self.ga.id, ke=self.gb.id, rak="TK-01", ikut_rak=True)
        self.assertEqual(n, 2)
        self.assertEqual(lokasi.rincian(self.info("Palu", "Kecil"))[self.ga.id], 6)  # belum berubah
        tiket.kirim(self.adm, t)
        with self.assertRaises(Tolak):
            tiket.tambah_rak(self.adm, t, varian_id=self.info("Kikir").id, rak="TK-01")  # sudah dikirim
        kecil = t.baris.get(jenis="pindah", varian=self.info("Palu", "Kecil"))
        besar = t.baris.get(jenis="pindah", varian=self.info("Palu", "Besar"))
        rak = t.baris.get(jenis="rak_lokasi")
        from django.http import QueryDict
        data = QueryDict(mutable=True)
        data.setlist("pilih", [str(kecil.id), str(rak.id)])
        data[f"jumlah_{kecil.id}"] = "5"  # pemilik mengubah jumlah
        ok, gagal = tiket.terapkan(self.admin, t, data, hak=SEMUA_HAK)
        self.assertEqual((ok, gagal), (2, 0))
        r = lokasi.rincian(self.info("Palu", "Kecil"))
        self.assertEqual((r[self.ga.id], r[self.gb.id]), (1, 5))
        self.assertEqual(lokasi.rincian(self.info("Palu", "Besar"))[self.ga.id], 4)  # tidak dicentang
        self.assertEqual(Rak.objects.get(kode="TK-01").tempat, self.gb)
        self.assertEqual(Item.objects.get(item_name="Palu", variant="Kecil").in_stock, 10)  # total tetap
        t.refresh_from_db()
        self.assertEqual(t.status, "selesai")

    def test_halaman_admin_dan_pemilik(self):
        t = self._tiket()
        self.client.force_login(self.adm)
        r = self.client.get(reverse("gudang:beranda"))
        self.assertNotContains(r, "Hitung stok")
        self.assertContains(r, "Kerjakan")
        self.assertContains(r, t.tujuan)
        r = self.client.get(reverse("gudang:tiket_isi", args=[t.id]) + "?q=palu")
        self.assertContains(r, "Usulkan pindah")
        self.assertNotContains(r, "Gudang A 6")  # 9 Nov 2026: jumlah stok tidak pernah tampil di aplikasi gudang
        for angka in ("765.432", "800", "1.500"):
            self.assertNotContains(r, f">{angka}<")
        self.client.post(reverse("gudang:tiket_isi", args=[t.id]), {
            "aksi": "pindah", "varian_id": self.info("Palu", "Kecil").id, "dari": self.ga.id, "ke": self.toko.id, "jumlah": "2"})
        self.client.post(reverse("gudang:tiket_isi", args=[t.id]), {"aksi": "kirim"})
        t.refresh_from_db()
        self.assertEqual(t.status, "dikirim")
        self.assertEqual(self.client.get(reverse("master:tiket")).status_code, 302)  # bukan master
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:tiket_detail", args=[t.id]))
        self.assertContains(r, "ACC yang dicentang")
        b = t.baris.get()
        self.client.post(reverse("master:tiket_detail", args=[t.id]), {"aksi": "terapkan", "pilih": [b.id], f"jumlah_{b.id}": "2"})
        from master.layanan import lokasi
        self.assertEqual(lokasi.rincian(self.info("Palu", "Kecil"))[self.ga.id], 4)
        self.assertContains(self.client.get(reverse("master:tiket")), "Selesai")


class AmbilSelisihTest(Dasar):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from master.layanan import lokasi
        cls.toko = lokasi.lokasi_toko()
        cls.ga = lokasi.simpan_lokasi(cls.admin, hak=SEMUA_HAK, kode="GA", nama="Gudang A")

    def setUp(self):
        from master.layanan import lokasi
        self.kecil = self.info("Palu", "Kecil")  # total 10
        lokasi.pindah(self.admin, self.kecil, dari=self.toko, ke=self.ga, jumlah=8, hak=SEMUA_HAK)

    def _nota(self, jumlah=3):
        from master.layanan import nota_manual
        return nota_manual.buat(self.admin, {
            "tanggal": timezone.localdate().isoformat(), "cara_bayar": "cash", "lokasi": str(self.ga.id),
            "baris": json.dumps([{"id": self.kecil.id, "jumlah": jumlah, "harga": 1500}])})

    def test_kepala_gudang_konfirmasi(self):
        from master.layanan import lokasi
        n = self._nota()
        p = n.permintaan.get()
        self.client.force_login(self.gudang)
        r = self.client.get(reverse("gudang:beranda"))
        self.assertContains(r, "barang menunggu diambilkan")
        r = self.client.get(reverse("gudang:ambil"))
        self.assertContains(r, n.nomor)
        for angka in ("1.500", "800"):
            self.assertNotContains(r, angka)  # tanpa harga/modal
        # Jumlah beda tanpa catatan ditolak
        self.client.post(reverse("gudang:ambil"), {"referensi": n.nomor, f"diambil_{p.id}": "4", f"lokasi_{p.id}": self.ga.id})
        p.refresh_from_db()
        self.assertEqual(p.status, "menunggu")
        self.client.post(reverse("gudang:ambil"), {"referensi": n.nomor, f"diambil_{p.id}": "4", f"lokasi_{p.id}": self.ga.id,
                                                   f"catatan_{p.id}": "pembeli minta tambah 1"})
        p.refresh_from_db()
        self.assertEqual((p.status, p.diambil_jumlah, p.diambil_oleh), ("diambil", 4, "gudang"))
        r = lokasi.rincian(self.kecil)
        self.assertEqual((r[self.ga.id], r[self.toko.id]), (4, 3))  # 1 unit keluar tanpa nota -> toko terlihat lebih
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:ambil") + "?beda=1")
        self.assertContains(r, "pembeli minta tambah 1")
        r = self.client.get(reverse("master:laporan_selisih"))
        self.assertContains(r, "Ambil barang")
        self.assertContains(r, "Gudang A")

    def test_pemilik_konfirmasi(self):
        n = self._nota(2)
        p = n.permintaan.get()
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("master:ambil")), n.nomor)
        self.client.post(reverse("master:ambil"), {"referensi": n.nomor, f"diambil_{p.id}": "2", f"lokasi_{p.id}": self.ga.id})
        p.refresh_from_db()
        self.assertTrue(p.oleh_pemilik)
        from master.models import StokLokasi
        self.assertEqual(StokLokasi.objects.get(varian=self.kecil, lokasi=self.ga).jumlah, 6)

    def test_laporan_selisih_menggabungkan_sumber(self):
        from master.layanan import hitung_acak
        from master.layanan import opname
        from master.layanan import selisih
        opname.simpan_hitungan(self.gudang, {f"hitung_{self.kecil.id}": "6"}, lokasi=self.ga)
        op = opname.ajukan(self.gudang, lokasi=self.ga)
        opname.acc(self.admin, op, [op.baris.get().id], hak=SEMUA_HAK)
        h = hitung_acak.mulai(self.admin, lokasi=self.ga, jumlah=1, hak=SEMUA_HAK)
        hitung_acak.selesai(self.admin, h, {f"hitung_{h.baris.get().id}": "5"})
        hari = timezone.localdate()
        r = selisih.ringkas(hari, hari)
        self.assertEqual(r["jumlah"], 2)
        ga = next(x for x in r["lokasi"] if x["nama"] == "Gudang A")
        self.assertEqual((ga["kejadian"], ga["kurang"]), (2, 3))
        self.assertEqual(ga["nilai_kurang"], 3 * 800)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("master:laporan_selisih")), "Cek stok acak #")


class HitungPosisiTest(Dasar):
    """Tugas hitung biasa mencatat rak tiap hitungan; ACC memperbarui posisi rak (13 Nov 2026)."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from master.layanan import lokasi
        cls.toko = lokasi.lokasi_toko()
        cls.ga = lokasi.simpan_lokasi(cls.admin, hak=SEMUA_HAK, kode="GA", nama="Gudang A")
        Group.objects.get_or_create(name="Gudang")
        Rak.objects.create(kode="GA-1", nama="GA-1", tempat=cls.ga)
        Rak.objects.create(kode="GA-2", nama="GA-2", tempat=cls.ga)

    def setUp(self):
        from master.layanan import lokasi
        self.kecil = self.info("Palu", "Kecil")              # total 10
        VarianInfo.objects.filter(pk=self.kecil.pk).update(rak_id="GA-1")
        lokasi.pindah(self.admin, self.kecil, dari=self.toko, ke=self.ga, jumlah=7, hak=SEMUA_HAK)

    def _tugas(self, **kw):
        from datetime import timedelta
        from master.layanan import tiket
        return tiket.buka(self.admin, untuk=self.gudang, tujuan="hitung gudang A", jenis="hitung", hak=SEMUA_HAK,
                          batas=timezone.now() + timedelta(hours=1), lokasi=self.ga.id, **kw)

    def _kirim(self, t, entri):
        self.client.force_login(self.gudang)
        r = self.client.post(reverse("gudang:tiket_hitung", args=[t.id]), json.dumps({"entri": entri}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_satu_barang_dua_rak_dijumlah_dan_bisa_dikoreksi(self):
        from master.layanan import opname
        t = self._tugas()
        self.assertTrue(t.saring["posisi"])
        # Rak baru tidak bisa diketik di hitung biasa (21 Des 2026): hanya lewat menu Rak saat stock opname.
        d0 = self._kirim(t, [{"kunci": "0", "varian": self.kecil.id, "rak": "GA-77", "jumlah": "1"}])
        self.assertIn("hanya bisa ditambah saat stock opname", d0["gagal"][0]["pesan"])
        Rak.objects.create(kode="GA-9", nama="GA-9", tempat=self.ga)
        d = self._kirim(t, [{"kunci": "1", "varian": self.kecil.id, "rak": "GA-1", "jumlah": "3"},
                            {"kunci": "2", "varian": self.kecil.id, "rak": "ga-9", "jumlah": "5"}])
        self.assertEqual(d["gagal"], [])
        b = t.opname.baris.get()
        self.assertEqual((b.hitung, b.stok_saat_hitung), (8, 7))
        self.assertEqual(sorted((r.kode, r.jumlah, r.rak_id) for r in b.per_rak.all()),
                         [("GA-1", 3, "GA-1"), ("GA-9", 5, "GA-9")])
        # Koreksi: ketik ulang menimpa, hapus mengurangi.
        self._kirim(t, [{"kunci": "3", "varian": self.kecil.id, "rak": "GA-1", "jumlah": "4"}])
        self._kirim(t, [{"kunci": "4", "varian": self.kecil.id, "rak": "GA-9", "hapus": True}])
        b.refresh_from_db()
        self.assertEqual(b.hitung, 4)
        self.assertEqual(opname.hitungan_tablet(t), [{"varian": self.kecil.id, "rak": "GA-1", "jumlah": 4}])
        self._kirim(t, [{"kunci": "5", "varian": self.kecil.id, "rak": "GA-1", "hapus": True}])
        self.assertFalse(t.opname.baris.exists())

    def test_perbarui_barang_tanpa_muat_ulang(self):
        t = self._tugas()
        self._kirim(t, [{"kunci": "1", "varian": self.kecil.id, "rak": "GA-1", "jumlah": "3"}])
        r = self.client.get(reverse("gudang:tiket_hitung", args=[t.id]) + "?data=1")
        d = r.json()
        self.assertIn(self.kecil.id, [b["i"] for b in d["barang"]])
        self.assertEqual(d["hitungan"], [{"varian": self.kecil.id, "rak": "GA-1", "jumlah": 3}])
        self.assertNotIn("in_stock", r.content.decode())

    def test_ganti_kode_rak_saat_tugas_terbuka(self):
        """16 Nov 2026: ubah ukuran / ganti kode boleh saat karyawan menghitung; kode lama dari tablet diarahkan."""
        from master.layanan import rak as svc_rak
        from master.models import OpnameRak
        for b in (1, 2):
            Rak.objects.create(kode=f"K-{b}", nama="Rak K", tempat=self.ga, induk="K", baris=b, kolom=1)
        t = self._tugas()
        self._kirim(t, [{"kunci": "1", "varian": self.kecil.id, "rak": "K-1", "jumlah": "3"}])
        svc_rak.ubah_ukuran(self.admin, induk="K", baris=2, kolom=2)       # K-1 jadi K-1-1 walau tugas terbuka
        self.assertEqual(OpnameRak.objects.get(baris__opname__tiket=t, rak_id="K-1-1").jumlah, 3)
        svc_rak.ganti_kode(self.admin, "K", "TK9")                         # K-1-1 jadi TK9-1-1
        # tablet belum diperbarui: masih kirim kode lama K-1 dan K-2 -> tercatat di kode sekarang, bukan rak baru
        self._kirim(t, [{"kunci": "1", "varian": self.kecil.id, "rak": "K-1", "jumlah": "5"},
                        {"kunci": "2", "varian": self.kecil.id, "rak": "K-2", "jumlah": "2"}])
        self.assertEqual(OpnameRak.objects.get(baris__opname__tiket=t, rak_id="TK9-1-1").jumlah, 5)
        self.assertEqual(OpnameRak.objects.get(baris__opname__tiket=t, rak_id="TK9-2-1").jumlah, 2)
        self.assertFalse(OpnameRak.objects.filter(baris__opname__tiket=t).exclude(rak_baru="").exists())
        # tombol Perbarui di tablet: rak terbaru + peta kode lama
        d = self.client.get(reverse("gudang:tiket_hitung", args=[t.id]) + "?data=1").json()
        self.assertIn("TK9-2-2", [r["kode"] for r in d["rak"]])
        self.assertEqual(d["ganti"]["K-1"], "TK9-1-1")
        self.assertIn("denah", d)

    def test_ganti_kode_rak(self):
        from master.layanan import opname, rak as svc_rak
        from master.models import Log, OpnameRak, Ruang, Tiket
        r1 = svc_rak.tambah_ruang(self.admin, self.ga, "Ruangan 1")
        svc_rak.buat(self.admin, induk="C", nama="Rak C", baris=2, kolom=2, tempat=self.ga)
        Rak.objects.filter(induk="C").update(ruang=r1)
        svc_rak.gabung(self.admin, ["C-2-1", "C-2-2"])
        VarianInfo.objects.filter(pk=self.kecil.pk).update(rak_id="C-1-1")
        Ruang.objects.filter(pk=r1.pk).update(denah={"blok": [{"t": "rak", "id": "C", "x": 0, "y": 0, "w": 2, "h": 4}]})
        t = self._tugas(rak=["C-1-1", "GA-2"])
        self._kirim(t, [{"kunci": "1", "varian": self.kecil.id, "rak": "C-1-1", "jumlah": "3"}])
        opname.kirim_tugas(self.gudang, t)
        Rak.objects.create(kode="E-1-1", nama="E", tempat=self.ga, induk="E", baris=1, kolom=1)
        with self.assertRaisesMessage(Tolak, "sudah dipakai"):
            svc_rak.ganti_kode(self.admin, "C", "E")
        with self.assertRaisesMessage(Tolak, "kotak rak C"):            # kotak di dalam grid tidak diganti sendiri
            svc_rak.ganti_kode(self.admin, "C-1-1", "X")
        # lewat halaman Rak
        self.client.force_login(self.admin)
        r = self.client.post(reverse("master:rak"), {"aksi": "ganti_kode", "kode": "C", "baru": "tk4"}, follow=True)
        self.assertContains(r, "Kode C diganti jadi TK4: 3 kotak (mis. C-1-1 jadi TK4-1-1)")
        self.assertFalse(Rak.objects.filter(induk="C").exists())
        self.assertEqual(set(Rak.objects.filter(induk="TK4").values_list("kode", flat=True)), {"TK4-1-1", "TK4-1-2", "TK4-2-1"})
        gab = Rak.objects.get(kode="TK4-2-1")
        self.assertEqual((gab.lebar, gab.ruang_id, gab.tempat_id, gab.nama), (2, r1.id, self.ga.id, "Rak C"))
        self.assertEqual(VarianInfo.objects.get(pk=self.kecil.pk).rak_id, "TK4-1-1")
        self.assertEqual(OpnameRak.objects.get(baris__opname__tiket=t).rak_id, "TK4-1-1")
        self.assertEqual(Tiket.objects.get(pk=t.pk).saring["rak"], ["TK4-1-1", "GA-2"])
        self.assertEqual(Ruang.objects.get(pk=r1.pk).denah["blok"][0]["id"], "TK4")
        self.assertTrue(Log.objects.filter(kolom="kode", lama="C", baru="TK4").exists())
        # rak tunggal
        svc_rak.ganti_kode(self.admin, "GA-2", "GA-02")
        self.assertEqual(Rak.objects.get(kode="GA-02").tempat_id, self.ga.id)
        self.assertFalse(Rak.objects.filter(kode="GA-2").exists())

    def test_ubah_ukuran_ganti_kode_ruangan_tetap(self):
        from master.layanan import rak as svc_rak
        r1 = svc_rak.tambah_ruang(self.admin, self.ga, "Ruangan 1")
        for b in (1, 2):
            Rak.objects.create(kode=f"K-{b}", nama="Rak K", tempat=self.ga, induk="K", baris=b, kolom=1, ruang=r1)
        svc_rak.ubah_ukuran(self.admin, induk="K", baris=2, kolom=2)
        self.assertEqual(set(Rak.objects.filter(induk="K").values_list("kode", "ruang_id")),
                         {("K-1-1", r1.id), ("K-2-1", r1.id), ("K-1-2", r1.id), ("K-2-2", r1.id)})

    def test_kode_pendek_karyawan(self):
        """17 Nov 2026: karyawan melihat kode tanpa awalan lokasi (GST-KC1-1-2 -> KC1-1-2), bisa diganti pemilik."""
        from master.layanan import rak as svc_rak
        svc_rak.buat(self.admin, induk="GST-KC1", nama="Rak KC1", baris=2, kolom=2, tempat=self.ga)
        r = Rak.objects.get(kode="GST-KC1-1-2")
        self.assertEqual(svc_rak.kode_pendek(r), "KC1-1-2")
        self.assertEqual(svc_rak.label(r), "Rak KC1 · baris 1 · kolom 2")
        self.assertEqual(svc_rak.kode_pendek(Rak.objects.get(kode="GA-1")), "1")
        Rak.objects.create(kode="TK1", nama="TK1", tempat=self.ga)
        self.assertEqual(svc_rak.kode_pendek(Rak.objects.get(kode="TK1")), "TK1")
        self.client.force_login(self.admin)
        url = reverse("master:rak") + f"?lokasi={self.ga.id}"
        kode_grup = list(Rak.objects.filter(induk="GST-KC1").values_list("kode", flat=True))
        # kode karyawan bentrok dengan kode pendek rak lain di lokasi yang sama -> ditolak
        r = self.client.post(url, {"aksi": "simpan_grup", "kode": "GST-KC1", "kode_grup": kode_grup, "tempat": "__tetap",
                                   "pic": "__tetap", "nama": "Rak KC1", "kode_karyawan": "tk1"}, follow=True)
        self.assertContains(r, "Kode karyawan TK1 sudah dipakai")
        self.client.post(url, {"aksi": "simpan_grup", "kode": "GST-KC1", "kode_grup": kode_grup, "tempat": "__tetap",
                               "pic": "__tetap", "nama": "Rak KC1", "kode_karyawan": "b2"})
        self.assertEqual(svc_rak.kode_pendek(Rak.objects.get(kode="GST-KC1-2-1")), "B2-2-1")
        self.assertEqual(Rak.objects.get(kode="GST-KC1-1-1").pic_id, None)
        # tablet: pilihan rak menampilkan kode pendek, nilai tetap kode lengkap
        t = self._tugas()
        self.client.force_login(self.gudang)
        r = self.client.get(reverse("gudang:tiket_hitung", args=[t.id]))
        self.assertContains(r, 'value="GST-KC1-2-1"'); self.assertContains(r, 'data-pendek="B2-2-1"')
        self.assertContains(r, ">Rak B2-2-1")

    def test_ajukan_tugas(self):
        """21 Nov 2026: karyawan mengajukan tugas; baru bisa dikerjakan setelah pemilik menerima."""
        from datetime import timedelta
        from master.layanan import tiket as svc_tiket
        from master.models import Tiket
        self.client.force_login(self.gudang)
        r = self.client.get(reverse("gudang:tiket"))
        self.assertContains(r, "Ajukan tugas")
        r = self.client.post(reverse("gudang:ajukan"), {"jenis": "hitung", "lokasi": self.ga.id, "rak": ["GA-1"], "alasan": ""}, follow=True)
        self.assertContains(r, "Tulis alasannya")
        self.client.post(reverse("gudang:ajukan"), {"jenis": "hitung", "lokasi": self.ga.id, "rak": ["GA-1"], "alasan": "stok palu kelihatan kurang"})
        t = Tiket.objects.get(status="diajukan")
        self.assertEqual((t.untuk_id, t.jenis, t.saring["rak"], t.saring["inisiatif"]), (self.gudang.id, "hitung", ["GA-1"], True))
        self.assertFalse(t.bisa_diisi)
        r = self.client.get(reverse("gudang:tiket"))
        self.assertContains(r, "menunggu jawaban pemilik"); self.assertContains(r, "stok palu kelihatan kurang")
        self.assertNotEqual(self.client.get(reverse("gudang:tiket_hitung", args=[t.id])).status_code, 500)
        # pemilik: muncul di ACC HP, lalu diterima dari master
        from master.layanan import acc_hp
        self.assertIn(f"tugas:{t.id}", [x["kunci"] for x in acc_hp.daftar(self.admin)])
        self.client.force_login(self.admin)
        url = reverse("master:tiket_detail", args=[t.id])
        self.assertContains(self.client.get(url), "Pengajuan dari")
        batas = (timezone.localtime() + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M")
        self.client.post(url, {"aksi": "terima", "batas": batas})
        t.refresh_from_db()
        self.assertEqual(t.status, "terbuka"); self.assertTrue(t.bisa_diisi)
        # pengajuan lain ditolak
        t2 = svc_tiket.ajukan(self.gudang, jenis="lokasi", lokasi=self.ga.id, alasan="rak GA berantakan")
        svc_tiket.tolak(self.admin, t2, "nanti saja", hak=SEMUA_HAK)
        t2.refresh_from_db(); self.assertEqual(t2.status, "ditolak")

    def test_urutkan_ruangan(self):
        """30 Nov 2026: ruangan bisa dinaikkan / diturunkan di menu Rak."""
        from master.models import Ruang
        a, b, c = (Ruang.objects.create(lokasi=self.ga, nama=n, urutan=i) for i, n in enumerate("ABC"))
        self.client.force_login(self.admin)
        self.client.post(reverse("master:rak") + f"?lokasi={self.ga.id}", {"aksi": "ruang_geser", "id": c.id, "arah": "naik"})
        self.assertEqual(list(Ruang.objects.filter(lokasi=self.ga).order_by("urutan").values_list("nama", flat=True)),
                         ["A", "C", "B"])
        self.client.post(reverse("master:rak"), {"aksi": "ruang_geser", "id": a.id, "arah": "naik"})   # sudah paling atas
        self.assertEqual(Ruang.objects.get(pk=a.pk).urutan, 0)

    def test_pindah_isi_cell_ke_lokasi_lain_ikut_stok(self):
        """30 Nov 2026: centang isi cell gudang -> cell di toko (display): rak dan stok ikut pindah."""
        from datetime import timedelta
        from master.layanan import lokasi, tiket as svc_tiket
        from master.models import TiketBaris
        Rak.objects.create(kode="TD-1", nama="TD-1", tempat=self.toko)
        t = svc_tiket.buka(self.admin, untuk=self.gudang, tujuan="Turunkan ke display", jenis="lokasi", hak=SEMUA_HAK,
                           batas=timezone.now() + timedelta(hours=1))
        self.client.force_login(self.gudang)
        url = reverse("gudang:tiket_isi", args=[t.id])
        r = self.client.get(url + "?asal=GA-1")
        self.assertContains(r, f'name="jumlah_{self.kecil.id}"'); self.assertContains(r, 'data-tempat-id=')
        # Kosong = semua stok di gudang A (7, tidak ditampilkan ke karyawan).
        self.client.post(url, {"aksi": "rak_banyak", "rak_dari": "GA-1", "rak": "TD-1", "varian": [self.kecil.id],
                               f"jumlah_{self.kecil.id}": ""})
        p = TiketBaris.objects.get(tiket=t, jenis="pindah")
        self.assertEqual((p.dari_id, p.ke_id, p.jumlah), (self.ga.id, self.toko.id, 7))
        # Diulang dengan jumlah: baris yang sama diganti, tidak dobel.
        self.client.post(url, {"aksi": "rak_banyak", "rak_dari": "GA-1", "rak": "TD-1", "varian": [self.kecil.id],
                               f"jumlah_{self.kecil.id}": "5"})
        self.assertEqual(list(TiketBaris.objects.filter(tiket=t, jenis="pindah").values_list("jumlah", flat=True)), [5])
        svc_tiket.kirim(self.gudang, t, "")
        t.refresh_from_db()
        svc_tiket.terapkan(self.admin, t, {"pilih": [str(b.id) for b in t.baris.all()]}, hak=SEMUA_HAK)
        self.kecil.refresh_from_db()
        self.assertEqual((self.kecil.rak_id, lokasi.stok_di(self.kecil, self.toko), lokasi.stok_di(self.kecil, self.ga)),
                         ("TD-1", 8, 2))

    def test_pindah_isi_cell(self):
        """21 Nov 2026: karyawan pindahkan isi satu cell / hasil cari yang dicentang; ACC pemilik menerapkan."""
        from master.layanan import tiket as svc_tiket
        from master.models import Tiket, TiketBaris, VarianRak
        Rak.objects.create(kode="GA-9", nama="GA-9", tempat=self.ga)
        VarianInfo.objects.filter(pk=self.kecil.pk).update(rak_id="GA-1")
        from datetime import timedelta
        besar = self.info("Palu", "Besar")
        self.besar = besar
        VarianRak.objects.create(varian=besar, rak_id="GA-1")                  # besar: utama GA-2, tambahan GA-1
        VarianInfo.objects.filter(pk=besar.pk).update(rak_id="GA-2")
        t = svc_tiket.buka(self.admin, untuk=self.gudang, tujuan="Rapikan rak", jenis="lokasi", hak=SEMUA_HAK,
                           batas=timezone.now() + timedelta(hours=1))
        self.assertEqual({v.pk for v in svc_tiket.isi_cell("GA-1")}, {self.kecil.pk, besar.pk})
        self.client.force_login(self.gudang)
        url = reverse("gudang:tiket_isi", args=[t.id])
        r = self.client.get(url + "?asal=GA-1")
        self.assertContains(r, 'name="varian" value="%d" checked' % self.kecil.pk)
        self.client.post(url, {"aksi": "rak_banyak", "rak_dari": "GA-1", "rak": "GA-9", "varian": [self.kecil.pk, self.besar.pk]})
        self.client.post(url, {"aksi": "rak_banyak", "rak_dari": "GA-1", "rak": "GA-2", "varian": [self.kecil.pk]})  # ganti tujuan, tidak dobel
        self.assertEqual(TiketBaris.objects.filter(tiket=t).count(), 2)
        svc_tiket.kirim(self.gudang, t, "")
        t.refresh_from_db()
        svc_tiket.terapkan(self.admin, t, {"pilih": [str(b.id) for b in t.baris.all()]}, hak=SEMUA_HAK)
        self.kecil.refresh_from_db(); self.besar.refresh_from_db()
        self.assertEqual(self.kecil.rak_id, "GA-2")                             # rak utama pindah
        self.assertEqual(self.besar.rak_id, "GA-2")                             # rak utama tetap
        self.assertEqual(list(VarianRak.objects.filter(varian=self.besar).values_list("rak_id", flat=True)), ["GA-9"])

    def test_tukar_isi_cell(self):
        """23 Nov 2026: tukar isi dua cell sekaligus; barang yang ada di kedua cell tidak diusulkan."""
        from datetime import timedelta
        from master.layanan import tiket as svc_tiket
        from master.models import TiketBaris, VarianRak
        Rak.objects.create(kode="GA-9", nama="GA-9", tempat=self.ga)
        VarianInfo.objects.filter(pk=self.kecil.pk).update(rak_id="GA-1")
        besar = self.info("Palu", "Besar")                                     # utama GA-2 + tambahan GA-1
        VarianInfo.objects.filter(pk=besar.pk).update(rak_id="GA-2")
        VarianRak.objects.create(varian=besar, rak_id="GA-1")
        sedang = self.info("Kikir")                                             # utama GA-2 + tambahan GA-9
        VarianInfo.objects.filter(pk=sedang.pk).update(rak_id="GA-2")
        VarianRak.objects.create(varian=sedang, rak_id="GA-9")
        t = svc_tiket.buka(self.admin, untuk=self.gudang, tujuan="Rapikan rak", jenis="lokasi", hak=SEMUA_HAK,
                           batas=timezone.now() + timedelta(hours=1))
        self.client.force_login(self.gudang)
        url = reverse("gudang:tiket_isi", args=[t.id])
        self.assertContains(self.client.get(url + "?asal=GA-1"), 'value="tukar_cell"')
        r = self.client.post(url, {"aksi": "tukar_cell", "rak_dari": "GA-1", "rak": "GA-1"}, follow=True)
        self.assertContains(r, "Pilih cell yang berbeda")
        r = self.client.post(url, {"aksi": "tukar_cell", "rak_dari": "GA-1", "rak": "GA-2"}, follow=True)
        self.assertContains(r, "2 barang masuk usulan tukar cell. 1 barang ada di kedua cell")
        self.assertFalse(TiketBaris.objects.filter(tiket=t, varian=besar).exists())
        # Salah tujuan: centang semua usulan, ganti tujuan sekaligus, lalu kembalikan.
        ids = list(TiketBaris.objects.filter(tiket=t).values_list("pk", flat=True))
        r = self.client.get(url)
        self.assertContains(r, "Pilih semua usulan ganti rak"); self.assertContains(r, 'value="ganti_tujuan"')
        r = self.client.post(url, {"aksi": "ganti_tujuan", "baris": ids, "rak": "GA-9"}, follow=True)
        self.assertContains(r, "Tujuan 2 usulan diganti")
        self.assertEqual(set(TiketBaris.objects.filter(tiket=t).values_list("rak_id", flat=True)), {"GA-9"})
        r = self.client.post(url, {"aksi": "ganti_tujuan", "baris": ids, "rak": "GA-1"}, follow=True)
        self.assertContains(r, "cell asalnya sama dengan tujuan baru")
        for b in TiketBaris.objects.filter(tiket=t):
            svc_tiket.ganti_tujuan(self.gudang, t, baris_ids=[b.id], rak="GA-2" if b.rak_dari_id == "GA-1" else "GA-1")
        svc_tiket.kirim(self.gudang, t, "")
        t.refresh_from_db()
        svc_tiket.terapkan(self.admin, t, {"pilih": [str(b.id) for b in t.baris.all()]}, hak=SEMUA_HAK)
        for v in (self.kecil, besar, sedang):
            v.refresh_from_db()
        self.assertEqual((self.kecil.rak_id, besar.rak_id, sedang.rak_id), ("GA-2", "GA-2", "GA-1"))
        self.assertEqual(list(VarianRak.objects.filter(varian=besar).values_list("rak_id", flat=True)), ["GA-1"])
        self.assertEqual(list(VarianRak.objects.filter(varian=sedang).values_list("rak_id", flat=True)), ["GA-9"])

    def test_ganti_lokasi_dan_atur_rak_hitungan(self):
        """17 Nov 2026: tugas salah lokasi dipindah oleh pemilik; hitungan diatur raknya tanpa karyawan."""
        from master.layanan import opname
        from master.models import Opname, OpnameRak
        t = self._tugas()                                              # lokasi Gudang A
        self._kirim(t, [{"kunci": "1", "varian": self.kecil.id, "rak": "GA-1", "jumlah": "4"},
                        {"kunci": "2", "varian": self.kecil.id, "rak": "GA-2", "jumlah": "2"}])
        opname.kirim_tugas(self.gudang, t)
        op = Opname.objects.get(tiket=t)
        b = op.baris.get()
        self.assertEqual((b.hitung, b.stok_saat_hitung), (6, 7))
        Rak.objects.create(kode="TK-9", nama="TK-9", tempat=self.toko)
        self.client.force_login(self.admin)
        url = reverse("master:opname_detail", args=[op.id])
        r = self.client.get(url)
        self.assertContains(r, 'value="ganti_lokasi"'); self.assertContains(r, 'value="atur_rak"')
        r = self.client.post(url, {"aksi": "ganti_lokasi", "lokasi": self.toko.id}, follow=True)
        self.assertContains(r, "2 hitungan jadi")
        op.refresh_from_db(); b.refresh_from_db(); t.refresh_from_db()
        self.assertEqual((op.lokasi_id, t.saring["lokasi"], b.hitung, b.stok_saat_hitung), (self.toko.id, self.toko.id, 6, 3))
        self.assertEqual(list(b.per_rak.values_list("rak_id", "jumlah")), [(None, 6)])     # digabung jadi "tanpa rak"
        r = self.client.post(url, {"aksi": "atur_rak", "rak": "GA-1", "pilih": [b.id]}, follow=True)
        self.assertContains(r, "Pilih rak tujuan di lokasi tugas ini")                    # rak lokasi lain ditolak
        self.client.post(url, {"aksi": "atur_rak", "rak": "TK-9", "pilih": [b.id]})
        self.assertEqual(list(OpnameRak.objects.filter(baris=b).values_list("rak_id", "jumlah")), [("TK-9", 6)])
        b.refresh_from_db(); self.assertEqual(b.hitung, 6)

    def test_ganti_lokasi_sebagian_barang_dipisah(self):
        """12 Des 2026: barang yang dicentang saja pindah lokasi -> opname + tugas baru; sisanya tetap."""
        from master.layanan import opname
        from master.models import Opname, Tiket
        besar = self.info("Palu", "Besar")                                  # total 10, semua di toko
        t = self._tugas()                                                   # lokasi Gudang A
        self._kirim(t, [{"kunci": "1", "varian": self.kecil.id, "rak": "GA-1", "jumlah": "6"},
                        {"kunci": "2", "varian": besar.id, "rak": "GA-2", "jumlah": "4"}])
        opname.kirim_tugas(self.gudang, t)
        op = Opname.objects.get(tiket=t)
        bk, bb = op.baris.get(varian=self.kecil), op.baris.get(varian=besar)
        self.assertEqual((bk.stok_saat_hitung, bb.stok_saat_hitung), (7, 0))
        self.client.force_login(self.admin)
        url = reverse("master:opname_detail", args=[op.id])
        self.assertContains(self.client.get(url), 'id="form-ganti-lokasi"')
        r = self.client.post(url, {"aksi": "ganti_lokasi", "lokasi": self.toko.id, "pilih": [bb.id]}, follow=True)
        op2 = Opname.objects.exclude(pk=op.pk).get()
        self.assertRedirects(r, reverse("master:opname_detail", args=[op2.id]))
        self.assertContains(r, f"1 barang dipisah dari opname #{op.id}")
        op.refresh_from_db(); t.refresh_from_db()
        self.assertEqual((op.lokasi_id, t.saring["lokasi"], list(op.baris.values_list("pk", flat=True))), (self.ga.id, self.ga.id, [bk.id]))
        t2 = op2.tiket
        self.assertEqual((op2.status, op2.lokasi_id, op2.dibuat_oleh, t2.status, t2.untuk_id, t2.saring["lokasi"]),
                         ("diajukan", self.toko.id, op.dibuat_oleh, "dikirim", self.gudang.id, self.toko.id))
        self.assertIn(f"dipisah dari tugas #{t.id}", t2.tujuan)
        bb.refresh_from_db()
        self.assertEqual((bb.opname_id, bb.hitung, bb.stok_saat_hitung), (op2.id, 4, 10))     # pembanding dari toko
        self.assertEqual(list(bb.per_rak.values_list("rak_id", "jumlah")), [(None, 4)])       # rak gudang dilepas
        bk.refresh_from_db()
        self.assertEqual(list(bk.per_rak.values_list("rak_id", "jumlah")), [("GA-1", 6)])     # yang tinggal tidak disentuh
        # Keduanya bisa di-ACC sendiri-sendiri.
        opname.acc(self.admin, op2, [bb.id], hak=SEMUA_HAK)
        opname.acc(self.admin, op, [bk.id], hak=SEMUA_HAK)
        self.assertEqual(Tiket.objects.filter(pk__in=[t.id, t2.id], status="selesai").count(), 2)
        # Semua dicentang = seluruh tugas pindah (tidak dipisah).
        t3 = self._tugas()
        self._kirim(t3, [{"kunci": "1", "varian": self.kecil.id, "rak": "GA-1", "jumlah": "6"}])
        opname.kirim_tugas(self.gudang, t3)
        op3 = Opname.objects.get(tiket=t3)
        n, tujuan = opname.ganti_lokasi(self.admin, op3, self.toko, hak=SEMUA_HAK, baris_ids=[op3.baris.get().id])
        self.assertEqual((tujuan.pk, Opname.objects.count()), (op3.pk, 3))

    def test_cetak_rak(self):
        """17 Nov 2026: peta rak / label cell / kartu barang memakai kode pendek, tanpa stok/harga."""
        from master.layanan import rak as svc_rak
        svc_rak.buat(self.admin, induk="GST-KC1", nama="Rak KC1", baris=2, kolom=2, tempat=self.ga)
        VarianInfo.objects.filter(pk=self.kecil.pk).update(rak_id="GST-KC1-2-1", modal_rata=987111)
        self.client.force_login(self.admin)
        url = reverse("master:rak_cetak") + f"?lokasi={self.ga.id}&rak=GST-KC1"
        r = self.client.get(url + "&jenis=peta")
        self.assertContains(r, '<span class="besar">KC1</span>'); self.assertContains(r, "KC1-2-1"); self.assertContains(r, "Palu / Kecil")
        self.assertNotContains(r, "GST-KC1-2-1"); self.assertNotContains(r, "987")
        r = self.client.get(url + "&jenis=label")
        self.assertContains(r, '<span class="kode">KC1-', count=4)
        r = self.client.get(url + "&jenis=kartu")
        self.assertContains(r, '<div class="nama">Palu / Kecil</div>', count=1); self.assertContains(r, "<b>KC1-2-1</b>")
        r = self.client.get(reverse("master:rak_cetak") + f"?lokasi={self.ga.id}")
        self.assertContains(r, 'class="peta-kepala"', count=3)                 # GA-1, GA-2, KC1
        self.client.force_login(self.gudang)
        self.assertNotEqual(self.client.get(url).status_code, 200)              # karyawan gudang tidak boleh

    def test_panel_tambah_rak(self):
        """17 Nov 2026: satu panel Tambah rak/area; kode dobel ditolak, Ctrl+Enter kembali ke panel."""
        self.client.force_login(self.admin)
        url = reverse("master:rak")
        r = self.client.get(url + f"?lokasi={self.ga.id}")
        self.assertContains(r, 'id="laci-tambah"')
        self.assertContains(r, 'data-buka-laci="laci-tambah"')
        r = self.client.post(url, {"aksi": "simpan", "baru": "1", "kode": "GA-1", "nama": "Timpa", "tempat": self.ga.id, "jenis": "lantai"}, follow=True)
        self.assertContains(r, "Kode GA-1 sudah dipakai")
        self.assertEqual(Rak.objects.get(kode="GA-1").nama, "GA-1")              # tidak tertimpa
        r = self.client.post(url, {"aksi": "simpan", "baru": "1", "lanjut": "1", "kode": "GA-KIRI", "nama": "Keramik kiri",
                                   "tempat": self.ga.id, "jenis": "lantai"})
        self.assertEqual(Rak.objects.get(kode="GA-KIRI").jenis, "lantai")
        self.assertIn("tambah=laci-tambah", r["Location"]); self.assertIn("isi_jenis_tambah=lantai", r["Location"])
        r = self.client.post(url, {"aksi": "grid", "baru": "1", "lanjut": "1", "kode": "M", "baris": "2", "kolom": "2",
                                   "nama": "Rak M", "tempat": self.ga.id})
        self.assertEqual(Rak.objects.filter(induk="M").count(), 4)
        self.assertIn("isi_jenis_tambah=grid", r["Location"]); self.assertIn("isi_kolom=2", r["Location"])

    def test_ruangan_dan_area(self):
        from master.layanan import rak as svc_rak
        from master.models import Ruang
        self.client.force_login(self.admin)
        url = reverse("master:rak") + f"?lokasi={self.ga.id}"
        self.client.post(url, {"aksi": "ruang_tambah", "tempat": self.ga.id, "nama": "Ruangan 1"})
        self.client.post(url, {"aksi": "ruang_tambah", "tempat": self.ga.id, "nama": "Ruang keramik"})
        r = self.client.post(url, {"aksi": "ruang_tambah", "tempat": self.ga.id, "nama": "ruangan 1"}, follow=True)
        self.assertContains(r, "sudah ada")
        r1, rk = Ruang.objects.get(nama="Ruangan 1"), Ruang.objects.get(nama="Ruang keramik")
        # rak baris x kolom langsung masuk ruangan; area lantai & sementara lewat form satu rak
        self.client.post(url, {"aksi": "grid", "kode": "A", "baris": "2", "kolom": "2", "nama": "Rak A",
                               "tempat": self.ga.id, "ruang": r1.id})
        self.client.post(url, {"aksi": "simpan", "kode": "RK-KIRI", "nama": "Keramik sisi kiri", "jenis": "lantai",
                               "tempat": self.ga.id, "ruang": rk.id})
        self.client.post(url, {"aksi": "simpan", "kode": "R1-TEMP", "nama": "Barang baru", "jenis": "sementara",
                               "tempat": self.ga.id, "ruang": r1.id})
        self.assertEqual(set(Rak.objects.filter(ruang=r1).values_list("kode", flat=True)),
                         {"A-1-1", "A-1-2", "A-2-1", "A-2-2", "R1-TEMP"})
        area = Rak.objects.get(kode="RK-KIRI")
        self.assertEqual((area.jenis, area.ruang), ("lantai", rk))
        self.assertEqual(svc_rak.label_lengkap(area), "Ruang keramik · Keramik sisi kiri")
        self.assertEqual(svc_rak.label_lengkap(Rak.objects.get(kode="A-2-1")), "Ruangan 1 · Rak A · baris 2 · kolom 1")
        r = self.client.get(url)
        self.assertContains(r, "<summary><span>Ruangan 1</span>")         # daftar kiri per ruangan (16 Nov 2026)
        self.assertContains(r, 'data-panel="A"')                           # panel kanan rak berkotak
        self.assertContains(r, 'data-panel="RK-KIRI"')
        self.assertContains(r, "Area sementara")
        # ruangan lokasi lain tidak bisa dipakai
        self.client.post(url, {"aksi": "simpan", "kode": "GA-1", "nama": "GA-1", "tempat": self.toko.id, "ruang": r1.id})
        self.assertIsNone(Rak.objects.get(kode="GA-1").ruang)
        # hapus ruangan: raknya tetap ada
        self.client.post(url, {"aksi": "ruang_hapus", "id": r1.id})
        self.assertTrue(Rak.objects.filter(kode="A-1-1", ruang__isnull=True).exists())

    def test_gabung_dan_pisah_kotak(self):
        from master.layanan import rak as svc_rak
        svc_rak.buat(self.admin, induk="B", nama="Rak B", baris=3, kolom=3, tempat=self.ga)
        VarianInfo.objects.filter(pk=self.kecil.pk).update(rak_id="B-1-2")
        # barang di kotak yang akan hilang: ditolak
        with self.assertRaises(Tolak):
            svc_rak.gabung(self.admin, ["B-1-1", "B-1-2"])
        with self.assertRaises(Tolak):                                # bukan persegi panjang
            svc_rak.gabung(self.admin, ["B-2-1", "B-3-2"])
        self.client.force_login(self.admin)
        r = self.client.post(reverse("master:rak") + f"?lokasi={self.ga.id}",
                             {"aksi": "gabung", "kode": "B", "kotak": ["B-2-1", "B-2-2", "B-3-1", "B-3-2"]}, follow=True)
        self.assertContains(r, "Kotak digabung jadi B-2-1.")
        b21 = Rak.objects.get(kode="B-2-1")
        self.assertEqual((b21.lebar, b21.tinggi), (2, 2))
        self.assertFalse(Rak.objects.filter(kode__in=["B-2-2", "B-3-1", "B-3-2"]).exists())
        self.assertContains(r, 'grid-row:1 / span 2;grid-column:2 / span 2')     # gambar: baris 3-2, kolom 1-2
        # ubah ukuran tidak membuat ulang sel yang tertutup kotak gabungan
        svc_rak.ubah_ukuran(self.admin, induk="B", baris=3, kolom=3)
        self.assertFalse(Rak.objects.filter(kode="B-3-2").exists())
        with self.assertRaises(Tolak):                                # gabungan melewati ukuran baru
            svc_rak.ubah_ukuran(self.admin, induk="B", baris=2, kolom=3, kurangi=True)
        self.client.post(reverse("master:rak"), {"aksi": "pisah", "kode": "B", "kotak": "B-2-1"})
        self.assertEqual(Rak.objects.filter(induk="B").count(), 9)
        b21.refresh_from_db()
        self.assertEqual((b21.lebar, b21.tinggi), (1, 1))

    def test_denah(self):
        from master.layanan import rak as svc_rak
        from master.models import Ruang
        r1 = svc_rak.tambah_ruang(self.admin, self.ga, "Ruangan 1")
        svc_rak.tambah_ruang(self.admin, self.ga, "Ruangan 2")
        svc_rak.buat(self.admin, induk="C", nama="Rak C", baris=2, kolom=2, tempat=self.ga)
        Rak.objects.filter(induk="C").update(ruang=r1)
        Rak.objects.create(kode="R1-TEMP", nama="Barang baru", tempat=self.ga, ruang=r1, jenis="sementara")
        self.client.force_login(self.admin)
        url = reverse("master:denah", args=[self.ga.id])
        # Denah digabung ke halaman Rak (19 Des 2026): alamat lama diarahkan, data semua ruangan ikut di halaman Rak.
        rak_url = f"{reverse('master:rak')}?lokasi={self.ga.id}"
        self.assertRedirects(self.client.get(url), rak_url, fetch_redirect_response=False)
        halaman = self.client.get(rak_url)
        self.assertContains(halaman, 'id="data-denah"')
        self.assertContains(halaman, "Letak ruangan")
        self.assertContains(halaman, "Ubah denah")
        self.assertNotContains(halaman, "Susun denah")
        r = self.client.post(url, json.dumps({"ruang": [{"id": r1.id, "x": 0, "y": 0, "w": 10, "h": 8}]}),
                             content_type="application/json")
        self.assertEqual(r.json(), {"ok": True})
        r1.refresh_from_db()
        self.assertEqual((r1.x, r1.y, r1.w, r1.h), (0, 0, 10, 8))
        r = self.client.post(url, json.dumps({"ruang": [{"id": r1.id, "x": 20, "y": 0, "w": 10, "h": 8}]}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 409)                                  # keluar batas
        url_r = url + f"?ruang={r1.id}"
        self.assertRedirects(self.client.get(url_r), rak_url + f"&ruang={r1.id}", fetch_redirect_response=False)
        r = self.client.post(url_r, json.dumps({"blok": [
            {"t": "rak", "id": "C", "x": 0, "y": 2, "w": 2, "h": 6}, {"t": "area", "id": "R1-TEMP", "x": 10, "y": 2, "w": 3, "h": 3},
            {"t": "pintu", "id": "", "x": 6, "y": 15, "w": 3, "h": 1},
            {"t": "tanda", "id": "", "nama": "  Meja   kasir ", "x": 12, "y": 10, "w": 3, "h": 2},
            {"t": "tanda", "id": "", "nama": "Tangga", "x": 14, "y": 0, "w": 2, "h": 4}]}), content_type="application/json")
        self.assertEqual(r.json(), {"ok": True})
        blok = Ruang.objects.get(pk=r1.pk).denah["blok"]
        self.assertEqual(len(blok), 5)
        self.assertEqual([b["nama"] for b in blok if b["t"] == "tanda"], ["Meja kasir", "Tangga"])
        import re
        self.kecil.rak = Rak.objects.filter(induk="C").order_by("kode").first()
        self.kecil.save(update_fields=["rak"])
        isi = self.client.get(rak_url).content.decode()
        data = json.loads(re.search(r'<script id="data-denah" type="application/json">(.*?)</script>', isi, re.S).group(1))
        ru1 = next(r for r in data["ruang"] if r["id"] == r1.id)
        self.assertEqual(len(ru1["blok"]), 5)
        self.assertEqual([(b["t"], b["id"], b["n"]) for b in ru1["isi"]], [("area", "R1-TEMP", 0), ("rak", "C", 1)])
        self.assertEqual(data["ukuran_ruang"], [16, 16])
        r = self.client.post(url_r, json.dumps({"blok": [{"t": "tanda", "id": "", "nama": " ", "x": 0, "y": 0, "w": 1, "h": 1}]}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 409)                                  # penanda wajib bernama
        self.assertEqual(len(Ruang.objects.get(pk=r1.pk).denah["blok"]), 5)
        r = self.client.post(url_r, json.dumps({"blok": [{"t": "rak", "id": "GA-1", "x": 0, "y": 0, "w": 1, "h": 1}]}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 409)                                  # rak bukan isi ruangan ini
        # pemilih rak di halaman mana pun membawa data denah
        r = self.client.get(reverse("master:barang"))
        self.assertContains(r, 'id="data-denah-rak"')
        self.assertContains(r, '"Ruangan 1": {"x": 0, "y": 0, "w": 10, "h": 8')

    def test_rak_lokasi_lain_ditolak(self):
        Rak.objects.filter(kode="TK-01").update(tempat=self.toko)
        d = self._kirim(self._tugas(), [{"kunci": "1", "varian": self.kecil.id, "rak": "TK-01", "jumlah": "3"}])
        self.assertIn("lokasi lain", d["gagal"][0]["pesan"])

    def test_acc_memindah_rak(self):
        from master.layanan import opname
        from master.layanan.lokasi import rincian
        from master.models import VarianRak
        Rak.objects.create(kode="GA-9", nama="GA-9", tempat=self.ga)
        VarianRak.objects.create(varian=self.kecil, rak_id="GA-2")          # rak tambahan lama, tidak ditemukan lagi
        VarianRak.objects.create(varian=self.kecil, rak_id="TK-01")         # di lokasi lain: tidak disentuh
        t = self._tugas()
        self._kirim(t, [{"kunci": "1", "varian": self.kecil.id, "rak": "GA-9", "jumlah": "6"},
                        {"kunci": "2", "varian": self.kecil.id, "rak": "", "jumlah": "1"}])
        op = opname.kirim_tugas(self.gudang, t, dihitung_oleh="Andi")
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:opname_detail", args=[op.id]))
        self.assertContains(r, "Posisi rak ikut diperbarui saat ACC")
        self.assertContains(r, "GA-9</b> <span")
        opname.acc(self.admin, op, [b.id for b in op.baris.all()], hak=SEMUA_HAK)
        self.kecil.refresh_from_db()
        self.assertEqual(rincian(self.kecil)[self.ga.id], 7)                 # 6 + 1 = 7, tidak ada selisih
        self.assertEqual(self.kecil.rak_id, "GA-9")                          # GA-1 kosong -> pindah
        self.assertEqual(set(VarianRak.objects.filter(varian=self.kecil).values_list("rak_id", flat=True)), {"TK-01"})

    def test_rak_utama_tetap_kalau_masih_ada(self):
        from master.layanan import opname
        from master.models import VarianRak
        t = self._tugas()
        self._kirim(t, [{"kunci": "1", "varian": self.kecil.id, "rak": "GA-1", "jumlah": "2"},
                        {"kunci": "2", "varian": self.kecil.id, "rak": "GA-2", "jumlah": "5"}])
        op = opname.kirim_tugas(self.gudang, t, dihitung_oleh="Andi")
        opname.acc(self.admin, op, [b.id for b in op.baris.all()], hak=SEMUA_HAK)
        self.kecil.refresh_from_db()
        self.assertEqual(self.kecil.rak_id, "GA-1")
        self.assertEqual(list(VarianRak.objects.filter(varian=self.kecil).values_list("rak_id", flat=True)), ["GA-2"])

    def test_tanpa_posisi_rak_hanya_dicatat(self):
        from master.layanan import opname
        t = self._tugas(posisi=False)
        self._kirim(t, [{"kunci": "1", "varian": self.kecil.id, "rak": "GA-2", "jumlah": "7"}])
        op = opname.kirim_tugas(self.gudang, t, dihitung_oleh="Andi")
        opname.acc(self.admin, op, [b.id for b in op.baris.all()], hak=SEMUA_HAK)
        self.kecil.refresh_from_db()
        self.assertEqual(self.kecil.rak_id, "GA-1")

    def test_cek_ulang_mengembalikan_tugas_dengan_angkanya(self):
        from master.layanan import opname
        from master.models import Tiket
        t = self._tugas()
        self._kirim(t, [{"kunci": "1", "varian": self.kecil.id, "rak": "GA-1", "jumlah": "3"}])
        op = opname.kirim_tugas(self.gudang, t, dihitung_oleh="Andi")
        self.client.force_login(self.admin)
        r = self.client.post(reverse("master:opname_detail", args=[op.id]),
                             {"aksi": "cek_ulang", "jam": "4", "alasan": "isi raknya juga"}, follow=True)
        self.assertContains(r, f"Tugas #{t.id} dibuka lagi")
        t.refresh_from_db(); op.refresh_from_db()
        self.assertEqual((t.status, op.status), ("terbuka", "draf"))
        self.assertTrue(t.bisa_diisi)
        # karyawan melihat catatan + angka lamanya, menambah rak lain, lalu kirim lagi
        self.client.force_login(self.gudang)
        r = self.client.get(reverse("gudang:tiket_hitung", args=[t.id]))
        self.assertContains(r, "Cek ulang: isi raknya juga")
        self.assertContains(r, '"jumlah": 3')
        self._kirim(t, [{"kunci": "2", "varian": self.kecil.id, "rak": "GA-2", "jumlah": "4"}])
        op2 = opname.kirim_tugas(self.gudang, t, dihitung_oleh="Andi")
        self.assertEqual(op2.pk, op.pk)
        self.assertEqual(op2.baris.get().hitung, 7)
        self.assertEqual(op2.baris.get().stok_saat_hitung, 7)       # patokan stok tetap dari hitungan pertama
        # yang sudah diputuskan tidak bisa dikembalikan
        opname.acc(self.admin, op2, [b.id for b in op2.baris.all()], hak=SEMUA_HAK)
        with self.assertRaises(Tolak):
            opname.kembalikan_tugas(self.admin, op2, hak=SEMUA_HAK)

    def test_form_tugas_menyimpan_pilihan_posisi(self):
        from master.models import Tiket
        self.client.force_login(self.admin)
        r = self.client.get(reverse("master:tiket_baru"))
        self.assertContains(r, "Perbarui posisi rak barang")
