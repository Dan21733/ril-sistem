"""Ringkasan catatan kejadian tablet kasir untuk pemilik (10 Des 2026)."""
import datetime
from collections import defaultdict

from django.utils import timezone

from pos.models import CatatanKasir, Device, DeviceStatus

LABEL = {
    "aplikasi_buka": "Aplikasi kasir dibuka / dimuat ulang",
    "bayar_buka": "Buka layar bayar",
    "bayar_kirim": "Tekan simpan (PIN sudah diisi)",
    "bayar_selesai": "Nota selesai",
    "bayar_galat": "Nota gagal disimpan",
    "bayar_ditolak": "Tekan simpan saat kasir masih terkunci",
    "status": "Status checkout berubah",
    "foto_dipilih": "Foto bukti masuk dari kamera",
    "foto_batal": "Kamera ditutup tanpa foto",
    "foto_siap": "Foto bukti siap",
    "foto_galat": "Foto bukti gagal diproses",
    "foto_lama_dibuang": "Foto nota sebelumnya dibuang dari layar",
    "bukti_gagal_kirim": "Bukti transfer gagal dikirim ke server",
    "cetak_galat": "Cetak gagal",
    "daftar_salinan": "Daftar barang memakai salinan tablet",
    "daftar_server": "Daftar barang kembali dari server",
}

GALAT = {"bayar_galat", "bayar_ditolak", "foto_galat", "bukti_gagal_kirim", "cetak_galat"}


def nama_tablet():
    status = dict(DeviceStatus.objects.values_list("device_id", "nama"))
    return {d.device_code: (status.get(d.id) or "") for d in Device.objects.all()}


def ringkasan(hari=7):
    """Satu baris per tablet untuk `hari` terakhir."""
    mulai = timezone.now() - datetime.timedelta(days=hari)
    nama = nama_tablet()
    per = defaultdict(lambda: defaultdict(int))
    lama = defaultdict(list)
    for kode, jenis, data in CatatanKasir.objects.filter(waktu__gte=mulai).values_list("device_code", "jenis", "data"):
        p = per[kode]
        p[jenis] += 1
        if jenis in GALAT:
            p["galat"] += 1
        if jenis == "status" and isinstance(data, dict) and data.get("ke") == "review":
            p["galat"] += 1
        if jenis == "bayar_kirim" and isinstance(data, dict) and isinstance(data.get("ms_sejak_buka"), (int, float)):
            lama[kode].append(data["ms_sejak_buka"])
    hasil = []
    for kode in sorted(per):
        p = per[kode]
        daftar = sorted(lama[kode])
        hasil.append({
            "kode": kode, "nama": nama.get(kode, ""),
            "nota": p["bayar_kirim"], "galat": p["galat"],
            "foto_gagal": p["foto_galat"] + p["foto_batal"], "foto_dibuang": p["foto_lama_dibuang"],
            "dimuat_ulang": p["aplikasi_buka"], "cetak_gagal": p["cetak_galat"],
            "lama_tengah": round(daftar[len(daftar) // 2] / 1000) if daftar else None,
            "lama_terlama": round(daftar[-1] / 1000) if daftar else None,
        })
    return hasil


def _teks(nilai):
    if isinstance(nilai, bool):
        return "ya" if nilai else "tidak"
    return "-" if nilai is None else nilai


def linimasa(device_code, tanggal, hanya_galat=False):
    """Kejadian satu tablet pada satu tanggal (waktu lokal), urut waktu."""
    zona = timezone.get_current_timezone()
    awal = timezone.make_aware(datetime.datetime.combine(tanggal, datetime.time.min), zona)
    qs = CatatanKasir.objects.filter(device_code=device_code, waktu__gte=awal,
                                     waktu__lt=awal + datetime.timedelta(days=1)).order_by("waktu", "id")
    hasil = []
    for c in qs[:2000]:
        galat = c.jenis in GALAT or (c.jenis == "status" and c.data.get("ke") == "review")
        if hanya_galat and not galat:
            continue
        hasil.append({"c": c, "label": LABEL.get(c.jenis, c.jenis), "galat": galat,
                      "rincian": " · ".join(f"{k}: {_teks(v)}" for k, v in c.data.items())})
    return hasil
