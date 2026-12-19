"""Simpan denah (14 Nov 2026). Tampil dan diubah di halaman Rak sejak 19 Des 2026; GET di sini hanya mengarahkan."""
import json

from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse

from master.akun.akses import perlu
from master.layanan import denah as svc
from master.layanan.inti import Tolak
from master.models import Lokasi, Ruang


@perlu("kelola_rak")
def denah(request, lokasi_id):
    lokasi = get_object_or_404(Lokasi, pk=lokasi_id)
    ruang_pilih = None
    if request.GET.get("ruang"):
        ruang_pilih = get_object_or_404(Ruang, pk=request.GET["ruang"], lokasi=lokasi)
    if request.method == "POST":
        try:
            isi = json.loads(request.body or b"{}")
            if ruang_pilih is not None:
                svc.simpan_ruang(request.user, ruang_pilih, isi.get("blok"))
            else:
                svc.simpan_lokasi(request.user, lokasi, isi.get("ruang"))
        except (ValueError, AttributeError):
            return JsonResponse({"pesan": "Isi denah tidak terbaca."}, status=400)
        except Tolak as tolak:
            return JsonResponse({"pesan": str(tolak)}, status=409)
        return JsonResponse({"ok": True})
    # Halaman denah sendiri digabung ke halaman Rak (19 Des 2026); alamat lama diarahkan ke sana.
    tujuan = f"{reverse('master:rak')}?lokasi={lokasi.pk}"
    return redirect(tujuan + (f"&ruang={ruang_pilih.pk}" if ruang_pilih else ""))
