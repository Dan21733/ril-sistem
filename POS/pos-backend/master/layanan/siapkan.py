"""Siapkan barang: transaksi berlangsung setelah nota kasir dicetak (keputusan pemilik 11 Nov 2026).

Setiap nota kasir otomatis masuk daftar Siapkan di aplikasi gudang. Pelayan yang menjual wajib
menyiapkan barangnya; nota tidak boleh ditinggal. Barang dikelompokkan per lokasi (dari rak utama
barang). Tiap kelompok:
  - ditugaskan ke satu karyawan lapangan, dengan REKOMENDASI sistem (tim lokasi, beban hari ini),
    supaya pembagian kerja rata dan "sistem yang menunjuk", bukan pelayan;
  - atau disiapkan pelayan sendiri (barang display);
  - lalu dicentang Diserahkan.
Yang dilewati (tidak ada / sedang tugas lain / menolak) dan pilihan di luar rekomendasi tercatat
untuk evaluasi pemilik.

Belum mengurangi stok per lokasi: itu menyusul setelah opname Desember (stok per lokasi sudah benar).
Nota DP yang barangnya diambil nanti / dipesan dulu tidak masuk (ditangani alur piutang).
"""
from collections import defaultdict
from datetime import datetime, time, timedelta

from django.db import transaction
from django.db.models import Count, Max, Q
from django.utils import timezone

from master.layanan.inti import Tolak, rapikan_teks
from master.models import (KaryawanLapangan, Lokasi, Siapkan, SiapkanAnggota, SiapkanBaris, SiapkanLewat, SiapkanTugas,
                           VarianInfo)

# Rekomendasi pindah ke luar tim kalau anggota tim sudah lebih banyak tugas sebanyak ini dari yang paling jarang.
SELISIH_PEMERATAAN = 3
KUNCI_MULAI = "siapkan_mulai"


def _awal_hari(tanggal=None):
    tanggal = tanggal or timezone.localdate()
    return timezone.make_aware(datetime.combine(tanggal, time.min))


def _mulai_tarik():
    """Batas nota yang ditarik: sejak fitur dipakai (disimpan sekali), paling jauh kemarin pagi."""
    from pos.models import PosSetting
    s = PosSetting.objects.filter(kunci=KUNCI_MULAI).first()
    if s is None:
        mulai = timezone.now() - timedelta(minutes=30)
        PosSetting.objects.create(kunci=KUNCI_MULAI, nilai=mulai.isoformat())
    else:
        mulai = datetime.fromisoformat(s.nilai)
    return max(mulai, _awal_hari() - timedelta(days=1))


def tarik_nota():
    """Nota kasir baru -> Siapkan. Aman dipanggil berulang (tiap halaman dibuka). Nota void -> batal."""
    from pos.models import NotaPiutang, RefundEvent, TransactionDetail, Transactions, Worker
    mulai = _mulai_tarik()
    ada = set(Siapkan.objects.filter(waktu_nota__gte=mulai - timedelta(hours=1)).values_list("sync_id", flat=True))
    # 14 Des 2026: dipanggil tiap 12 detik per tablet; cukup baca sync_id, objek lengkap hanya untuk yang baru.
    ids_baru = [s for s in Transactions.objects.filter(transaction_time__gte=mulai).values_list("sync_id", flat=True)
                if s not in ada]
    baru = list(Transactions.objects.filter(sync_id__in=ids_baru)) if ids_baru else []
    if baru:
        nama_kasir = dict(Worker.objects.filter(id__in={n.worker_id for n in baru}).values_list("id", "name"))
        ids = [n.sync_id for n in baru]
        piutang = dict(NotaPiutang.objects.filter(sync_id__in=ids).values_list("sync_id", "status_barang"))
        void = set(RefundEvent.objects.filter(sync_id__in=ids, event_type="void").values_list("sync_id", flat=True))
        baris = defaultdict(list)
        for d in TransactionDetail.objects.filter(sync_id__in=ids).values("sync_id", "item_name", "variant", "quantity"):
            baris[d["sync_id"]].append(d)
        info = {(v.item_name, v.variant): v for v in VarianInfo.objects.filter(
            item_name__in={d["item_name"] for b in baris.values() for d in b}).select_related("rak__tempat", "rak__ruang")}
        for n in sorted(baru, key=lambda n: n.transaction_time):
            cara = piutang.get(n.sync_id) or "bawa"
            if cara in ("ambil", "pesan") or n.sync_id in void or not baris.get(n.sync_id):
                continue   # diambil nanti / dipesan: lewat alur piutang
            _buat(n, cara, baris[n.sync_id], info, nama_kasir.get(n.worker_id, ""))
    # Nota yang di-void setelah masuk daftar: tidak perlu disiapkan lagi.
    buka = list(Siapkan.objects.filter(status="menunggu").values_list("sync_id", flat=True))
    if buka:
        batal = set(RefundEvent.objects.filter(sync_id__in=buka, event_type="void").values_list("sync_id", flat=True))
        if batal:
            sp = Siapkan.objects.filter(sync_id__in=batal, status="menunggu")
            SiapkanTugas.objects.filter(siapkan__in=sp).exclude(status="selesai").update(status="batal")
            sp.update(status="batal", selesai_waktu=timezone.now(), selesai_oleh="nota di-void")


def min_baris():
    """Nota dengan sebanyak ini baris barang atau lebih tetap disiapkan walau semuanya dari rak langsung."""
    from pos import pengaturan
    return max(1, pengaturan.angka("siapkan_min_baris", 5))


def _buat(n, cara, baris, info, kasir_nama=""):
    """Kelompok = (lokasi, PIC area) dari rak barang. Barang rak 'langsung' dilewati kecuali nota besar."""
    besar = len(baris) >= min_baris()
    with transaction.atomic():
        s, dibuat = Siapkan.objects.get_or_create(sync_id=n.sync_id, defaults={
            "nomor": n.transaction_id or "", "waktu_nota": n.transaction_time, "kasir_id": n.worker_id or "",
            "kasir_nama": kasir_nama or "", "pelanggan": (n.cust_name or "")[:150], "cara": cara})
        if not dibuat:
            return s
        per_kelompok = defaultdict(list)
        for d in baris:
            v = info.get((d["item_name"], d["variant"]))
            rak = v.rak if v is not None else None
            if rak is not None and rak.langsung and not besar:
                continue
            kunci = (rak.tempat_id, rak.pic_efektif_id) if rak is not None else (None, None)
            per_kelompok[kunci].append((v, d))
        if not per_kelompok:
            # Semua dari rak langsung (display): dicatat selesai supaya tidak ditarik lagi.
            s.status, s.selesai_waktu, s.selesai_oleh = "selesai", timezone.now(), "langsung (rak display)"
            s.save(update_fields=["status", "selesai_waktu", "selesai_oleh"])
            return s
        for kunci in sorted(per_kelompok, key=lambda x: (x[0] is None, x[0] or 0, x[1] or 0)):
            t = SiapkanTugas.objects.create(siapkan=s, lokasi_id=kunci[0], pic_id=kunci[1])
            SiapkanBaris.objects.bulk_create([
                SiapkanBaris(tugas=t, varian=v, item_name=d["item_name"], variant=d["variant"], jumlah=d["quantity"])
                for v, d in per_kelompok[kunci]])
    return s


def _akun_kasir(kasir_id):
    """User aplikasi gudang milik kasir pembuat nota (ops-<id>), kalau ada."""
    from django.contrib.auth import get_user_model
    return get_user_model().objects.filter(username=f"ops-{(kasir_id or '').lower()}").first()


# ---------------------------------------------------------------------------
# Rekomendasi
# ---------------------------------------------------------------------------


def beban_hari_ini():
    """{karyawan_id: beban hari ini}, {id: waktu tugas terakhir}, set id yang sedang mengambil.

    Beban satu tugas dibagi rata ke anggota timnya (12 Nov 2026): 3 orang memuat semen = 1/3 tugas
    per orang. Bobot per peran (ikut antar = muat + bongkar) menyusul.
    """
    qs = SiapkanAnggota.objects.filter(tugas__status__in=("diambil", "selesai"))
    hari = list(qs.filter(tugas__ditugaskan_waktu__gte=_awal_hari()).values_list("tugas_id", "karyawan_id"))
    per_tugas = defaultdict(int)
    for tid, _ in hari:
        per_tugas[tid] += 1
    beban = defaultdict(float)
    for tid, kid in hari:
        beban[kid] += 1 / per_tugas[tid]
    beban = {k: round(v, 2) for k, v in beban.items()}
    terakhir = dict(qs.values("karyawan").annotate(t=Max("tugas__ditugaskan_waktu")).values_list("karyawan", "t"))
    sibuk = set(qs.filter(tugas__status="diambil").values_list("karyawan_id", flat=True))
    return beban, terakhir, sibuk


def rekomendasi(tugas, keadaan=None, karyawan=None, *, lewat=None, anggota=None, akun_kasir=None):
    """Daftar karyawan lapangan berurutan; yang pertama = rekomendasi. Tiap isi: dict k, alasan, beban, tim, sibuk.

    Urutan: anggota tim lokasi yang tidak sedang mengambil, tugas hari ini paling sedikit, paling lama
    menganggur. Kalau anggota tim terpilih sudah SELISIH_PEMERATAAN tugas lebih banyak dari orang luar tim
    yang paling jarang, yang luar tim direkomendasikan (pemerataan). Yang dilewati untuk tugas ini disisihkan.
    """
    beban, terakhir, sibuk = keadaan or beban_hari_ini()
    karyawan = karyawan if karyawan is not None else list(KaryawanLapangan.objects.filter(aktif=True))
    # Tim = anak buah PIC area barang ini; barang tanpa rak -> anak buah pelayan pembuat nota (kalau ia PIC).
    ketua_id = tugas.pic_id
    if ketua_id is None:
        if akun_kasir is not None:
            ketua_id = akun_kasir.get((tugas.siapkan.kasir_id or "").lower())
        else:
            akun = _akun_kasir(tugas.siapkan.kasir_id)
            ketua_id = akun.pk if akun else None
    tim = {k.id for k in karyawan if ketua_id and k.ketua_id == ketua_id}
    dilewati = lewat if lewat is not None else set(SiapkanLewat.objects.filter(tugas=tugas).values_list("karyawan_id", flat=True))
    awal = timezone.make_aware(datetime(2000, 1, 1))
    kunci = lambda k: (beban.get(k.id, 0), terakhir.get(k.id) or awal, k.nama)
    bebas = [k for k in karyawan if k.id not in sibuk and k.id not in dilewati]
    tim_bebas = sorted([k for k in bebas if k.id in tim], key=kunci)
    luar_bebas = sorted([k for k in bebas if k.id not in tim], key=kunci)
    pilih, alasan = None, ""
    if tim_bebas:
        pilih, alasan = tim_bebas[0], "tim lokasi"
        if luar_bebas and beban.get(pilih.id, 0) - beban.get(luar_bebas[0].id, 0) >= SELISIH_PEMERATAAN:
            pilih, alasan = luar_bebas[0], "pemerataan"
    elif luar_bebas:
        pilih, alasan = luar_bebas[0], ("tim sedang sibuk" if tim else "tugas paling sedikit")
    sisa = [k for k in tim_bebas + luar_bebas if k != pilih]
    sisa += sorted([k for k in karyawan if k.id in sibuk and k.id not in dilewati], key=kunci)
    urut = ([pilih] if pilih else []) + sisa
    # Yang sudah masuk tim tugas ini tidak ditawarkan lagi.
    tim_tugas = anggota if anggota is not None else list(SiapkanAnggota.objects.filter(tugas=tugas))
    sudah = {a.karyawan_id for a in tim_tugas}
    urut = [k for k in urut if k.id not in sudah]
    if pilih is not None and pilih.id in sudah:
        pilih = next((k for k in urut if k.id not in sibuk), None)
        alasan = "tim lokasi" if pilih and pilih.id in tim else "pemerataan"
    # Nota antar yang belum punya sopir: sopir utama dulu, lalu yang bisa nyetir (yang tidak sedang mengambil).
    if butuh_sopir(tugas, anggota=tim_tugas):
        calon = sorted([k for k in urut if k.bisa_nyetir and k.id not in sibuk],
                       key=lambda k: (not k.sopir_utama, kunci(k)))
        if calon:
            pilih, alasan = calon[0], "sopir"
            urut = [pilih] + [k for k in urut if k != pilih]
    return [{"k": k, "alasan": alasan if k == pilih else "", "beban": beban.get(k.id, 0), "tim": k.id in tim,
             "sibuk": k.id in sibuk} for k in urut]


def butuh_sopir(tugas, anggota_ids=None, *, anggota=None):
    """Nota antar yang timnya belum punya sopir. `anggota` = daftar SiapkanAnggota yang sudah diambil."""
    if tugas.siapkan.cara != "antar":
        return False
    if anggota is not None:
        return not any(a.peran == "sopir" for a in anggota)
    return not SiapkanAnggota.objects.filter(tugas=tugas, peran="sopir").exists()


# ---------------------------------------------------------------------------
# Aksi pelayan
# ---------------------------------------------------------------------------


def _nama(pengguna):
    return pengguna.first_name or pengguna.username


# Halaman Siapkan tidak memakai login sesi (tablet bisa dipinjam). Yang mengikat orang hanya PIN:
# Diserahkan dan Menolak wajib PIN. Tugaskan / lewati "tidak ada" / "sibuk" tanpa PIN, dicatat atas
# nama kasir pembuat nota + perangkat (tidak memberatkan siapa pun).


def verifikasi_pin(pin, kunci):
    """PIN karyawan -> (worker_id, nama). Dibatasi per perangkat seperti masuk aplikasi gudang."""
    from pos.models import Worker
    from pos.pin_throttle import PinThrottled, check_pin_allowed, clear_pin_attempts, register_pin_failure
    from pos.worker_verification import InvalidWorkerCredentials, InvalidWorkerPinFormat, verify_worker_pin
    try:
        check_pin_allowed(kunci)
        wid = verify_worker_pin((pin or "").strip())
    except PinThrottled as e:
        raise Tolak(str(e))
    except InvalidWorkerPinFormat:
        raise Tolak("PIN harus 6 angka.")
    except InvalidWorkerCredentials:
        register_pin_failure(kunci)
        raise Tolak("PIN salah.")
    clear_pin_attempts(kunci)
    nama = Worker.objects.filter(id=wid).values_list("name", flat=True).first() or wid
    return wid, nama


def _tugas_buka(tugas_id):
    t = SiapkanTugas.objects.select_related("siapkan", "lokasi").filter(pk=str(tugas_id or "0").isdigit() and tugas_id or 0).first()
    if t is None or t.siapkan.status != "menunggu":
        raise Tolak("Nota ini sudah selesai atau dibatalkan.")
    return t


def _karyawan(karyawan_id):
    k = KaryawanLapangan.objects.filter(pk=karyawan_id if str(karyawan_id or "").isdigit() else 0, aktif=True).first()
    if k is None:
        raise Tolak("Pilih karyawan yang ikut.")
    return k


def tambah_anggota(tugas_id, karyawan_id, peran="muat", *, perangkat=""):
    """Masukkan satu orang ke tim kelompok ini (sebelum Mulai). Peran: muat / antar / sopir."""
    t = _tugas_buka(tugas_id)
    if t.status != "menunggu":
        raise Tolak("Tim kelompok ini sudah jalan. Pakai Ganti orang kalau perlu mengubah.")
    k = _karyawan(karyawan_id)
    if peran not in dict(SiapkanAnggota.PERAN):
        peran = "muat"
    if t.siapkan.cara != "antar":
        peran = "muat"                       # dibawa sendiri pembeli: semua memuat
    if peran == "sopir" and not k.bisa_nyetir:
        raise Tolak(f"{k.nama} belum ditandai bisa nyetir (atur di Tim gudang).")
    if peran == "sopir" and not butuh_sopir(t):
        peran = "antar"                      # sopir sudah ada: yang berikut ikut antar
    rek = rekomendasi(t)
    saran = rek[0]["k"] if rek and rek[0]["alasan"] else None
    ikut = saran is None or saran.pk == k.pk
    SiapkanAnggota.objects.update_or_create(tugas=t, karyawan=k, defaults={"peran": peran, "ikut_rekomendasi": ikut})
    if t.rekomendasi_id is None and saran is not None:
        t.rekomendasi = saran
        t.save(update_fields=["rekomendasi"])
    return t


def hapus_anggota(tugas_id, karyawan_id):
    t = _tugas_buka(tugas_id)
    if t.status != "menunggu":
        raise Tolak("Tim kelompok ini sudah jalan. Pakai Ganti orang kalau perlu mengubah.")
    SiapkanAnggota.objects.filter(tugas=t, karyawan_id=karyawan_id if str(karyawan_id or "").isdigit() else 0).delete()
    return t


def mulai(tugas_id, *, perangkat=""):
    """Tim lengkap: kelompok mulai disiapkan. Pengambil = orang pertama (dipakai laporan lama)."""
    t = _tugas_buka(tugas_id)
    if t.status != "menunggu":
        raise Tolak("Kelompok ini sudah jalan.")
    anggota = list(t.anggota.select_related("karyawan"))
    if not anggota:
        raise Tolak("Pilih minimal satu orang.")
    t.pengambil, t.sendiri = anggota[0].karyawan, False
    t.ikut_rekomendasi = all(a.ikut_rekomendasi for a in anggota)
    t.status, t.ditugaskan_waktu, t.ditugaskan_oleh = "diambil", timezone.now(), t.siapkan.kasir_nama
    t.perangkat = perangkat[:100]
    t.save()
    return t


def tugaskan(tugas_id, karyawan_id, *, perangkat=""):
    """Satu orang langsung jalan (cara lama, tetap dipakai kalau cukup satu orang)."""
    t = _tugas_buka(tugas_id)
    if t.status not in ("menunggu", "diambil"):
        raise Tolak("Kelompok ini sudah diserahkan.")
    if t.status == "diambil":
        ulang(t.pk)
    peran = "antar" if t.siapkan.cara == "antar" else "muat"
    k = _karyawan(karyawan_id)
    if peran == "antar" and butuh_sopir(t) and k.bisa_nyetir:
        peran = "sopir"
    tambah_anggota(t.pk, k.pk, peran, perangkat=perangkat)
    return mulai(t.pk, perangkat=perangkat)


def sendiri(tugas_id, *, perangkat=""):
    """Pelayan menyiapkan sendiri (barang display / sedikit)."""
    t = _tugas_buka(tugas_id)
    if t.status == "selesai":
        raise Tolak("Kelompok ini sudah diserahkan.")
    t.pengambil, t.sendiri, t.status = None, True, "diambil"
    t.ditugaskan_waktu, t.ditugaskan_oleh, t.perangkat = timezone.now(), t.siapkan.kasir_nama, perangkat[:100]
    t.save()
    return t


def lewati(tugas_id, karyawan_id, alasan, *, perangkat="", pin="", kunci_pin=""):
    """Lewati karyawan yang direkomendasikan. 'Menolak' wajib PIN: catatan itu memberatkan orang."""
    t = _tugas_buka(tugas_id)
    if alasan not in dict(SiapkanLewat.ALASAN):
        raise Tolak("Pilih alasannya.")
    k = KaryawanLapangan.objects.filter(pk=karyawan_id if str(karyawan_id or "").isdigit() else 0).first()
    if k is None:
        raise Tolak("Karyawan tidak ditemukan.")
    oleh = t.siapkan.kasir_nama
    if alasan == "menolak":
        _, oleh = verifikasi_pin(pin, kunci_pin)
    SiapkanLewat.objects.create(tugas=t, karyawan=k, alasan=alasan, oleh=oleh, perangkat=perangkat[:100])
    return t


def ulang(tugas_id):
    """Ganti orang: kelompok kembali belum ditugaskan (yang lama tidak dihitung dilewati)."""
    t = _tugas_buka(tugas_id)
    if t.status != "diambil":
        raise Tolak("Kelompok ini belum ditugaskan.")
    t.pengambil, t.sendiri, t.rekomendasi, t.status = None, False, None, "menunggu"
    t.ditugaskan_waktu, t.ditugaskan_oleh, t.ikut_rekomendasi = None, "", True
    t.save()
    t.anggota.all().delete()
    return t


def _serahkan(t, wid, nama, perangkat):
    sekarang = timezone.now()
    if t.status == "menunggu":
        t.sendiri, t.ditugaskan_waktu, t.ditugaskan_oleh = True, sekarang, nama
    t.status, t.selesai_waktu, t.selesai_oleh = "selesai", sekarang, nama
    t.diambil_alih = (wid or "").upper() != (t.siapkan.kasir_id or "").upper()
    t.perangkat = perangkat[:100] or t.perangkat
    t.save()


def serahkan(tugas_id, *, pin, perangkat="", kunci_pin=""):
    """Barang kelompok ini sudah diserahkan ke pembeli (PIN). Dari 'belum ditugaskan' = disiapkan sendiri."""
    t = _tugas_buka(tugas_id)
    wid, nama = verifikasi_pin(pin, kunci_pin)
    with transaction.atomic():
        _serahkan(t, wid, nama, perangkat)
        _cek_selesai(t.siapkan, nama)
    return t


def serahkan_semua(siapkan_id, *, pin, perangkat="", kunci_pin=""):
    s = Siapkan.objects.filter(pk=siapkan_id if str(siapkan_id or "").isdigit() else 0, status="menunggu").first()
    if s is None:
        raise Tolak("Nota ini sudah selesai atau dibatalkan.")
    wid, nama = verifikasi_pin(pin, kunci_pin)
    with transaction.atomic():
        for t in s.tugas.select_related("siapkan").exclude(status__in=["selesai", "batal"]):
            _serahkan(t, wid, nama, perangkat)
        _cek_selesai(s, nama)
    return s


def _cek_selesai(s, nama):
    if not s.tugas.exclude(status__in=["selesai", "batal"]).exists():
        s.status, s.selesai_waktu, s.selesai_oleh = "selesai", timezone.now(), nama
        s.save(update_fields=["status", "selesai_waktu", "selesai_oleh"])


# Penanda di selesai_oleh: nota ditutup dari master/HP, bukan diserahkan dengan PIN (tidak dihitung lama kerja).
TANDA_TUTUP = "(ditutup pemilik"


def tutup(pengguna, siapkan_id, catatan=""):
    """Pemilik menutup nota yang tertinggal di daftar (mis. sudah diserahkan tapi lupa dicentang)."""
    if not str(siapkan_id or "").isdigit() or not Siapkan.objects.filter(pk=siapkan_id, status="menunggu").exists():
        raise Tolak("Nota ini sudah selesai atau dibatalkan.")
    tutup_banyak(pengguna, [siapkan_id], catatan)


def tutup_banyak(pengguna, ids, catatan=""):
    """Tutup beberapa nota sekaligus (15 Des 2026: ±80 nota lama menumpuk). Hasil: jumlah yang ditutup."""
    ids = [int(i) for i in ids if str(i).strip().isdigit()]
    if not ids:
        raise Tolak("Belum ada nota yang dipilih.")
    oleh = f"{_nama(pengguna)} {TANDA_TUTUP}{': ' + rapikan_teks(catatan)[:80] if catatan else ''})"
    sekarang = timezone.now()
    with transaction.atomic():
        sp = Siapkan.objects.select_for_update().filter(pk__in=ids, status="menunggu")
        kena = [s.pk for s in sp]
        SiapkanTugas.objects.filter(siapkan_id__in=kena).exclude(status__in=["selesai", "batal"]).update(
            status="selesai", selesai_waktu=sekarang, selesai_oleh=oleh)
        Siapkan.objects.filter(pk__in=kena).update(status="selesai", selesai_waktu=sekarang, selesai_oleh=oleh)
    return len(kena)


# ---------------------------------------------------------------------------
# Tampilan
# ---------------------------------------------------------------------------


def teratas(pilihan, n=3):
    """Rekomendasi yang ditampilkan: sampai 3 orang yang tidak sedang mengambil, urut rekomendasi."""
    if not pilihan or not pilihan[0]["alasan"]:
        return []
    return [p for p in pilihan if not p["sibuk"]][:n]


def daftar_buka():
    """Nota yang sedang disiapkan, lengkap dengan kelompok, baris, rak, dan rekomendasi."""
    daftar = list(Siapkan.objects.filter(status="menunggu").order_by("waktu_nota")
                  .prefetch_related("tugas__baris__varian__rak", "tugas__baris__varian__tempat_rak",
                                    "tugas__lokasi", "tugas__pic", "tugas__pengambil", "tugas__anggota__karyawan"))
    keadaan = beban_hari_ini()
    karyawan = list(KaryawanLapangan.objects.filter(aktif=True))
    # 14 Des 2026: data rekomendasi diambil sekaligus untuk semua tugas (dulu ±5 query per tugas).
    menunggu = [t.pk for s in daftar for t in s.tugas.all() if t.status == "menunggu"]
    lewat = defaultdict(set)
    for tid, kid in SiapkanLewat.objects.filter(tugas_id__in=menunggu).values_list("tugas_id", "karyawan_id"):
        lewat[tid].add(kid)
    from django.contrib.auth import get_user_model
    kunci_ops = {f"ops-{(s.kasir_id or '').lower()}" for s in daftar}
    akun_kasir = {u[4:]: pk for u, pk in get_user_model().objects.filter(username__in=kunci_ops).values_list("username", "pk")}
    for s in daftar:
        s.daftar_tugas = list(s.tugas.all())
        for t in s.daftar_tugas:
            t.tim = list(t.anggota.all())
            if t.status == "menunggu":
                t.pilihan = rekomendasi(t, keadaan, karyawan, lewat=lewat[t.pk], anggota=t.tim, akun_kasir=akun_kasir)
                t.teratas = teratas(t.pilihan)
                # Satu orang ditawarkan sekali: yang direkomendasikan berikutnya (12 Nov 2026).
                t.berikut = t.pilihan[0] if t.pilihan and not t.pilihan[0]["sibuk"] else None
                t.perlu_sopir = butuh_sopir(t, anggota=t.tim)
            t.daftar_baris = list(t.baris.all())
            for b in t.daftar_baris:
                v = b.varian
                b.rak_teks = ""
                if v is not None:
                    b.raks = ([v.rak_id] if v.rak_id else []) + [r.rak_id for r in v.tempat_rak.all() if r.rak_id != v.rak_id]
    # Kode rak yang dilihat karyawan (17 Nov 2026): GST-KC1-1-2 -> KC1-1-2, sekali query untuk semua nota.
    from master.layanan.rak import peta_pendek
    semua_baris = [b for s in daftar for t in s.daftar_tugas for b in t.daftar_baris]
    semua = [k for b in semua_baris for k in getattr(b, "raks", [])]
    pendek = peta_pendek(semua) if semua else {}
    for b in semua_baris:
        if getattr(b, "raks", None):
            b.rak_teks = ", ".join(pendek.get(k, k) for k in b.raks)
    return daftar


def _siapa(t):
    if t.status == "selesai":
        return "diserahkan"
    if t.status == "batal":
        return "batal"
    if t.status == "diambil":
        if t.sendiri:
            return "pelayan sendiri"
        nama = [a.karyawan.nama for a in t.anggota.all()] or ([t.pengambil.nama] if t.pengambil_id else [])
        return ", ".join(nama) or "sedang diambil"
    return "belum ditugaskan"


def daftar_semua():
    """Semua nota yang masih perlu disiapkan, untuk dipantau dari master PC dan HP (15 Des 2026).
    Ringan: tanpa rekomendasi (itu hanya di tablet gudang). Paling lama di atas."""
    daftar = list(Siapkan.objects.filter(status="menunggu").order_by("waktu_nota")
                  .prefetch_related("tugas__lokasi", "tugas__pengambil", "tugas__anggota__karyawan", "tugas__baris"))
    awal = _awal_hari()
    for s in daftar:
        s.lama = s.waktu_nota < awal
        s.daftar_tugas = list(s.tugas.all())
        s.belum = sum(t.status == "menunggu" for t in s.daftar_tugas)
        for t in s.daftar_tugas:
            t.siapa = _siapa(t)
            t.daftar_baris = list(t.baris.all())
    return daftar


def selesai_hari_ini(limit=30):
    return list(Siapkan.objects.filter(status="selesai", selesai_waktu__gte=_awal_hari())
                .exclude(selesai_oleh="langsung (rak display)").order_by("-selesai_waktu")[:limit])


def statistik(mulai, akhir):
    """Rekap per karyawan lapangan dan per pelayan pada rentang tanggal [mulai, akhir]."""
    awal, ujung = _awal_hari(mulai), _awal_hari(akhir) + timedelta(days=1)
    tugas = SiapkanTugas.objects.filter(ditugaskan_waktu__gte=awal, ditugaskan_waktu__lt=ujung).exclude(status="batal")
    per = {k.id: {"k": k, "tugas": 0, "bagian": 0.0, "antar": 0, "selesai": 0, "menit": [], "tidak_ada": 0,
                  "sibuk": 0, "menolak": 0, "menolak_oleh": defaultdict(int), "hari": set()}
           for k in KaryawanLapangan.objects.select_related("ketua")}
    tim_tugas = defaultdict(list)
    for a in SiapkanAnggota.objects.filter(tugas__in=tugas).values("tugas_id", "karyawan_id", "peran"):
        tim_tugas[a["tugas_id"]].append(a)
    pelayan = defaultdict(lambda: {"tugas": 0, "sendiri": 0, "bukan_rek": 0, "menolak_dicatat": 0})
    for t in tugas.select_related("pengambil"):
        p = pelayan[t.ditugaskan_oleh or "-"]
        if t.sendiri:
            p["sendiri"] += 1
            continue
        p["tugas"] += 1
        if not t.ikut_rekomendasi:
            p["bukan_rek"] += 1
        anggota = tim_tugas.get(t.pk) or ([{"karyawan_id": t.pengambil_id, "peran": "muat"}] if t.pengambil_id else [])
        for a in anggota:
            r = per.get(a["karyawan_id"])
            if r is None:
                continue
            r["tugas"] += 1
            r["bagian"] += 1 / len(anggota)          # beban dibagi rata ke tim
            r["antar"] += a["peran"] in ("antar", "sopir")
            r["hari"].add(timezone.localtime(t.ditugaskan_waktu).date())
            if t.status == "selesai" and t.selesai_waktu:
                r["selesai"] += 1
                if TANDA_TUTUP in (t.selesai_oleh or ""):
                    continue      # ditutup dari master/HP: waktunya bukan lama kerja
                r["menit"].append((t.selesai_waktu - t.ditugaskan_waktu).total_seconds() / 60)
    for l in SiapkanLewat.objects.filter(waktu__gte=awal, waktu__lt=ujung):
        r = per.get(l.karyawan_id)
        if r is None:
            continue
        r[l.alasan] += 1
        if l.alasan == "menolak":
            r["menolak_oleh"][l.oleh] += 1
            pelayan[l.oleh]["menolak_dicatat"] += 1
    baris = []
    for r in per.values():
        if not r["k"].aktif and not r["tugas"]:
            continue
        r["menit_tengah"] = round(sorted(r["menit"])[len(r["menit"]) // 2]) if r["menit"] else None
        r["menolak_oleh"] = sorted(r["menolak_oleh"].items(), key=lambda x: -x[1])
        r["jumlah_hari"] = len(r["hari"])
        r["bagian"] = round(r["bagian"], 1)
        baris.append(r)
    baris.sort(key=lambda r: (-r["tugas"], r["k"].nama))
    angka = sorted(r["tugas"] for r in baris if r["k"].aktif)
    tengah = angka[len(angka) // 2] if angka else 0
    for r in baris:
        # Batas tetap (bukan "di bawah rata-rata"): kurang dari 60% nilai tengah = perlu ditanyakan.
        r["rendah"] = bool(tengah) and r["k"].aktif and r["tugas"] < 0.6 * tengah
    tim = defaultdict(list)
    for r in baris:
        ketua = r["k"].ketua
        tim[(ketua.first_name or ketua.username) if ketua else ""].append(r)
    per_tim = [{"pic": nama, "baris": rs, "tugas": sum(r["tugas"] for r in rs)}
               for nama, rs in sorted(tim.items(), key=lambda x: (x[0] == "", x[0]))]
    return {"karyawan": baris, "tengah": tengah, "per_tim": per_tim,
            "pelayan": sorted(pelayan.items(), key=lambda x: -x[1]["tugas"])}


# ---------------------------------------------------------------------------
# Karyawan lapangan & tim
# ---------------------------------------------------------------------------


def simpan_karyawan(pengguna, *, id=None, nama, aktif=True, catatan="", ketua=None, bisa_nyetir=None,
                    sopir_utama=None):
    """ketua: id akun PIC; None = tidak diubah (untuk ubah), "" = tanpa tim. bisa_nyetir / sopir_utama: None = tetap."""
    from master.layanan.pembelian import penerima_boleh
    nama = rapikan_teks(nama)[:60]
    if not nama:
        raise Tolak("Isi nama karyawan.")
    lain = KaryawanLapangan.objects.filter(nama__iexact=nama)
    if id:
        lain = lain.exclude(pk=id)
    if lain.exists():
        raise Tolak(f"Nama {nama} sudah ada. Tambahkan pembeda, mis. {nama} B.")
    k = KaryawanLapangan.objects.get(pk=id) if id else KaryawanLapangan(aktif=True)
    k.nama, k.catatan = nama, rapikan_teks(catatan)[:200]
    if id:
        k.aktif = bool(aktif)
    if ketua is not None:
        if str(ketua).isdigit():
            pic = {u.pk: u for u in penerima_boleh()}.get(int(ketua))
            if pic is None:
                raise Tolak("Ketua tim harus karyawan yang memakai aplikasi gudang.")
            k.ketua = pic
        else:
            k.ketua = None
    if bisa_nyetir is not None:
        k.bisa_nyetir = bool(bisa_nyetir)
    if sopir_utama is not None:
        k.sopir_utama = bool(sopir_utama)
    if k.sopir_utama:
        k.bisa_nyetir = True                 # sopir utama pasti bisa nyetir
    k.save()
    return k


def pegang_lokasi(pic_id, lokasi_ids):
    """Kartu PIC: lokasi yang dicentang dipegang PIC ini (pindah dari PIC lain); yang tidak dicentang dilepas."""
    from master.layanan.pembelian import penerima_boleh
    pic = {u.pk: u for u in penerima_boleh()}.get(int(pic_id)) if str(pic_id or "").isdigit() else None
    if pic is None:
        raise Tolak("PIC tidak dikenal.")
    ids = {int(x) for x in lokasi_ids if str(x).isdigit()}
    Lokasi.objects.filter(pic=pic, aktif=True).exclude(pk__in=ids).update(pic=None)
    Lokasi.objects.filter(pk__in=ids, aktif=True).update(pic=pic)


def atur_pic_lokasi(lokasi_id, pic_id):
    """Tabel Tim gudang: satu lokasi satu PIC (kosong = tanpa PIC)."""
    from master.layanan.pembelian import penerima_boleh
    l = Lokasi.objects.filter(pk=lokasi_id if str(lokasi_id or "").isdigit() else 0, aktif=True).first()
    if l is None:
        raise Tolak("Lokasi tidak ditemukan.")
    pic = None
    if str(pic_id or "").isdigit():
        pic = {u.pk: u for u in penerima_boleh()}.get(int(pic_id))
        if pic is None:
            raise Tolak("PIC harus karyawan yang memakai aplikasi gudang.")
    l.pic = pic
    l.save(update_fields=["pic"])
    return l


def tim_per_pic():
    """Kartu Tim gudang: [{pic, lokasi, rak (PIC per rak), anak}] + karyawan tanpa tim."""
    from master.layanan.pembelian import penerima_boleh
    from master.models import Rak
    pics = penerima_boleh()
    karyawan = list(KaryawanLapangan.objects.filter(aktif=True))
    lokasi = list(Lokasi.objects.filter(aktif=True).select_related("pic").order_by("urutan", "nama"))
    rak = list(Rak.objects.exclude(pic=None).select_related("tempat", "pic"))
    from master.models import Ruang
    ruang_pic = list(Ruang.objects.exclude(pic=None).select_related("pic"))
    kartu = [{"pic": u, "lokasi": [l for l in lokasi if l.pic_id == u.pk], "rak": [r for r in rak if r.pic_id == u.pk],
              "anak": [k for k in karyawan if k.ketua_id == u.pk]} for u in pics]
    ada = {u.pk for u in pics}
    anak = {u.pk: sum(1 for k in karyawan if k.ketua_id == u.pk) for u in pics}
    for l in lokasi:
        l.jumlah_anak = anak.get(l.pic_id, 0)
        l.rak_pic_lain = sorted({r.pic.first_name or r.pic.username for r in rak
                                 if r.tempat_id == l.pk and r.pic_id != l.pic_id}
                                | {ru.pic.first_name or ru.pic.username for ru in ruang_pic
                                   if ru.lokasi_id == l.pk and ru.pic_id != l.pic_id})
    return {"kartu": kartu, "tanpa_tim": [k for k in karyawan if k.ketua_id not in ada], "lokasi": lokasi,
            "pics": pics, "karyawan": sorted(karyawan, key=lambda k: k.nama.lower()),
            "nonaktif": list(KaryawanLapangan.objects.filter(aktif=False))}
