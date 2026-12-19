"""Halaman Performa server (14 Des 2026). Angka langsung hanya dihitung selama halaman dibuka."""
from datetime import timedelta

from django.db.models import Max, Sum
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from config import performa as catat
from master.akun.akses import perlu
from master.layanan import performa
from master.models import ErrorServer, KejadianKeamanan


@perlu("pengaturan")
def server(request):
    if request.method == "POST" and request.POST.get("aksi") == "reset_query":
        performa.reset_query()                      # mulai hitung ulang setelah ada perbaikan
        return redirect(request.get_full_path())
    rentang = request.GET.get("rentang") if request.GET.get("rentang") in ("7", "30") else ""
    jam = {"7": 168, "30": 720}.get(rentang, 24)
    if request.GET.get("salin") == "1":
        from django.http import HttpResponse
        r = HttpResponse(performa.teks_salin(jam), content_type="text/plain; charset=utf-8")
        if request.GET.get("unduh") == "1":
            r["Content-Disposition"] = f'attachment; filename="performa-{timezone.localtime():%Y%m%d-%H%M}.txt"'
        return r
    return render(request, "master/server.html", {"menu": "server", "aktif": catat.AKTIF, "jam": jam, "rentang": rentang,
                                                  **performa.ringkasan(jam)})


@perlu("pengaturan")
def server_langsung(request):
    return JsonResponse(performa.sekarang())


@perlu("pengaturan")
def error_server(request):
    """Error server yang tercatat (14 Des 2026). Error sama digabung; tandai selesai setelah dibenahi."""
    if request.method == "POST":
        ids = [i for i in request.POST.getlist("id") if i.isdigit()]
        if request.POST.get("aksi") == "selesai" and ids:
            ErrorServer.objects.filter(pk__in=ids).update(selesai=True)
        return redirect(request.get_full_path())
    semua = request.GET.get("semua") == "1"
    qs = ErrorServer.objects.order_by("selesai", "-terakhir")
    if not semua:
        qs = qs.filter(selesai=False)
    return render(request, "master/error_server.html", {
        "menu": "error_server", "aktif": catat.AKTIF, "semua": semua, "daftar": list(qs[:200]),
        "jumlah_selesai": ErrorServer.objects.filter(selesai=True).count()})


@perlu("pengaturan")
def keamanan(request):
    """PIN salah/terkunci, login gagal, akses ditolak (14 Des 2026)."""
    hari = 30 if request.GET.get("rentang") == "30" else 7
    qs = KejadianKeamanan.objects.filter(jendela__gte=timezone.now() - timedelta(days=hari))
    label = dict(KejadianKeamanan.JENIS)
    ringkas = [{"jenis": label.get(d["jenis"], d["jenis"]), "n": d["n"]}
               for d in qs.values("jenis").annotate(n=Sum("jumlah")).order_by("-n")]
    per_sumber = list(qs.values("jenis", "layanan", "asal", "sasaran").annotate(n=Sum("jumlah"), akhir=Max("terakhir"))
                      .order_by("-n")[:50])
    for d in per_sumber:
        d["label"] = label.get(d["jenis"], d["jenis"])
    return render(request, "master/keamanan.html", {
        "menu": "keamanan", "aktif": catat.AKTIF, "hari": hari, "ringkas": ringkas, "per_sumber": per_sumber,
        "terakhir": list(qs.order_by("-terakhir")[:40])})
