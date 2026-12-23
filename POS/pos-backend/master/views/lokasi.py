from django.contrib import messages
from django.http import HttpResponse
from datetime import timedelta
from django.utils import timezone
from django.core.paginator import Paginator
from django.db.models import Exists, F, IntegerField, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce, Lower
from django.shortcuts import get_object_or_404, redirect, render

from pos.models import Item

from master.layanan import rak as svc_rak
from master.layanan.satuan import baca_qty
from master.layanan import inti as layanan
from master.layanan import lokasi as svc
from master.layanan import stok_excel
from master.akun.akses import hak_pengguna, perlu
from master.layanan.inti import Tolak
from master.models import Impor, Lokasi, MutasiLokasi, Rak, StokLokasi, VarianInfo
from master.views.utama import KOLOM_NILAI, _qs_tanpa, _saring_barang, halaman_alami, kunci_alami

PER_HALAMAN = 100


def _kirim_excel(isi, awalan):
    respons = HttpResponse(isi, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    respons["Content-Disposition"] = f'attachment; filename="{awalan}_{timezone.localtime():%Y%m%d_%H%M}.xlsx"'
    return respons


@perlu("lihat_stok")
def stok_impor(request):
    """Unggah berkas export stok, lalu tampilkan pratinjaunya."""
    hak = hak_pengguna(request.user)
    if request.method == "POST":
        berkas = request.FILES.get("berkas")
        if not berkas:
            messages.error(request, "Pilih berkas Excel dulu.")
            return redirect("master:stok_impor")
        try:
            isi = stok_excel.baca_berkas(berkas, hak)
        except Tolak as tolak:
            messages.error(request, str(tolak))
            return redirect("master:stok_impor")
        objek = Impor.objects.create(pengguna=request.user, nama_berkas=berkas.name[:255], isi=isi)
        return redirect("master:stok_impor_pratinjau", impor_id=objek.id)
    riwayat = [i for i in Impor.objects.select_related("pengguna")[:60] if i.isi.get("jenis") == stok_excel.JENIS][:15]
    return render(request, "master/stok_impor.html", {"menu": "stok_lokasi", "riwayat": riwayat})


@perlu("lihat_stok")
def stok_impor_pratinjau(request, impor_id):
    hak = hak_pengguna(request.user)
    objek = get_object_or_404(Impor, pk=impor_id)
    if objek.isi.get("jenis") != stok_excel.JENIS:
        return redirect("master:impor_pratinjau", impor_id=objek.id)
    if request.method == "POST" and objek.status == "pratinjau":
        try:
            if request.POST.get("aksi") == "terapkan":
                hasil = stok_excel.terapkan(objek, request.user, hak)
                messages.success(request, f"Diterapkan: {hasil['total']} stok total dan {hasil['gudang']} jumlah gudang diubah.")
            else:
                objek.status = "batal"
                objek.save(update_fields=["status"])
                messages.info(request, "Impor dibatalkan. Tidak ada yang berubah.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:stok_impor_pratinjau", impor_id=objek.id)
    baris = stok_excel.pratinjau(objek.isi) if objek.status == "pratinjau" else []
    return render(request, "master/stok_impor_pratinjau.html", {
        "menu": "stok_lokasi", "impor": objek, "isi": objek.isi, "baris": baris[:500], "jumlah": len(baris),
        "toko_minus": sum(1 for b in baris if b["toko_baru"] < 0 <= b["toko_lama"]),
        "gudang_minus": sum(1 for b in baris if b["gudang_minus"]),
    })


@perlu("lihat_stok")
def daftar(request):
    hak = hak_pengguna(request.user)
    svc.lokasi_toko()
    if request.method == "POST":
        try:
            aksi = request.POST.get("aksi")
            if aksi == "simpan":
                lain = {"pic": request.POST["pic"]} if "pic" in request.POST else {}
                if "kelompok" in request.POST:
                    lain["kelompok"] = request.POST["kelompok"]
                svc.simpan_lokasi(request.user, hak=hak, id=request.POST.get("id") or None,
                                  kode=request.POST.get("kode"), nama=request.POST.get("nama"),
                                  keterangan=request.POST.get("keterangan"), urutan=request.POST.get("urutan"), **lain)
                messages.success(request, "Lokasi tersimpan.")
            elif aksi == "urutkan":
                svc.urutkan(request.user, request.POST.getlist("id"), hak=hak)
                if request.headers.get("X-Requested-With") == "fetch":
                    from django.http import JsonResponse
                    return JsonResponse({"ok": True})
            elif aksi == "aktif":
                svc.ubah_aktif(request.user, get_object_or_404(Lokasi, pk=request.POST.get("id")), hak=hak)
                messages.success(request, "Status lokasi diubah.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:lokasi")
    daftar = svc.ringkasan_lokasi()
    return render(request, "master/lokasi.html", {"menu": "lokasi", "daftar": daftar, "grup": svc.kelompok_lokasi(daftar),
                                                  "nama_kelompok": sorted({d["lokasi"].kelompok for d in daftar} - {""})})


def _total_gudang():
    """Jumlah yang secara sistem ada di gudang, dikurangi yang sudah terjual tapi belum diambil.
    Stok Toko = total - nilai ini."""
    from master.models import PermintaanAmbil
    gudang = Coalesce(Subquery(
        StokLokasi.objects.filter(varian__item_name=OuterRef("item_name"), varian__variant=OuterRef("variant"))
        .values("varian").annotate(s=Sum("jumlah")).values("s")[:1],
        output_field=IntegerField()), Value(0))
    pesan = Coalesce(Subquery(
        PermintaanAmbil.objects.filter(status="menunggu", varian__item_name=OuterRef("item_name"),
                                       varian__variant=OuterRef("variant"))
        .values("varian").annotate(s=Sum("jumlah")).values("s")[:1],
        output_field=IntegerField()), Value(0))
    return gudang - pesan


@perlu("lihat_stok")
def stok(request):
    hak = hak_pengguna(request.user)
    layanan.pastikan_info()
    toko = svc.lokasi_toko()
    gudang = svc.gudang_aktif()
    if request.GET.get("export") == "1":
        return _kirim_excel(stok_excel.buat_workbook(_saring_barang(request, hak)), "stok")
    qs = _saring_barang(request, hak).annotate(di_gudang=_total_gudang())
    g = request.GET
    if g.get("lokasi"):
        if g["lokasi"] == str(toko.id):
            qs = qs.filter(in_stock__gt=F("di_gudang"))
        else:
            qs = qs.filter(Exists(StokLokasi.objects.filter(
                varian__item_name=OuterRef("item_name"), varian__variant=OuterRef("variant"),
                lokasi_id=g["lokasi"]).exclude(jumlah=0)))
    if g.get("toko") == "minus":
        qs = qs.filter(in_stock__lt=F("di_gudang"))
    elif g.get("toko") == "semua_gudang":
        qs = qs.filter(di_gudang__gt=0, in_stock=F("di_gudang"))
    halaman = halaman_alami(qs, (*KOLOM_NILAI, "di_gudang"), PER_HALAMAN, g.get("hal"),
                            layanan.rapikan_teks(g.get("q")))
    barang = list(halaman.object_list)
    info = {(v.item_name, v.variant): v for v in VarianInfo.objects.filter(
        item_name__in={b["item_name"] for b in barang}).select_related("rak__tempat")}
    per_varian = svc.jumlah_gudang(v.id for v in info.values())
    for b in barang:
        v = info.get((b["item_name"], b["variant"]))
        b["id"] = v.id if v else None
        b["rak"] = v.rak if v else None
        b["v"] = v   # satuan meter/kg: angka tampil per satuan
        jumlah = per_varian.get(v.id, {}) if v else {}
        b["kolom"] = [jumlah.get(l.id, 0) for l in gudang]
        b["toko"] = (b["in_stock"] or 0) - b["di_gudang"]
    semua = Item.objects.annotate(di_gudang=_total_gudang())
    # Kategori per gudang (21 Des 2026): setelah opname, isi tiap gudang = barang yang stoknya ada di sana.
    # Tidak perlu diatur manual; selalu mengikuti stok per lokasi terbaru.
    kategori_lokasi, lokasi_pilih = [], None
    if str(g.get("lokasi") or "").isdigit():
        from django.db.models import Count
        lokasi_pilih = Lokasi.objects.filter(pk=g["lokasi"]).first()
        dasar = semua.filter(in_stock__gt=F("di_gudang")) if g["lokasi"] == str(toko.id) else Item.objects.filter(
            Exists(StokLokasi.objects.filter(varian__item_name=OuterRef("item_name"), varian__variant=OuterRef("variant"),
                                             lokasi_id=g["lokasi"]).exclude(jumlah=0)))
        kategori_lokasi = sorted(((r["category"] or "", r["n"]) for r in
                                  dasar.values("category").annotate(n=Count("item_name")).order_by()),
                                 key=lambda x: (not x[0], kunci_alami(x[0])))
    return render(request, "master/stok_lokasi.html", {
        "kategori_lokasi": kategori_lokasi, "lokasi_pilih": lokasi_pilih,
        "qs_tanpa_kategori": _qs_tanpa(request, "kategori", "hal"),
        "menu": "stok_lokasi", "barang": barang, "halaman": halaman, "g": g, "gudang": gudang, "toko": toko,
        "qs_halaman": _qs_tanpa(request, "hal"),
        "jumlah_minus": semua.filter(in_stock__lt=F("di_gudang")).count(),
        "daftar_lokasi": Lokasi.objects.filter(aktif=True),
        "daftar_kategori": sorted(set(Item.objects.values_list("category", flat=True).distinct()), key=kunci_alami),
        "daftar_rak": Rak.objects.select_related("tempat", "ruang"),
    })


@perlu("lihat_stok")
def pindah(request, varian_id):
    hak = hak_pengguna(request.user)
    info = get_object_or_404(VarianInfo, pk=varian_id, sampah__isnull=True)
    if request.method == "POST":
        try:
            svc.pindah(request.user, info, hak=hak,
                       dari=get_object_or_404(Lokasi, pk=request.POST.get("dari")),
                       ke=get_object_or_404(Lokasi, pk=request.POST.get("ke")),
                       jumlah=baca_qty(request.POST.get("jumlah"), info), catatan=request.POST.get("catatan", ""))
            messages.success(request, "Stok dipindah.")
            kembali = request.POST.get("kembali") or ""
            if kembali.startswith("/") and not kembali.startswith("//"):
                return redirect(kembali)
            return redirect("master:stok_lokasi")
        except Tolak as tolak:
            messages.error(request, str(tolak))
    baris = Item.objects.filter(item_name=info.item_name, variant=info.variant).values("in_stock").first()
    if baris is None:
        messages.error(request, "Barang ini tidak ada di tabel kasir.")
        return redirect("master:stok_lokasi")
    rinci = svc.rincian(info, total=baris["in_stock"] or 0)
    daftar = [{"lokasi": l, "jumlah": rinci.get(l.id, 0)} for l in Lokasi.objects.all()
              if l.aktif or rinci.get(l.id)]
    return render(request, "master/stok_lokasi_pindah.html", {
        "menu": "stok_lokasi", "info": info, "total": baris["in_stock"] or 0, "daftar": daftar,
        "aktif": [d for d in daftar if d["lokasi"].aktif],
        "kosong": not any(d["jumlah"] for d in daftar),
        "riwayat": MutasiLokasi.objects.filter(varian=info).select_related("dari", "ke")[:30],
        "kembali": request.GET.get("kembali", ""),
    })


# ---------------------------------------------------------------------------
# Hitung acak oleh pemilik
# ---------------------------------------------------------------------------


@perlu("opname")
def hitung_acak(request):
    from master.layanan import hitung_acak as svc_acak
    from master.models import HitungAcak
    hak = hak_pengguna(request.user)
    if request.method == "POST":
        try:
            h = svc_acak.mulai(request.user, lokasi=svc.baca(request.POST.get("lokasi")),
                               jumlah=request.POST.get("jumlah"), hak=hak)
            return redirect("master:hitung_acak_detail", h.id)
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:hitung_acak")
    daftar = list(HitungAcak.objects.select_related("lokasi").prefetch_related("baris")[:50])
    for h in daftar:
        semua = list(h.baris.all())
        h.n = len(semua)
        h.beda = sum(1 for b in semua if b.selisih)
        h.kurang = sum(-b.selisih for b in semua if b.selisih and b.selisih < 0)
    return render(request, "master/hitung_acak.html", {
        "menu": "hitung_acak", "daftar": daftar, "pilihan": svc.pilihan(),
    })


@perlu("opname")
def hitung_acak_detail(request, h_id):
    from master.layanan import hitung_acak as svc_acak
    from master.models import HitungAcak
    hak = hak_pengguna(request.user)
    h = get_object_or_404(HitungAcak.objects.select_related("lokasi"), pk=h_id)
    if request.method == "POST":
        aksi = request.POST.get("aksi")
        try:
            if aksi == "simpan":
                svc_acak.simpan(request.user, h, request.POST)
                messages.success(request, "Hitungan tersimpan.")
            elif aksi == "selesai":
                svc_acak.selesai(request.user, h, request.POST)
                messages.success(request, "Selesai. Bandingkan dengan stok sistem di bawah.")
            elif aksi == "terapkan":
                n = svc_acak.terapkan(request.user, h, request.POST.getlist("baris"), hak=hak)
                messages.success(request, f"{n} baris diterapkan ke stok.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:hitung_acak_detail", h.id)
    baris = list(h.baris.select_related("varian__rak"))
    baris.sort(key=lambda b: (kunci_alami(b.varian.item_name), kunci_alami(b.varian.variant)))
    return render(request, "master/hitung_acak_detail.html", {"menu": "hitung_acak", "h": h, "baris": baris})


# ---------------------------------------------------------------------------
# Tiket admin (sisi pemilik)
# ---------------------------------------------------------------------------


@perlu("kelola_lokasi")
def tiket_daftar(request, baru=False):
    """Tugas karyawan: daftar (dikelompokkan per keadaan) atau formulir buka tugas baru (baru=True)."""
    from datetime import timedelta

    from django.contrib.auth import get_user_model
    from django.utils import timezone

    from master.layanan import tiket as svc_tiket
    from master.models import Tiket
    hak = hak_pengguna(request.user)
    if request.method == "POST":
        try:
            from django.db import transaction
            from master.layanan.rak import uraikan
            untuk = get_user_model().objects.filter(pk=request.POST.get("untuk") or 0, is_active=True).first()
            jenis = request.POST.get("jenis") or "lokasi"
            # Hitung stok boleh banyak lokasi sekaligus (21 Des 2026): satu tugas per lokasi, rak yang dipilih dibagi
            # ke lokasinya masing-masing (rak tanpa lokasi ikut semua); lokasi tanpa rak terpilih = semua raknya.
            daftar_lokasi = [x for x in request.POST.getlist("lokasi") if x] if jenis == "hitung" else []
            kode_rak = uraikan(request.POST.getlist("rak"))
            tempat = dict(Rak.objects.filter(kode__in=kode_rak).values_list("kode", "tempat_id"))
            nama_lokasi = dict(Lokasi.objects.filter(pk__in=[x for x in daftar_lokasi if x.isdigit()]).values_list("pk", "nama"))
            tujuan = request.POST.get("tujuan")
            # Banyak tempat: "Semua tempat wajib dihitung" (bawaan tercentang, 23 Des 2026).
            wajib = not (len(daftar_lokasi) > 1 and request.POST.get("wajib", "1") == "0")
            dibuat = []
            with transaction.atomic():
                for lid in daftar_lokasi or [None]:
                    banyak = len(daftar_lokasi) > 1
                    rak_sini = ([k for k in kode_rak if tempat.get(k) is None or str(tempat.get(k)) == str(lid)]
                                if banyak else request.POST.getlist("rak"))
                    judul = (f"Hitung stok di {nama_lokasi.get(int(lid) if str(lid).isdigit() else 0, '')}" if banyak and request.POST.get("tujuan_auto") == "1"
                             else tujuan)
                    dibuat.append(svc_tiket.buka(
                        request.user, posisi=request.POST.get("posisi", "1") != "0", untuk=untuk, tujuan=judul,
                        lingkup=request.POST.get("lingkup"), batas=request.POST.get("batas"), hak=hak,
                        mulai=request.POST.get("mulai") or None, jenis=jenis, izin=request.POST.getlist("izin"),
                        kategori=request.POST.getlist("kategori"), brand=request.POST.getlist("brand"),
                        lokasi=lid, rak=rak_sini, sesi=_sesi_dari(request.POST.get("sesi"), jenis), wajib=wajib))
                # Satu tugas untuk banyak tempat (22 Des 2026): tiap tempat tetap satu tiket, ditandai satu grup.
                svc_tiket.jadikan_grup(dibuat)
            t = dibuat[0]
            nama = t.untuk.first_name or t.untuk.username
            if len(dibuat) > 1:
                messages.success(request, f"Tugas hitung #{t.id} dibuka untuk {nama}: {len(dibuat)} tempat ("
                                          + ", ".join(nama_lokasi.get(int(x) if x.isdigit() else 0, x) for x in daftar_lokasi) + ")."
                                          + ("" if wajib else " Tempat yang tidak sempat dihitung boleh dilewati."))
            else:
                messages.success(request, f"Tugas #{t.id} dibuka untuk {nama}.")
            for x in dibuat:
                peringatan = svc_tiket.peringatan_pic(x)
                if peringatan:
                    messages.warning(request, peringatan)
            if t.sesi_id:
                return redirect("master:opname_sesi", sesi_id=t.sesi_id)
        except Tolak as tolak:
            messages.error(request, str(tolak))
            if baru:
                return redirect("master:tiket_baru")
        return redirect("master:tiket")
    from pos.models import Item
    from master.layanan.inti import kunci_alami
    admin = []
    for u in get_user_model().objects.filter(is_active=True).order_by("first_name", "username"):
        h = hak_pengguna(u)
        jenis = svc_tiket.jenis_untuk(h) if "gudang" in h and not u.is_superuser else []
        if jenis:
            admin.append({"u": u, "jenis": " ".join(jenis), "izin": " ".join(svc_tiket.izin_barang_untuk(h))})
    if baru:
        return render(request, "master/tiket_baru.html", {
            "menu": "tiket", "admin": admin, "izin_barang": Tiket.IZIN_BARANG,
            "daftar_kategori": sorted({k for k in Item.objects.values_list("category", flat=True).distinct() if k}, key=kunci_alami),
            "daftar_brand": sorted({b for b in Item.objects.values_list("brand", flat=True).distinct() if b}, key=kunci_alami),
            "pilihan_lokasi": svc.pilihan(), "daftar_rak": Rak.objects.select_related("tempat", "ruang"), "pilihan_rak": svc_rak.pilihan_tugas(),
            "batas_awal": (timezone.localtime() + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M"),
            "sesi_buka": _sesi_dari("buka"), "sesi_pilih": request.GET.get("sesi", ""),
        })
    daftar = list(Tiket.objects.select_related("untuk").prefetch_related("baris", "usulan")[:120])
    # Tempat lain dari tugas banyak tempat yang terpotong batas 120 ikut diambil (22 Des 2026).
    grup = {t.grup for t in daftar if t.grup}
    if grup:
        daftar += list(Tiket.objects.select_related("untuk").prefetch_related("baris", "usulan")
                       .filter(grup__in=grup).exclude(pk__in=[t.pk for t in daftar]))
    for t in daftar:
        t.jumlah_usulan = (len(t.usulan.all()) if t.jenis == "barang" else t.hitungan.count() if t.sesi_id else
                           (t.opname.baris.count() if t.jenis == "hitung" and hasattr(t, "opname") else len(t.baris.all())))
    # Tugas banyak tempat tampil satu baris (22 Des 2026); laporan tiap tempat ada di baris rinciannya.
    from master.layanan import tiket as svc_tiket
    daftar = svc_tiket.satukan_baris(daftar)
    acc = [t for t in daftar if t.keadaan == 0]      # termasuk pengajuan karyawan (21 Nov 2026)
    jalan = [t for t in daftar if t.keadaan == 1]
    lewat = [t for t in daftar if t.keadaan == 2]
    selesai = [t for t in daftar if t.keadaan == 3][:40]
    kelompok = [("Menunggu ACC kamu", acc, "Tidak ada yang menunggu ACC."),
                ("Sedang dikerjakan", jalan, "Tidak ada tugas yang sedang berjalan.")]
    if lewat:
        kelompok.append(("Lewat batas waktu", lewat, ""))
    kelompok.append(("Sudah selesai", selesai, "Belum ada."))
    return render(request, "master/tiket.html", {"menu": "tiket", "admin": admin, "kelompok": kelompok})


def _sesi_dari(nilai, jenis="hitung"):
    """Sesi opname yang sedang buka, kalau formulir memilihnya (tugas hitung saja)."""
    from master.layanan.sesi_opname import sesi_buka
    if jenis != "hitung" or not nilai:
        return None
    s = sesi_buka()
    return s if s is not None and (nilai == "buka" or str(s.pk) == str(nilai)) else None


@perlu("kelola_lokasi")
def tiket_detail(request, tiket_id):
    from master.layanan import tiket as svc_tiket
    from master.models import Tiket
    hak = hak_pengguna(request.user)
    t = get_object_or_404(Tiket.objects.select_related("untuk"), pk=tiket_id)
    if t.jenis == "barang":
        return _tiket_barang_detail(request, t, hak)
    if t.jenis == "hitung":
        return _tiket_hitung_detail(request, t, hak)
    if request.method == "POST":
        aksi = request.POST.get("aksi")
        try:
            if aksi == "terapkan":
                ok, gagal = svc_tiket.terapkan(request.user, t, request.POST, hak=hak)
                (messages.warning if gagal else messages.success)(
                    request, f"{ok} usulan diterapkan." + (f" {gagal} gagal, lihat kolom hasil." if gagal else ""))
            elif aksi == "terima":
                svc_tiket.terima_pengajuan(request.user, t, batas=request.POST.get("batas"), hak=hak)
                messages.success(request, "Pengajuan diterima. Tugasnya sudah terbuka untuk karyawan.")
            elif aksi == "tolak":
                svc_tiket.tolak(request.user, t, request.POST.get("alasan"), hak=hak)
                messages.info(request, "Tiket ditolak.")
            elif aksi == "batal":
                svc_tiket.batalkan(request.user, t, hak=hak)
                messages.info(request, "Tiket dibatalkan.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:tiket_detail", t.id)
    baris = list(t.baris.select_related("varian__rak", "rak__tempat", "dari", "ke"))
    for b in baris:
        if b.jenis == "pindah":
            b.stok_asal = svc.stok_di(b.varian, b.dari)
    return render(request, "master/tiket_detail.html", {
        "batas_awal": (timezone.localtime() + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M"),
        "menu": "tiket", "t": t, "baris": baris, "pilihan_lokasi": svc.pilihan(),
    })


def _ringkasan_tugas(t):
    """Isi panel ringkasan tugas: izin, lokasi, dan lingkup lengkap (tidak dipotong), plus jumlah barang."""
    from master.models import Tiket
    s = t.saring or {}
    if t.jenis == "barang":
        from master.layanan import tiket_barang as svc_barang
        label = dict(Tiket.IZIN_BARANG)
        return {"izin": [label[k] for k in t.izin if k in label], "lokasi": "",
                "lingkup": [("Kategori", s.get("kategori") or [], "Semua kategori"),
                            ("Brand", s.get("brand") or [], "Semua brand")],
                "jumlah_barang": svc_barang._barang(t).count()}
    if t.jenis == "hitung":
        from master.layanan import opname as svc_opname
        l = svc_opname.lokasi_tugas(t)
        kosong = "" if (s.get("rak") or s.get("kategori")) else "Semua barang aktif"
        return {"izin": ["Hitung stok (buta: stok sistem tidak terlihat)"], "izin_judul": "Pekerjaan", "lokasi": l.nama if l else "",
                "lingkup": [("Rak", s.get("rak") or [], kosong or "-"), ("Kategori", s.get("kategori") or [], kosong or "-")],
                "jumlah_barang": svc_opname.lingkup_tugas(t).count()}
    return {}


def _tiket_hitung_detail(request, t, hak):
    """Tugas hitung: hasilnya diperiksa di Stok opname. Di sini hanya status, teruskan, tolak, batal; tugas banyak
    tempat: lepas tempat yang belum dihitung, atau pilih tempat yang diteruskan setelah lewat batas."""
    from master.layanan import opname as svc_opname
    from master.layanan import tiket as svc_tiket
    from master.models import Opname, Tiket
    if t.sesi_id:
        return redirect("master:opname_sesi", sesi_id=t.sesi_id)
    op = Opname.objects.filter(tiket=t).first()
    if request.method == "POST":
        aksi = request.POST.get("aksi")
        try:
            if aksi == "teruskan":
                op = svc_opname.teruskan_tugas(request.user, t, hak=hak)
                return redirect("master:opname_detail", opname_id=op.id)
            elif aksi == "lepas":
                # Tugas banyak tempat (23 Des 2026): tempat yang belum dihitung dilepas supaya tempat lain bisa dikirim.
                a = Tiket.objects.filter(pk=request.POST.get("tempat") or 0, grup=t.grup).first() if t.grup else None
                if a is None:
                    raise Tolak("Tempat itu bukan bagian tugas ini.")
                svc_tiket.lewati(request.user, a, oleh_pemilik=True, hak=hak)
                messages.success(request, f"{svc_tiket.nama_tempat(a)} dilepas dari tugas #{t.grup}: tidak dihitung, "
                                          "stoknya tidak berubah. Tempat lain bisa dikirim tanpa menunggunya.")
            elif aksi == "teruskan_grup":
                diteruskan, ditutup = svc_opname.putuskan_grup(request.user, t, request.POST.getlist("ambil"), hak=hak)
                tutup = f" {', '.join(svc_tiket.nama_tempat(a) for a in ditutup)} ditutup." if ditutup else ""
                if len(diteruskan) == 1:
                    messages.success(request, f"Hitungan {diteruskan[0].lokasi.nama if diteruskan[0].lokasi_id else ''} "
                                              f"diteruskan ke Stok opname.{tutup}")
                    return redirect("master:opname_detail", opname_id=diteruskan[0].id)
                if diteruskan:
                    messages.success(request, f"{len(diteruskan)} tempat diteruskan ke Stok opname.{tutup}")
                    return redirect("master:opname")
                messages.info(request, f"Tidak ada yang diteruskan.{tutup}")
            elif aksi == "terima":
                svc_tiket.terima_pengajuan(request.user, t, batas=request.POST.get("batas"), hak=hak)
                messages.success(request, "Pengajuan diterima. Tugasnya sudah terbuka untuk karyawan.")
            elif aksi == "tolak":
                svc_tiket.tolak(request.user, t, request.POST.get("alasan"), hak=hak)
                messages.info(request, "Tugas ditolak.")
            elif aksi == "batal":
                svc_tiket.batalkan(request.user, t, hak=hak)
                messages.info(request, "Tugas dibatalkan.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:tiket_detail", t.id)
    if op is not None and op.status != "draf":
        return redirect("master:opname_detail", opname_id=op.id)
    saudara = svc_tiket.saudara(t)
    return render(request, "master/tiket_hitung.html", {
        "saudara": saudara, "grup": svc_tiket.keadaan_grup(saudara) if saudara else None,
        "batas_awal": (timezone.localtime() + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M"),
        "menu": "tiket", "t": t, "op": op, "jumlah": op.baris.count() if op else 0,
        "lingkup_teks": svc_opname.lingkup_teks(t), "ringkas": _ringkasan_tugas(t),
    })


def _tiket_barang_detail(request, t, hak):
    """ACC tiket data barang: semua usulan tercentang di awal, dengan tanda yang perlu dilihat."""
    from master.layanan import tiket as svc_tiket
    from master.layanan import tiket_barang as svc_barang
    if request.method == "POST":
        aksi = request.POST.get("aksi")
        try:
            if aksi == "terapkan":
                ok, gagal, tolak = svc_barang.terapkan(request.user, t, request.POST, hak=hak)
                (messages.warning if gagal else messages.success)(
                    request, f"{ok} usulan diterapkan, {tolak} tidak di-ACC." + (f" {gagal} gagal, lihat kolom hasil." if gagal else ""))
            elif aksi == "terima":
                svc_tiket.terima_pengajuan(request.user, t, batas=request.POST.get("batas"), hak=hak)
                messages.success(request, "Pengajuan diterima. Tugasnya sudah terbuka untuk karyawan.")
            elif aksi == "tolak":
                svc_tiket.tolak(request.user, t, request.POST.get("alasan"), hak=hak)
                messages.info(request, "Tiket ditolak.")
            elif aksi == "batal":
                svc_tiket.batalkan(request.user, t, hak=hak)
                messages.info(request, "Tiket dibatalkan.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:tiket_detail", t.id)
    try:
        batas_persen = max(1, min(500, int(request.GET.get("persen") or svc_barang.BATAS_PERSEN)))
    except ValueError:
        batas_persen = svc_barang.BATAS_PERSEN
    baris = svc_barang.rincian(t, lihat_modal="lihat_modal" in hak, batas_persen=batas_persen)
    return render(request, "master/tiket_barang.html", {
        "menu": "tiket", "t": t, "baris": baris, "batas_persen": batas_persen,
        "lihat_modal": "lihat_modal" in hak, "jumlah_tanda": sum(1 for b in baris if b["tanda"]),
        "izin_teks": svc_barang.izin_teks(t), "lingkup_teks": svc_barang.lingkup_teks(t),
        "ringkas": _ringkasan_tugas(t),
    })


# ---------------------------------------------------------------------------
# Barang diambil dari gudang (pemilik)
# ---------------------------------------------------------------------------


@perlu("lihat_stok")
def ambil(request):
    from django.db.models import F as F_
    from master.models import PermintaanAmbil
    from master.views.gudang import _kelompok_ambil, _konfirmasi_kelompok
    if request.method == "POST":
        if "ubah_stok" not in hak_pengguna(request.user):
            messages.error(request, "Akun ini tidak boleh mengonfirmasi barang diambil.")
        else:
            try:
                ref, n = _konfirmasi_kelompok(request, oleh_pemilik=True)
                messages.success(request, f"{ref}: {n} barang dikonfirmasi diambil (oleh pemilik).")
            except Tolak as tolak:
                messages.error(request, str(tolak))
        return redirect("master:ambil")
    riwayat = PermintaanAmbil.objects.exclude(status="menunggu").select_related("lokasi", "diambil_lokasi", "varian")
    if request.GET.get("beda") == "1":
        riwayat = riwayat.filter(status="diambil").exclude(diambil_jumlah=F_("jumlah"))
    return render(request, "master/ambil.html", {
        "menu": "ambil", "g": request.GET,
        "kelompok": _kelompok_ambil(PermintaanAmbil.objects.filter(status="menunggu")),
        "gudang": [l for l in svc.pilihan() if l.jenis == "gudang"],
        "riwayat": riwayat.order_by("-diambil_waktu", "-id")[:200],
        "jumlah_beda": PermintaanAmbil.objects.filter(status="diambil").exclude(diambil_jumlah=F_("jumlah")).count(),
    })


@perlu("opname")
def laporan_selisih(request):
    from datetime import timedelta
    from django.utils import timezone
    from master.layanan import selisih
    from master.layanan.pembelian import baca_tanggal
    hari_ini = timezone.localdate()
    try:
        dari = baca_tanggal(request.GET.get("dari"), label="Dari") or hari_ini - timedelta(days=90)
        sampai = baca_tanggal(request.GET.get("sampai"), label="Sampai") or hari_ini
    except Tolak as tolak:
        messages.error(request, str(tolak))
        dari, sampai = hari_ini - timedelta(days=90), hari_ini
    return render(request, "master/laporan_selisih.html", {
        "menu": "laporan_selisih", "dari": dari, "sampai": sampai, "r": selisih.ringkas(dari, sampai),
        "lihat_nilai": "lihat_modal" in hak_pengguna(request.user),
    })
