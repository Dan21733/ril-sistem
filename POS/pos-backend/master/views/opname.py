from django.contrib import messages
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from master.layanan.toko import saring as saring_toko
from master.layanan import opname as svc
from master.akun.akses import hak_pengguna, perlu
from master.layanan.inti import Tolak
from master.models import Opname


@perlu("opname")
def daftar(request):
    qs = saring_toko(Opname.objects.exclude(status="draf"), request).select_related("toko").annotate(n=Count("baris"))
    saring = request.GET.get("status", "")
    if saring in dict(Opname.STATUS):
        qs = qs.filter(status=saring)
    from master.layanan import sesi_opname as svc_sesi
    from master.models import SesiOpname
    return render(request, "master/opname.html", {
        "menu": "opname", "daftar": qs[:100], "saring": saring, "status": [s for s in Opname.STATUS if s[0] != "draf"],
        "sedang": Opname.objects.filter(status="draf").annotate(n=Count("baris")).filter(n__gt=0),
        "sesi": SesiOpname.objects.all()[:10], "saran_sejak": svc_sesi.saran_dihitung_sejak(),
    })


@perlu("opname")
def detail(request, opname_id):
    op = get_object_or_404(Opname.objects.exclude(status="draf"), pk=opname_id)
    if request.method == "POST":
        try:
            if request.POST.get("aksi") == "acc":
                svc.acc(request.user, op, request.POST.getlist("pilih"), hak=hak_pengguna(request.user))
                messages.success(request, "Opname di-ACC. Stok sudah disesuaikan dan tercatat di riwayat stok."
                                 + (" Posisi rak barang ikut diperbarui." if op.tiket_id and svc.perbarui_posisi(op.tiket) else ""))
            elif request.POST.get("aksi") == "cek_ulang":
                jam = int(request.POST.get("jam") or 4) if str(request.POST.get("jam") or "").isdigit() else 4
                t = svc.kembalikan_tugas(request.user, op, hak=hak_pengguna(request.user), jam=min(max(jam, 1), 72),
                                         alasan=request.POST.get("alasan", ""))
                messages.success(request, f"Tugas #{t.id} dibuka lagi untuk karyawan, angka yang sudah dihitung tetap ada. "
                                          f"Batas: {timezone.localtime(t.batas):%d %b %H.%M}.")
                return redirect("master:opname")
            elif request.POST.get("aksi") == "ganti_lokasi":
                from master.models import Lokasi
                lok = Lokasi.objects.filter(pk=request.POST.get("lokasi") or 0).first()
                n, tujuan = svc.ganti_lokasi(request.user, op, lok, hak=hak_pengguna(request.user),
                                             baris_ids=request.POST.getlist("pilih"))
                rak = f" {n} hitungan jadi \"tanpa rak\": atur raknya di bawah." if n else ""
                if tujuan.pk != op.pk:
                    messages.success(request, f"{tujuan.baris.count()} barang dipisah dari opname #{op.id} jadi opname ini "
                                              f"di {lok.nama}. Stok pembanding diambil dari lokasi itu." + rak)
                    return redirect("master:opname_detail", opname_id=tujuan.id)
                messages.success(request, f"Tugas dipindah ke {lok.nama}. Stok pembanding diambil ulang dari lokasi itu." + rak)
            elif request.POST.get("aksi") == "atur_rak":
                n = svc.atur_rak(request.user, op, request.POST.getlist("pilih"), request.POST.get("rak"),
                                 hak=hak_pengguna(request.user))
                messages.success(request, f"{n} barang dipindah ke rak {request.POST.get('rak')}.")
            elif request.POST.get("aksi") == "tolak":
                svc.tolak(request.user, op, request.POST.get("alasan"), hak=hak_pengguna(request.user))
                messages.info(request, "Opname ditolak.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        return redirect("master:opname_detail", opname_id=op.id)
    baris = svc.rincian(op)
    beda = [b for b in baris if b.selisih]
    from master.layanan.sesi_opname import rak_lokasi
    from master.layanan import rak as svc_rak
    from master.models import Lokasi
    boleh_atur = op.status in ("draf", "diajukan") and op.tiket_id and not op.tiket.sesi_id
    from master.layanan import tiket as svc_tiket
    return render(request, "master/opname_detail.html", {
        "boleh_atur": boleh_atur, "saudara": svc_tiket.saudara(op.tiket) if op.tiket_id else [],
        "lokasi_lain": Lokasi.objects.filter(aktif=True).exclude(pk=op.lokasi_id) if boleh_atur else [],
        "rak_atur": sorted(rak_lokasi(op.lokasi), key=svc_rak.urut) if boleh_atur and op.lokasi_id else [],
        "menu": "opname", "op": op, "baris": baris, "jumlah_beda": len(beda),
        "punya_stok": op.toko is None or op.toko.stok_di_kasir,
        "pindah_rak": svc.perbarui_posisi(op.tiket) if op.tiket_id else False,
        "nilai_hitung": sum(b.nilai_hitung or 0 for b in baris),
        "nilai_selisih": sum(b.nilai_selisih or 0 for b in beda),
    })


# ---------------------------------------------------------------------------
# Sesi opname (opname besar, banyak tablet; 9 Nov 2026)
# ---------------------------------------------------------------------------


@perlu("opname")
def sesi_buka(request):
    from master.layanan import sesi_opname as svc_sesi
    if request.method == "POST":
        try:
            s = svc_sesi.buka(request.user, request.POST.get("nama"), hak=hak_pengguna(request.user),
                              alasan_wajib=request.POST.get("alasan_wajib") == "1",
                              dihitung_sejak=request.POST.get("dihitung_sejak"))
            messages.success(request, f"Sesi {s.nama} dibuka. Sekarang buka tugas hitung untuk tiap orang.")
            return redirect("master:opname_sesi", sesi_id=s.id)
        except Tolak as tolak:
            messages.error(request, str(tolak))
    return redirect("master:opname")


@perlu("opname")
def sesi_detail(request, sesi_id):
    from datetime import timedelta

    from django.contrib.auth import get_user_model
    from django.utils import timezone

    from master.layanan import sesi_opname as svc_sesi
    from master.layanan import tiket as svc_tiket
    from master.models import SesiOpname, Tiket
    sesi = get_object_or_404(SesiOpname, pk=sesi_id)
    hak = hak_pengguna(request.user)
    if request.method == "POST" and request.content_type == "application/json":
        return _sesi_json(request, sesi, hak)
    if request.method == "POST":
        p = request.POST
        aksi = p.get("aksi")
        try:
            if aksi in ("kembalikan", "batal_tugas"):
                t = get_object_or_404(Tiket, pk=p.get("tiket"), sesi=sesi)
                if aksi == "kembalikan":
                    svc_sesi.kembalikan(request.user, t, hak=hak)
                    messages.success(request, f"Tugas #{t.id} dibuka lagi 4 jam.")
                else:
                    svc_tiket.batalkan(request.user, t, hak=hak)
                    messages.info(request, f"Tugas #{t.id} dibatalkan; hitungannya tidak dipakai.")
            elif aksi == "lepas_tempat":
                # Tempat tugas banyak tempat yang belum dihitung dilepas (23 Des 2026): karyawan bisa kirim yang lain.
                t = get_object_or_404(Tiket, pk=p.get("tiket"), sesi=sesi)
                svc_tiket.lewati(request.user, t, oleh_pemilik=True, hak=hak)
                messages.success(request, f"{svc_tiket.nama_tempat(t)} dilepas dari tugas #{t.grup or t.id}; "
                                          "tempat lain bisa dikirim tanpa menunggunya.")
            elif aksi == "dihitung_sejak":
                d = svc_sesi.atur_dihitung_sejak(request.user, sesi, p.get("tanggal"), hak=hak)
                messages.success(request, f"Barang yang stoknya diperbarui sejak {d:%d-%m-%Y} dianggap sudah dihitung."
                                 if d else "Semua barang dihitung dari awal di sesi ini.")
            elif aksi == "tugas_cek":
                # Daftar perlu dicek setelah ACC (23 Des 2026) jadi tugas hitung biasa.
                untuk = get_user_model().objects.filter(pk=p.get("untuk") or 0, is_active=True).first()
                tugas = svc_sesi.tugas_cek(request.user, sesi, p.getlist("pilih"), untuk=untuk, hak=hak)
                nama = untuk.first_name or untuk.username
                messages.success(request, f"Tugas cek #{tugas[0].id} dibuka untuk {nama}: {len(tugas)} tempat."
                                 if len(tugas) > 1 else f"Tugas cek #{tugas[0].id} dibuka untuk {nama}.")
            elif aksi == "buka_rak":
                svc_sesi.buka_rak(request.user, sesi, p.get("rak", ""), hak=hak)
                messages.info(request, "Rak dibuka lagi; bisa dihitung dan dipindah lagi.")
            elif aksi == "hapus_hitungan":
                svc_sesi.hapus_hitungan(request.user, sesi, p.get("id"), hak=hak)
                messages.info(request, "Hitungan dibuang.")
            elif aksi == "anggap_nol":
                n = svc_sesi.anggap_nol(request.user, sesi, p.getlist("pilih"), hak=hak)
                messages.success(request, f"{n} barang dicatat 0.")
            elif aksi == "tugas_ulang":
                untuk = get_user_model().objects.filter(pk=p.get("untuk") or 0, is_active=True).first()
                tugas = svc_sesi.tugas_ulang(request.user, sesi, p.getlist("pilih"), untuk=untuk, hak=hak)
                nama = untuk.first_name or untuk.username
                messages.success(request, f"Tugas hitung ulang #{tugas[0].id} dibuka untuk {nama}: {len(tugas)} tempat."
                                 if len(tugas) > 1 else f"Tugas hitung ulang #{tugas[0].id} dibuka untuk {nama}.")
            elif aksi in ("nonaktif", "batal_nonaktif"):
                n = svc_sesi.tandai_nonaktif(request.user, sesi, p.getlist("pilih"), aksi == "nonaktif", hak=hak)
                messages.success(request, f"{n} barang " + ("akan dinonaktifkan saat ACC." if aksi == "nonaktif" else "tidak jadi dinonaktifkan."))
            elif aksi == "pilih_ulang":
                n = svc_sesi.pilih_ulang(request.user, sesi, p.getlist("pilih"), hak=hak)
                messages.success(request, f"{n} baris dipilih untuk dihitung ulang.")
            elif aksi == "batal_pilih":
                n = svc_sesi.batal_pilih(request.user, sesi, p.getlist("pilih"), hak=hak)
                messages.info(request, f"{n} pilihan dibuang.")
            elif aksi == "acak":
                n = svc_sesi.ambil_acak(request.user, sesi, p.get("n"), hak=hak)
                messages.success(request, f"{n} baris acak dipilih untuk dihitung ulang.")
            elif aksi == "rawan":
                pilih = svc_sesi.atur_rawan(request.user, p.getlist("kategori"), hak=hak)
                messages.success(request, f"Kategori rawan: {', '.join(pilih) or 'tidak ada'}.")
            elif aksi == "alasan_wajib":
                svc_sesi.atur_alasan_wajib(request.user, sesi, p.get("nyala") == "1", hak=hak)
                messages.success(request, "Alasan selisih " + ("wajib." if p.get("nyala") == "1" else "tidak wajib."))
            elif aksi == "acc":
                r = svc_sesi.acc(request.user, sesi, hak=hak)
                messages.success(request, f"{sesi.nama} di-ACC. Stok barang yang dihitung sudah disesuaikan." + (
                    f" {len(r['belum'])} barang yang belum dihitung tidak diubah dan masuk daftar Perlu dicek."
                    if r["belum"] else ""))
                for x in r.get("peringatan_harga") or []:
                    messages.warning(request, x)
            elif aksi == "batal":
                svc_sesi.batal(request.user, sesi, hak=hak)
                messages.info(request, "Sesi dibatalkan. Stok tidak berubah.")
        except Tolak as tolak:
            messages.error(request, str(tolak))
        tab = p.get("tab") or request.GET.get("tab") or ""
        return redirect(f"{request.path}?tab={tab}" if tab else request.path)
    tugas = list(Tiket.objects.filter(sesi=sesi).select_related("untuk").annotate(n=Count("hitungan")))
    from master.layanan.opname import lingkup_teks, lokasi_tugas
    for t in tugas:
        t.lingkup_teks, t.lokasi = lingkup_teks(t), lokasi_tugas(t)
        t.pic_sendiri = bool(svc_tiket.peringatan_pic(t))
    # Tugas banyak tempat tampil satu baris (22 Des 2026); rincian tiap tempat (dan aksinya) di bawahnya.
    baris = svc_tiket.satukan_baris(tugas, jumlah="n")
    for t in baris:
        t.pic_grup = any(a.pic_sendiri for a in getattr(t, "anggota", [t]))
        t.berjalan = any(a.bisa_diisi for a in getattr(t, "anggota", [t]))
    konteks = {"menu": "opname", "sesi": sesi, "tugas": tugas, "tugas_baris": baris, "tab": request.GET.get("tab", "")}
    if sesi.status == "buka":
        r = svc_sesi.rekap(sesi)
        tab = konteks["tab"]
        from master.models import SesiHarga
        konteks["jumlah_draf"] = SesiHarga.objects.filter(sesi=sesi).count()
        from master.models import RakSelesai
        konteks["rak_selesai_n"] = RakSelesai.objects.filter(sesi=sesi).count()
        if tab == "rak":
            konteks["kemajuan"] = svc_sesi.kemajuan_rak(sesi)
        if tab == "ulang":
            urut = sorted(r["baris"], key=lambda b: (-(b["nilai_awal"] or 0), b["v"].item_name))
            konteks.update(urut=urut if request.GET.get("semua") else urut[:300], urut_total=len(urut),
                           akurasi=svc_sesi.akurasi(r), kategori=svc_sesi.semua_kategori())
        elif tab == "harga":
            draf = {h.varian_id: h for h in SesiHarga.objects.filter(sesi=sesi)}
            per_v = {}
            for b in r["baris"]:
                x = per_v.setdefault(b["v"].id, {"v": b["v"], "nilai": 0, "hitung": 0})
                x["nilai"] += b["nilai"] or 0
                x["hitung"] += b["hitung"]
            from pos.models import Item
            harga = {(n, v): (j, f, m) for n, v, j, f, m in Item.objects.values_list(
                "item_name", "variant", "max_price", "min_price", "cost_amount")}
            daftar = sorted(per_v.values(), key=lambda x: (-x["nilai"], x["v"].item_name))
            for x in daftar:
                x["jual"], x["floor"], x["modal"] = harga.get((x["v"].item_name, x["v"].variant), (None, None, None))
                x["draf"] = draf.get(x["v"].id)
            konteks.update(harga=daftar if request.GET.get("semua") else daftar[:300], harga_total=len(daftar))
        elif tab == "selisih" and sesi.alasan_wajib:
            from master.models import AlasanSelisih
            konteks["pilihan_alasan"] = AlasanSelisih.PILIHAN
        konteks.update(r=r, admin=_penghitung(), jalan=sum(1 for t in baris if t.berjalan))   # tugas banyak tempat = satu
    else:
        konteks.update(h=svc_sesi.hasil_ringkas(sesi))
        if sesi.status == "disetujui":
            from master.models import SesiCek
            cek = list(SesiCek.objects.filter(sesi=sesi).select_related("varian", "lokasi", "tiket"))
            riwayat = svc_sesi.riwayat_hitung({c.varian_id for c in cek}, kecuali_sesi=sesi.id)
            for c in cek:
                c.terakhir = riwayat.get((c.varian_id, c.lokasi_id))
            konteks.update(cek=cek, admin=_penghitung() if cek else [])
    return render(request, "master/opname_sesi.html", konteks)


def _penghitung():
    """Akun yang bisa diberi tugas hitung (pilihan "Hitung ulang oleh" / "Dicek oleh")."""
    from django.contrib.auth import get_user_model

    from master.layanan import tiket as svc_tiket
    hasil = []
    for u in get_user_model().objects.filter(is_active=True).order_by("first_name", "username"):
        h = hak_pengguna(u)
        if "gudang" in h and "hitung" in svc_tiket.jenis_untuk(h) and not u.is_superuser:
            hasil.append(u)
    return hasil


def _sesi_json(request, sesi, hak):
    """Simpan per baris dari halaman sesi (hitung ulang, draf harga, alasan) tanpa memuat ulang halaman."""
    import json

    from django.http import JsonResponse

    from master.layanan import sesi_opname as svc_sesi
    from master.templatetags.master_tags import qty
    try:
        d = json.loads(request.body.decode("utf-8"))
        assert isinstance(d, dict)
    except (ValueError, UnicodeDecodeError, AssertionError):
        return JsonResponse({"ok": False, "pesan": "Isi kiriman tidak terbaca."}, status=400)
    try:
        aksi = d.get("aksi")
        if aksi == "isi_ulang":
            p = svc_sesi.isi_ulang(request.user, sesi, d.get("varian"), d.get("lokasi"), d.get("jumlah"),
                                   hak=hak, catatan=d.get("catatan") or "")
            return JsonResponse({"ok": True, "pesan": "Tersimpan.", "awal": qty(p.awal, p.varian),
                                 "ulang": qty(p.ulang, p.varian), "beda": p.ulang - (p.awal or 0),
                                 "beda_teks": qty(abs(p.ulang - (p.awal or 0)), p.varian)})
        if aksi == "harga":
            svc_sesi.simpan_harga(request.user, sesi, d.get("varian"), modal=d.get("modal") or "",
                                  jual=d.get("jual") or "", floor=d.get("floor") or "", hak=hak)
            return JsonResponse({"ok": True, "pesan": "Draf tersimpan."})
        if aksi == "alasan":
            svc_sesi.isi_alasan(request.user, sesi, d.get("varian"), d.get("lokasi"), d.get("alasan") or "",
                                hak=hak, catatan=d.get("catatan") or "")
            return JsonResponse({"ok": True, "pesan": "Tersimpan."})
    except Tolak as e:
        return JsonResponse({"ok": False, "pesan": str(e)}, status=400)
    return JsonResponse({"ok": False, "pesan": "Permintaan tidak dikenali."}, status=400)
