"""Halaman Performa server (14 Des 2026). Angka langsung hanya dihitung selama halaman dibuka."""
from django.http import JsonResponse
from django.shortcuts import render

from config import performa as catat
from master.akun.akses import perlu
from master.layanan import performa


@perlu("pengaturan")
def server(request):
    jam = 168 if request.GET.get("rentang") == "7" else 24
    return render(request, "master/server.html", {"menu": "server", "aktif": catat.AKTIF, "jam": jam,
                                                  **performa.ringkasan(jam)})


@perlu("pengaturan")
def server_langsung(request):
    return JsonResponse(performa.sekarang())
