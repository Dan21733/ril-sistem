"""Tanda terima (TT) faktur dari supplier (3 Des 2026).

Kolektor supplier membawa satu lembar TT yang merangkum beberapa faktur belum bayar, lalu dibayar sekaligus.
Di sini: pilih faktur (PO yang sudah diterima atau faktur catat langsung) -> cocokkan total dengan angka di
lembar TT -> bayar satu kali, dibagi ke semua faktur di dalamnya. Faktur yang sudah masuk TT aktif tidak bisa
masuk TT lain (supaya tidak dibayar dua kali).
"""
import os
import uuid

from django.core.files.storage import default_storage
from django.db import transaction

from master.layanan import inti as layanan
from master.layanan.inti import Tolak, baca_angka, rapikan_teks
from master.models import FakturManual, FotoTT, Pembayaran, Pembelian, TandaTerima


def _nota_dari(kunci):
    """"po:12" / "faktur:5" -> objek."""
    jenis, _, nid = str(kunci or "").partition(":")
    if not nid.isdigit():
        return None
    if jenis == "po":
        return Pembelian.objects.select_related("supplier").filter(pk=int(nid)).first()
    if jenis == "faktur":
        return FakturManual.objects.select_related("supplier").filter(pk=int(nid)).first()
    return None


def _nomor(n):
    return (n.nomor_faktur or n.nomor) if isinstance(n, Pembelian) else n.nomor_faktur


def isi(tt):
    """Faktur di TT ini: [objek PO / faktur], urut tanggal."""
    daftar = list(tt.pembelian.all()) + list(tt.faktur.all())
    daftar.sort(key=lambda n: (getattr(n, "tanggal_faktur", None) or getattr(n, "tanggal_terima", None)
                               or getattr(n, "tanggal_pesan", None), n.pk))
    return daftar


def hitung(tt):
    """{"daftar", "total" (nilai faktur), "sisa" (yang masih harus dibayar), "selisih" (angka TT - sisa)}."""
    daftar = []
    for n in isi(tt):
        po = isinstance(n, Pembelian)
        daftar.append({"jenis": "po" if po else "faktur", "id": n.pk, "nomor": _nomor(n),
                       "sub": (n.nomor if n.nomor_faktur else "") if po else "catat langsung",
                       "tanggal": (n.tanggal_faktur or n.tanggal_terima) if po else n.tanggal_faktur,
                       "nilai": (n.total - n.diretur) if po else n.total, "sisa": max(n.sisa, 0)})
    total = sum(x["nilai"] for x in daftar)
    sisa = sum(x["sisa"] for x in daftar)
    selisih = None if tt.total_tt is None or tt.status != "belum" else tt.total_tt - sisa
    return {"daftar": daftar, "total": total, "sisa": sisa, "selisih": selisih}


def boleh_masuk(n):
    """Alasan faktur ini tidak bisa masuk TT, atau None kalau boleh."""
    if isinstance(n, Pembelian) and n.status != "diterima":
        return f"{n.nomor} belum di-ACC (barang belum diterima)."
    if n.sisa <= 0:
        return f"{_nomor(n)} sudah lunas."
    if n.tt_id and n.tt.status == "belum":
        return f"{_nomor(n)} sudah ada di TT {n.tt.nomor or '#' + str(n.tt_id)}."
    return None


def buat(pengguna, supplier, data, berkas=(), *, toko=None):
    """data: nota (daftar "po:id"/"faktur:id"), nomor, tanggal, tanggal_tagih, total_tt, catatan."""
    from master.layanan.pembelian import baca_tanggal
    kunci = data.getlist("nota") if hasattr(data, "getlist") else (data.get("nota") or [])
    nota = [_nota_dari(k) for k in kunci]
    if not nota:
        raise Tolak("Centang faktur yang ada di lembar TT.")
    if any(n is None for n in nota):
        raise Tolak("Ada faktur yang tidak ditemukan. Muat ulang halaman.")
    for n in nota:
        if n.supplier_id != supplier.pk:
            raise Tolak(f"{_nomor(n)} bukan dari {supplier.nama}.")
        alasan = boleh_masuk(n)
        if alasan:
            raise Tolak(alasan)
    _cek_berkas(berkas)
    with transaction.atomic():
        tt = TandaTerima.objects.create(
            supplier=supplier, toko=toko, nomor=rapikan_teks(data.get("nomor"))[:60],
            tanggal=baca_tanggal(data.get("tanggal"), wajib=True, label="Tanggal TT"),
            tanggal_tagih=baca_tanggal(data.get("tanggal_tagih"), label="Tanggal tagih"),
            total_tt=baca_angka(data.get("total_tt"), boleh_kosong=True),
            catatan=rapikan_teks(data.get("catatan")), dibuat_oleh=pengguna.username)
        for n in nota:
            n.tt = tt
            n.save(update_fields=["tt"])
        _simpan_berkas(pengguna, tt, berkas)
        layanan.catat(pengguna, aksi="tambah", sumber="pembelian", objek="tt", kolom="tt",
                      baru=f"TT {tt.nomor or tt.pk} {supplier.nama}: {len(nota)} faktur")
    return tt


def bayar(pengguna, tt, *, tanggal, cara, catatan=""):
    """Bayar semua sisa faktur di TT ini sekaligus."""
    from master.layanan import faktur as svc_faktur
    from master.layanan import pembelian as svc_po
    if tt.status != "belum":
        raise Tolak("TT ini sudah tidak bisa dibayar.")
    if cara not in dict(Pembayaran.CARA):
        raise Tolak("Pilih cara bayar.")
    ket = rapikan_teks(f"TT {tt.nomor or '#' + str(tt.pk)} {catatan or ''}")[:300]
    with transaction.atomic():
        dibayar = 0
        for n in isi(tt):
            if n.sisa <= 0:
                continue
            dibayar += n.sisa
            if isinstance(n, Pembelian):
                svc_po.bayar(pengguna, n, tanggal=tanggal, jumlah=n.sisa, cara=cara, catatan=ket)
            else:
                svc_faktur.bayar(pengguna, n, tanggal=tanggal, jumlah=n.sisa, cara=cara, catatan=ket)
        from master.layanan.pembelian import baca_tanggal
        tt.status, tt.dibayar_oleh, tt.cara_bayar = "lunas", pengguna.username, cara
        tt.tanggal_bayar = baca_tanggal(tanggal, wajib=True, label="Tanggal bayar")
        tt.save(update_fields=["status", "dibayar_oleh", "cara_bayar", "tanggal_bayar"])
        layanan.catat(pengguna, sumber="pembelian", objek="tt", kolom="bayar", baru=dibayar,
                      catatan=f"TT {tt.nomor or tt.pk} {tt.supplier.nama}")
    return dibayar


def keluarkan(pengguna, tt, kunci):
    if tt.status != "belum":
        raise Tolak("TT yang sudah dibayar atau batal tidak bisa diubah.")
    n = _nota_dari(kunci)
    if n is None or n.tt_id != tt.pk:
        raise Tolak("Faktur itu tidak ada di TT ini.")
    n.tt = None
    n.save(update_fields=["tt"])


def tambahkan(pengguna, tt, kunci):
    if tt.status != "belum":
        raise Tolak("TT yang sudah dibayar atau batal tidak bisa diubah.")
    n = _nota_dari(kunci)
    if n is None or n.supplier_id != tt.supplier_id:
        raise Tolak("Faktur tidak ditemukan.")
    alasan = boleh_masuk(n)
    if alasan:
        raise Tolak(alasan)
    n.tt = tt
    n.save(update_fields=["tt"])


def ubah(pengguna, tt, data):
    from master.layanan.pembelian import baca_tanggal
    if tt.status != "belum":
        raise Tolak("TT yang sudah dibayar atau batal tidak bisa diubah.")
    tt.nomor = rapikan_teks(data.get("nomor"))[:60]
    tt.tanggal = baca_tanggal(data.get("tanggal"), wajib=True, label="Tanggal TT")
    tt.tanggal_tagih = baca_tanggal(data.get("tanggal_tagih"), label="Tanggal tagih")
    tt.total_tt = baca_angka(data.get("total_tt"), boleh_kosong=True)
    tt.catatan = rapikan_teks(data.get("catatan"))
    tt.save()


def batal(pengguna, tt):
    """TT dibatalkan: faktur di dalamnya kembali bebas (belum dibayar)."""
    if tt.status != "belum":
        raise Tolak("TT yang sudah dibayar tidak bisa dibatalkan. Batalkan pembayarannya di faktur masing-masing.")
    with transaction.atomic():
        tt.pembelian.update(tt=None)
        tt.faktur.update(tt=None)
        tt.status = "batal"
        tt.save(update_fields=["status"])
        layanan.catat(pengguna, sumber="pembelian", objek="tt", kolom="batal", baru=f"TT {tt.nomor or tt.pk}")


def tambah_foto(pengguna, tt, berkas):
    berkas = [b for b in berkas if b]
    if not berkas:
        raise Tolak("Pilih foto dulu.")
    _cek_berkas(berkas, tt.foto.count())
    _simpan_berkas(pengguna, tt, berkas)


def _cek_berkas(berkas, sudah=0):
    from master.layanan.faktur import JENIS_BERKAS, MAKS_FOTO, MAKS_UKURAN
    berkas = [b for b in berkas if b]
    if len(berkas) + sudah > MAKS_FOTO:
        raise Tolak(f"Paling banyak {MAKS_FOTO} foto per TT.")
    for f in berkas:
        if f.content_type not in JENIS_BERKAS:
            raise Tolak(f"{f.name}: hanya foto JPG/PNG/WEBP atau PDF.")
        if f.size > MAKS_UKURAN:
            raise Tolak(f"{f.name}: lebih dari 15 MB.")


def _simpan_berkas(pengguna, tt, berkas):
    from master.layanan.faktur import JENIS_BERKAS
    for f in [b for b in berkas if b]:
        kunci = default_storage.save(f"master/tt/{tt.pk}/{uuid.uuid4().hex}{JENIS_BERKAS[f.content_type]}", f)
        FotoTT.objects.create(tt=tt, object_key=kunci, content_type=f.content_type,
                              nama_asli=os.path.basename(f.name)[:200], ukuran=f.size, oleh=pengguna.username)


def terbuka(supplier=None, saring=None):
    """TT yang belum dibayar, tagih paling dekat dulu, dengan hitungannya."""
    qs = TandaTerima.objects.filter(status="belum").select_related("supplier")
    if supplier is not None:
        qs = qs.filter(supplier=supplier)
    if saring:
        qs = saring(qs)
    hasil = []
    for t in qs:
        t.hitungan = hitung(t)
        hasil.append(t)
    hasil.sort(key=lambda t: (t.tanggal_tagih is None, t.tanggal_tagih or t.tanggal))
    return hasil
