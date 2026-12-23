"""Tiket admin: izin sementara untuk mengajukan pindah stok antar lokasi dan perubahan rak.

- Pemilik membuka tiket untuk satu akun admin, dengan tujuan dan batas waktu.
- Selama tiket terbuka dan belum lewat batas, admin boleh menambah usulan
  (boleh massal: satu rak atau satu kategori sekaligus). Di luar itu tidak bisa input apa pun.
- Admin mengirim tiket. Pemilik memeriksa per baris, boleh mengubah jumlah/tujuan,
  lalu ACC baris yang dipilih. Baru saat itu stok per lokasi dan rak berubah.
- Total stok (kasir) tidak pernah berubah lewat tiket.
"""
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from pos.models import Item

from master.layanan import inti as layanan
from master.layanan.inti import Tolak, baca_angka, rapikan_teks
from master.layanan.satuan import baca_qty
from master.layanan.lokasi import baca, jumlah_gudang, lokasi_toko, pindah, stok_di
from master.models import Rak, Tiket, TiketBaris, VarianInfo

HAK_BUKA = "kelola_lokasi"
HAK_PINDAH = "ops_tiket_pindah"
HAK_RAK = "ops_tiket_rak"


def jenis_untuk(hak):
    """Jenis tiket yang bisa dikerjakan akun dengan hak ini."""
    from master.akun.akses import HAK_TIKET_BARANG, HAK_TIKET_LOKASI
    return [j for j, perlu in (("lokasi", HAK_TIKET_LOKASI), ("barang", HAK_TIKET_BARANG), ("hitung", {"gudang_hitung"}))
            if hak & perlu]


def izin_barang_untuk(hak):
    """Izin tiket data barang (harga/alias/aktif) yang dimiliki akun ini."""
    from master.akun.akses import HAK_IZIN_BARANG
    return [i for i, h in HAK_IZIN_BARANG.items() if h in hak]


def peringatan_pic(t):
    """Penghitung tidak menghitung lokasinya sendiri (rancangan tanggung jawab barang, 9 Nov 2026)."""
    if t.jenis != "hitung":
        return ""
    from master.models import Lokasi
    l = Lokasi.objects.filter(pk=(t.saring or {}).get("lokasi") or 0).first()
    if l is not None and l.pic_id and l.pic_id == t.untuk_id:
        nama = t.untuk.first_name or t.untuk.username
        return (f"{nama} adalah PIC {l.nama}. Sebaiknya lokasi ini dihitung orang lain; "
                "batalkan tugas ini kalau tidak disengaja.")
    return ""


# ---------------------------------------------------------------------------
# Pemilik
# ---------------------------------------------------------------------------


def _waktu(teks, label):
    if teks in (None, ""):
        return None
    if isinstance(teks, str):
        try:
            teks = datetime.fromisoformat(teks.strip())
        except ValueError:
            raise Tolak(f"{label} tidak terbaca.") from None
    if timezone.is_naive(teks):
        teks = timezone.make_aware(teks, timezone.get_current_timezone())
    return teks


def buka(pengguna, *, untuk, tujuan, batas, lingkup="", hak, jenis="lokasi", izin=None, kategori=(), brand=(),
         lokasi=None, rak=(), sesi=None, varian=(), mulai=None, posisi=True, wajib=True):
    """Buka tiket. Jenis "lokasi" (pindah stok/rak) atau "barang" (usul harga, alias, aktif)."""
    from master.akun.akses import hak_pengguna
    from master.layanan import tiket_barang
    if HAK_BUKA not in hak:
        raise Tolak("Akun ini tidak boleh membuka tiket.")
    if jenis not in ("lokasi", "barang", "hitung"):
        raise Tolak("Jenis tiket tidak dikenal.")
    tujuan = rapikan_teks(tujuan)[:300]
    if not tujuan:
        raise Tolak("Isi tujuan tiket, mis. 'rotasi sanitary dari Gudang A ke Gudang B'.")
    hak_untuk = hak_pengguna(untuk) if untuk is not None else set()
    if untuk is None or "gudang" not in hak_untuk or jenis not in jenis_untuk(hak_untuk):
        raise Tolak("Pilih akun yang punya hak mengerjakan tiket jenis ini.")
    izin_bersih, saring = [], {}
    if jenis == "barang":
        izin_bersih = tiket_barang.bersihkan_izin(izin)
        kurang = [i for i in izin_bersih if i not in izin_barang_untuk(hak_untuk)]
        if kurang:
            nama = untuk.first_name or untuk.username
            raise Tolak(f"{nama} tidak punya hak mengusulkan {', '.join(kurang)}. Atur haknya di Karyawan & hak akses.")
        saring = tiket_barang.bersihkan_saring(kategori, brand)
    if jenis == "hitung":
        if "opname" not in hak:
            raise Tolak("Akun ini tidak boleh membuka tugas hitung.")
        from master.models import Lokasi
        l = Lokasi.objects.filter(pk=lokasi if str(lokasi or "").isdigit() else 0, aktif=True).first()
        if l is None:
            raise Tolak("Pilih lokasi yang dihitung.")
        rak_ada = set(Rak.objects.values_list("kode", flat=True))
        from master.layanan.rak import uraikan
        saring = {"lokasi": l.pk, "rak": sorted({r for r in uraikan(rak) if r in rak_ada}),
                  "kategori": tiket_barang.bersihkan_saring(kategori, ())["kategori"]}
        if varian:
            # Hitung ulang barang tertentu (dari daftar "belum dihitung" sesi opname).
            saring["varian"] = sorted(set(VarianInfo.objects.filter(pk__in=[int(x) for x in varian if str(x).isdigit()])
                                          .values_list("pk", flat=True)))
        if sesi is not None and sesi.status != "buka":
            raise Tolak("Sesi opname itu sudah ditutup.")
        if sesi is None:
            # Tugas biasa: rak yang dicatat saat menghitung memperbarui posisi barang saat ACC (bisa dimatikan).
            saring["posisi"] = bool(posisi)
    elif sesi is not None:
        raise Tolak("Sesi opname hanya untuk tugas hitung stok.")
    batas = _waktu(batas, "Batas waktu")
    if batas is None:
        raise Tolak("Isi batas waktu.")
    mulai = _waktu(mulai, "Waktu mulai")
    if mulai is not None and mulai <= timezone.now():
        mulai = None                          # mulai sekarang
    if batas <= (mulai or timezone.now()):
        raise Tolak("Batas waktu harus setelah tugas dimulai." if mulai else "Batas waktu harus di masa depan.")
    t = Tiket.objects.create(untuk=untuk, tujuan=tujuan, lingkup=rapikan_teks(lingkup)[:300],
                             dibuka_oleh=pengguna.username, batas=batas, jenis=jenis, izin=izin_bersih, saring=saring,
                             sesi=sesi, mulai=mulai, wajib=bool(wajib))
    if sesi is not None:
        # Lokasi yang tadinya dilewati sesi ikut lagi karena sekarang ada tugas hitung di sana (23 Des 2026).
        from master.layanan import sesi_opname as svc_sesi
        svc_sesi.ikutkan_lagi(pengguna, sesi, saring.get("lokasi"))
    waktu = (f"mulai {timezone.localtime(mulai):%d-%m %H:%M} " if mulai else "") + f"sampai {timezone.localtime(batas):%d-%m %H:%M}"
    layanan.catat(pengguna, aksi="tambah", objek="tiket", kolom="tiket",
                  baru=f"Tiket #{t.id} untuk {untuk.username} {waktu}: {tujuan}")
    return t


def ajukan(pengguna, *, jenis, lokasi, rak=(), alasan):
    """Karyawan mengajukan tugas sendiri (21 Nov 2026): inisiatif hitung / rapikan rak.

    Hasilnya tiket berstatus "diajukan" untuk dirinya sendiri; belum bisa dikerjakan sampai pemilik menerima
    (keputusan lama: karyawan tidak bisa apa-apa tanpa tiket — pengajuan hanya permintaan tiket).
    """
    from master.akun.akses import hak_pengguna
    from master.models import Lokasi
    from master.layanan.rak import uraikan
    hak_saya = hak_pengguna(pengguna)
    if jenis not in ("hitung", "lokasi") or jenis not in jenis_untuk(hak_saya):
        raise Tolak("Akun ini tidak bisa mengajukan tugas jenis itu.")
    alasan = rapikan_teks(alasan)[:300]
    if not alasan:
        raise Tolak("Tulis alasannya, mis. 'rak KC1 berantakan' atau 'stok keran kelihatan beda'.")
    l = Lokasi.objects.filter(pk=lokasi if str(lokasi or "").isdigit() else 0, aktif=True).first()
    if l is None:
        raise Tolak("Pilih lokasinya.")
    if Tiket.objects.filter(untuk=pengguna, status="diajukan").count() >= 5:
        raise Tolak("Masih ada 5 pengajuan yang belum dijawab pemilik. Tunggu dulu.")
    rak_ada = set(Rak.objects.values_list("kode", flat=True))
    kode = sorted({r for r in uraikan(rak) if r in rak_ada}) if rak else []
    saring = {"lokasi": l.pk, "rak": kode, "inisiatif": True}
    if jenis == "hitung":
        saring.update({"kategori": [], "posisi": True})
    judul = ("Hitung" if jenis == "hitung" else "Rapikan rak") + f" {l.nama}" + (f" ({len(kode)} rak)" if kode else "")
    t = Tiket.objects.create(untuk=pengguna, tujuan=judul, lingkup=alasan, dibuka_oleh=pengguna.username,
                             batas=timezone.now() + timedelta(days=1), jenis=jenis, saring=saring,
                             status="diajukan")
    layanan.catat(pengguna, aksi="tambah", objek="tiket", kolom="pengajuan",
                  baru=f"Tiket #{t.id} diajukan {pengguna.username}: {judul}", catatan=alasan)
    return t


def terima_pengajuan(pengguna, t, *, batas, hak):
    """Pemilik menerima pengajuan karyawan: tiket jadi terbuka dengan batas waktu dari pemilik."""
    if HAK_BUKA not in hak or (t.jenis == "hitung" and "opname" not in hak):
        raise Tolak("Akun ini tidak boleh membuka tugas ini.")
    if t.status != "diajukan":
        raise Tolak("Pengajuan ini sudah dijawab.")
    batas = _waktu(batas, "Batas waktu")
    if batas is None or batas <= timezone.now():
        raise Tolak("Isi batas waktu di masa depan.")
    t.status, t.batas, t.dibuka_oleh = "terbuka", batas, pengguna.username
    t.save(update_fields=["status", "batas", "dibuka_oleh"])
    layanan.catat(pengguna, objek="tiket", kolom="status",
                  baru=f"Pengajuan #{t.id} diterima, sampai {timezone.localtime(batas):%d-%m %H:%M}")


def batalkan(pengguna, t, *, hak):
    if HAK_BUKA not in hak:
        raise Tolak("Akun ini tidak boleh membatalkan tiket.")
    if t.status not in ("diajukan", "terbuka", "dikirim"):
        raise Tolak("Tiket ini sudah diputuskan.")
    t.status = "batal"
    t.diputus_oleh, t.diputus_waktu = pengguna.username, timezone.now()
    t.save()
    layanan.catat(pengguna, objek="tiket", kolom="status", baru=f"Tiket #{t.id} dibatalkan")


def tolak(pengguna, t, alasan, *, hak):
    if HAK_BUKA not in hak:
        raise Tolak("Akun ini tidak boleh memutuskan tiket.")
    alasan = rapikan_teks(alasan)[:300]
    if not alasan:
        raise Tolak("Isi alasan penolakan.")
    if not t.bisa_diputus and t.status != "diajukan":
        raise Tolak("Tiket ini belum dikirim atau sudah diputuskan.")
    t.status = "ditolak"
    t.diputus_oleh, t.diputus_waktu, t.catatan_putusan = pengguna.username, timezone.now(), alasan
    t.save()
    layanan.catat(pengguna, objek="tiket", kolom="status", baru=f"Tiket #{t.id} ditolak", catatan=alasan)


def terapkan(pengguna, t, data, *, hak):
    """ACC baris yang dicentang (`pilih`). Jumlah dan tujuan baris pindah boleh diubah pemilik."""
    if HAK_BUKA not in hak:
        raise Tolak("Akun ini tidak boleh menyetujui tiket.")
    if t.jenis != "lokasi" or not t.bisa_diputus:
        raise Tolak("Tiket ini belum dikirim atau sudah diputuskan.")
    pilih = {int(x) for x in data.getlist("pilih") if str(x).isdigit()} if hasattr(data, "getlist") else \
        {int(x) for x in data.get("pilih", []) if str(x).isdigit()}
    berhasil = gagal = 0
    with transaction.atomic():
        t = Tiket.objects.select_for_update().get(pk=t.pk)
        for b in t.baris.select_related("varian", "rak", "dari", "ke"):
            if b.id not in pilih:
                b.hasil = "Tidak di-ACC"
                b.save(update_fields=["hasil"])
                continue
            try:
                with transaction.atomic():
                    _terapkan_baris(pengguna, t, b, data, hak)
                b.diterapkan, b.hasil = True, "Diterapkan"
                berhasil += 1
            except Tolak as tolak:
                b.hasil = str(tolak)[:300]
                gagal += 1
            b.save(update_fields=["diterapkan", "hasil", "jumlah", "ke"])
        t.status = "selesai"
        t.diputus_oleh, t.diputus_waktu = pengguna.username, timezone.now()
        t.save()
        layanan.catat(pengguna, objek="tiket", kolom="status",
                      baru=f"Tiket #{t.id}: {berhasil} diterapkan, {gagal} gagal, {t.baris.count() - berhasil - gagal} tidak di-ACC")
    return berhasil, gagal


def _terapkan_baris(pengguna, t, b, data, hak):
    catatan = f"Tiket #{t.id}" + (f": {b.catatan}" if b.catatan else "")
    if b.jenis == "pindah":
        if f"jumlah_{b.id}" in data:
            b.jumlah = baca_qty(data.get(f"jumlah_{b.id}"), b.varian, nama=b.varian.item_name)
        if data.get(f"ke_{b.id}"):
            b.ke = baca(data.get(f"ke_{b.id}"))
        pindah(pengguna, b.varian, dari=b.dari, ke=b.ke, jumlah=b.jumlah, catatan=catatan, hak=hak | {"kelola_lokasi"})
    elif b.jenis == "rak":
        from master.models import VarianRak
        v = b.varian
        cek_rak_beku({b.rak_id, b.rak_dari_id} if b.rak_dari_id else {b.rak_id, v.rak_id})
        tambahan = (VarianRak.objects.filter(varian=v, rak_id=b.rak_dari_id).first()
                    if b.rak_dari_id and v.rak_id != b.rak_dari_id else None)
        if tambahan is not None:
            # Barang ada di cell asal sebagai rak tambahan: pindahkan rak tambahan itu saja.
            if b.rak_id == v.rak_id or VarianRak.objects.filter(varian=v, rak_id=b.rak_id).exists():
                tambahan.delete()
            else:
                tambahan.rak_id = b.rak_id
                tambahan.save(update_fields=["rak"])
            layanan.catat(pengguna, objek="barang", item_name=v.item_name, variant=v.variant, kolom="rak tambahan",
                          lama=b.rak_dari_id, baru=b.rak_id or "", catatan=catatan)
        else:
            layanan.ubah_varian(pengguna, v, "kode_rak", b.rak_id if b.rak else "", hak=hak | {"ubah_info"},
                                catatan=catatan)
            if b.rak_id:
                VarianRak.objects.filter(varian=v, rak_id=b.rak_id).delete()   # jangan jadi utama + tambahan sekaligus
    elif b.jenis == "rak_lokasi":
        cek_rak_beku({b.rak_id})
        lama = b.rak.tempat.nama if b.rak.tempat else "-"
        b.rak.tempat = b.ke
        b.rak.save(update_fields=["tempat"])
        layanan.catat(pengguna, objek="rak", kolom="rak", lama=f"{b.rak.kode} di {lama}",
                      baru=f"{b.rak.kode} di {b.ke.nama}", catatan=catatan)


# ---------------------------------------------------------------------------
# Admin (aplikasi operasional)
# ---------------------------------------------------------------------------


def _harus_bisa_diisi(pengguna, t):
    if t.untuk_id != pengguna.pk or not t.untuk.is_active:
        raise Tolak("Tiket ini bukan untuk akun ini.")
    if t.status != "terbuka":
        raise Tolak("Tiket ini sudah dikirim atau ditutup.")
    if t.belum_mulai:
        raise Tolak(f"Tugas ini baru mulai {timezone.localtime(t.mulai):%A %d %b, %H.%M}.")
    if t.lewat_batas:
        raise Tolak("Batas waktu tiket ini sudah lewat. Minta pemilik membuka tiket baru.")


def _harus_lokasi(pengguna, t, perlu=None):
    from master.akun.akses import hak_pengguna
    if t.jenis != "lokasi":
        raise Tolak("Tiket ini bukan tiket pindah lokasi/rak.")
    _harus_bisa_diisi(pengguna, t)
    if perlu and perlu not in hak_pengguna(pengguna):
        raise Tolak("Akun ini tidak punya hak " + ("mengusulkan pindah stok." if perlu == HAK_PINDAH else "mengusulkan perubahan rak."))


def _lokasi_beda(dari, ke):
    if dari.pk == ke.pk:
        raise Tolak("Lokasi asal dan tujuan sama.")
    if not ke.aktif:
        raise Tolak(f"Lokasi {ke.nama} tidak aktif.")


def tambah_pindah(pengguna, t, *, varian_id, dari, ke, jumlah, catatan=""):
    _harus_lokasi(pengguna, t, HAK_PINDAH)
    info = VarianInfo.objects.filter(pk=varian_id or 0, sampah__isnull=True).first()
    if info is None:
        raise Tolak("Pilih barang dari hasil pencarian.")
    dari, ke = baca(dari), baca(ke)
    _lokasi_beda(dari, ke)
    qty = baca_qty(jumlah, info)
    if qty <= 0:
        raise Tolak("Jumlah harus lebih dari nol.")
    return TiketBaris.objects.create(tiket=t, jenis="pindah", varian=info, dari=dari, ke=ke, jumlah=qty,
                                     catatan=rapikan_teks(catatan)[:300])


def tambah_massal(pengguna, t, *, dari, ke, rak=None, kategori=None, ikut_rak=False, catatan=""):
    """Semua barang di satu rak (atau satu kategori) yang punya stok di lokasi asal, pindah semua ke tujuan."""
    _harus_lokasi(pengguna, t, HAK_PINDAH)
    dari, ke = baca(dari), baca(ke)
    _lokasi_beda(dari, ke)
    rak_obj = Rak.objects.filter(kode=rak).first() if rak else None
    kategori = rapikan_teks(kategori)
    if rak_obj is None and not kategori:
        raise Tolak("Pilih rak atau kategori.")
    qs = VarianInfo.objects.filter(sampah__isnull=True)
    if rak_obj is not None:
        qs = qs.filter(rak=rak_obj)
    if kategori:
        qs = qs.filter(item_name__in=Item.objects.filter(category=kategori).values("item_name"))
    if ikut_rak:
        from master.akun.akses import hak_pengguna
        if HAK_RAK not in hak_pengguna(pengguna):
            raise Tolak("Akun ini tidak punya hak mengusulkan perubahan rak. Hilangkan centang 'raknya juga dipindah'.")
    calon = list(qs)
    if dari.jenis == "gudang":
        jumlah = {v: d.get(dari.id, 0) for v, d in jumlah_gudang(c.id for c in calon).items()}
        isi = [(c, jumlah.get(c.id, 0)) for c in calon]
    else:
        isi = [(c, stok_di(c, dari)) for c in calon]
    isi = [(c, n) for c, n in isi if n > 0]
    catatan = rapikan_teks(catatan)[:300]
    with transaction.atomic():
        for c, n in isi:
            TiketBaris.objects.create(tiket=t, jenis="pindah", varian=c, dari=dari, ke=ke, jumlah=n, catatan=catatan)
        if ikut_rak and rak_obj is not None and ke.jenis == "gudang":
            TiketBaris.objects.create(tiket=t, jenis="rak_lokasi", rak=rak_obj, ke=ke, catatan=catatan)
    if not isi and not (ikut_rak and rak_obj is not None):
        raise Tolak(f"Tidak ada barang {'di rak ' + rak_obj.kode if rak_obj else 'kategori ' + kategori} yang punya stok di {dari.nama}.")
    return len(isi)


def cek_rak_beku(kode):
    """Tolak usulan / ACC yang menyentuh rak yang sudah selesai dihitung di sesi opname berjalan (23 Nov 2026)."""
    from master.models import RakSelesai
    kode = {k for k in kode if k}
    if not kode:
        return
    x = RakSelesai.objects.filter(sesi__status="buka", rak_id__in=kode).select_related("rak", "sesi").first()
    if x is not None:
        from master.layanan.rak import kode_pendek
        raise Tolak(f"Rak {kode_pendek(x.rak)} sedang dibekukan: sudah selesai dihitung di {x.sesi.nama}. "
                    "Tunggu opname di-ACC, atau pemilik membuka lagi rak itu.")


def tambah_rak(pengguna, t, *, varian_id, rak, catatan=""):
    _harus_lokasi(pengguna, t, HAK_RAK)
    info = VarianInfo.objects.filter(pk=varian_id or 0, sampah__isnull=True).first()
    if info is None:
        raise Tolak("Pilih barang dari hasil pencarian.")
    rak_obj = Rak.objects.filter(kode=rak).first() if rak else None
    if rak and rak_obj is None:
        raise Tolak(f"Rak {rak} belum terdaftar.")
    cek_rak_beku({rak, info.rak_id})
    return TiketBaris.objects.create(tiket=t, jenis="rak", varian=info, rak=rak_obj, catatan=rapikan_teks(catatan)[:300])


def isi_cell(kode):
    """Barang yang tercatat di satu cell/rak: rak utama + rak tambahan (aktif, bukan sampah), urut nama."""
    from master.models import VarianRak
    ids = set(VarianInfo.objects.filter(rak_id=kode).values_list("pk", flat=True))
    ids |= set(VarianRak.objects.filter(rak_id=kode).values_list("varian_id", flat=True))
    return list(VarianInfo.objects.filter(pk__in=ids, aktif=True, sampah__isnull=True).order_by("item_name", "variant"))


def tambah_rak_banyak(pengguna, t, *, varian_ids, rak, rak_dari="", catatan="", jumlah=None):
    """Usulan ganti rak untuk banyak barang sekaligus (21 Nov 2026): isi satu cell atau hasil cari yang dicentang.

    Satu barang + cell asal hanya satu usulan: kalau diusulkan lagi, tujuannya yang diganti (bukan dobel).
    30 Nov 2026: kalau cell asal dan tujuan ada di lokasi berbeda (display <-> gudang), stoknya ikut diusulkan
    pindah. `jumlah` {varian_id: teks}; kosong = semua stok yang tercatat di lokasi asal (tidak ditampilkan ke
    karyawan; pemilik bisa mengoreksi saat ACC).
    """
    _harus_lokasi(pengguna, t, HAK_RAK)
    ke = Rak.objects.filter(kode=rak).first() if rak else None
    if ke is None:
        raise Tolak("Pilih rak / cell tujuan.")
    dari = Rak.objects.filter(kode=rak_dari).first() if rak_dari else None
    if dari is not None and dari.pk == ke.pk:
        raise Tolak("Cell tujuan sama dengan cell asal.")
    ids = [int(x) for x in varian_ids if str(x).isdigit()]
    barang = list(VarianInfo.objects.filter(pk__in=ids, sampah__isnull=True))
    if not barang:
        raise Tolak("Centang dulu barang yang mau dipindah.")
    cek_rak_beku({ke.kode, rak_dari} | ({v.rak_id for v in barang} if dari is None else set()))
    catatan = rapikan_teks(catatan)[:300]
    asal_lok, tuju_lok = (dari.tempat if dari else None), ke.tempat
    pindah_stok = bool(asal_lok and tuju_lok and asal_lok.pk != tuju_lok.pk)
    stok_asal = {}
    if pindah_stok:
        from master.akun.akses import hak_pengguna
        if HAK_PINDAH not in hak_pengguna(pengguna):
            raise Tolak(f"Cell tujuan ada di {tuju_lok.nama}: perlu hak mengusulkan pindah stok.")
        _lokasi_beda(asal_lok, tuju_lok)
        if asal_lok.jenis == "gudang":
            stok_asal = {v: d.get(asal_lok.id, 0) for v, d in jumlah_gudang(c.id for c in barang).items()}
        else:
            stok_asal = {c.id: stok_di(c, asal_lok) for c in barang}
    n = 0
    with transaction.atomic():
        for v in barang:
            b = TiketBaris.objects.filter(tiket=t, jenis="rak", varian=v, rak_dari=dari).first()
            if b:
                b.rak, b.catatan = ke, catatan or b.catatan
                b.save(update_fields=["rak", "catatan"])
            else:
                TiketBaris.objects.create(tiket=t, jenis="rak", varian=v, rak=ke, rak_dari=dari, catatan=catatan)
            n += 1
            if not pindah_stok:
                continue
            teks = str((jumlah or {}).get(str(v.id)) or "").strip()
            qty = baca_qty(teks, v, nama=v.item_name) if teks else stok_asal.get(v.id, 0)
            p = TiketBaris.objects.filter(tiket=t, jenis="pindah", varian=v, dari=asal_lok).first()
            if qty <= 0:
                if p:
                    p.delete()
                continue
            if p:
                p.ke, p.jumlah, p.catatan = tuju_lok, qty, catatan or p.catatan
                p.save(update_fields=["ke", "jumlah", "catatan"])
            else:
                TiketBaris.objects.create(tiket=t, jenis="pindah", varian=v, dari=asal_lok, ke=tuju_lok, jumlah=qty,
                                          catatan=catatan)
    return n


def ganti_tujuan(pengguna, t, *, baris_ids, rak):
    """Ganti cell tujuan banyak usulan rak sekaligus (23 Nov 2026): salah set rak 1, harusnya rak 2.

    Hanya baris jenis "rak" di tiket ini. Mengembalikan jumlah baris yang diganti."""
    _harus_lokasi(pengguna, t, HAK_RAK)
    ke = Rak.objects.filter(kode=rak).first() if rak else None
    if ke is None:
        raise Tolak("Pilih rak / cell tujuan yang baru.")
    ids = [int(x) for x in baris_ids if str(x).isdigit()]
    baris = list(TiketBaris.objects.filter(tiket=t, jenis="rak", pk__in=ids).select_related("varian"))
    if not baris:
        raise Tolak("Centang dulu usulan ganti rak yang mau diubah tujuannya.")
    if any(b.rak_dari_id == ke.kode for b in baris):
        raise Tolak("Ada usulan yang cell asalnya sama dengan tujuan baru. Hilangkan centangnya.")
    cek_rak_beku({ke.kode})
    with transaction.atomic():
        TiketBaris.objects.filter(pk__in=[b.pk for b in baris]).update(rak=ke)
    return len(baris)


def tukar_cell(pengguna, t, *, a, b, catatan=""):
    """Usulan tukar isi dua cell (23 Nov 2026): isi A → B dan isi B → A, diterapkan saat ACC.

    Barang yang tercatat di kedua cell tidak diusulkan (setelah ditukar tetap di dua cell itu juga);
    kalau ikut diusulkan dua arah, ACC akan menghapus salah satu tempatnya.
    """
    _harus_lokasi(pengguna, t, HAK_RAK)
    ra = Rak.objects.filter(kode=a).first() if a else None
    rb = Rak.objects.filter(kode=b).first() if b else None
    if ra is None or rb is None:
        raise Tolak("Pilih dua cell yang mau ditukar.")
    if ra.pk == rb.pk:
        raise Tolak("Pilih cell yang berbeda.")
    isi_a = {v.pk for v in isi_cell(ra.kode)}
    isi_b = {v.pk for v in isi_cell(rb.kode)}
    dua = isi_a & isi_b
    if not (isi_a | isi_b) - dua:
        raise Tolak("Kedua cell kosong (atau isinya sama), tidak ada yang ditukar.")
    catatan = rapikan_teks(catatan) or f"Tukar isi {ra.kode} ⇄ {rb.kode}"
    n = 0
    with transaction.atomic():
        if isi_a - dua:
            n += tambah_rak_banyak(pengguna, t, varian_ids=list(isi_a - dua), rak=rb.kode, rak_dari=ra.kode, catatan=catatan)
        if isi_b - dua:
            n += tambah_rak_banyak(pengguna, t, varian_ids=list(isi_b - dua), rak=ra.kode, rak_dari=rb.kode, catatan=catatan)
    return n, len(dua)


def tambah_rak_lokasi(pengguna, t, *, rak, ke, catatan=""):
    _harus_lokasi(pengguna, t, HAK_RAK)
    rak_obj = Rak.objects.filter(kode=rak).first()
    if rak_obj is None:
        raise Tolak("Pilih rak.")
    cek_rak_beku({rak_obj.kode})
    ke = baca(ke)
    if ke.jenis != "gudang" and ke.pk != lokasi_toko().pk:
        raise Tolak("Lokasi tidak dikenal.")
    return TiketBaris.objects.create(tiket=t, jenis="rak_lokasi", rak=rak_obj, ke=ke, catatan=rapikan_teks(catatan)[:300])


def hapus_baris(pengguna, t, baris_id):
    _harus_lokasi(pengguna, t)
    TiketBaris.objects.filter(tiket=t, pk=baris_id).delete()


def kirim(pengguna, t, catatan=""):
    _harus_lokasi(pengguna, t)
    if not t.baris.exists():
        raise Tolak("Belum ada usulan di tiket ini.")
    t.status = "dikirim"
    t.dikirim_waktu = timezone.now()
    t.catatan_admin = rapikan_teks(catatan)[:500]
    t.save()
    layanan.catat(pengguna, objek="tiket", kolom="status", baru=f"Tiket #{t.id} dikirim: {t.baris.count()} usulan")


# ---------------------------------------------------------------------------
# Satu tugas untuk banyak tempat (22 Des 2026)
# ---------------------------------------------------------------------------


def kunci_grup(t):
    """Semua tempat satu tugas berkunci sama: id tiket pertamanya. Tugas satu tempat: id-nya sendiri."""
    return t.grup or t.pk


def satukan(daftar):
    """Kelompokkan tiket satu grup (urutan kemunculan pertama dipertahankan): [[Tiket, ...], ...]."""
    per, urut = {}, []
    for t in daftar:
        k = kunci_grup(t)
        if k not in per:
            per[k] = []
            urut.append(k)
        per[k].append(t)
    return [sorted(per[k], key=lambda x: x.pk) for k in urut]


def judul_grup(anggota):
    """Judul satu tugas banyak tempat: judul bersama kalau semua sama, kalau tidak "Hitung stok di N tempat"."""
    judul = {t.tujuan for t in anggota}
    return judul.pop() if len(judul) == 1 else f"Hitung stok di {len(anggota)} tempat"


def peta_tempat(daftar):
    """{id lokasi: nama} untuk semua tiket di daftar, satu query (dipakai nama_tempat di daftar panjang)."""
    from master.models import Lokasi
    ids = {(t.saring or {}).get("lokasi") for t in daftar} - {None, ""}
    return dict(Lokasi.objects.filter(pk__in=[i for i in ids if str(i).isdigit()]).values_list("pk", "nama"))


def nama_tempat(t, peta=None):
    """Nama lokasi tugas hitung (untuk daftar tempat satu tugas); judul tugas kalau tanpa lokasi."""
    lid = (t.saring or {}).get("lokasi")
    if peta is None:
        peta = peta_tempat([t])
    return peta.get(int(lid)) if str(lid).isdigit() and int(lid) in peta else t.tujuan


def jadikan_grup(daftar):
    """Tiket yang dibuka sekaligus untuk banyak tempat jadi satu tugas: grup = id tiket pertama."""
    daftar = [t for t in daftar if t is not None]
    if len(daftar) > 1:
        g = min(t.pk for t in daftar)
        Tiket.objects.filter(pk__in=[t.pk for t in daftar]).update(grup=g)
        for t in daftar:
            t.grup = g
    return daftar


def anggota_grup(t):
    """Semua tempat satu tugas (urut id), termasuk t sendiri; tugas satu tempat = [t]."""
    if not t.grup:
        return [t]
    return list(Tiket.objects.filter(grup=t.grup).select_related("untuk").order_by("id"))


def saudara(t):
    """Semua tempat satu tugas untuk navigasi antar laporan per lokasi: Tiket + `tempat`, `ini` (tiket yang
    sedang dibuka), `op` (laporan opname yang sudah dikirim, kalau ada), `status_singkat`. Tugas satu tempat = []."""
    anggota = anggota_grup(t)
    if len(anggota) < 2:
        return []
    from master.models import Opname
    ops = {o.tiket_id: o for o in Opname.objects.filter(tiket__in=anggota).exclude(status="draf")}
    peta = peta_tempat(anggota)
    for a in anggota:
        a.tempat, a.ini, a.op = nama_tempat(a, peta), a.pk == t.pk, ops.get(a.pk)
        if a.op is not None:
            a.status_singkat = {"diajukan": "menunggu ACC", "disetujui": "sudah ACC", "ditolak": "ditolak"}.get(
                a.op.status, a.op.get_status_display())
        elif a.status == "terbuka":
            a.status_singkat = "lewat batas" if a.lewat_batas else ("terjadwal" if a.belum_mulai else "masih dihitung")
        else:
            a.status_singkat = a.get_status_display().lower()
    return anggota


def keadaan(t):
    """Untuk daftar tugas: 0 menunggu ACC/pengajuan, 1 dikerjakan/terjadwal, 2 lewat batas, 3 selesai/ditolak/batal."""
    if t.status in ("dikirim", "diajukan"):
        return 0
    if t.status == "terbuka":
        return 2 if t.lewat_batas else 1
    return 3


def ada_hitungan(t):
    """Tempat ini sudah punya hitungan: tugas sesi = HitungTempat, tugas biasa = baris di draf opnamenya."""
    from master.models import HitungTempat, OpnameBaris
    if t.sesi_id:
        return HitungTempat.objects.filter(tiket=t).exists()
    return OpnameBaris.objects.filter(opname__tiket=t, opname__status="draf").exists()


def jumlah_hitungan(daftar):
    """{tiket id: jumlah hitungan} untuk tempat-tempat satu tugas. Tugas sesi = hitungan per rak, tugas biasa =
    barang di draf opnamenya (yang sudah dikirim tidak dihitung di sini)."""
    from django.db.models import Count
    from master.models import HitungTempat, OpnameBaris
    sesi = [t.pk for t in daftar if t.sesi_id]
    biasa = [t.pk for t in daftar if not t.sesi_id]
    hasil = dict(HitungTempat.objects.filter(tiket_id__in=sesi).values("tiket_id").annotate(n=Count("id"))
                 .values_list("tiket_id", "n")) if sesi else {}
    if biasa:
        hasil.update(OpnameBaris.objects.filter(opname__tiket_id__in=biasa, opname__status="draf")
                     .values("opname__tiket_id").annotate(n=Count("id")).values_list("opname__tiket_id", "n"))
    return hasil


def lewati(pengguna, t, *, oleh_pemilik=False, hak=()):
    """Tempat tugas banyak tempat yang ditutup tanpa hitungan (23 Des 2026): tidak ada yang dicatat untuk tempat itu
    dan stoknya tidak berubah. Karyawan: saat kirim tugas yang tidak wajib. Pemilik: melepas tempat yang belum
    dihitung supaya karyawan bisa kirim tempat lain, wajib atau tidak. Di sesi opname lokasinya ikut dilewati saat
    ACC, asal tidak ada hitungan atau tugas lain di lokasi itu."""
    if oleh_pemilik and HAK_BUKA not in hak and "opname" not in hak:
        raise Tolak("Akun ini tidak boleh melepas tempat dari tugas.")
    if t.jenis != "hitung" or t.status != "terbuka":
        raise Tolak(f"{nama_tempat(t)} sudah tidak terbuka.")
    if ada_hitungan(t):
        raise Tolak(f"{nama_tempat(t)} sudah ada hitungannya.")
    t.status = "dilewati"
    t.diputus_oleh, t.diputus_waktu = pengguna.username, timezone.now()
    t.save(update_fields=["status", "diputus_oleh", "diputus_waktu"])
    layanan.catat(pengguna, objek="tiket", kolom="status", lama="Terbuka", baru="Tidak dihitung",
                  catatan=f"Tugas hitung #{kunci_grup(t)}: {nama_tempat(t)} "
                          + ("dilepas pemilik" if oleh_pemilik else "tidak dihitung saat dikirim (tidak wajib)"))
    if t.sesi_id:
        from master.layanan import sesi_opname as svc_sesi
        svc_sesi.lewati_otomatis(pengguna, t)


def keadaan_grup(anggota):
    """Panel pemilik untuk tugas banyak tempat (23 Des 2026). Mengisi a.n (hitungan yang belum dikirim) di tiap
    tempat. -> {"putus": semua tempat yang masih terbuka sudah lewat batas (pilih yang diteruskan; tugas biasa saja),
    "lepas": masih dalam batas waktu dan ada tempat terbuka tanpa hitungan (bisa dilepas supaya bisa dikirim)}."""
    n = jumlah_hitungan(anggota)
    for a in anggota:
        a.n = n.get(a.pk, 0)
    terbuka = [a for a in anggota if a.status == "terbuka"]
    putus = bool(terbuka) and all(a.lewat_batas for a in terbuka) and not any(a.sesi_id for a in terbuka)
    lepas = any(not a.n and not a.lewat_batas for a in terbuka)
    return {"putus": putus, "lepas": lepas, "terbuka": len(terbuka)}


def satukan_baris(daftar, jumlah="jumlah_usulan"):
    """Daftar tugas dengan tugas banyak tempat jadi satu baris (22 Des 2026). Tiket pertama mewakili:
    `nomor` = nomor tugas (sama untuk semua tempatnya), `keadaan` = yang paling perlu perhatian di antara
    tempatnya. Kalau lebih dari satu tempat: `anggota` (tiap tempat dengan `tempat` = nama lokasi), `judul_grup`,
    `jumlah_grup` (jumlah atribut `jumlah`), `wakil` (tempat pertama dalam keadaan itu, labelnya dipakai baris
    grup) dan `jumlah_wakil`, `batas_grup`, `sisa_grup` (kalau ada sisa_menit), `lingkup_grup` (kalau ada
    lingkup_teks), `status_sama`."""
    hasil, peta = [], None
    for anggota in satukan(daftar):
        t = anggota[0]
        t.nomor = kunci_grup(t)
        for a in anggota:
            a.keadaan = keadaan(a)
        t.keadaan = min(a.keadaan for a in anggota)
        if len(anggota) > 1:
            if peta is None:
                peta = peta_tempat([x for x in daftar if x.grup])
            for a in anggota:
                a.tempat = nama_tempat(a, peta)
            t.anggota, t.judul_grup = anggota, judul_grup(anggota)
            t.jumlah_grup = sum(getattr(a, jumlah, 0) or 0 for a in anggota)
            sama = [a for a in anggota if a.keadaan == t.keadaan]
            t.wakil, t.jumlah_wakil = sama[0], len(sama)
            t.batas_grup = min(a.batas for a in anggota)
            if all(hasattr(a, "sisa_menit") for a in anggota):
                t.sisa_grup = min(a.sisa_menit for a in anggota)
            t.lingkup_grup = "; ".join((getattr(a, "lingkup_teks", "") or "").removeprefix("di ") or a.tempat
                                       for a in anggota)
            t.tempat_grup = ", ".join(a.tempat for a in anggota)
            # Lingkup yang sama di semua tempat (mis. "semua barang"), tanpa nama lokasinya; beda = kosong.
            sisa = {(getattr(a, "lingkup_teks", "") or "").partition(" · ")[2] for a in anggota}
            t.lingkup_sama = sisa.pop() if len(sisa) == 1 else ""
            t.status_sama = len({("lewat" if a.status == "terbuka" and a.lewat_batas else a.status)
                                 for a in anggota}) == 1
        hasil.append(t)
    return hasil


def jumlah_tugas(qs):
    """Banyaknya tugas (tugas banyak tempat dihitung satu) dari queryset Tiket."""
    from django.db.models import IntegerField
    from django.db.models.functions import Coalesce
    return qs.order_by().annotate(_k=Coalesce("grup", "id", output_field=IntegerField())).values("_k").distinct().count()

