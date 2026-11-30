"""Halaman Barang → Nama rusak (30 Nov 2026)."""
from django.contrib import messages
from django.shortcuts import redirect, render

from master.akun.akses import hak_pengguna, perlu
from master.layanan import nama_rusak as svc


@perlu("ganti_nama")
def halaman(request):
    if request.method == "POST":
        pilihan = []
        for k in request.POST.getlist("pilih"):
            jenis, _, pk = k.partition(":")
            baru = (request.POST.get(f"baru_{k}") or "").strip()
            if jenis in ("item", "varian") and pk.isdigit() and baru:
                pilihan.append((jenis, int(pk), baru))
        if not pilihan:
            messages.error(request, "Centang dulu nama yang mau dibetulkan.")
        else:
            ok, gagal = svc.terapkan(request.user, pilihan, hak=hak_pengguna(request.user))
            if ok:
                messages.success(request, f"{ok} nama dibetulkan.")
            for lama, pesan in gagal[:10]:
                messages.error(request, f"{lama}: {pesan}")
        return redirect("master:nama_rusak")
    return render(request, "master/nama_rusak.html", {"menu": "nama_rusak", "daftar": svc.daftar()})
