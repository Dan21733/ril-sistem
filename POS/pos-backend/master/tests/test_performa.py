"""Catatan & halaman Performa server (14 Des 2026)."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.exceptions import MiddlewareNotUsed
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from config import performa as catat
from master.layanan import performa
from master.models import PerformaLambat, PerformaMenit, PerformaServer


class PerformaTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        from master.layanan.legacy import buat_tabel_pos
        buat_tabel_pos()                                          # tabel kasir untuk menu master

    def test_mati_tanpa_env(self):
        with mock.patch.object(catat, "AKTIF", False), self.assertRaises(MiddlewareNotUsed):
            catat.CatatPerforma(lambda r: HttpResponse())

    def test_ringkas_per_menit_dan_catat_yang_lambat(self):
        with mock.patch.object(catat, "AKTIF", True):
            mw = catat.CatatPerforma(lambda r: HttpResponse("ok"))
        t0 = timezone.now().replace(second=5, microsecond=0)
        with mock.patch.object(catat.timezone, "now", return_value=t0):
            mw(RequestFactory().get("/master/pembelian/12/"))
            mw.catat("GET", "/master/pembelian/12/", 200, 900, 7)
            mw(RequestFactory().get("/static/a.css"))                       # tidak dihitung
        self.assertFalse(PerformaMenit.objects.exists())                    # menit berjalan masih di memori
        with mock.patch.object(catat.timezone, "now", return_value=t0 + timedelta(minutes=1)):
            mw(RequestFactory().get("/master/"))
        m = PerformaMenit.objects.get()
        self.assertEqual((m.layanan, m.jumlah, m.lambat, m.maks_ms, m.jml_query), ("master", 2, 1, 900, 7))
        lb = PerformaLambat.objects.get()
        self.assertEqual((lb.alamat, lb.ms, lb.jml_query, lb.status), ("/master/pembelian/<n>/", 900, 7, 200))

    def test_query_terlama_tanpa_nilai(self):
        import json
        from django.db import connection

        def lambat(request):
            with connection.cursor() as c:
                c.execute("SELECT %s", ["rahasia-pelanggan"])
            return HttpResponse("ok")
        with mock.patch.object(catat, "AKTIF", True):
            mw = catat.CatatPerforma(lambat)
        with mock.patch.object(catat, "BATAS_LAMBAT_MS", 0):
            mw(RequestFactory().get("/master/barang/"))
        q = json.loads(PerformaLambat.objects.get().query_terlama)
        self.assertEqual(q[0]["sql"], "SELECT %s")                       # teks SQL tanpa nilai
        self.assertNotIn("rahasia-pelanggan", PerformaLambat.objects.get().query_terlama)

    def test_halaman_dan_rekam(self):
        pemilik = get_user_model().objects.create_superuser("pemilik", password="rahasia-123")
        self.client.force_login(pemilik)
        with mock.patch.object(catat, "AKTIF", True):
            performa.rekam()
        self.assertEqual(PerformaServer.objects.count(), 1)
        PerformaMenit.objects.create(waktu=timezone.now().replace(second=0, microsecond=0), layanan="kasir",
                                     jumlah=30, total_ms=3000, maks_ms=700, lambat=1, jml_query=90)
        PerformaLambat.objects.create(waktu=timezone.now(), layanan="kasir", metode="GET", alamat="/api/items/",
                                      status=200, ms=700, jml_query=3)
        r = self.client.get(reverse("master:server"))
        self.assertContains(r, "Performa server")
        self.assertContains(r, "/api/items/")
        self.assertContains(r, "Query database termahal")                      # SQLite: "belum tersedia"
        # Salin untuk Nova (15 Des 2026): teks biasa, tanpa query string.
        t = self.client.get(reverse("master:server") + "?salin=1")
        self.assertEqual(t["Content-Type"], "text/plain; charset=utf-8")
        self.assertIn("## Halaman paling sering lambat", t.content.decode())
        self.assertIn("/api/items/", t.content.decode())
        u = self.client.get(reverse("master:server") + "?salin=1&unduh=1")
        self.assertIn("attachment", u["Content-Disposition"])
        self.assertContains(self.client.get(reverse("master:server") + "?rentang=7"), "Kasir")
        # 1 bulan (19 Des 2026): disimpan 31 hari, bisa dilihat dan disalin 30 hari
        self.assertEqual(performa.SIMPAN_HARI, 31)
        r30 = self.client.get(reverse("master:server") + "?rentang=30")
        self.assertContains(r30, "Kasir")
        self.assertContains(r30, "per 8 jam")
        self.assertContains(r30, "?salin=1&amp;unduh=1&amp;rentang=30")
        t30 = self.client.get(reverse("master:server") + "?salin=1&rentang=30").content.decode()
        self.assertIn("30 hari terakhir", t30)
        self.assertIn("/api/items/", t30)
        PerformaLambat.objects.create(waktu=timezone.now() - timedelta(days=20), layanan="master", metode="GET",
                                      alamat="/master/lama/", status=200, ms=900, jml_query=3)
        with mock.patch.object(catat, "AKTIF", True), mock.patch.object(performa, "_bersih_terakhir", None):
            performa.rekam()
        self.assertTrue(PerformaLambat.objects.filter(alamat="/master/lama/").exists())   # 20 hari: belum dibuang
        d = self.client.get(reverse("master:server_langsung")).json()
        self.assertIn("ram_total_mb", d)
