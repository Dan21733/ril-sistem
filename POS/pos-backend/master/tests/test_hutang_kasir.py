"""Hutang / tempo dari kasir (23 Des 2026): barang dibawa dulu, dibayar mulai 0, ada jatuh tempo. Orang baru
didaftarkan kasir (nama + No. HP nota) dan jadi pelanggan tempo setelah invoicenya di-ACC pemilik."""
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from pos.device_authentication import create_device_token
from pos.models import Device, NotaPiutang, Transactions

from master.layanan import acc_hp
from master.layanan import piutang as svc
from master.models import Pelanggan, Piutang
from master.tests.dasar import Dasar
from master.tests.test_piutang_kasir import _cek_pin


@override_settings(ROOT_URLCONF="config.urls",
                   CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                                       "LOCATION": "hutang-kasir"}})
@patch("pos.transaction_request.verify_worker_pin", side_effect=_cek_pin)
class HutangKasirTest(Dasar):
    """Palu Kecil 3 x 1.500 = 4.500."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.device = Device.objects.create(id=uuid.uuid4(), device_code="T01")
        cls.tempo = Pelanggan.objects.create(nama="CV Maju", telepon="08123", boleh_tempo=True)

    def setUp(self):
        self.api = APIClient()
        self.api.credentials(HTTP_AUTHORIZATION=f"Device {create_device_token(self.device)}")
        self.urutan = 20

    def _hutang(self, *, dibayar=0, status="bawa", nama="Bu Sari", hp="0813-5555-6666", pelanggan_id=None, baru=True,
                jatuh_tempo=None):
        self.urutan += 1
        t = {"sync_id": str(uuid.uuid4()), "transaction_id": f"T01-{self.urutan:06d}",
             "transaction_time": timezone.now().isoformat(), "item_amount": 4500, "total_amount": 4500,
             "payment_method": "cash", "payment_amount": dibayar, "change_amount": 0, "cust_name": nama,
             "items": [{"item_name": "Palu", "variant": "Kecil", "quantity": 3, "unit_price": 1500, "discount": 0,
                        "subtotal": 4500}],
             "piutang": {"dibayar": dibayar, "status_barang": status, "hutang": True, "pelanggan_baru": baru,
                         "pelanggan_id": pelanggan_id, "jatuh_tempo": jatuh_tempo}}
        if hp:
            t["phone_no"] = hp
        return self.api.post("/api/transactions/", {"pin": "111111", "transaction": t}, format="json"), t

    def test_orang_baru_jadi_pelanggan_tempo_setelah_acc(self, _):
        r, t = self._hutang()
        self.assertEqual(r.status_code, 201, r.data)
        n = NotaPiutang.objects.get(sync_id=t["sync_id"])
        self.assertEqual((n.hutang, n.pelanggan_baru, n.dibayar, n.stok_ditunda), (True, True, 0, False))
        # Belum diimpor master: tablet sudah menampilkannya sebagai invoice.
        r = self.api.get("/api/piutang/?tab=invoice", HTTP_X_APPROVER_PIN="111111")
        self.assertEqual([(x["jenis"], x["sisa"]) for x in r.data["hasil"]], [("invoice", 4500)])
        svc.sinkron_kasir()
        p = Piutang.objects.get(kasir_sync_id=t["sync_id"])
        self.assertEqual((p.jenis, p.jenis_acc, p.acc_status, p.acc_catatan, p.sisa),
                         ("invoice", "invoice", "menunggu", svc.PELANGGAN_BARU, 4500))
        self.assertEqual((p.pelanggan.nama, p.pelanggan.telepon, p.pelanggan.boleh_tempo),
                         ("Bu Sari", "0813-5555-6666", False))
        self.assertEqual(p.jatuh_tempo, p.tanggal + timedelta(days=14))
        with override_settings(ROOT_URLCONF="master.urls.root"):
            kartu = [k for k in acc_hp.daftar(self.admin) if k["kunci"] == f"piutang:{p.id}"]
        self.assertEqual(kartu[0]["label"], "Invoice (ngutang) · pelanggan baru")
        self.assertIn("Bu Sari jadi pelanggan tempo.", kartu[0]["arti"])
        svc.acc(self.admin, p, setuju=True)
        p.pelanggan.refresh_from_db()
        self.assertTrue(p.pelanggan.boleh_tempo)
        # Datang lagi, No. HP ditulis beda: pelanggan yang sama, invoice biasa tanpa catatan orang baru.
        r, t2 = self._hutang(dibayar=1000, nama="Sari", hp="+62 813 5555 6666")
        self.assertEqual(r.status_code, 201, r.data)
        svc.sinkron_kasir()
        p2 = Piutang.objects.get(kasir_sync_id=t2["sync_id"])
        self.assertEqual((p2.pelanggan_id, p2.jenis_acc, p2.acc_catatan, p2.sisa),
                         (p.pelanggan_id, "invoice", "", 3500))
        self.assertEqual(Pelanggan.objects.filter(telepon__contains="5555").count(), 1)

    def test_ditolak_pelanggan_tetap_bukan_tempo(self, _):
        r, t = self._hutang(nama="Pak Anton", hp="0822 1111 3333")
        svc.sinkron_kasir()
        p = Piutang.objects.get(kasir_sync_id=t["sync_id"])
        svc.acc(self.admin, p, setuju=False, catatan="belum kenal")
        p.pelanggan.refresh_from_db()
        self.assertFalse(p.pelanggan.boleh_tempo)

    def test_diantar_hutang_invoice_bukan_cod(self, _):
        r, t = self._hutang(status="antar", pelanggan_id=self.tempo.id, baru=False, hp="", nama="CV Maju",
                            jatuh_tempo="2027-01-20")
        self.assertEqual(r.status_code, 201, r.data)
        r = self.api.get("/api/piutang/?tab=invoice", HTTP_X_APPROVER_PIN="111111")
        self.assertEqual([x["jenis"] for x in r.data["hasil"]], ["invoice"])
        svc.sinkron_kasir()
        p = Piutang.objects.get(kasir_sync_id=t["sync_id"])
        self.assertEqual((p.jenis, p.jenis_acc, p.acc_catatan, p.pelanggan, str(p.jatuh_tempo)),
                         ("invoice", "invoice", "", self.tempo, "2027-01-20"))
        # Retur barang nota ini bukan "COD dibawa pulang" (tidak boleh kasir lain, tidak masuk daftar hitam).
        from pos.refund_service import _retur_cod
        self.assertFalse(_retur_cod(Transactions.objects.get(sync_id=t["sync_id"]), "return"))

    def test_orang_baru_tanpa_hp_ditolak_dan_pesanan_hutang(self, _):
        r, _t = self._hutang(hp="")
        self.assertEqual(r.status_code, 400)
        self.assertIn("No. HP", str(r.data))
        # Pesanan dengan Hutang: walau DP sudah di atas minimal, sisanya invoice bertempo; stok saat diserahkan.
        r, t = self._hutang(status="pesan", dibayar=3000, pelanggan_id=self.tempo.id, baru=False)
        self.assertEqual(r.status_code, 201, r.data)
        self.assertTrue(NotaPiutang.objects.get(sync_id=t["sync_id"]).stok_ditunda)
        svc.sinkron_kasir()
        p = Piutang.objects.get(kasir_sync_id=t["sync_id"])
        self.assertEqual((p.jenis, p.jenis_acc, p.status_barang, p.sisa), ("invoice", "invoice", "pesan", 1500))
