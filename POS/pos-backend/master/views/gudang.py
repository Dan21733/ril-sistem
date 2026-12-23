"""Halaman kepala gudang (/gudang/).

Aturan yang dipegang di sini: tidak ada harga, modal, stok sistem, atau nama
supplier yang dikirim ke halaman mana pun. Yang tampil hanya nomor pesanan,
nama barang, rak, dan jumlah yang dipesan atau yang ia isi sendiri.
"""
from django.contrib import messages
from django.db.models import Count, Q
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from pos.models import Item

from master.layanan import bukadus
from master.layanan import inti as layanan
from master.layanan import opname
from master.layanan import pembelian as svc
from master.akun.akses import perlu
from master.layanan.inti import Tolak
from master.models import BukaDus, ItemInfo, Konversi, Opname, Pembelian, Rak, Tiket, VarianInfo
from master.views.utama import kunci_alami

BATAS_HASIL = 80


def _toko(request):
    """Toko yang sedang dikerjakan staf. Hanya toko yang diizinkan untuk akunnya (menu Pengguna)."""
    from master.layanan.toko import toko_gudang
    t = toko_gudang(request)
    if t is None:
        raise PermissionDenied("Akun ini belum diberi akses ke toko mana pun.")
    return t


def _hanya_toko_stok(request):
    """Menu stok per lokasi, tiket, dan ambil barang hanya untuk toko yang memegang stok kasir."""
    from master.layanan.toko import utama
    t, u = _toko(request), utama()
    if u is None or t.pk != u.pk:
        messages.info(request, f"Menu ini hanya untuk {getattr(u, 'nama', 'toko yang memegang stok kasir')}.")
        return redirect("gudang:beranda")
    return None


def _lokasi(request, toko):
    """Lokasi yang sedang dihitung (hanya toko yang memegang stok kasir). Dipilih lewat ?lokasi=, diingat di sesi."""
    from master.layanan import lokasi as svc_lokasi
    if not toko.stok_di_kasir:
        return None
    if request.GET.get("lokasi"):
        try:
            request.session["gudang_lokasi"] = svc_lokasi.baca(request.GET["lokasi"]).pk
        except Tolak:
            pass
    try:
        return svc_lokasi.baca(request.session.get("gudang_lokasi"))
    except Tolak:
        return svc_lokasi.lokasi_toko()


from master.akun.akses import HAK_TIKET_BARANG, HAK_TIKET_LOKASI, HAK_TUGAS

@perlu("gudang")
def panduan(request):
    """Cara kerja tiap menu (SOP), hanya bagian yang sesuai hak akun ini. Halaman lain dibuat tanpa penjelasan panjang."""
    return render(request, "gudang/panduan.html", {"menu": "panduan"})


@perlu("gudang_datang")
def datang(request):
    return redirect("gudang:tiket")


def _pesanan_ditunggu(toko, user):
    """PO yang ditugaskan ke akun ini untuk diterima (penerima = PIC lokasi tujuan atau pilihan pemilik)."""
    pesanan = list(Pembelian.objects.filter(status="dibuat", toko=toko, penerima=user).prefetch_related("baris")
                   .annotate(n=Count("baris")).filter(n__gt=0).order_by("tanggal_pesan", "id"))
    for p in pesanan:
        # Nama supplier dirahasiakan dari gudang: pesanan dikenali dari nomor dan isinya.
        nama = list(dict.fromkeys(b.item_name for b in p.baris.all()))
        p.ringkas = ", ".join(nama[:3]) + (f", dan {len(nama) - 3} barang lain" if len(nama) > 3 else "")
    return pesanan


@perlu("gudang_datang")
def datang_detail(request, po_id):
    """Terima barang tanpa melihat jumlah pesanan (terima buta), lalu hitung ulang yang beda."""
    po = get_object_or_404(Pembelian, pk=po_id, status="dibuat", penerima=request.user)
    if request.method == "POST":
        aksi = request.POST.get("aksi") or "catat"
        try:
            if aksi == "tambah_lain":
                svc.tambah_di_luar_pesanan(request.user, po, varian_id=request.POST.get("varian_id"),
                                           jumlah=request.POST.get("jumlah"))
                messages.success(request, "Ditambahkan sebagai barang di luar pesanan.")
                return redirect("gudang:datang_detail", po_id=po.id)
            if aksi == "hapus_lain":
                svc.hapus_di_luar_pesanan(request.user, po, request.POST.get("id"))
                return redirect("gudang:datang_detail", po_id=po.id)
            hasil = svc.catat_datang_gudang(request.user, po, request.POST)
            if hasil == "ulang":
                messages.warning(request, "Beberapa barang perlu dihitung ulang. Hitung sekali lagi dengan teliti.")
                return redirect("gudang:datang_detail", po_id=po.id)
            messages.success(request, f"Barang datang untuk {po.nomor} sudah dicatat. Menunggu ACC pemilik.")
            return redirect("gudang:tiket")
        except Tolak as tolak:
            messages.error(request, str(tolak))
    from master.layanan import lokasi as svc_lokasi
    po.refresh_from_db()
    ulang = set(po.hitung_ulang or [])
    baris = list(po.baris.select_related("varian__rak__tempat"))
    if ulang:
        baris = [b for b in baris if b.id in ulang]
    for b in baris:
        # Isian tidak pernah diisi dari angka pesanan (terima buta). Barang di luar pesanan
        # diisi jumlah yang dicatat gudang sendiri.
        if request.method == "POST":
            b.isi = request.POST.get(f"terima_{b.id}", "")
        else:
            b.isi = b.jumlah_terima if (b.di_luar_pesanan and not ulang) else ""
        rak = b.varian.rak
        b.usul = request.POST.get(f"lokasi_{b.id}") or (str(b.lokasi_id) if b.lokasi_id else
                                                        (str(rak.tempat_id) if rak and rak.tempat_id else
                                                         (str(po.lokasi_id) if po.lokasi_id else "")))
    cari = layanan.rapikan_teks(request.GET.get("q"))
    hasil_cari = _cari_varian(cari, "")[0][:20] if (len(cari) >= 2 and not ulang) else []
    return render(request, "gudang/datang_detail.html", {
        "menu": "tiket", "po": po, "baris": baris, "ulang": bool(ulang), "hari_ini": timezone.localdate(),
        "kirim": request.POST, "cari": cari, "hasil_cari": hasil_cari,
        "pilihan_lokasi": svc_lokasi.pilihan() if svc.stok_ikut(po) else [],
    })


def _cari_varian(cari, rak, lokasi=None, qs=None):
    """Varian untuk dihitung: dicari lewat nama, varian, brand, alias, atau dibatasi rak (dan lingkup `qs`)."""
    qs = (qs if qs is not None else VarianInfo.objects.filter(aktif=True, sampah__isnull=True)).select_related("rak")
    if rak:
        qs = qs.filter(rak_id=rak)
    elif lokasi is not None and not cari and lokasi.jenis == "gudang":
        # Tanpa kata kunci: tampilkan barang yang raknya ada di lokasi ini.
        qs = qs.filter(rak__tempat=lokasi)
    for kata in cari.split(" "):
        if not kata:
            continue
        qs = qs.filter(
            Q(item_name__icontains=kata) | Q(variant__icontains=kata) | Q(alias_tambahan__icontains=kata)
            | Q(item_name__in=ItemInfo.objects.filter(alias__icontains=kata).values("item_name"))
            | Q(item_name__in=Item.objects.filter(brand__icontains=kata).values("item_name"))
        )
    from master.layanan import cari as svc_cari
    # Yang cocok lewat nama didahulukan SEBELUM dipotong, supaya tidak tergeser hasil alias.
    qs = qs.annotate(t=svc_cari.tingkat(cari, lain=("alias_tambahan",))).order_by("t", "item_name", "variant")
    hasil = list(qs[:BATAS_HASIL + 1])
    terpotong = len(hasil) > BATAS_HASIL
    hasil = hasil[:BATAS_HASIL]
    hasil.sort(key=lambda v: (v.t, kunci_alami(v.item_name), kunci_alami(v.variant)))
    return hasil, terpotong


@perlu("gudang_hitung")
def hitung(request):
    """Hitung stok hanya lewat tugas dari pemilik."""
    messages.info(request, "Hitung stok sekarang lewat tugas dari pemilik.")
    return redirect("gudang:tiket")


def _rak_tablet(t, lokasi):
    """Pilihan rak tugas hitung di tablet. Rak lingkup tugas didahulukan (tab "Rak tugas ini" di pemilih rak),
    sisanya "Rak lain". `di_lokasi` = rak milik lokasi tugas (bukan rak lama tanpa lokasi), untuk kemajuan rak."""
    from master.layanan import rak as svc_rak
    from master.layanan import sesi_opname as svc_sesi
    rak_tugas = set((t.saring or {}).get("rak") or [])
    daftar = [{"kode": r.kode, "nama": r.nama, "induk": r.induk, "baris": r.baris, "kolom": r.kolom,
               "ruang": r.ruang.nama if r.ruang_id else "", "ruang_urut": r.ruang.urutan if r.ruang_id else "",
               "jenis": r.jenis, "lebar": r.lebar, "tinggi": r.tinggi, "label": svc_rak.label_lengkap(r),
               "tugas": r.kode in rak_tugas, "pendek": svc_rak.kode_pendek(r),
               "pendek_induk": svc_rak.pendek_dasar(r) if r.induk else "",
               "di_lokasi": lokasi is not None and r.tempat_id == lokasi.pk}
              for r in sorted(svc_sesi.rak_lokasi(lokasi), key=lambda r: (r.kode not in rak_tugas, svc_rak.urut(r)))]
    return daftar, rak_tugas


def _simpan_tablet(user, t, isi):
    """Antrean tablet untuk satu tugas hitung: {"entri": [...], "selesai": [{rak, ya}]}.

    Dipakai halaman hitung per tugas dan halaman opname satu halaman. Tolak (tugas tidak bisa diisi lagi)
    diteruskan ke pemanggil; entri yang ditolak satu per satu masuk "gagal" tanpa menggagalkan yang lain.
    """
    from master.layanan import sesi_opname as svc_sesi
    entri, minta_selesai = isi.get("entri"), (isi.get("selesai") or []) if t.sesi_id else []
    if entri or not minta_selesai:
        hasil = svc_sesi.simpan(user, t, entri) if t.sesi_id else opname.simpan_entri(user, t, entri)
    else:
        hasil = {"ok": [], "gagal": []}
    # Rak selesai dihitung (23 Nov 2026): antrean terpisah {rak, ya}; jawabannya peta terbaru.
    if t.sesi_id:
        hasil["selesai_ok"], hasil["selesai_gagal"] = [], []
        for x in minta_selesai[:50]:
            try:
                svc_sesi.tandai_rak(user, t, x.get("rak"), bool(x.get("ya")))
                hasil["selesai_ok"].append(x.get("rak"))
            except Tolak as tolak:
                hasil["selesai_gagal"].append({"rak": x.get("rak"), "pesan": str(tolak)})
        hasil["selesai"] = svc_sesi.peta_selesai(t)
    return hasil


@perlu("gudang_hitung")
def tiket_hitung(request, tiket_id):
    """Tugas hitung di tablet: daftar barang dimuat sekali, isian dikirim berupa antrian JSON.

    Berlaku untuk tugas sesi opname (toko tutup) dan tugas hitung biasa (toko buka). Tanpa sinyal tetap bisa
    cari, pilih rak, dan mengetik; antrian terkirim saat sinyal kembali. Stok sistem tidak pernah dikirim ke
    halaman ini (hitungan buta). Tugas biasa boleh mengetik kode rak baru; raknya dibuat saat ACC.
    """
    import json

    from django.http import JsonResponse

    from master.layanan import rak as svc_rak
    from master.layanan import sesi_opname as svc_sesi
    t = get_object_or_404(Tiket.objects.select_related("sesi"), pk=tiket_id, untuk=request.user, jenis="hitung")
    if request.method == "POST":
        if request.content_type == "application/json":
            try:
                hasil = _simpan_tablet(request.user, t, json.loads(request.body or b"{}"))
            except (ValueError, AttributeError):
                return JsonResponse({"pesan": "Isi kiriman tidak terbaca."}, status=400)
            except Tolak as tolak:
                return JsonResponse({"pesan": str(tolak)}, status=409)
            return JsonResponse(hasil)
        try:
            if request.POST.get("aksi") == "kirim":
                if t.sesi_id:
                    n = svc_sesi.kirim(request.user, t, request.POST.get("dihitung_oleh", ""))
                    messages.success(request, f"Tugas #{t.id} dikirim ({n} hitungan). Terima kasih.")
                else:
                    op = opname.kirim_tugas(request.user, t, dihitung_oleh=request.POST.get("dihitung_oleh", ""))
                    messages.success(request, f"Tugas #{t.id} dikirim ({op.baris.count()} barang). "
                                              "Stok dan rak berubah setelah pemilik ACC.")
                return redirect("gudang:tiket")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("gudang:tiket_hitung", t.id)
    lokasi = opname.lokasi_tugas(t)
    daftar_rak, rak_tugas = _rak_tablet(t, lokasi)
    if request.GET.get("data") == "1":
        # Tombol "Perbarui barang" di tablet: barang, hitungan, rak, dan denah terbaru tanpa memuat ulang halaman
        # (16 Nov 2026: rak baru / kode rak yang diganti pemilik saat tugas jalan langsung terlihat).
        from master.layanan.denah import data_pemilih
        return JsonResponse({"barang": svc_sesi.barang_tablet(t) if t.bisa_diisi else [],
                             "hitungan": svc_sesi.hitungan_tugas(t) if t.sesi_id else opname.hitungan_tablet(t),
                             "rak": daftar_rak, "ada_tugas": bool(rak_tugas), "denah": data_pemilih(),
                             "ganti": svc_rak.peta_ganti(), "selesai": svc_sesi.peta_selesai(t)})
    return render(request, "gudang/sesi_hitung.html", {
        "menu": "tiket", "t": t, "lokasi": lokasi, "lingkup_teks": opname.lingkup_teks(t),
        "barang": svc_sesi.barang_tablet(t) if t.bisa_diisi else [],
        "hitungan": svc_sesi.hitungan_tugas(t) if t.sesi_id else opname.hitungan_tablet(t),
        "daftar_rak": daftar_rak,
        "rak_tugas": rak_tugas,
        "selesai": svc_sesi.peta_selesai(t),
        # Rak baru (21 Des 2026): tidak lagi diketik di hitung biasa; saat stock opname lewat menu Rak (dibuat langsung).
        "boleh_rak_baru": False,
        "boleh_tambah_rak": bool(t.sesi_id and lokasi is not None and t.bisa_diisi
                                 and lokasi.pk in {l.pk for l in svc_rak.lokasi_pic(request.user)}),
        "pindah_rak": not t.sesi_id and opname.perbarui_posisi(t),
    })


# ---------------------------------------------------------------------------
# Opname satu halaman (21 Des 2026)
# ---------------------------------------------------------------------------


def _tugas_hitung(user):
    """Tugas hitung milik karyawan yang masih terbuka, termasuk yang belum mulai atau lewat batas (tablet
    menampilkan keadaannya sendiri dari jam, jadi tetap benar tanpa sinyal). Batas terdekat dulu."""
    return list(Tiket.objects.filter(untuk=user, jenis="hitung", status="terbuka")
                .select_related("sesi").order_by("batas", "id"))


@perlu("gudang_hitung")
def opname_hal(request):
    """Semua tugas hitung karyawan dalam satu halaman: pindah gudang/tugas tanpa pindah halaman.

    Halaman ini hanya kerangka (sama untuk semua tugas, disimpan service worker /gudang/sw.js supaya bisa dibuka
    tanpa sinyal). Isinya diambil dari opname_data lalu disimpan di tablet (IndexedDB); antrean hitungan memakai
    kunci localStorage yang sama dengan halaman hitung per tugas, jadi antrean lama ikut terbawa.
    """
    return render(request, "gudang/opname.html", {"menu": "tiket", "tanpa_jejak": True})


@perlu("gudang_hitung")
def opname_data(request):
    """Data halaman opname: satu daftar barang untuk semua tugas (tanpa stok, harga, modal) + per tugas: lokasi,
    lingkup, rak, hitungan tersimpan, rak selesai.

    ?versi= = versi daftar barang yang sudah ada di tablet; kalau sama, "barang" dikirim null (hemat kuota di
    sinyal lemah). ?ringan=1 = hanya token CSRF baru dan pemilik akun (untuk kiriman yang ditolak karena token basi).
    """
    import hashlib
    import json

    from django.http import JsonResponse
    from django.middleware.csrf import get_token

    from master.layanan import rak as svc_rak
    from master.layanan import sesi_opname as svc_sesi
    from master.layanan.denah import data_pemilih
    dasar = {"csrf": get_token(request), "pengguna": request.user.pk}
    if request.GET.get("ringan") == "1":
        return JsonResponse(dasar)
    tugas = _tugas_hitung(request.user)
    pic = {l.pk for l in svc_rak.lokasi_pic(request.user)} if any(t.sesi_id for t in tugas) else set()
    daftar, cadangan = [], {}
    for t in tugas:
        lokasi = opname.lokasi_tugas(t)
        if t.sesi_id and lokasi is not None and lokasi.pk in pic and str(lokasi.pk) not in cadangan:
            # Kode rak cadangan untuk tablet ini: buat rak tanpa sinyal dengan kode final (22 Des 2026).
            cadangan[str(lokasi.pk)] = svc_rak.cadangkan(request.user, lokasi, t.sesi)
        rak, rak_tugas = _rak_tablet(t, lokasi)
        s = t.saring or {}
        lingkup = (list(opname.lingkup_tugas(t).values_list("pk", flat=True))
                   if (s.get("rak") or s.get("kategori") or s.get("varian")) else None)   # None = semua barang
        daftar.append({
            "id": t.id, "grup": t.grup or t.id, "wajib": t.wajib, "judul": t.tujuan, "sesi": t.sesi_id, "sesi_nama": t.sesi.nama if t.sesi_id else "",
            "lokasi": {"id": lokasi.pk, "nama": lokasi.nama} if lokasi else None,
            "lingkup_teks": opname.lingkup_teks(t), "lingkup": lingkup,
            "mulai": t.mulai.isoformat() if t.mulai else None, "batas": t.batas.isoformat(),
            "catatan": t.catatan_putusan or "",
            "rak": rak, "ada_tugas": bool(rak_tugas),
            "hitungan": svc_sesi.hitungan_tugas(t) if t.sesi_id else opname.hitungan_tablet(t),
            "selesai": svc_sesi.peta_selesai(t),
            "boleh_tambah_rak": bool(t.sesi_id and lokasi is not None and lokasi.pk in pic),
            "ruang": _ruang_lokasi(lokasi) if (t.sesi_id and lokasi is not None and lokasi.pk in pic) else [],
            "pindah_rak": bool(not t.sesi_id and opname.perbarui_posisi(t)),
        })
    barang = svc_sesi.barang_umum() if tugas else []
    versi = hashlib.sha1(json.dumps(barang, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()[:16]
    return JsonResponse({**dasar, "versi": versi, "barang": None if request.GET.get("versi") == versi else barang,
                         "tugas": daftar, "denah": data_pemilih(), "ganti": svc_rak.peta_ganti(), "cadangan": cadangan,
                         "waktu": timezone.now().isoformat()})


def _ruang_lokasi(lokasi):
    """Ruangan di lokasi, untuk pilihan "+ Rak" di dalam tugas."""
    from master.models import Ruang
    return [{"id": r.pk, "nama": r.nama, "urut": r.urutan} for r in Ruang.objects.filter(lokasi=lokasi)]


@perlu("gudang_hitung")
def opname_rak(request):
    """Tambah rak / posisi lantai dari dalam tugas hitung opname (22 Des 2026), tanpa pindah ke menu Rak.

    Hanya tugas sesi opname yang masih bisa diisi, di lokasi tugas itu, dan hanya PIC yang boleh (aturan sama
    dengan buat_oleh_pic). Kode dibuat otomatis; jawabannya daftar rak tugas terbaru supaya tablet langsung
    bisa memilih rak barunya.
    """
    import json

    from django.http import JsonResponse

    from master.layanan import rak as svc_rak
    from master.layanan.denah import data_pemilih
    if request.method != "POST":
        return JsonResponse({"pesan": "Pakai POST."}, status=405)
    try:
        isi = json.loads(request.body or b"{}")
        tid = int(isi.get("tugas"))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse({"pesan": "Isi kiriman tidak terbaca."}, status=400)
    t = Tiket.objects.select_related("sesi").filter(pk=tid, untuk=request.user, jenis="hitung").first()
    if t is None:
        return JsonResponse({"pesan": "Tugas ini tidak ditemukan."}, status=404)
    lokasi = opname.lokasi_tugas(t)
    if not t.sesi_id or lokasi is None:
        return JsonResponse({"pesan": "Rak baru hanya bisa ditambah saat stock opname."}, status=409)
    if not t.bisa_diisi:
        return JsonResponse({"pesan": "Tugas ini sudah tidak bisa diisi."}, status=409)
    angka = lambda n: int(isi.get(n)) if str(isi.get(n) or "").isdigit() else 0
    # kode = kode cadangan yang sudah dipakai tablet (rak dibuat tanpa sinyal, 22 Des 2026).
    minta = str(isi.get("kode") or "").strip().upper() or None
    try:
        kode = svc_rak.buat_oleh_pic(request.user, lokasi, jenis=isi.get("jenis"), ruang_id=isi.get("ruang") or None,
                                     baris=angka("baris"), kolom=angka("kolom") or 1, nama=str(isi.get("nama") or ""),
                                     kode=minta)
    except Tolak as tolak:
        return JsonResponse({"pesan": str(tolak)}, status=409)
    rak, _ = _rak_tablet(t, lokasi)
    jawab = {"kode": kode, "pendek": kode.split("-", 1)[1], "rak": rak, "denah": data_pemilih(),
             "cadangan": {str(lokasi.pk): svc_rak.cadangkan(request.user, lokasi, t.sesi)}}
    if minta and minta != kode:
        jawab["ganti_dari"] = minta      # kode tablet sudah dipakai rak lain: hitungan pindah, stiker diganti
    return JsonResponse(jawab)


@perlu("gudang_hitung")
def opname_simpan(request):
    """Antrean semua tugas sekaligus: {"tugas": [{"id", "entri", "selesai"}]} -> {"tugas": {id: hasil}}.

    Satu tugas yang ditolak (mis. lewat batas, sudah dikirim) tidak menggagalkan tugas lain: hasilnya {"pesan"}
    dan antreannya tetap di tablet. Tugas milik orang lain dijawab {"pesan", "hilang": true}.
    """
    import json

    from django.http import JsonResponse
    if request.method != "POST":
        return JsonResponse({"pesan": "Pakai POST."}, status=405)
    try:
        daftar = json.loads(request.body or b"{}")["tugas"]
        if not isinstance(daftar, list) or len(daftar) > 30:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"pesan": "Isi kiriman tidak terbaca."}, status=400)
    ids = [int(x["id"]) for x in daftar if isinstance(x, dict) and str(x.get("id", "")).isdigit()]
    milik = Tiket.objects.select_related("sesi").filter(untuk=request.user, jenis="hitung").in_bulk(ids)
    hasil = {}
    for x in daftar:
        if not isinstance(x, dict):
            continue
        t = milik.get(int(x["id"])) if str(x.get("id", "")).isdigit() else None
        if t is None:
            hasil[str(x.get("id"))] = {"pesan": "Tugas ini tidak ditemukan atau bukan milikmu.", "hilang": True}
            continue
        try:
            hasil[str(t.id)] = _simpan_tablet(request.user, t, x)
        except (ValueError, AttributeError, TypeError):
            hasil[str(t.id)] = {"pesan": "Isi kiriman tidak terbaca."}
        except Tolak as tolak:
            hasil[str(t.id)] = {"pesan": str(tolak)}
    return JsonResponse({"tugas": hasil})


@perlu("gudang_hitung")
def opname_serahkan(request):
    """Kirim tugas ke pemilik dari halaman opname: JSON {"id", "dihitung_oleh"} untuk satu tempat, atau
    {"grup", "ids", "dihitung_oleh"} untuk tugas banyak tempat (22 Des 2026): semua tempat yang masih terbuka
    dikirim sekaligus, satu gagal = tidak ada yang terkirim. `ids` = tempat yang dilihat tablet; kalau server
    punya tempat terbuka lain (mis. baru dibuka lagi pemilik), ditolak supaya tablet memperbarui dulu."""
    import json

    from django.db import transaction
    from django.http import JsonResponse

    from master.layanan import sesi_opname as svc_sesi
    from master.layanan import tiket as svc_tiket
    if request.method != "POST":
        return JsonResponse({"pesan": "Pakai POST."}, status=405)
    try:
        isi = json.loads(request.body or b"{}")
        grup = int(isi["grup"]) if isi.get("grup") not in (None, "") else None
        tid = None if grup else int(isi.get("id"))
        ids = {int(x) for x in (isi.get("ids") or [])}
    except (ValueError, TypeError, AttributeError, KeyError):
        return JsonResponse({"pesan": "Isi kiriman tidak terbaca."}, status=400)
    qs = Tiket.objects.select_related("sesi").filter(untuk=request.user, jenis="hitung")
    if grup:
        anggota = list(qs.filter(grup=grup, status="terbuka").order_by("id"))
        if not anggota:
            return JsonResponse({"pesan": "Tugas ini sudah dikirim atau dibatalkan.", "perbarui": True}, status=409)
        if ids and {t.pk for t in anggota} - ids:
            return JsonResponse({"pesan": "Ada tempat yang baru dibuka lagi di tugas ini. Halaman diperbarui; "
                                          "periksa lalu kirim lagi.", "perbarui": True}, status=409)
    else:
        t = qs.filter(pk=tid).first()
        if t is None:
            return JsonResponse({"pesan": "Tugas ini tidak ditemukan."}, status=404)
        anggota = [t]
    oleh = str(isi.get("dihitung_oleh") or "")
    satu, lewat = not grup, []
    if grup:
        # Tempat tanpa hitungan (23 Des 2026): tugas tidak wajib = ditutup tanpa dicatat (stoknya tidak berubah);
        # wajib = semua ditahan sampai dihitung atau dilepas pemilik.
        kosong = [t for t in anggota if not svc_tiket.ada_hitungan(t)]
        if len(kosong) == len(anggota):
            return JsonResponse({"pesan": "Belum ada barang yang dihitung di tugas ini.", "tempat": [kosong[0].pk]}, status=409)
        wajib = [t for t in kosong if t.wajib]
        if wajib:
            teks = ", ".join(svc_tiket.nama_tempat(t) for t in wajib)
            return JsonResponse({"pesan": f"Belum ada yang terkirim. {teks} wajib dihitung. Kalau memang tidak "
                                          "dihitung, minta pemilik melepas tempat itu dari tugas.",
                                 "tempat": [t.pk for t in wajib]}, status=409)
        lewat = kosong
        anggota = [t for t in anggota if t not in kosong]
    hasil, masalah = [], []
    with transaction.atomic():
        for t in anggota:
            try:
                with transaction.atomic():
                    if t.sesi_id:
                        hasil.append((t, svc_sesi.kirim(request.user, t, oleh)))
                    else:
                        hasil.append((t, opname.kirim_tugas(request.user, t, dihitung_oleh=oleh).baris.count()))
            except Tolak as tolak:
                masalah.append((t, str(tolak)))
        for t in lewat:
            try:
                with transaction.atomic():
                    svc_tiket.lewati(request.user, t)
            except Tolak as tolak:
                masalah.append((t, str(tolak)))
        if masalah:
            transaction.set_rollback(True)
    if masalah and satu:
        return JsonResponse({"pesan": masalah[0][1]}, status=409)
    if masalah:
        teks = "; ".join(f"{svc_tiket.nama_tempat(t)}: {p[:1].lower() + p[1:]}" for t, p in masalah)
        return JsonResponse({"pesan": f"Belum ada yang terkirim. {teks}", "tempat": [t.pk for t, _ in masalah]}, status=409)
    # Kode rak cadangan di lokasi yang sudah tidak punya tugas terbuka untuk akun ini dilepas (22 Des 2026).
    from master.layanan import rak as svc_rak
    masih = {(x.saring or {}).get("lokasi") for x in Tiket.objects.filter(
        untuk=request.user, jenis="hitung", status="terbuka").exclude(sesi=None)}
    for lid in {(x.saring or {}).get("lokasi") for x in [h for h, _ in hasil] + lewat} - masih - {None}:
        svc_rak.lepas_cadangan(pengguna=request.user, lokasi_id=lid)
    t = anggota[0]
    nomor, satuan, total = svc_tiket.kunci_grup(t), ("hitungan" if t.sesi_id else "barang"), sum(n for _, n in hasil)
    pesan = (f"Tugas #{nomor} dikirim: {len(hasil)} tempat, {total} {satuan}." if len(hasil) > 1
             else f"Tugas #{nomor} dikirim ({total} {satuan}).")
    if lewat:
        pesan += f" {', '.join(svc_tiket.nama_tempat(x) for x in lewat)} tidak dihitung."
    pesan += " Terima kasih." if t.sesi_id else " Stok dan rak berubah setelah pemilik ACC."
    return JsonResponse({"ok": True, "pesan": pesan, "terkirim": [x.pk for x, _ in hasil], "dilewati": [x.pk for x in lewat]})


def sw(request):
    """Service worker aplikasi gudang. Tanpa login dan tanpa gerbang perangkat (akun/gerbang.py): isinya kode
    statis tanpa data. Menyimpan halaman opname supaya tetap terbuka tanpa sinyal."""
    from django.http import HttpResponse
    from django.template.loader import render_to_string
    r = HttpResponse(render_to_string("gudang/sw.js", request=request), content_type="application/javascript; charset=utf-8")
    r["Cache-Control"] = "no-cache"
    r["Service-Worker-Allowed"] = "/gudang/"
    return r


@perlu("gudang_buka_dus")
def buka_dus(request):
    toko = _toko(request)
    if not toko.stok_di_kasir:
        return render(request, "gudang/buka_dus.html", {"menu": "buka_dus", "toko": toko, "tanpa_stok": True})
    if request.method == "POST":
        try:
            k = get_object_or_404(Konversi.objects.select_related("dari", "ke"), pk=request.POST.get("id"), aktif=True)
            from master.layanan import lokasi as svc_lokasi
            hasil = bukadus.ajukan(request.user, k, jumlah=request.POST.get("jumlah"),
                                   isi_total=request.POST.get("isi_total"), catatan=request.POST.get("catatan"),
                                   lokasi_dari=svc_lokasi.baca(request.POST.get("lokasi_dari")),
                                   lokasi_ke=svc_lokasi.baca(request.POST.get("lokasi_ke")))
            messages.success(request, f"Tercatat: {hasil.jumlah} {k.dari.item_name} menjadi {hasil.isi_total} {k.ke.item_name}. "
                                      "Menunggu ACC pemilik; stok berubah setelah di-ACC.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("gudang:buka_dus")
    from master.layanan import lokasi as svc_lokasi
    daftar = list(Konversi.objects.filter(aktif=True).select_related("dari__rak", "ke__rak"))
    for k in daftar:
        k.usul_dari = k.dari.rak.tempat_id if k.dari.rak_id and k.dari.rak else None
        k.usul_ke = k.ke.rak.tempat_id if k.ke.rak_id and k.ke.rak else None
    return render(request, "gudang/buka_dus.html", {
        "menu": "buka_dus", "toko": toko, "pilihan_lokasi": svc_lokasi.pilihan(),
        "daftar": daftar,
        "riwayat": BukaDus.objects.filter(oleh__in={request.user.username, request.user.first_name} - {""}).select_related("konversi__dari", "konversi__ke")[:10],
    })


# ---------------------------------------------------------------------------
# Tugas: tiket dari pemilik (pindah lokasi/rak, data barang, hitung stok)
# ---------------------------------------------------------------------------


def _baris_stok(varian):
    """Jumlah per lokasi untuk daftar varian: Toko dihitung, gudang dari StokLokasi. Tanpa harga/modal."""
    from master.layanan import lokasi as svc_lokasi
    gudang = svc_lokasi.gudang_aktif()
    total = {(n, v): s for n, v, s in Item.objects.filter(item_name__in={x.item_name for x in varian})
             .values_list("item_name", "variant", "in_stock")}
    per = svc_lokasi.jumlah_gudang(x.id for x in varian)
    from master.layanan.ambil import dipesan
    pesan = dipesan(x.id for x in varian)
    for x in varian:
        jml = per.get(x.id, {})
        x.kolom = [jml.get(l.id, 0) for l in gudang]
        x.per = [(l.nama, jml.get(l.id, 0)) for l in gudang]
        x.toko = (total.get((x.item_name, x.variant)) or 0) - sum(jml.values()) + pesan.get(x.id, 0)
    return gudang


@perlu("gudang")
def tiket(request):
    """Tugas: pekerjaan otomatis (ambil barang, terima PO) dan tugas dari pemilik, dengan sisa waktunya."""
    from master.akun.akses import hak_pengguna
    from master.layanan.toko import toko_gudang, utama
    from master.models import PermintaanAmbil, Tiket
    hak = hak_pengguna(request.user)
    if not hak & HAK_TUGAS:
        return render(request, "gudang/kosong.html", {"menu": "tiket"})
    toko = toko_gudang(request)
    toko_stok = utama()
    di_toko_stok = toko is not None and toko_stok is not None and toko.pk == toko_stok.pk
    jumlah_ambil = PermintaanAmbil.objects.filter(status="menunggu").count() if (
        "gudang_ambil" in hak and di_toko_stok) else 0
    pesanan = _pesanan_ditunggu(toko, request.user) if ("gudang_datang" in hak and toko) else []
    semua = _tiket_saya(request.user, 40)
    from master.layanan import sesi_opname as svc_sesi
    _, perlu_alasan = svc_sesi.alasan_pic(request.user) if "gudang_hitung" in hak else (None, [])
    return render(request, "gudang/tiket.html", {
        "alasan_jumlah": len(perlu_alasan), "alasan_belum": sum(1 for b in perlu_alasan if not b["alasan"]),
        "menu": "tiket", "aktif": _satukan_gudang([t for t in semua if t.bisa_diisi]),
        "diajukan": [t for t in semua if t.status == "diajukan"],
        "boleh_ajukan": bool({"hitung", "lokasi"} & set(svc_tiket_jenis(hak))),
        "terjadwal": _satukan_gudang(sorted([t for t in semua if t.belum_mulai], key=lambda t: t.mulai)),
        "ada_riwayat": any(not t.bisa_diisi and not t.belum_mulai for t in semua),
        "jumlah_ambil_tugas": jumlah_ambil, "pesanan": pesanan,
        "akan_datang": svc.akan_datang(request.user, toko) if ("gudang_datang" in hak and toko) else [],
        "boleh_buka_dus": "gudang_buka_dus" in hak,
    })


@perlu("gudang_hitung")
def alasan_selisih(request):
    """Alasan selisih opname dari PIC (12 Des 2026): hanya nama barang + lokasi, tanpa angka stok."""
    from master.layanan import sesi_opname as svc_sesi
    from master.models import AlasanSelisih
    if request.method == "POST":
        try:
            svc_sesi.isi_alasan_pic(request.user, request.POST.get("varian"), request.POST.get("lokasi"),
                                    request.POST.get("alasan", ""), request.POST.get("catatan", ""))
            messages.success(request, "Alasan tersimpan.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("gudang:alasan_selisih")
    sesi, daftar = svc_sesi.alasan_pic(request.user)
    return render(request, "gudang/alasan_selisih.html", {
        "menu": "tiket", "sesi": sesi, "daftar": daftar, "pilihan": AlasanSelisih.PILIHAN,
        "belum": sum(1 for b in daftar if not b["alasan"])})


def _tiket_saya(user, batas):
    from master.layanan import tiket_barang
    semua = list(Tiket.objects.filter(untuk=user).prefetch_related("baris", "usulan")[:batas])
    grup = {t.grup for t in semua if t.grup}
    if grup:   # tempat lain dari tugas banyak tempat yang terpotong batas ikut diambil (22 Des 2026)
        semua += list(Tiket.objects.filter(untuk=user, grup__in=grup).exclude(pk__in=[t.pk for t in semua])
                      .prefetch_related("baris", "usulan"))
    sekarang = timezone.now()
    for t in semua:
        t.jumlah_usulan = (len(t.usulan.all()) if t.jenis == "barang" else
                           t.hitungan.count() if t.sesi_id else
                           (t.opname.baris.count() if t.jenis == "hitung" and hasattr(t, "opname") else len(t.baris.all())))
        t.sisa_menit = max(0, int((t.batas - sekarang).total_seconds() // 60))
        if t.jenis == "barang":
            t.izin_teks, t.lingkup_teks = tiket_barang.izin_teks(t), tiket_barang.lingkup_teks(t)
        elif t.jenis == "hitung":
            t.lingkup_teks = opname.lingkup_teks(t)
    return semua


def _satukan_gudang(daftar):
    """Tugas banyak tempat jadi satu kartu untuk karyawan (22 Des 2026); lihat layanan.tiket.satukan_baris."""
    from master.layanan import tiket as svc_tiket
    return svc_tiket.satukan_baris(daftar)


def svc_tiket_jenis(hak):
    from master.layanan.tiket import jenis_untuk
    return [j for j in jenis_untuk(hak)]


@perlu("gudang")
def ajukan(request):
    """Karyawan mengajukan tugas sendiri (21 Nov 2026): hitung / rapikan rak, menunggu ACC pemilik."""
    from master.akun.akses import hak_pengguna
    from master.layanan import lokasi as svc_lokasi
    from master.layanan import rak as svc_rak
    from master.layanan import tiket as svc_tiket
    hak = hak_pengguna(request.user)
    jenis_boleh = [j for j in ("hitung", "lokasi") if j in svc_tiket_jenis(hak)]
    if not jenis_boleh:
        raise PermissionDenied("Akun ini tidak bisa mengajukan tugas.")
    if request.method == "POST":
        try:
            t = svc_tiket.ajukan(request.user, jenis=request.POST.get("jenis"), lokasi=request.POST.get("lokasi"),
                                 rak=request.POST.getlist("rak"), alasan=request.POST.get("alasan"))
            messages.success(request, f"Pengajuan #{t.id} terkirim. Tunggu jawaban pemilik; tugasnya muncul di sini kalau diterima.")
            return redirect("gudang:tiket")
        except Tolak as tolak:
            messages.error(request, str(tolak))
    daftar_rak = sorted(Rak.objects.select_related("tempat", "ruang"), key=svc_rak.urut)
    for r in daftar_rak:
        r.pendek = svc_rak.kode_pendek(r)
        r.pendek_induk = svc_rak.pendek_dasar(r) if r.induk else ""
    return render(request, "gudang/ajukan.html", {
        "menu": "tiket", "jenis_boleh": jenis_boleh, "pilihan_lokasi": svc_lokasi.pilihan(), "daftar_rak": daftar_rak,
    })


@perlu("gudang")
def riwayat(request):
    """Tugas yang sudah selesai, ditolak, dibatalkan, atau lewat batas."""
    from master.akun.akses import hak_pengguna
    if not hak_pengguna(request.user) & HAK_TUGAS:
        return render(request, "gudang/kosong.html", {"menu": "riwayat"})
    lain = _satukan_gudang([t for t in _tiket_saya(request.user, 120)
                            if not t.bisa_diisi and not t.belum_mulai and t.status != "diajukan"])[:80]
    return render(request, "gudang/riwayat.html", {"menu": "riwayat", "lain": lain})


@perlu("gudang")
def tiket_barang(request, tiket_id):
    """Isian tiket data barang. Hanya harga jual, floor, alias, aktif; tanpa modal, stok, supplier."""
    from master.akun.akses import hak_pengguna
    from master.layanan import tiket_barang as svc_barang
    if not hak_pengguna(request.user) & HAK_TIKET_BARANG:
        raise PermissionDenied("Akun ini tidak punya hak untuk halaman tersebut.")
    t = get_object_or_404(Tiket, pk=tiket_id, untuk=request.user, jenis="barang")
    izin = svc_barang.izin_efektif(request.user, t)
    cari = layanan.rapikan_teks(request.GET.get("q"))
    try:
        nomor = int(request.GET.get("hal") or 1)
    except ValueError:
        nomor = 1
    if request.method == "POST":
        aksi = request.POST.get("aksi")
        try:
            if aksi == "simpan":
                n, galat = svc_barang.simpan(request.user, t, request.POST)
                for g in galat[:8]:
                    messages.error(request, g)
                if len(galat) > 8:
                    messages.error(request, f"... dan {len(galat) - 8} baris lain tidak tersimpan.")
                messages.success(request, f"Tersimpan. {t.usulan.count()} usulan di tiket ini.")
            elif aksi == "kosongkan":
                svc_barang.hapus_semua(request.user, t)
                messages.info(request, "Semua usulan di tiket ini dihapus.")
            elif aksi == "kirim":
                n = svc_barang.kirim(request.user, t, request.POST.get("catatan", ""))
                messages.success(request, f"Tiket #{t.id} dikirim ({n} usulan). Tunggu ACC pemilik.")
                return redirect("gudang:tiket")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect(request.get_full_path())
    kategori = request.GET.get("kategori", "")
    brand = request.GET.get("brand", "")
    status = request.GET.get("status", "") if "aktif" in izin else ""
    kelompok, nomor, jumlah_halaman, total = (svc_barang.halaman(t, cari, nomor, izin, kategori, brand, status)
                                              if t.bisa_diisi and izin else ([], 1, 1, 0))
    daftar_kategori, daftar_brand = svc_barang.pilihan_saring(t) if t.bisa_diisi and izin else ([], [])
    from urllib.parse import urlencode
    saring = urlencode({k: v for k, v in (("q", cari), ("kategori", kategori), ("brand", brand), ("status", status)) if v})
    return render(request, "gudang/tiket_barang.html", {
        "menu": "tiket", "t": t, "cari": cari, "kelompok": kelompok, "nomor": nomor,
        "kategori": kategori, "brand": brand, "status": status, "saring": saring,
        "daftar_kategori": daftar_kategori, "daftar_brand": daftar_brand,
        "jumlah_halaman": jumlah_halaman, "total": total, "jumlah_usulan": t.usulan.count(),
        "izin_teks": svc_barang.izin_teks(t), "lingkup_teks": svc_barang.lingkup_teks(t),
        "boleh_harga": "harga" in izin, "boleh_alias": "alias" in izin, "boleh_aktif": "aktif" in izin,
        "tanpa_hak": t.bisa_diisi and not izin,
        "usulan": t.usulan.all() if not t.bisa_diisi else [],
    })


@perlu("gudang")
def tiket_isi(request, tiket_id):
    tolak = _hanya_toko_stok(request)
    if tolak:
        return tolak
    from master.layanan import lokasi as svc_lokasi
    from master.layanan import tiket as svc_tiket
    from master.akun.akses import hak_pengguna
    from master.models import Tiket
    hak = hak_pengguna(request.user)
    if not hak & HAK_TUGAS:
        raise PermissionDenied("Akun ini tidak punya hak untuk halaman tersebut.")
    t = get_object_or_404(Tiket, pk=tiket_id, untuk=request.user)
    if t.jenis == "barang":
        return redirect("gudang:tiket_barang", t.id)
    if t.jenis == "hitung":
        return redirect("gudang:tiket_hitung", t.id)
    if not hak & HAK_TIKET_LOKASI:
        raise PermissionDenied("Akun ini tidak punya hak untuk halaman tersebut.")
    if request.method == "POST":
        aksi = request.POST.get("aksi")
        p = request.POST
        try:
            if aksi == "pindah":
                svc_tiket.tambah_pindah(request.user, t, varian_id=p.get("varian_id"), dari=p.get("dari"),
                                        ke=p.get("ke"), jumlah=p.get("jumlah"), catatan=p.get("catatan", ""))
                messages.success(request, "Usulan ditambahkan.")
            elif aksi == "massal":
                n = svc_tiket.tambah_massal(request.user, t, dari=p.get("dari"), ke=p.get("ke"), rak=p.get("rak") or None,
                                            kategori=p.get("kategori") or None, ikut_rak=p.get("ikut_rak") == "1",
                                            catatan=p.get("catatan", ""))
                messages.success(request, f"{n} barang ditambahkan ke usulan.")
            elif aksi == "rak":
                svc_tiket.tambah_rak(request.user, t, varian_id=p.get("varian_id"), rak=p.get("rak"),
                                     catatan=p.get("catatan", ""))
                messages.success(request, "Usulan ganti rak ditambahkan.")
            elif aksi == "rak_banyak":
                n = svc_tiket.tambah_rak_banyak(
                    request.user, t, varian_ids=p.getlist("varian"), rak=p.get("rak"), rak_dari=p.get("rak_dari", ""),
                    catatan=p.get("catatan", ""),
                    jumlah={k[7:]: v for k, v in p.items() if k.startswith("jumlah_") and v.strip()})
                messages.success(request, f"{n} barang masuk usulan pindah rak.")
                return redirect(f"{request.path}#usulan")
            elif aksi == "ganti_tujuan":
                n = svc_tiket.ganti_tujuan(request.user, t, baris_ids=p.getlist("baris"), rak=p.get("rak", ""))
                messages.success(request, f"Tujuan {n} usulan diganti.")
                return redirect(f"{request.path}#usulan")
            elif aksi == "tukar_cell":
                n, dua = svc_tiket.tukar_cell(request.user, t, a=p.get("rak_dari", ""), b=p.get("rak", ""))
                messages.success(request, f"{n} barang masuk usulan tukar cell."
                                 + (f" {dua} barang ada di kedua cell, tidak perlu dipindah." if dua else ""))
                return redirect(f"{request.path}#usulan")
            elif aksi == "rak_lokasi":
                svc_tiket.tambah_rak_lokasi(request.user, t, rak=p.get("rak"), ke=p.get("ke"), catatan=p.get("catatan", ""))
                messages.success(request, "Usulan pindah rak ditambahkan.")
            elif aksi == "hapus":
                svc_tiket.hapus_baris(request.user, t, p.get("id"))
            elif aksi == "kirim":
                svc_tiket.kirim(request.user, t, p.get("catatan", ""))
                messages.success(request, f"Tiket #{t.id} dikirim. Tunggu ACC pemilik.")
                return redirect("gudang:tiket")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect(request.get_full_path())
    cari = layanan.rapikan_teks(request.GET.get("q"))
    hasil, terpotong = ([], False)
    if t.bisa_diisi and len(cari) >= 2:
        hasil, terpotong = _cari_varian(cari, "")
    # Jumlah stok tidak pernah ditampilkan di aplikasi gudang (keputusan pemilik 9 Nov 2026).
    lihat_stok = False
    gudang = []
    from master.layanan import rak as svc_rak
    daftar_rak = sorted(Rak.objects.select_related("tempat", "ruang"), key=svc_rak.urut)
    for r in daftar_rak:
        r.pendek = svc_rak.kode_pendek(r)          # yang dilihat karyawan (17 Nov 2026)
        r.pendek_induk = svc_rak.pendek_dasar(r) if r.induk else ""
    # Pindahkan isi cell (21 Nov 2026): ?asal=<kode> menampilkan barang di cell itu untuk dicentang.
    asal = Rak.objects.filter(kode=request.GET.get("asal") or "").first() if t.bisa_diisi else None
    isi_asal = svc_tiket.isi_cell(asal.kode) if asal else []
    return render(request, "gudang/tiket_isi.html", {
        "asal": asal, "asal_kode": asal.kode if asal else "", "asal_pendek": svc_rak.kode_pendek(asal) if asal else "", "isi_asal": isi_asal,
        "menu": "tiket", "t": t, "cari": cari, "hasil": hasil, "terpotong": terpotong,
        "lihat_stok": lihat_stok, "gudang": gudang,
        "boleh_pindah": "ops_tiket_pindah" in hak, "boleh_rak": "ops_tiket_rak" in hak,
        "baris": t.baris.select_related("varian", "rak", "rak_dari", "dari", "ke"),
        "ada_usulan_rak": t.baris.filter(jenis="rak").exists(),
        "pilihan_lokasi": svc_lokasi.pilihan(), "daftar_rak": daftar_rak,
        "daftar_kategori": sorted(set(Item.objects.values_list("category", flat=True).distinct()), key=kunci_alami),
    })


# ---------------------------------------------------------------------------
# Barang diambil dari gudang
# ---------------------------------------------------------------------------


def _kelompok_ambil(qs):
    kelompok = {}
    for p in qs.select_related("lokasi", "varian__rak"):
        kelompok.setdefault(p.referensi, {"referensi": p.referensi, "sumber": p.get_sumber_display(),
                                          "dibuat": p.dibuat, "baris": []})["baris"].append(p)
    return list(kelompok.values())


def _konfirmasi_kelompok(request, oleh_pemilik=False):
    """Konfirmasi semua baris satu referensi dari formulir: diambil_<id>, lokasi_<id>, catatan_<id>."""
    from master.layanan import ambil
    from master.layanan import lokasi as svc_lokasi
    from master.models import PermintaanAmbil
    from django.db import transaction
    ref = request.POST.get("referensi")
    baris = list(PermintaanAmbil.objects.filter(referensi=ref, status="menunggu"))
    if not baris:
        raise Tolak("Tidak ada yang menunggu untuk nota itu.")
    with transaction.atomic():
        for p in baris:
            ambil.konfirmasi(request.user, p, jumlah=request.POST.get(f"diambil_{p.id}"),
                             lokasi=svc_lokasi.baca(request.POST.get(f"lokasi_{p.id}") or p.lokasi_id),
                             catatan=request.POST.get(f"catatan_{p.id}", ""), oleh_pemilik=oleh_pemilik)
    return ref, len(baris)


@perlu("gudang_ambil")
def ambil(request):
    tolak = _hanya_toko_stok(request)
    if tolak:
        return tolak
    from master.layanan import lokasi as svc_lokasi
    from master.models import PermintaanAmbil
    if request.method == "POST":
        try:
            ref, n = _konfirmasi_kelompok(request)
            messages.success(request, f"{ref}: {n} barang dicatat sudah diambil.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("gudang:ambil")
    return render(request, "gudang/ambil.html", {
        "menu": "tiket",
        "kelompok": _kelompok_ambil(PermintaanAmbil.objects.filter(status="menunggu")),
        "gudang": [l for l in svc_lokasi.pilihan() if l.jenis == "gudang"],
        "riwayat": PermintaanAmbil.objects.filter(status="diambil", diambil_oleh=request.user.username)
                                          .select_related("diambil_lokasi").order_by("-diambil_waktu")[:15],
    })


def _boleh_siapkan(request):
    """Siapkan tanpa login: cukup perangkat yang disetujui pemilik (gerbang). Yang mengikat orang = PIN."""
    from master.akun.akses import hak_pengguna
    from master.layanan import perangkat_ops
    if getattr(request, "perangkat_ops", None) is not None:
        return True
    if request.user.is_authenticated and "gudang" in hak_pengguna(request.user):
        return True
    return not perangkat_ops.wajib()


def _perangkat_siapkan(request):
    p = getattr(request, "perangkat_ops", None)
    if p is not None:
        return (p.nama or p.kode), f"ops.perangkat-{p.pk}"
    ip = request.META.get("REMOTE_ADDR", "")
    nama = f"akun {request.user.username}" if request.user.is_authenticated else f"ip {ip}"
    return nama, f"ops.ip-{ip}"


def siapkan(request):
    """Siapkan barang (transaksi berlangsung): nota kasir yang barangnya sedang disiapkan.

    Tanpa login (tablet bisa dipinjam siapa saja); halaman hanya terbuka di perangkat yang disetujui.
    Diserahkan dan Menolak wajib PIN karyawan. Aksi dikirim lewat fetch dan daftar diperbarui tiap
    beberapa detik tanpa memuat ulang halaman. Lihat master/layanan/siapkan.py.
    """
    from django.http import HttpResponseForbidden, JsonResponse
    from django.template.loader import render_to_string

    from master.layanan import siapkan as svc_siapkan
    from master.layanan.toko import utama
    if not _boleh_siapkan(request):
        return HttpResponseForbidden("Perangkat ini belum disetujui pemilik.")
    toko = utama()
    if toko is None or not toko.stok_di_kasir:
        return HttpResponseForbidden("Belum ada toko yang memegang stok kasir.")
    nama_perangkat, kunci_pin = _perangkat_siapkan(request)
    lewat_fetch = request.headers.get("X-Siapkan") == "1"
    if request.method == "POST":
        p = request.POST
        aksi, pesan, ok = p.get("aksi"), "", True
        try:
            if aksi == "tugaskan":
                t = svc_siapkan.tugaskan(p.get("tugas"), p.get("karyawan"), perangkat=nama_perangkat)
                pesan = f"{t.pengambil.nama} mengambil barang nota {t.siapkan.nomor}."
            elif aksi == "tambah":
                svc_siapkan.tambah_anggota(p.get("tugas"), p.get("karyawan"), p.get("peran") or "muat",
                                           perangkat=nama_perangkat)
            elif aksi == "keluarkan":
                svc_siapkan.hapus_anggota(p.get("tugas"), p.get("karyawan"))
            elif aksi == "mulai":
                t = svc_siapkan.mulai(p.get("tugas"), perangkat=nama_perangkat)
                pesan = f"Tim mulai menyiapkan barang nota {t.siapkan.nomor} ({t.anggota.count()} orang)."
            elif aksi == "lewati":
                svc_siapkan.lewati(p.get("tugas"), p.get("karyawan"), p.get("alasan"), perangkat=nama_perangkat,
                                   pin=p.get("pin", ""), kunci_pin=kunci_pin)
            elif aksi == "sendiri":
                svc_siapkan.sendiri(p.get("tugas"), perangkat=nama_perangkat)
            elif aksi == "ulang":
                svc_siapkan.ulang(p.get("tugas"))
            elif aksi == "serahkan":
                t = svc_siapkan.serahkan(p.get("tugas"), pin=p.get("pin", ""), perangkat=nama_perangkat, kunci_pin=kunci_pin)
                pesan = f"Diserahkan oleh {t.selesai_oleh}."
            elif aksi == "serahkan_semua":
                s = svc_siapkan.serahkan_semua(p.get("siapkan"), pin=p.get("pin", ""), perangkat=nama_perangkat,
                                               kunci_pin=kunci_pin)
                pesan = f"Nota {s.nomor} selesai diserahkan oleh {s.selesai_oleh}."
            else:
                raise Tolak("Aksi tidak dikenal.")
        except Tolak as tolak:
            ok, pesan = False, str(tolak)
        if lewat_fetch:
            return JsonResponse({"ok": ok, "pesan": pesan})
        if pesan:
            (messages.success if ok else messages.error)(request, pesan)
        return redirect(request.get_full_path())
    svc_siapkan.tarik_nota()
    daftar = svc_siapkan.daftar_buka()
    kasir = (request.GET.get("kasir") or "").strip().upper()
    if not kasir and request.user.is_authenticated:
        kasir = request.user.username.removeprefix("ops-").upper()
    for s in daftar:
        s.punyaku = bool(kasir) and s.kasir_id.upper() == kasir
    punyaku = [s for s in daftar if s.punyaku]
    semua = request.GET.get("semua") == "1" or not punyaku
    konteks = {
        "menu": "siapkan", "toko_gudang": toko, "daftar": daftar if semua else punyaku, "semua": semua,
        "kasir": kasir, "n_semua": len(daftar), "n_punyaku": len(punyaku),
        "selesai": svc_siapkan.selesai_hari_ini(),
        "alasan_lewat": [("tidak_ada", "Tidak ada"), ("sibuk", "Sibuk"), ("menolak", "Menolak")],
    }
    if lewat_fetch:
        return JsonResponse({"html": render_to_string("gudang/_siapkan_daftar.html", konteks, request=request)})
    return render(request, "gudang/siapkan.html", konteks)


@perlu("gudang")
def rak(request):
    """PIC membuat rak / posisi lantai di lokasinya sendiri (21 Des 2026). Kode dibuat otomatis."""
    from master.layanan import rak as svc_rak
    from master.models import Lokasi, Ruang
    saya = svc_rak.lokasi_pic(request.user)
    if not saya:
        messages.info(request, "Rak baru hanya bisa ditambah saat stock opname, dari tugas hitung opname-mu.")
        return redirect("gudang:beranda")
    lokasi = next((l for l in saya if str(l.pk) == (request.POST.get("lokasi") or request.GET.get("lokasi"))), saya[0])
    kembali = request.POST.get("kembali") or request.GET.get("kembali") or ""
    kembali = kembali if kembali.startswith("/gudang/") and "//" not in kembali else ""      # hanya alamat aplikasi gudang
    lanjut = f"&kembali={kembali}" if kembali else ""
    if request.method == "POST":
        angka = lambda n: int(request.POST.get(n)) if str(request.POST.get(n) or "").isdigit() else 0
        jenis = request.POST.get("jenis")
        try:
            kode = svc_rak.buat_oleh_pic(request.user, lokasi, jenis=jenis, ruang_id=request.POST.get("ruang"),
                                         baris=angka("baris"), kolom=angka("kolom") or 1, nama=request.POST.get("nama"))
        except Tolak as tolak:
            messages.error(request, str(tolak))
            return redirect(f"{request.path}?lokasi={lokasi.pk}{lanjut}")
        pendek = kode.split("-", 1)[1]
        messages.success(request, f"{'Rak' if jenis == 'rak' else 'Posisi lantai'} {pendek} dibuat. Tempel stiker {pendek} di tempatnya.")
        return redirect(f"{request.path}?lokasi={lokasi.pk}&baru={kode}{lanjut}")
    daftar_ruang = list(Ruang.objects.filter(lokasi=lokasi))
    entri, sudah = [], {}
    from django.contrib.auth import get_user_model
    pengguna_pic = {u.pk: (u.first_name or u.username) for u in get_user_model().objects.filter(
        Q(pic_rak__tempat=lokasi) | Q(pic_ruang__lokasi=lokasi) | Q(pic_lokasi=lokasi)).distinct()}
    for r in sorted(Rak.objects.filter(tempat=lokasi).select_related("ruang", "tempat"), key=svc_rak.urut):
        k = r.induk or r.kode
        if k in sudah:
            e = sudah[k]
            e["baris"], e["kolom"] = max(e["baris"], r.baris or 1), max(e["kolom"], r.kolom or 1)
            continue
        e = sudah[k] = {"kode": k, "pendek": svc_rak.pendek_dasar(r), "nama": r.nama, "jenis": r.jenis, "ruang_id": r.ruang_id,
                        "grup": bool(r.induk), "baris": r.baris or 1, "kolom": r.kolom or 1, "baru": r.dari_pic,
                        "pic": "kamu" if r.pic_efektif_id == request.user.pk else pengguna_pic.get(r.pic_efektif_id, "")}
        entri.append(e)
    bagian = [{"ruang": ru, "entri": [e for e in entri if e["ruang_id"] == ru.id]} for ru in daftar_ruang]
    tanpa = [e for e in entri if e["ruang_id"] not in {ru.id for ru in daftar_ruang}]
    if tanpa:
        bagian.append({"ruang": None, "entri": tanpa})
    return render(request, "gudang/rak.html", {"menu": "rak", "lokasi": lokasi, "lokasi_saya": saya, "bagian": bagian,
                                               "daftar_ruang": daftar_ruang, "baru": request.GET.get("baru", ""),
                                               "kembali": kembali})
