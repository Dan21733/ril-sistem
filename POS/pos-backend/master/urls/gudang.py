from django.contrib.auth import views as auth_views
from django.urls import path
from django.views.generic import RedirectView

from master.akun.masuk import masuk_pin

from master.views import gudang as v

app_name = "gudang"

urlpatterns = [
    path("masuk/", masuk_pin, name="masuk"),
    path("keluar/", auth_views.LogoutView.as_view(next_page="gudang:masuk"), name="keluar"),
    path("", v.tiket, name="beranda"),   # beranda = Tugas
    path("panduan/", v.panduan, name="panduan"),
    path("datang/", v.datang, name="datang"),
    path("datang/<int:po_id>/", v.datang_detail, name="datang_detail"),
    path("hitung/", v.hitung, name="hitung"),
    path("buka-dus/", v.buka_dus, name="buka_dus"),
    path("ambil/", v.ambil, name="ambil"),
    path("", v.tiket, name="tiket"),
    path("tiket/", RedirectView.as_view(pattern_name="gudang:tiket")),   # alamat lama
    path("riwayat/", v.riwayat, name="riwayat"),
    path("ajukan/", v.ajukan, name="ajukan"),
    path("siapkan/", v.siapkan, name="siapkan"),
    path("rak/", v.rak, name="rak"),
    path("alasan-selisih/", v.alasan_selisih, name="alasan_selisih"),
    path("tiket/<int:tiket_id>/", v.tiket_isi, name="tiket_isi"),
    path("tiket/<int:tiket_id>/barang/", v.tiket_barang, name="tiket_barang"),
    path("tiket/<int:tiket_id>/hitung/", v.tiket_hitung, name="tiket_hitung"),
    # Opname satu halaman (21 Des 2026): semua tugas hitung, tetap jalan tanpa sinyal.
    path("opname/", v.opname_hal, name="opname"),
    path("opname/data/", v.opname_data, name="opname_data"),
    path("opname/simpan/", v.opname_simpan, name="opname_simpan"),
    path("opname/serahkan/", v.opname_serahkan, name="opname_serahkan"),
    path("opname/rak/", v.opname_rak, name="opname_rak"),
    path("sw.js", v.sw, name="sw"),
]
