"""Catatan error server & kejadian keamanan (14 Des 2026). Lihat claude/rancangan-logging.md.

- SimpanError: handler logging untuk level ERROR (dipasang di settings.LOGGING). Error yang sama
  (sidik = layanan + alamat + jenis + baris kode terakhir) digabung jadi satu baris dengan hitungan.
  Disimpan: alamat tanpa query string, jenis & pesan error, jejak kode TANPA nilai variabel, akun, asal.
  Tidak disimpan: isi form (ada PIN), query string, cookie, header.
- catat_keamanan(): PIN salah/terkunci, login gagal, akses ditolak (401/403). Diringkas per jendela
  10 menit per (jenis, layanan, asal, sasaran) supaya percobaan beruntun tidak membanjiri tabel.

Hanya aktif kalau RIL_PERFORMA=1 (sama dengan catatan performa). Tabel milik migrasi master; layanan
kasir menulis lewat SQL biasa. Kegagalan menulis tidak pernah menggagalkan permintaan.
"""
import hashlib
import logging
import threading
import time
import traceback

from django.db import connection, transaction
from django.utils import timezone

from config import performa

_lokal = threading.local()
_batas = {"menit": None, "n": 0}
BATAS_PER_MENIT = 60          # error baru yang ditulis per menit per proses; sisanya cukup di log container


def asal(request):
    if request is None:
        return ""
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return (xff.split(",")[0].strip() or request.META.get("REMOTE_ADDR", ""))[:64]


def _akun(request):
    u = getattr(request, "user", None)
    try:
        return u.get_username()[:150] if u is not None and u.is_authenticated else ""
    except Exception:
        return ""


def _tulis(sql, params):
    if getattr(_lokal, "sibuk", False):        # jangan rekursif kalau database sendiri yang error
        return
    _lokal.sibuk = True
    try:
        with transaction.atomic(), connection.cursor() as c:
            c.execute(sql, params)
    except Exception:
        pass
    finally:
        _lokal.sibuk = False


def _boleh_tulis():
    menit = int(time.time() // 60)
    if _batas["menit"] != menit:
        _batas["menit"], _batas["n"] = menit, 0
    _batas["n"] += 1
    return _batas["n"] <= BATAS_PER_MENIT


class SimpanError(logging.Handler):
    def emit(self, record):
        if not performa.AKTIF or not _boleh_tulis():
            return
        try:
            request = getattr(record, "request", None)
            request = request if hasattr(request, "META") else None
            jenis, pesan, jejak, baris = "", record.getMessage(), "", ""
            if record.exc_info and record.exc_info[0] is not None:
                tipe, nilai, tb = record.exc_info
                jenis = tipe.__name__
                pesan = str(nilai) or pesan
                jejak = "".join(traceback.format_exception(tipe, nilai, tb))[-8000:]
                akhir = traceback.extract_tb(tb)[-1:] if tb else []
                baris = f"{akhir[0].filename}:{akhir[0].lineno}" if akhir else ""
            alamat = performa.rapikan_alamat(request.path) if request is not None else ""
            layanan = performa.nama_layanan()
            dasar = "|".join([layanan, alamat, jenis or record.name, baris or str(record.msg)[:200]])
            sidik = hashlib.sha1(dasar.encode()).hexdigest()
            sekarang = timezone.now()
            status = getattr(record, "status_code", None) or (500 if request is not None else None)
            _tulis("INSERT INTO master_errorserver (sidik, layanan, sumber, metode, alamat, alamat_terakhir, status, "
                   "jenis, pesan, jejak, akun, asal, pertama, terakhir, jumlah, selesai) "
                   "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s) "
                   "ON CONFLICT (sidik) DO UPDATE SET jumlah = master_errorserver.jumlah + 1, "
                   "terakhir = EXCLUDED.terakhir, pesan = EXCLUDED.pesan, jejak = EXCLUDED.jejak, "
                   "alamat_terakhir = EXCLUDED.alamat_terakhir, akun = EXCLUDED.akun, asal = EXCLUDED.asal, "
                   "selesai = %s",
                   [sidik, layanan, record.name[:100], (request.method if request is not None else "")[:8], alamat,
                    (request.path if request is not None else "")[:300], status, jenis[:100], pesan[:1000], jejak,
                    _akun(request), asal(request), sekarang, sekarang, False, False])
        except Exception:
            pass


def catat_keamanan(jenis, *, request=None, sasaran="", layanan=None):
    """jenis: pin_salah, pin_terkunci, login_gagal, akses_ditolak."""
    if not performa.AKTIF:
        return
    sekarang = timezone.now()
    jendela = sekarang.replace(minute=sekarang.minute - sekarang.minute % 10, second=0, microsecond=0)
    _tulis("INSERT INTO master_kejadiankeamanan (jendela, jenis, layanan, asal, sasaran, akun, jumlah, terakhir) "
           "VALUES (%s, %s, %s, %s, %s, %s, 1, %s) ON CONFLICT (jendela, jenis, layanan, asal, sasaran) "
           "DO UPDATE SET jumlah = master_kejadiankeamanan.jumlah + 1, terakhir = EXCLUDED.terakhir, "
           "akun = EXCLUDED.akun",
           [jendela, jenis[:20], (layanan or performa.nama_layanan())[:10], asal(request), str(sasaran)[:150],
            _akun(request), sekarang])
