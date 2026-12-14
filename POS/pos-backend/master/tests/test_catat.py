"""Catatan error server & kejadian keamanan (14 Des 2026)."""
import logging
import sys
from unittest import mock

from django.contrib.auth import authenticate, get_user_model
from django.http import HttpResponseForbidden
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from config import performa
from master.models import ErrorServer, KejadianKeamanan


class CatatTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        from master.layanan.legacy import buat_tabel_pos
        buat_tabel_pos()                                          # tabel kasir untuk menu master

    def setUp(self):
        p = mock.patch.object(performa, "AKTIF", True)
        p.start()
        self.addCleanup(p.stop)

    def _error(self, path="/master/pembelian/7/"):
        try:
            raise ValueError("harga kosong")
        except ValueError:
            logging.getLogger("django.request").error("Internal Server Error: %s", path, exc_info=sys.exc_info(),
                                                      extra={"request": RequestFactory().get(path), "status_code": 500})

    def test_error_digabung_dan_bisa_ditandai_selesai(self):
        self._error(); self._error("/master/pembelian/8/")
        e = ErrorServer.objects.get()
        self.assertEqual((e.jumlah, e.jenis, e.pesan, e.alamat, e.status), (2, "ValueError", "harga kosong", "/master/pembelian/<n>/", 500))
        self.assertIn("raise ValueError", e.jejak)
        pemilik = get_user_model().objects.create_superuser("pemilik", password="rahasia-123")
        self.client.force_login(pemilik)
        self.assertContains(self.client.get(reverse("master:error_server")), "harga kosong")
        self.client.post(reverse("master:error_server"), {"aksi": "selesai", "id": [e.id]})
        e.refresh_from_db(); self.assertTrue(e.selesai)
        self._error()                                                 # muncul lagi -> terbuka lagi
        e.refresh_from_db(); self.assertEqual((e.selesai, e.jumlah), (False, 3))

    @override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
    def test_pin_salah_terkunci_login_gagal_akses_ditolak(self):
        from pos import pin_throttle
        for _ in range(pin_throttle.MAX_PIN_ATTEMPTS):
            pin_throttle.register_pin_failure("uji-tablet")
        self.assertEqual(KejadianKeamanan.objects.get(jenis="pin_salah").jumlah, 10)
        self.assertEqual(KejadianKeamanan.objects.get(jenis="pin_terkunci").sasaran, "uji-tablet")
        self.assertIsNone(authenticate(username="bukan-siapa", password="salah"))
        self.assertEqual(KejadianKeamanan.objects.get(jenis="login_gagal").sasaran, "bukan-siapa")
        mw = performa.CatatPerforma(lambda r: HttpResponseForbidden())
        mw(RequestFactory().get("/master/kasir/gaji/"))
        self.assertEqual(KejadianKeamanan.objects.get(jenis="akses_ditolak").sasaran, "/master/kasir/gaji/")
        pemilik = get_user_model().objects.create_superuser("pemilik", password="rahasia-123")
        self.client.force_login(pemilik)
        r = self.client.get(reverse("master:keamanan"))
        self.assertContains(r, "PIN terkunci")
        self.assertNotContains(r, "salah\"")
