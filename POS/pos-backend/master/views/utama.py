import json
from datetime import datetime, time, timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db.models import Value, Count, Exists, F, Max, Min, OuterRef, Q, Sum
from django.db.models.functions import Lower
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.utils.http import url_has_allowed_host_and_scheme
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from pos.models import Item, Transactions

from master.layanan import rak as svc_rak
from master.layanan import excel
from master.layanan import supplier as svc_supplier
from master.layanan import inti as layanan
from master.layanan import masalah
from master.layanan import pemasok
from master.layanan import lokasi as svc_lokasi
from master.akun.akses import hak_pengguna, perlu
from master.layanan.inti import Tolak, kunci_alami, urut_alami
from master.models import Impor, ItemInfo, Log, Lokasi, MutasiStok, Rak, Supplier, VarianInfo

PER_HALAMAN = 50


# ---------------------------------------------------------------------------
# Pembantu
# ---------------------------------------------------------------------------


def _cari(request):
    """Kata pencarian tanpa bagian harga (@2000)."""
    from master.layanan import cari as svc_cari
    return layanan.rapikan_teks(svc_cari.pisah_harga(request.GET.get("q"))[0])


def _harga_cari(request):
    from master.layanan import cari as svc_cari
    return svc_cari.pisah_harga(request.GET.get("q"))[1]


def _milik(request):
    """Item milik toko yang dipilih di menu samping (barang titipan terpisah dari barang toko sendiri)."""
    from master.layanan import titipan
    from master.layanan.toko import toko_aktif
    return titipan.saring_barang(Item.objects.all(), toko_aktif(request))


def _saring_barang(request, hak):
    """Queryset Item sesuai filter di alamat."""
    g = request.GET
    from master.layanan import titipan
    from master.layanan.toko import toko_aktif
    # Barang toko titipan hanya tampil saat toko titipan itu yang dipilih di menu samping.
    qs = titipan.saring_barang(Item.objects.all(), toko_aktif(request))

    cari = _cari(request)
    if cari:
        for kata in cari.split(" "):
            qs = qs.filter(
                Q(item_name__icontains=kata)
                | Q(variant__icontains=kata)
                | Q(brand__icontains=kata)
                | Q(sku__icontains=kata)
                | Q(item_name__in=ItemInfo.objects.filter(alias__icontains=kata).values("item_name"))
                | Exists(VarianInfo.objects.filter(
                    item_name=OuterRef("item_name"), variant=OuterRef("variant"),
                    alias_tambahan__icontains=kata,
                ))
            )
    if g.get("kategori"):
        qs = qs.filter(category=g["kategori"])
    if g.get("brand"):
        qs = qs.filter(brand=g["brand"])
    if g.get("rak"):
        info = VarianInfo.objects.filter(item_name=OuterRef("item_name"), variant=OuterRef("variant"))
        if g["rak"] == "-":
            qs = qs.filter(~Exists(info.filter(rak__isnull=False)))
        else:
            qs = qs.filter(Exists(info.filter(rak_id=g["rak"])))
    if g.get("aktif") in ("ya", "tidak"):
        nonaktif = VarianInfo.objects.filter(
            item_name=OuterRef("item_name"), variant=OuterRef("variant"), aktif=False
        )
        qs = qs.filter(Exists(nonaktif)) if g["aktif"] == "tidak" else qs.filter(~Exists(nonaktif))
    if g.get("stok") == "habis":
        qs = qs.filter(in_stock__lte=0)
    elif g.get("stok") == "minus":
        qs = qs.filter(in_stock__lt=0)
    elif g.get("stok") == "menipis":
        qs = qs.filter(stock_alert__isnull=False, in_stock__lte=F("stock_alert"))
    if g.get("supplier", "").isdigit() and pemasok.boleh_lihat(hak):
        qs = qs.filter(item_name__in=pemasok.nama_barang_dari(int(g["supplier"])))
    kunci = g.get("masalah")
    if kunci in masalah.PER_KUNCI and masalah.PER_KUNCI[kunci] in masalah.aturan_untuk(hak):
        qs = masalah.PER_KUNCI[kunci]["saring"](qs)

    return qs


def _lengkapi(barang, hak):
    """Tempelkan data master dan label masalah ke daftar dict barang."""
    nama = {b["item_name"] for b in barang}
    info = {(v.item_name, v.variant): v for v in VarianInfo.objects.filter(item_name__in=nama)}
    item_info = {i.item_name: i for i in ItemInfo.objects.filter(item_name__in=nama)}
    for b in barang:
        v = info.get((b["item_name"], b["variant"]))
        i = item_info.get(b["item_name"])
        b["id"] = v.id if v else None
        b["kode_rak"] = v.rak_id if v else None
        b["alias_tambahan"] = v.alias_tambahan if v else ""
        b["aktif"] = v.aktif if v else True
        b["modal_rata"] = v.modal_rata if v else None
        b["satuan"] = v.satuan if v else ""
        b["kelipatan"] = v.kelipatan if v else 1
        b["alias"] = i.alias if i else ""
        b["item_id"] = i.id if i else None
        b["titipan"] = bool(i and i.toko_id)
        b["masalah"] = masalah.label_masalah(b, hak)
        b["tanda"] = masalah.tanda_sel(b, b["masalah"])
        if "lihat_modal" not in hak:
            b["cost_amount"] = None
            b["modal_rata"] = None
        _per_satuan(b)
    return barang


HARGA_SATUAN = ("min_price", "max_price", "cost_amount", "modal_rata")


def _per_satuan(b):
    """Barang meteran/kiloan: tampilkan harga & stok per satuan (Rp/m, 1,5 m), bukan angka
    tersimpan per kelipatan. Hanya untuk tampilan; penyimpanan dikonversi di barang_ubah/stok_ubah."""
    from master.layanan import satuan as svc_satuan
    k = b.get("kelipatan") or 1
    if not b.get("satuan") or k <= 1:
        return b
    for kolom in HARGA_SATUAN:
        if b.get(kolom) is not None:
            b[kolom] = b[kolom] * k
    b["stok_teks"] = svc_satuan.format_jumlah(b.get("in_stock"), b["satuan"], k)
    b["stok_alert_teks"] = svc_satuan.angka_teks(b.get("stock_alert"), k) if b.get("stock_alert") is not None else ""
    b["akhiran"] = f"/{b['satuan']}"
    return b


def _satuan_pilihan():
    from master.layanan import satuan as svc_satuan
    return {"satuan": svc_satuan.SATUAN, "kelipatan": svc_satuan.KELIPATAN}


def _satuan_kini(barang):
    """Satuan jual barang ini (dari varian pertama; semua varian diatur bersama)."""
    from master.layanan import satuan as svc_satuan
    b = barang[0] if barang else {}
    s, k = b.get("satuan", ""), b.get("kelipatan", 1) or 1
    return {"satuan": s, "kelipatan": k, "label": svc_satuan.label(s, k),
            "unit": svc_satuan.format_jumlah(1, s, k) if s and k > 1 else (s or ""),
            "akhiran": f"/{s}" if s and k > 1 else ""}


KOLOM_NILAI = ("item_name", "variant", "category", "brand", "sku", "min_price", "max_price",
               "cost_amount", "in_stock", "stock_alert")


def _qs_tanpa(request, *buang):
    data = {k: v for k, v in request.GET.items() if k not in buang and v != ""}
    return urlencode(data)


def halaman_alami(qs, kolom, per_halaman, hal, cari=""):
    """Paginator dengan urutan alami di SELURUH hasil, bukan per halaman.

    Database mengurutkan teks huruf demi huruf (12 MM sebelum 4 MM), jadi kunci semua
    baris diurutkan di Python dulu, baru halaman yang diminta diambil isinya.
    Kalau sedang mencari, yang cocok lewat nama didahulukan (master/layanan/cari.py).
    """
    from master.layanan import cari as svc_cari
    if cari:
        baris = qs.annotate(tingkat_cari=svc_cari.tingkat(cari)).values_list("item_name", "variant", "tingkat_cari")
        kunci = [(n, v) for n, v, _ in sorted(baris, key=lambda k: (k[2], kunci_alami(k[0]), kunci_alami(k[1])))]
    else:
        kunci = sorted(qs.values_list("item_name", "variant"), key=lambda k: (kunci_alami(k[0]), kunci_alami(k[1])))
    halaman = Paginator(kunci, per_halaman).get_page(hal)
    pilih = list(halaman.object_list)
    if pilih:
        per = {(r["item_name"], r["variant"]): r for r in qs.filter(item_name__in={n for n, _ in pilih}).values(*kolom)}
        halaman.object_list = [per[k] for k in pilih if k in per]
    return halaman


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


@perlu()
def dashboard(request):
    """Beranda: widget yang bisa diatur per akun (lihat master/layanan/dasbor.py)."""
    from master.layanan import dasbor
    from master.layanan.toko import toko_aktif
    from master.models import PreferensiAkun
    hak = hak_pengguna(request.user)
    pref = PreferensiAkun.objects.filter(user=request.user).first()
    if request.method == "POST":
        try:
            data = json.loads(request.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = None
        if not isinstance(data, dict):
            return JsonResponse({"ok": False}, status=400)
        pref = pref or PreferensiAkun(user=request.user)
        pref.dasbor = [] if data.get("bawaan") else dasbor.bersihkan(data.get("susunan"), hak)
        pref.save()
        return JsonResponse({"ok": True})

    layanan.pastikan_info()
    tampil = dasbor.susunan(pref, hak)
    kunci = {w["k"] for w in tampil}
    toko = toko_aktif(request)
    jual = dasbor.penjualan(toko, hak) if kunci & {"omzet_hari", "laba_hari", "bulan", "minggu", "jam", "terlaris", "kategori"} else None
    kotak = []
    if "data_barang" in kunci:
        semua = Item.objects.all()
        kotak = [{**aturan, "jumlah": aturan["saring"](semua).count()} for aturan in masalah.aturan_untuk(hak)]
    return render(request, "master/dashboard.html", {
        "menu": "dashboard",
        "tampil": tampil, "tersembunyi": dasbor.tersembunyi(tampil, hak),
        "jual": jual, "lain": dasbor.lain(request, hak, toko), "kotak": kotak,
        "jumlah_varian": Item.objects.count(), "jumlah_item": ItemInfo.objects.count(),
        "log_terbaru": Log.objects.all()[:8] if "riwayat" in kunci else [],
    })


# ---------------------------------------------------------------------------
# Barang
# ---------------------------------------------------------------------------


@perlu()
def barang_daftar(request):
    """Daftar per barang. Varian baru terlihat saat barangnya dibuka di panel kanan."""
    hak = hak_pengguna(request.user)
    layanan.pastikan_info()
    qs = _saring_barang(request, hak)

    if request.GET.get("export") == "1":
        from master.layanan.toko import toko_aktif
        isi = excel.buat_workbook(qs, hak, toko=toko_aktif(request))
        nama = f"barang_{timezone.localtime():%Y%m%d_%H%M}.xlsx"
        respons = HttpResponse(
            isi, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        respons["Content-Disposition"] = f'attachment; filename="{nama}"'
        return respons

    jumlah_varian = qs.count()
    from master.layanan import cari as svc_cari
    cari = _cari(request)
    harga_cari = _harga_cari(request)
    kelompok_qs = qs.values("item_name").annotate(
        cocok=Count("variant"), harga_min=Min("max_price"), harga_max=Max("max_price"),
        stok=Sum("in_stock"), nama_urut=Lower("item_name"), tingkat_cari=Min(svc_cari.tingkat(cari)),
        jarak_harga=Min(svc_cari.jarak_harga(harga_cari)) if harga_cari else Min(Value(0)),
    )
    urut = {
        "harga": ("-harga_max", "nama_urut"),
        "harga_naik": ("harga_min", "nama_urut"),
        "stok": ("stok", "nama_urut"),
    }.get(request.GET.get("urut"), ("nama_urut",))
    if urut == ("nama_urut",):
        # Urutan alami di seluruh daftar (bukan huruf demi huruf dari database).
        # Saat mencari: yang cocok lewat nama dulu, yang hanya cocok lewat alias paling akhir.
        # Dengan harga (@2000): barang yang punya varian berharga pas/terdekat di atas.
        halaman = Paginator(sorted(kelompok_qs, key=lambda d: (d["jarak_harga"], d["tingkat_cari"], kunci_alami(d["item_name"]))),
                            PER_HALAMAN).get_page(request.GET.get("hal"))
    else:
        halaman = Paginator(kelompok_qs.order_by("tingkat_cari", *urut), PER_HALAMAN).get_page(request.GET.get("hal"))
    daftar = list(halaman.object_list)

    nama = [d["item_name"] for d in daftar]
    varian = _lengkapi(list(Item.objects.filter(item_name__in=nama).values(*KOLOM_NILAI)), hak)
    per_nama = {}
    for v in varian:
        per_nama.setdefault(v["item_name"], []).append(v)
    for d in daftar:
        semua = per_nama.get(d["item_name"], [])
        d["item_id"] = semua[0]["item_id"] if semua else None
        d["total"] = len(semua)
        d["category"] = " / ".join(sorted({v["category"] or "" for v in semua}, key=kunci_alami))
        d["brand"] = " / ".join(sorted({v["brand"] or "" for v in semua}, key=kunci_alami))
        d["nonaktif"] = sum(1 for v in semua if not v["aktif"])
        if semua and semua[0].get("akhiran"):
            from master.layanan import satuan as svc_satuan
            harga = [v["max_price"] for v in semua if v["max_price"] is not None]
            d["harga_min"], d["harga_max"] = (min(harga), max(harga)) if harga else (d.get("harga_min"), d.get("harga_max"))
            d["stok_teks"] = svc_satuan.format_jumlah(sum(v["in_stock"] or 0 for v in semua), semua[0]["satuan"],
                                                      semua[0]["kelipatan"])
            d["akhiran"] = semua[0]["akhiran"]
        if harga_cari:
            dekat = min(semua, key=lambda v: svc_cari.jarak_py(harga_cari, v["max_price"], v["min_price"]), default=None)
            if dekat:
                ket = svc_cari.keterangan_harga(harga_cari, dekat["max_price"], dekat["min_price"])
                d["ket_harga"] = f"{dekat['variant']}: {ket}" if dekat["variant"] != "N/A" else ket
        label = {}
        for v in semua:
            for m in v["masalah"]:
                label[m["label"]] = label.get(m["label"], 0) + 1
        d["masalah"] = [{"label": k, "jumlah": n} for k, n in label.items()]

    from master.layanan import titipan
    from master.layanan.toko import toko_aktif
    toko_kini = toko_aktif(request)
    milik = titipan.saring_barang(Item.objects.all(), toko_kini)
    return render(request, "master/barang.html", {
        "menu": "barang",
        "daftar": daftar,
        "halaman": halaman,
        "jumlah_varian": jumlah_varian,
        "harga_cari": harga_cari,
        "ada_filter": any(request.GET.get(k) for k in ("q", "kategori", "brand", "rak", "masalah", "aktif")),
        "g": request.GET,
        "qs_halaman": _qs_tanpa(request, "hal", "buka"),
        "qs_export": _qs_tanpa(request, "hal", "export", "buka"),
        "daftar_kategori": sorted(set(milik.values_list("category", flat=True).distinct()), key=kunci_alami),
        "daftar_brand": sorted(set(milik.values_list("brand", flat=True).distinct()), key=kunci_alami),
        "daftar_supplier": Supplier.objects.filter(aktif=True) if pemasok.boleh_lihat(hak) else [],
        "daftar_rak": Rak.objects.select_related("tempat", "ruang"),
        "daftar_masalah": masalah.aturan_untuk(hak),
        "toko_titipan": toko_kini if titipan.adalah_titipan(toko_kini) else None,
    })


@require_POST
@perlu()
def barang_ubah(request):
    """Edit satu sel dari tabel. Balasan JSON."""
    hak = hak_pengguna(request.user)
    try:
        data = json.loads(request.body.decode("utf-8"))
        info = VarianInfo.objects.get(pk=int(data["id"]))
        kolom = str(data["kolom"])
    except (ValueError, KeyError, TypeError, VarianInfo.DoesNotExist):
        return JsonResponse({"ok": False, "pesan": "Permintaan tidak dikenali."}, status=400)
    from master.layanan import satuan as svc_satuan
    k = info.kelipatan if info.satuan and info.kelipatan > 1 else 1
    masuk = data.get("nilai")
    # Barang meteran/kiloan: sel diketik per satuan (Rp 25.000/m, batas 2,5 m) -> simpan per kelipatan.
    if k > 1 and kolom in HARGA_SATUAN:
        masuk = svc_satuan.baca_harga(masuk, k)
    elif k > 1 and kolom == "stock_alert" and str(masuk or "").strip():
        masuk = svc_satuan.baca_jumlah(masuk, k)
        if masuk is None:
            return JsonResponse({"ok": False, "pesan": "Batas stok harus kelipatan "
                                 + svc_satuan.format_jumlah(1, info.satuan, k) + "."}, status=400)
    try:
        nilai, berubah = layanan.ubah_varian(request.user, info, kolom, masuk, hak=hak,
                                             catatan=data.get("catatan") or "")
    except Tolak as tolak:
        return JsonResponse({"ok": False, "pesan": str(tolak)}, status=400)
    if k > 1 and kolom in HARGA_SATUAN and nilai is not None:
        nilai = nilai * k
    elif k > 1 and kolom == "stock_alert" and nilai is not None:
        nilai = svc_satuan.angka_teks(nilai, k)

    baris = Item.objects.filter(item_name=info.item_name, variant=info.variant).values(*KOLOM_NILAI).first()
    _lengkapi([baris], hak)
    return JsonResponse({
        "ok": True, "nilai": nilai, "berubah": berubah, "masalah": baris["masalah"], "tanda": baris["tanda"],
    })


@perlu("ubah_info")
def barang_baru(request):
    """Barang baru di panel kanan daftar barang (beberapa varian sekaligus).

    GET ?panel=1: isi panel. GET ?cek=<nama>: apakah nama itu sudah ada (JSON).
    POST (JSON): simpan; balasan JSON berisi alamat untuk membuka barangnya.
    Dibuka langsung tanpa ?panel diarahkan ke daftar barang dengan panel ini terbuka.
    """
    hak = hak_pengguna(request.user)
    if request.method == "POST":
        try:
            data = json.loads(request.body.decode("utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("varian"), list):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "pesan": "Permintaan tidak dikenali."}, status=400)
        try:
            from master.layanan.toko import pemilik_barang_baru, toko_aktif
            pemilik = pemilik_barang_baru(toko_aktif(request), data.get("pemilik"))
            item_info = layanan.tambah_barang(
                request.user, hak=hak, item_name=data.get("item_name"), category=data.get("category"),
                brand=data.get("brand"), alias=data.get("alias"),
                varian=[v for v in data["varian"] if isinstance(v, dict)], toko=pemilik)
        except layanan.Tolak as tolak:
            return JsonResponse({"ok": False, "pesan": str(tolak), "baris": getattr(tolak, "baris", None)}, status=400)
        n = Item.objects.filter(item_name=item_info.item_name).count()
        if data.get("dari") not in ("nota", "pembelian"):   # dari halaman nota: tidak dimuat ulang, pesan ditampilkan di sana
            messages.success(request, f"Barang '{item_info.item_name}' ditambahkan ({n} varian).")
        return JsonResponse({"ok": True, "id": item_info.id, "nama": item_info.item_name, "jumlah_varian": n,
                             "url": f"{reverse('master:barang')}?buka={item_info.id}"})
    cek = request.GET.get("cek")
    if cek is not None:
        nama = layanan.rapikan_teks(cek)
        ada = ItemInfo.objects.filter(item_name__iexact=nama).first() if nama else None
        return JsonResponse({"ada": bool(ada and Item.objects.filter(item_name=ada.item_name).exists()),
                             "id": ada.id if ada else None, "nama": ada.item_name if ada else ""})
    if request.GET.get("panel") != "1":
        return redirect(f"{reverse('master:barang')}?baru=1")
    from master.layanan.toko import toko_aktif, utama as toko_utama
    titipan = toko_aktif(request)
    return render(request, "master/_barang_baru.html", {
        "toko_titipan": titipan if titipan is not None and titipan.titip_di_id else None,
        "toko_utama": toko_utama(),
        "daftar_kategori": sorted({k for k in _milik(request).values_list("category", flat=True).distinct() if k}, key=kunci_alami),
        "daftar_brand": sorted({k for k in _milik(request).values_list("brand", flat=True).distinct() if k}, key=kunci_alami),
        "daftar_rak": Rak.objects.select_related("tempat", "ruang"),
    })


def _jawab_panel(request, *, hilang, aksi=""):
    pesan = [{"jenis": m.tags, "teks": str(m)} for m in messages.get_messages(request)]
    return JsonResponse({"ok": not any(p["jenis"] == "error" for p in pesan), "pesan": pesan,
                         "hilang": hilang, "aksi": aksi})


def _tanpa_buka(kembali, request):
    """Alamat kembali ke daftar barang tanpa membuka barang yang sudah tidak ada (filter pencarian tetap)."""
    from urllib.parse import parse_qsl, urlencode, urlsplit
    if not kembali or not url_has_allowed_host_and_scheme(kembali, allowed_hosts={request.get_host()}):
        return ""
    u = urlsplit(kembali)
    qs = urlencode([(k, v) for k, v in parse_qsl(u.query) if k != "buka"])
    return u.path + ("?" + qs if qs else "")


@perlu("ganti_nama")
def barang_nama(request):
    """Semua nama barang (JSON) untuk saran nama tujuan saat memindah/menggabung."""
    return JsonResponse({"nama": sorted(set(Item.objects.values_list("item_name", flat=True)), key=kunci_alami)})


@require_POST
@perlu()
def barang_atur(request):
    """Atur ulang barang/varian sekaligus (JSON): susun rencana, periksa, terapkan; juga aktif/nonaktif massal."""
    from master.layanan import atur_barang
    hak = hak_pengguna(request.user)
    try:
        data = json.loads(request.body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        aksi = data.get("aksi")
        ids = [int(x) for x in data.get("varian") or []]
        item_ids = [int(x) for x in data.get("item") or []]
        baris = data.get("baris") or []
        if not isinstance(baris, list) or not all(isinstance(b, dict) and "id" in b for b in baris):
            raise ValueError
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "pesan": "Permintaan tidak dikenali."}, status=400)
    try:
        if aksi == "susun":
            if atur_barang.HAK not in hak:
                raise Tolak("Akun ini tidak boleh mengganti nama atau memindah varian.")
            rencana = atur_barang.susun(data.get("jenis"), varian_ids=ids, item_ids=item_ids, tujuan=data.get("tujuan"))
            return JsonResponse({"ok": True, "baris": atur_barang.periksa(rencana)})
        if aksi == "periksa":
            return JsonResponse({"ok": True, "baris": atur_barang.periksa(baris)})
        if aksi == "terapkan":
            n, tujuan = atur_barang.terapkan(request.user, baris, hak=hak)
            buka = ItemInfo.objects.filter(item_name__in=tujuan).order_by("item_name").values_list("pk", flat=True).first()
            return JsonResponse({"ok": True, "pesan": f"{n} varian dipindah." if n else "Tidak ada yang berubah.",
                                 "buka": buka, "jumlah_tujuan": len(tujuan)})
        if aksi in ("aktifkan", "nonaktifkan"):
            n = atur_barang.ubah_aktif(request.user, ids, aksi == "aktifkan", hak=hak)
            return JsonResponse({"ok": True, "pesan": f"{n} varian {'diaktifkan' if aksi == 'aktifkan' else 'dinonaktifkan'}."})
    except Tolak as tolak:
        return JsonResponse({"ok": False, "pesan": str(tolak)}, status=400)
    return JsonResponse({"ok": False, "pesan": "Aksi tidak dikenal."}, status=400)


@perlu()
def barang_ringkas(request, item_id):
    """Ringkasan satu barang untuk kotak referensi di formulir barang baru (JSON)."""
    hak = hak_pengguna(request.user)
    item_info = get_object_or_404(ItemInfo, pk=item_id)
    baris = sorted(Item.objects.filter(item_name=item_info.item_name).values(*KOLOM_NILAI),
                   key=lambda b: kunci_alami(b["variant"]))
    lihat_modal = "lihat_modal" in hak
    return JsonResponse({
        "nama": item_info.item_name,
        "kategori": baris[0]["category"] if baris else "",
        "brand": baris[0]["brand"] if baris else "",
        "varian": [{"varian": "" if b["variant"] == layanan.VARIAN_KOSONG else b["variant"],
                    "floor": b["min_price"], "jual": b["max_price"],
                    **({"modal": b["cost_amount"]} if lihat_modal else {})} for b in baris],
    })


@perlu()
def item_detail(request, item_id, panel=False):
    hak = hak_pengguna(request.user)
    item_info = get_object_or_404(ItemInfo, pk=item_id)

    if request.method == "POST":
        aksi = request.POST.get("aksi")
        try:
            if aksi == "simpan_item":
                ubah = []
                _, a = layanan.ubah_alias_item(request.user, item_info, request.POST.get("alias"), hak=hak)
                _, k = layanan.ubah_kolom_item(request.user, item_info.item_name, "category",
                                               request.POST.get("category"), hak=hak)
                _, b = layanan.ubah_kolom_item(request.user, item_info.item_name, "brand",
                                               request.POST.get("brand"), hak=hak)
                ubah = [n for n, ya in (("alias", a), ("kategori", k), ("brand", b)) if ya]
                messages.success(request, "Tersimpan: " + ", ".join(ubah) + "." if ubah else "Tidak ada yang berubah.")
            elif aksi == "ganti_nama_item":
                if layanan.ganti_nama_item(request.user, item_info, request.POST.get("nama_baru"), hak=hak):
                    messages.success(request, f"Nama diganti menjadi '{item_info.item_name}'.")
            elif aksi == "ganti_nama_varian":
                info = get_object_or_404(VarianInfo, pk=request.POST.get("id"), item_name=item_info.item_name)
                if layanan.ganti_nama_varian(request.user, info, request.POST.get("varian_baru"), hak=hak):
                    messages.success(request, f"Varian diganti menjadi '{info.variant}'.")
            elif aksi == "tambah_varian":
                layanan.tambah_varian_ke(request.user, item_info, request.POST, hak=hak)
                messages.success(request, "Varian ditambahkan.")
            elif aksi == "syarat_titipan":
                from master.layanan import titipan
                if "ubah_harga" not in hak:
                    raise Tolak("Akun ini tidak boleh mengubah syarat titipan.")
                from master.layanan.pembelian import baca_tanggal
                mulai = baca_tanggal(request.POST.get("berlaku_mulai"), label="Tanggal berlaku") or timezone.localdate()
                kini = titipan.syarat_kini(list(VarianInfo.objects.filter(item_name=item_info.item_name).values_list("id", flat=True)), mulai)
                n = 0
                for info in VarianInfo.objects.filter(item_name=item_info.item_name):
                    if f"maks_{info.id}" not in request.POST:
                        continue
                    lama = kini.get(info.id)
                    pot = request.POST.get(f"pot_{info.id}") if "lihat_modal" in hak else getattr(lama, "potongan_toko", None)
                    _, berubah = titipan.simpan_syarat(request.user, info, potongan=pot,
                                                       diskon_maks=request.POST.get(f"maks_{info.id}"), berlaku_mulai=mulai)
                    n += int(berubah)
                messages.success(request, f"Syarat titipan tersimpan ({n} varian berubah)." if n else "Tidak ada yang berubah.")
            elif aksi == "satuan":
                from master.layanan import satuan as svc_satuan
                if "ubah_harga" not in hak or "ubah_stok" not in hak:
                    raise Tolak("Akun ini tidak boleh mengubah satuan jual (mengubah harga dan stok).")
                n = svc_satuan.atur(request.user, item_info.item_name, request.POST.get("satuan"),
                                    request.POST.get("kelipatan"))
                messages.success(request, f"Satuan jual tersimpan; {n} varian dikonversi." if n else "Tidak ada yang berubah.")
            elif aksi == "min_dp":
                from master.layanan import piutang as svc_piutang
                if "ubah_harga" not in hak:
                    raise Tolak("Akun ini tidak boleh mengubah minimal DP.")
                if svc_piutang.simpan_min_dp(request.user, item_info, request.POST.get("min_dp_persen")):
                    messages.success(request, "Minimal DP tersimpan.")
                else:
                    messages.info(request, "Tidak ada yang berubah.")
            elif aksi == "samakan":
                acuan = get_object_or_404(VarianInfo, pk=request.POST.get("acuan"), item_name=item_info.item_name)
                n = layanan.samakan_varian(request.user, item_info, acuan, request.POST.getlist("kolom"), hak=hak)
                messages.success(request, f"{n} harga disamakan dengan varian {acuan.variant}." if n
                                 else "Semua varian sudah sama, tidak ada yang berubah.")
            elif aksi == "pemasok_tambah":
                pemasok.tambah(request.user, item_info, nama_supplier=request.POST.get("supplier"),
                               catatan=request.POST.get("catatan"), hak=hak)
                messages.success(request, "Catatan supplier tersimpan.")
            elif aksi == "pemasok_hapus":
                pemasok.hapus(request.user, item_info, request.POST.get("id"), hak=hak)
                messages.success(request, "Catatan supplier dihapus.")
            elif aksi in ("buang", "buang_semua"):
                from master.layanan import sampah
                if aksi == "buang":
                    target = [get_object_or_404(VarianInfo, pk=request.POST.get("id"), item_name=item_info.item_name)]
                else:
                    target = list(VarianInfo.objects.filter(item_name=item_info.item_name, sampah__isnull=True))
                    terjual = [v.variant for v in target if sampah.baris_nota_kasir(v)]
                    if terjual:
                        raise Tolak("Tidak ada yang dihapus: varian " + ", ".join(terjual) + " sudah pernah terjual di kasir "
                                    "dan belum bisa dihapus. Hapus varian lain satu per satu.")
                for info in target:
                    stok = sampah.buang(request.user, info, hak=hak, alasan=request.POST.get("alasan", ""))
                    messages.success(request, f"{info.item_name} / {info.variant} dibuang ke sampah"
                                     + (f" (stok {stok} ikut tersimpan)." if stok else "."))
                if not Item.objects.filter(item_name=item_info.item_name).exists():
                    if request.headers.get("X-Panel"):
                        return _jawab_panel(request, hilang=True)
                    return redirect(_tanpa_buka(request.POST.get("kembali", ""), request) or "master:barang")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        if request.headers.get("X-Panel"):
            # Panel di daftar barang mengirim lewat fetch: jawab JSON, halaman tidak dimuat ulang.
            return _jawab_panel(request, hilang=False, aksi=aksi)
        kembali = request.POST.get("kembali", "")
        if kembali and url_has_allowed_host_and_scheme(kembali, allowed_hosts={request.get_host()}):
            return HttpResponseRedirect(kembali)
        return redirect("master:item", item_id=item_info.id)

    barang = _lengkapi(
        list(Item.objects.filter(item_name=item_info.item_name).values(*KOLOM_NILAI)), hak
    )
    barang.sort(key=lambda b: kunci_alami(b["variant"]))
    from pos.models import TransactionDetail
    terjual = dict(TransactionDetail.objects.filter(item_name=item_info.item_name)
                   .values_list("variant").annotate(n=Count("sync_id")))
    for b in barang:
        b["terjual"] = terjual.get(b["variant"], 0)
    if not barang:
        messages.error(request, "Barang ini sudah tidak punya varian di tabel item.")
    kepala = barang[0] if barang else {}
    from master.layanan import titipan as svc_titipan
    from master.models import Pengaturan, SyaratTitipan
    pemilik = item_info.toko if svc_titipan.adalah_titipan(item_info.toko) else None
    riwayat_syarat = []
    if pemilik:
        kini = svc_titipan.syarat_kini([b["id"] for b in barang if b.get("id")])
        for b in barang:
            sy = kini.get(b.get("id"))
            b["pot_titipan"] = svc_titipan.persen_teks(sy.potongan_toko) if sy else ""
            b["maks_titipan"] = svc_titipan.persen_teks(sy.diskon_maks) if sy else ""
        for r in SyaratTitipan.objects.filter(varian__item_name=item_info.item_name).select_related("varian")[:40]:
            r.pot, r.maks = svc_titipan.persen_teks(r.potongan_toko), svc_titipan.persen_teks(r.diskon_maks)
            riwayat_syarat.append(r)
    milik_item = svc_titipan.saring_barang(Item.objects.all(), item_info.toko)
    return render(request, "master/_item_isi.html" if panel else "master/item.html", {
        "titipan": pemilik, "riwayat_syarat": riwayat_syarat, "hari_ini": timezone.localdate().isoformat(),
        "pembulatan": Pengaturan.ambil().pembulatan_diskon, "dp_bawaan": Pengaturan.ambil().dp_minimal_persen,
        "pilihan_satuan": _satuan_pilihan(), "satuan_kini": _satuan_kini(barang),
        "menu": "barang",
        "panel": panel,
        "kembali": request.GET.get("kembali", ""),
        "item_info": item_info,
        "barang": barang,
        "barang_aktif": [b for b in barang if b["aktif"]],
        "barang_nonaktif": [b for b in barang if not b["aktif"]],
        "boleh_pilih": bool({"ganti_nama", "ubah_info"} & hak),
        "kategori": kepala.get("category", ""),
        "brand": kepala.get("brand", ""),
        "kategori_campur": len({b["category"] for b in barang}) > 1,
        "brand_campur": len({b["brand"] for b in barang}) > 1,
        "baris_nota": layanan.jumlah_baris_nota(item_info.item_name),
        "stok_total": sum(b["in_stock"] or 0 for b in barang),
        "ada_terjual": any(b["terjual"] for b in barang),
        "daftar_kategori": sorted(set(milik_item.values_list("category", flat=True).distinct()), key=kunci_alami),
        "daftar_brand": sorted(set(milik_item.values_list("brand", flat=True).distinct()), key=kunci_alami),
        "daftar_rak": Rak.objects.select_related("tempat", "ruang"),
        "log_item": Log.objects.filter(item_name=item_info.item_name)[:15] if "lihat_log" in hak else [],
        "pemasok": pemasok.untuk_barang(item_info, hak) if pemasok.boleh_lihat(hak) else None,
        "daftar_supplier": Supplier.objects.filter(aktif=True) if pemasok.boleh_lihat(hak) else [],
    })


# ---------------------------------------------------------------------------
# Harga & Modal
# ---------------------------------------------------------------------------

PER_HALAMAN_HARGA = 100


@perlu("ubah_harga")
def harga(request):
    """Tabel harga per varian, untuk mengedit cepat dan mengubah massal."""
    hak = hak_pengguna(request.user)
    layanan.pastikan_info()
    qs = _saring_barang(request, hak)
    ada_filter = any(request.GET.get(k) for k in ("q", "kategori", "brand", "rak", "masalah", "aktif"))
    pratinjau = None
    param = None

    if request.method == "POST":
        try:
            param = layanan.baca_parameter_massal(request.POST, hak)
            if request.POST.get("aksi") == "terapkan":
                jumlah, batch = layanan.terapkan_massal(request.user, qs, param, hak=hak)
                pesan = f"{jumlah} harga diubah."
                messages.success(request, pesan)
                return redirect(request.get_full_path())
            rencana = layanan.rencana_massal(qs, param)
            pratinjau = {
                "jumlah": len(rencana),
                "terbalik": sum(1 for r in rencana if r["terbalik"]),
                "contoh": rencana[:200],
                "label": layanan.KOLOM_VARIAN[param["kolom"]][0],
                "rahasia": param["kolom"] == "cost_amount" and "lihat_modal" not in hak,
            }
        except Tolak as tolak:
            messages.error(request, str(tolak))

    halaman = halaman_alami(qs, KOLOM_NILAI, PER_HALAMAN_HARGA, request.GET.get("hal"), _cari(request))
    barang = _lengkapi(list(halaman.object_list), hak)   # urutan dari halaman_alami (nama cocok dulu)
    if "lihat_modal" in hak:
        # 24 Nov 2026: rincian modal dari pembelian terakhir (harga barang + ongkir & bongkar per satuan).
        from master.layanan.pembelian import rincian_modal
        rincian = rincian_modal({(b["item_name"], b["variant"]) for b in barang})
        for b in barang:
            b["rincian"] = rincian.get((b["item_name"], b["variant"]))
    return render(request, "master/harga.html", {
        "menu": "harga",
        "barang": barang,
        "halaman": halaman,
        "g": request.GET,
        "ada_filter": ada_filter,
        "qs_halaman": _qs_tanpa(request, "hal"),
        "pratinjau": pratinjau,
        "param": param or request.POST,
        "daftar_kategori": sorted(set(_milik(request).values_list("category", flat=True).distinct()), key=kunci_alami),
        "daftar_brand": sorted(set(_milik(request).values_list("brand", flat=True).distinct()), key=kunci_alami),
        "daftar_rak": Rak.objects.select_related("tempat", "ruang"),
        "daftar_masalah": masalah.aturan_untuk(hak),
        "kolom_massal": [(k, layanan.KOLOM_VARIAN[k][0]) for k in layanan.KOLOM_HARGA
                         if layanan.KOLOM_VARIAN[k][2] in hak],
        "cara_massal": layanan.CARA_MASSAL.items(),
        "daftar_bulat": layanan.BULAT,
    })


# ---------------------------------------------------------------------------
# Inventory: stok, riwayat stok, supplier
# ---------------------------------------------------------------------------


@perlu("lihat_stok")
def stok(request):
    hak = hak_pengguna(request.user)
    layanan.pastikan_info()
    qs = _saring_barang(request, hak)
    halaman = halaman_alami(qs, KOLOM_NILAI, PER_HALAMAN_HARGA, request.GET.get("hal"), _cari(request))
    barang = _lengkapi(list(halaman.object_list), hak)   # urutan dari halaman_alami (nama cocok dulu)
    semua = _milik(request)
    return render(request, "master/stok.html", {
        "menu": "stok",
        "barang": barang,
        "halaman": halaman,
        "g": request.GET,
        "qs_halaman": _qs_tanpa(request, "hal"),
        "jumlah_habis": semua.filter(in_stock__lte=0).count(),
        "jumlah_menipis": semua.filter(stock_alert__isnull=False, in_stock__lte=F("stock_alert"), in_stock__gt=0).count(),
        "daftar_kategori": sorted(set(_milik(request).values_list("category", flat=True).distinct()), key=kunci_alami),
        "daftar_brand": sorted(set(_milik(request).values_list("brand", flat=True).distinct()), key=kunci_alami),
        "daftar_rak": Rak.objects.select_related("tempat", "ruang"),
        "daftar_jenis": layanan.JENIS_MUTASI.items(),
        "pilihan_lokasi": svc_lokasi.pilihan() if Lokasi.objects.filter(jenis="gudang", aktif=True).exists() else [],
    })


@require_POST
@perlu("ubah_stok")
def stok_ubah(request):
    hak = hak_pengguna(request.user)
    try:
        data = json.loads(request.body.decode("utf-8"))
        info = VarianInfo.objects.get(pk=int(data["id"]))
    except (ValueError, KeyError, TypeError, VarianInfo.DoesNotExist):
        return JsonResponse({"ok": False, "pesan": "Permintaan tidak dikenali."}, status=400)
    from master.layanan import satuan as svc_satuan
    k = info.kelipatan if info.satuan and info.kelipatan > 1 else 1
    if k > 1 and str(data.get("nilai") or "").strip():
        # Hitungan/penyesuaian diketik per satuan (12,5 m) -> jumlah tersimpan (125).
        hasil = svc_satuan.baca_jumlah(data.get("nilai"), k)
        if hasil is None:
            return JsonResponse({"ok": False, "pesan": "Jumlah harus kelipatan "
                                 + svc_satuan.format_jumlah(1, info.satuan, k) + ", misalnya 12,5."}, status=400)
        data["nilai"] = str(hasil)
    try:
        if data.get("lokasi"):
            # Hitungan di satu lokasi: yang diterapkan selisih terhadap stok sistem di lokasi itu.
            from master.layanan import lokasi as svc_lokasi
            lokasi = svc_lokasi.baca(data["lokasi"])
            hitung = layanan.baca_angka(data.get("nilai"), boleh_kosong=False)
            if hitung < 0:
                raise Tolak("Hitungan tidak boleh minus.")
            beda = hitung - svc_lokasi.stok_di(info, lokasi)
            if beda == 0:
                stok_baru = Item.objects.filter(item_name=info.item_name, variant=info.variant).values_list(
                    "in_stock", flat=True).first()
                return JsonResponse({"ok": True, "stok": stok_baru, "selisih": 0,
                                     **_teks_stok(stok_baru, 0, info, k)})
            stok_baru, selisih = layanan.sesuaikan_stok(
                request.user, info, cara="tambah" if beda > 0 else "kurang", angka=abs(beda),
                jenis=data.get("jenis"), catatan=data.get("catatan") or "", hak=hak, lokasi=lokasi)
        else:
            stok_baru, selisih = layanan.sesuaikan_stok(
                request.user, info, cara=data.get("cara") or "tetapkan", angka=data.get("nilai"),
                jenis=data.get("jenis"), catatan=data.get("catatan") or "", hak=hak,
            )
    except Tolak as tolak:
        return JsonResponse({"ok": False, "pesan": str(tolak)}, status=400)
    return JsonResponse({"ok": True, "stok": stok_baru, "selisih": selisih, **_teks_stok(stok_baru, selisih, info, k)})


def _teks_stok(stok, selisih, info, k):
    """Teks stok per satuan untuk halaman Stok (barang meteran/kiloan)."""
    if k <= 1:
        return {}
    from master.layanan import satuan as svc_satuan
    return {"stok_teks": svc_satuan.format_jumlah(stok, info.satuan, k),
            "selisih_teks": svc_satuan.format_jumlah(selisih, info.satuan, k)}


@perlu("lihat_stok")
def stok_riwayat(request):
    """Riwayat stok: perubahan lewat master (MutasiStok) digabung dengan
    penjualan kasir (pos.MutasiKasir), diurutkan menurut waktu."""
    from django.db.models import CharField, IntegerField, Subquery, Value
    from django.db.models.functions import Cast, Coalesce, Concat
    from pos.models import MutasiKasir, Worker

    g = request.GET
    cari = layanan.rapikan_teks(g.get("q"))
    jenis = g.get("jenis") or ""
    pengguna = g.get("pengguna") or ""
    teks = CharField()
    angka = IntegerField()

    def kolom(qs, **isi):
        # Semua kolom dibuat sebagai anotasi dengan urutan yang sama di kedua
        # sisi, supaya UNION tidak menukar kolom.
        urutan = ("r_waktu", "r_oleh", "r_barang", "r_varian", "r_jenis", "r_lokasi",
                  "r_sebelum", "r_jumlah", "r_sesudah", "r_catatan")
        return qs.order_by().annotate(**{k: isi[k] for k in urutan}).values(*urutan)

    master = MutasiStok.objects.all()
    kasir = MutasiKasir.objects.all()
    if cari:
        master = master.filter(Q(item_name__icontains=cari) | Q(variant__icontains=cari) | Q(catatan__icontains=cari))
        kasir = kasir.filter(Q(item_name__icontains=cari) | Q(variant__icontains=cari)
                             | Q(transaction_id__icontains=cari))
    if pengguna:
        master = master.filter(nama_pengguna=pengguna)
        kasir = kasir.filter(worker_id__in=Worker.objects.filter(name=pengguna).values("id"))
    if jenis and jenis != "jual_kasir":
        master = master.filter(jenis=jenis)
    master = kolom(
        master, r_waktu=F("waktu"), r_oleh=F("nama_pengguna"), r_barang=F("item_name"), r_varian=F("variant"),
        r_jenis=F("jenis"), r_lokasi=Cast(F("lokasi__nama"), teks), r_sebelum=F("stok_sebelum"),
        r_jumlah=F("jumlah"), r_sesudah=F("stok_sesudah"), r_catatan=F("catatan"))
    kasir = kolom(
        kasir, r_waktu=F("waktu"),
        r_oleh=Subquery(Worker.objects.filter(id=OuterRef("worker_id")).values("name")[:1], output_field=teks),
        r_barang=F("item_name"), r_varian=F("variant"), r_jenis=Value("jual_kasir", output_field=teks),
        r_lokasi=Value(None, output_field=teks), r_sebelum=Cast(F("stok_sebelum"), angka),
        r_jumlah=Cast(F("jumlah"), angka), r_sesudah=Cast(F("stok_sesudah"), angka),
        r_catatan=Concat(Value("Nota "), Coalesce(F("transaction_id"), Value("")), output_field=teks))
    if jenis == "jual_kasir":
        qs = kasir.order_by("-r_waktu")
    elif jenis:
        qs = master.order_by("-r_waktu")
    else:
        qs = master.union(kasir, all=True).order_by("-r_waktu")
    halaman = Paginator(qs, 100).get_page(g.get("hal"))
    label = dict(MutasiStok.JENIS) | {"jual_kasir": "Penjualan kasir"}
    halaman.object_list = [{
        "waktu": m["r_waktu"], "nama_pengguna": m["r_oleh"] or "", "item_name": m["r_barang"],
        "variant": m["r_varian"], "label": label.get(m["r_jenis"], m["r_jenis"]), "lokasi_nama": m["r_lokasi"],
        "stok_sebelum": m["r_sebelum"], "jumlah": m["r_jumlah"], "stok_sesudah": m["r_sesudah"],
        "catatan": m["r_catatan"],
    } for m in halaman.object_list]
    nama = set(MutasiStok.objects.values_list("nama_pengguna", flat=True)) | set(Worker.objects.values_list("name", flat=True))
    return render(request, "master/stok_riwayat.html", {
        "menu": "stok_riwayat", "halaman": halaman, "g": g,
        "qs_halaman": _qs_tanpa(request, "hal"),
        "daftar_jenis": [("jual_kasir", "Penjualan kasir"), *MutasiStok.JENIS],
        "daftar_pengguna": sorted(n for n in nama if n),
    })


@perlu("lihat_stok")
def pergerakan(request):
    """Laporan pergerakan stok (masuk, keluar, penyesuaian) dan barang yang tidak laku."""
    from master.layanan import laporan as svc_laporan, pergerakan as svc
    g = request.GET.copy()
    if not g.get("periode"):
        g["periode"] = "bulan"
    periode = svc_laporan.baca_periode(g)
    mulai, selesai = svc_laporan.rentang(periode["awal"], periode["akhir"])
    kelompok, per_kategori, laporan, total = svc.ringkasan(mulai, selesai)
    try:
        hari = int(request.GET.get("hari") or 60)
    except ValueError:
        hari = 60
    hari = hari if hari in (30, 60, 90, 180) else 60
    lihat_modal = "lihat_modal" in hak_pengguna(request.user)
    lambat, jumlah_lambat, nilai_lambat = svc.tidak_laku(hari, lihat_modal=lihat_modal)
    return render(request, "master/pergerakan.html", {
        "menu": "pergerakan", "periode": periode, "kelompok": kelompok, "per_kategori": per_kategori,
        "laporan": laporan, "total": total, "baris": {b["kunci"]: b for b in laporan},
        "hari": hari, "pilihan_hari": [30, 60, 90, 180], "lambat": lambat, "jumlah_lambat": jumlah_lambat, "nilai_lambat": nilai_lambat,
        "lihat_modal": lihat_modal,
    })


@perlu("kelola_supplier")
def supplier(request):
    if request.method == "POST":
        aksi = request.POST.get("aksi")
        nama = layanan.rapikan_teks(request.POST.get("nama"))
        data = {
            "kontak": layanan.rapikan_teks(request.POST.get("kontak")),
            "telepon": layanan.rapikan_teks(request.POST.get("telepon")),
            "alamat": layanan.rapikan_teks(request.POST.get("alamat")),
            "pkp": request.POST.get("pkp") == "1",
            "npwp": layanan.rapikan_teks(request.POST.get("npwp")),
            "catatan": layanan.rapikan_teks(request.POST.get("catatan")),
            "lunasi_dulu": request.POST.get("lunasi_dulu") == "1",
        }
        try:
            data["alias"] = svc_supplier.rapikan_alias(request.POST.get("alias"), nama)
            # 15 Des 2026: tempo bawaan (hari) kalau nota supplier tidak menulis jatuh tempo.
            tempo = (request.POST.get("tempo_bawaan") or "").strip()
            if tempo and (not tempo.isdigit() or not 1 <= int(tempo) <= 365):
                raise Tolak("Tempo bawaan diisi jumlah hari, 1 sampai 365 (kosongkan kalau tidak ada).")
            data["tempo_bawaan"] = int(tempo) if tempo else None
            if aksi == "tambah":
                if not nama:
                    raise Tolak("Nama supplier wajib diisi.")
                if Supplier.objects.filter(nama__iexact=nama).exists():
                    raise Tolak("Supplier dengan nama itu sudah ada.")
                svc_supplier.cek_bentrok(nama, data["alias"])
                baru = Supplier.objects.create(nama=nama, **data)
                layanan.catat(request.user, aksi="tambah", objek="supplier", kolom="supplier", baru=nama)
                # 3 Des 2026: dari halaman pesanan lewat fetch -> halaman tidak ditinggal, isian tidak hilang.
                if request.headers.get("X-Panel"):
                    return JsonResponse({"ok": True, "id": baru.pk, "nama": baru.nama_lengkap + (" · PKP" if baru.pkp else ""),
                                         "pesan": f"Supplier {nama} ditambahkan."})
                messages.success(request, f"Supplier {nama} ditambahkan.")
                # 30 Nov 2026: ditambah dari Pesanan baru -> kembali ke sana dengan supplier itu terpilih.
                if request.POST.get("kembali") == "pembelian_baru":
                    return redirect(f"{reverse('master:pembelian_baru')}?supplier={baru.pk}")
                if request.POST.get("lanjut") == "1":
                    return redirect(f"{reverse('master:supplier')}?tambah=laci-supplier")
            else:
                objek = get_object_or_404(Supplier, pk=request.POST.get("id"))
                if aksi == "simpan":
                    if not nama:
                        raise Tolak("Nama supplier wajib diisi.")
                    if Supplier.objects.filter(nama__iexact=nama).exclude(pk=objek.pk).exists():
                        raise Tolak("Supplier dengan nama itu sudah ada.")
                    svc_supplier.cek_bentrok(nama, data["alias"], kecuali=objek)
                    lama = objek.nama
                    objek.nama = nama
                    for k, v in data.items():
                        setattr(objek, k, v)
                    objek.save()
                    layanan.catat(request.user, objek="supplier", kolom="supplier", lama=lama, baru=nama)
                    messages.success(request, f"Supplier {nama} tersimpan.")
                elif aksi == "aktif":
                    objek.aktif = not objek.aktif
                    objek.save(update_fields=["aktif"])
                    layanan.catat(request.user, objek="supplier", kolom="aktif",
                                  baru=f"{objek.nama}: {'aktif' if objek.aktif else 'nonaktif'}")
                    messages.success(request, f"{objek.nama} sekarang {'aktif' if objek.aktif else 'nonaktif'}.")
        except Tolak as tolak:
            if request.headers.get("X-Panel"):
                return JsonResponse({"ok": False, "pesan": str(tolak)})
            messages.error(request, str(tolak))
            if request.POST.get("kembali") == "pembelian_baru":
                return redirect(f"{reverse('master:pembelian_baru')}?tambah=laci-supplier")
        return redirect("master:supplier")
    buka = request.GET.get("buka")
    daftar = Supplier.objects.all()
    cari = layanan.rapikan_teks(request.GET.get("q"))
    if cari:
        daftar = daftar.filter(svc_supplier.q_cari(cari) | Q(kontak__icontains=cari) | Q(telepon__icontains=cari))
    return render(request, "master/supplier.html", {
        "menu": "supplier", "daftar": daftar, "cari": cari, "jumlah_semua": Supplier.objects.count(),
        "dibuka": Supplier.objects.filter(pk=buka).first() if buka and buka.isdigit() else None,
    })


# ---------------------------------------------------------------------------
# Kategori dan brand
# ---------------------------------------------------------------------------


@perlu()
def kelompok(request, kolom):
    hak = hak_pengguna(request.user)
    judul = "Kategori" if kolom == "category" else "Brand"
    param = "kategori" if kolom == "category" else "brand"
    if request.method == "POST":
        try:
            if request.POST.get("aksi") == "gabung":
                n, jumlah = layanan.gabung_kelompok(
                    request.user, kolom, request.POST.getlist("lama"), request.POST.get("baru", ""), hak=hak,
                    qs=_milik(request),
                )
                messages.success(request, f"{n} {judul.lower()} digabung ke {layanan.rapikan_teks(request.POST.get('baru'))} ({jumlah} varian).")
            else:
                jumlah = layanan.ganti_nama_kelompok(
                    request.user, kolom, request.POST.get("lama", ""), request.POST.get("baru", ""), hak=hak,
                    qs=_milik(request),
                )
                messages.success(request, f"{judul} diganti di {jumlah} varian.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect(request.get_full_path())

    baris = list(
        _milik(request).values(kolom)
        .annotate(varian=Count("item_name"), item=Count("item_name", distinct=True))
        .order_by(kolom)
    )
    cari = layanan.rapikan_teks(request.GET.get("q")).lower()
    daftar = [
        {"nama": b[kolom] or "", "varian": b["varian"], "item": b["item"],
         "tautan": reverse("master:barang") + "?" + urlencode({param: b[kolom] or ""})}
        for b in baris
        if not cari or cari in (b[kolom] or "").lower()
    ]
    daftar.sort(key=lambda d: kunci_alami(d["nama"]))
    # Kemungkinan dobel: nama yang sama kalau huruf besar-kecil, spasi, dan tanda baca diabaikan.
    grup = {}
    for b in baris:
        if b[kolom]:
            grup.setdefault(layanan.kunci_kembar(b[kolom]), []).append(
                {"nama": b[kolom], "varian": b["varian"], "item": b["item"]})
    kembar = [sorted(g, key=lambda d: -d["varian"]) for g in grup.values() if len(g) > 1]
    kembar.sort(key=lambda g: kunci_alami(g[0]["nama"]))
    return render(request, "master/kelompok.html", {
        "menu": param, "judul": judul, "daftar": daftar, "cari": request.GET.get("q", ""), "kembar": kembar,
        "semua_nama": [b[kolom] for b in baris if b[kolom]],
    })


# ---------------------------------------------------------------------------
# Rak
# ---------------------------------------------------------------------------


def _sel_gambar(rs, n_baris, n_kolom):
    """Letak tiap kotak di gambar tampak depan (CSS grid): baris teratas di atas, kolom 1 = kolom grid 2.
    Kotak gabungan memakai span; sel yang tidak ditempati kotak mana pun digambar kosong."""
    from master.layanan.rak import _sel
    tertutup, hasil = set(), []
    for r in rs:
        b, k = r.baris or 1, r.kolom or 1
        tertutup.update(_sel(r))
        hasil.append({"r": r, "baris_css": n_baris - (b + r.tinggi - 1) + 1, "kolom_css": k + 1,
                      "tinggi": r.tinggi, "lebar": r.lebar, "gabung": r.tinggi > 1 or r.lebar > 1})
    kosong = [{"r": None, "baris_css": n_baris - b + 1, "kolom_css": k + 1, "tinggi": 1, "lebar": 1}
              for b in range(1, n_baris + 1) for k in range(1, n_kolom + 1) if (b, k) not in tertutup]
    label = [{"teks": f"B{b}", "baris_css": n_baris - b + 1} for b in range(1, n_baris + 1)]
    return {"kotak": hasil + kosong, "label": label}


def _rak_lanjut(lokasi, post, jenis):
    """Ctrl+Enter di panel Tambah rak/area: kembali dengan panel terbuka, ruangan/PIC/jenis tetap (17 Nov 2026)."""
    from urllib.parse import urlencode
    isi = {"isi_jenis_tambah": jenis, "isi_ruang": post.get("ruang") or "", "isi_pic": post.get("pic") or "",
           "isi_baris": post.get("baris") or "", "isi_kolom": post.get("kolom") or ""}
    return f"{reverse('master:rak')}?lokasi={lokasi}&tambah=laci-tambah&" + urlencode({k: v for k, v in isi.items() if v})


def _kelompok_rak(daftar):
    """Rak baris x kolom dikelompokkan per rak induk (A-1-1 .. A-6-4 = rak A); rak tunggal tetap sendiri.

    Hasil: [{"grup": "A", "rak": [...], "nama", "tempat_id", "pic_id", "langsung", "jumlah", "kotak"} | {"grup": None, "rak": [r]}].
    "kotak" = baris dari atas ke bawah, tiap baris daftar kolom (None kalau kotak itu tidak ada) untuk gambar rak.
    """
    urut, per = [], {}
    for i, r in enumerate(daftar, 1):
        r.no = i
        if not r.induk:
            urut.append({"grup": None, "rak": [r]})
        elif r.induk in per:
            per[r.induk]["rak"].append(r)
        else:
            per[r.induk] = {"grup": r.induk, "rak": [r]}
            urut.append(per[r.induk])
    for e in urut:
        rs = e["rak"]
        if e["grup"]:
            sama = lambda f: len({f(r) for r in rs}) == 1
            n_baris = max((r.baris or 1) + r.tinggi - 1 for r in rs)
            n_kolom = max((r.kolom or 1) + r.lebar - 1 for r in rs)
            posisi = {(r.baris or 1, r.kolom or 1): r for r in rs}
            e.update(nama=rs[0].nama if sama(lambda r: r.nama) else "",
                     tempat_id=rs[0].tempat_id if sama(lambda r: r.tempat_id) else "__tetap",
                     pic_id=rs[0].pic_id if sama(lambda r: r.pic_id) else "__tetap",
                     ruang_id=rs[0].ruang_id if sama(lambda r: r.ruang_id) else "__tetap",
                     langsung=all(r.langsung for r in rs), langsung_campur=not sama(lambda r: r.langsung),
                     jumlah=sum(r.jumlah for r in rs), kode=[r.kode for r in rs],
                     n_baris=n_baris, n_kolom=n_kolom, n_kotak=len(rs),
                     sel=_sel_gambar(rs, n_baris, n_kolom))
    return urut


def _tab_grup(tab):
    """Pilihan lokasi di halaman Rak dikelompokkan sama seperti Gudang & lokasi (21 Des 2026)."""
    from master.layanan.lokasi import kelompok_lokasi
    grup = kelompok_lokasi([{**t, "unit": 0} for t in tab if t["lokasi"]])
    tanpa = [t for t in tab if not t["lokasi"]]
    return grup + ([{"nama": "Tanpa lokasi", "baris": tanpa}] if tanpa else [])


@perlu()
def rak(request):
    hak = hak_pengguna(request.user)
    if request.method == "POST":
        if "kelola_rak" not in hak:
            messages.error(request, "Akun ini tidak boleh mengelola rak.")
            return redirect(request.get_full_path())
        aksi = request.POST.get("aksi")
        kode = layanan.rapikan_teks(request.POST.get("kode"))
        if aksi == "simpan":
            nama = layanan.rapikan_teks(request.POST.get("nama"))
            if not kode or not nama:
                messages.error(request, "Kode dan nama rak wajib diisi.")
            elif len(kode) > 20:
                messages.error(request, "Kode rak maksimal 20 karakter.")
            elif request.POST.get("baru") == "1" and (Rak.objects.filter(kode__iexact=kode).exists()
                                                      or Rak.objects.filter(induk__iexact=kode).exists()):
                # Panel Tambah: jangan menimpa rak yang sudah ada diam-diam (17 Nov 2026).
                messages.error(request, f"Kode {kode} sudah dipakai rak lain. Pilih kode lain.")
            else:
                from master.layanan.pembelian import penerima_boleh
                from master.models import Lokasi
                tempat = Lokasi.objects.filter(pk=request.POST.get("tempat") or 0).first()
                pic = {u.pk: u for u in penerima_boleh()}.get(int(request.POST.get("pic") or 0)
                                                               if (request.POST.get("pic") or "").isdigit() else 0)
                ubah_lain = {"ruang": svc_rak.ruang_untuk(tempat, request.POST.get("ruang"))}
                if "kode_karyawan" in request.POST:
                    try:
                        ubah_lain["kode_karyawan"] = svc_rak.cek_kode_karyawan(
                            request.POST.get("kode_karyawan"), tempat.pk if tempat else None, [kode])
                    except Tolak as tolak:
                        messages.error(request, str(tolak))
                        return redirect(f"{reverse('master:rak')}?lokasi={tempat.pk if tempat else 'tanpa'}&buka={kode}")
                if request.POST.get("jenis") in dict(Rak.JENIS):
                    ubah_lain["jenis"] = request.POST.get("jenis")
                _, dibuat = Rak.objects.update_or_create(kode=kode, defaults={**ubah_lain,
                    "nama": nama, "tempat": tempat, "pic": pic, "langsung": request.POST.get("langsung") == "1",
                    "lokasi": layanan.rapikan_teks(request.POST.get("lokasi")),
                    "keterangan": layanan.rapikan_teks(request.POST.get("keterangan")),
                })
                layanan.catat(request.user, aksi="tambah" if dibuat else "ubah", objek="rak",
                              kolom="rak", baru=f"{kode} - {nama}")
                messages.success(request, f"Rak {kode} tersimpan.")
        elif aksi in ("grid", "bertingkat"):
            # Rak baris x kolom sekaligus (14 Nov 2026; menggantikan "bertingkat" 13 Nov, yang = 1 kolom).
            from master.layanan.pembelian import penerima_boleh
            from master.models import Lokasi
            angka = lambda n, bawaan=0: int(request.POST.get(n)) if str(request.POST.get(n) or "").isdigit() else bawaan
            tempat = Lokasi.objects.filter(pk=request.POST.get("tempat") or 0).first()
            pic = {u.pk: u for u in penerima_boleh()}.get(angka("pic"))
            ruang = svc_rak.ruang_untuk(tempat, request.POST.get("ruang"))
            try:
                baru, ada = svc_rak.buat(request.user, induk=kode, nama=request.POST.get("nama"),
                                         baris=angka("baris") or angka("tingkat"), kolom=angka("kolom", 1),
                                         tempat=tempat, pic=pic, langsung=request.POST.get("langsung") == "1")
            except Tolak as tolak:
                messages.error(request, str(tolak))
                return redirect(request.get_full_path())
            induk = svc_rak.kode_induk(kode)
            if ruang is not None:
                Rak.objects.filter(induk=induk, tempat=tempat).update(ruang=ruang)
            if baru:
                messages.success(request, f"Rak {induk}: {len(baru)} kotak dibuat ({baru[0].kode} sampai {baru[-1].kode})."
                                 + (f" {ada} kotak sudah ada, dilewati." if ada else ""))
            else:
                messages.info(request, f"Semua kotak rak {induk} sudah ada.")
            if request.POST.get("lanjut") == "1":
                return redirect(_rak_lanjut(tempat.pk if tempat else "tanpa", request.POST, "grid"))
            return redirect(f"{reverse('master:rak')}?lokasi={tempat.pk if tempat else 'tanpa'}&buka={induk}")
        elif aksi == "ukuran":
            # Ubah ukuran rak yang sudah ada (14 Nov 2026): tambah/kurangi baris dan kolom.
            angka = lambda n: int(request.POST.get(n)) if str(request.POST.get(n) or "").isdigit() else 0
            try:
                h = svc_rak.ubah_ukuran(request.user, induk=kode, baris=angka("baris"), kolom=angka("kolom"), kurangi=True)
            except Tolak as tolak:
                messages.error(request, str(tolak))
            else:
                bagian = [f"{len(h['dibuat'])} kotak baru" if h["dibuat"] else "",
                          f"{len(h['diganti'])} kode diganti (mis. {h['diganti'][0][0]} jadi {h['diganti'][0][1]}; barangnya ikut)"
                          if h["diganti"] else "",
                          f"{len(h['dihapus'])} kotak kosong dihapus" if h["dihapus"] else ""]
                messages.success(request, f"Rak {kode}: " + (", ".join(b for b in bagian if b) or "ukurannya sudah sama") + ".")
            return redirect(f"{reverse('master:rak')}?lokasi={request.GET.get('lokasi', '')}&buka={kode}")
        elif aksi == "ganti_kode":
            # Kode rak salah ketik (15 Nov 2026): kotak, barang, hitungan, dan denah ikut ke kode baru.
            try:
                peta = svc_rak.ganti_kode(request.user, kode, request.POST.get("baru"))
            except Tolak as tolak:
                messages.error(request, str(tolak))
                return redirect(f"{reverse('master:rak')}?lokasi={request.GET.get('lokasi', '')}")
            r = Rak.objects.filter(kode=peta[0][1]).first()
            baru = r.induk or r.kode
            rinci = f": {len(peta)} kotak (mis. {peta[0][0]} jadi {peta[0][1]})" if r.induk else ""
            messages.success(request, f"Kode {kode} diganti jadi {baru}{rinci}. Barang, hitungan, dan denahnya ikut.")
            return redirect(f"{reverse('master:rak')}?lokasi={r.tempat_id or 'tanpa'}&buka={r.induk or r.kode}")
        elif aksi in ("gabung", "pisah"):
            try:
                if aksi == "gabung":
                    jangkar = svc_rak.gabung(request.user, request.POST.getlist("kotak"))
                    messages.success(request, f"Kotak digabung jadi {jangkar}.")
                else:
                    n = svc_rak.pisah(request.user, request.POST.get("kotak"))
                    messages.success(request, f"Kotak dipisah lagi jadi {n} kotak.")
            except Tolak as tolak:
                messages.error(request, str(tolak))
            return redirect(f"{reverse('master:rak')}?lokasi={request.GET.get('lokasi', '')}&buka={kode}")
        elif aksi == "simpan_grup":
            # Satu rak bertingkat sekaligus: nama/lokasi/PIC/langsung untuk semua tingkatnya.
            from master.layanan.pembelian import penerima_boleh
            from master.models import Lokasi
            kode_grup = request.POST.getlist("kode_grup")
            ubah = {}
            if request.POST.get("langsung") in ("0", "1"):
                ubah["langsung"] = request.POST.get("langsung") == "1"
            nama = layanan.rapikan_teks(request.POST.get("nama"))
            if nama:
                ubah["nama"] = nama
            if request.POST.get("tempat") != "__tetap":
                ubah["tempat"] = Lokasi.objects.filter(pk=request.POST.get("tempat") or 0).first()
            if request.POST.get("pic") != "__tetap":
                ubah["pic"] = {u.pk: u for u in penerima_boleh()}.get(
                    int(request.POST.get("pic") or 0) if (request.POST.get("pic") or "").isdigit() else 0)
            if request.POST.get("ruang") != "__tetap" and "ruang" in request.POST:
                contoh = Rak.objects.filter(kode__in=kode_grup).select_related("tempat").first()
                tempat_baru = ubah.get("tempat", contoh.tempat if contoh else None)
                ubah["ruang"] = svc_rak.ruang_untuk(tempat_baru, request.POST.get("ruang"))
            elif "tempat" in ubah:
                ubah["ruang"] = None          # pindah lokasi: ruangan lama tidak berlaku
            if "kode_karyawan" in request.POST and kode_grup:
                contoh = Rak.objects.filter(kode__in=kode_grup).first()
                tempat_id = ubah["tempat"].pk if ubah.get("tempat") else (None if "tempat" in ubah else contoh.tempat_id)
                try:
                    ubah["kode_karyawan"] = svc_rak.cek_kode_karyawan(request.POST.get("kode_karyawan"), tempat_id, kode_grup)
                except Tolak as tolak:
                    messages.error(request, str(tolak))
                    return redirect(f"{reverse('master:rak')}?lokasi={request.GET.get('lokasi', '')}&buka={kode}")
            n = Rak.objects.filter(kode__in=kode_grup).update(**ubah) if kode_grup else 0
            layanan.catat(request.user, aksi="ubah", objek="rak", kolom="rak",
                          baru=f"{kode} ({n} tingkat): " + ", ".join(sorted(ubah)))
            messages.success(request, f"{n} rak {kode} tersimpan.")
            if "tempat" in ubah:
                t = ubah["tempat"]
                return redirect(f"{reverse('master:rak')}?lokasi={t.pk if t else 'tanpa'}&buka={kode}")
            return redirect(f"{reverse('master:rak')}?lokasi={request.GET.get('lokasi', '')}&buka={kode}")
        elif aksi == "sudah_cek":
            # Rak buatan PIC (21 Des 2026) sudah dilihat pemilik: tanda "baru" hilang.
            n = Rak.objects.filter(Q(induk=kode) | Q(kode=kode)).update(dari_pic=False)
            if n:
                layanan.catat(request.user, aksi="ubah", objek="rak", kolom="rak", baru=f"{kode}: sudah dicek")
            return redirect(f"{reverse('master:rak')}?lokasi={request.GET.get('lokasi', '')}&buka={kode}")
        elif aksi in ("ruang_tambah", "ruang_ubah", "ruang_hapus", "ruang_geser"):
            from master.models import Lokasi, Ruang
            try:
                if aksi == "ruang_tambah":
                    r = svc_rak.tambah_ruang(request.user, Lokasi.objects.filter(pk=request.POST.get("tempat") or 0).first(),
                                             request.POST.get("nama"))
                    messages.success(request, f"Ruangan {r.nama} ditambahkan. Pilih ruangannya di tiap rak.")
                else:
                    r = get_object_or_404(Ruang, pk=request.POST.get("id") or 0)
                    if aksi == "ruang_geser":
                        svc_rak.geser_ruang(request.user, r, request.POST.get("arah"))
                    elif aksi == "ruang_ubah":
                        svc_rak.ubah_ruang(request.user, r, request.POST.get("nama"))
                        if "pic" in request.POST:
                            svc_rak.pic_ruang(request.user, r, request.POST.get("pic"))
                        messages.success(request, "Ruangan tersimpan.")
                    else:
                        n = svc_rak.hapus_ruang(request.user, r)
                        messages.success(request, f"Ruangan dihapus. {n} rak jadi tanpa ruangan (raknya tidak terhapus).")
            except Tolak as tolak:
                messages.error(request, str(tolak))
        elif aksi == "langsung_lokasi":
            # Semua rak di satu lokasi sekaligus (mis. semua rak Toko = display, tidak disiapkan).
            nilai = request.POST.get("nilai") == "1"
            n = Rak.objects.filter(tempat_id=request.POST.get("tempat") or 0).update(langsung=nilai)
            layanan.catat(request.user, objek="rak", kolom="langsung", baru=f"{n} rak lokasi #{request.POST.get('tempat')}: {'langsung' if nilai else 'disiapkan'}")
            messages.success(request, f"{n} rak diubah.")
        elif aksi == "hapus":
            objek = Rak.objects.filter(kode=kode).first()
            if objek and objek.varian.exists():
                messages.error(request, f"Rak {kode} masih dipakai {objek.varian.count()} varian.")
            elif objek:
                objek.delete()
                layanan.catat(request.user, aksi="hapus", objek="rak", kolom="rak", lama=kode)
                messages.success(request, f"Rak {kode} dihapus.")
        if aksi == "simpan" and kode:
            # Rak dipindah ke lokasi lain: ikut pindah ke tab lokasi itu supaya kelihatan tersimpan.
            r = Rak.objects.filter(kode=kode).first()
            if r is not None:
                if request.POST.get("lanjut") == "1" and request.POST.get("baru") == "1":
                    return redirect(_rak_lanjut(r.tempat_id or "tanpa", request.POST, r.jenis))
                return redirect(f"{reverse('master:rak')}?lokasi={r.tempat_id or 'tanpa'}&buka={r.induk or r.kode}")
        return redirect(request.get_full_path())

    from master.models import Lokasi
    from master.layanan.pembelian import penerima_boleh
    # Per lokasi (13 Nov 2026): satu tabel panjang berisi semua rak terlalu panjang; tampil satu lokasi sekaligus.
    semua = Rak.objects.select_related("tempat__pic", "pic").annotate(jumlah=Count("varian", filter=Q(varian__sampah__isnull=True)))
    per_lokasi = dict(Rak.objects.values_list("tempat_id").annotate(n=Count("kode")).values_list("tempat_id", "n"))
    daftar_lokasi = list(Lokasi.objects.filter(aktif=True))
    tab = [{"kunci": str(l.id), "lokasi": l, "nama": l.nama, "n": per_lokasi.get(l.id, 0)} for l in daftar_lokasi]
    if per_lokasi.get(None):
        tab.append({"kunci": "tanpa", "lokasi": None, "nama": "Tanpa lokasi", "n": per_lokasi[None]})
    kunci_ada = {t["kunci"] for t in tab}
    pilih = request.GET.get("lokasi") or ""
    if pilih not in kunci_ada:
        pilih = next((t["kunci"] for t in tab if t["n"]), tab[0]["kunci"] if tab else "")
    aktif = next((t for t in tab if t["kunci"] == pilih), None)
    if aktif is None:
        daftar = semua.none()
    elif aktif["lokasi"] is None:
        daftar = semua.filter(tempat__isnull=True)
    else:
        daftar = semua.filter(tempat=aktif["lokasi"])
    from master.models import Ruang
    daftar_ruang = list(Ruang.objects.filter(lokasi=aktif["lokasi"]).select_related("pic")) if aktif and aktif["lokasi"] else []
    entri = _kelompok_rak(sorted(daftar.select_related("ruang__pic"), key=svc_rak.urut))
    # Dikelompokkan per ruangan (urutan ruangan), "Tanpa ruangan" paling akhir.
    bagian = [{"ruang": ru, "entri": [e for e in entri if e["rak"][0].ruang_id == ru.id]} for ru in daftar_ruang]
    tanpa = [e for e in entri if not e["rak"][0].ruang_id or e["rak"][0].ruang_id not in {ru.id for ru in daftar_ruang}]
    if tanpa:
        bagian.append({"ruang": None, "entri": tanpa})
    for e in entri:
        # Kunci panel kanan (16 Nov 2026): rak berkotak = kode induk, rak tunggal/area = kodenya.
        e["kunci"] = e["grup"] or e["rak"][0].kode
        e["pendek"] = svc_rak.pendek_dasar(e["rak"][0])          # yang dilihat karyawan (17 Nov 2026)
        e["kode_karyawan"] = e["rak"][0].kode_karyawan
        # PIC kalau rak tidak diisi (21 Des 2026): ruangan dulu, lalu lokasi.
        r0, nm = e["rak"][0], lambda u: u.first_name or u.username
        e["ikut"] = (f"ruangan ({nm(r0.ruang.pic)})" if r0.ruang and r0.ruang.pic else
                     f"lokasi ({nm(r0.tempat.pic)})" if r0.tempat and r0.tempat.pic else "ruangan/lokasi")
        if e["grup"]:
            e["campur"] = [n for n, k in (("nama", not e["nama"]), ("ruangan", e["ruang_id"] == "__tetap"),
                                          ("PIC", e["pic_id"] == "__tetap"), ("langsung", e["langsung_campur"])) if k]
    from master.layanan import denah as svc_denah
    denah = svc_denah.data_halaman(daftar_ruang, [r for e in entri for r in e["rak"]]) if daftar_ruang else None
    return render(request, "master/rak.html", {
        "bagian": bagian, "daftar_ruang": daftar_ruang, "denah": denah,
        "menu": "rak", "daftar": entri, "daftar_lokasi": daftar_lokasi, "daftar_pic": penerima_boleh(),
        "tanpa_rak": VarianInfo.objects.filter(rak__isnull=True, sampah__isnull=True).count(),
        "tab": tab, "tab_grup": _tab_grup(tab), "aktif": aktif, "total_rak": sum(per_lokasi.values()),
        "ruang_terisi": {bg["ruang"].id for bg in bagian if bg["ruang"]}, "jenis_pilihan": Rak.JENIS,
    })


# ---------------------------------------------------------------------------
# Impor Excel
# ---------------------------------------------------------------------------


@perlu("impor")
def impor(request):
    hak = hak_pengguna(request.user)
    if request.method == "POST":
        berkas = request.FILES.get("berkas")
        if not berkas:
            messages.error(request, "Pilih berkas Excel dulu.")
            return redirect("master:impor")
        from master.models import Toko
        tujuan = Toko.objects.filter(pk=request.POST.get("toko") if str(request.POST.get("toko")).isdigit() else 0,
                                     aktif=True).first()
        if tujuan is None:
            messages.error(request, "Pilih dulu barang ini untuk toko mana.")
            return redirect("master:impor")
        try:
            layanan.pastikan_info()
            isi = excel.baca_berkas(berkas, hak, toko=tujuan)
        except Tolak as tolak:
            messages.error(request, str(tolak))
            return redirect("master:impor")
        objek = Impor.objects.create(pengguna=request.user, nama_berkas=berkas.name[:255], isi=isi)
        return redirect("master:impor_pratinjau", impor_id=objek.id)
    from master.layanan import toko as svc_toko
    return render(request, "master/impor.html", {
        "menu": "impor", "pilihan_toko": svc_toko.boleh_untuk(request.user),
        "riwayat": [i for i in Impor.objects.select_related("pengguna")[:60] if i.isi.get("jenis") != "stok"][:15],
    })


@perlu("impor")
def impor_pratinjau(request, impor_id):
    hak = hak_pengguna(request.user)
    objek = get_object_or_404(Impor, pk=impor_id)
    if objek.isi.get("jenis") == "stok":
        return redirect("master:stok_impor_pratinjau", impor_id=objek.id)
    if request.method == "POST" and objek.status == "pratinjau":
        if request.POST.get("aksi") == "terapkan":
            hasil = excel.terapkan(objek, request.user, hak, izinkan_baru=request.POST.get("izinkan_baru") == "1")
            messages.success(
                request,
                f"Diterapkan: {hasil['diubah']} sel, {hasil['alias']} alias, "
                f"{hasil['baru']} barang baru, {hasil['rak']} rak"
                + (f", {hasil['syarat']} syarat titipan" if hasil.get("syarat") else "") + ".",
            )
        else:
            objek.status = "batal"
            objek.save(update_fields=["status"])
            messages.info(request, "Impor dibatalkan. Tidak ada yang berubah.")
        return redirect("master:impor_pratinjau", impor_id=objek.id)

    isi = objek.isi
    per_kolom = {}
    for p in isi.get("perubahan", []):
        per_kolom[p["kolom"]] = per_kolom.get(p["kolom"], 0) + 1
    ringkas_kolom = [
        {"label": layanan.KOLOM_VARIAN[k][0], "jumlah": n} for k, n in sorted(per_kolom.items(), key=lambda x: -x[1])
    ]
    for p in isi.get("perubahan", []):
        p["label"] = layanan.KOLOM_VARIAN[p["kolom"]][0]
    return render(request, "master/impor_pratinjau.html", {
        "menu": "impor", "impor": objek, "isi": isi, "ringkas_kolom": ringkas_kolom,
        "contoh_perubahan": isi.get("perubahan", [])[:300],
        "contoh_alias": isi.get("alias", [])[:200],
        "contoh_galat": isi.get("galat", [])[:200],
    })


# ---------------------------------------------------------------------------
# Log
# ---------------------------------------------------------------------------


@perlu("lihat_log")
def log(request):
    hak = hak_pengguna(request.user)
    qs = Log.objects.all()
    cari = layanan.rapikan_teks(request.GET.get("q"))
    if cari:
        qs = qs.filter(Q(item_name__icontains=cari) | Q(variant__icontains=cari)
                       | Q(lama__icontains=cari, rahasia=False) | Q(baru__icontains=cari, rahasia=False))
    if request.GET.get("kolom"):
        qs = qs.filter(kolom=request.GET["kolom"])
    if request.GET.get("pengguna"):
        qs = qs.filter(nama_pengguna=request.GET["pengguna"])
    if request.GET.get("sumber"):
        qs = qs.filter(sumber=request.GET["sumber"])
    if request.GET.get("batch"):
        qs = qs.filter(batch=request.GET["batch"])
    halaman = Paginator(qs, 100).get_page(request.GET.get("hal"))
    label = {k: v[0] for k, v in layanan.KOLOM_VARIAN.items()}
    label.update({"alias": "Alias", "item_name": "Nama barang", "variant": "Varian", "rak": "Rak"})
    for baris in halaman.object_list:
        baris.label_kolom = label.get(baris.kolom, baris.kolom)
        baris.sembunyi = baris.rahasia and "lihat_modal" not in hak
    return render(request, "master/log.html", {
        "menu": "log", "halaman": halaman, "g": request.GET,
        "qs_halaman": _qs_tanpa(request, "hal"),
        "daftar_kolom": sorted(label.items(), key=lambda x: x[1]),
        "daftar_pengguna": Log.objects.order_by("nama_pengguna").values_list("nama_pengguna", flat=True).distinct(),
    })


# ---------------------------------------------------------------------------
# Pengguna
# ---------------------------------------------------------------------------


TEMPLAT_HAK = {
    "pemilik": ("Pemilik (semua hak)", None),
    "gudang": ("Aplikasi gudang", ["gudang"]),
    "kosong": ("Kosong (centang sendiri)", []),
}


def _simpan_hak(pengguna, akun, *, semua, hak, toko=None):
    from master.akun.akses import SEMUA_HAK
    from master.models import HakAkun, Toko
    hak = sorted(set(hak) & SEMUA_HAK)
    if akun == pengguna and not akun.is_superuser and not semua and not {"master", "kelola_pengguna"} <= set(hak):
        raise Tolak("Tidak bisa mencabut hak membuka master atau mengelola pengguna dari akun sendiri.")
    nilai = {"semua": bool(semua), "hak": [] if semua else hak}
    if toko is not None:
        ada = set(Toko.objects.values_list("id", flat=True))
        nilai["toko"] = sorted({int(t) for t in toko if str(t).isdigit()} & ada)
    HakAkun.objects.update_or_create(user=akun, defaults=nilai)
    akun.__dict__.pop("_hak_master", None)
    layanan.catat(pengguna, objek="pengguna", kolom="hak",
                  baru=f"{akun.username}: " + ("semua hak (pemilik)" if semua else (", ".join(hak) or "tanpa hak")))


@perlu("kelola_pengguna")
def pengguna(request):
    from master.akun.akses import LABEL_HAK
    from master.models import HakAkun
    Pengguna = get_user_model()
    if request.method == "POST":
        aksi = request.POST.get("aksi")
        try:
            if aksi == "tambah":
                nama = layanan.rapikan_teks(request.POST.get("username")).lower()
                sandi = request.POST.get("password") or ""
                templat = request.POST.get("templat")
                if not nama or " " in nama:
                    raise Tolak("Nama pengguna wajib diisi, tanpa spasi.")
                if len(sandi) < 8:
                    raise Tolak("Kata sandi minimal 8 karakter.")
                if templat not in TEMPLAT_HAK:
                    raise Tolak("Pilih templat hak.")
                if Pengguna.objects.filter(username=nama).exists():
                    raise Tolak("Nama pengguna sudah dipakai.")
                akun = Pengguna.objects.create_user(username=nama, password=sandi)
                label, hak = TEMPLAT_HAK[templat]
                _simpan_hak(request.user, akun, semua=hak is None, hak=hak or [])
                layanan.catat(request.user, aksi="tambah", objek="pengguna", kolom="pengguna", baru=f"{nama} ({label})")
                messages.success(request, f"Pengguna {nama} dibuat. Atur haknya kalau perlu.")
            else:
                akun = get_object_or_404(Pengguna, pk=request.POST.get("id"))
                if aksi == "hak":
                    if akun.is_superuser:
                        raise Tolak("Akun pemilik utama selalu punya semua hak.")
                    _simpan_hak(request.user, akun, semua=request.POST.get("semua") == "1",
                                hak=request.POST.getlist("hak"), toko=request.POST.getlist("toko"))
                    messages.success(request, f"Hak {akun.username} disimpan.")
                elif aksi == "sandi":
                    sandi = request.POST.get("password") or ""
                    if len(sandi) < 8:
                        raise Tolak("Kata sandi minimal 8 karakter.")
                    akun.set_password(sandi)
                    akun.save()
                    layanan.catat(request.user, objek="pengguna", kolom="sandi", baru=akun.username)
                    messages.success(request, f"Kata sandi {akun.username} diganti.")
                elif aksi == "aktif":
                    if akun == request.user:
                        raise Tolak("Tidak bisa menonaktifkan akun sendiri.")
                    akun.is_active = not akun.is_active
                    akun.save(update_fields=["is_active"])
                    layanan.catat(request.user, objek="pengguna", kolom="aktif",
                                  baru=f"{akun.username}: {'aktif' if akun.is_active else 'nonaktif'}")
                    messages.success(request, f"{akun.username} sekarang {'aktif' if akun.is_active else 'nonaktif'}.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:pengguna")

    from master.models import Toko
    semua_toko = list(Toko.objects.filter(aktif=True))
    daftar = []
    for akun in Pengguna.objects.order_by("username"):
        punya = hak_pengguna(akun) if akun.is_active else set()
        baris = HakAkun.objects.filter(user=akun).first()
        semua = akun.is_superuser or bool(baris and baris.semua)
        izin = [int(t) for t in (baris.toko if baris else [])]
        daftar.append({
            "akun": akun, "semua": semua, "utama": akun.is_superuser, "punya": punya, "toko_izin": izin,
            "nama_toko": ", ".join(t.nama for t in semua_toko if t.pk in izin) or "semua toko",
            "ringkas": "Pemilik utama" if akun.is_superuser else ("Pemilik (semua hak)" if semua else f"{len(punya)} hak"),
        })
    return render(request, "master/pengguna.html", {
        "menu": "pengguna", "daftar": daftar, "label_hak": LABEL_HAK, "semua_toko": semua_toko,
        "templat": [(k, v[0]) for k, v in TEMPLAT_HAK.items()],
    })


@perlu()
def tema(request):
    """Halaman Tampilan: pilih warna tema untuk akun ini."""
    from master.models import PreferensiAkun
    if request.method == "POST":
        pilihan = request.POST.get("tema")
        if pilihan in dict(PreferensiAkun.TEMA):
            PreferensiAkun.objects.update_or_create(user=request.user, defaults={"tema": pilihan})
            messages.success(request, "Tema disimpan.")
        return redirect("master:tema")
    return render(request, "master/tampilan.html", {"menu": "tampilan", "pilihan": PreferensiAkun.TEMA})


@perlu()
def pilih_toko(request):
    """Ganti toko yang sedang dikerjakan (menu samping), lalu kembali ke halaman asal."""
    from master.layanan.toko import pilih_toko as pilih
    if request.method == "POST":
        try:
            t = pilih(request, request.POST.get("toko"))
            messages.info(request, f"Sekarang mengerjakan {t.nama}.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
    kembali = request.POST.get("next") or ""
    if not url_has_allowed_host_and_scheme(kembali, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        kembali = reverse("master:dashboard")
    return redirect(kembali)
