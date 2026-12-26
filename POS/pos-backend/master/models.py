"""Tabel milik modul master.

Tabel POS (item, transactions, dst.) tidak diubah. Data tambahan untuk barang
disimpan di tabel master dan dicocokkan lewat (item_name, variant):

- ItemInfo   : satu baris per nama barang  -> alias
- VarianInfo : satu baris per varian       -> ID tetap, rak, alias tambahan, aktif

`VarianInfo.id` adalah ID tetap barang: tidak berubah walau nama diganti.
"""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class Toko(models.Model):
    """Toko yang dikelola dari master. Tidak dibatasi jumlahnya.

    `stok_di_kasir`: stok toko ini adalah stok di tabel kasir (item.in_stock).
    POS sekarang hanya mengenal satu toko, jadi paling banyak satu toko yang
    bertanda ini. Toko lain dicatat (PO, faktur, opname, transfer) tanpa stok
    sistem, sampai toko itu punya kasir sendiri.
    """
    kode = models.CharField(max_length=10, unique=True)
    nama = models.CharField(max_length=100)
    atas_nama = models.CharField(max_length=150, blank=True, default="")
    alamat = models.TextField(blank=True, default="")
    telepon = models.CharField(max_length=50, blank=True, default="")
    pkp = models.BooleanField(default=False)
    pkp_mulai = models.DateField(null=True, blank=True)
    stok_di_kasir = models.BooleanField(default=False)
    aktif = models.BooleanField(default=True)
    urutan = models.IntegerField(default=0)
    # Toko titipan (konsinyasi): barangnya dijual kasir toko lain (`titip_di`), tapi nota,
    # laporan, dan setorannya terpisah. Kosong = toko biasa.
    titip_di = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="titipan")
    # Warna penanda toko di master dan HP (cegah salah input toko). Kosong = warna bawaan menurut urutan.
    warna = models.CharField(max_length=7, blank=True, default="")
    # Kas: uang minimal yang ditinggal di laci saat tutup kas (keperluan pagi, mis. bensin).
    kas_sisa_minimal = models.IntegerField(default=400000)
    # Tablet kasir boleh melihat angka modal/sisa laci (toko yang dipegang karyawan). Bawaan: tidak.
    kas_tampil_kasir = models.BooleanField(default=False)

    WARNA_BAWAAN = ["#2F5D8A", "#A8461F", "#2E7D4F", "#6B4FA0", "#B0841C", "#1F7A80"]

    class Meta:
        db_table = "master_toko"
        ordering = ["urutan", "id"]

    def __str__(self):
        return self.nama

    @property
    def warna_tampil(self):
        return self.warna or self.WARNA_BAWAAN[(self.pk or 0) % len(self.WARNA_BAWAAN)]

    def pkp_pada(self, tanggal):
        return bool(self.pkp and (self.pkp_mulai is None or tanggal >= self.pkp_mulai))


class KaryawanLapangan(models.Model):
    """Karyawan tanpa aplikasi (angkat, ambil, antar; keputusan pemilik 9-11 Nov 2026).

    Tidak punya akun, PIN, atau sidik jari. Tercatat lewat penugasan: pelayan mengetuk namanya saat
    menyiapkan barang. Ikut satu PIC (ketua) supaya rekomendasi mendahulukan tim area itu, dan
    pembagiannya terhitung rata.
    """
    nama = models.CharField(max_length=60, unique=True)
    aktif = models.BooleanField(default=True)
    catatan = models.CharField(max_length=200, blank=True, default="")
    dibuat = models.DateTimeField(auto_now_add=True)
    # Ikut PIC siapa (tim). Tim hanya mengatur urutan rekomendasi; tanggung jawab & bonus tetap bersama.
    ketua = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="anak_buah")
    # Sopir (12 Nov 2026): sopir utama direkomendasikan pertama untuk nota antar; kalau tidak ada,
    # karyawan lain yang bisa nyetir.
    bisa_nyetir = models.BooleanField(default=False)
    sopir_utama = models.BooleanField(default=False)

    class Meta:
        db_table = "master_karyawan_lapangan"
        ordering = ["nama"]

    def __str__(self):
        return self.nama


class Lokasi(models.Model):
    """Tempat stok disimpan di toko yang memegang stok kasir.

    Tepat satu lokasi berjenis `toko` (rak/display). Stoknya tidak disimpan,
    tetapi dihitung: total di kasir - jumlah semua gudang. Lokasi berjenis
    `gudang` menyimpan jumlahnya di StokLokasi. Jumlah lokasi tidak dibatasi.
    """
    JENIS = [("toko", "Toko (display)"), ("gudang", "Gudang")]

    kode = models.CharField(max_length=20, unique=True)
    nama = models.CharField(max_length=100)
    jenis = models.CharField(max_length=10, choices=JENIS, default="gudang")
    keterangan = models.CharField(max_length=200, blank=True, default="")
    aktif = models.BooleanField(default=True)
    # Penanggung jawab lokasi (karyawan cewek pemegang tablet, keputusan pemilik 9 Nov 2026): menerima barang
    # datang ke lokasi ini, menjaga rak rapi & berlabel, menjelaskan selisih. Tidak menghitung lokasinya sendiri.
    pic = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="pic_lokasi")
    urutan = models.IntegerField(default=0)
    # Kelompok tampilan (21 Des 2026): gudang yang satu daerah/bersambung dikelompokkan di halaman Gudang & lokasi.
    kelompok = models.CharField(max_length=40, blank=True, default="")

    class Meta:
        db_table = "master_lokasi"
        ordering = ["urutan", "id"]

    def __str__(self):
        return self.nama


class Ruang(models.Model):
    """Ruangan di dalam satu lokasi (14 Nov 2026), mis. "Ruangan 1", "Depan 2", "Ruang keramik".

    Hanya untuk POSISI: stok tetap dihitung per lokasi, jadi memindah barang antar ruangan tidak perlu
    transfer/ACC. x/y/w/h = letak ruangan di denah lokasi (dilihat dari atas); `denah` = susunan rak dan area
    di dalam ruangan (lihat layanan/denah.py).
    """
    lokasi = models.ForeignKey(Lokasi, on_delete=models.CASCADE, related_name="ruang")
    nama = models.CharField(max_length=60)
    urutan = models.IntegerField(default=0)
    x = models.PositiveSmallIntegerField(null=True, blank=True)
    y = models.PositiveSmallIntegerField(null=True, blank=True)
    w = models.PositiveSmallIntegerField(null=True, blank=True)
    h = models.PositiveSmallIntegerField(null=True, blank=True)
    denah = models.JSONField(default=dict, blank=True)
    # PIC ruangan (21 Des 2026): kosong = ikut PIC lokasi. Rak di ruangan ini ikut PIC ini kalau raknya tidak diisi.
    pic = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="pic_ruang")

    class Meta:
        db_table = "master_ruang"
        ordering = ["urutan", "nama"]
        constraints = [models.UniqueConstraint(fields=["lokasi", "nama"], name="ruang_unik_per_lokasi")]

    def __str__(self):
        return self.nama


class RakGanti(models.Model):
    """Jejak ganti kode rak (16 Nov 2026): tablet yang masih memegang kode lama tetap tercatat ke kode baru,
    jadi ganti kode / ubah ukuran tidak perlu menunggu tugas hitung selesai."""
    lama = models.CharField(max_length=20, db_index=True)
    baru = models.CharField(max_length=20)
    waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_rak_ganti"
        ordering = ["-waktu", "-id"]


class Rak(models.Model):
    kode = models.CharField(max_length=20, primary_key=True)
    nama = models.CharField(max_length=100)
    # Lokasi tempat rak ini berada. Kolom `lokasi` (teks) adalah catatan lama, dipertahankan.
    tempat = models.ForeignKey(Lokasi, null=True, blank=True, on_delete=models.SET_NULL, related_name="rak")
    lokasi = models.CharField(max_length=100, blank=True, default="")
    keterangan = models.TextField(blank=True, default="")
    # PIC rak (11 Nov 2026): PIC dibagi per kategori, dan satu lokasi (mis. display) bisa berisi banyak
    # kategori. Kosong = ikut PIC lokasinya (lihat `pic_efektif_id`).
    pic = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="pic_rak")
    # Rak "langsung": barang display yang dibawa pembeli sendiri, tidak masuk daftar Siapkan
    # (kecuali notanya besar, lihat pengaturan siapkan_min_baris).
    langsung = models.BooleanField(default=False)
    # Rak baris x kolom (14 Nov 2026). Satu rak fisik (induk, mis. "A") dipecah jadi kotak-kotak; tiap kotak
    # adalah satu baris tabel ini (kode A-3-2 = rak A, baris 3 dari bawah, kolom 2 dari kiri). Rak bertingkat
    # lama (AT3-1-1, AT3-1-2, ...) = 1 kolom. Kosong semua = rak tunggal tanpa kotak.
    induk = models.CharField(max_length=20, blank=True, default="", db_index=True)
    baris = models.PositiveSmallIntegerField(null=True, blank=True)
    kolom = models.PositiveSmallIntegerField(null=True, blank=True)
    # Ruangan & jenis tempat (14 Nov 2026). "lantai" = area tumpukan (mis. keramik, posisinya berubah-ubah),
    # "sementara" = tempat barang baru yang belum disusun. Kotak rak yang digabung: lebar (kolom) x tinggi (baris),
    # dihitung dari kotak kiri-bawah ini.
    JENIS = [("rak", "Rak"), ("lantai", "Area lantai"), ("sementara", "Area sementara")]
    ruang = models.ForeignKey(Ruang, null=True, blank=True, on_delete=models.SET_NULL, related_name="rak")
    jenis = models.CharField(max_length=10, choices=JENIS, default="rak")
    lebar = models.PositiveSmallIntegerField(default=1)
    tinggi = models.PositiveSmallIntegerField(default=1)
    # Kode yang dilihat karyawan (17 Nov 2026): kosong = otomatis, kode lengkap tanpa awalan lokasi
    # (GST-KC1-1-2 tampil KC1-1-2). Diisi per rak (semua kotak sama), unik per lokasi.
    kode_karyawan = models.CharField(max_length=20, blank=True, default="")
    # Dibuat PIC dari tablet gudang (21 Des 2026), belum dicek pemilik. Langsung bisa dipakai; hanya penanda.
    dari_pic = models.BooleanField(default=False)

    class Meta:
        db_table = "master_rak"
        ordering = ["kode"]

    def __str__(self):
        return f"{self.kode} - {self.nama}"

    @property
    def pic_efektif_id(self):
        """Yang paling dekat dipakai (21 Des 2026): PIC rak, lalu PIC ruangan, lalu PIC lokasi."""
        if self.pic_id:
            return self.pic_id
        if self.ruang_id and self.ruang is not None and self.ruang.pic_id:
            return self.ruang.pic_id
        return self.tempat.pic_id if self.tempat_id and self.tempat else None


class ItemInfo(models.Model):
    item_name = models.CharField(max_length=255, unique=True)
    alias = models.TextField(blank=True, default="")
    # Minimal DP (persen) untuk barang ini; kosong = bawaan di Pengaturan (50%).
    min_dp_persen = models.PositiveSmallIntegerField(null=True, blank=True)
    # Pemilik barang. Kosong = toko yang memegang stok kasir; terisi = barang toko titipan.
    toko = models.ForeignKey(Toko, null=True, blank=True, on_delete=models.PROTECT, related_name="barang_milik")

    class Meta:
        db_table = "master_item_info"

    def __str__(self):
        return self.item_name


class VarianInfo(models.Model):
    item_name = models.CharField(max_length=255)
    variant = models.CharField(max_length=255)
    rak = models.ForeignKey(
        Rak, null=True, blank=True, on_delete=models.SET_NULL, related_name="varian"
    )
    alias_tambahan = models.TextField(blank=True, default="")
    aktif = models.BooleanField(default=True)
    # Modal terakhir tetap di item.cost_amount (tabel POS). Modal rata-rata
    # disimpan di sini; sampai barang masuk dicatat, nilainya sama dengan modal terakhir.
    modal_rata = models.IntegerField(null=True, blank=True)
    # Berat kira-kira per satuan jual (kg), diingat dari faktur pembelian terakhir untuk membagi ongkir (24 Nov 2026).
    berat = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    # Jual per satuan dengan kelipatan (6 Nov 2026), mis. fiber per meter kelipatan 10 cm:
    # satuan="m", kelipatan=10 -> stok, jumlah nota, dan harga di tabel POS disimpan per 0,1 m
    # (bilangan bulat), semua layar menampilkannya per meter. Kosong/1 = barang biasa per buah.
    satuan = models.CharField(max_length=10, blank=True, default="")
    kelipatan = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "master_varian_info"
        constraints = [
            models.UniqueConstraint(
                fields=["item_name", "variant"], name="master_varian_info_unik"
            )
        ]
        indexes = [models.Index(fields=["item_name"], name="master_varian_item_idx")]

    def __str__(self):
        return f"{self.item_name} / {self.variant}"


class Log(models.Model):
    AKSI = [
        ("ubah", "Ubah"),
        ("tambah", "Tambah"),
        ("ganti_nama", "Ganti nama"),
        ("hapus", "Hapus"),
    ]
    SUMBER = [("layar", "Layar"), ("impor", "Impor Excel"), ("massal", "Ubah massal"),
              ("pembelian", "Pembelian"), ("sistem", "Sistem")]

    waktu = models.DateTimeField(auto_now_add=True, db_index=True)
    pengguna = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    nama_pengguna = models.CharField(max_length=150, blank=True, default="")
    aksi = models.CharField(max_length=20, choices=AKSI, default="ubah")
    sumber = models.CharField(max_length=20, choices=SUMBER, default="layar")
    objek = models.CharField(max_length=30, default="barang")
    item_name = models.CharField(max_length=255, blank=True, default="", db_index=True)
    variant = models.CharField(max_length=255, blank=True, default="")
    kolom = models.CharField(max_length=50, blank=True, default="")
    lama = models.TextField(blank=True, default="")
    baru = models.TextField(blank=True, default="")
    # Kolom modal ditandai supaya nilainya bisa disembunyikan dari peran yang
    # tidak boleh melihat modal.
    rahasia = models.BooleanField(default=False)
    batch = models.UUIDField(null=True, blank=True, db_index=True)
    catatan = models.TextField(blank=True, default="")

    class Meta:
        db_table = "master_log"
        ordering = ["-waktu", "-id"]


class Impor(models.Model):
    STATUS = [("pratinjau", "Pratinjau"), ("diterapkan", "Diterapkan"), ("batal", "Batal")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    waktu = models.DateTimeField(auto_now_add=True)
    pengguna = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    nama_berkas = models.CharField(max_length=255)
    status = models.CharField(max_length=20, choices=STATUS, default="pratinjau")
    # Hasil baca berkas: daftar perubahan, baris baru, dan baris bermasalah.
    isi = models.JSONField(default=dict)
    hasil = models.JSONField(default=dict)

    class Meta:
        db_table = "master_impor"
        ordering = ["-waktu"]


def _tempo(nota, dasar):
    """(tanggal, perkiraan?) untuk nota supplier: jatuh tempo tertulis, atau dasar + tempo bawaan supplier."""
    if nota.jatuh_tempo:
        return nota.jatuh_tempo, False
    hari = nota.supplier.tempo_bawaan if nota.supplier_id else None
    if hari is None or dasar is None:
        return None, False
    from datetime import timedelta
    return dasar + timedelta(days=hari), True


class Supplier(models.Model):
    nama = models.CharField(max_length=150, unique=True)
    # Nama lain yang dipakai sehari-hari (pemilik, sales, singkatan), dipisah koma.
    # Dipakai saat mencari dan saat nama supplier diketik (tidak membuat supplier dobel).
    alias = models.CharField(max_length=500, blank=True, default="")
    kontak = models.CharField(max_length=150, blank=True, default="")
    telepon = models.CharField(max_length=50, blank=True, default="")
    alamat = models.TextField(blank=True, default="")
    # Disiapkan untuk PKP: dipakai saat faktur pembelian dicatat.
    pkp = models.BooleanField(default=False)
    npwp = models.CharField(max_length=30, blank=True, default="")
    catatan = models.TextField(blank=True, default="")
    aktif = models.BooleanField(default=True)
    # 15 Des 2026: tempo kalau faktur/nota tidak menulis jatuh tempo (supplier lama, tempo fleksibel).
    # Jatuh tempo PO tanpa tempo = tanggal faktur/datang + sekian hari, ditampilkan sebagai perkiraan (≈).
    tempo_bawaan = models.PositiveSmallIntegerField(null=True, blank=True)
    # Aturan tak tertulis "lunasi dulu sebelum pesan lagi": peringatan saat membuat pesanan baru.
    lunasi_dulu = models.BooleanField(default=False)

    class Meta:
        db_table = "master_supplier"
        ordering = ["nama"]

    def __str__(self):
        return self.nama

    @property
    def daftar_alias(self):
        return [a for a in (x.strip() for x in (self.alias or "").split(",")) if a]

    @property
    def nama_lengkap(self):
        """Nama untuk pilihan dropdown: "CV Sumber Jaya (Ko Ahong, SJ)"."""
        return f"{self.nama} ({', '.join(self.daftar_alias)})" if self.alias else self.nama


class MutasiStok(models.Model):
    """Catatan setiap perubahan stok yang dilakukan lewat master.

    Penjualan di kasir memotong item.in_stock langsung dan tidak lewat sini;
    penjualan dibaca dari tabel nota.
    """
    JENIS = [
        ("hitung", "Hitung ulang"),
        ("rusak", "Rusak"),
        ("hilang", "Hilang"),
        ("koreksi", "Koreksi salah input"),
        ("awal", "Stok awal"),
        ("lain", "Lainnya"),
        ("beli", "Barang masuk (pembelian)"),
        ("buka_dus", "Buka dus"),
        ("retur_beli", "Retur ke supplier"),
        ("koreksi_beli", "Koreksi pembelian"),
        ("transfer_keluar", "Transfer ke toko lain"),
        ("transfer_masuk", "Transfer dari toko lain"),
        ("jual_manual", "Penjualan nota manual"),
        ("impor", "Import Excel"),
        ("retur_jual", "Retur dari pembeli"),
    ]

    waktu = models.DateTimeField(auto_now_add=True, db_index=True)
    pengguna = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    nama_pengguna = models.CharField(max_length=150, blank=True, default="")
    varian = models.ForeignKey(VarianInfo, null=True, on_delete=models.SET_NULL, related_name="mutasi")
    item_name = models.CharField(max_length=255, db_index=True)
    variant = models.CharField(max_length=255)
    jenis = models.CharField(max_length=20, choices=JENIS)
    jumlah = models.IntegerField()
    stok_sebelum = models.IntegerField()
    stok_sesudah = models.IntegerField()
    catatan = models.TextField(blank=True, default="")
    # Lokasi tempat perubahan ini terjadi (null = Toko/display atau sebelum ada lokasi).
    lokasi = models.ForeignKey("Lokasi", null=True, blank=True, on_delete=models.PROTECT, related_name="mutasi_stok")

    class Meta:
        db_table = "master_mutasi_stok"
        ordering = ["-waktu", "-id"]


class Pengaturan(models.Model):
    """Pengaturan umum. Selalu satu baris (id=1).

    pkp/pkp_mulai di sini sudah tidak dipakai: status PKP sekarang per toko
    (lihat Toko). Kolomnya dibiarkan supaya tidak ada data yang dihapus.
    """
    pkp = models.BooleanField(default=False)
    pkp_mulai = models.DateField(null=True, blank=True)
    # Diskon persen di kasir dan floor barang titipan dibulatkan KE ATAS ke kelipatan ini.
    pembulatan_diskon = models.PositiveIntegerField(default=100)
    # DP: minimal bawaan (persen dari harga barang) dan jatuh tempo bawaan (hari) untuk nota belum lunas.
    dp_minimal_persen = models.PositiveSmallIntegerField(default=50)
    jatuh_tempo_hari = models.PositiveSmallIntegerField(default=14)

    class Meta:
        db_table = "master_pengaturan"

    @classmethod
    def ambil(cls):
        objek, _ = cls.objects.get_or_create(pk=1)
        return objek

    def pkp_pada(self, tanggal):
        return bool(self.pkp and (self.pkp_mulai is None or tanggal >= self.pkp_mulai))


class TarifPPN(models.Model):
    """Tarif PPN efektif, berlaku sejak tanggal tertentu. Tidak pernah ditanam di kode."""
    mulai = models.DateField(unique=True)
    persen = models.DecimalField(max_digits=5, decimal_places=2)
    catatan = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        db_table = "master_tarif_ppn"
        ordering = ["-mulai"]


class Pembelian(models.Model):
    STATUS = [
        ("dibuat", "Dipesan"),
        ("menunggu", "Menunggu ACC"),
        ("diterima", "Diterima"),
        ("batal", "Batal"),
    ]
    MODE_PPN = [
        ("tanpa", "Tanpa PPN"),
        ("termasuk", "Harga sudah termasuk PPN"),
        ("terpisah", "PPN ditulis terpisah"),
    ]

    nomor = models.CharField(max_length=20, unique=True)
    toko = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="pembelian", null=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="pembelian")
    status = models.CharField(max_length=20, choices=STATUS, default="dibuat", db_index=True)
    tanggal_pesan = models.DateField()
    catatan = models.TextField(blank=True, default="")
    dibuat_oleh = models.CharField(max_length=150, blank=True, default="")
    dibuat_waktu = models.DateTimeField(auto_now_add=True)

    # Diisi saat barang datang
    tanggal_terima = models.DateField(null=True, blank=True)
    diterima_oleh = models.CharField(max_length=150, blank=True, default="")
    catatan_terima = models.TextField(blank=True, default="")
    nomor_faktur = models.CharField(max_length=60, blank=True, default="")
    # 15 Des 2026: dokumen yang menjadi dasar tagihan (nomornya di nomor_faktur). Kosong = tidak diisi (data lama).
    JENIS_TAGIHAN = [("faktur", "Faktur"), ("nota", "Nota"), ("so", "SO / nomor order"), ("kwitansi", "Kwitansi"),
                     ("belum", "Belum ada (menyusul)")]
    jenis_tagihan = models.CharField(max_length=10, choices=JENIS_TAGIHAN, blank=True, default="")
    # 15 Des 2026: nomor pesanan versi supplier (SO / nomor order). Rujukan saja, bukan tagihan. Ikut ke PO
    # lanjutan dan pecahan, bisa dicari.
    nomor_so = models.CharField(max_length=60, blank=True, default="")
    tanggal_faktur = models.DateField(null=True, blank=True)
    jatuh_tempo = models.DateField(null=True, blank=True)
    mode_ppn = models.CharField(max_length=20, choices=MODE_PPN, default="tanpa")
    nomor_faktur_pajak = models.CharField(max_length=60, blank=True, default="")
    # Ongkos kirim pembelian. Dibagi ke tiap baris menurut nilainya dan ikut ke modal.
    # ongkir_ke_supplier=True: ditagih di faktur supplier ini, jadi ikut hutang.
    # False: dibayar sendiri ke ekspedisi, hanya masuk modal.
    ongkir = models.BigIntegerField(default=0)
    ongkir_ke_supplier = models.BooleanField(default=True)
    # 24 Nov 2026: ongkos bongkar (selalu dibayar sendiri, tidak ikut hutang) dan cara membagi ongkir + bongkar
    # ke tiap barang. Modal per satuan = harga barang + bagian ongkir + bagian bongkar; bagiannya tersimpan per baris.
    CARA_BAGI = [
        ("nilai", "Menurut nilai barang"),
        ("berat", "Menurut berat"),
        ("rata", "Rata per jumlah barang (mis. per koli)"),
        ("manual", "Isi sendiri per barang"),
    ]
    bongkar = models.BigIntegerField(default=0)
    cara_bagi = models.CharField(max_length=10, choices=CARA_BAGI, default="nilai")
    nomor_surat_jalan = models.CharField(max_length=60, blank=True, default="")
    # Siapa yang mengantar + namanya (13 Des 2026). Faktur di dalam Kiriman ikut kirimannya.
    # supplier: diantar supplier sendiri (ada yang minta ongkir, ada yang tidak); ekspedisi: perusahaan ekspedisi;
    # sopir: sopir panggilan / pribadi (mis. pembawa semen). Dua yang terakhir pasti minta ongkir.
    # "jemput" (diambil mobil toko, ongkir = bensin) menyusul 2027.
    PENGIRIM = [("supplier", "Diantar supplier"), ("ekspedisi", "Ekspedisi (perusahaan)"),
                ("sopir", "Sopir panggilan / pribadi")]
    pengirim = models.CharField(max_length=10, choices=PENGIRIM, blank=True, default="")
    ekspedisi = models.CharField(max_length=100, blank=True, default="")
    # Terima buta oleh gudang: id baris yang jumlahnya beda dari pesanan dan sedang
    # diminta dihitung ulang (gudang tidak tahu angka pesanannya).
    hitung_ulang = models.JSONField(default=list, blank=True)
    # Kiriman sebagian: PO lanjutan berisi sisa yang belum datang.
    # Penugasan terima barang (9 Nov 2026): PO hanya muncul di tablet penerima. Bawaan = PIC lokasi tujuan.
    lokasi = models.ForeignKey("Lokasi", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    penerima = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="terima_pembelian")
    # True = penerima dipilih pemilik (atau sengaja dikosongkan); False = otomatis dari PIC barangnya.
    penerima_manual = models.BooleanField(default=False)
    lanjutan_dari = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="lanjutan")
    # Faktur yang dipisah dari pesanan ini saat barang datang (satu surat jalan, beda faktur). 13 Des 2026.
    pesanan_asal = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="pecahan")
    # Tanda terima (TT) dari supplier yang merangkum faktur ini (3 Des 2026).
    tt = models.ForeignKey("TandaTerima", null=True, blank=True, on_delete=models.SET_NULL, related_name="pembelian")
    # Total akhir yang tertulis di faktur (opsional). Kalau beda sedikit dari hitungan (pembulatan supplier),
    # hutang memakai angka ini dan selisihnya dibagi ke modal barang.
    total_faktur = models.BigIntegerField(null=True, blank=True)
    # Asal ongkir kalau ongkir ini bagian dari ongkir gabungan beberapa PO (3 Des 2026).
    ongkir_ket = models.CharField(max_length=200, blank=True, default="")
    # Satu surat jalan untuk beberapa faktur (13 Des 2026): bagian faktur ini dari ongkir & bongkar kiriman.
    # Dibagi ulang selama faktur belum di-ACC; dibekukan saat ACC. Hanya masuk modal, tidak masuk hutang.
    kiriman = models.ForeignKey("Kiriman", null=True, blank=True, on_delete=models.SET_NULL, related_name="faktur")
    ongkir_kiriman = models.BigIntegerField(default=0)
    bongkar_kiriman = models.BigIntegerField(default=0)

    # Dibekukan saat ACC
    acc_oleh = models.CharField(max_length=150, blank=True, default="")
    acc_waktu = models.DateTimeField(null=True, blank=True)
    tarif_ppn = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    toko_pkp = models.BooleanField(default=False)
    total_dpp = models.BigIntegerField(default=0)
    total_ppn = models.BigIntegerField(default=0)
    total = models.BigIntegerField(default=0)
    terbayar = models.BigIntegerField(default=0)
    # Nilai barang yang sudah diretur ke supplier (mengurangi hutang).
    diretur = models.BigIntegerField(default=0)

    class Meta:
        db_table = "master_pembelian"
        ordering = ["-dibuat_waktu", "-id"]

    @property
    def tempo(self):
        """Jatuh tempo; kalau kosong, perkiraan dari tempo bawaan supplier (lihat tempo_kira)."""
        return _tempo(self, self.tanggal_faktur or self.tanggal_terima)[0]

    @property
    def tempo_kira(self):
        return _tempo(self, self.tanggal_faktur or self.tanggal_terima)[1]

    @property
    def sisa(self):
        """Hutang yang masih harus dibayar. Minus berarti supplier yang harus mengembalikan uang."""
        return self.total - self.diretur - self.terbayar

    @property
    def pengirim_teks(self):
        from master.layanan.pembelian import teks_pengirim
        return teks_pengirim(self)

    @property
    def lebih_bayar(self):
        return max(-self.sisa, 0)

    @property
    def lunas(self):
        return self.status == "diterima" and self.sisa <= 0


class PembelianBaris(models.Model):
    pembelian = models.ForeignKey(Pembelian, on_delete=models.CASCADE, related_name="baris")
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="pembelian")
    item_name = models.CharField(max_length=255)
    variant = models.CharField(max_length=255)
    jumlah_pesan = models.IntegerField()
    jumlah_terima = models.IntegerField(null=True, blank=True)
    # Harga satuan seperti tertulis di faktur (arti PPN-nya mengikuti mode_ppn).
    harga = models.IntegerField()
    # Faktur dengan koma (3 Des 2026): harga tertulis + diskon bertingkat ("53+5", "52,65").
    # harga_tepat = harga bersih per satuan tanpa pembulatan; dibulatkan sekali di total faktur.
    # `harga` tetap harga bersih yang dibulatkan (dipakai tampilan dan harga beli terakhir).
    harga_faktur = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    diskon = models.CharField(max_length=40, blank=True, default="")
    harga_tepat = models.DecimalField(max_digits=24, decimal_places=8, null=True, blank=True)
    # Lokasi tempat barang ditaruh saat datang (null = Toko/display).
    lokasi = models.ForeignKey("Lokasi", null=True, blank=True, on_delete=models.PROTECT, related_name="baris_beli")
    # 25 Nov 2026: sebagian barang yang datang ditaruh di tempat lain (mis. 25 di toko, 75 di gudang).
    # Kosong = semua di `lokasi`. lokasi2 kosong + jumlah_lokasi2 terisi = sebagian ke Toko (display).
    lokasi2 = models.ForeignKey("Lokasi", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    jumlah_lokasi2 = models.IntegerField(null=True, blank=True)
    # 19 Des 2026: sebagian langsung dipisah untuk toko lain saat datang (mis. MAX). Tidak masuk stok toko ini;
    # faktur & hutang tetap utuh di PO ini. Belum jadi Transfer/saldo antar toko (menyusul).
    toko_lain = models.ForeignKey("Toko", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    jumlah_toko_lain = models.IntegerField(null=True, blank=True)
    # Hitungan pertama gudang (sebelum hitung ulang). Null = belum dihitung gudang.
    jumlah_hitung1 = models.IntegerField(null=True, blank=True)
    # Barang yang datang tapi tidak ada di pesanan (dicatat gudang, jumlah_pesan = 0).
    di_luar_pesanan = models.BooleanField(default=False)
    # Dibekukan saat ACC
    dpp = models.BigIntegerField(default=0)
    ppn = models.BigIntegerField(default=0)
    modal_satuan = models.IntegerField(default=0)
    ongkir = models.BigIntegerField(default=0)
    bongkar = models.BigIntegerField(default=0)
    # Isian untuk membagi ongkir: berat kg per satuan (cara "berat") atau ongkir baris ini (cara "manual").
    berat = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    ongkir_isi = models.BigIntegerField(null=True, blank=True)

    class Meta:
        db_table = "master_pembelian_baris"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["pembelian", "varian"], name="master_pembelian_baris_unik")
        ]


class FotoPembelian(models.Model):
    """Foto nota/faktur distributor untuk satu pembelian (mis. nota tulis tangan dari HP)."""
    pembelian = models.ForeignKey(Pembelian, on_delete=models.CASCADE, related_name="foto")
    object_key = models.CharField(max_length=300, unique=True)
    content_type = models.CharField(max_length=60)
    nama_asli = models.CharField(max_length=200, blank=True, default="")
    ukuran = models.IntegerField(default=0)
    oleh = models.CharField(max_length=150, blank=True, default="")
    waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_pembelian_foto"
        ordering = ["id"]


class Pembayaran(models.Model):
    CARA = [("tunai", "Tunai"), ("transfer", "Transfer"), ("lain", "Lainnya")]

    pembelian = models.ForeignKey(Pembelian, on_delete=models.PROTECT, related_name="pembayaran")
    tanggal = models.DateField()
    jumlah = models.BigIntegerField()
    cara = models.CharField(max_length=20, choices=CARA, default="transfer")
    catatan = models.CharField(max_length=300, blank=True, default="")
    oleh = models.CharField(max_length=150, blank=True, default="")
    waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_pembayaran"
        ordering = ["tanggal", "id"]


class FakturManual(models.Model):
    """Faktur supplier di luar PO: pesanan mendadak, atau faktur lama sebelum sistem dipakai.

    Hanya mencatat hutang. Stok dan modal TIDAK berubah dari sini; barangnya
    ditulis sebagai keterangan bebas, bukan baris barang.
    """
    toko = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="faktur_manual", null=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="faktur_manual")
    nomor_faktur = models.CharField(max_length=60)
    tanggal_faktur = models.DateField()
    jatuh_tempo = models.DateField(null=True, blank=True)
    keterangan = models.TextField()
    total = models.BigIntegerField()
    terbayar = models.BigIntegerField(default=0)
    catatan = models.TextField(blank=True, default="")
    dibuat_oleh = models.CharField(max_length=150, blank=True, default="")
    dibuat_waktu = models.DateTimeField(auto_now_add=True)
    tt = models.ForeignKey("TandaTerima", null=True, blank=True, on_delete=models.SET_NULL, related_name="faktur")

    class Meta:
        db_table = "master_faktur_manual"
        ordering = ["-tanggal_faktur", "-id"]
        constraints = [models.UniqueConstraint(fields=["toko", "supplier", "nomor_faktur"], name="master_faktur_manual_unik_toko")]

    @property
    def tempo(self):
        return _tempo(self, self.tanggal_faktur)[0]

    @property
    def tempo_kira(self):
        return _tempo(self, self.tanggal_faktur)[1]

    @property
    def sisa(self):
        return self.total - self.terbayar

    @property
    def lunas(self):
        return self.sisa <= 0


class FotoFaktur(models.Model):
    faktur = models.ForeignKey(FakturManual, on_delete=models.CASCADE, related_name="foto")
    # KEY di storage, bukan URL (sama seperti bukti transfer POS).
    object_key = models.CharField(max_length=300, unique=True)
    content_type = models.CharField(max_length=60)
    nama_asli = models.CharField(max_length=200, blank=True, default="")
    ukuran = models.IntegerField(default=0)
    waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_faktur_foto"
        ordering = ["id"]


class BayarFaktur(models.Model):
    faktur = models.ForeignKey(FakturManual, on_delete=models.PROTECT, related_name="pembayaran")
    tanggal = models.DateField()
    jumlah = models.BigIntegerField()
    cara = models.CharField(max_length=20, choices=Pembayaran.CARA, default="transfer")
    catatan = models.CharField(max_length=300, blank=True, default="")
    oleh = models.CharField(max_length=150, blank=True, default="")
    waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_faktur_bayar"
        ordering = ["tanggal", "id"]


class Kiriman(models.Model):
    """Satu surat jalan (satu truk) yang membawa beberapa faktur, boleh dari supplier berbeda (13 Des 2026).

    Hutang, jatuh tempo, TT, PPN, dan ACC tetap per faktur (Pembelian). Ongkir dan bongkar yang dibayar
    sendiri diisi sekali di sini, lalu dibagi ke faktur yang belum di-ACC (`Pembelian.ongkir_kiriman` /
    `bongkar_kiriman`) dan ikut modal saat faktur itu di-ACC. Ongkir yang ditagih supplier tetap di fakturnya.
    """
    CARA_BAGI = [
        ("nilai", "Menurut nilai barang"),
        ("berat", "Menurut berat"),
        ("rata", "Rata per jumlah barang"),
        ("manual", "Isi sendiri per faktur"),
    ]
    toko = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="kiriman", null=True)
    nomor_surat_jalan = models.CharField(max_length=60, blank=True, default="")
    pengirim = models.CharField(max_length=10, choices=Pembelian.PENGIRIM, blank=True, default="")
    ekspedisi = models.CharField(max_length=100, blank=True, default="")
    tanggal = models.DateField(null=True, blank=True)
    catatan = models.CharField(max_length=300, blank=True, default="")
    ongkir = models.BigIntegerField(default=0)
    bongkar = models.BigIntegerField(default=0)
    cara_bagi = models.CharField(max_length=10, choices=CARA_BAGI, default="nilai")
    # Cara manual: {"<id pembelian>": ongkir faktur itu}; bongkar dibagi sebanding isian ini.
    bagian_manual = models.JSONField(default=dict, blank=True)
    dibuat_oleh = models.CharField(max_length=150, blank=True, default="")
    dibuat_waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_kiriman"
        ordering = ["-dibuat_waktu", "-id"]

    def __str__(self):
        return f"Surat jalan {self.nomor_surat_jalan or self.pk}"

    @property
    def pengirim_teks(self):
        from master.layanan.pembelian import teks_pengirim
        return teks_pengirim(self)


class TandaTerima(models.Model):
    """Tanda terima (TT) faktur dari supplier: satu lembar yang merangkum beberapa faktur belum bayar,
    biasanya dibawa kolektor lalu dibayar sekaligus (3 Des 2026). Faktur terhubung lewat
    Pembelian.tt dan FakturManual.tt."""

    STATUS = [("belum", "Belum dibayar"), ("lunas", "Lunas"), ("batal", "Batal")]

    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="tt")
    toko = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="tt", null=True, blank=True)
    nomor = models.CharField(max_length=60, blank=True, default="")
    tanggal = models.DateField()
    tanggal_tagih = models.DateField(null=True, blank=True)
    total_tt = models.BigIntegerField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="belum", db_index=True)
    catatan = models.TextField(blank=True, default="")
    dibuat_oleh = models.CharField(max_length=150, blank=True, default="")
    dibuat_waktu = models.DateTimeField(auto_now_add=True)
    dibayar_oleh = models.CharField(max_length=150, blank=True, default="")
    tanggal_bayar = models.DateField(null=True, blank=True)
    cara_bayar = models.CharField(max_length=20, blank=True, default="")

    class Meta:
        db_table = "master_tanda_terima"
        ordering = ["-tanggal", "-id"]


class FotoTT(models.Model):
    tt = models.ForeignKey(TandaTerima, on_delete=models.CASCADE, related_name="foto")
    object_key = models.CharField(max_length=300, unique=True)
    content_type = models.CharField(max_length=60)
    nama_asli = models.CharField(max_length=200, blank=True, default="")
    ukuran = models.IntegerField(default=0)
    oleh = models.CharField(max_length=150, blank=True, default="")
    waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_tt_foto"
        ordering = ["id"]


class KoreksiPembelian(models.Model):
    """Koreksi barang di pembelian yang sudah di-ACC (26 Des 2026): harga/jumlah dibetulkan, barang ditambah atau
    dihapus. Yang diterapkan hanya selisihnya (lihat layanan/koreksi_beli.py). `rincian` = isi sebelum dan sesudah
    dalam teks jadi, untuk riwayat di halaman PO: [{"nama", "jenis", "ubah": [[label, lama, baru]], "catatan": []}]."""
    pembelian = models.ForeignKey(Pembelian, on_delete=models.CASCADE, related_name="koreksi")
    alasan = models.CharField(max_length=300)
    oleh = models.CharField(max_length=150, blank=True, default="")
    waktu = models.DateTimeField(auto_now_add=True)
    total_lama = models.BigIntegerField()
    total_baru = models.BigIntegerField()
    rincian = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = "master_koreksi_pembelian"
        ordering = ["id"]


class Retur(models.Model):
    """Retur barang ke supplier setelah pembelian di-ACC. Langsung berlaku."""
    pembelian = models.ForeignKey(Pembelian, on_delete=models.PROTECT, related_name="retur")
    tanggal = models.DateField()
    alasan = models.CharField(max_length=300)
    oleh = models.CharField(max_length=150, blank=True, default="")
    waktu = models.DateTimeField(auto_now_add=True)
    nilai = models.BigIntegerField(default=0)

    class Meta:
        db_table = "master_retur"
        ordering = ["tanggal", "id"]


class ReturBaris(models.Model):
    retur = models.ForeignKey(Retur, on_delete=models.CASCADE, related_name="baris")
    baris = models.ForeignKey(PembelianBaris, on_delete=models.PROTECT, related_name="retur")
    jumlah = models.IntegerField()
    # Nilai yang mengurangi hutang, dipisah supaya PPN masukan bisa dikoreksi nanti.
    dpp = models.BigIntegerField(default=0)
    ppn = models.BigIntegerField(default=0)

    # Lokasi stok di toko yang memegang stok kasir (null = Toko/display).
    lokasi = models.ForeignKey("Lokasi", null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "master_retur_baris"
        ordering = ["id"]


class Opname(models.Model):
    """Satu sesi hitung stok oleh kepala gudang. Stok baru berubah setelah di-ACC di master."""
    STATUS = [("draf", "Sedang dihitung"), ("diajukan", "Menunggu ACC"), ("disetujui", "Disetujui"), ("ditolak", "Ditolak")]

    status = models.CharField(max_length=20, choices=STATUS, default="draf", db_index=True)
    toko = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="opname", null=True)
    # Lokasi yang dihitung (hanya untuk toko yang memegang stok kasir). Null = Toko/display.
    lokasi = models.ForeignKey("Lokasi", null=True, blank=True, on_delete=models.PROTECT, related_name="opname")
    # Hitungan dari tugas (tiket jenis "hitung") yang dibuka pemilik.
    tiket = models.OneToOneField("Tiket", null=True, blank=True, on_delete=models.SET_NULL, related_name="opname")
    dibuat_oleh = models.CharField(max_length=150)
    dibuat_waktu = models.DateTimeField(auto_now_add=True)
    diajukan_waktu = models.DateTimeField(null=True, blank=True)
    catatan = models.CharField(max_length=300, blank=True, default="")
    # Siapa saja yang ikut menghitung (teks bebas, mis. "Andi, Budi"); bukan daftar karyawan.
    dihitung_oleh = models.CharField(max_length=200, blank=True, default="")
    diputus_oleh = models.CharField(max_length=150, blank=True, default="")
    diputus_waktu = models.DateTimeField(null=True, blank=True)
    catatan_putusan = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        db_table = "master_opname"
        ordering = ["-id"]


class OpnameBaris(models.Model):
    opname = models.ForeignKey(Opname, on_delete=models.CASCADE, related_name="baris")
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="opname")
    item_name = models.CharField(max_length=255)
    variant = models.CharField(max_length=255)
    hitung = models.IntegerField()
    # Stok di sistem saat barang itu dihitung. Tidak diperlihatkan ke kepala gudang.
    # Yang diterapkan saat ACC adalah selisihnya, supaya penjualan sesudah
    # penghitungan tidak ikut terhapus.
    stok_saat_hitung = models.IntegerField()
    waktu_hitung = models.DateTimeField()
    catatan = models.CharField(max_length=200, blank=True, default="")
    diterapkan = models.BooleanField(default=False)

    class Meta:
        db_table = "master_opname_baris"
        ordering = ["item_name", "variant"]
        constraints = [models.UniqueConstraint(fields=["opname", "varian"], name="master_opname_baris_unik")]

    @property
    def selisih(self):
        return self.hitung - self.stok_saat_hitung



class OpnameRak(models.Model):
    """Rincian hitungan satu barang per rak dalam tugas hitung (13 Nov 2026).

    Barang yang sama bisa di beberapa rak (mis. A3 = 10, B1 = 5). `OpnameBaris.hitung` = jumlah semua rak;
    selisih stok tetap dihitung dari baris itu. Rak yang belum terdaftar diketik karyawan (`rak_baru`) dan
    dibuat saat pemilik ACC (kalau posisi diperbarui).
    """
    baris = models.ForeignKey(OpnameBaris, on_delete=models.CASCADE, related_name="per_rak")
    rak = models.ForeignKey("Rak", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    rak_baru = models.CharField(max_length=20, blank=True, default="")
    jumlah = models.IntegerField()
    waktu = models.DateTimeField()

    class Meta:
        db_table = "master_opname_rak"
        ordering = ["id"]

    @property
    def kode(self):
        return self.rak.kode if self.rak_id and self.rak else self.rak_baru

class Transfer(models.Model):
    """Pindah barang antar toko. Dua toko bisa beda pemilik, jadi nilainya
    (dengan modal) dicatat sebagai saldo antar toko."""
    STATUS = [("draf", "Disiapkan"), ("dikirim", "Dalam perjalanan"), ("diterima", "Diterima"), ("batal", "Batal")]

    nomor = models.CharField(max_length=20, unique=True)
    dari = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="transfer_keluar")
    ke = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="transfer_masuk")
    status = models.CharField(max_length=20, choices=STATUS, default="draf", db_index=True)
    tanggal = models.DateField()
    catatan = models.TextField(blank=True, default="")
    dibuat_oleh = models.CharField(max_length=150, blank=True, default="")
    dibuat_waktu = models.DateTimeField(auto_now_add=True)
    dikirim_oleh = models.CharField(max_length=150, blank=True, default="")
    dikirim_waktu = models.DateTimeField(null=True, blank=True)
    diterima_oleh = models.CharField(max_length=150, blank=True, default="")
    diterima_waktu = models.DateTimeField(null=True, blank=True)
    catatan_terima = models.TextField(blank=True, default="")
    # Nilai yang masuk saldo antar toko: jumlah diterima x modal saat dikirim.
    nilai = models.BigIntegerField(default=0)

    class Meta:
        db_table = "master_transfer"
        ordering = ["-dibuat_waktu", "-id"]


class TransferBaris(models.Model):
    transfer = models.ForeignKey(Transfer, on_delete=models.CASCADE, related_name="baris")
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="transfer")
    item_name = models.CharField(max_length=255)
    variant = models.CharField(max_length=255)
    jumlah_kirim = models.IntegerField()
    jumlah_terima = models.IntegerField(null=True, blank=True)
    # Dibekukan saat dikirim.
    modal_satuan = models.IntegerField(default=0)

    # Lokasi stok di toko yang memegang stok kasir (null = Toko/display).
    lokasi = models.ForeignKey("Lokasi", null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "master_transfer_baris"
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["transfer", "varian"], name="master_transfer_baris_unik")]


class PelunasanSaldo(models.Model):
    """Pelunasan saldo antar toko: `pembayar` membayar ke `penerima`."""
    pembayar = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="pelunasan_keluar")
    penerima = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="pelunasan_masuk")
    tanggal = models.DateField()
    jumlah = models.BigIntegerField()
    cara = models.CharField(max_length=20, choices=Pembayaran.CARA, default="transfer")
    catatan = models.CharField(max_length=300, blank=True, default="")
    oleh = models.CharField(max_length=150, blank=True, default="")
    waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_pelunasan_saldo"
        ordering = ["-tanggal", "-id"]


class NotaManual(models.Model):
    """Penjualan yang ditulis di nota tangan, dimasukkan dari master (di luar POS)."""
    CARA = [("cash", "Tunai"), ("bank_transfer", "Transfer"), ("edc", "EDC"), ("lainnya", "Lainnya")]

    nomor = models.CharField(max_length=20, unique=True)
    toko = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="nota_manual")
    nomor_tulisan = models.CharField(max_length=40, blank=True, default="")
    tanggal = models.DateField(db_index=True)
    pembeli = models.CharField(max_length=150, blank=True, default="")
    cara_bayar = models.CharField(max_length=20, choices=CARA, default="cash")
    ongkir = models.BigIntegerField(default=0)
    total_barang = models.BigIntegerField(default=0)
    total = models.BigIntegerField(default=0)
    catatan = models.TextField(blank=True, default="")
    dibuat_oleh = models.CharField(max_length=150, blank=True, default="")
    dibuat_waktu = models.DateTimeField(auto_now_add=True)
    batal = models.BooleanField(default=False, db_index=True)
    batal_alasan = models.CharField(max_length=300, blank=True, default="")
    batal_oleh = models.CharField(max_length=150, blank=True, default="")
    batal_waktu = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "master_nota_manual"
        ordering = ["-tanggal", "-id"]


class NotaManualBaris(models.Model):
    nota = models.ForeignKey(NotaManual, on_delete=models.CASCADE, related_name="baris")
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="nota_manual")
    item_name = models.CharField(max_length=255)
    variant = models.CharField(max_length=255)
    jumlah = models.IntegerField()
    harga = models.IntegerField()
    subtotal = models.BigIntegerField()
    # Modal rata saat nota dimasukkan, untuk laporan laba.
    modal_satuan = models.IntegerField(null=True, blank=True)

    # Lokasi stok di toko yang memegang stok kasir (null = Toko/display).
    lokasi = models.ForeignKey("Lokasi", null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "master_nota_manual_baris"
        ordering = ["id"]


class FotoNota(models.Model):
    nota = models.ForeignKey(NotaManual, on_delete=models.CASCADE, related_name="foto")
    object_key = models.CharField(max_length=300, unique=True)
    content_type = models.CharField(max_length=60)
    ukuran = models.IntegerField(default=0)
    waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_nota_manual_foto"
        ordering = ["id"]


class Konversi(models.Model):
    """Pasangan buka dus yang dikunci: satu kemasan besar dipecah menjadi satuan eceran.

    Contoh: Semen 1 sak -> Semen per kg, isi 50. Pasangan hanya bisa dibuat di
    sini; saat membuka dus tidak ada isian bebas selain jumlah dan (kalau
    isinya memang tidak tetap) isi sebenarnya.
    """
    dari = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="konversi_dari")
    ke = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="konversi_ke")
    isi = models.IntegerField()
    # Isi tidak tetap (mis. paku 1 dus bisa 18-20 kg): isi sebenarnya diisi saat dibuka.
    isi_tidak_tetap = models.BooleanField(default=False)
    aktif = models.BooleanField(default=True)
    catatan = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        db_table = "master_konversi"
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["dari", "ke"], name="master_konversi_unik")]


class BukaDus(models.Model):
    """Satu kali buka dus. Dari aplikasi gudang statusnya menunggu sampai pemilik ACC."""
    STATUS = [("menunggu", "Menunggu ACC"), ("diterapkan", "Diterapkan"), ("ditolak", "Ditolak")]
    konversi = models.ForeignKey(Konversi, on_delete=models.PROTECT, related_name="riwayat")
    status = models.CharField(max_length=12, choices=STATUS, default="menunggu", db_index=True)
    diputus_oleh = models.CharField(max_length=150, blank=True, default="")
    diputus_waktu = models.DateTimeField(null=True, blank=True)
    alasan = models.CharField(max_length=200, blank=True, default="")
    waktu = models.DateTimeField(auto_now_add=True, db_index=True)
    oleh = models.CharField(max_length=150, blank=True, default="")
    jumlah = models.IntegerField()
    isi_total = models.IntegerField()
    modal_satuan = models.IntegerField(null=True, blank=True)
    catatan = models.CharField(max_length=300, blank=True, default="")
    lokasi_dari = models.ForeignKey("Lokasi", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    lokasi_ke = models.ForeignKey("Lokasi", null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "master_buka_dus"
        ordering = ["-waktu", "-id"]


class Sampah(models.Model):
    """Varian yang dibuang ke keranjang sampah.

    Baris `item` (tabel kasir) dihapus supaya barang hilang dari kasir dan dari
    semua daftar master; isinya disimpan utuh di `data_item` untuk dipulihkan.
    `VarianInfo` tetap ada, jadi ID tetap dan semua riwayat (PO, opname,
    transfer, nota manual, log) tidak ikut hilang.
    """
    varian = models.OneToOneField(VarianInfo, on_delete=models.CASCADE, related_name="sampah")
    waktu = models.DateTimeField(auto_now_add=True, db_index=True)
    oleh = models.CharField(max_length=150, blank=True, default="")
    data_item = models.JSONField()
    alasan = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        db_table = "master_sampah"
        ordering = ["-waktu", "-id"]


class StokLokasi(models.Model):
    """Jumlah satu varian di satu gudang. Lokasi toko tidak punya baris di sini."""
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="stok_lokasi")
    lokasi = models.ForeignKey(Lokasi, on_delete=models.PROTECT, related_name="stok")
    jumlah = models.IntegerField(default=0)

    class Meta:
        db_table = "master_stok_lokasi"
        constraints = [models.UniqueConstraint(fields=["varian", "lokasi"], name="master_stok_lokasi_unik")]


class MutasiLokasi(models.Model):
    """Riwayat perpindahan stok antar lokasi. Total stok (kasir) tidak berubah."""
    SUMBER = [("pindah", "Pindah lokasi"), ("ambil", "Diambil untuk penjualan/transfer"), ("impor", "Import Excel")]

    waktu = models.DateTimeField(auto_now_add=True, db_index=True)
    pengguna = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    nama_pengguna = models.CharField(max_length=150, blank=True, default="")
    varian = models.ForeignKey(VarianInfo, null=True, on_delete=models.SET_NULL, related_name="mutasi_lokasi")
    item_name = models.CharField(max_length=255, db_index=True)
    variant = models.CharField(max_length=255)
    dari = models.ForeignKey(Lokasi, on_delete=models.PROTECT, related_name="mutasi_keluar")
    ke = models.ForeignKey(Lokasi, on_delete=models.PROTECT, related_name="mutasi_masuk")
    jumlah = models.IntegerField()
    sumber = models.CharField(max_length=20, choices=SUMBER, default="pindah")
    catatan = models.TextField(blank=True, default="")

    class Meta:
        db_table = "master_mutasi_lokasi"
        ordering = ["-waktu", "-id"]


class HakAkun(models.Model):
    """Daftar hak per akun, dicentang di halaman Pengguna. Superuser selalu punya semua hak."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="hak_master")
    # Pemilik: semua hak, termasuk hak yang baru ditambahkan di versi berikutnya.
    semua = models.BooleanField(default=False)
    hak = models.JSONField(default=list)
    # Toko yang boleh dibuka akun ini (id). Kosong = semua toko.
    toko = models.JSONField(default=list, blank=True)
    diubah = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "master_hak_akun"


class PreferensiAkun(models.Model):
    """Pilihan tampilan per akun (warna tema)."""
    TEMA = [("oranye", "Oranye"), ("moka", "Biru (seperti Moka)")]
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="preferensi_master")
    tema = models.CharField(max_length=20, choices=TEMA, default="oranye")
    # Toko yang terakhir dipilih di master; dibuka lagi saat masuk berikutnya.
    toko = models.ForeignKey("Toko", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    # Susunan widget beranda: [{"k": kunci, "lebar": 1|2}, ...] urut tampil. Kosong = susunan bawaan.
    dasbor = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = "master_preferensi_akun"


class HitungAcak(models.Model):
    """Hitung acak oleh pemilik: beberapa barang dipilih sistem secara acak, dihitung sendiri.

    Pengaman terhadap kerja sama: yang menghitung bukan yang menjaga, dan tidak ada
    yang tahu barang mana yang akan dicek.
    """
    STATUS = [("draf", "Sedang dihitung"), ("selesai", "Selesai")]

    waktu = models.DateTimeField(auto_now_add=True)
    oleh = models.CharField(max_length=150)
    lokasi = models.ForeignKey(Lokasi, on_delete=models.PROTECT, related_name="hitung_acak")
    status = models.CharField(max_length=10, choices=STATUS, default="draf")
    selesai_waktu = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "master_hitung_acak"
        ordering = ["-id"]


class HitungAcakBaris(models.Model):
    hitung_acak = models.ForeignKey(HitungAcak, on_delete=models.CASCADE, related_name="baris")
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="hitung_acak")
    hitung = models.IntegerField(null=True, blank=True)
    # Dibekukan saat selesai: stok sistem di lokasi itu.
    stok_sistem = models.IntegerField(null=True, blank=True)
    diterapkan = models.BooleanField(default=False)

    class Meta:
        db_table = "master_hitung_acak_baris"
        ordering = ["id"]

    @property
    def selisih(self):
        if self.hitung is None or self.stok_sistem is None:
            return None
        return self.hitung - self.stok_sistem


class Tiket(models.Model):
    """Izin sementara untuk admin mengajukan perubahan penempatan/stok per lokasi.

    Di luar tiket yang terbuka (dan sebelum batas waktunya), admin tidak bisa
    menginput apa pun. Semua isian baru berlaku setelah di-ACC pemilik.
    """
    # "diajukan" (21 Nov 2026): tugas yang diajukan karyawan sendiri; belum bisa dikerjakan sampai pemilik menerima.
    STATUS = [("diajukan", "Diajukan karyawan"), ("terbuka", "Terbuka"), ("dikirim", "Menunggu ACC"), ("selesai", "Selesai"),
              ("ditolak", "Ditolak"), ("batal", "Dibatalkan"), ("dilewati", "Tidak dihitung")]
    JENIS = [("lokasi", "Pindah lokasi dan rak"), ("barang", "Data barang"), ("hitung", "Hitung stok")]
    IZIN_BARANG = [("harga", "Harga jual dan floor"), ("alias", "Alias"), ("aktif", "Aktif / nonaktif")]

    jenis = models.CharField(max_length=10, choices=JENIS, default="lokasi")
    # Tiket data barang: apa saja yang boleh diusulkan (subset IZIN_BARANG) dan
    # barang mana saja ({"kategori": [...], "brand": [...]}, kosong = semua).
    izin = models.JSONField(default=list, blank=True)
    saring = models.JSONField(default=dict, blank=True)
    untuk = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="tiket_master")
    tujuan = models.CharField(max_length=300)
    lingkup = models.CharField(max_length=300, blank=True, default="")
    dibuka_oleh = models.CharField(max_length=150)
    dibuka_waktu = models.DateTimeField(auto_now_add=True)
    # Tugas terjadwal (12 Nov 2026): disiapkan pemilik hari ini untuk besok/lusa. Kosong = mulai saat dibuka.
    mulai = models.DateTimeField(null=True, blank=True)
    batas = models.DateTimeField()
    status = models.CharField(max_length=10, choices=STATUS, default="terbuka", db_index=True)
    catatan_admin = models.CharField(max_length=500, blank=True, default="")
    dikirim_waktu = models.DateTimeField(null=True, blank=True)
    diputus_oleh = models.CharField(max_length=150, blank=True, default="")
    diputus_waktu = models.DateTimeField(null=True, blank=True)
    catatan_putusan = models.CharField(max_length=300, blank=True, default="")
    # Tugas hitung yang menjadi bagian sesi opname besar (mis. Opname Desember 2026).
    sesi = models.ForeignKey("SesiOpname", null=True, blank=True, on_delete=models.PROTECT, related_name="tugas")
    # Satu tugas untuk banyak tempat (22 Des 2026): tiap tempat tetap satu Tiket (laporan per lokasi tetap ada),
    # semuanya bertanda grup = id Tiket pertama. Karyawan dan pemilik melihatnya sebagai satu tugas; dikirim sekaligus.
    grup = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    # Tugas banyak tempat (23 Des 2026): wajib = semua tempat harus ada hitungan sebelum dikirim. Tidak wajib =
    # tempat yang tidak dihitung ditutup saat kirim (status "dilewati"), tidak ada yang dicatat untuk tempat itu.
    # Pemilik tetap bisa melepas tempat / memilih tempat saat memutuskan, wajib atau tidak.
    wajib = models.BooleanField(default=True)

    class Meta:
        db_table = "master_tiket"
        ordering = ["-id"]

    @property
    def lewat_batas(self):
        from django.utils import timezone
        return timezone.now() >= self.batas

    @property
    def belum_mulai(self):
        from django.utils import timezone
        return bool(self.mulai) and self.status == "terbuka" and timezone.now() < self.mulai

    @property
    def bisa_diisi(self):
        return self.status == "terbuka" and not self.lewat_batas and not self.belum_mulai

    @property
    def bisa_diputus(self):
        return self.status == "dikirim" or (self.status == "terbuka" and self.lewat_batas)


class TiketBaris(models.Model):
    JENIS = [("pindah", "Pindah stok"), ("rak", "Ganti rak barang"), ("rak_lokasi", "Pindah rak ke lokasi")]

    tiket = models.ForeignKey(Tiket, on_delete=models.CASCADE, related_name="baris")
    jenis = models.CharField(max_length=12, choices=JENIS)
    varian = models.ForeignKey(VarianInfo, null=True, blank=True, on_delete=models.PROTECT, related_name="tiket")
    rak = models.ForeignKey(Rak, null=True, blank=True, on_delete=models.PROTECT, related_name="tiket")
    # Ganti rak dari cell tertentu (21 Nov 2026): kalau barang itu di cell asal sebagai rak TAMBAHAN,
    # yang dipindah rak tambahannya, rak utama tetap. Kosong = ganti rak utama (cara lama).
    rak_dari = models.ForeignKey(Rak, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    dari = models.ForeignKey(Lokasi, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    ke = models.ForeignKey(Lokasi, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    jumlah = models.IntegerField(null=True, blank=True)
    catatan = models.CharField(max_length=300, blank=True, default="")
    diterapkan = models.BooleanField(default=False)
    hasil = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        db_table = "master_tiket_baris"
        ordering = ["id"]


class TiketUsulan(models.Model):
    """Usulan perubahan data barang di tiket jenis "barang".

    Satu baris = satu kolom satu barang. `lama` = nilai saat diusulkan, supaya
    pemilik tahu kalau nilainya sudah berubah lagi sebelum di-ACC. Alias berlaku
    per barang (varian kosong, variant = "*").
    """
    KOLOM = [("max_price", "Harga jual"), ("min_price", "Harga floor"), ("alias", "Alias"), ("aktif", "Aktif")]

    tiket = models.ForeignKey(Tiket, on_delete=models.CASCADE, related_name="usulan")
    varian = models.ForeignKey(VarianInfo, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    item_name = models.CharField(max_length=255)
    variant = models.CharField(max_length=255)
    kolom = models.CharField(max_length=12, choices=KOLOM)
    lama = models.TextField(blank=True, default="")
    baru = models.TextField(blank=True, default="")
    diubah = models.DateTimeField(auto_now=True)
    diterapkan = models.BooleanField(default=False)
    hasil = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        db_table = "master_tiket_usulan"
        ordering = ["item_name", "variant", "id"]
        constraints = [models.UniqueConstraint(fields=["tiket", "item_name", "variant", "kolom"],
                                               name="master_tiket_usulan_unik")]


class AkunKaryawan(models.Model):
    """Karyawan kasir (PIN) yang boleh masuk aplikasi operasional.

    Akun Django-nya dibuat sistem (ops-<id>, tanpa kata sandi). Masuknya hanya
    dengan PIN kasir, dari perangkat yang sudah disetujui pemilik.
    """
    worker_id = models.CharField(max_length=5, unique=True)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="akun_karyawan")
    peran = models.JSONField(default=list, blank=True)
    diubah = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "master_akun_karyawan"


class PerangkatOps(models.Model):
    """Perangkat (laptop/HP/tablet) yang boleh membuka aplikasi operasional.

    Perangkat baru otomatis terdaftar sebagai "menunggu" dengan kode pendek yang
    tampil di layarnya. Pemilik menyetujui kode itu di master. Sebelum disetujui,
    halaman masuk pun tidak tampil.
    """
    kunci = models.CharField(max_length=64, unique=True)
    kode = models.CharField(max_length=12, unique=True)
    nama = models.CharField(max_length=80, blank=True, default="")
    keterangan = models.CharField(max_length=200, blank=True, default="")
    disetujui = models.DateTimeField(null=True, blank=True)
    disetujui_oleh = models.CharField(max_length=150, blank=True, default="")
    dicabut = models.DateTimeField(null=True, blank=True)
    dibuat = models.DateTimeField(auto_now_add=True)
    terakhir = models.DateTimeField(null=True, blank=True)
    terakhir_akun = models.CharField(max_length=150, blank=True, default="")
    # Dikunci pemilik (mis. saat stock opname): hanya tugas hitung yang bisa dibuka.
    dikunci = models.BooleanField(default=False)
    kunci_alasan = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        db_table = "master_perangkat_ops"
        ordering = ["-dibuat"]

    @property
    def status(self):
        if self.dicabut:
            return "dicabut"
        return "disetujui" if self.disetujui else "menunggu"


class PermintaanAmbil(models.Model):
    """Barang yang terjual/dikirim dari gudang dan harus diambilkan kepala gudang.

    Total stok (kasir) sudah berkurang saat nota/transfer dibuat. Stok gudang baru
    berkurang saat kepala gudang (atau pemilik) mengonfirmasi "sudah diambil".
    Selama menunggu, jumlahnya dihitung sebagai "dipesan" supaya stok Toko tidak
    terlihat minus palsu.
    """
    SUMBER = [("nota_manual", "Nota manual"), ("transfer", "Transfer"), ("kasir", "Kasir")]
    STATUS = [("menunggu", "Menunggu diambil"), ("diambil", "Sudah diambil"), ("batal", "Batal")]

    dibuat = models.DateTimeField(auto_now_add=True, db_index=True)
    sumber = models.CharField(max_length=12, choices=SUMBER)
    referensi = models.CharField(max_length=60)
    nota_manual = models.ForeignKey("NotaManual", null=True, blank=True, on_delete=models.CASCADE, related_name="permintaan")
    transfer = models.ForeignKey("Transfer", null=True, blank=True, on_delete=models.CASCADE, related_name="permintaan")
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="permintaan_ambil")
    item_name = models.CharField(max_length=255)
    variant = models.CharField(max_length=255)
    lokasi = models.ForeignKey(Lokasi, on_delete=models.PROTECT, related_name="permintaan_ambil")
    jumlah = models.IntegerField()
    status = models.CharField(max_length=10, choices=STATUS, default="menunggu", db_index=True)
    diambil_jumlah = models.IntegerField(null=True, blank=True)
    diambil_lokasi = models.ForeignKey(Lokasi, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    diambil_oleh = models.CharField(max_length=150, blank=True, default="")
    diambil_waktu = models.DateTimeField(null=True, blank=True)
    oleh_pemilik = models.BooleanField(default=False)
    catatan = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        db_table = "master_permintaan_ambil"
        ordering = ["dibuat", "id"]

    @property
    def selisih(self):
        if self.diambil_jumlah is None:
            return 0
        return self.diambil_jumlah - self.jumlah


class PenerimaanRetur(models.Model):
    """Penerimaan barang retur/void dari kasir (event `refund_event` milik POS).

    POS hanya mencatat event retur tanpa mengubah stok (REFUND_DESIGN.md). Pemilik
    menerima barangnya di master dan menentukan barang ditaruh di mana; baru saat itu
    stok bertambah. Satu event hanya bisa diterima sekali.
    """
    refund_id = models.UUIDField(unique=True)
    sync_id = models.UUIDField(db_index=True)
    jenis = models.CharField(max_length=10)  # return | void
    waktu = models.DateTimeField(auto_now_add=True)
    pengguna = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    nama_pengguna = models.CharField(max_length=150, blank=True, default="")
    catatan = models.TextField(blank=True, default="")

    class Meta:
        db_table = "master_penerimaan_retur"
        ordering = ["-waktu", "-id"]


class PenerimaanReturBaris(models.Model):
    penerimaan = models.ForeignKey(PenerimaanRetur, on_delete=models.CASCADE, related_name="baris")
    varian = models.ForeignKey(VarianInfo, null=True, on_delete=models.SET_NULL)
    item_name = models.CharField(max_length=255)
    variant = models.CharField(max_length=255)
    jumlah = models.IntegerField()           # jumlah di event retur
    masuk = models.IntegerField(default=0)   # yang kembali ke stok
    rusak = models.IntegerField(default=0)   # tidak kembali ke stok
    lokasi = models.ForeignKey(Lokasi, null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        db_table = "master_penerimaan_retur_baris"


class PemasokBarang(models.Model):
    """Catatan "barang ini diambil dari mana / sama siapa", per barang (semua variannya).

    Melengkapi riwayat pembelian (PO) yang sudah tercatat otomatis: dipakai untuk barang
    yang belum pernah dibeli lewat master, atau untuk menyimpan catatan seperti nama sales,
    minimal order, atau harga patokan.
    """
    item_info = models.ForeignKey(ItemInfo, on_delete=models.CASCADE, related_name="pemasok")
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="barang")
    catatan = models.CharField(max_length=300, blank=True, default="")
    dibuat_oleh = models.CharField(max_length=150, blank=True, default="")
    dibuat_waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_pemasok_barang"
        ordering = ["supplier__nama"]
        constraints = [models.UniqueConstraint(fields=["item_info", "supplier"], name="master_pemasok_barang_unik")]


class KontakKaryawan(models.Model):
    """Nomor WhatsApp karyawan kasir, untuk tombol "Kirim WA" saat ada PIN baru.

    Disimpan di master (tabel worker milik kasir tidak diubah). Format 62xxxxxxxxxx.
    """
    worker_id = models.CharField(max_length=5, unique=True)
    wa = models.CharField(max_length=20)
    diubah = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "master_kontak_karyawan"


class PinTampil(models.Model):
    """PIN karyawan dalam bentuk terbaca, hanya selama perlu dibagikan.

    Kasir hanya menyimpan hash. Supaya pemilik bisa membagikan PIN baru (termasuk
    yang dibuat otomatis saat ganti PIN terjadwal), PIN itu disimpan di sini
    sampai `hapus_setelah`, lalu dihapus otomatis. Setelah itu PIN yang lupa
    hanya bisa di-reset, tidak bisa dilihat lagi.
    """
    worker_pin_id = models.BigIntegerField(unique=True)
    worker_id = models.CharField(max_length=5)
    pin = models.CharField(max_length=6)
    berlaku_mulai = models.DateTimeField()
    hapus_setelah = models.DateTimeField()
    dibuat = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_pin_tampil"
        ordering = ["berlaku_mulai", "worker_id"]


class PushKunci(models.Model):
    """Kunci VAPID untuk notifikasi web (aplikasi HP). Satu baris, dibuat otomatis saat pertama dipakai."""
    kunci_privat = models.TextField()
    kunci_publik = models.CharField(max_length=120)
    dibuat = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_push_kunci"


class PushLangganan(models.Model):
    """Satu HP/iPad yang menyalakan notifikasi untuk satu akun."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_master")
    endpoint = models.CharField(max_length=700, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=60)
    perangkat = models.CharField(max_length=120, blank=True, default="")
    dibuat = models.DateTimeField(auto_now_add=True)
    terakhir_ok = models.DateTimeField(null=True, blank=True)
    gagal = models.IntegerField(default=0)

    class Meta:
        db_table = "master_push_langganan"
        ordering = ["-dibuat"]


class PushTerkirim(models.Model):
    """Penanda permintaan ACC yang sudah diberitahukan, supaya tidak dikirim dua kali."""
    kunci = models.CharField(max_length=120, unique=True)
    waktu = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "master_push_terkirim"


class SetelanHp(models.Model):
    """Pilihan tampilan aplikasi HP per akun. Hanya mengatur tampilan, bukan hak.

    Simpel (untuk orang tua): beranda kas + transfer + ACC, Barang, dan Menu berisi transaksi.
    Lanjutan: semua menu sesuai hak akun."""
    MODE = [("simpel", "Simpel"), ("lanjutan", "Lanjutan")]
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="setelan_hp")
    mode = models.CharField(max_length=10, choices=MODE, default="lanjutan")

    class Meta:
        db_table = "master_setelan_hp"


class PasskeyHp(models.Model):
    """Passkey (Face ID / sidik jari) untuk masuk dan membuka kunci aplikasi HP. Hanya kunci publik."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="passkey_hp")
    credential_id = models.CharField(max_length=400, unique=True)
    kunci_publik = models.TextField()
    hitungan = models.BigIntegerField(default=0)
    nama = models.CharField(max_length=100, blank=True, default="")
    dibuat = models.DateTimeField(auto_now_add=True)
    terakhir = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "master_passkey_hp"
        ordering = ["-dibuat"]


class SyaratTitipan(models.Model):
    """Syarat satu varian barang titipan, berlaku mulai tanggal tertentu (riwayat tidak ditimpa).

    potongan_toko: bagian toko dari harga terjual (persen). Rahasia, hanya pemilik.
    diskon_maks: diskon terbesar yang diizinkan pemilik barang; floor dihitung dari sini.
    """
    varian = models.ForeignKey(VarianInfo, on_delete=models.CASCADE, related_name="syarat_titipan")
    potongan_toko = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    diskon_maks = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    berlaku_mulai = models.DateField()
    dibuat = models.DateTimeField(auto_now_add=True)
    dibuat_oleh = models.CharField(max_length=150, blank=True, default="")

    class Meta:
        db_table = "master_syarat_titipan"
        ordering = ["varian_id", "-berlaku_mulai", "-id"]
        constraints = [models.UniqueConstraint(fields=["varian", "berlaku_mulai"], name="master_syarat_titipan_unik")]


class SetoranTitipan(models.Model):
    """Setoran hasil penjualan barang titipan ke pemiliknya untuk satu periode.

    Isinya salinan perhitungan saat ditandai disetor, supaya tidak berubah walau
    data barang atau syarat diubah belakangan.
    """
    toko = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="setoran")
    dari = models.DateField()
    sampai = models.DateField()
    total_jual = models.BigIntegerField(default=0)
    total_retur = models.BigIntegerField(default=0)
    potongan = models.BigIntegerField(default=0)
    disetor = models.BigIntegerField(default=0)
    rincian = models.JSONField(default=list)
    catatan = models.CharField(max_length=300, blank=True, default="")
    dibuat = models.DateTimeField(auto_now_add=True)
    dibuat_oleh = models.CharField(max_length=150, blank=True, default="")

    class Meta:
        db_table = "master_setoran_titipan"
        ordering = ["-sampai", "-id"]


class Pelanggan(models.Model):
    """Pelanggan yang dikenal toko. `boleh_tempo` = boleh invoice (ngutang tanpa DP penuh), tetap ACC per nota."""
    nama = models.CharField(max_length=150)
    telepon = models.CharField(max_length=30, blank=True, default="", db_index=True)
    boleh_tempo = models.BooleanField(default=False)
    # Batas total piutang berjalan; kosong = tanpa batas (tetap ACC per nota).
    batas_piutang = models.BigIntegerField(null=True, blank=True)
    catatan = models.CharField(max_length=300, blank=True, default="")
    aktif = models.BooleanField(default=True)
    dibuat = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_pelanggan"
        ordering = ["nama", "id"]

    def __str__(self):
        return self.nama


class DaftarHitam(models.Model):
    """Pembeli yang tidak boleh COD lagi (keputusan 12 Nov 2026): pernah menolak bayar penuh saat barang diantar.

    Dikenali dari nomor HP (hanya angka, awalan 62 diganti 0). Pemilik bisa membukanya lagi dari master.
    """
    telepon = models.CharField(max_length=30, unique=True)
    nama = models.CharField(max_length=150, blank=True, default="")
    alasan = models.CharField(max_length=300, blank=True, default="")
    nomor_nota = models.CharField(max_length=40, blank=True, default="")
    aktif = models.BooleanField(default=True)
    dibuat = models.DateTimeField(auto_now_add=True)
    dibuka_oleh = models.CharField(max_length=150, blank=True, default="")
    dibuka_waktu = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "master_daftar_hitam"
        ordering = ["-dibuat"]

    def __str__(self):
        return f"{self.nama} {self.telepon}"


class Piutang(models.Model):
    """Nota yang belum selesai: belum lunas (DP/invoice), barang diambil nanti, atau barang dipesan.

    Satu baris per nota. Nota lunas yang barangnya langsung dibawa/diantar tidak punya baris ini.
    Sumbernya nota tulis tangan sekarang; nota kasir (sync_id) menyusul.
    """
    BARANG = [("bawa", "Dibawa sekarang"), ("antar", "Diantar"), ("ambil", "Ambil nanti di toko"), ("pesan", "Pesan dulu")]
    ACC = [("", "Tidak perlu"), ("menunggu", "Menunggu ACC"), ("disetujui", "Disetujui"), ("ditolak", "Ditolak")]
    JENIS_ACC = [("", "-"), ("invoice", "Invoice / ngutang"), ("titip", "Titip barang"), ("sop", "Melanggar SOP")]
    # Jenis nota diproses (keputusan 12 Nov 2026): pesanan (DP >= minimal), titipan (wajib lunas + ACC),
    # COD (diantar, sisa ditagih di tempat, tidak boleh jadi utang), invoice (pelanggan tempo + ACC).
    JENIS = [("pesanan", "Pesanan"), ("titipan", "Titipan"), ("cod", "COD"), ("invoice", "Invoice")]

    nota_manual = models.OneToOneField("NotaManual", null=True, blank=True, on_delete=models.CASCADE, related_name="piutang")
    kasir_sync_id = models.UUIDField(null=True, blank=True, unique=True)
    toko = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="piutang")
    nomor = models.CharField(max_length=40)
    tanggal = models.DateField(db_index=True)
    pelanggan = models.ForeignKey(Pelanggan, null=True, blank=True, on_delete=models.SET_NULL, related_name="piutang")
    nama = models.CharField(max_length=150)
    telepon = models.CharField(max_length=30, blank=True, default="")
    total = models.BigIntegerField()
    dibayar = models.BigIntegerField(default=0)
    jatuh_tempo = models.DateField(null=True, blank=True)
    status_barang = models.CharField(max_length=10, choices=BARANG, default="bawa")
    jenis = models.CharField(max_length=10, choices=JENIS, blank=True, default="", db_index=True)
    # Barang yang dikembalikan pembeli (retur kasir, mis. COD dibawa pulang) mengurangi tagihan;
    # uang_kembali = uang yang dikembalikan ke pembeli lewat event retur yang sama.
    potongan_retur = models.BigIntegerField(default=0)
    uang_kembali = models.BigIntegerField(default=0)
    # Nota masa uji yang dibuat dengan aturan lama (sebelum 12 Nov 2026): dibatalkan lalu diinput ulang.
    aturan_lama = models.BooleanField(default=False)
    # Stok barang "pesan dulu" baru berkurang saat diserahkan.
    stok_dikurangi = models.BooleanField(default=True)
    barang_selesai = models.DateTimeField(null=True, blank=True)
    barang_selesai_oleh = models.CharField(max_length=150, blank=True, default="")
    jenis_acc = models.CharField(max_length=10, choices=JENIS_ACC, blank=True, default="")
    acc_status = models.CharField(max_length=10, choices=ACC, blank=True, default="", db_index=True)
    acc_oleh = models.CharField(max_length=150, blank=True, default="")
    acc_waktu = models.DateTimeField(null=True, blank=True)
    acc_catatan = models.CharField(max_length=300, blank=True, default="")
    batal = models.BooleanField(default=False)
    dibuat = models.DateTimeField(auto_now_add=True)
    dibuat_oleh = models.CharField(max_length=150, blank=True, default="")

    class Meta:
        db_table = "master_piutang"
        ordering = ["-tanggal", "-id"]

    @property
    def tagihan(self):
        """Total setelah barang yang dikembalikan."""
        return max(0, self.total - self.potongan_retur)

    @property
    def dibayar_bersih(self):
        return self.dibayar - self.uang_kembali

    @property
    def sisa(self):
        return max(0, self.tagihan - self.dibayar_bersih)

    @property
    def lunas(self):
        return self.dibayar_bersih >= self.tagihan

    @property
    def barang_tertunda(self):
        return self.status_barang in ("ambil", "pesan") and self.barang_selesai is None


class PembayaranPiutang(models.Model):
    """Satu kali pembayaran (DP, cicilan, pelunasan) untuk satu piutang."""
    CARA = [("cash", "Tunai"), ("bank_transfer", "Transfer"), ("edc", "EDC"), ("campur", "Campur"), ("lainnya", "Lainnya")]
    SUMBER = [("master", "Master"), ("hp", "HP"), ("kasir", "Kasir")]

    piutang = models.ForeignKey(Piutang, on_delete=models.CASCADE, related_name="pembayaran")
    waktu = models.DateTimeField(db_index=True)
    jumlah = models.BigIntegerField()
    cara = models.CharField(max_length=20, choices=CARA, default="cash")
    catatan = models.CharField(max_length=300, blank=True, default="")
    oleh = models.CharField(max_length=150, blank=True, default="")
    sumber = models.CharField(max_length=10, choices=SUMBER, default="master")
    dibuat = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_pembayaran_piutang"
        ordering = ["waktu", "id"]


class BuktiDicek(models.Model):
    """Bukti transfer yang sudah dicek pemilik di mutasi rekening (permintaan pemilik, 6 Nov 2026).

    Satu baris per bukti (`pos.PaymentProof.proof_id`). Tabel bukti milik POS tidak diubah;
    tanda cek disimpan di master. Batal cek = baris dihapus (tercatat di log).
    """
    proof_id = models.UUIDField(unique=True)
    oleh = models.CharField(max_length=150)
    waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_bukti_dicek"


class KategoriBiaya(models.Model):
    """Kategori pengeluaran toko, diisi sendiri oleh pemilik (rancangan pembukuan 7 Nov 2026).

    Juga dipakai sebagai pilihan "uang keluar" di tablet. `biaya_usaha` = dihitung
    sebagai biaya di laporan; yang bukan (diambil pemilik, bayar supplier) tetap
    dicatat tapi dipisah.
    """
    nama = models.CharField(max_length=40, unique=True)
    biaya_usaha = models.BooleanField(default=True)
    aktif = models.BooleanField(default=True)
    urutan = models.IntegerField(default=0)

    class Meta:
        db_table = "master_kategori_biaya"
        ordering = ["urutan", "nama"]

    def __str__(self):
        return self.nama


class Biaya(models.Model):
    """Satu pengeluaran toko.

    Uang keluar dari laci di tablet ikut tercatat di sini (ditautkan lewat
    `gerak_id` ke `kas_gerak`, tabel POS tidak diubah). Yang dicatat kasir wajib
    ACC; yang dicatat pemilik (master/HP) langsung disetujui. Uang laci yang
    ditolak tetap keluar dari kas, dan menjadi tanggungan pencatatnya sampai
    diganti.
    """
    SUMBER = [("laci", "Laci kasir"), ("luar_laci", "Tunai luar laci")]
    STATUS = [("menunggu", "Menunggu ACC"), ("disetujui", "Disetujui"), ("ditolak", "Ditolak"),
              ("batal", "Dibatalkan")]

    toko = models.ForeignKey(Toko, on_delete=models.PROTECT, related_name="biaya", null=True)
    tanggal = models.DateField(db_index=True)
    kategori = models.CharField(max_length=40)
    jumlah = models.BigIntegerField()
    sumber = models.CharField(max_length=20, choices=SUMBER, default="luar_laci")
    keterangan = models.CharField(max_length=300, blank=True, default="")
    status = models.CharField(max_length=10, choices=STATUS, default="menunggu", db_index=True)
    gerak_id = models.UUIDField(null=True, blank=True, unique=True)
    dicatat_oleh = models.CharField(max_length=150, blank=True, default="")
    worker_id = models.CharField(max_length=5, blank=True, default="")
    dicatat_waktu = models.DateTimeField(default=timezone.now)
    acc_oleh = models.CharField(max_length=150, blank=True, default="")
    acc_waktu = models.DateTimeField(null=True, blank=True)
    alasan = models.CharField(max_length=300, blank=True, default="")
    # Uang laci yang ditolak: sudah diganti oleh pencatatnya?
    diganti = models.BooleanField(default=False)
    diganti_waktu = models.DateTimeField(null=True, blank=True)
    diganti_oleh = models.CharField(max_length=150, blank=True, default="")
    # Foto nota (opsional). KEY di storage, bukan URL (sama seperti foto faktur).
    foto_key = models.CharField(max_length=300, blank=True, default="")
    foto_type = models.CharField(max_length=60, blank=True, default="")

    class Meta:
        db_table = "master_biaya"
        ordering = ["-tanggal", "-dicatat_waktu"]

    @property
    def perlu_diganti(self):
        return self.status == "ditolak" and self.sumber == "laci" and not self.diganti


class SesiOpname(models.Model):
    """Opname besar (keputusan pemilik 9 Nov 2026): banyak tugas hitung paralel, satu ACC.

    Hitungan dicatat per tempat (lokasi + rak) dan DIJUMLAH per barang per lokasi di seluruh
    sesi; selisih dihitung sekali saat ACC. Jadi barang yang sama di rak berbeda, atau
    dihitung dua orang di tempat berbeda, tidak saling menimpa.
    """
    STATUS = [("buka", "Sedang dihitung"), ("disetujui", "Disetujui"), ("batal", "Dibatalkan")]

    nama = models.CharField(max_length=100)
    status = models.CharField(max_length=10, choices=STATUS, default="buka", db_index=True)
    dibuka_oleh = models.CharField(max_length=150)
    dibuka_waktu = models.DateTimeField(auto_now_add=True)
    diputus_oleh = models.CharField(max_length=150, blank=True, default="")
    diputus_waktu = models.DateTimeField(null=True, blank=True)
    # Varian yang dinonaktifkan saat ACC (dipilih pemilik di daftar "belum dihitung").
    nonaktifkan = models.JSONField(default=list, blank=True)
    # Setiap baris selisih wajib diberi alasan sebelum ACC. Mati untuk opname pemutihan (Des 2026).
    alasan_wajib = models.BooleanField(default=False)
    # Lanjutan (23 Des 2026): barang yang stoknya diperbarui (hitungan di-ACC di sesi lain / tugas hitung) sejak
    # tanggal ini di lokasi itu dianggap sudah dihitung: tidak masuk Belum dihitung dan Perlu dicek. Kosong = semua.
    dihitung_sejak = models.DateField(null=True, blank=True)

    class Meta:
        db_table = "master_sesi_opname"
        ordering = ["-id"]

    def __str__(self):
        return self.nama


class HitungTempat(models.Model):
    """Satu hitungan: barang X di lokasi L, rak R, jumlah N. Tiket kosong = ditetapkan pemilik (mis. dianggap 0)."""
    sesi = models.ForeignKey(SesiOpname, on_delete=models.CASCADE, related_name="hitungan")
    tiket = models.ForeignKey(Tiket, null=True, blank=True, on_delete=models.CASCADE, related_name="hitungan")
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="hitung_tempat")
    lokasi = models.ForeignKey(Lokasi, on_delete=models.PROTECT, related_name="+")
    rak = models.ForeignKey(Rak, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    jumlah = models.IntegerField()
    oleh = models.CharField(max_length=150)
    waktu = models.DateTimeField()
    catatan = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        db_table = "master_hitung_tempat"
        ordering = ["id"]
        indexes = [models.Index(fields=["sesi", "varian"], name="master_hitung_tempat_sv")]


class SesiHasil(models.Model):
    """Hasil ACC per barang per lokasi: dasar nilai stok sesudah opname."""
    sesi = models.ForeignKey(SesiOpname, on_delete=models.CASCADE, related_name="hasil")
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="+")
    lokasi = models.ForeignKey(Lokasi, on_delete=models.PROTECT, related_name="+")
    sistem = models.IntegerField()
    hitung = models.IntegerField()
    modal = models.IntegerField(null=True, blank=True)

    class Meta:
        db_table = "master_sesi_hasil"
        ordering = ["id"]


class SesiCek(models.Model):
    """Perlu dicek (23 Des 2026): barang yang stoknya tercatat di satu lokasi tapi tidak dihitung saat sesi di-ACC.
    Stoknya tidak diubah; daftar ini untuk dicek apa barangnya benar ada, dan bisa dijadikan tugas hitung."""
    sesi = models.ForeignKey(SesiOpname, on_delete=models.CASCADE, related_name="perlu_dicek")
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="+")
    lokasi = models.ForeignKey(Lokasi, on_delete=models.PROTECT, related_name="+")
    sistem = models.IntegerField()
    tiket = models.ForeignKey(Tiket, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        db_table = "master_sesi_cek"
        ordering = ["id"]


class PeriksaUlang(models.Model):
    """Hitung ulang oleh pemeriksa (pemilik/Mama) untuk satu barang di satu lokasi.

    Terpisah dari HitungTempat: pemeriksa tidak dianggap "dihitung dua kali", dan angkanya
    menjadi hitungan final saat ACC. `awal` = jumlah hitungan karyawan saat ulang diisi,
    `penghitung` = nama mereka, untuk melihat pola akurasi per orang dan per lokasi.
    """
    ALASAN = [("manual", "Dipilih"), ("acak", "Acak"), ("rawan", "Barang rawan")]

    sesi = models.ForeignKey(SesiOpname, on_delete=models.CASCADE, related_name="periksa")
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="+")
    lokasi = models.ForeignKey(Lokasi, on_delete=models.PROTECT, related_name="+")
    alasan_pilih = models.CharField(max_length=10, choices=ALASAN, default="manual")
    dipilih_oleh = models.CharField(max_length=150, blank=True, default="")
    dipilih_waktu = models.DateTimeField(auto_now_add=True)
    awal = models.IntegerField(null=True, blank=True)
    ulang = models.IntegerField(null=True, blank=True)
    penghitung = models.CharField(max_length=300, blank=True, default="")
    diisi_oleh = models.CharField(max_length=150, blank=True, default="")
    diisi_waktu = models.DateTimeField(null=True, blank=True)
    catatan = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        db_table = "master_periksa_ulang"
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["sesi", "varian", "lokasi"], name="master_periksa_ulang_unik")]


class RakSelesai(models.Model):
    """Rak yang ditandai "selesai dihitung" dalam sesi opname (23 Nov 2026).

    Selama sesi buka, rak ini dibekukan: tugas lain tidak bisa menambah hitungan di rak itu (mencegah dihitung
    dua kali) dan usulan pindah rak / isi cell yang menyentuhnya ditolak. Yang menandai boleh membuka lagi
    sebelum tugasnya dikirim; sesudahnya hanya pemilik. Lepas sendiri saat sesi di-ACC / dibatalkan.
    """
    sesi = models.ForeignKey(SesiOpname, on_delete=models.CASCADE, related_name="rak_selesai")
    rak = models.ForeignKey(Rak, on_delete=models.CASCADE, related_name="+")
    lokasi = models.ForeignKey(Lokasi, on_delete=models.PROTECT, related_name="+")
    tiket = models.ForeignKey(Tiket, null=True, blank=True, on_delete=models.SET_NULL, related_name="rak_selesai")
    oleh = models.CharField(max_length=150)
    waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_rak_selesai"
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["sesi", "rak"], name="master_rak_selesai_unik")]


class KodeRakCadangan(models.Model):
    """Kode rak / posisi lantai yang dicadangkan untuk satu karyawan di satu lokasi selama sesi opname (22 Des 2026).

    Tablet gudang membuat rak tanpa sinyal memakai kode ini, jadi kodenya sudah final (stiker langsung benar) dan
    dua tablet tanpa sinyal tidak pernah membuat kode yang sama. Kode yang dicadangkan dilewati penomoran otomatis.
    dipakai terisi = raknya sudah dibuat (kiriman ulang dari tablet dijawab sukses, tidak dobel). Semua cadangan
    dilepas saat sesi ditutup atau karyawan tidak punya tugas terbuka lagi di lokasi itu."""
    lokasi = models.ForeignKey(Lokasi, on_delete=models.CASCADE, related_name="kode_cadangan")
    untuk = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="kode_rak_cadangan")
    sesi = models.ForeignKey(SesiOpname, null=True, blank=True, on_delete=models.CASCADE, related_name="kode_cadangan")
    kode = models.CharField(max_length=20, unique=True)
    huruf = models.CharField(max_length=1)          # R = rak, L = posisi lantai
    dipakai = models.DateTimeField(null=True, blank=True)
    dibuat = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_kode_rak_cadangan"
        ordering = ["id"]


class SesiHarga(models.Model):
    """Draf modal / harga jual / floor baru dari sesi opname, diterapkan sekaligus saat ACC.

    Nilai per kelipatan (sama seperti Item). Kosong = nilai sekarang tetap. Modal baru mengisi
    modal terakhir DAN modal rata (keputusan pemilik 11 Nov 2026)."""
    sesi = models.ForeignKey(SesiOpname, on_delete=models.CASCADE, related_name="harga")
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="+")
    modal = models.IntegerField(null=True, blank=True)
    jual = models.IntegerField(null=True, blank=True)
    floor = models.IntegerField(null=True, blank=True)
    diisi_oleh = models.CharField(max_length=150, blank=True, default="")
    diisi_waktu = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "master_sesi_harga"
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["sesi", "varian"], name="master_sesi_harga_unik")]


class AlasanSelisih(models.Model):
    """Alasan selisih satu barang di satu lokasi (wajib kalau `SesiOpname.alasan_wajib`)."""
    PILIHAN = [
        ("rusak", "Rusak"), ("dipakai", "Dipakai toko"), ("tanpa_catatan", "Diambil tanpa catatan"),
        ("salah_hitung", "Salah hitung sebelumnya"), ("salah_jual", "Salah input jual"), ("tidak_tahu", "Tidak tahu"),
    ]
    sesi = models.ForeignKey(SesiOpname, on_delete=models.CASCADE, related_name="alasan")
    varian = models.ForeignKey(VarianInfo, on_delete=models.PROTECT, related_name="+")
    lokasi = models.ForeignKey(Lokasi, on_delete=models.PROTECT, related_name="+")
    alasan = models.CharField(max_length=20, choices=PILIHAN)
    catatan = models.CharField(max_length=200, blank=True, default="")
    oleh = models.CharField(max_length=150, blank=True, default="")
    waktu = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "master_alasan_selisih"
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["sesi", "varian", "lokasi"], name="master_alasan_selisih_unik")]


class VarianRak(models.Model):
    """Rak TAMBAHAN satu barang (selain rak utama `VarianInfo.rak`), diisi dari opname sesi:
    barang yang sama ada di rak pajangan toko dan rak gudang, atau terpaksa di rak lain.
    Rak utama tetap dipakai ambil barang, cari, dan lingkup tugas."""
    varian = models.ForeignKey(VarianInfo, on_delete=models.CASCADE, related_name="tempat_rak")
    rak = models.ForeignKey(Rak, on_delete=models.CASCADE, related_name="isi_varian")

    class Meta:
        db_table = "master_varian_rak"
        constraints = [models.UniqueConstraint(fields=["varian", "rak"], name="master_varian_rak_unik")]


class Siapkan(models.Model):
    """Nota kasir yang barangnya sedang disiapkan (transaksi berlangsung, keputusan pemilik 11 Nov 2026).

    Dibuat otomatis untuk setiap nota kasir (pelayan wajib menyiapkan barang yang ia jual). Barang
    dikelompokkan per lokasi (SiapkanTugas); tiap kelompok ditugaskan ke satu karyawan lapangan atau
    disiapkan pelayan sendiri, lalu dicentang diserahkan. Belum mengurangi stok per lokasi: itu baru
    setelah opname (stok per lokasi sudah benar).
    """
    STATUS = [("menunggu", "Disiapkan"), ("selesai", "Diserahkan"), ("batal", "Batal")]

    sync_id = models.UUIDField(unique=True)
    nomor = models.CharField(max_length=20, blank=True, default="")
    waktu_nota = models.DateTimeField(db_index=True)
    kasir_id = models.CharField(max_length=10, blank=True, default="")
    kasir_nama = models.CharField(max_length=100, blank=True, default="")
    pelanggan = models.CharField(max_length=150, blank=True, default="")
    cara = models.CharField(max_length=10, blank=True, default="bawa")   # bawa / antar (status barang nota)
    status = models.CharField(max_length=10, choices=STATUS, default="menunggu", db_index=True)
    selesai_waktu = models.DateTimeField(null=True, blank=True)
    selesai_oleh = models.CharField(max_length=150, blank=True, default="")

    class Meta:
        db_table = "master_siapkan"
        ordering = ["-waktu_nota"]


class SiapkanTugas(models.Model):
    """Satu kelompok barang satu lokasi dalam satu nota: siapa yang mengambil dan sudah diserahkan atau belum.

    `lokasi` kosong = lokasi barang belum diketahui (rak belum diatur). `rekomendasi` = pilihan sistem saat
    ditugaskan; `ikut_rekomendasi` False berarti pelayan memilih orang lain (tercatat).
    """
    STATUS = [("menunggu", "Belum ditugaskan"), ("diambil", "Sedang diambil"), ("selesai", "Diserahkan"), ("batal", "Batal")]

    siapkan = models.ForeignKey(Siapkan, on_delete=models.CASCADE, related_name="tugas")
    lokasi = models.ForeignKey(Lokasi, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    # PIC area barang kelompok ini (rak -> PIC rak / PIC lokasi). Kosong = barang tanpa rak.
    pic = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    pengambil = models.ForeignKey(KaryawanLapangan, null=True, blank=True, on_delete=models.PROTECT, related_name="tugas_siapkan")
    sendiri = models.BooleanField(default=False)   # disiapkan pelayan sendiri, tanpa karyawan lapangan
    rekomendasi = models.ForeignKey(KaryawanLapangan, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    ikut_rekomendasi = models.BooleanField(default=True)
    status = models.CharField(max_length=10, choices=STATUS, default="menunggu", db_index=True)
    ditugaskan_waktu = models.DateTimeField(null=True, blank=True, db_index=True)
    ditugaskan_oleh = models.CharField(max_length=150, blank=True, default="")
    selesai_waktu = models.DateTimeField(null=True, blank=True)
    selesai_oleh = models.CharField(max_length=150, blank=True, default="")
    # Diserahkan dengan PIN orang lain, bukan kasir pembuat nota.
    diambil_alih = models.BooleanField(default=False)
    perangkat = models.CharField(max_length=100, blank=True, default="")

    class Meta:
        db_table = "master_siapkan_tugas"
        ordering = ["id"]


class SiapkanAnggota(models.Model):
    """Orang yang ikut menyiapkan satu kelompok barang (12 Nov 2026): 30 zak semen tidak dimuat satu orang.

    Peran: muat (menyiapkan / memuat), antar (ikut mengantar: muat + bongkar), sopir (menyetir, juga memuat).
    Beban satu tugas dibagi rata ke anggotanya; bobot per peran menyusul (sesi bobot bersama pemilik).
    """
    PERAN = [("muat", "Muat"), ("antar", "Ikut antar"), ("sopir", "Sopir")]

    tugas = models.ForeignKey(SiapkanTugas, on_delete=models.CASCADE, related_name="anggota")
    karyawan = models.ForeignKey(KaryawanLapangan, on_delete=models.PROTECT, related_name="anggota_siapkan")
    peran = models.CharField(max_length=10, choices=PERAN, default="muat")
    # Orang ini yang direkomendasikan sistem saat ia dipilih (False = pelayan memilih orang lain).
    ikut_rekomendasi = models.BooleanField(default=True)
    dibuat = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_siapkan_anggota"
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["tugas", "karyawan"], name="siapkan_anggota_unik")]


class SiapkanBaris(models.Model):
    tugas = models.ForeignKey(SiapkanTugas, on_delete=models.CASCADE, related_name="baris")
    varian = models.ForeignKey(VarianInfo, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    item_name = models.CharField(max_length=255)
    variant = models.CharField(max_length=255)
    jumlah = models.IntegerField()

    class Meta:
        db_table = "master_siapkan_baris"
        ordering = ["id"]


class SiapkanLewat(models.Model):
    """Karyawan lapangan yang dilewati saat menugaskan (tidak ada / sedang tugas lain / menolak).
    Bahan evaluasi pemilik; dibaca sebagai pola (per pencatat), bukan satu kejadian."""
    ALASAN = [("tidak_ada", "Tidak ada di tempat"), ("sibuk", "Sedang tugas lain"), ("menolak", "Menolak")]

    tugas = models.ForeignKey(SiapkanTugas, on_delete=models.CASCADE, related_name="lewat")
    karyawan = models.ForeignKey(KaryawanLapangan, on_delete=models.CASCADE, related_name="dilewati")
    alasan = models.CharField(max_length=10, choices=ALASAN)
    waktu = models.DateTimeField(auto_now_add=True)
    oleh = models.CharField(max_length=150)
    perangkat = models.CharField(max_length=100, blank=True, default="")

    class Meta:
        db_table = "master_siapkan_lewat"
        ordering = ["id"]


class GajiKaryawan(models.Model):
    """Aturan gaji satu orang: pelayan (pos.Worker, lewat worker_id) atau karyawan lapangan.

    Hanya pemilik yang melihat (hak `gaji`). Bonus belum (aturannya mulai Januari 2027)."""
    PERIODE = [("harian", "Harian"), ("mingguan", "Mingguan"), ("bulanan", "Bulanan")]
    CARA_TUNJANGAN = [("tetap", "Tetap per periode"), ("per_hari", "Per hari masuk")]
    HARI = [(0, "Senin"), (1, "Selasa"), (2, "Rabu"), (3, "Kamis"), (4, "Jumat"), (5, "Sabtu"), (6, "Minggu")]

    worker_id = models.CharField(max_length=5, blank=True, default="", db_index=True)
    lapangan = models.OneToOneField(KaryawanLapangan, null=True, blank=True, on_delete=models.CASCADE,
                                    related_name="gaji")
    nama = models.CharField(max_length=60)
    toko = models.ForeignKey(Toko, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    pokok = models.BigIntegerField(default=0)
    tunjangan = models.BigIntegerField(default=0)
    cara_tunjangan = models.CharField(max_length=10, choices=CARA_TUNJANGAN, default="tetap")
    periode = models.CharField(max_length=10, choices=PERIODE, default="bulanan")
    hari_gajian = models.SmallIntegerField(null=True, blank=True, choices=HARI)
    tanggal_gajian = models.SmallIntegerField(null=True, blank=True)
    aktif = models.BooleanField(default=True)
    catatan = models.CharField(max_length=200, blank=True, default="")
    diubah = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "master_gaji_karyawan"
        ordering = ["nama"]


class BayarGaji(models.Model):
    """Satu pembayaran gaji untuk satu tanggal gajian. Uangnya tercatat sebagai Biaya kategori Gaji."""
    gaji = models.ForeignKey(GajiKaryawan, on_delete=models.PROTECT, related_name="bayar")
    tanggal_gajian = models.DateField()
    pokok = models.BigIntegerField()
    tunjangan = models.BigIntegerField()
    hari_masuk = models.SmallIntegerField(null=True, blank=True)
    jumlah = models.BigIntegerField()
    biaya = models.ForeignKey("Biaya", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    dibayar_oleh = models.CharField(max_length=150, blank=True, default="")
    waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "master_bayar_gaji"
        ordering = ["-tanggal_gajian", "-id"]
        constraints = [models.UniqueConstraint(fields=["gaji", "tanggal_gajian"], name="master_bayar_gaji_unik")]


# ---------------------------------------------------------------------------
# Performa server (14 Des 2026). Ditulis config/performa.py (semua layanan) dan master_jadwal.
# ---------------------------------------------------------------------------


class PerformaMenit(models.Model):
    """Ringkasan permintaan per menit per layanan."""
    waktu = models.DateTimeField()
    layanan = models.CharField(max_length=10)
    jumlah = models.IntegerField(default=0)
    total_ms = models.BigIntegerField(default=0)
    maks_ms = models.IntegerField(default=0)
    lambat = models.IntegerField(default=0)
    jml_query = models.IntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["waktu", "layanan"], name="performa_menit_unik")]
        indexes = [models.Index(fields=["waktu"])]


class PerformaLambat(models.Model):
    """Satu permintaan yang lambat (>= 500 ms) atau error 5xx."""
    waktu = models.DateTimeField(db_index=True)
    layanan = models.CharField(max_length=10)
    metode = models.CharField(max_length=8)
    alamat = models.CharField(max_length=200)
    status = models.IntegerField()
    ms = models.IntegerField()
    jml_query = models.IntegerField(default=0)
    query_terlama = models.TextField(blank=True, default="")   # JSON [{ms, sql}] tanpa nilai parameter


class PerformaServer(models.Model):
    """Contoh keadaan server tiap menit (dari penjadwal): beban, CPU, RAM, disk, database."""
    waktu = models.DateTimeField(db_index=True)
    beban = models.FloatField(null=True)
    cpu = models.FloatField(null=True)
    ram_pakai_mb = models.IntegerField(null=True)
    ram_total_mb = models.IntegerField(null=True)
    disk_bebas_gb = models.FloatField(null=True)
    db_mb = models.IntegerField(null=True)
    koneksi_db = models.IntegerField(null=True)


class ErrorServer(models.Model):
    """Error server (14 Des 2026), ditulis config/catat.py. Error yang sama digabung per sidik."""
    sidik = models.CharField(max_length=40, unique=True)
    layanan = models.CharField(max_length=10)
    sumber = models.CharField(max_length=100, blank=True)
    metode = models.CharField(max_length=8, blank=True)
    alamat = models.CharField(max_length=200, blank=True)
    alamat_terakhir = models.CharField(max_length=300, blank=True)
    status = models.IntegerField(null=True)
    jenis = models.CharField(max_length=100, blank=True)
    pesan = models.TextField(blank=True)
    jejak = models.TextField(blank=True)
    akun = models.CharField(max_length=150, blank=True)
    asal = models.CharField(max_length=64, blank=True)
    pertama = models.DateTimeField()
    terakhir = models.DateTimeField(db_index=True)
    jumlah = models.IntegerField(default=1)
    selesai = models.BooleanField(default=False)


class KejadianKeamanan(models.Model):
    """PIN salah/terkunci, login gagal, akses ditolak; diringkas per jendela 10 menit (14 Des 2026)."""
    JENIS = [("pin_salah", "PIN salah"), ("pin_terkunci", "PIN terkunci (10x salah)"),
             ("login_gagal", "Login gagal"), ("akses_ditolak", "Akses ditolak")]
    jendela = models.DateTimeField(db_index=True)
    jenis = models.CharField(max_length=20, choices=JENIS)
    layanan = models.CharField(max_length=10)
    asal = models.CharField(max_length=64, blank=True)
    sasaran = models.CharField(max_length=150, blank=True)
    akun = models.CharField(max_length=150, blank=True)
    jumlah = models.IntegerField(default=1)
    terakhir = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["jendela", "jenis", "layanan", "asal", "sasaran"],
                                               name="keamanan_jendela_unik")]

