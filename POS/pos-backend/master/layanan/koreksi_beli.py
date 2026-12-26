"""Koreksi barang di pembelian yang sudah di-ACC (permintaan pemilik 26 Des 2026).

Kasus awal: harga shower ikut terjumlah di harga toilet, showernya sendiri tidak ada di PO, dan PO-nya sudah
di-ACC. Di sini harga atau jumlah dibetulkan, barang ditambah atau dihapus, dan HANYA selisihnya yang diterapkan:

- Stok: selisih jumlah yang masuk (mutasi "koreksi_beli"). Kalau barang itu sudah dihitung atau dibetulkan di tempat
  yang sama sesudah ACC, stoknya sudah benar dari hitungan itu, jadi tidak diubah lagi kecuali diminta.
- Modal terakhir: hanya kalau PO ini masih pembelian terakhir barang itu.
- Modal rata: dihitung ulang dari kejadian sejak ACC, seolah PO ini benar sejak awal. Kalau riwayatnya tidak
  cocok dengan modal rata sekarang, modal rata dibiarkan dan diberitahukan (tidak ditebak).
- Hutang: total PO dihitung ulang. Pembayaran, retur, dan TT tidak disentuh.
- Laba nota yang terjual sebelum koreksi tetap memakai modal lama (laporan membaca riwayat modal per waktu).

Pratinjau dan simpan memakai fungsi yang sama (`rencana`), jadi yang terlihat = yang diterapkan.
"""
import copy
import hashlib
import json
import re
from collections import defaultdict, namedtuple
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from pos.models import Item, MutasiKasir

from master.layanan import inti as layanan
from master.layanan import pembelian as svc
from master.layanan.inti import Tolak, baca_angka, rapikan_teks
from master.layanan.satuan import baca_qty, format_jumlah, satuan_dari
from master.models import (
    BukaDus,
    KoreksiPembelian,
    Log,
    MutasiStok,
    OpnameBaris,
    Pembelian,
    PembelianBaris,
    ReturBaris,
    VarianInfo,
)

# Perubahan stok yang berarti "stok barang ini sudah dihitung / dibetulkan orang".
PEMBETULAN = {"hitung", "koreksi", "awal", "impor", "lain"}
KOLOM_MODAL = ("modal_rata", "cost_amount")
GAGAL = object()
Kejadian = namedtuple("Kejadian", "waktu tipe nomor ini stok jumlah harga lama baru")


def boleh(pengguna, hak):
    """Hanya pemilik (akun dengan semua hak): mengubah stok, modal, dan hutang yang sudah di-ACC."""
    from master.layanan.kiriman import boleh_sesudah_acc
    return boleh_sesudah_acc(pengguna, hak)


def versi(po):
    """Sidik isi PO. Koreksi ditolak kalau PO berubah sejak halamannya dibuka (termasuk tersimpan dua kali)."""
    isi = [po.status, po.total, po.diretur, po.koreksi.count(),
           [[b.id, b.jumlah_terima, b.harga, str(b.harga_tepat or ""), b.diskon] for b in po.baris.order_by("id")]]
    return hashlib.sha1(json.dumps(isi).encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Teks
# ---------------------------------------------------------------------------

def _nama(x):
    return f"{x.item_name} {'' if x.variant in ('N/A', '', None) else x.variant}".strip()


def _rb(n):
    return f"{n:,}".replace(",", ".")


def _waktu(w):
    w = timezone.localtime(w)
    return f"{w.day} {svc.BULAN_PENDEK[w.month - 1]} {w:%H:%M}"


def _qty(n, x):
    return format_jumlah(n, *satuan_dari(x))


def harga_teks(b):
    """Harga seperti di nota: "331.455,2 disc 53+5%" (per satuan jual)."""
    from master.templatetags.master_tags import harga_isi
    s, k = satuan_dari(b)
    return f"{harga_isi(b)}{'/' + s if k > 1 else ''}" + (f" disc {b.diskon}%" if b.diskon else "")


def _modal_teks(n, x):
    return "kosong" if n is None else _rb(n * satuan_dari(x)[1])


# ---------------------------------------------------------------------------
# Membaca isian
# ---------------------------------------------------------------------------

def masuk(b):
    """Jumlah yang masuk stok toko ini (tanpa bagian yang dipisah untuk toko lain)."""
    return (b.jumlah_terima or 0) - ((b.jumlah_toko_lain or 0) if b.toko_lain_id else 0) if b is not None else 0


def terkunci(po, baris):
    """{baris_id: alasan} baris yang harga dan jumlahnya tidak bisa dikoreksi di sini."""
    baris = list(baris)
    hasil = {}
    ubah = set(Log.objects.filter(objek="varian", kolom="satuan", waktu__gt=_sejak(po),
                                  item_name__in={b.varian.item_name for b in baris}).values_list("item_name", "variant"))
    for b in baris:
        if (b.varian.item_name, b.varian.variant) in ubah:
            hasil[b.id] = "satuan jualnya diubah sesudah PO ini di-ACC"
    for bid in ReturBaris.objects.filter(retur__pembelian=po).values_list("baris_id", flat=True):
        hasil.setdefault(bid, "sudah pernah diretur ke supplier")
    return hasil


def _sejak(po):
    return po.acc_waktu or po.dibuat_waktu


def _berat(teks, nama):
    teks = str(teks or "").strip().replace(",", ".")
    if not teks:
        return None
    try:
        n = Decimal(teks)
    except Exception:
        raise Tolak(f"{nama}: berat tidak terbaca.") from None
    if n < 0:
        raise Tolak(f"{nama}: berat tidak boleh minus.")
    return n


def _ongkir(teks):
    n = baca_angka(teks, boleh_kosong=True)
    if n is not None and n < 0:
        raise Tolak("Ongkir tidak boleh minus.")
    return n


def _baca(po, data):
    """Isian halaman koreksi -> (pasangan [(baris lama / None, baris baru / None, diedit)], salinan PO, kunci).

    baris_json: baris lama {id, qty?, harga?, diskon?, berat?, ongkir?, hapus?}, hanya kolom yang diubah;
    barang tambahan {varian_id, qty, harga, diskon, lokasi, berat?, ongkir?}. Baris lama yang tidak dikirim = tetap.
    """
    from master.layanan.lokasi import baca as baca_lokasi
    from master.templatetags.master_tags import harga_isi
    try:
        daftar = json.loads(data.get("baris_json") or "[]")
        if not isinstance(daftar, list) or not all(isinstance(r, dict) for r in daftar):
            raise ValueError
    except ValueError:
        raise Tolak("Data barang tidak terbaca. Muat ulang halaman.") from None
    lama = list(po.baris.select_related("varian", "lokasi", "lokasi2", "toko_lain").order_by("id"))
    kunci = terkunci(po, lama)
    isi = {int(r["id"]): r for r in daftar if str(r.get("id") or "").isdigit()}
    if set(isi) - {b.id for b in lama}:
        raise Tolak("Ada baris yang sudah tidak ada di PO ini. Muat ulang halaman.")

    pasangan = []
    for b in lama:
        r, nama = isi.get(b.id) or {}, _nama(b)
        if r.get("hapus"):
            if b.id in kunci:
                raise Tolak(f"{nama} {kunci[b.id]}, jadi tidak bisa dihapus.")
            pasangan.append((b, None, True))
            continue
        x, diedit = copy.copy(b), False
        if r.get("qty") is not None:
            q = baca_qty(r["qty"], b, nama=nama)
            if q != (b.jumlah_terima or 0):
                if q <= 0:
                    raise Tolak(f"{nama}: jumlah harus lebih dari nol. Kalau barangnya memang salah, hapus barisnya.")
                if b.jumlah_pesan == b.jumlah_terima:   # pesanannya ikut salah ketik, bukan "datang kurang"
                    x.jumlah_pesan = q
                x.jumlah_terima = q
                if b.toko_lain_id and masuk(x) < 0:
                    raise Tolak(f"{nama}: {_qty(b.jumlah_toko_lain, b)} sudah dipisah untuk {b.toko_lain.nama}; "
                                "jumlahnya tidak bisa kurang dari itu.")
                if b.jumlah_lokasi2 and masuk(x) <= b.jumlah_lokasi2:
                    raise Tolak(f"{nama}: {_qty(b.jumlah_lokasi2, b)} ada di tempat kedua "
                                f"({b.lokasi2.nama if b.lokasi2 else 'Toko'}); jumlahnya harus lebih dari itu.")
                diedit = True
        if r.get("harga") is not None or r.get("diskon") is not None:
            svc.isi_harga(x, harga_isi(b) if r.get("harga") is None else r["harga"],
                          b.diskon if r.get("diskon") is None else r["diskon"])
            if (x.harga, x.harga_tepat, x.diskon) != (b.harga, b.harga_tepat, b.diskon):
                diedit = True
            else:
                x.harga_faktur = b.harga_faktur
        if diedit and b.id in kunci:
            raise Tolak(f"{nama} {kunci[b.id]}, jadi harga dan jumlahnya tidak bisa dikoreksi di sini.")
        if po.cara_bagi == "berat" and r.get("berat") is not None:
            x.berat = _berat(r["berat"], nama)
            diedit = diedit or x.berat != b.berat
        if po.cara_bagi == "manual" and r.get("ongkir") is not None:
            x.ongkir_isi = _ongkir(r["ongkir"])
            diedit = diedit or (x.ongkir_isi or 0) != (b.ongkir_isi or 0)
        pasangan.append((b, x, diedit))

    tambah = [r for r in daftar if not r.get("id")]
    info = {v.id: v for v in VarianInfo.objects.filter(
        pk__in=[int(r["varian_id"]) for r in tambah if str(r.get("varian_id") or "").isdigit()], sampah__isnull=True)}
    ada = {b.varian_id: x is not None for b, x, _ in pasangan}
    for r in tambah:
        v = info.get(int(r["varian_id"])) if str(r.get("varian_id") or "").isdigit() else None
        if v is None:
            raise Tolak("Ada barang yang sudah tidak ada. Hapus barisnya lalu cari lagi.")
        nama = _nama(v)
        if v.id in ada:
            raise Tolak(f"{nama} sudah ada di PO ini. Ubah angkanya di baris itu." if ada[v.id] else
                        f"{nama} sedang dihapus di atas. Batalkan hapusnya, lalu ubah angkanya.")
        ada[v.id] = True
        if not str(r.get("qty") or "").strip():
            raise Tolak(f"{nama}: isi jumlahnya.")
        q = baca_qty(r["qty"], v, nama=nama)
        if q <= 0:
            raise Tolak(f"{nama}: jumlah harus lebih dari nol.")
        x = PembelianBaris(pembelian=po, varian=v, item_name=v.item_name, variant=v.variant,
                           jumlah_pesan=q, jumlah_terima=q, harga=0)
        svc.isi_harga(x, r.get("harga"), r.get("diskon"))
        if svc.stok_ikut(po):
            lokasi = baca_lokasi(r.get("lokasi"))
            x.lokasi = lokasi if lokasi.jenis == "gudang" else None
        if po.cara_bagi == "berat":
            x.berat = _berat(r["berat"], nama) if r.get("berat") is not None else v.berat
        if po.cara_bagi == "manual":
            x.ongkir_isi = _ongkir(r.get("ongkir"))
        pasangan.append((None, x, True))
    if not any(x is not None for _, x, _ in pasangan):
        raise Tolak("Sisakan minimal satu barang di PO ini.")

    po2 = copy.copy(po)
    if "total_faktur" in data:
        t = baca_angka(data.get("total_faktur"), boleh_kosong=True)
        if t is not None and t <= 0:
            raise Tolak("Total di nota harus lebih dari nol, atau kosongkan.")
        po2.total_faktur = t
    if po.cara_bagi == "manual":
        po2.ongkir = sum(x.ongkir_isi or 0 for _, x, _ in pasangan if x is not None)
    return pasangan, po2, kunci


# ---------------------------------------------------------------------------
# Riwayat stok & modal sejak ACC
# ---------------------------------------------------------------------------

def _nomor_koreksi(catatan):
    m = re.match(r"Koreksi ([^:\s]+)", catatan or "")
    return m.group(1) if m else ""


class _Riwayat:
    """Kejadian yang menentukan modal tiap barang sejak PO ini di-ACC, dimuat sekali untuk semua barang.

    Modal rata sekarang = hasil berurutan dari pembelian (rata-rata tertimbang dengan stok saat itu), retur ke
    supplier, buka dus, dan perubahan tangan. Dengan mengulang urutan itu memakai angka PO yang benar, hasilnya sama
    dengan kalau PO diinput benar sejak awal, termasuk kalau sebagian barangnya sudah terjual.
    PO lain yang juga pernah dikoreksi dihitung dengan angkanya yang sudah benar, sejak PO itu di-ACC.
    """

    def __init__(self, po, info, nama_lama=()):
        self.po, self.t0 = po, _sejak(po)
        self.info = {v.id: v for v in info}
        ids = list(self.info)
        kini = {(v.item_name, v.variant): v.id for v in self.info.values()}
        nama = {**{(n, var): vid for vid, n, var in nama_lama}, **kini}     # log lama memakai nama lama
        semua_nama = {n for n, _ in nama}
        self.item = {kini[(i["item_name"], i["variant"])]: i for i in Item.objects.filter(
            item_name__in={n for n, _ in kini}).values("item_name", "variant", "in_stock", "cost_amount")
            if (i["item_name"], i["variant"]) in kini}

        # PO lain yang pernah dikoreksi untuk barang yang sama.
        kor = defaultdict(list)
        for vid, w, c in MutasiStok.objects.filter(varian_id__in=ids, jenis="koreksi_beli").values_list(
                "varian_id", "waktu", "catatan"):
            kor[vid].append((w, _nomor_koreksi(c)))
        for n, var, w, c in Log.objects.filter(
                item_name__in=semua_nama, kolom__in=KOLOM_MODAL, sumber="pembelian",
                catatan__startswith="Koreksi ").values_list("item_name", "variant", "waktu", "catatan"):
            if (n, var) in nama:
                kor[nama[(n, var)]].append((w, _nomor_koreksi(c)))
        self.acc = dict(Pembelian.objects.filter(nomor__in={x for d in kor.values() for _, x in d}, status="diterima")
                        .values_list("nomor", "acc_waktu"))
        self.acc[po.nomor] = self.t0
        self.mulai = {}
        for vid in ids:
            w0, awal = self.t0, po.nomor
            while True:
                lebih_awal = [(self.acc[x], x) for w, x in kor[vid] if w > w0 and self.acc.get(x) and self.acc[x] < w0]
                if not lebih_awal:
                    break
                w0, awal = min(lebih_awal)
            self.mulai[vid] = (w0, awal)
        t_min = min((w for w, _ in self.mulai.values()), default=self.t0)
        nomor_awal = {x for _, x in self.mulai.values()} | {po.nomor}

        self.mut, self.kasir, self.log = defaultdict(list), defaultdict(list), defaultdict(list)
        for m in MutasiStok.objects.filter(varian_id__in=ids).filter(
                Q(waktu__gt=t_min) | Q(jenis="beli", catatan__in=nomor_awal)).order_by("waktu", "id"):
            self.mut[m.varian_id].append(m)
        for n, var, j, s, w in MutasiKasir.objects.filter(
                item_name__in={n for n, _ in kini}, waktu__gt=t_min).order_by("waktu", "id").values_list(
                "item_name", "variant", "jumlah", "stok_sebelum", "waktu"):
            if (n, var) in kini:
                self.kasir[kini[(n, var)]].append((w, j, s))
        for x in Log.objects.filter(item_name__in=semua_nama, kolom__in=KOLOM_MODAL).filter(
                Q(waktu__gt=t_min) | Q(sumber="pembelian", catatan__in=nomor_awal)).order_by("waktu", "id"):
            if (x.item_name, x.variant) in nama:
                self.log[nama[(x.item_name, x.variant)]].append(x)
        self.dus = defaultdict(list)         # barang hasil buka dus -> [(waktu, modal per satuan / None)]
        for vid, w, harga in BukaDus.objects.filter(
                konversi__ke_id__in=ids, status="diterapkan", diputus_waktu__gt=t_min).order_by(
                "diputus_waktu", "id").values_list("konversi__ke_id", "diputus_waktu", "modal_satuan"):
            self.dus[vid].append((w, harga))
        diretur = {m.catatan.split(":")[0] for d in self.mut.values() for m in d if m.jenis == "retur_beli"}
        self.lain = defaultdict(dict)        # varian -> nomor PO lain -> (waktu ACC, jumlah masuk, modal)
        for b in PembelianBaris.objects.filter(varian_id__in=ids, pembelian__status="diterima").exclude(
                pembelian=po).filter(Q(pembelian__acc_waktu__gte=t_min) | Q(pembelian__nomor__in=diretur | nomor_awal)
                                     ).select_related("pembelian__toko"):
            if b.pembelian.acc_waktu and svc.stok_ikut(b.pembelian):
                self.lain[b.varian_id][b.pembelian.nomor] = (b.pembelian.acc_waktu, masuk(b), b.modal_satuan)
        self._kejadian = {}

    # -- keadaan pada satu waktu --

    def _awal_po(self, vid, nomor):
        """Mutasi barang datang PO itu saat ACC (None = barisnya baru ada lewat koreksi)."""
        return next((m for m in self.mut[vid] if m.jenis == "beli" and m.catatan == nomor), None)

    def stok(self, vid):
        return (self.item.get(vid) or {}).get("in_stock") or 0

    def stok_pada(self, vid, w):
        sesudah = [(m.waktu, m.stok_sebelum) for m in self.mut[vid] if m.waktu > w][:1]
        sesudah += [(k, s) for k, _, s in self.kasir[vid] if k > w][:1]
        return min(sesudah)[1] if sesudah else self.stok(vid)

    def nilai_pada(self, vid, kolom, w):
        """Nilai modal tepat sebelum waktu `w`: isi 'lama' dari perubahan pertama sejak itu."""
        for x in self.log[vid]:
            if x.kolom == kolom and x.waktu >= w:
                return int(x.lama) if x.lama.lstrip("-").isdigit() else None
        return self.info[vid].modal_rata if kolom == "modal_rata" else (self.item.get(vid) or {}).get("cost_amount")

    def _geser(self, vid, w, kecuali=""):
        """Tambahan stok seandainya PO yang belakangan dikoreksi sudah benar sejak di-ACC."""
        n = 0
        for m in self.mut[vid]:
            if m.jenis == "koreksi_beli" and m.waktu > w:
                x = _nomor_koreksi(m.catatan)
                if x != kecuali and self.acc.get(x) and self.acc[x] <= w:
                    n += m.jumlah
        return n

    # -- modal --

    def kejadian(self, vid):
        """(modal rata awal, modal terakhir awal, [Kejadian] urut waktu) sejak PO paling awal yang perlu diulang."""
        if vid in self._kejadian:
            return self._kejadian[vid]
        mulai, awal = self.mulai[vid]
        m0 = self._awal_po(vid, awal)
        w0 = m0.waktu if m0 else mulai
        hasil = []

        def beli(nomor, acc, jumlah, harga):
            m = self._awal_po(vid, nomor)
            hasil.append(Kejadian(m.waktu if m else acc, "beli", nomor, nomor == self.po.nomor,
                                  m.stok_sebelum if m else self.stok_pada(vid, acc), jumlah, harga, None, None))
        beli(self.po.nomor, self.t0, None, None)
        for nomor, (acc, jumlah, harga) in self.lain[vid].items():
            if acc >= mulai and jumlah > 0:
                beli(nomor, acc, jumlah, harga)
        for m in self.mut[vid]:
            if m.jenis == "retur_beli" and m.waktu >= w0:
                nomor = m.catatan.split(":")[0]
                harga = self.lain[vid].get(nomor, (None, None, None))[2]
                hasil.append(Kejadian(m.waktu, "retur", nomor, nomor == self.po.nomor, m.stok_sebelum, -m.jumlah,
                                      harga, None, None))
            elif m.jenis == "buka_dus" and m.jumlah > 0 and m.waktu >= w0:
                # Modal kemasan kosong = modal eceran tidak disentuh. Nilai yang sama tidak tercatat di log.
                w, harga = next(((w, h) for w, h in self.dus[vid] if w >= m.waktu), (None, None))
                if harga is not None:
                    hasil.append(Kejadian(m.waktu, "dus", "", False, m.stok_sebelum, m.jumlah, None,
                                          self.nilai_pada(vid, "modal_rata", m.waktu),
                                          self.nilai_pada(vid, "modal_rata", w)))
        for x in self.log[vid]:
            if x.kolom == "modal_rata" and x.waktu >= w0 and x.sumber != "pembelian" and x.catatan != "buka dus":
                hasil.append(Kejadian(x.waktu, "atur", "", False, 0, 0, None, None,
                                      int(x.baru) if x.baru.lstrip("-").isdigit() else None))
        hasil.sort(key=lambda k: k.waktu)
        self._kejadian[vid] = (self.nilai_pada(vid, "modal_rata", w0), self.nilai_pada(vid, "cost_amount", w0), hasil)
        return self._kejadian[vid]

    def _ulang(self, vid, jumlah, modal, *, geser=0, sampai=None):
        """Modal rata sekarang seandainya PO ini sejak awal berisi `jumlah` barang dengan modal `modal`.
        geser: selisih stok terhadap catatan sesudah PO ini, berlaku sampai waktu `sampai` (saat stok dibetulkan)."""
        r, terakhir, daftar = self.kejadian(vid)
        lewat = False
        for k in daftar:
            if k.tipe == "atur":
                r = k.baru
                continue
            stok = k.stok + self._geser(vid, k.waktu, k.nomor if k.tipe == "beli" else "")
            if lewat and (sampai is None or k.waktu < sampai):
                stok += geser
            stok = max(stok, 0)
            if k.tipe == "beli":
                n, harga = (jumlah, modal) if k.ini else (k.jumlah, k.harga)
                lewat = lewat or k.ini
                if n > 0:
                    dasar = r if r is not None else (terakhir if terakhir is not None else harga)
                    r = int(round((stok * dasar + n * harga) / (stok + n)))
            elif k.tipe == "retur":
                harga = modal if k.ini else k.harga
                if harga is None:
                    return GAGAL
                if r is not None and stok - k.jumlah > 0:
                    x = int(round((stok * r - k.jumlah * harga) / (stok - k.jumlah)))
                    r = x if x > 0 else r
            else:       # buka dus: nilai yang masuk dibaca dari perubahan yang tercatat, lalu dirata-rata ulang
                catat = max(k.stok, 0)
                nilai = k.baru * (catat + k.jumlah) - catat * (k.baru if k.lama is None else k.lama)
                r = int(round(nilai / k.jumlah if r is None else (stok * r + nilai) / (stok + k.jumlah)))
        return r

    def rata(self, vid, q0, m0, q1, m1, *, pasang, sampai):
        """(modal rata baru, alasan kalau dibiarkan)."""
        kini = self.info[vid].modal_rata
        lama = self._ulang(vid, q0, m0)
        if lama is GAGAL or (lama is None) != (kini is None) or (kini is not None and abs(lama - kini) > 1):
            return kini, "modal rata dibiarkan: ada perubahan lain sesudah ACC yang tidak bisa dihitung ulang"
        baru = self._ulang(vid, q1, m1, geser=q1 - q0, sampai=None if pasang else sampai)
        if baru is GAGAL:
            return kini, "modal rata dibiarkan: ada retur yang tidak bisa dihitung ulang"
        if baru == lama:
            atur = [k for k in self.kejadian(vid)[2] if k.tipe == "atur" and k.waktu > self.t0]
            return kini, (f"modal rata tetap: sudah diatur lagi {_waktu(atur[-1].waktu)}" if atur else "")
        return baru, ""

    def _ulang_terakhir(self, vid, jumlah, modal):
        """(modal terakhir, waktu diisi, siapa) seandainya PO ini sejak awal benar: yang mengisi paling akhir menang."""
        mulai, awal = self.mulai[vid]
        m0 = self._awal_po(vid, awal)
        w0 = m0.waktu if m0 else mulai
        isi = [(acc, harga, nomor) for nomor, (acc, n, harga) in self.lain[vid].items() if acc >= mulai and n > 0]
        isi += [(x.waktu, int(x.baru) if x.baru.isdigit() else None, x.nama_pengguna) for x in self.log[vid]
                if x.kolom == "cost_amount" and x.waktu >= w0 and x.sumber != "pembelian" and x.catatan != "buka dus"]
        isi += [(w, harga, "buka dus") for w, harga in self.dus[vid] if w >= w0 and harga is not None]
        if jumlah > 0:
            isi.append((self.t0, modal, self.po.nomor))
        if not isi:
            return self.nilai_pada(vid, "cost_amount", w0), None, ""
        w, harga, siapa = max(isi, key=lambda x: x[0])
        return harga, w, siapa

    def terakhir(self, vid, q0, m0, q1, m1):
        """(modal terakhir baru, alasan kalau dibiarkan)."""
        kini = (self.item.get(vid) or {}).get("cost_amount")
        if self._ulang_terakhir(vid, q0, m0)[0] != kini:
            return kini, "modal terakhir dibiarkan: ada perubahan lain yang tidak tercatat"
        baru, w, siapa = self._ulang_terakhir(vid, q1, m1)
        if w is not None and w > self.t0:
            return kini, (f"modal terakhir tetap: ada pembelian lebih baru ({siapa})" if siapa in self.lain[vid]
                          else f"modal terakhir tetap: diisi dari buka dus {_waktu(w)}" if siapa == "buka dus"
                          else f"modal terakhir tetap: sudah diubah {_waktu(w)} oleh {siapa}")
        return baru, ""

    def keluar(self, vid):
        """Teks barang yang sudah keluar sesudah ACC; angkanya di sana tetap memakai modal lama."""
        v, mut = self.info[vid], [m for m in self.mut[vid] if m.waktu > self.t0 and m.jumlah < 0]
        jual = -sum(j for w, j, _ in self.kasir[vid] if w > self.t0 and j < 0) \
            - sum(m.jumlah for m in mut if m.jenis == "jual_manual")
        dus = -sum(m.jumlah for m in mut if m.jenis == "buka_dus")
        kirim = -sum(m.jumlah for m in mut if m.jenis == "transfer_keluar")
        teks = []
        if jual:
            teks.append(f"{_qty(jual, v)} sudah terjual sejak ACC: laba di nota itu tetap memakai modal lama")
        if dus:
            teks.append(f"{_qty(dus, v)} sudah dibuka jadi eceran: modal ecerannya tidak ikut dikoreksi")
        if kirim:
            teks.append(f"{_qty(kirim, v)} sudah dikirim ke toko lain memakai modal lama")
        return teks


def _pembetulan(po, riwayat, pasangan_tempat):
    """{(varian_id, lokasi_id): (waktu paling awal, teks)} barang yang stoknya sudah dihitung atau dibetulkan di
    tempat itu sesudah PO di-ACC. Menambah stok lagi di sana akan terhitung dua kali."""
    from master.layanan.lokasi import lokasi_toko
    from master.layanan.sesi_opname import riwayat_hitung
    t0, toko = _sejak(po), lokasi_toko().id
    kena = defaultdict(list)
    ids = {vid for vid, _ in pasangan_tempat}
    label = dict(MutasiStok.JENIS)
    for vid in ids:
        for m in riwayat.mut[vid]:
            if m.jenis in PEMBETULAN and m.waktu > t0:
                kena[(vid, m.lokasi_id or toko)].append((m.waktu, f"{label[m.jenis].lower()} {_waktu(m.waktu)}"
                                                         + (f" ({m.catatan[:80]})" if m.catatan else "")))
    for k, r in riwayat_hitung(ids).items():
        if r["waktu"] > t0:
            kena[k].append((r["waktu"], f"{r['sumber']} {_waktu(r['waktu'])}: dihitung {r['jumlah']}"))
    for vid, lid, w, oid, n in OpnameBaris.objects.filter(
            varian_id__in=ids, waktu_hitung__gt=t0, opname__status__in=("draf", "diajukan")).filter(
            Q(opname__toko=None) | Q(opname__toko__stok_di_kasir=True)).values_list(
            "varian_id", "opname__lokasi_id", "waktu_hitung", "opname_id", "hitung"):
        kena[(vid, lid or toko)].append((w, f"stok opname #{oid} {_waktu(w)}: dihitung {n}, menunggu ACC"))
    return {k: (min(w for w, _ in d), max(d)[1]) for k, d in kena.items() if k in pasangan_tempat}


# ---------------------------------------------------------------------------
# Rencana (pratinjau = yang diterapkan)
# ---------------------------------------------------------------------------

def rencana(po, data):
    """Hitung semua akibat koreksi tanpa menyimpan. data: baris_json, total_faktur, stok_paksa (daftar varian_id yang
    stoknya tetap diubah walau sudah dihitung sesudah ACC)."""
    from master.layanan.lokasi import lokasi_toko, stok_di
    if po.status != "diterima":
        raise Tolak("Koreksi barang hanya untuk PO yang sudah di-ACC. PO ini masih bisa diubah langsung.")
    pasangan, po2, kunci = _baca(po, data)
    paksa = data.getlist("stok_paksa") if hasattr(data, "getlist") else (data.get("stok_paksa") or [])
    paksa = {int(x) for x in paksa if str(x).isdigit()}
    hasil = svc.hitung(po2, daftar=[x for _, x, _ in pasangan if x is not None])
    if hasil["kurang_berat"] and (po2.ongkir or po2.bongkar or po2.ongkir_kiriman or po2.bongkar_kiriman):
        raise Tolak("Ongkir PO ini dibagi menurut berat, tapi berat belum diisi untuk: "
                    + ", ".join(_nama(b) for b in hasil["kurang_berat"][:5]) + ".")
    if hasil["total"] <= 0:
        raise Tolak("Total nota jadi nol. Periksa harganya.")
    hitungan = {id(h["objek"]): h for h in hasil["baris"]}
    ikut = svc.stok_ikut(po)

    baris = []
    for b, x, diedit in pasangan:
        h = hitungan.get(id(x)) if x is not None else None
        v = (b or x).varian
        baris.append({
            "b": b, "x": x, "h": h, "v": v, "vid": v.id, "diedit": diedit,
            "jenis": "tambah" if b is None else "hapus" if x is None else "ubah",
            "q0": masuk(b), "q1": masuk(x), "m0": b.modal_satuan if b is not None else 0,
            "m1": h["modal_satuan"] if h else 0, "lewati": bool(b is not None and "satuan" in kunci.get(b.id, "")),
            "ubah": [], "catatan": [], "delta": [], "tahan": "", "pasang": True, "peringatan": [],
        })
    kena = [r for r in baris if ikut and not r["lewati"] and (r["q0"] or r["q1"])
            and (r["q0"] != r["q1"] or r["m0"] != r["m1"])]
    riwayat = _Riwayat(po, [r["v"] for r in kena], [(r["vid"], r["b"].item_name, r["b"].variant)
                                                    for r in kena if r["b"] is not None]) if kena else None

    toko = lokasi_toko() if ikut else None
    for r in kena:
        b, x = r["b"], r["x"]
        if x is None:
            n2 = b.jumlah_lokasi2 or 0
            r["delta"] = [(l, n) for l, n in ((b.lokasi, -(r["q0"] - n2)), (b.lokasi2, -n2)) if n]
        elif r["q1"] != r["q0"]:
            r["delta"] = [((b or x).lokasi, r["q1"] - r["q0"])]
    betul = _pembetulan(po, riwayat, {(r["vid"], l.id if l else toko.id) for r in kena for l, _ in r["delta"]}) \
        if any(r["delta"] for r in kena) else {}

    for r in kena:
        v, vid = r["v"], r["vid"]
        if vid not in riwayat.item:      # barangnya sudah dibuang ke sampah: tidak ada stok & modal yang bisa diubah
            if r["diedit"]:
                raise Tolak(f"{_nama(v)} sudah tidak ada di daftar barang. Pulihkan dulu dari keranjang sampah.")
            continue
        tahan = [betul[k] for k in ((vid, l.id if l else toko.id) for l, _ in r["delta"]) if k in betul]
        r["tahan"] = max(tahan)[1] if tahan else ""
        r["paksa"] = vid in paksa
        r["pasang"] = bool(r["delta"]) and (not tahan or r["paksa"])
        r["stok0"] = riwayat.stok(vid)
        r["stok1"] = r["stok0"] + (sum(n for _, n in r["delta"]) if r["pasang"] else 0)
        r["terakhir0"] = riwayat.item[vid]["cost_amount"]
        r["rata0"] = v.modal_rata
        if r["m0"] != r["m1"] or not r["q0"] or not r["q1"]:
            r["terakhir1"], ket = riwayat.terakhir(vid, r["q0"], r["m0"], r["q1"], r["m1"])
        else:
            r["terakhir1"], ket = r["terakhir0"], ""
        if ket:
            r["catatan"].append(ket)
        r["rata1"], ket = riwayat.rata(vid, r["q0"], r["m0"], r["q1"], r["m1"],
                                       pasang=r["pasang"], sampai=min(tahan)[0] if tahan else None)
        if ket:
            r["catatan"].append(ket)
        if r["rata1"] != r["rata0"]:
            r["catatan"] += riwayat.keluar(vid)
        if r["pasang"]:
            for l, n in r["delta"]:
                if l is not None and n < 0 and stok_di(v, l) + n < 0:
                    r["peringatan"].append(f"stok di {l.nama} jadi {_qty(stok_di(v, l) + n, v)}; barangnya mungkin "
                                           "sudah dipindah. Cek di Stok per lokasi")
            if r["stok1"] < 0 and r["stok1"] < r["stok0"]:
                r["peringatan"].append("stok jadi minus")
    for r in baris:
        if r["lewati"] and (r["m0"] != r["m1"]):
            r["catatan"].append(f"{kunci[r['b'].id]}, jadi modalnya tidak diubah")

    r0, r1 = po.total, hasil["total"]
    diubah = any(r["diedit"] for r in baris) or po2.total_faktur != po.total_faktur
    rinci = [_tampil(r, ikut) for r in baris if r["diedit"]]
    geser = [t for t in (_tampil(r, ikut) for r in baris if not r["diedit"]) if t["berubah"]]
    return {"ada": diubah, "baris": rinci, "geser": geser if diubah else [], "ikut": ikut,
            "total": [r0, r1], "sisa": [po.sisa, po.sisa - r0 + r1], "ongkir": [po.ongkir, po2.ongkir], "hasil": hasil, "po2": po2, "isi": baris,
            "peringatan": _peringatan(po, po2, hasil, baris) if diubah else []}


def _tampil(r, ikut):
    """Satu baris rencana dalam teks jadi, untuk pratinjau dan riwayat koreksi."""
    b, x, v = r["b"], r["x"], r["v"]
    ubah = []
    if r["jenis"] == "ubah":
        if b.jumlah_terima != x.jumlah_terima:
            ubah.append(["jumlah", _qty(b.jumlah_terima or 0, v), _qty(x.jumlah_terima, v)])
        if harga_teks(b) != harga_teks(x):
            ubah.append(["harga", harga_teks(b), harga_teks(x)])
        if b.berat != x.berat:
            ubah.append(["berat", f"{b.berat or '-'} kg", f"{x.berat or '-'} kg"])
        if (b.ongkir_isi or 0) != (x.ongkir_isi or 0):
            ubah.append(["ongkir", _rb(b.ongkir_isi or 0), _rb(x.ongkir_isi or 0)])
    y = x or b
    isi = "" if r["jenis"] == "ubah" else f"{_qty(y.jumlah_terima or 0, v)} × {harga_teks(y)}"
    if r["jenis"] == "tambah" and ikut:
        isi += f", ditaruh di {y.lokasi.nama if y.lokasi else 'Toko'}"
    hasil = {"vid": r["vid"], "nama": _nama(y), "jenis": r["jenis"], "isi": isi, "ubah": ubah,
             "catatan": list(r["catatan"]), "peringatan": list(r["peringatan"]), "tahan": r["tahan"],
             "paksa": r.get("paksa", False), "delta": _qty(abs(sum(n for _, n in r["delta"])), v) if r["delta"] else "",
             "tambah": sum(n for _, n in r["delta"]) > 0, "stok": None, "terakhir": None, "rata": None}
    if "stok0" in r:
        hasil["stok"] = [_qty(r["stok0"], v), _qty(r["stok1"], v)]
        hasil["terakhir"] = [_modal_teks(r["terakhir0"], v), _modal_teks(r["terakhir1"], v)]
        hasil["rata"] = [_modal_teks(r["rata0"], v), _modal_teks(r["rata1"], v)]
    hasil["berubah"] = any(p and p[0] != p[1] for p in (hasil["stok"], hasil["terakhir"], hasil["rata"]))
    return hasil


def _peringatan(po, po2, hasil, baris):
    daftar = []
    if po2.total_faktur is not None and abs(hasil["pembulatan"]) > 1000:
        daftar.append(f"Total di nota {_rb(po2.total_faktur)}, hitungan barang {_rb(hasil['total_hitung'])}. Selisih "
                      f"{_rb(abs(hasil['pembulatan']))} dibagi ke modal semua barang. Kalau bukan pembulatan, "
                      "betulkan barangnya atau total notanya.")
    sisa = po.sisa - po.total + hasil["total"]
    if sisa < 0:
        daftar.append(f"Yang sudah dibayar jadi lebih {_rb(-sisa)} dari hutangnya. Catat di \"uang kembali\" saat "
                      "supplier mengembalikannya.")
    if po.tt_id and hasil["total"] != po.total:
        nama = f"TT {po.tt.nomor or '#' + str(po.tt_id)}"
        daftar.append(f"PO ini ada di {nama}" + (" yang sudah lunas." if po.tt.status == "lunas"
                                                 else ". Sisa yang harus dibayar di TT itu ikut berubah."))
    diedit = {r["vid"] for r in baris if r["diedit"] and r["b"] is not None}
    for l in po.lanjutan.filter(status="dibuat"):
        nunggu = [b for b in l.baris.all() if b.varian_id in diedit]
        if nunggu:
            daftar.append(f"{l.nomor} masih menunggu sisa {', '.join(_nama(b) for b in nunggu)}. Kalau sebenarnya "
                          "sudah datang semua, ubah atau batalkan PO itu.")
    return daftar


# ---------------------------------------------------------------------------
# Simpan
# ---------------------------------------------------------------------------

def simpan(pengguna, po, data, *, hak):
    """Terapkan koreksi. Hanya baris yang berubah yang disentuh; stok dan modal lewat catatan seperti biasa."""
    from master.layanan.lokasi import ubah_gudang
    if not boleh(pengguna, hak):
        raise Tolak("Koreksi barang hanya untuk pemilik.")
    alasan = rapikan_teks(data.get("alasan"))[:300]
    if not alasan:
        raise Tolak("Isi alasan koreksinya.")
    with transaction.atomic():
        po = Pembelian.objects.select_for_update().get(pk=po.pk)
        if data.get("versi") != versi(po):
            raise Tolak("PO ini sudah berubah sejak halaman ini dibuka. Muat ulang halaman, lalu ulangi koreksinya.")
        # Rencana dihitung dua kali: sekali untuk tahu barang mana yang dikunci, sekali lagi setelah terkunci,
        # supaya penjualan yang masuk di antaranya ikut terhitung.
        kena = {r["vid"]: r["v"] for r in rencana(po, data)["isi"] if "stok0" in r}
        for v in VarianInfo.objects.select_for_update().filter(pk__in=kena).order_by("pk"):
            list(Item.objects.select_for_update().filter(item_name=v.item_name, variant=v.variant))
        r = rencana(po, data)
        if not r["ada"]:
            raise Tolak("Belum ada yang diubah.")
        for x in r["isi"]:
            if x["x"] is None:
                x["b"].delete()
        for x in r["isi"]:
            _simpan_baris(x)
        for x in r["isi"]:
            if "stok0" not in x:
                continue
            v, item = x["v"], Item.objects.filter(item_name=x["v"].item_name, variant=x["v"].variant)
            if x["pasang"]:
                jalan = x["stok0"]
                for l, n in x["delta"]:
                    MutasiStok.objects.create(
                        pengguna=pengguna, nama_pengguna=pengguna.username, varian=v, item_name=v.item_name,
                        variant=v.variant, jenis="koreksi_beli", jumlah=n, stok_sebelum=jalan, stok_sesudah=jalan + n,
                        catatan=f"Koreksi {po.nomor}: {alasan}", lokasi=l)
                    jalan += n
                    ubah_gudang(v, l, n)
                item.update(in_stock=jalan)
            if x["terakhir1"] != x["terakhir0"]:
                item.update(cost_amount=x["terakhir1"])
                layanan.catat(pengguna, sumber="pembelian", item_name=v.item_name, variant=v.variant,
                              kolom="cost_amount", lama=x["terakhir0"], baru=x["terakhir1"], catatan=f"Koreksi {po.nomor}")
            if x["rata1"] != x["rata0"]:
                VarianInfo.objects.filter(pk=v.pk).update(modal_rata=x["rata1"])
                layanan.catat(pengguna, sumber="pembelian", item_name=v.item_name, variant=v.variant,
                              kolom="modal_rata", lama=x["rata0"], baru=x["rata1"], catatan=f"Koreksi {po.nomor}")
        lama, hasil = po.total, r["hasil"]
        po.total_dpp, po.total_ppn, po.total = hasil["total_dpp"], hasil["total_ppn"], hasil["total"]
        po.total_faktur, po.ongkir = r["po2"].total_faktur, r["po2"].ongkir
        po.save(update_fields=["total_dpp", "total_ppn", "total", "total_faktur", "ongkir"])
        k = KoreksiPembelian.objects.create(pembelian=po, alasan=alasan, oleh=pengguna.username, total_lama=lama,
                                            total_baru=po.total, rincian=[_riwayat(t) for t in r["baris"]])
        layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="koreksi", lama=lama, baru=po.total,
                      catatan=f"{po.nomor}: {alasan}"[:500])
    k.ringkas = "; ".join(_ringkas(t) for t in r["baris"])
    return k


def _simpan_baris(r):
    x, h = r["x"], r["h"]
    if x is None:
        return
    x.dpp, x.ppn, x.modal_satuan = h["dpp"], h["ppn"], h["modal_satuan"]
    x.ongkir, x.bongkar = h["ongkir"], h["bongkar"]
    if r["b"] is None:
        x.save()
    else:
        x.save(update_fields=["jumlah_pesan", "jumlah_terima", "harga", "harga_faktur", "diskon", "harga_tepat", "berat",
                              "ongkir_isi", "dpp", "ppn", "modal_satuan", "ongkir", "bongkar"])
    if x.berat and r["diedit"]:   # diingat untuk faktur berikutnya, sama dengan ACC
        VarianInfo.objects.filter(pk=x.varian_id).exclude(berat=x.berat).update(berat=x.berat)


def _riwayat(t):
    ubah = list(t["ubah"])
    for label, kunci in (("stok", "stok"), ("modal terakhir", "terakhir"), ("modal rata", "rata")):
        if t[kunci] and t[kunci][0] != t[kunci][1]:
            ubah.append([label, *t[kunci]])
    catatan = [f"stok tidak diubah: {t['tahan']}"] if t["tahan"] and not t["paksa"] else []
    return {"nama": t["nama"], "jenis": t["jenis"], "isi": t["isi"], "ubah": ubah, "catatan": catatan + t["catatan"]}


def _ringkas(t):
    if t["jenis"] == "tambah":
        return f"{t['nama']} ditambah"
    if t["jenis"] == "hapus":
        return f"{t['nama']} dihapus"
    return f"{t['nama']}: " + ", ".join(f"{a} {b} → {c}" for a, b, c in t["ubah"])
