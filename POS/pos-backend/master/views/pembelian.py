from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Value, F, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from pos.models import Item

from master.layanan.toko import saring as saring_toko, toko_aktif
from master.layanan import bukadus
from master.layanan import inti as layanan
from master.layanan import lokasi as svc_lokasi
from master.layanan import pembelian as svc
from master.akun.akses import hak_pengguna, perlu
from master.layanan.inti import Tolak
from master.models import (
    BukaDus,
    ItemInfo,
    Konversi,
    Pembayaran,
    Pembelian,
    Pengaturan,
    Supplier,
    TarifPPN,
    Toko,
    VarianInfo,
)
from master.views.utama import _qs_tanpa, kunci_alami


@perlu("pembelian")
def daftar(request):
    qs = Pembelian.objects.select_related("supplier", "toko")
    saring = request.GET.get("status", "")
    qs = saring_toko(qs, request)
    if saring == "hutang":
        qs = qs.filter(status="diterima", terbayar__lt=F("total") - F("diretur"))
    elif saring in dict(Pembelian.STATUS):
        qs = qs.filter(status=saring)
    if request.GET.get("supplier"):
        qs = qs.filter(supplier_id=request.GET["supplier"])
    cari = layanan.rapikan_teks(request.GET.get("q"))
    if cari:
        qs = qs.filter(Q(nomor__icontains=cari) | Q(nomor_faktur__icontains=cari) | Q(nomor_surat_jalan__icontains=cari)
                       | Q(nomor_so__icontains=cari)
                       | Q(ekspedisi__icontains=cari)
                       | Q(supplier__nama__icontains=cari) | Q(supplier__alias__icontains=cari) | Q(baris__item_name__icontains=cari)).distinct()
    if saring == "hutang":
        qs = qs.order_by(F("jatuh_tempo").asc(nulls_last=True), "id")
    halaman = Paginator(qs.select_related("kiriman"), 50).get_page(request.GET.get("hal"))
    from master.layanan import kiriman as svc_kiriman
    return render(request, "master/pembelian.html", {
        "menu": "pembelian", "halaman": halaman, "g": request.GET, "kelompok": svc.kelompokkan(list(halaman.object_list)),
        "boleh_gabung_acc": svc_kiriman.boleh_sesudah_acc(request.user, hak_pengguna(request.user)),
        "cara_bagi_kiriman": svc_kiriman.Kiriman.CARA_BAGI, "daftar_ekspedisi": svc.daftar_ekspedisi(), "pengirim_pilihan": Pembelian.PENGIRIM,
        "qs_halaman": _qs_tanpa(request, "hal"),
        "hutang": svc.ringkasan_hutang(toko=toko_aktif(request)),
        "menunggu": saring_toko(Pembelian.objects.filter(status="menunggu"), request).count(),
        "daftar_supplier": Supplier.objects.filter(aktif=True),
        "hari_ini": timezone.localdate(),
    })


@perlu("pembelian")
def kiriman_gabung(request):
    """Centang di daftar Pembelian -> satu surat jalan untuk beberapa faktur (13 Des 2026)."""
    from master.layanan import kiriman as svc_kiriman
    if request.method != "POST":
        return redirect("master:pembelian")
    try:
        k = svc_kiriman.gabung(request.user, request.POST.getlist("pilih"), request.POST, hak=hak_pengguna(request.user))
    except Tolak as tolak:
        messages.error(request, str(tolak))
        return redirect(request.POST.get("kembali") or "master:pembelian")
    messages.success(request, f"{k.faktur.count()} faktur sekarang satu surat jalan.")
    return redirect("master:kiriman_detail", kiriman_id=k.pk)


@perlu("pembelian")
def kiriman_detail(request, kiriman_id):
    from master.layanan import kiriman as svc_kiriman
    from master.models import Kiriman
    k = get_object_or_404(Kiriman, pk=kiriman_id)
    hak = hak_pengguna(request.user)
    if request.method == "POST":
        try:
            if request.POST.get("aksi") == "lepas":
                po = get_object_or_404(Pembelian, pk=request.POST.get("po"), kiriman=k)
                svc_kiriman.lepas(request.user, po, hak=hak)
                messages.success(request, f"{po.nomor} dilepas dari surat jalan ini.")
                if not Kiriman.objects.filter(pk=kiriman_id).exists():
                    return redirect("master:pembelian_detail", po_id=po.pk)
            else:
                svc_kiriman.ubah(request.user, k, request.POST, hak=hak)
                messages.success(request, "Surat jalan disimpan; ongkir dan bongkar sudah dibagi ulang.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:kiriman_detail", kiriman_id=kiriman_id)
    r = svc_kiriman.ringkas(k)
    for p in r["faktur"]:
        p.nilai_barang = int(round(svc_kiriman.bobot(p, "nilai")))
        p.bagian_isi = (k.bagian_manual or {}).get(str(p.pk), p.ongkir_kiriman)
    return render(request, "master/kiriman_detail.html", {"menu": "pembelian", "daftar_ekspedisi": svc.daftar_ekspedisi(),
                                                          "pengirim_pilihan": Pembelian.PENGIRIM, **r})


def _ubah_surat_jalan(request, po):
    """Ongkir, bongkar, dan cara bagi surat jalan bisa diubah langsung dari halaman faktur (14 Des 2026)."""
    if not po.kiriman_id or "sj_ongkir" not in request.POST:
        return
    from master.layanan import kiriman as svc_kiriman
    from master.layanan.inti import baca_angka
    k = po.kiriman
    data = {"ongkir": request.POST.get("sj_ongkir", ""), "bongkar": request.POST.get("sj_bongkar", ""),
            "cara_bagi": request.POST.get("sj_cara_bagi") or k.cara_bagi}
    baru = (baca_angka(data["ongkir"], boleh_kosong=True) or 0, baca_angka(data["bongkar"], boleh_kosong=True) or 0, data["cara_bagi"])
    if baru != (k.ongkir, k.bongkar, k.cara_bagi):
        svc_kiriman.ubah(request.user, k, data, hak=hak_pengguna(request.user))
        po.refresh_from_db()


def _boleh_catat_acc(request):
    """Catat & ACC sekali klik (19 Des 2026): hanya pemilik (akun dengan semua hak). Admin keuangan tetap catat
    saja lalu pemilik yang ACC."""
    from master.layanan import kiriman as svc_kiriman
    return svc_kiriman.boleh_sesudah_acc(request.user, hak_pengguna(request.user))


def _catat_lalu_acc(request, po):
    """Sesudah catat datang: ACC PO ini dan tagihan lain yang dipisah dari form yang sama. Sisa yang belum datang
    ditunggu (PO lanjutan), sama dengan pilihan bawaan di kotak ACC."""
    semua = [po] + list(getattr(po, "faktur_baru", None) or [])
    lanjutan = []
    for p in semua:
        p.refresh_from_db()
        try:
            hasil = svc.acc(request.user, p, sisa="tunggu")
        except Tolak as tolak:
            messages.warning(request, f"Barang datang {p.nomor} sudah dicatat, tapi belum bisa di-ACC: {tolak}")
            return
        if getattr(hasil, "lanjutan_baru", None):
            lanjutan.append(hasil.lanjutan_baru.nomor)
    messages.success(request, "Barang datang dicatat dan di-ACC: stok, modal, dan hutang sudah diperbarui."
                     + (f" {len(semua)} tagihan: " + ", ".join(p.nomor for p in semua) + "." if len(semua) > 1 else "")
                     + (f" Sisa yang belum datang dibuatkan {', '.join(lanjutan)}." if lanjutan else ""))


def _pesan_pecah(po):
    baru = getattr(po, "faktur_baru", None) or []
    if not baru:
        return ""
    return (f" {len(baru) + 1} faktur dalam satu surat jalan: {po.nomor} dan "
            + ", ".join(p.nomor for p in baru) + ". Ongkir & bongkar surat jalan dibagi ke semuanya.")


def _rp_koma(d):
    """Harga bersih berkoma untuk isian (maks 4 angka di belakang koma): 331455.2 -> "331.455,2"."""
    from decimal import ROUND_HALF_UP, Decimal
    d = Decimal(d).quantize(Decimal("0.0001"), ROUND_HALF_UP).normalize()
    bulat, _, koma = f"{d:f}".partition(".")
    return f"{int(bulat):,}".replace(",", ".") + ("," + koma if koma else "")


def _baris_editor(po):
    """Baris PO dalam bentuk teks isian untuk halaman pesanan (sama seperti yang diketik)."""
    from master.layanan import titipan
    from master.layanan.satuan import satuan_dari
    from master.templatetags.master_tags import harga_qty, qty_isi
    if po is None:
        return []
    harga = svc.harga_jual_baris(po)
    rp = lambda x: "" if not x else f"{x:,}".replace(",", ".")
    hasil = []
    baris = list(po.baris.select_related("varian").order_by("id"))
    id_item = dict(ItemInfo.objects.filter(item_name__in={b.item_name for b in baris}).values_list("item_name", "pk"))
    for b in baris:
        sat, k = satuan_dari(b)
        h = harga.get(b.id) or {}
        hasil.append({
            "varian_id": b.varian_id, "item": id_item.get(b.item_name), "nama": b.item_name, "varian": "" if b.variant == "N/A" else b.variant,
            "satuan": sat if k > 1 else "", "qty": str(qty_isi(b.jumlah_pesan, b)),
            "harga": _rp_koma(b.harga_tepat * k) if b.harga_tepat is not None else rp(harga_qty(b.harga, b)),
            "jual": rp(harga_qty(h.get("jual"), b)),
            "floor": rp(harga_qty(h.get("floor"), b)), "kunci": bool(h.get("kunci")),
            "lama": svc.ket_beli_terakhir(b.varian, k, kecuali=po) if b.varian_id else "",
        })
    return hasil


def _konteks_editor(request, po, kirim=None):
    """Isi untuk master/_po_editor.html (pesanan baru dan PO yang belum datang)."""
    import json
    hak = hak_pengguna(request.user)
    baris = _baris_editor(po)
    if kirim and kirim.get("baris_json"):
        try:
            baris = json.loads(kirim["baris_json"])
        except ValueError:
            pass
    return {
        "daftar_supplier": Supplier.objects.filter(aktif=True), "hari_ini": timezone.localdate(),
        "penerima_boleh": svc.penerima_boleh(), "boleh_harga": "ubah_harga" in hak,
        "usulan": svc.usulan_penerima(po)[0] if po else None,
        "rincian_pic": svc.rincian_pic(po) if po else [],
        "baris_awal": baris, "kirim": kirim or {},
        # 15 Des 2026: supplier "lunasi dulu sebelum pesan lagi" yang masih berhutang -> peringatan di pesanan baru.
        "peringatan_lunasi": _peringatan_json() if po is None else "{}",
    }


def _peringatan_json():
    import json
    return json.dumps({str(k): {"sisa": f"Rp{v['sisa']:,}".replace(",", "."), "n": v["n"],
                                "sejak": v["sejak"].strftime("%d %b %Y") if v["sejak"] else ""}
                       for k, v in svc.peringatan_lunasi().items()})


def _sesudah_simpan(request, po):
    if request.POST.get("lanjut") == "datang":
        return redirect(reverse("master:pembelian_detail", args=[po.id]) + "?datang=1#datang")
    return redirect("master:pembelian_detail", po_id=po.id)


@perlu("pembelian")
def supplier_nota(request, supplier_id=None):
    """Semua nota satu supplier (atau semua supplier): PO + faktur catat langsung, per status (3 Des 2026)."""
    from master.layanan import supplier as svc_sup
    sup = get_object_or_404(Supplier, pk=supplier_id) if supplier_id else None
    if sup is None and (request.GET.get("supplier") or "").isdigit():
        return redirect("master:supplier_nota", supplier_id=int(request.GET["supplier"]))
    cari = request.GET.get("q") or ""
    semua = svc_sup.nota(supplier=sup, saring=lambda qs: saring_toko(qs, request), cari=cari)
    status = request.GET.get("status") or ""
    daftar = svc_sup.saring_status(semua, status)
    from master.layanan import tt as svc_tt
    return render(request, "master/supplier_nota.html", {
        "tt_buka": svc_tt.terbuka(sup, saring=lambda qs: saring_toko(qs, request)), "hari_ini": timezone.localdate(),
        "menu": "supplier_nota", "sup": sup, "daftar": daftar[:300], "lebih": max(len(daftar) - 300, 0),
        "ringkas": svc_sup.ringkas(semua), "status": status, "cari": cari, "pilihan_status": svc_sup.PILIHAN_STATUS,
        "daftar_supplier": Supplier.objects.filter(aktif=True),
    })


@perlu("pembelian")
def tt_baru(request, supplier_id):
    """Buat tanda terima (TT) dari faktur yang dicentang di Nota per supplier."""
    from master.layanan import tt as svc_tt
    from master.layanan.toko import toko_aktif
    sup = get_object_or_404(Supplier, pk=supplier_id)
    if request.method != "POST":
        return redirect("master:supplier_nota", supplier_id=sup.id)
    try:
        tt = svc_tt.buat(request.user, sup, request.POST, request.FILES.getlist("foto"), toko=toko_aktif(request))
    except Tolak as tolak:
        messages.error(request, str(tolak))
        return redirect("master:supplier_nota", supplier_id=sup.id)
    messages.success(request, f"TT {tt.nomor or ''} dibuat.".replace("  ", " "))
    return redirect("master:tt_detail", tt_id=tt.id)


@perlu("pembelian")
def tt_detail(request, tt_id):
    from master.layanan import supplier as svc_sup
    from master.layanan import tt as svc_tt
    from master.models import TandaTerima
    tt = get_object_or_404(TandaTerima.objects.select_related("supplier"), pk=tt_id)
    if request.method == "POST":
        aksi = request.POST.get("aksi")
        try:
            if aksi == "bayar":
                n = svc_tt.bayar(request.user, tt, tanggal=request.POST.get("tanggal"), cara=request.POST.get("cara"),
                                 catatan=request.POST.get("catatan"))
                messages.success(request, f"TT dibayar Rp{n:,}. Semua faktur di dalamnya lunas.".replace(",", "."))
            elif aksi == "keluarkan":
                svc_tt.keluarkan(request.user, tt, request.POST.get("nota"))
                messages.info(request, "Faktur dikeluarkan dari TT.")
            elif aksi == "tambahkan":
                svc_tt.tambahkan(request.user, tt, request.POST.get("nota"))
                messages.success(request, "Faktur ditambahkan ke TT.")
            elif aksi == "ubah":
                svc_tt.ubah(request.user, tt, request.POST)
                messages.success(request, "Tersimpan.")
            elif aksi == "foto":
                svc_tt.tambah_foto(request.user, tt, request.FILES.getlist("foto"))
                messages.success(request, "Foto ditambahkan.")
            elif aksi == "batal":
                svc_tt.batal(request.user, tt)
                messages.info(request, "TT dibatalkan. Faktur di dalamnya kembali belum masuk TT.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:tt_detail", tt_id=tt.id)
    lain = [x for x in svc_sup.nota(supplier=tt.supplier) if x["bisa_tt"]] if tt.status == "belum" else []
    return render(request, "master/tt_detail.html", {
        "menu": "supplier_nota", "tt": tt, "h": svc_tt.hitung(tt), "lain": lain, "foto": list(tt.foto.all()),
        "cara_bayar": Pembayaran.CARA, "hari_ini": timezone.localdate()})


@perlu("pembelian")
def tt_foto(request, foto_id):
    from django.core.files.storage import default_storage
    from django.http import FileResponse, Http404
    from master.models import FotoTT
    berkas = get_object_or_404(FotoTT, pk=foto_id)
    if not default_storage.exists(berkas.object_key):
        raise Http404("Berkas foto tidak ada di server ini.")
    return FileResponse(default_storage.open(berkas.object_key, "rb"), content_type=berkas.content_type)


@perlu("pembelian")
def baru(request):
    """Pesanan baru = halaman pesanan yang sama dengan PO yang belum datang (3 Des 2026).
    PO baru dibuat saat disimpan, jadi tidak ada draf kosong."""
    kirim = None
    if request.method == "POST":
        try:
            if "baris_json" not in request.POST:
                # Cara lama (tanpa barang): tetap jalan untuk tautan/tes lama.
                po = svc.buat(request.user, supplier_id=request.POST.get("supplier"), toko=request.POST.get("toko"),
                              tanggal_pesan=request.POST.get("tanggal_pesan"), catatan=request.POST.get("catatan"))
                return redirect("master:pembelian_detail", po_id=po.id)
            po = svc.simpan_pesanan(request.user, None, request.POST, request.FILES.getlist("foto"),
                                    hak=hak_pengguna(request.user), toko=request.POST.get("toko"))
            messages.success(request, f"Pesanan {po.nomor} dibuat.")
            return _sesudah_simpan(request, po)
        except Tolak as tolak:
            messages.error(request, str(tolak))
            kirim = request.POST.dict()
    pilih = int(request.GET["supplier"]) if (request.GET.get("supplier") or "").isdigit() else None
    return render(request, "master/pembelian_baru.html", {
        "menu": "pembelian", "pilih_supplier": int(kirim["supplier"]) if kirim and str(kirim.get("supplier") or "").isdigit() else pilih,
        **_konteks_editor(request, None, kirim),
    })


def _buka_dus_menunggu():
    daftar = list(BukaDus.objects.filter(status="menunggu").select_related(
        "konversi__dari", "konversi__ke", "lokasi_dari", "lokasi_ke").order_by("waktu"))
    kunci = {(v.item_name, v.variant) for b in daftar for v in (b.konversi.dari, b.konversi.ke)}
    stok = {(r["item_name"], r["variant"]): r["in_stock"] for r in Item.objects.filter(
        item_name__in={n for n, _ in kunci}).values("item_name", "variant", "in_stock")}
    for b in daftar:
        b.stok_dari = stok.get((b.konversi.dari.item_name, b.konversi.dari.variant))
        b.stok_ke = stok.get((b.konversi.ke.item_name, b.konversi.ke.variant))
        b.standar = b.jumlah * b.konversi.isi
    return daftar


@perlu("ubah_stok")
def buka_dus(request):
    if request.method == "POST":
        aksi = request.POST.get("aksi")
        try:
            if aksi == "tambah":
                bukadus.buat_konversi(
                    request.user, dari_id=request.POST.get("dari_id"), ke_id=request.POST.get("ke_id"),
                    isi=request.POST.get("isi"), isi_tidak_tetap=request.POST.get("isi_tidak_tetap") == "1",
                    catatan=request.POST.get("catatan"))
                messages.success(request, "Pasangan buka dus ditambahkan.")
            elif aksi in ("acc", "tolak"):
                bd = get_object_or_404(BukaDus.objects.select_related("konversi__dari", "konversi__ke"), pk=request.POST.get("bd"))
                if aksi == "acc":
                    bukadus.acc(request.user, bd)
                    messages.success(request, f"Buka dus dari {bd.oleh} diterapkan: {bd.jumlah} {bd.konversi.dari.item_name} "
                                              f"menjadi {bd.isi_total} {bd.konversi.ke.item_name}.")
                else:
                    bukadus.tolak(request.user, bd, request.POST.get("alasan"))
                    messages.success(request, "Buka dus ditolak. Stok tidak berubah.")
            else:
                k = get_object_or_404(Konversi.objects.select_related("dari", "ke"), pk=request.POST.get("id"))
                if aksi == "buka":
                    hasil = bukadus.buka(request.user, k, jumlah=request.POST.get("jumlah"),
                                         isi_total=request.POST.get("isi_total"), catatan=request.POST.get("catatan"),
                                         lokasi_dari=svc_lokasi.baca(request.POST.get("lokasi_dari")),
                                         lokasi_ke=svc_lokasi.baca(request.POST.get("lokasi_ke")))
                    messages.success(request, f"{hasil.jumlah} {k.dari.item_name} dibuka menjadi {hasil.isi_total} {k.ke.item_name}.")
                elif aksi == "ubah":
                    bukadus.ubah_konversi(request.user, k, isi=request.POST.get("isi"),
                                          isi_tidak_tetap=request.POST.get("isi_tidak_tetap") == "1",
                                          aktif=request.POST.get("aktif") == "1", catatan=request.POST.get("catatan"))
                    messages.success(request, "Pasangan tersimpan.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:buka_dus")

    daftar = list(Konversi.objects.select_related("dari__rak", "ke__rak"))
    kunci = {(k.dari.item_name, k.dari.variant) for k in daftar} | {(k.ke.item_name, k.ke.variant) for k in daftar}
    stok = {(b["item_name"], b["variant"]): b for b in Item.objects.filter(
        item_name__in={n for n, _ in kunci}).values("item_name", "variant", "in_stock", "cost_amount")}
    for k in daftar:
        k.stok_dari = (stok.get((k.dari.item_name, k.dari.variant)) or {}).get("in_stock")
        k.stok_ke = (stok.get((k.ke.item_name, k.ke.variant)) or {}).get("in_stock")
    return render(request, "master/buka_dus.html", {
        "menu": "buka_dus", "daftar": daftar, "pilihan_lokasi": svc_lokasi.pilihan(),
        "riwayat": BukaDus.objects.exclude(status="menunggu").select_related("konversi__dari", "konversi__ke")[:30],
        "menunggu": _buka_dus_menunggu(),
    })


@perlu("ubah_stok")
def cari_barang(request):
    """Pencarian barang untuk menambah baris PO. Balasan JSON."""
    from master.layanan import cari as svc_cari
    from master.layanan import titipan
    cari, harga = svc_cari.pisah_harga(request.GET.get("q"))
    cari = layanan.rapikan_teks(cari)
    if len(cari) < 2 and harga is None:
        return JsonResponse({"hasil": []})
    qs = Item.objects.all()
    for kata in svc_cari.kata(cari):
        qs = qs.filter(
            Q(item_name__icontains=kata) | Q(variant__icontains=kata) | Q(brand__icontains=kata)
            | Q(item_name__in=ItemInfo.objects.filter(alias__icontains=kata).values("item_name"))
        )
    # Yang cocok lewat nama didahulukan SEBELUM dipotong, supaya tidak tergeser hasil alias.
    # Dengan harga (@2000): dibandingkan dengan harga beli terakhir (perkiraan awal di database: modal).
    qs = qs.annotate(t=svc_cari.tingkat(cari, lain=("brand",)),
                     j=svc_cari.jarak_harga(harga, jual="cost_amount", floor=None) if harga else Value(0))
    barang = list(qs.order_by("j" if harga and not cari else "t", "t", "item_name", "variant")
                  .values("item_name", "variant", "in_stock", "max_price", "min_price", "t")[:60 if not harga else 120])
    barang.sort(key=lambda b: (b["t"], kunci_alami(b["item_name"]), kunci_alami(b["variant"])))
    if not harga:
        barang = barang[:25]
    info = {(v.item_name, v.variant): v for v in VarianInfo.objects.filter(item_name__in={b["item_name"] for b in barang})}
    id_item = dict(ItemInfo.objects.filter(item_name__in={b["item_name"] for b in barang}).values_list("item_name", "pk"))
    hasil = []
    for b in barang:
        v = info.get((b["item_name"], b["variant"]))
        if v is None:
            continue
        hb = svc.harga_beli_terakhir(v)
        from master.layanan.satuan import format_jumlah, satuan_dari
        sat, k = satuan_dari(v)
        hasil.append({
            "id": v.id, "item": id_item.get(b["item_name"]), "nama": b["item_name"], "varian": "" if b["variant"] == "N/A" else b["variant"],
            # Barang per meter/kg: stok & harga beli per satuan (isian PO juga per satuan).
            "stok": b["in_stock"] if k <= 1 else format_jumlah(b["in_stock"] or 0, sat, k),
            "harga": hb if (hb is None or k <= 1) else hb * k, "satuan": sat if k > 1 else "", "t": b["t"],
            "lama": svc.ket_beli_terakhir(v, k),
            "jual": b["max_price"] if (b["max_price"] is None or k <= 1) else b["max_price"] * k,
            "floor": b["min_price"] if (b["min_price"] is None or k <= 1) else b["min_price"] * k,
            "kunci": titipan.floor_dikunci(v),
            "ket_harga": svc_cari.keterangan_harga(harga, hb) if harga else "",
        })
    if harga:
        hasil.sort(key=lambda h: (svc_cari.jarak_py(harga, h["harga"]), h["t"]))
        hasil = hasil[:25]
    for h in hasil:
        h.pop("t", None)
    return JsonResponse({"hasil": hasil, "harga_cari": harga})


@perlu("pembelian")
def detail(request, po_id):
    po = get_object_or_404(Pembelian.objects.select_related("supplier"), pk=po_id)
    kirim = None
    if request.method == "POST":
        aksi = request.POST.get("aksi")
        try:
            if aksi == "tambah_baris":
                svc.tambah_baris(po, varian_id=request.POST.get("varian_id"),
                                 jumlah=request.POST.get("jumlah"), harga=request.POST.get("harga"),
                                 jual=request.POST.get("jual"), floor=request.POST.get("floor"),
                                 pengguna=request.user, hak=hak_pengguna(request.user))
            elif aksi == "simpan_pesanan":
                try:
                    svc.simpan_pesanan(request.user, po, request.POST, request.FILES.getlist("foto"),
                                       hak=hak_pengguna(request.user))
                except Tolak as tolak:
                    messages.error(request, str(tolak))
                    kirim = request.POST.dict()
                else:
                    messages.success(request, "Pesanan tersimpan.")
                    return _sesudah_simpan(request, po)
            elif aksi == "simpan_baris":
                n = svc.simpan_baris(po, request.POST, pengguna=request.user, hak=hak_pengguna(request.user))
                messages.success(request, "Tersimpan." + (f" Harga jual/floor {n} barang diperbarui, langsung berlaku di kasir." if n else ""))
            elif aksi == "penerima":
                svc.atur_penerima(request.user, po, penerima=request.POST.get("penerima", ""))
                messages.success(request, "Penerima tersimpan." if po.penerima else "Tersimpan, tapi PO belum punya penerima.")
            elif aksi == "pecah":
                baru = svc.pecah_per_pic(request.user, po)
                messages.success(request, "Dipecah: " + ", ".join(f"{p.nomor} ({p.penerima.first_name or p.penerima.username})" for p in baru) + ".")
            elif aksi == "datang":
                _ubah_surat_jalan(request, po)
                svc.catat_datang(request.user, po, request.POST)
                if request.POST.get("lanjut") == "acc" and _boleh_catat_acc(request):
                    _catat_lalu_acc(request, po)
                else:
                    messages.success(request, "Barang datang dicatat. Menunggu ACC." + _pesan_pecah(po))
            elif aksi == "faktur":
                _ubah_surat_jalan(request, po)
                svc.lengkapi_faktur(request.user, po, request.POST)
                messages.success(request, "Data faktur tersimpan." + _pesan_pecah(po))
            elif aksi == "tagihan":
                svc.ubah_tagihan(request.user, po, request.POST)
                messages.success(request, "Data tagihan tersimpan.")
            elif aksi == "kembalikan":
                svc.kembalikan(request.user, po)
                messages.info(request, "Dikembalikan untuk diperbaiki.")
            elif aksi == "acc":
                hasil_acc = svc.acc(request.user, po, sisa=request.POST.get("sisa"))
                lanjut = getattr(hasil_acc, "lanjutan_baru", None)
                messages.success(request, "Di-ACC. Stok, modal, dan hutang sudah diperbarui."
                                 + (f" Sisa yang belum datang dibuatkan {lanjut.nomor}." if lanjut else ""))
            elif aksi == "batal":
                svc.batal(request.user, po, request.POST.get("alasan"))
                messages.info(request, "PO dibatalkan.")
            elif aksi == "bayar":
                svc.bayar(request.user, po, tanggal=request.POST.get("tanggal"), jumlah=request.POST.get("jumlah"),
                          cara=request.POST.get("cara"), catatan=request.POST.get("catatan"))
                messages.success(request, "Pembayaran dicatat.")
            elif aksi == "retur":
                dok = svc.retur(request.user, po, request.POST)
                messages.success(request, f"Retur dicatat. Stok berkurang dan hutang turun {dok.nilai:,}.".replace(",", "."))
            elif aksi == "foto":
                n = svc.tambah_foto(request.user, po, request.FILES.getlist("foto"))
                messages.success(request, f"{n} foto ditambahkan.")
            elif aksi == "uang_kembali":
                svc.uang_kembali(request.user, po, tanggal=request.POST.get("tanggal"), jumlah=request.POST.get("jumlah"),
                                 cara=request.POST.get("cara"), catatan=request.POST.get("catatan"))
                messages.success(request, "Uang kembali dari supplier dicatat.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        if kirim is None:
            return redirect("master:pembelian_detail", po_id=po.id)
        po.refresh_from_db()

    hasil = svc.hitung(po)
    if po.status == "dibuat":
        jual = svc.harga_jual_baris(po)
        for h in hasil["baris"]:
            h["harga_jual"] = jual.get(h["objek"].id) or {}
    daftar_retur = []
    if po.status == "diterima":
        boleh = svc.sisa_retur(po)
        for h in hasil["baris"]:
            h["boleh_retur"] = boleh.get(h["objek"].id, 0)
            h["sudah_retur"] = h["qty"] - h["boleh_retur"]
        daftar_retur = list(po.retur.prefetch_related("baris__baris"))
    tanggal = po.tanggal_faktur or po.tanggal_terima or timezone.localdate()
    return render(request, "master/pembelian_detail.html", {
        "menu": "pembelian", "po": po, "hasil": hasil,
        "pembayaran": po.pembayaran.all() if po.status == "diterima" else [],
        "foto": list(po.foto.all()),
        "daftar_retur": daftar_retur, "bisa_retur": any(h.get("boleh_retur") for h in hasil["baris"]),
        "mode_ppn": Pembelian.MODE_PPN, "cara_bagi": Pembelian.CARA_BAGI, "cara_bayar": Pembayaran.CARA,
        "hari_ini": timezone.localdate(), "daftar_ekspedisi": svc.daftar_ekspedisi() if po.status in ("dibuat", "menunggu") else [],
        "pengirim_pilihan": Pembelian.PENGIRIM,
        "boleh_harga": "ubah_harga" in hak_pengguna(request.user),
        "tarif_sekarang": svc.tarif_pada(tanggal),
        # 26 Des 2026: koreksi barang sesudah ACC (hanya pemilik) + riwayatnya.
        "boleh_koreksi": po.status == "diterima" and _boleh_catat_acc(request),
        "daftar_koreksi": list(po.koreksi.order_by("-id")) if po.status == "diterima" else [],
        "terlambat": bool(po.status == "diterima" and po.sisa > 0 and po.tempo and po.tempo < timezone.localdate()),
        "jenis_tagihan": Pembelian.JENIS_TAGIHAN,
        "pilihan_lokasi": svc_lokasi.pilihan() if svc.stok_ikut(po) else [],
        "kurang": svc.sisa_belum_datang(po) if po.status == "menunggu" else [],
        "lanjutan": list(po.lanjutan.all()),
        "penerima_boleh": svc.penerima_boleh() if po.status == "dibuat" else [],
        "usulan": svc.usulan_penerima(po)[0] if po.status == "dibuat" else None,
        "rincian_pic": svc.rincian_pic(po) if po.status == "dibuat" else [],
        "tanpa_harga": [b for b in po.baris.all() if b.di_luar_pesanan and not b.harga] if po.status == "menunggu" else [],
        "buka_datang": request.GET.get("datang") == "1",
        "boleh_catat_acc": po.status == "dibuat" and _boleh_catat_acc(request),
        # 19 Des 2026: bagian untuk toko lain (mis. MAX) bisa langsung dipisah saat barang datang.
        "toko_lain_pilihan": list(Toko.objects.filter(aktif=True).exclude(pk=getattr(svc._toko(po), "pk", None)).order_by("urutan", "nama"))
                             if svc.stok_ikut(po) and po.status in ("dibuat", "menunggu") else [],
        # 19 Des 2026: "Dikirim oleh" diisi dari kedatangan terakhir supplier ini (biasanya sama), bisa diganti.
        "pengirim_terakhir": (Pembelian.objects.filter(supplier_id=po.supplier_id).exclude(pk=po.pk).exclude(pengirim="")
                              .order_by("-tanggal_terima", "-id").values_list("pengirim", "ekspedisi").first() or ("", ""))
                             if po.status == "dibuat" and not po.pengirim else ("", ""),
        "riwayat": svc.riwayat_kedatangan(po),
        "calon_ongkir": svc.calon_ongkir_bersama(po) if po.status in ("dibuat", "menunggu") else [],
        **(_konteks_editor(request, po, kirim) if po.status == "dibuat" else {}),
    })


@perlu("pembelian")
def koreksi(request, po_id):
    """Koreksi barang PO yang sudah di-ACC (26 Des 2026), hanya pemilik. Halamannya mengirim isian lewat fetch:
    aksi=pratinjau dibalas potongan "Yang akan berubah", aksi=simpan dibalas JSON."""
    from collections import Counter
    from django.core.exceptions import PermissionDenied
    from master.layanan import koreksi_beli as svc_koreksi
    po = get_object_or_404(Pembelian.objects.select_related("supplier", "toko", "tt"), pk=po_id)
    hak = hak_pengguna(request.user)
    if not svc_koreksi.boleh(request.user, hak):
        raise PermissionDenied("Koreksi barang hanya untuk pemilik.")
    if request.method == "POST":
        if request.POST.get("aksi") == "pratinjau":
            try:
                r, salah = svc_koreksi.rencana(po, request.POST), ""
            except Tolak as tolak:
                r, salah = None, str(tolak)
            return render(request, "master/_koreksi_pratinjau.html", {"r": r, "salah": salah, "po": po})
        try:
            k = svc_koreksi.simpan(request.user, po, request.POST, hak=hak)
        except Tolak as tolak:
            return JsonResponse({"ok": False, "pesan": str(tolak)}, status=400)
        messages.success(request, "Koreksi tersimpan" + (f": {k.ringkas}" if k.ringkas else "") + ". Total nota "
                         + ("tetap " if k.total_lama == k.total_baru else "jadi ")
                         + f"Rp{k.total_baru:,}".replace(",", ".") + ".")
        return JsonResponse({"ok": True, "ke": reverse("master:pembelian_detail", args=[po.id])})
    if po.status != "diterima":
        messages.info(request, "PO ini belum di-ACC, jadi barangnya masih bisa diubah langsung"
                      + (": klik \"Kembalikan untuk diperbaiki\"." if po.status == "menunggu" else "."))
        return redirect("master:pembelian_detail", po_id=po.id)
    baris = list(po.baris.select_related("varian", "lokasi", "lokasi2", "toko_lain").order_by("id"))
    tempat = {"pilihan": [], "bawaan": ""}
    if svc.stok_ikut(po):
        pilihan = svc_lokasi.pilihan()
        biasa = Counter(b.lokasi_id for b in baris).most_common(1)[0][0] if baris else None
        ada = {l.id for l in pilihan}
        tempat = {"pilihan": [[l.id, l.nama] for l in pilihan],
                  "bawaan": biasa if biasa in ada else next(l.id for l in pilihan if l.jenis == "toko")}
    return render(request, "master/pembelian_koreksi.html", {
        "menu": "pembelian", "po": po, "foto": list(po.foto.all()), "versi": svc_koreksi.versi(po), "tempat": tempat,
        "baris_awal": _baris_koreksi(baris, svc_koreksi.terkunci(po, baris), bool(tempat["pilihan"])),
    })


def _baris_koreksi(baris, kunci, tempat):
    """Baris PO dalam teks isian untuk halaman koreksi (angka seperti di nota)."""
    from master.layanan.satuan import satuan_dari
    from master.templatetags.master_tags import harga_isi, qty, qty_isi, ribuan
    hasil = []
    for b in baris:
        s, k = satuan_dari(b)
        berat = b.berat if b.berat is not None else b.varian.berat
        di = f"di {b.lokasi.nama if b.lokasi else 'Toko'}"
        if b.jumlah_lokasi2:
            di += f" · {qty(b.jumlah_lokasi2, b)} di {b.lokasi2.nama if b.lokasi2 else 'Toko'}"
        if b.jumlah_toko_lain and b.toko_lain:
            di += f" · {qty(b.jumlah_toko_lain, b)} untuk {b.toko_lain.nama}"
        hasil.append({
            "id": b.id, "varian_id": b.varian_id, "nama": b.item_name, "varian": "" if b.variant == "N/A" else b.variant,
            "satuan": s if k > 1 else "", "qty": str(qty_isi(b.jumlah_terima or 0, b)), "harga": harga_isi(b),
            "diskon": b.diskon, "berat": "" if berat is None else f"{berat.normalize():f}".replace(".", ","),
            "ongkir": ribuan(b.ongkir_isi) if b.ongkir_isi else "", "tempat": di if tempat else "",
            "kunci": kunci.get(b.id, ""),
        })
    return hasil


@perlu("pengaturan")
def pengaturan(request):
    atur = Pengaturan.ambil()
    if request.method == "POST":
        aksi = request.POST.get("aksi")
        try:
            if aksi == "tarif":
                mulai = svc.baca_tanggal(request.POST.get("mulai"), wajib=True, label="Tanggal mulai berlaku")
                try:
                    persen = Decimal(str(request.POST.get("persen") or "").replace(",", ".").replace("%", "").strip())
                except InvalidOperation:
                    raise Tolak("Persen harus angka, misalnya 11.") from None
                if not Decimal(0) < persen < Decimal(50):
                    raise Tolak("Persen di luar batas wajar.")
                TarifPPN.objects.update_or_create(mulai=mulai, defaults={
                    "persen": persen, "catatan": layanan.rapikan_teks(request.POST.get("catatan"))[:200]})
                layanan.catat(request.user, objek="pengaturan", kolom="tarif_ppn", baru=f"{persen}% sejak {mulai}")
                messages.success(request, "Tarif tersimpan.")
            elif aksi == "hapus_tarif":
                tarif = get_object_or_404(TarifPPN, pk=request.POST.get("id"))
                layanan.catat(request.user, aksi="hapus", objek="pengaturan", kolom="tarif_ppn",
                              lama=f"{tarif.persen}% sejak {tarif.mulai}")
                tarif.delete()
                messages.success(request, "Tarif dihapus.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:pengaturan")
    return render(request, "master/pengaturan.html", {
        "menu": "pengaturan", "atur": atur, "daftar_tarif": TarifPPN.objects.all(),
        "semua_toko": Toko.objects.all(),
    })


@perlu("pembelian")
def foto(request, foto_id):
    from django.core.files.storage import default_storage
    from django.http import FileResponse, Http404
    from master.models import FotoPembelian
    berkas = get_object_or_404(FotoPembelian, pk=foto_id)
    if not default_storage.exists(berkas.object_key):
        raise Http404("Berkas foto tidak ada di server ini.")
    return FileResponse(default_storage.open(berkas.object_key, "rb"), content_type=berkas.content_type)
