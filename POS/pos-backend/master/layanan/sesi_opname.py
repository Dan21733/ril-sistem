"""Sesi opname: opname besar dengan banyak tablet sekaligus (keputusan pemilik 9 Nov 2026).

Alur (target Opname Desember 2026, toko tutup):
1. Pemilik membuka satu sesi, lalu tugas hitung per orang (lokasi + kategori/rak, boleh semua barang).
2. Di tablet, karyawan memilih rak tempat ia berdiri lalu mengetik jumlah. Tiap hitungan dicatat per
   TEMPAT (lokasi + rak). Daftar barang dimuat ke tablet sekali, jadi cari/isi tetap jalan tanpa sinyal.
   Stok sistem tidak pernah terlihat (hitungan buta).
3. Semua hitungan DIJUMLAH per barang per lokasi (palu: rak 3 = 4, rak 7 = 6 -> 10). Selisih dihitung
   sekali saat ACC, tidak per tugas, supaya hitungan di tempat berbeda tidak saling menimpa.
4. Sebelum ACC, pemilik membereskan:
   - tempat sama dihitung dua tugas (konflik): pilih salah satu;
   - barang yang stok sistemnya ada di satu lokasi tetapi tidak dihitung di sana: hitung ulang (tugas
     baru otomatis) atau dianggap 0;
   - barang yang tidak ditemukan sama sekali dan stoknya 0: boleh ditandai nonaktif.
5. ACC: stok per lokasi disesuaikan, rak barang diisi dari tempat hitungan (rak utama + rak tambahan),
   barang yang ditandai dinonaktifkan, hasil disimpan untuk nilai stok.
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from pos.models import Item

from master.layanan import inti as layanan
from master.layanan.inti import Tolak, rapikan_teks
from master.models import (AlasanSelisih, HitungTempat, Lokasi, PeriksaUlang, Rak, RakSelesai, SesiCek, SesiHarga,
                           SesiHasil, SesiOpname, Tiket, VarianInfo, VarianRak)

BATAS_KIRIM = 500
KUNCI_RAWAN = "opname_kategori_rawan"


def sesi_buka():
    return SesiOpname.objects.filter(status="buka").first()


def buka(pengguna, nama, *, hak, alasan_wajib=False, dihitung_sejak=None):
    if "opname" not in hak:
        raise Tolak("Akun ini tidak boleh membuka opname.")
    nama = rapikan_teks(nama)[:100]
    if not nama:
        raise Tolak("Isi nama sesi, mis. 'Opname Desember 2026'.")
    if sesi_buka() is not None:
        raise Tolak("Masih ada sesi opname yang berjalan. Selesaikan atau batalkan dulu.")
    s = SesiOpname.objects.create(nama=nama, dibuka_oleh=pengguna.username, alasan_wajib=bool(alasan_wajib),
                                  dihitung_sejak=_tanggal(dihitung_sejak))
    layanan.catat(pengguna, aksi="tambah", objek="opname", kolom="sesi", baru=f"Sesi opname #{s.id} dibuka: {nama}")
    return s


# ---------------------------------------------------------------------------
# Lanjutan dan "terakhir diperbarui" (23 Des 2026)
# ---------------------------------------------------------------------------


def _tanggal(teks):
    if teks in (None, ""):
        return None
    if hasattr(teks, "year"):
        return teks
    try:
        return datetime.strptime(str(teks).strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        raise Tolak("Tanggal tidak terbaca.")


def saran_dihitung_sejak():
    """Isian awal "lanjutan" saat membuka sesi: tanggal sesi terakhir dibuka, kalau sesi itu di-ACC dalam 7 hari
    terakhir (biasanya opname yang dilanjutkan). Selain itu kosong = semua dihitung dari awal."""
    akhir = SesiOpname.objects.filter(status="disetujui").order_by("-diputus_waktu").first()
    if akhir is None or not akhir.diputus_waktu or akhir.diputus_waktu < timezone.now() - timedelta(days=7):
        return None
    return timezone.localtime(akhir.dibuka_waktu).date()


def atur_dihitung_sejak(pengguna, sesi, teks, *, hak):
    if "opname" not in hak:
        raise Tolak("Akun ini tidak boleh memutuskan opname.")
    if sesi.status != "buka":
        raise Tolak("Sesi ini sudah ditutup.")
    sesi.dihitung_sejak = _tanggal(teks)
    sesi.save(update_fields=["dihitung_sejak"])
    layanan.catat(pengguna, objek="opname", kolom="sesi", baru=str(sesi.dihitung_sejak or "-"),
                  catatan=f"Sesi #{sesi.id} {sesi.nama}: dianggap sudah dihitung kalau diperbarui sejak "
                          f"{sesi.dihitung_sejak or '(kosong)'}")
    return sesi.dihitung_sejak


def riwayat_hitung(varian_ids, kecuali_sesi=None):
    """Stok terakhir diperbarui lewat hitungan, per barang per lokasi: {(varian, lokasi): {"waktu", "sumber",
    "jumlah"}}. Dari sesi opname yang sudah di-ACC (waktu ACC) dan baris tugas hitung biasa yang diterapkan."""
    from master.layanan.lokasi import lokasi_toko
    from master.models import OpnameBaris
    ids = list(varian_ids)
    hasil = {}
    if not ids:
        return hasil

    def catat(k, waktu, sumber, jumlah):
        if waktu and (k not in hasil or waktu > hasil[k]["waktu"]):
            hasil[k] = {"waktu": waktu, "sumber": sumber, "jumlah": jumlah}

    qs = SesiHasil.objects.filter(varian_id__in=ids, sesi__status="disetujui")
    if kecuali_sesi:
        qs = qs.exclude(sesi_id=kecuali_sesi)
    for vid, lid, waktu, nama, n in qs.values_list("varian_id", "lokasi_id", "sesi__diputus_waktu", "sesi__nama", "hitung"):
        catat((vid, lid), waktu, nama, n)
    toko = lokasi_toko().id
    for vid, lid, waktu, oid, n in OpnameBaris.objects.filter(
            varian_id__in=ids, diterapkan=True, opname__status="disetujui").values_list(
            "varian_id", "opname__lokasi_id", "opname__diputus_waktu", "opname_id", "hitung"):
        catat((vid, lid or toko), waktu, f"Stok opname #{oid}", n)
    return hasil


def batal(pengguna, sesi, *, hak):
    if "opname" not in hak:
        raise Tolak("Akun ini tidak boleh memutuskan opname.")
    if sesi.status != "buka":
        raise Tolak("Sesi ini sudah ditutup.")
    with transaction.atomic():
        Tiket.objects.filter(sesi=sesi, status__in=["terbuka", "dikirim"]).update(
            status="batal", diputus_oleh=pengguna.username, diputus_waktu=timezone.now())
        sesi.status, sesi.diputus_oleh, sesi.diputus_waktu = "batal", pengguna.username, timezone.now()
        sesi.save()
        from master.layanan.rak import lepas_cadangan
        lepas_cadangan(sesi=sesi)          # kode rak cadangan tablet dilepas (22 Des 2026)
    layanan.catat(pengguna, objek="opname", kolom="sesi", baru=f"Sesi opname #{sesi.id} dibatalkan; stok tidak berubah")


# ---------------------------------------------------------------------------
# Tablet gudang
# ---------------------------------------------------------------------------


def rak_lokasi(lokasi):
    """Rak yang bisa dipilih di satu lokasi: rak lokasi itu + rak lama yang belum diberi lokasi."""
    return list(Rak.objects.filter(Q(tempat=lokasi) | Q(tempat__isnull=True)).select_related("ruang").order_by("kode"))


def barang_umum():
    """Semua barang aktif untuk tablet (tanpa stok, harga, modal): satu daftar untuk semua gudang dan tugas.
    Urut id supaya versinya (hash) stabil selama barang tidak berubah."""
    info = {(i["item_name"], i["variant"]): i for i in Item.objects.values("item_name", "variant", "brand", "category")}
    hasil = []
    for v in VarianInfo.objects.filter(aktif=True, sampah__isnull=True).only(
            "id", "item_name", "variant", "rak_id", "satuan", "kelipatan", "alias_tambahan").order_by("id"):
        i = info.get((v.item_name, v.variant), {})
        k = int(v.kelipatan or 1) if v.satuan else 1
        hasil.append({"i": v.id, "n": v.item_name, "v": "" if v.variant == "N/A" else v.variant,
                      "b": i.get("brand") or "", "c": i.get("category") or "", "a": v.alias_tambahan or "",
                      "r": v.rak_id or "", "s": v.satuan or "", "k": k})
    return hasil


def barang_tablet(t):
    """Seperti barang_umum, ditambah `l` = masuk lingkup tugas."""
    from master.layanan.opname import lingkup_tugas
    lingkup = set(lingkup_tugas(t).values_list("pk", flat=True))
    return [dict(b, l=b["i"] in lingkup) for b in barang_umum()]


def hitungan_tugas(t):
    """Hitungan tugas ini untuk tablet: [{varian, rak, jumlah (tersimpan)}]."""
    return [{"varian": h.varian_id, "rak": h.rak_id or "", "jumlah": h.jumlah}
            for h in HitungTempat.objects.filter(tiket=t)]


def simpan(pengguna, t, entri):
    """Simpan antrian dari tablet. Tiap entri {kunci, varian, rak, jumlah | hapus}.

    Hitungan per (tugas, barang, rak) ditimpa kalau diketik ulang (koreksi), bukan dijumlah.
    Mengembalikan {"ok": [kunci...], "gagal": [{"kunci", "pesan"}]}. Entri yang gagal tidak
    menggagalkan yang lain, supaya antrian di tablet bisa terus berkurang.
    """
    from master.layanan.opname import lokasi_tugas
    from master.layanan.satuan import baca_qty
    from master.layanan.tiket import _harus_bisa_diisi
    _harus_bisa_diisi(pengguna, t)
    if t.sesi is None or t.sesi.status != "buka":
        raise Tolak("Sesi opname tugas ini sudah ditutup.")
    if not isinstance(entri, list) or len(entri) > BATAS_KIRIM:
        raise Tolak("Isi kiriman tidak terbaca.")
    lokasi = lokasi_tugas(t)
    rak_boleh = {r.kode: r for r in rak_lokasi(lokasi)}
    ids = {int(e.get("varian")) for e in entri if isinstance(e, dict) and str(e.get("varian", "")).isdigit()}
    varian = VarianInfo.objects.in_bulk(ids)
    ok, gagal = [], []
    sekarang = timezone.now()
    oleh = pengguna.first_name or pengguna.username
    beku = {x.rak_id: x for x in RakSelesai.objects.filter(sesi=t.sesi).exclude(tiket=t)}
    for e in entri:
        kunci = str((e or {}).get("kunci", ""))[:80] if isinstance(e, dict) else ""
        try:
            if not isinstance(e, dict) or not str(e.get("varian", "")).isdigit():
                raise Tolak("Barang tidak dikenal.")
            v = varian.get(int(e["varian"]))
            if v is None or not v.aktif:
                raise Tolak("Barang tidak ditemukan atau sudah nonaktif.")
            kode = str(e.get("rak") or "")
            if kode and kode not in rak_boleh:
                from master.layanan.rak import kode_terkini
                kode = kode_terkini(kode)              # kode lama dari tablet (rak diganti kodenya)
            rak = rak_boleh.get(kode) if kode else None
            if kode and rak is None:
                raise Tolak(f"Rak {kode} bukan rak di {lokasi.nama}.")
            if rak is not None and rak.kode in beku:
                from master.layanan.rak import kode_pendek
                raise Tolak(f"Rak {kode_pendek(rak)} sudah selesai dihitung oleh {beku[rak.kode].oleh}. "
                            "Minta pemilik membuka lagi kalau memang perlu dihitung.")
            kunci_baris = {"sesi": t.sesi, "tiket": t, "varian": v, "lokasi": lokasi, "rak": rak}
            if e.get("hapus"):
                HitungTempat.objects.filter(**kunci_baris).delete()
            else:
                jumlah = baca_qty(e.get("jumlah"), v, nama=v.item_name)
                if jumlah < 0:
                    raise Tolak("Jumlah tidak boleh minus.")
                HitungTempat.objects.update_or_create(**kunci_baris, defaults={
                    "jumlah": jumlah, "oleh": oleh, "waktu": sekarang,
                    "catatan": rapikan_teks(e.get("catatan"))[:200]})
            ok.append(kunci)
        except Tolak as tolak:
            gagal.append({"kunci": kunci, "pesan": str(tolak)})
    return {"ok": ok, "gagal": gagal}


def kirim(pengguna, t, dihitung_oleh=""):
    from master.layanan.tiket import _harus_bisa_diisi
    _harus_bisa_diisi(pengguna, t)
    n = HitungTempat.objects.filter(tiket=t).count()
    if not n:
        raise Tolak("Belum ada barang yang dihitung.")
    t.status, t.dikirim_waktu = "dikirim", timezone.now()
    t.catatan_admin = rapikan_teks(dihitung_oleh)[:500]
    t.save()
    layanan.catat(pengguna, objek="tiket", kolom="status", baru=f"Tugas hitung #{t.id} dikirim: {n} hitungan")
    return n


# ---------------------------------------------------------------------------
# Rak selesai dihitung (23 Nov 2026): rak dibekukan sampai sesi di-ACC
# ---------------------------------------------------------------------------


def peta_selesai(t):
    """Untuk tablet: {kode rak: {"oleh", "milik"}} rak yang sudah selesai di sesi tugas ini."""
    if not t.sesi_id:
        return {}
    return {x.rak_id: {"oleh": x.oleh, "milik": x.tiket_id == t.id}
            for x in RakSelesai.objects.filter(sesi_id=t.sesi_id)}


def tandai_rak(pengguna, t, kode, ya=True):
    """Karyawan menandai / membuka lagi rak tempat ia menghitung. Membuka lagi hanya rak tandaan tugas sendiri."""
    from master.layanan.opname import lokasi_tugas
    from master.layanan.rak import kode_pendek, kode_terkini
    from master.layanan.tiket import _harus_bisa_diisi
    _harus_bisa_diisi(pengguna, t)
    if t.sesi is None or t.sesi.status != "buka":
        raise Tolak("Rak selesai hanya untuk tugas sesi opname yang masih berjalan.")
    lokasi = lokasi_tugas(t)
    rak_boleh = {r.kode: r for r in rak_lokasi(lokasi)}
    kode = str(kode or "")
    rak = rak_boleh.get(kode) or rak_boleh.get(kode_terkini(kode))
    if rak is None:
        raise Tolak("Pilih rak yang terdaftar di lokasi tugas ini.")
    ada = RakSelesai.objects.filter(sesi=t.sesi, rak=rak).first()
    if ya:
        if ada and ada.tiket_id != t.id:
            raise Tolak(f"Rak {kode_pendek(rak)} sudah ditandai selesai oleh {ada.oleh}.")
        if not ada:
            RakSelesai.objects.create(sesi=t.sesi, rak=rak, lokasi=lokasi, tiket=t,
                                      oleh=pengguna.first_name or pengguna.username)
    elif ada:
        if ada.tiket_id != t.id:
            raise Tolak(f"Rak {kode_pendek(rak)} ditandai {ada.oleh}; hanya pemilik yang bisa membuka lagi.")
        ada.delete()
    return rak


def buka_rak(pengguna, sesi, kode, *, hak):
    """Pemilik membuka lagi rak yang sudah ditandai selesai (mis. perlu dihitung ulang orang lain)."""
    _harus_buka(sesi, hak)
    n, _ = RakSelesai.objects.filter(sesi=sesi, rak_id=kode).delete()
    if not n:
        raise Tolak("Rak itu belum ditandai selesai.")
    layanan.catat(pengguna, objek="opname", kolom="rak selesai", lama=kode, baru="dibuka lagi",
                  catatan=f"Sesi opname #{sesi.id}")


def kemajuan_rak(sesi):
    """Per lokasi tugas sesi: rak selesai vs belum, untuk memantau 3-5 hari opname."""
    from master.layanan.opname import lokasi_tugas
    from master.layanan.rak import kode_pendek, urut
    selesai = {x.rak_id: x for x in RakSelesai.objects.filter(sesi=sesi)}
    lokasi = {}
    for t in Tiket.objects.filter(sesi=sesi).exclude(status__in=["batal", "ditolak", "dilewati"]):
        lok = lokasi_tugas(t)
        if lok is not None:
            lokasi[lok.pk] = lok
    hasil = []
    for lok in sorted(lokasi.values(), key=lambda x: x.nama):
        rak = sorted(Rak.objects.filter(tempat=lok).select_related("ruang"), key=urut)
        for r in rak:
            r.pendek, r.selesai = kode_pendek(r), selesai.get(r.kode)
        sudah = [r for r in rak if r.selesai]
        hasil.append({"lokasi": lok, "total": len(rak), "selesai": sudah, "belum": [r for r in rak if not r.selesai],
                      "persen": round(100 * len(sudah) / len(rak)) if rak else 0})
    return hasil


def kembalikan(pengguna, t, *, hak, jam=4):
    """Pemilik membuka lagi tugas yang sudah dikirim / lewat batas supaya bisa dilanjutkan."""
    if "opname" not in hak:
        raise Tolak("Akun ini tidak boleh memutuskan opname.")
    if t.sesi is None or t.sesi.status != "buka":
        raise Tolak("Sesi opname tugas ini sudah ditutup.")
    if t.status not in ("terbuka", "dikirim", "dilewati"):
        raise Tolak("Tugas ini sudah dibatalkan atau ditolak.")
    if t.status == "dilewati":       # tempat yang tadinya tidak dihitung dibuka lagi (23 Des 2026)
        from master.layanan.tiket import nama_tempat
        layanan.catat(pengguna, objek="tiket", kolom="status", lama="Tidak dihitung", baru="Terbuka",
                      catatan=f"Tugas hitung #{t.grup or t.id}: {nama_tempat(t)} dibuka lagi")
    t.status, t.batas = "terbuka", timezone.now() + timedelta(hours=jam)
    t.save()


# ---------------------------------------------------------------------------
# Rekap untuk pemilik
# ---------------------------------------------------------------------------


def _hitungan_sah(sesi):
    return HitungTempat.objects.filter(sesi=sesi).filter(
        Q(tiket__isnull=True) | Q(tiket__status__in=["terbuka", "dikirim", "selesai"]))


def rekap(sesi):
    """Bandingkan jumlah hitungan per barang per lokasi dengan stok sistem sekarang.

    Mengembalikan dict: baris (barang yang dihitung), konflik, belum (stok ada tapi tidak dihitung di
    lokasi itu), tak_ditemukan (tidak dihitung di mana pun dan stoknya 0), dan angka ringkasan.
    """
    from master.layanan.ambil import dipesan
    from master.layanan.lokasi import gudang_aktif, jumlah_gudang, lokasi_toko
    toko = lokasi_toko()
    gudang = gudang_aktif()
    semua_lokasi = [toko] + gudang
    nama_lokasi = {l.id: l for l in semua_lokasi}
    hit = list(_hitungan_sah(sesi).select_related("rak", "tiket__untuk"))
    jumlah = defaultdict(int)
    tempat = defaultdict(list)
    for h in hit:
        jumlah[(h.varian_id, h.lokasi_id)] += h.jumlah
        tempat[(h.varian_id, h.lokasi_id)].append(h)
    # Tempat yang sama (barang + lokasi + rak) dihitung lebih dari satu tugas: tidak boleh dijumlah diam-diam.
    per_tempat = defaultdict(list)
    for h in hit:
        per_tempat[(h.varian_id, h.lokasi_id, h.rak_id)].append(h)
    konflik_kunci = {k for k, d in per_tempat.items() if len({x.tiket_id for x in d}) > 1}

    periksa = {(p.varian_id, p.lokasi_id): p for p in PeriksaUlang.objects.filter(sesi=sesi)}
    alasan = {(a.varian_id, a.lokasi_id): a for a in AlasanSelisih.objects.filter(sesi=sesi)}
    rawan = set(kategori_rawan())
    varian = {v.id: v for v in VarianInfo.objects.filter(
        Q(aktif=True, sampah__isnull=True) | Q(pk__in={k[0] for k in jumlah} | {k[0] for k in periksa})).select_related("rak")}
    total = {(n, v): s or 0 for n, v, s in Item.objects.values_list("item_name", "variant", "in_stock")}
    kategori = {(n, v): c for n, v, c in Item.objects.values_list("item_name", "variant", "category")} if rawan else {}
    modal_akhir = {(n, v): m for n, v, m in Item.objects.values_list("item_name", "variant", "cost_amount")}
    gdg = jumlah_gudang(varian)
    pesan = dipesan(varian)

    baris, belum, tak_ditemukan = [], [], []
    for vid, v in varian.items():
        kunci = (v.item_name, v.variant)
        per = gdg.get(vid, {})
        sistem = {l.id: per.get(l.id, 0) for l in gudang}
        sistem[toko.id] = total.get(kunci, 0) - sum(per.values()) + pesan.get(vid, 0)
        modal = v.modal_rata if v.modal_rata is not None else modal_akhir.get(kunci)
        dihitung_di = [l for l in semua_lokasi if (vid, l.id) in jumlah or (vid, l.id) in periksa]
        barang_rawan = bool(rawan) and kategori.get(kunci) in rawan
        for l in semua_lokasi:
            k = (vid, l.id)
            if k in jumlah or k in periksa:
                p = periksa.get(k)
                awal = jumlah.get(k, 0)
                # Hasil hitung ulang pemeriksa = angka final.
                n = p.ulang if p is not None and p.ulang is not None else awal
                baris.append({"v": v, "lokasi": l, "sistem": sistem[l.id], "hitung": n, "selisih": n - sistem[l.id],
                              "modal": modal, "nilai": None if modal is None else n * modal,
                              "nilai_selisih": None if modal is None else (n - sistem[l.id]) * modal,
                              "tempat": tempat.get(k, []), "awal": awal,
                              "nilai_awal": None if modal is None else awal * modal,
                              "periksa": p, "rawan": barang_rawan,
                              "perlu_ulang": (p is not None or barang_rawan) and (p is None or p.ulang is None),
                              "alasan": alasan.get(k)})
            elif sistem[l.id] and v.aktif:
                belum.append({"v": v, "lokasi": l, "sistem": sistem[l.id], "dihitung_lain": bool(dihitung_di)})
        if not dihitung_di and v.aktif and not any(sistem.values()):
            tak_ditemukan.append(v)
    urut = lambda r: (layanan.kunci_alami(r["v"].item_name), layanan.kunci_alami(r["v"].variant), r["lokasi"].urutan)
    baris.sort(key=urut)
    belum.sort(key=urut)
    tak_ditemukan.sort(key=lambda v: (layanan.kunci_alami(v.item_name), layanan.kunci_alami(v.variant)))
    konflik = [{"v": varian.get(k[0]), "lokasi": nama_lokasi.get(k[1]), "rak": k[2], "hitungan": per_tempat[k]}
               for k in sorted(konflik_kunci, key=lambda k: (k[0], k[1], k[2] or ""))]
    from pos.models import Transactions
    beda = [b for b in baris if b["selisih"]]
    # Terakhir diperbarui (23 Des 2026). Lanjutan: yang diperbarui sejak tanggal sesi dianggap sudah dihitung, dan
    # yang dihitung lagi di sesi ini ditandai (hitungan sesi ini menggantikan, bukan menambah).
    riwayat = riwayat_hitung({b["v"].id for b in baris} | {b["v"].id for b in belum}, kecuali_sesi=sesi.id)
    batas = (timezone.make_aware(datetime.combine(sesi.dihitung_sejak, datetime.min.time()))
             if sesi.dihitung_sejak else None)
    for b in baris + belum:
        b["terakhir"] = riwayat.get((b["v"].id, b["lokasi"].id))
        b["lanjutan"] = bool(batas and b["terakhir"] and b["terakhir"]["waktu"] >= batas)
    sudah = [b for b in belum if b["lanjutan"]]
    belum = [b for b in belum if not b["lanjutan"]]
    # Ringkasan per lokasi di bagian Selesaikan (23 Des 2026): yang belum dihitung tidak diubah saat ACC.
    n_dihitung, n_belum = Counter(b["lokasi"].id for b in baris), Counter(b["lokasi"].id for b in belum)
    n_sudah, n_lagi = Counter(b["lokasi"].id for b in sudah), Counter(b["lokasi"].id for b in baris if b["lanjutan"])
    per_lokasi = [{"lokasi": l, "dihitung": n_dihitung[l.id], "belum": n_belum[l.id], "sudah": n_sudah[l.id],
                   "lagi": n_lagi[l.id]} for l in semua_lokasi]
    return {
        "per_lokasi": per_lokasi, "sudah": sudah, "lagi": [b for b in baris if b["lanjutan"]],
        "baris": baris, "beda": beda, "konflik": konflik, "belum": belum,
        "tak_ditemukan": tak_ditemukan,
        "nilai": sum(b["nilai"] or 0 for b in baris),
        "nilai_selisih": sum(b["nilai_selisih"] or 0 for b in baris),
        "tanpa_modal": [b for b in baris if b["modal"] is None and b["hitung"]],
        "jumlah_barang": len({b["v"].id for b in baris}),
        "transaksi_kasir": Transactions.objects.filter(transaction_time__gte=sesi.dibuka_waktu).count(),
        "transfer": transfer_selama(sesi),
        "nonaktifkan": set(sesi.nonaktifkan or []),
        "menunggu_ulang": [b for b in baris if b["perlu_ulang"]],
        "diperiksa": [b for b in baris if b["periksa"] is not None and b["periksa"].ulang is not None],
        "alasan_kurang": [b for b in beda if not b["alasan"]] if sesi.alasan_wajib else [],
        "rawan": rawan,
    }


def hapus_hitungan(pengguna, sesi, hitungan_id, *, hak):
    """Pemilik membuang satu hitungan (mis. tempat yang dihitung dua orang)."""
    if "opname" not in hak:
        raise Tolak("Akun ini tidak boleh memutuskan opname.")
    if sesi.status != "buka":
        raise Tolak("Sesi ini sudah ditutup.")
    h = HitungTempat.objects.filter(sesi=sesi, pk=hitungan_id).select_related("varian").first()
    if h is None:
        raise Tolak("Hitungan tidak ditemukan.")
    h.delete()
    layanan.catat(pengguna, objek="opname", kolom="sesi", item_name=h.varian.item_name, variant=h.varian.variant,
                  lama=h.jumlah, baru="", catatan=f"Sesi #{sesi.id}: hitungan dibuang")


def _pasangan(sesi, isian):
    """'varianId-lokasiId' dari formulir -> [(VarianInfo, Lokasi)]."""
    pasang = []
    for x in isian:
        a, _, b = str(x).partition("-")
        if a.isdigit() and b.isdigit():
            pasang.append((int(a), int(b)))
    varian = VarianInfo.objects.in_bulk({a for a, _ in pasang})
    lokasi = Lokasi.objects.in_bulk({b for _, b in pasang})
    return [(varian[a], lokasi[b]) for a, b in pasang if a in varian and b in lokasi]


def anggap_nol(pengguna, sesi, isian, *, hak, catatan=""):
    """Barang yang sudah dicek ulang dan memang tidak ada di lokasi itu: dicatat hitung 0."""
    if "opname" not in hak:
        raise Tolak("Akun ini tidak boleh memutuskan opname.")
    if sesi.status != "buka":
        raise Tolak("Sesi ini sudah ditutup.")
    pasang = _pasangan(sesi, isian)
    if not pasang:
        raise Tolak("Pilih barang yang dianggap 0.")
    catatan = rapikan_teks(catatan)[:200] or "dicek pemilik: tidak ada"
    sekarang = timezone.now()
    with transaction.atomic():
        for v, l in pasang:
            HitungTempat.objects.update_or_create(sesi=sesi, tiket=None, varian=v, lokasi=l, rak=None, defaults={
                "jumlah": 0, "oleh": pengguna.username, "waktu": sekarang, "catatan": catatan})
    return len(pasang)


def tugas_ulang(pengguna, sesi, isian, *, untuk, hak, jam=4):
    """Satu tugas hitung ulang per lokasi untuk barang yang dipilih dari daftar belum dihitung."""
    from master.layanan import tiket as svc_tiket
    if sesi.status != "buka":
        raise Tolak("Sesi ini sudah ditutup.")
    pasang = _pasangan(sesi, isian)
    if not pasang:
        raise Tolak("Pilih barang yang dihitung ulang.")
    per_lokasi = defaultdict(list)
    for v, l in pasang:
        per_lokasi[l].append(v.id)
    hasil = []
    with transaction.atomic():
        for l, ids in per_lokasi.items():
            hasil.append(svc_tiket.buka(
                pengguna, untuk=untuk, tujuan=f"Hitung ulang {sesi.nama}", batas=timezone.now() + timedelta(hours=jam),
                hak=hak, jenis="hitung", lokasi=l.id, sesi=sesi, varian=ids))
        svc_tiket.jadikan_grup(hasil)   # banyak lokasi = satu tugas untuk karyawan (22 Des 2026)
    return hasil


def tugas_cek(pengguna, sesi, pilih, *, untuk, hak, jam=4):
    """Daftar perlu dicek sesi yang sudah di-ACC (23 Des 2026): satu tugas hitung biasa per lokasi untuk barang yang
    dipilih, dijadikan satu tugas. Hasilnya masuk Stok opname per lokasi seperti tugas hitung biasa."""
    from master.layanan import tiket as svc_tiket
    if sesi.status != "disetujui":
        raise Tolak("Daftar perlu dicek ada setelah sesi di-ACC.")
    ids = {int(x) for x in pilih if str(x).isdigit()}
    baris = list(SesiCek.objects.filter(sesi=sesi, pk__in=ids).select_related("lokasi"))
    if not baris:
        raise Tolak("Pilih barang yang dicek.")
    per_lokasi = defaultdict(list)
    for b in baris:
        per_lokasi[b.lokasi].append(b)
    hasil = []
    with transaction.atomic():
        for l, isi in sorted(per_lokasi.items(), key=lambda x: (x[0].urutan, x[0].nama)):
            t = svc_tiket.buka(pengguna, untuk=untuk, tujuan=f"Cek barang di {l.nama}", jenis="hitung", hak=hak,
                               batas=timezone.now() + timedelta(hours=jam), lokasi=l.id,
                               varian=[b.varian_id for b in isi])
            SesiCek.objects.filter(pk__in=[b.pk for b in isi]).update(tiket=t)
            hasil.append(t)
        svc_tiket.jadikan_grup(hasil)
    layanan.catat(pengguna, aksi="tambah", objek="opname", kolom="sesi",
                  catatan=f"Sesi #{sesi.id} {sesi.nama}: {len(baris)} barang perlu dicek jadi tugas #{hasil[0].id}")
    return hasil


def tandai_nonaktif(pengguna, sesi, varian_ids, ya, *, hak):
    if "opname" not in hak:
        raise Tolak("Akun ini tidak boleh memutuskan opname.")
    if sesi.status != "buka":
        raise Tolak("Sesi ini sudah ditutup.")
    ids = {int(x) for x in varian_ids if str(x).isdigit()}
    sekarang = set(sesi.nonaktifkan or [])
    sesi.nonaktifkan = sorted(sekarang | ids if ya else sekarang - ids)
    sesi.save(update_fields=["nonaktifkan"])
    return len(ids)


# ---------------------------------------------------------------------------
# ACC
# ---------------------------------------------------------------------------


def acc(pengguna, sesi, *, hak):
    from master.layanan import atur_barang
    from master.layanan.lokasi import stok_di
    if "opname" not in hak:
        raise Tolak("Akun ini tidak boleh menyetujui opname.")
    with transaction.atomic():
        sesi = SesiOpname.objects.select_for_update().get(pk=sesi.pk)
        if sesi.status != "buka":
            raise Tolak("Sesi ini sudah ditutup.")
        jalan = Tiket.objects.filter(sesi=sesi, status="terbuka", batas__gt=timezone.now())
        if jalan.exists():
            from master.layanan.tiket import jumlah_tugas
            raise Tolak(f"Masih ada {jumlah_tugas(jalan)} tugas yang sedang dihitung. Tunggu dikirim, atau batalkan.")
        r = rekap(sesi)
        if r["konflik"]:
            raise Tolak(f"Ada {len(r['konflik'])} tempat yang dihitung dua tugas. Pilih salah satu dulu.")
        # Yang belum dihitung tidak menahan ACC (Daniel 23 Des 2026): stoknya tidak diubah, masuk daftar perlu dicek.
        if not r["baris"]:
            raise Tolak("Belum ada hitungan di sesi ini.")
        if r["menunggu_ulang"]:
            raise Tolak(f"Ada {len(r['menunggu_ulang'])} baris menunggu hitung ulang. Isi hitungan ulangnya dulu.")
        if r["alasan_kurang"]:
            raise Tolak(f"Ada {len(r['alasan_kurang'])} baris selisih tanpa alasan. Isi alasannya, "
                        "atau matikan 'alasan wajib' untuk sesi ini.")
        harga = {h.varian_id: h for h in SesiHarga.objects.filter(sesi=sesi).select_related("varian")}
        _cek_harga(harga.values())
        hak_stok = hak | {"ubah_stok"}
        # Gudang dulu, lalu toko: stok toko = total - gudang, jadi dihitung ulang setelah gudang disesuaikan.
        for b in sorted(r["baris"], key=lambda b: b["lokasi"].jenis == "toko"):
            v, l = b["v"], b["lokasi"]
            sistem = stok_di(v, l)
            selisih = b["hitung"] - sistem
            if selisih:
                layanan.sesuaikan_stok(pengguna, v, cara="tambah" if selisih > 0 else "kurang", angka=abs(selisih),
                                       jenis="hitung", hak=hak_stok, lokasi=None if l.jenis == "toko" else l,
                                       catatan=f"{sesi.nama} (sesi opname #{sesi.id}): dihitung {b['hitung']} di {l.nama}")
            draf = harga.get(v.id)
            modal = draf.modal if draf is not None and draf.modal is not None else b["modal"]
            SesiHasil.objects.create(sesi=sesi, varian=v, lokasi=l, sistem=sistem, hitung=b["hitung"], modal=modal)
        SesiCek.objects.bulk_create([SesiCek(sesi=sesi, varian=b["v"], lokasi=b["lokasi"], sistem=b["sistem"])
                                     for b in r["belum"]])
        r["peringatan_harga"] = _terapkan_harga(pengguna, sesi, harga.values(), hak=hak)
        _isi_rak(sesi)
        nonaktif = [x for x in (sesi.nonaktifkan or []) if not any(
            b["hitung"] for b in r["baris"] if b["v"].id == x)]
        if nonaktif:
            atur_barang.ubah_aktif(pengguna, nonaktif, False, hak=hak | {"ubah_info"})
        # Tugas yang lewat batas tanpa satu hitungan pun: "Tidak dihitung", bukan "Selesai".
        Tiket.objects.filter(sesi=sesi, status="terbuka").exclude(
            pk__in=HitungTempat.objects.filter(sesi=sesi).exclude(tiket=None).values("tiket_id")).update(
            status="dilewati", diputus_oleh=pengguna.username, diputus_waktu=timezone.now())
        Tiket.objects.filter(sesi=sesi, status__in=["terbuka", "dikirim"]).update(
            status="selesai", diputus_oleh=pengguna.username, diputus_waktu=timezone.now())
        sesi.status, sesi.diputus_oleh, sesi.diputus_waktu = "disetujui", pengguna.username, timezone.now()
        sesi.save()
        from master.layanan.rak import lepas_cadangan
        lepas_cadangan(sesi=sesi)          # kode rak cadangan tablet dilepas (22 Des 2026)
        layanan.catat(pengguna, objek="opname", kolom="sesi", lama="Sedang dihitung", baru="Disetujui",
                      catatan=f"Sesi #{sesi.id} {sesi.nama}: {r['jumlah_barang']} barang, {len(r['beda'])} selisih, "
                              f"{len(nonaktif)} dinonaktifkan, {len(r['diperiksa'])} dihitung ulang, "
                              f"{len(harga)} harga/modal baru, {len(r['belum'])} belum dihitung masuk daftar perlu dicek")
    return r


def _isi_rak(sesi):
    """Rak barang dari tempat hitungan: rak utama tetap kalau masih terpakai, sisanya jadi rak tambahan. Rak barang di
    lokasi tempat barang itu tidak dihitung (mis. rak display toko saat hanya gudang yang dihitung) tetap ada,
    karena yang tidak dihitung tidak diubah (23 Des 2026)."""
    per = defaultdict(lambda: defaultdict(int))
    dihitung_di = defaultdict(set)
    for vid, rak, lid, n in _hitungan_sah(sesi).filter(jumlah__gt=0).values_list("varian_id", "rak_id", "lokasi_id", "jumlah"):
        dihitung_di[vid].add(lid)
        if rak:
            per[vid][rak] += n
    if not per:
        return
    tempat = dict(Rak.objects.values_list("kode", "tempat_id"))
    lama = defaultdict(list)
    for vid, k in VarianRak.objects.filter(varian_id__in=list(per)).values_list("varian_id", "rak_id"):
        lama[vid].append(k)
    for v in VarianInfo.objects.filter(pk__in=list(per)):
        rak, di = per[v.id], dihitung_di[v.id]
        di_luar = lambda k: tempat.get(k) is not None and tempat.get(k) not in di      # lokasinya tidak dihitung
        utama = v.rak_id if v.rak_id and (v.rak_id in rak or di_luar(v.rak_id)) else max(rak, key=lambda k: (rak[k], k))
        if utama != v.rak_id:
            VarianInfo.objects.filter(pk=v.pk).update(rak_id=utama)
        tetap = {k for k in lama[v.id] if di_luar(k)}
        VarianRak.objects.filter(varian=v).delete()
        VarianRak.objects.bulk_create([VarianRak(varian=v, rak_id=k) for k in sorted(set(rak) | tetap) if k != utama])


def hasil_ringkas(sesi):
    """Untuk sesi yang sudah di-ACC: nilai stok hasil hitung."""
    hasil = list(sesi.hasil.select_related("varian", "lokasi"))
    return {
        "nilai": sum(h.hitung * h.modal for h in hasil if h.modal is not None),
        "tanpa_modal": sum(1 for h in hasil if h.modal is None and h.hitung),
        "beda": sum(1 for h in hasil if h.hitung != h.sistem),
        "nilai_selisih": sum((h.hitung - h.sistem) * h.modal for h in hasil if h.modal is not None),
        "jumlah": len({h.varian_id for h in hasil}),
    }


# ---------------------------------------------------------------------------
# Hitung ulang oleh pemeriksa (D1, keputusan pemilik 11 Nov 2026)
#
# Pemilik memilih baris hasil hitung (urut nilai terbesar, atau acak N) untuk dihitung ulang
# sendiri / oleh Mama. Barang kategori rawan selalu ikut. Baris terpilih menahan ACC sampai
# hitungan ulangnya diisi, dan hitungan ulang = angka final. Penghitung tidak tahu baris mana
# yang dipilih: pilihan hanya ada di master/HP, tidak pernah dikirim ke tablet gudang.
# ---------------------------------------------------------------------------


def kategori_rawan():
    from pos.models import PosSetting
    import json
    s = PosSetting.objects.filter(kunci=KUNCI_RAWAN).first()
    try:
        isi = json.loads(s.nilai) if s and s.nilai else []
    except ValueError:
        return []
    return [str(x) for x in isi if str(x).strip()] if isinstance(isi, list) else []


def semua_kategori():
    return sorted({c for c in Item.objects.values_list("category", flat=True) if c}, key=layanan.kunci_alami)


def atur_rawan(pengguna, kategori, *, hak):
    import json
    from pos.models import PosSetting
    if "opname" not in hak:
        raise Tolak("Akun ini tidak boleh mengatur opname.")
    ada = set(semua_kategori())
    pilih = sorted({rapikan_teks(k) for k in kategori if rapikan_teks(k) in ada}, key=layanan.kunci_alami)
    lama = kategori_rawan()
    PosSetting.objects.update_or_create(kunci=KUNCI_RAWAN, defaults={"nilai": json.dumps(pilih)})
    if pilih != lama:
        layanan.catat(pengguna, objek="opname", kolom="kategori_rawan", lama=", ".join(lama), baru=", ".join(pilih))
    return pilih


def _harus_buka(sesi, hak):
    if "opname" not in hak:
        raise Tolak("Akun ini tidak boleh memutuskan opname.")
    if sesi.status != "buka":
        raise Tolak("Sesi ini sudah ditutup.")


def nama_penghitung(tempat):
    """Nama orang yang menghitung satu baris: isian 'dihitung oleh' tugas, kalau kosong akun tugasnya."""
    nama = []
    for h in tempat:
        if h.tiket_id:
            t = h.tiket
            n = (t.catatan_admin or "").strip() or (t.untuk.first_name or t.untuk.username if t.untuk_id else h.oleh)
        else:
            n = f"{h.oleh} (pemilik)"
        if n and n not in nama:
            nama.append(n)
    return ", ".join(nama)[:300]


def pilih_ulang(pengguna, sesi, isian, *, hak, alasan="manual"):
    """Tandai baris (varian-lokasi) untuk dihitung ulang. Yang sudah terpilih tidak berubah."""
    _harus_buka(sesi, hak)
    pasang = _pasangan(sesi, isian)
    if not pasang:
        raise Tolak("Pilih baris yang dihitung ulang.")
    baru = 0
    for v, l in pasang:
        _, dibuat = PeriksaUlang.objects.get_or_create(sesi=sesi, varian=v, lokasi=l, defaults={
            "alasan_pilih": alasan, "dipilih_oleh": pengguna.username})
        baru += dibuat
    return baru


def batal_pilih(pengguna, sesi, isian, *, hak):
    """Buang pilihan yang belum diisi. Barang rawan tetap wajib (tidak tersimpan sebagai pilihan)."""
    _harus_buka(sesi, hak)
    pasang = _pasangan(sesi, isian)
    n = 0
    for v, l in pasang:
        n += PeriksaUlang.objects.filter(sesi=sesi, varian=v, lokasi=l, ulang__isnull=True).delete()[0]
    return n


def ambil_acak(pengguna, sesi, n, *, hak):
    """Pilih N baris acak dari yang belum terpilih dan bukan barang rawan (yang cocok dengan sistem ikut)."""
    import random
    _harus_buka(sesi, hak)
    try:
        n = int(str(n).strip())
    except (TypeError, ValueError):
        raise Tolak("Isi jumlah baris acak, mis. 20.")
    if n <= 0:
        raise Tolak("Jumlah baris acak harus lebih dari 0.")
    calon = [b for b in rekap(sesi)["baris"] if b["periksa"] is None and not b["rawan"]]
    if not calon:
        raise Tolak("Tidak ada baris lagi yang bisa diambil acak.")
    ambil = random.SystemRandom().sample(calon, min(n, len(calon)))
    return pilih_ulang(pengguna, sesi, [f"{b['v'].id}-{b['lokasi'].id}" for b in ambil], hak=hak, alasan="acak")


def isi_ulang(pengguna, sesi, varian_id, lokasi_id, jumlah, *, hak, catatan=""):
    """Simpan hitungan ulang pemeriksa untuk satu baris terpilih / barang rawan. Mengembalikan PeriksaUlang."""
    from master.layanan.satuan import baca_qty
    _harus_buka(sesi, hak)
    v = VarianInfo.objects.filter(pk=varian_id).first() if str(varian_id).isdigit() else None
    l = Lokasi.objects.filter(pk=lokasi_id).first() if str(lokasi_id).isdigit() else None
    if v is None or l is None:
        raise Tolak("Baris tidak ditemukan.")
    p = PeriksaUlang.objects.filter(sesi=sesi, varian=v, lokasi=l).first()
    tempat = list(_hitungan_sah(sesi).filter(varian=v, lokasi=l).select_related("tiket__untuk"))
    if p is None:
        rawan = set(kategori_rawan())
        kat = Item.objects.filter(item_name=v.item_name, variant=v.variant).values_list("category", flat=True).first()
        if not tempat or kat not in rawan:
            raise Tolak("Baris ini tidak dipilih untuk dihitung ulang.")
        p = PeriksaUlang(sesi=sesi, varian=v, lokasi=l, alasan_pilih="rawan", dipilih_oleh="otomatis")
    p.ulang = baca_qty(jumlah, v, nama=v.item_name)
    if p.ulang < 0:
        raise Tolak("Jumlah tidak boleh minus.")
    p.awal = sum(h.jumlah for h in tempat)
    p.penghitung = nama_penghitung(tempat)
    p.diisi_oleh = pengguna.first_name or pengguna.username
    p.diisi_waktu = timezone.now()
    p.catatan = rapikan_teks(catatan)[:200]
    p.save()
    layanan.catat(pengguna, objek="opname", kolom="hitung_ulang", item_name=v.item_name, variant=v.variant,
                  lama=p.awal, baru=p.ulang, catatan=f"Sesi #{sesi.id} {l.nama}: hitung ulang pemeriksa")
    return p


def akurasi(r):
    """Pola akurasi dari baris yang sudah dihitung ulang: per penghitung dan per lokasi.

    Pola, bukan vonis: selisih yang mengikuti orangnya = masalah orang; yang menetap di satu
    lokasi = masalah akses lokasi."""
    per_orang, per_lokasi = {}, {}
    for b in r["diperiksa"]:
        p = b["periksa"]
        beda = (p.ulang or 0) - (p.awal or 0)
        nilai = abs(beda) * b["modal"] if b["modal"] is not None else 0
        for kunci, kumpulan in ([n for n in p.penghitung.split(", ") if n] or ["(tanpa nama)"], per_orang), \
                ([b["lokasi"].nama], per_lokasi):
            for k in kunci:
                x = kumpulan.setdefault(k, {"nama": k, "diperiksa": 0, "beda": 0, "nilai": 0})
                x["diperiksa"] += 1
                x["beda"] += 1 if beda else 0
                x["nilai"] += nilai
    urut = lambda d: sorted(d.values(), key=lambda x: (-x["beda"], -x["nilai"], x["nama"]))
    return {"orang": urut(per_orang), "lokasi": urut(per_lokasi)}


# ---------------------------------------------------------------------------
# Alasan selisih (D3) dan transfer selama sesi
# ---------------------------------------------------------------------------


def atur_alasan_wajib(pengguna, sesi, nyala, *, hak):
    _harus_buka(sesi, hak)
    sesi.alasan_wajib = bool(nyala)
    sesi.save(update_fields=["alasan_wajib"])
    layanan.catat(pengguna, objek="opname", kolom="alasan_wajib", baru="nyala" if nyala else "mati",
                  catatan=f"Sesi #{sesi.id}")


def isi_alasan(pengguna, sesi, varian_id, lokasi_id, alasan, *, hak, catatan=""):
    _harus_buka(sesi, hak)
    v = VarianInfo.objects.filter(pk=varian_id).first() if str(varian_id).isdigit() else None
    l = Lokasi.objects.filter(pk=lokasi_id).first() if str(lokasi_id).isdigit() else None
    if v is None or l is None:
        raise Tolak("Baris tidak ditemukan.")
    return _simpan_alasan(pengguna, sesi, v, l, alasan, catatan)


def _simpan_alasan(pengguna, sesi, v, l, alasan, catatan=""):
    if not alasan:
        AlasanSelisih.objects.filter(sesi=sesi, varian=v, lokasi=l).delete()
        return None
    if alasan not in dict(AlasanSelisih.PILIHAN):
        raise Tolak("Pilih alasan dari daftar.")
    a, _ = AlasanSelisih.objects.update_or_create(sesi=sesi, varian=v, lokasi=l, defaults={
        "alasan": alasan, "catatan": rapikan_teks(catatan)[:200], "oleh": pengguna.first_name or pengguna.username})
    return a


# ---------------------------------------------------------------------------
# Alasan selisih dari PIC di aplikasi gudang (12 Des 2026)
# ---------------------------------------------------------------------------
# Hitungan tetap buta: daftar baru muncul setelah semua tugas PIC di sesi ini dikirim / tidak bisa diisi
# lagi, dan hanya berisi nama barang + lokasi (tanpa stok sistem, tanpa besar atau arah selisih).
# Kalau pemilik membuka lagi tugasnya (hitung ulang), daftar ikut disembunyikan sampai dikirim lagi.


def alasan_pic(pengguna):
    """(sesi, [{"v", "lokasi", "alasan"}]) barang selisih yang ikut dihitung PIC ini. Kosong kalau belum boleh."""
    sesi = sesi_buka()
    if sesi is None or not sesi.alasan_wajib or pengguna is None or not pengguna.is_authenticated:
        return sesi, []
    tugas = list(Tiket.objects.filter(sesi=sesi, untuk=pengguna))
    if not tugas or any(t.bisa_diisi or t.belum_mulai for t in tugas):
        return sesi, []
    sah = [t.pk for t in tugas if t.status in ("terbuka", "dikirim", "selesai")]
    kunci = set(HitungTempat.objects.filter(sesi=sesi, tiket_id__in=sah).values_list("varian_id", "lokasi_id"))
    if not kunci:
        return sesi, []
    return sesi, [{"v": b["v"], "lokasi": b["lokasi"], "alasan": b["alasan"]} for b in rekap(sesi)["beda"]
                  if (b["v"].id, b["lokasi"].id) in kunci]


def isi_alasan_pic(pengguna, varian_id, lokasi_id, alasan, catatan=""):
    sesi, daftar = alasan_pic(pengguna)
    b = next((b for b in daftar if str(b["v"].id) == str(varian_id) and str(b["lokasi"].id) == str(lokasi_id)), None)
    if b is None:
        raise Tolak("Barang ini tidak perlu alasan darimu, atau sesi opname sudah ditutup.")
    return _simpan_alasan(pengguna, sesi, b["v"], b["lokasi"], alasan, catatan)


def transfer_selama(sesi):
    """Transfer antar toko yang bisa membuat hitungan meleset: bergerak sejak sesi dibuka, atau masih di jalan."""
    from master.models import Transfer
    sejak = sesi.dibuka_waktu
    bergerak = Transfer.objects.filter(Q(dikirim_waktu__gte=sejak) | Q(diterima_waktu__gte=sejak)).exclude(status="batal")
    return {"selama": bergerak.count(), "di_jalan": Transfer.objects.filter(status="dikirim").count()}


# ---------------------------------------------------------------------------
# Harga & modal baru saat ACC (D2, keputusan pemilik 11 Nov 2026)
# ---------------------------------------------------------------------------


def simpan_harga(pengguna, sesi, varian_id, *, modal="", jual="", floor="", hak):
    """Draf harga satu barang. Isian kosong = nilai sekarang tetap. Semua kosong = draf dihapus."""
    from master.layanan import titipan
    from master.layanan.satuan import baca_harga_qty
    _harus_buka(sesi, hak)
    v = VarianInfo.objects.filter(pk=varian_id).first() if str(varian_id).isdigit() else None
    if v is None:
        raise Tolak("Barang tidak ditemukan.")
    nilai = {k: baca_harga_qty(x, v, boleh_kosong=True) for k, x in (("modal", modal), ("jual", jual), ("floor", floor))}
    if any(x is not None and x < 0 for x in nilai.values()):
        raise Tolak("Harga tidak boleh minus.")
    if nilai["modal"] is not None and "ubah_modal" not in hak:
        raise Tolak("Akun ini tidak boleh mengubah modal.")
    if (nilai["jual"] is not None or nilai["floor"] is not None) and "ubah_harga" not in hak:
        raise Tolak("Akun ini tidak boleh mengubah harga.")
    if nilai["floor"] is not None and titipan.floor_dikunci(v):
        raise Tolak("Floor barang titipan dihitung dari diskon maks pemilik barang, tidak diubah dari opname.")
    if all(x is None for x in nilai.values()):
        SesiHarga.objects.filter(sesi=sesi, varian=v).delete()
        return None
    h = SesiHarga(sesi=sesi, varian=v, **nilai)
    _cek_harga([h])
    h, _ = SesiHarga.objects.update_or_create(sesi=sesi, varian=v, defaults={
        **nilai, "diisi_oleh": pengguna.first_name or pengguna.username})
    return h


def _cek_harga(daftar):
    for h in daftar:
        if h.jual is None and h.floor is None:
            continue
        sekarang = Item.objects.filter(item_name=h.varian.item_name, variant=h.varian.variant).values(
            "max_price", "min_price").first() or {}
        jual = h.jual if h.jual is not None else sekarang.get("max_price")
        floor = h.floor if h.floor is not None else sekarang.get("min_price")
        if jual is not None and floor is not None and floor > jual:
            raise Tolak(f"{h.varian.item_name} {'' if h.varian.variant == 'N/A' else h.varian.variant}: "
                        "floor lebih tinggi dari harga jual.".replace("  ", " "))


def _terapkan_harga(pengguna, sesi, daftar, *, hak):
    """Dipanggil di dalam transaksi ACC. Mengembalikan peringatan (floor titipan dilewati)."""
    import uuid
    from master.layanan import titipan
    hak = hak | {"ubah_harga", "ubah_modal"}
    batch = uuid.uuid4()
    catatan = f"{sesi.nama} (sesi opname #{sesi.id})"
    peringatan = []
    for h in daftar:
        v = h.varian
        if h.modal is not None:
            layanan.ubah_varian(pengguna, v, "cost_amount", h.modal, hak=hak, batch=batch, catatan=catatan)
            v.refresh_from_db()
            layanan.ubah_varian(pengguna, v, "modal_rata", h.modal, hak=hak, batch=batch, catatan=catatan)
        if h.jual is not None:
            layanan.ubah_varian(pengguna, v, "max_price", h.jual, hak=hak, batch=batch, catatan=catatan)
        if h.floor is not None:
            if titipan.floor_dikunci(v):
                peringatan.append(f"{v.item_name}: floor barang titipan tidak diubah.")
            else:
                layanan.ubah_varian(pengguna, v, "min_price", h.floor, hak=hak, batch=batch, catatan=catatan)
    return peringatan


def jumlah_menunggu(sesi):
    """Jumlah baris menunggu hitung ulang tanpa menghitung rekap penuh (untuk kartu beranda HP)."""
    terisi = set(PeriksaUlang.objects.filter(sesi=sesi).values_list("varian_id", "lokasi_id"))
    menunggu = set(PeriksaUlang.objects.filter(sesi=sesi, ulang__isnull=True).values_list("varian_id", "lokasi_id"))
    rawan = set(kategori_rawan())
    if rawan:
        nama = set(Item.objects.filter(category__in=rawan).values_list("item_name", "variant"))
        for vid, lid, n, v in _hitungan_sah(sesi).values_list("varian_id", "lokasi_id", "varian__item_name", "varian__variant"):
            if (n, v) in nama and (vid, lid) not in terisi:
                menunggu.add((vid, lid))
    return len(menunggu)
