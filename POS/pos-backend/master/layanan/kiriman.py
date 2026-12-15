"""Satu surat jalan, beberapa faktur (rancangan 13 Des 2026, `claude/rancangan-surat-jalan-multi-faktur.md`).

- Kiriman = satu surat jalan / satu truk. Fakturnya (Pembelian) boleh dari supplier berbeda, tapi satu toko.
- Hutang, tempo, TT, PPN, dan ACC tetap per faktur.
- Ongkir & bongkar kiriman (dibayar sendiri) dibagi ke faktur yang belum di-ACC; bagian faktur yang sudah
  di-ACC dibekukan dan tidak dihitung ulang. Di dalam faktur, bagian itu dibagi ke barang seperti ongkir biasa.
"""
from decimal import Decimal

from django.db import transaction

from master.layanan import inti as layanan
from master.layanan.inti import Tolak, baca_angka, rapikan_teks
from master.layanan.satuan import satuan_dari
from master.models import Kiriman, Pembelian

TERBUKA = ("dibuat", "menunggu")


def boleh_sesudah_acc(pengguna, hak):
    """Menggabung faktur yang sudah di-ACC hanya untuk pemilik (akun dengan semua hak), bukan admin keuangan."""
    from master.akun.akses import SEMUA_HAK
    return getattr(pengguna, "is_superuser", False) or set(SEMUA_HAK) <= set(hak)


def _qty(b):
    return b.jumlah_terima if b.jumlah_terima is not None else b.jumlah_pesan


def bobot(po, cara):
    """Dasar pembagian satu faktur: nilai barang, berat (kg), atau jumlah barang (per satuan jual)."""
    total = Decimal(0)
    for b in po.baris.all():
        q = _qty(b) or 0
        if cara == "nilai":
            total += (b.harga_tepat if b.harga_tepat is not None else Decimal(b.harga)) * q
            continue
        n = Decimal(q) / (satuan_dari(b)[1] or 1)
        if cara == "berat":
            total += n * b.berat if b.berat else 0
        else:
            total += n
    return total


def _bagi(isi, total, bobot_, kunci):
    from master.layanan.pembelian import _bagi as bagi
    bagi(isi, total, bobot_, kunci)


def bagi(kiriman):
    """Hitung ulang bagian ongkir/bongkar tiap faktur yang belum di-ACC. Faktur batal tidak kebagian."""
    if kiriman is None:
        return
    semua = list(kiriman.faktur.prefetch_related("baris"))
    beku = [p for p in semua if p.status == "diterima"]
    buka = [p for p in semua if p.status in TERBUKA]
    for p in semua:
        if p.status == "batal" and (p.ongkir_kiriman or p.bongkar_kiriman):
            Pembelian.objects.filter(pk=p.pk).update(ongkir_kiriman=0, bongkar_kiriman=0)
    sisa_ongkir = max(kiriman.ongkir - sum(p.ongkir_kiriman for p in beku), 0)
    sisa_bongkar = max(kiriman.bongkar - sum(p.bongkar_kiriman for p in beku), 0)
    isi = [{"po": p, "ongkir": 0, "bongkar": 0} for p in buka]
    if not isi:
        return
    if kiriman.cara_bagi == "manual":
        manual = kiriman.bagian_manual or {}
        for r in isi:
            r["ongkir"] = max(int(manual.get(str(r["po"].pk)) or 0), 0)
        dasar = [Decimal(r["ongkir"]) for r in isi]
    else:
        dasar = [bobot(r["po"], kiriman.cara_bagi) for r in isi]
    if not any(w > 0 for w in dasar):
        dasar = [bobot(r["po"], "nilai") for r in isi]
    if not any(w > 0 for w in dasar):
        dasar = [Decimal(1)] * len(isi)
    if kiriman.cara_bagi != "manual":
        _bagi(isi, sisa_ongkir, dasar, "ongkir")
    _bagi(isi, sisa_bongkar, dasar, "bongkar")
    for r in isi:
        p = r["po"]
        if (p.ongkir_kiriman, p.bongkar_kiriman) != (r["ongkir"], r["bongkar"]):
            Pembelian.objects.filter(pk=p.pk).update(ongkir_kiriman=r["ongkir"], bongkar_kiriman=r["bongkar"])
            p.ongkir_kiriman, p.bongkar_kiriman = r["ongkir"], r["bongkar"]


def _isi_kepala(kiriman, data):
    def angka(nama):
        n = baca_angka(data.get(nama), boleh_kosong=True) or 0
        if n < 0:
            raise Tolak("Ongkir dan bongkar tidak boleh minus.")
        return n
    cara = data.get("cara_bagi") or kiriman.cara_bagi or "nilai"
    if cara not in dict(Kiriman.CARA_BAGI):
        raise Tolak("Pilih cara membagi ongkir.")
    kiriman.cara_bagi = cara
    if "nomor_surat_jalan" in data:
        kiriman.nomor_surat_jalan = rapikan_teks(data.get("nomor_surat_jalan"))[:60]
    if "ekspedisi" in data:
        kiriman.ekspedisi = rapikan_teks(data.get("ekspedisi"))[:100]
    if "pengirim" in data:
        from master.layanan.pembelian import baca_pengirim
        kiriman.pengirim = baca_pengirim(data.get("pengirim"))
        if kiriman.pengirim == "supplier" and kiriman.pk and kiriman.faktur.order_by().values("supplier").distinct().count() > 1:
            raise Tolak("Surat jalan ini berisi faktur dari beberapa supplier, jadi tidak bisa \"diantar supplier\". "
                        "Pilih ekspedisi atau sopir panggilan.")
    if "tanggal" in data:
        from master.layanan.pembelian import baca_tanggal
        kiriman.tanggal = baca_tanggal(data.get("tanggal"), label="Tanggal datang")
    if "catatan" in data:
        kiriman.catatan = rapikan_teks(data.get("catatan"))[:300]
    if cara == "manual":
        manual = {}
        for p in kiriman.faktur.all() if kiriman.pk else []:
            kunci = f"bagian_{p.pk}"
            if kunci in data:
                n = baca_angka(data.get(kunci), boleh_kosong=True) or 0
                if n < 0:
                    raise Tolak("Ongkir tidak boleh minus.")
                manual[str(p.pk)] = n
            elif str(p.pk) in (kiriman.bagian_manual or {}):
                manual[str(p.pk)] = kiriman.bagian_manual[str(p.pk)]
            elif p.status in TERBUKA:     # baru pindah ke cara manual: mulai dari bagian sekarang
                manual[str(p.pk)] = p.ongkir_kiriman
        kiriman.bagian_manual = manual
        kiriman.ongkir = _total_manual(kiriman)
    else:
        kiriman.ongkir = angka("ongkir")
    kiriman.bongkar = angka("bongkar")


def _total_manual(kiriman):
    """Cara manual: ongkir kiriman = isian faktur yang belum di-ACC + bagian beku faktur yang sudah di-ACC."""
    if not kiriman.pk:
        return 0
    manual = kiriman.bagian_manual or {}
    total = 0
    for p in kiriman.faktur.exclude(status="batal"):
        total += p.ongkir_kiriman if p.status == "diterima" else int(manual.get(str(p.pk)) or 0)
    return total


def _samakan_nomor(kiriman):
    """Nomor surat jalan & ekspedisi di tiap faktur ikut kiriman (dipakai tampilan lama dan pencarian)."""
    kiriman.faktur.update(nomor_surat_jalan=kiriman.nomor_surat_jalan, ekspedisi=kiriman.ekspedisi, pengirim=kiriman.pengirim)
    # Satu surat jalan = satu kali datang: tanggal datang faktur yang belum di-ACC ikut surat jalan.
    if kiriman.tanggal:
        kiriman.faktur.filter(status="menunggu").exclude(tanggal_terima=kiriman.tanggal).update(tanggal_terima=kiriman.tanggal)


def gabung(pengguna, po_ids, data, *, hak):
    """Ikat beberapa faktur jadi satu surat jalan. Kalau salah satunya sudah punya surat jalan, yang lain ikut
    masuk ke situ. Faktur yang sudah di-ACC hanya boleh oleh pemilik, dan bagian ongkirnya tidak diubah."""
    if "pembelian" not in hak:
        raise Tolak("Akun ini tidak boleh mengubah pembelian.")
    ids = {int(i) for i in po_ids if str(i).isdigit()}
    with transaction.atomic():
        # PostgreSQL menolak FOR UPDATE pada sisi LEFT JOIN (kiriman boleh kosong): kunci baris pembeliannya saja.
        daftar = list(Pembelian.objects.select_for_update(of=("self",)).filter(pk__in=ids).select_related("supplier", "kiriman"))
        if len(daftar) != len(ids) or not daftar:
            raise Tolak("Centang faktur yang mau digabung.")
        if any(p.status == "batal" for p in daftar):
            raise Tolak("Faktur yang dibatalkan tidak bisa digabung.")
        if len({p.toko_id for p in daftar}) > 1:
            raise Tolak("Faktur dari toko yang berbeda tidak bisa satu surat jalan.")
        sudah = {p.kiriman_id for p in daftar if p.kiriman_id}
        if len(sudah) > 1:
            raise Tolak("Faktur yang dicentang sudah ada di surat jalan yang berbeda. Lepas dulu salah satunya.")
        baru = [p for p in daftar if not p.kiriman_id]
        if any(p.status == "diterima" for p in baru) and not boleh_sesudah_acc(pengguna, hak):
            raise Tolak("Faktur yang sudah di-ACC hanya bisa digabung oleh pemilik.")
        if sudah:
            k = Kiriman.objects.select_for_update().get(pk=sudah.pop())
            if not baru:
                raise Tolak("Semua faktur yang dicentang sudah di surat jalan itu.")
        else:
            if len(daftar) < 2:
                raise Tolak("Centang minimal dua faktur untuk digabung jadi satu surat jalan.")
            k = Kiriman(toko_id=daftar[0].toko_id, dibuat_oleh=pengguna.username)
            # 15 Des 2026: beda surat jalan tapi datang bersamaan -> semua nomornya disimpan ("SJ-1, SJ-2"),
            # dulu hanya nomor faktur pertama dan nomor lain hilang tertimpa _samakan_nomor.
            semua = []
            for p in sorted(daftar, key=lambda p: p.pk):
                for bagian in (p.nomor_surat_jalan or "").split(","):
                    bagian = bagian.strip()
                    if bagian and bagian.casefold() not in {x.casefold() for x in semua}:
                        semua.append(bagian)
            nomor = ", ".join(semua)
            if len(nomor) > 60 and not (data.get("nomor_surat_jalan") if hasattr(data, "get") else ""):
                raise Tolak("Gabungan nomor surat jalannya terlalu panjang. Isi Nomor surat jalan di panel gabung (maks. 60 huruf).")
            k.nomor_surat_jalan = nomor
            k.ekspedisi = next((p.ekspedisi for p in daftar if p.ekspedisi), "")
            k.pengirim = next((p.pengirim for p in daftar if p.pengirim), "")
            if k.pengirim == "supplier" and len({p.supplier_id for p in daftar}) > 1:
                k.pengirim = ""
            from django.utils import timezone
            k.tanggal = next((p.tanggal_terima for p in daftar if p.tanggal_terima), None) or timezone.localdate()
            # Isian kosong di panel gabung tidak menimpa yang sudah tercatat di fakturnya.
            isian = {a: b for a, b in (data.items() if hasattr(data, "items") else [])
                     if not (a in ("nomor_surat_jalan", "ekspedisi", "pengirim", "tanggal") and not b)}
            _isi_kepala(k, isian)
            k.save()
        for p in baru:
            Pembelian.objects.filter(pk=p.pk).update(kiriman=k)
        if k.pengirim == "supplier" and k.faktur.order_by().values("supplier").distinct().count() > 1:
            raise Tolak("Faktur dari beberapa supplier tidak bisa \"diantar supplier\". Pilih ekspedisi atau sopir panggilan.")
        if k.cara_bagi == "manual":
            k.ongkir = _total_manual(k)
            k.save(update_fields=["ongkir"])
        _samakan_nomor(k)
        bagi(k)
        layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="surat jalan",
                      baru=k.nomor_surat_jalan or f"kiriman #{k.pk}",
                      catatan="gabung " + ", ".join(p.nomor for p in daftar))
    return k


def ubah(pengguna, kiriman, data, *, hak):
    if "pembelian" not in hak:
        raise Tolak("Akun ini tidak boleh mengubah pembelian.")
    with transaction.atomic():
        k = Kiriman.objects.select_for_update().get(pk=kiriman.pk)
        lama = (k.ongkir, k.bongkar)
        _isi_kepala(k, data)
        if (k.ongkir, k.bongkar) != lama and not k.faktur.filter(status__in=TERBUKA).exists():
            raise Tolak("Semua faktur di surat jalan ini sudah di-ACC; ongkir dan bongkarnya tidak bisa diubah lagi.")
        k.save()
        _samakan_nomor(k)
        bagi(k)
        layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="surat jalan",
                      baru=f"{k.nomor_surat_jalan}: ongkir {k.ongkir}, bongkar {k.bongkar}, {k.get_cara_bagi_display().lower()}")
    return k


def lepas(pengguna, po, *, hak):
    """Keluarkan satu faktur dari surat jalannya (hanya sebelum ACC). Surat jalan yang tinggal kosong dihapus."""
    if "pembelian" not in hak:
        raise Tolak("Akun ini tidak boleh mengubah pembelian.")
    if po.kiriman_id is None:
        raise Tolak("Faktur ini tidak ada di surat jalan mana pun.")
    if po.status == "diterima":
        raise Tolak("Faktur yang sudah di-ACC tidak bisa dilepas; bagian ongkirnya sudah masuk modal.")
    with transaction.atomic():
        k = po.kiriman
        Pembelian.objects.filter(pk=po.pk).update(kiriman=None, ongkir_kiriman=0, bongkar_kiriman=0)
        if k.cara_bagi == "manual":
            (k.bagian_manual or {}).pop(str(po.pk), None)
            k.ongkir = _total_manual(k)
            k.save(update_fields=["bagian_manual", "ongkir"])
        if not k.faktur.exists():
            k.delete()
        else:
            bagi(k)
        layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="surat jalan",
                      lama=k.nomor_surat_jalan, baru="", catatan=f"{po.nomor} dilepas")


def ringkas(kiriman):
    """Untuk tampilan: faktur di surat jalan ini + bagiannya."""
    faktur = list(kiriman.faktur.select_related("supplier").order_by("id"))
    return {"k": kiriman, "faktur": faktur,
            "ongkir_terbagi": sum(p.ongkir_kiriman for p in faktur if p.status != "batal"),
            "bongkar_terbagi": sum(p.bongkar_kiriman for p in faktur if p.status != "batal"),
            "supplier": sorted({p.supplier.nama for p in faktur}),
            "ada_terbuka": any(p.status in TERBUKA for p in faktur)}


# ---------------------------------------------------------------------------
# Memecah satu PO jadi beberapa faktur saat barang datang / data faktur diisi
# ---------------------------------------------------------------------------

WARNA = ["", "#dceafb", "#fde6cc", "#dcefdf", "#f3def1", "#efe9c9"]   # Faktur 1 tanpa warna


def pecah_dari_form(pengguna, po, data):
    """Baris yang diberi `faktur_<id baris>` = n (n >= 1) dipindah ke faktur ke-(n+1): PO baru dengan supplier,
    tanggal datang, dan penerima yang sama, data faktur dari isian `<kolom>_<n>`. Semua faktur terikat satu
    surat jalan; ongkir yang dibayar sendiri dan bongkar dari isian dipindah ke surat jalan itu.

    Dipanggil di dalam transaksi catat_datang / lengkapi_faktur. Mengembalikan daftar PO baru."""
    from master.layanan import pembelian as svc
    from master.models import PembelianBaris
    peta = {}
    for b in po.baris.all():
        v = str(data.get(f"faktur_{b.id}") or "0").strip()
        n = int(v) if v.isdigit() else 0
        if n > 0:
            peta.setdefault(n, []).append(b)
    if not peta:
        return []
    ada = lambda daftar: any((_qty(b) or 0) > 0 for b in daftar)
    tinggal = [b for b in po.baris.all() if not any(b in d for d in peta.values())]
    if not ada(tinggal):
        raise Tolak("Tagihan 1 tidak punya barang yang datang. Pindahkan sebagian barang kembali ke Tagihan 1.")
    k = po.kiriman
    if k is None:
        k = Kiriman.objects.create(
            toko=po.toko, nomor_surat_jalan=po.nomor_surat_jalan, ekspedisi=po.ekspedisi, pengirim=po.pengirim,
            tanggal=po.tanggal_terima,
            cara_bagi="nilai" if po.cara_bagi == "manual" else po.cara_bagi, dibuat_oleh=pengguna.username)
        if po.cara_bagi != "manual" and not po.ongkir_ke_supplier:
            k.ongkir, po.ongkir = po.ongkir or 0, 0
        k.bongkar, po.bongkar = po.bongkar or 0, 0
        k.save()
        po.kiriman = k
    baru = []
    for n in sorted(peta):
        baris = peta[n]
        label = f"Tagihan {n + 1}"
        if not ada(baris):
            raise Tolak(f"{label} belum punya barang yang datang.")
        mode = data.get(f"mode_ppn_{n}") or po.mode_ppn
        if mode not in dict(Pembelian.MODE_PPN):
            raise Tolak(f"{label}: pilih cara PPN ditulis di faktur.")
        tanggal_faktur = svc.baca_tanggal(data.get(f"tanggal_faktur_{n}"), label=f"Tanggal {label.lower()}")
        if mode != "tanpa" and svc.tarif_pada(tanggal_faktur or po.tanggal_terima) is None:
            raise Tolak("Tarif PPN untuk tanggal itu belum diisi di Pengaturan.")
        p2 = Pembelian.objects.create(
            nomor=svc._nomor_baru(po.tanggal_pesan), toko=po.toko, supplier=po.supplier, status=po.status,
            tanggal_pesan=po.tanggal_pesan, dibuat_oleh=pengguna.username,
            catatan=f"Dipisah dari {po.nomor} (satu surat jalan, beda faktur).", pesanan_asal=po, nomor_so=po.nomor_so,
            tanggal_terima=po.tanggal_terima, diterima_oleh=po.diterima_oleh, catatan_terima=po.catatan_terima,
            nomor_faktur=rapikan_teks(data.get(f"nomor_faktur_{n}"))[:60], tanggal_faktur=tanggal_faktur,
            jenis_tagihan=svc.baca_jenis_tagihan(data.get(f"jenis_tagihan_{n}"), rapikan_teks(data.get(f"nomor_faktur_{n}"))[:60]),
            jatuh_tempo=svc.baca_tanggal(data.get(f"jatuh_tempo_{n}"), label=f"Jatuh tempo {label.lower()}"),
            mode_ppn=mode, nomor_faktur_pajak=rapikan_teks(data.get(f"nomor_faktur_pajak_{n}"))[:60],
            cara_bagi=po.cara_bagi, ongkir_ke_supplier=po.ongkir_ke_supplier, nomor_surat_jalan=k.nomor_surat_jalan,
            ekspedisi=k.ekspedisi, pengirim=k.pengirim,
            lokasi=po.lokasi, penerima=po.penerima, penerima_manual=po.penerima_manual, kiriman=k,
            ongkir=sum(b.ongkir_isi or 0 for b in baris) if po.cara_bagi == "manual" else 0)
        PembelianBaris.objects.filter(pk__in=[b.pk for b in baris]).update(pembelian=p2)
        baru.append(p2)
    if po.cara_bagi == "manual":
        po.ongkir = sum(b.ongkir_isi or 0 for b in tinggal)
    po.save()
    bagi(k)
    layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="surat jalan",
                  baru=k.nomor_surat_jalan or f"kiriman #{k.pk}",
                  catatan=f"{po.nomor} dipecah: " + ", ".join(p.nomor for p in baru))
    return baru
