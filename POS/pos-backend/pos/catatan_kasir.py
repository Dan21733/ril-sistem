"""Catatan kejadian tablet kasir (10 Des 2026).

Tablet mengirim kejadian penting secara berkala; pemilik membacanya di master
(Karyawan > Catatan tablet) supaya hambatan yang tidak pernah dilaporkan
karyawan tetap kelihatan.
"""
import datetime
import re

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import CatatanKasir

BATAS_KIRIM = 500
SIMPAN_HARI = 60
JENIS_SAH = re.compile(r"^[a-z0-9_]{1,40}$")
KUNCI_TERLARANG = {"pin", "approver_pin", "approverpin", "cashier_pin", "token", "blob"}


def _rapikan(data):
    """Hanya nilai sederhana, teks dipotong, tanpa kunci rahasia."""
    if not isinstance(data, dict):
        return {}
    hasil = {}
    for kunci, nilai in list(data.items())[:30]:
        kunci = str(kunci)[:40]
        if kunci.lower() in KUNCI_TERLARANG:
            continue
        if isinstance(nilai, bool) or nilai is None or isinstance(nilai, (int, float)):
            hasil[kunci] = nilai
        else:
            hasil[kunci] = str(nilai)[:300]
    return hasil


def simpan(device_code, catatan):
    """Simpan satu kiriman tablet; baris rusak dilewati, bukan menggagalkan semuanya."""
    sekarang = timezone.now()
    baris = []
    for c in (catatan or [])[:BATAS_KIRIM]:
        if not isinstance(c, dict):
            continue
        jenis = str(c.get("jenis") or "")
        waktu = parse_datetime(str(c.get("waktu") or ""))
        if not JENIS_SAH.match(jenis) or waktu is None:
            continue
        if timezone.is_naive(waktu):
            waktu = timezone.make_aware(waktu, datetime.timezone.utc)
        baris.append(CatatanKasir(device_code=device_code, waktu=waktu, jenis=jenis,
                                  data=_rapikan(c.get("data")), diterima=sekarang))
    CatatanKasir.objects.bulk_create(baris)
    CatatanKasir.objects.filter(waktu__lt=sekarang - datetime.timedelta(days=SIMPAN_HARI)).delete()
    return len(baris)
