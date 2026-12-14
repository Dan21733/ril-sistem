"""Catatan performa server (14 Des 2026): ringan, hanya angka.

Per layanan (master / gudang / kasir) dikumpulkan di memori per menit lalu ditulis satu baris per menit:
jumlah permintaan, total & maksimum waktu, jumlah yang lambat, jumlah query. Permintaan yang lambat
(>= 500 ms) atau error 5xx dicatat satu per satu: alamat (angka diganti <n>, tanpa query string), status,
waktu, jumlah query. Tidak ada isi permintaan, pengguna, atau data toko yang disimpan.

Hanya aktif kalau env RIL_PERFORMA=1 (compose: bawaan nyala). Mati = middleware tidak dipasang sama sekali.
Tabel dibuat migrasi master; layanan kasir menulis lewat SQL biasa karena app master tidak dipasang di sana.
"""
import os
import re
import threading
import time

from django.core.exceptions import MiddlewareNotUsed
from django.db import connection, transaction
from django.utils import timezone

AKTIF = os.environ.get("RIL_PERFORMA") == "1"
BATAS_LAMBAT_MS = 500
_ANGKA = re.compile(r"/\d+(?=/|$)")
_LEWATI = ("/static/", "/media/")


def nama_layanan():
    m = os.environ.get("DJANGO_SETTINGS_MODULE", "")
    if m.endswith("settings_gudang"):
        return "gudang"
    return "master" if m.startswith("master") else "kasir"


def rapikan_alamat(path):
    return _ANGKA.sub("/<n>", path)[:200]


class CatatPerforma:
    def __init__(self, get_response):
        if not AKTIF:
            raise MiddlewareNotUsed
        self.get_response = get_response
        self.layanan = nama_layanan()
        self.kunci = threading.Lock()
        self.menit = None
        self.isi = None

    def __call__(self, request):
        path = request.path
        if path.startswith(_LEWATI) or path.endswith("/server/langsung/"):
            return self.get_response(request)
        hitung = [0]
        terlama = []          # (ms, sql tanpa nilai) 3 terlama, 14 Des 2026

        def pantau(execute, sql, params, many, context):
            hitung[0] += 1
            t = time.perf_counter()
            try:
                return execute(sql, params, many, context)
            finally:
                d = (time.perf_counter() - t) * 1000
                if len(terlama) < 3 or d > terlama[-1][0]:
                    terlama.append((round(d, 1), str(sql)[:500]))
                    terlama.sort(key=lambda x: -x[0])
                    del terlama[3:]

        mulai = time.perf_counter()
        with connection.execute_wrapper(pantau):
            respons = self.get_response(request)
        ms = int((time.perf_counter() - mulai) * 1000)
        try:
            self.catat(request.method, path, respons.status_code, ms, hitung[0], terlama)
            if respons.status_code in (401, 403):
                from config.catat import catat_keamanan
                catat_keamanan("akses_ditolak", request=request, sasaran=rapikan_alamat(path))
        except Exception:  # catatan performa tidak boleh mengganggu permintaan
            pass
        return respons

    def catat(self, metode, path, status, ms, query, terlama=None):
        menit = timezone.now().replace(second=0, microsecond=0)
        lambat = ms >= BATAS_LAMBAT_MS or status >= 500
        siram = None
        with self.kunci:
            if self.menit != menit:
                if self.menit is not None:
                    siram = (self.menit, self.isi)
                self.menit, self.isi = menit, [0, 0, 0, 0, 0]
            i = self.isi
            i[0] += 1
            i[1] += ms
            i[2] = max(i[2], ms)
            i[3] += 1 if lambat else 0
            i[4] += query
        if siram:
            w, (n, total, maks, lb, q) = siram
            _sql("INSERT INTO master_performamenit (waktu, layanan, jumlah, total_ms, maks_ms, lambat, jml_query) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (waktu, layanan) DO UPDATE SET "
                 "jumlah = master_performamenit.jumlah + EXCLUDED.jumlah, "
                 "total_ms = master_performamenit.total_ms + EXCLUDED.total_ms, "
                 "maks_ms = CASE WHEN EXCLUDED.maks_ms > master_performamenit.maks_ms THEN EXCLUDED.maks_ms "
                 "ELSE master_performamenit.maks_ms END, "
                 "lambat = master_performamenit.lambat + EXCLUDED.lambat, "
                 "jml_query = master_performamenit.jml_query + EXCLUDED.jml_query",
                 [w, self.layanan, n, total, maks, lb, q])
        if lambat:
            import json
            _sql("INSERT INTO master_performalambat (waktu, layanan, metode, alamat, status, ms, jml_query, query_terlama) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                 [timezone.now(), self.layanan, metode[:8], rapikan_alamat(path), status, ms, query,
                  json.dumps([{"ms": d, "sql": s} for d, s in (terlama or [])])])


def _sql(sql, params):
    with transaction.atomic(), connection.cursor() as c:
        c.execute(sql, params)
