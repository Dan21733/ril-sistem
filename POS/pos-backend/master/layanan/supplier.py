"""Nama lain (alias) supplier.

Di toko satu supplier disebut macam-macam: nama perusahaan, nama pemilik,
nama sales, atau singkatan. Alias disimpan sebagai teks dipisah koma di
`Supplier.alias`; jumlah supplier kecil (puluhan), jadi pencocokan cukup di Python.
"""
from django.db.models import Q

from master.layanan.inti import Tolak, rapikan_teks
from master.models import Supplier


def rapikan_alias(teks, nama=""):
    """'ko ahong ,  SJ, sj' -> 'ko ahong, SJ' (tanpa dobel, tanpa nama utamanya)."""
    hasil, sudah = [], {rapikan_teks(nama).casefold()} if nama else set()
    for bagian in str(teks or "").replace("\n", ",").replace(";", ",").split(","):
        a = rapikan_teks(bagian)[:80]
        if a and a.casefold() not in sudah:
            sudah.add(a.casefold())
            hasil.append(a)
    gabung = ", ".join(hasil)
    if len(gabung) > 500:
        raise Tolak("Nama lain terlalu panjang (maksimal 500 huruf).")
    return gabung


def _semua_nama(s):
    return [s.nama, *s.daftar_alias]


def cek_bentrok(nama, alias, kecuali=None):
    """Tolak kalau nama/alias sudah dipakai supplier lain (nanti pencarian jadi ambigu)."""
    baru = {x.casefold(): x for x in [nama, *[a for a in alias.split(", ") if a]]}
    qs = Supplier.objects.all()
    if kecuali is not None:
        qs = qs.exclude(pk=kecuali.pk)
    for s in qs:
        for n in _semua_nama(s):
            if n.casefold() in baru:
                raise Tolak(f"'{baru[n.casefold()]}' sudah dipakai supplier {s.nama}.")


def cari_persis(nama):
    """Supplier yang nama atau salah satu aliasnya sama persis (tanpa beda huruf besar)."""
    nama = rapikan_teks(nama)
    if not nama:
        return None
    s = Supplier.objects.filter(nama__iexact=nama).first()
    if s:
        return s
    kunci = nama.casefold()
    for s in Supplier.objects.exclude(alias=""):
        if any(a.casefold() == kunci for a in s.daftar_alias):
            return s
    return None


def q_cari(kata, awalan=""):
    """Q untuk mencari supplier berdasarkan nama atau alias (awalan mis. 'supplier__')."""
    return Q(**{f"{awalan}nama__icontains": kata}) | Q(**{f"{awalan}alias__icontains": kata})


# ---------------------------------------------------------------------------
# Nota per supplier (3 Des 2026): PO dan faktur catat langsung dalam satu daftar,
# supaya gampang mencari semua nota satu perusahaan.
# ---------------------------------------------------------------------------

STATUS_NOTA = [
    ("dipesan", "Dipesan"),
    ("datang", "Datang, tunggu ACC"),
    ("belum_bayar", "Belum bayar"),
    ("lunas", "Lunas"),
    ("batal", "Batal"),
]
# Pilihan saring di daftar nota: status + "Menunggu tagihan" (15 Des 2026: barang sudah datang, kertas tagihan menyusul).
PILIHAN_STATUS = STATUS_NOTA[:3] + [("tagihan", "Menunggu tagihan")] + STATUS_NOTA[3:]


def _status_po(p):
    if p.status == "dibuat":
        return "dipesan"
    if p.status == "menunggu":
        return "datang"
    if p.status == "batal":
        return "batal"
    return "lunas" if p.sisa <= 0 else "belum_bayar"


def nota(*, supplier=None, saring=None, cari=""):
    """Semua nota supplier, terbaru dulu: [dict(jenis, id, nomor, sub, tanggal, supplier, status, label,
    total, sisa, jatuh_tempo, terlambat, foto)].

    jenis "po" = pembelian lewat pesanan, "faktur" = faktur yang dicatat langsung.
    `saring(qs)` membatasi ke toko yang sedang dibuka (lihat layanan.toko.saring).
    Total PO yang belum datang = perkiraan dari jumlah pesan x harga.
    """
    from django.db.models import Count, F, Sum
    from django.utils import timezone
    from master.models import FakturManual, Pembelian
    hari_ini = timezone.localdate()
    label = dict(STATUS_NOTA)
    po = Pembelian.objects.select_related("supplier", "tt")
    fk = FakturManual.objects.select_related("supplier", "tt")
    if supplier is not None:
        po, fk = po.filter(supplier=supplier), fk.filter(supplier=supplier)
    if saring:
        po, fk = saring(po), saring(fk)
    cari = rapikan_teks(cari)
    if cari:
        qp = (Q(nomor__icontains=cari) | Q(nomor_faktur__icontains=cari) | Q(catatan__icontains=cari) | Q(nomor_so__icontains=cari)
              | Q(nomor_surat_jalan__icontains=cari) | q_cari(cari, "supplier__"))
        qf = Q(nomor_faktur__icontains=cari) | Q(keterangan__icontains=cari) | Q(catatan__icontains=cari) | q_cari(cari, "supplier__")
        po, fk = po.filter(qp), fk.filter(qf)
    from django.db.models.functions import Coalesce
    perkiraan = dict(Pembelian.objects.filter(pk__in=po.filter(status__in=("dibuat", "menunggu")).values("pk")).annotate(
        n=Sum(Coalesce(F("baris__jumlah_terima"), F("baris__jumlah_pesan")) * F("baris__harga"))).values_list("pk", "n"))
    foto_po = dict(po.annotate(n=Count("foto")).values_list("pk", "n"))
    foto_fk = dict(fk.annotate(n=Count("foto")).values_list("pk", "n"))
    hasil = []
    for p in po:
        st = _status_po(p)
        total = (perkiraan.get(p.pk) or 0) if st in ("dipesan", "datang") else p.total - p.diretur
        sisa = p.sisa if st in ("belum_bayar", "lunas") else 0
        hasil.append({
            "jenis": "po", "id": p.pk, "nomor": p.nomor_faktur or p.nomor, "sub": p.nomor if p.nomor_faktur else "",
            "tanggal": p.tanggal_faktur or p.tanggal_terima or p.tanggal_pesan, "supplier": p.supplier,
            "status": st, "label": label[st], "total": total, "sisa": max(sisa, 0), "jatuh_tempo": p.tempo,
            "tempo_kira": p.tempo_kira, "terlambat": bool(st == "belum_bayar" and p.tempo and p.tempo < hari_ini),
            "jenis_tagihan": p.jenis_tagihan,
            "tunggu_tagihan": p.jenis_tagihan == "belum" and st in ("datang", "belum_bayar"),
            "foto": foto_po.get(p.pk, 0), "perkiraan": st in ("dipesan", "datang"), "dibuat": p.dibuat_waktu,
            "tt": p.tt if p.tt_id and p.tt.status != "batal" else None,
            "bisa_tt": st == "belum_bayar" and not (p.tt_id and p.tt.status == "belum"),
        })
    for f in fk:
        st = "lunas" if f.lunas else "belum_bayar"
        hasil.append({
            "jenis": "faktur", "id": f.pk, "nomor": f.nomor_faktur, "sub": "catat langsung",
            "tanggal": f.tanggal_faktur, "supplier": f.supplier, "status": st, "label": label[st],
            "total": f.total, "sisa": max(f.sisa, 0), "jatuh_tempo": f.tempo, "tempo_kira": f.tempo_kira,
            "terlambat": bool(st == "belum_bayar" and f.tempo and f.tempo < hari_ini),
            "jenis_tagihan": "", "tunggu_tagihan": False,
            "foto": foto_fk.get(f.pk, 0), "perkiraan": False, "dibuat": f.dibuat_waktu,
            "tt": f.tt if f.tt_id and f.tt.status != "batal" else None,
            "bisa_tt": st == "belum_bayar" and not (f.tt_id and f.tt.status == "belum"),
        })
    # Satu faktur untuk beberapa kedatangan (kiriman bertahap): tandai supaya mudah dicari & masuk TT bersama.
    from collections import Counter
    kunci = lambda x: (x["supplier"].pk, x["nomor"].strip().lower()) if x["jenis"] == "po" and x["sub"] else None
    n = Counter(k for k in map(kunci, hasil) if k)
    for x in hasil:
        k = kunci(x)
        x["faktur_sama"] = n[k] if k and n[k] > 1 else 0
        x["kunci_faktur"] = f"{k[0]}|{k[1]}" if k else ""
    hasil.sort(key=lambda x: (x["tanggal"], x["id"]), reverse=True)
    return hasil


def ringkas(daftar):
    """Jumlah per status + total hutang dari hasil nota()."""
    n = {k: 0 for k, _ in STATUS_NOTA}
    for x in daftar:
        n[x["status"]] += 1
    n["tagihan"] = sum(1 for x in daftar if x["tunggu_tagihan"])
    hutang = sum(x["sisa"] for x in daftar if x["status"] == "belum_bayar")
    return {"n": n, "semua": len(daftar) - n["batal"], "hutang": hutang,
            "terlambat": sum(1 for x in daftar if x["terlambat"])}


URUT_NOTA = [("tanggal", "Tanggal nota"), ("input", "Terakhir diinput"), ("tempo", "Jatuh tempo")]


def urutkan(daftar, urut):
    """Urutan daftar nota (13 Des 2026). tanggal = tanggal nota terbaru (bawaan); input = yang terakhir dicatat
    dulu; tempo = belum bayar dengan jatuh tempo terdekat dulu (yang lewat tempo paling atas), sisanya per tanggal."""
    from datetime import date
    if urut == "input":
        return sorted(daftar, key=lambda x: (x["dibuat"].timestamp() if x.get("dibuat") else 0, x["id"]), reverse=True)
    if urut == "tempo":
        ada = sorted([x for x in daftar if x["status"] == "belum_bayar" and x["jatuh_tempo"]],
                     key=lambda x: (x["jatuh_tempo"], x["tanggal"] or date.min, x["id"]))
        tanpa = [x for x in daftar if not (x["status"] == "belum_bayar" and x["jatuh_tempo"])]
        return ada + tanpa
    return daftar


def saring_status(daftar, status):
    if status == "tagihan":
        return [x for x in daftar if x["tunggu_tagihan"]]
    if status in dict(STATUS_NOTA):
        return [x for x in daftar if x["status"] == status]
    return [x for x in daftar if x["status"] != "batal"]
