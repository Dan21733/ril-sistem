"""Performa server (14 Des 2026): contoh keadaan server dari penjadwal tiap menit, angka langsung untuk
halaman yang sedang dibuka, dan ringkasan riwayat. Catatan per permintaan ditulis config/performa.py.

Angka CPU/RAM/beban dibaca dari /proc dan berlaku untuk seluruh mesin server (bukan per container):
container tidak diberi akses ke Docker, sengaja, demi keamanan.
"""
import os
import shutil
import time
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.db.models import Avg, Count, Max
from django.utils import timezone

from config import performa as catat
from master.models import PerformaLambat, PerformaMenit, PerformaServer

SIMPAN_HARI = 31          # 1 bulan (19 Des 2026, sebelumnya 14 hari): masalah 2-3 minggu lalu masih bisa dilacak
_cpu_lalu = None
_bersih_terakhir = None


def _cpu_angka():
    try:
        with open("/proc/stat") as f:
            v = [int(x) for x in f.readline().split()[1:]]
        return sum(v), v[3] + (v[4] if len(v) > 4 else 0)
    except Exception:
        return None


def _persen(a, b):
    if not a or not b or b[0] <= a[0]:
        return None
    return round(100 * (1 - (b[1] - a[1]) / (b[0] - a[0])), 1)


def _ram():
    try:
        m = {}
        with open("/proc/meminfo") as f:
            for baris in f:
                k, v = baris.split(":", 1)
                m[k] = int(v.split()[0])
        return (m["MemTotal"] - m.get("MemAvailable", m["MemFree"])) // 1024, m["MemTotal"] // 1024
    except Exception:
        return None, None


def _beban():
    try:
        with open("/proc/loadavg") as f:
            return float(f.read().split()[0])
    except Exception:
        return None


def _disk():
    hasil = []
    for label, path in (("Sistem", "/"), ("Data (foto, cadangan)", getattr(settings, "MEDIA_ROOT", None))):
        try:
            if path and os.path.exists(path):
                u = shutil.disk_usage(path)
                hasil.append({"label": label, "bebas_gb": round(u.free / 1e9, 1), "total_gb": round(u.total / 1e9, 1)})
        except Exception:
            pass
    return hasil


def _db():
    if connection.vendor != "postgresql":
        return None, None
    try:
        with connection.cursor() as c:
            c.execute("SELECT pg_database_size(current_database()), "
                      "(SELECT count(*) FROM pg_stat_activity WHERE datname = current_database())")
            ukuran, koneksi = c.fetchone()
        return int(ukuran // (1024 * 1024)), int(koneksi)
    except Exception:
        return None, None


def sekarang():
    """Angka saat ini, hanya dihitung kalau halaman Performa server sedang dibuka."""
    a = _cpu_angka()
    time.sleep(0.3)
    b = _cpu_angka()
    pakai, total = _ram()
    db_mb, koneksi = _db()
    return {"waktu": timezone.localtime().strftime("%H:%M:%S"), "cpu": _persen(a, b), "beban": _beban(),
            "inti": os.cpu_count(), "ram_pakai_mb": pakai, "ram_total_mb": total, "disk": _disk(),
            "db_mb": db_mb, "koneksi_db": koneksi}


def query_termahal(n=10):
    """10 query dengan total waktu terbesar dari pg_stat_statements (nilai sudah dinormalkan jadi $1).
    None = belum tersedia (bukan PostgreSQL, atau server belum memuat pg_stat_statements)."""
    if connection.vendor != "postgresql":
        return None
    from django.db import transaction
    try:
        with transaction.atomic(), connection.cursor() as c:
            c.execute("SELECT query, calls, total_exec_time, mean_exec_time, rows FROM pg_stat_statements "
                      "WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database()) "
                      "ORDER BY total_exec_time DESC LIMIT %s", [n])
            daftar = [{"sql": q, "kali": k, "total_ms": round(t), "rata_ms": round(r, 1), "baris": b}
                      for q, k, t, r, b in c.fetchall()]
            c.execute("SELECT stats_reset FROM pg_stat_statements_info")
            sejak = c.fetchone()[0]
        return {"daftar": daftar, "sejak": timezone.localtime(sejak) if sejak else None}
    except Exception:
        return None


def reset_query():
    if connection.vendor != "postgresql":
        return
    from django.db import transaction
    try:
        with transaction.atomic(), connection.cursor() as c:
            c.execute("SELECT pg_stat_statements_reset()")
    except Exception:
        pass


def rekam():
    """Dipanggil master_jadwal tiap putaran (±1 menit): satu baris. Data > SIMPAN_HARI (31 hari) dibuang sejam sekali."""
    global _cpu_lalu, _bersih_terakhir
    if not catat.AKTIF:
        return None
    kini = _cpu_angka()
    cpu, _cpu_lalu = _persen(_cpu_lalu, kini), kini
    pakai, total = _ram()
    db_mb, koneksi = _db()
    disk = _disk()
    data = disk[-1] if disk else None
    s = PerformaServer.objects.create(waktu=timezone.now(), beban=_beban(), cpu=cpu, ram_pakai_mb=pakai,
                                      ram_total_mb=total, disk_bebas_gb=data["bebas_gb"] if data else None,
                                      db_mb=db_mb, koneksi_db=koneksi)
    if _bersih_terakhir is None or timezone.now() - _bersih_terakhir > timedelta(hours=1):
        batas = timezone.now() - timedelta(days=SIMPAN_HARI)
        for model in (PerformaMenit, PerformaLambat, PerformaServer):
            model.objects.filter(waktu__lt=batas).delete()
        from master.models import ErrorServer, KejadianKeamanan
        ErrorServer.objects.filter(terakhir__lt=timezone.now() - timedelta(days=90)).delete()
        KejadianKeamanan.objects.filter(jendela__lt=timezone.now() - timedelta(days=365)).delete()
        _bersih_terakhir = timezone.now()
    return s


def _dengan_query(qs):
    import json
    hasil = list(qs)
    for d in hasil:
        try:
            d.terlama = json.loads(d.query_terlama or "[]")
        except ValueError:
            d.terlama = []
    return hasil


def ringkasan(jam=24):
    akhir = timezone.now()
    lebar = 15 if jam <= 24 else (120 if jam <= 168 else 480)    # menit per batang (30 hari: 8 jam, 90 batang)
    awal = akhir - timedelta(minutes=jam * 60)
    n = jam * 60 // lebar
    batang = [{"jumlah": 0, "lambat": 0, "maks_ms": 0, "cpu": None, "beban": None} for _ in range(n)]

    def ke(w):
        return int((w - awal).total_seconds() // 60 // lebar)

    total = {"layanan": "Semua", "jumlah": 0, "ms": 0, "lambat": 0, "query": 0, "maks": 0}
    per_layanan, per_menit = {}, {}
    for w, lay, j, t, mk, lb, q in PerformaMenit.objects.filter(waktu__gte=awal).values_list(
            "waktu", "layanan", "jumlah", "total_ms", "maks_ms", "lambat", "jml_query"):
        i = ke(w)
        if 0 <= i < n:
            b = batang[i]
            b["jumlah"] += j
            b["lambat"] += lb
            b["maks_ms"] = max(b["maks_ms"], mk)
        pl = per_layanan.setdefault(lay, {"layanan": lay.capitalize(), "jumlah": 0, "ms": 0, "lambat": 0, "query": 0, "maks": 0})
        for d in (pl, total):
            d["jumlah"] += j
            d["ms"] += t
            d["lambat"] += lb
            d["query"] += q
            d["maks"] = max(d["maks"], mk)
        per_menit[w] = per_menit.get(w, 0) + j
    for w, cpu, beban in PerformaServer.objects.filter(waktu__gte=awal).values_list("waktu", "cpu", "beban"):
        i = ke(w)
        if 0 <= i < n:
            if cpu is not None:
                batang[i]["cpu"] = max(batang[i]["cpu"] or 0, cpu)
            if beban is not None:
                batang[i]["beban"] = max(batang[i]["beban"] or 0, beban)
    baris = sorted(per_layanan.values(), key=lambda d: -d["jumlah"]) + [total]
    for d in baris:
        d["rata_ms"] = round(d["ms"] / d["jumlah"]) if d["jumlah"] else 0
        d["rata_query"] = round(d["query"] / d["jumlah"], 1) if d["jumlah"] else 0
    tertinggi = max((b["jumlah"] for b in batang), default=0) or 1
    for i, b in enumerate(batang):
        b["mulai"] = timezone.localtime(awal + timedelta(minutes=i * lebar))
        b["tinggi"] = round(100 * b["jumlah"] / tertinggi)
        b["tinggi_cpu"] = round(b["cpu"]) if b["cpu"] is not None else 0
    puncak = max(per_menit.items(), key=lambda x: x[1]) if per_menit else None
    return {
        "batang": batang, "lebar_menit": lebar, "per_layanan": baris if per_layanan else [],
        "puncak": {"waktu": timezone.localtime(puncak[0]), "jumlah": puncak[1]} if puncak else None,
        "lambat_teratas": list(PerformaLambat.objects.filter(waktu__gte=awal).values("layanan", "alamat")
                               .annotate(n=Count("id"), rata=Avg("ms"), maks=Max("ms"), q=Avg("jml_query"))
                               .order_by("-n", "-maks")[:15]),
        "lambat_terakhir": _dengan_query(PerformaLambat.objects.filter(waktu__gte=awal).order_by("-waktu")[:20]),
        "query_termahal": query_termahal(),
        "contoh_terakhir": PerformaServer.objects.order_by("-waktu").first(),
    }


def _baris_terakhir(jejak):
    """'file.py:123 di fungsi' dari baris File terakhir jejak (tanpa nilai)."""
    import re
    ada = re.findall(r'File "([^"]+)", line (\d+), in (\S+)', jejak or "")
    if not ada:
        return ""
    f, n, fn = ada[-1]
    return f"{f.replace(os.sep, '/').split('/pos-backend/')[-1]}:{n} di {fn}"


def teks_salin(jam=24):
    """Ringkasan halaman Performa sebagai teks biasa, untuk ditempel ke Nova (15 Des 2026).
    Isinya sama dengan yang tampil: alamat tanpa query string, SQL tanpa nilai. Pesan error bisa memuat
    nilai, jadi dipotong pendek; baca dulu sebelum dikirim."""
    from master.models import ErrorServer
    r = ringkasan(jam)
    sekarang = timezone.localtime()
    rentang = f"{jam // 24} hari" if jam > 24 else f"{jam} jam"
    o = [f"# Performa server · {rentang} terakhir · disalin {sekarang:%d %b %Y %H:%M}", ""]
    c = r["contoh_terakhir"]
    if c:
        o.append(f"Server terakhir ({timezone.localtime(c.waktu):%H:%M}): beban {c.beban}, CPU {c.cpu}%, "
                 f"RAM {c.ram_pakai_mb}/{c.ram_total_mb} MB, disk bebas {c.disk_bebas_gb} GB, "
                 f"database {c.db_mb} MB, koneksi {c.koneksi_db}")
    if r["puncak"]:
        o.append(f"Puncak: {r['puncak']['jumlah']} permintaan/menit pada {r['puncak']['waktu']:%d %b %H:%M}")
    o += ["", "## Per aplikasi", "aplikasi | permintaan | rata ms | maks ms | lambat | rata query"]
    o += [f"{d['layanan']} | {d['jumlah']} | {d['rata_ms']} | {d['maks']} | {d['lambat']} | {d['rata_query']}"
          for d in r["per_layanan"]]
    o += ["", "## Halaman paling sering lambat (>= 0,5 detik atau error)", "aplikasi | alamat | kali | rata ms | maks ms | rata query"]
    o += [f"{d['layanan']} | {d['alamat']} | {d['n']} | {round(d['rata'])} | {d['maks']} | {round(d['q'] or 0)}"
          for d in r["lambat_teratas"]]
    o += ["", "## 20 kejadian lambat terakhir"]
    for d in r["lambat_terakhir"]:
        o.append(f"- {timezone.localtime(d.waktu):%d %b %H:%M:%S} {d.layanan} {d.metode} {d.alamat} · "
                 f"{d.ms} ms · {d.jml_query} query · status {d.status}")
        for q in d.terlama:
            o.append(f"    {q['ms']} ms: {' '.join(q['sql'].split())[:600]}")
    qt = r["query_termahal"]
    o += ["", "## Query database termahal (pg_stat_statements)"]
    if qt is None:
        o.append("belum tersedia")
    else:
        if qt["sejak"]:
            o.append(f"dihitung sejak {qt['sejak']:%d %b %H:%M}")
        for i, q in enumerate(qt["daftar"], 1):
            o.append(f"{i}. kali {q['kali']} · total {q['total_ms']} ms · rata {q['rata_ms']} ms · baris {q['baris']}")
            o.append(f"   {' '.join(q['sql'].split())[:1500]}")
    err = list(ErrorServer.objects.filter(selesai=False).order_by("-terakhir")[:15])
    o += ["", f"## Error server belum selesai ({len(err)})"]
    for e in err:
        o.append(f"- {e.layanan} {e.metode} {e.alamat} · {e.jenis} · {e.jumlah}x · terakhir "
                 f"{timezone.localtime(e.terakhir):%d %b %H:%M} · {_baris_terakhir(e.jejak)}")
        if e.pesan:
            o.append(f"    pesan: {' '.join(e.pesan.split())[:200]}")
    return "\n".join(o) + "\n"
