"""Rak baris x kolom (14 Nov 2026).

Satu rak fisik (induk, mis. "A") dipecah jadi kotak: baris dihitung dari BAWAH (baris 1 = paling dekat
lantai, jadi menambah tingkat di atas tidak mengubah nomor lama), kolom dari KIRI saat menghadap rak.
Kode kotak: A-3-2 (rak A, baris 3, kolom 2). Rak 1 kolom memakai kode pendek A-3, sama dengan rak bertingkat lama.
Tiap kotak tetap satu baris tabel Rak, jadi semua yang menunjuk ke rak (varian, hitung, Siapkan) tidak berubah.
"""
import re

from django.db import transaction

from master.layanan import inti as layanan
from master.layanan.inti import Tolak
from master.models import Rak, Ruang

BATAS_BARIS = 20
BATAS_KOLOM = 20


def kode_induk(teks):
    kode = re.sub(r"\s+", "", str(teks or "")).upper()
    if not kode:
        raise Tolak("Kode rak wajib diisi, mis. A.")
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-/]*", kode):
        raise Tolak("Kode rak hanya huruf, angka, titik, strip.")
    return kode


def kode_kotak(induk, baris, kolom, satu_kolom):
    return f"{induk}-{baris}" if satu_kolom else f"{induk}-{baris}-{kolom}"


def _sel(r):
    """Semua (baris, kolom) yang ditempati satu kotak; kotak gabungan menempati lebih dari satu."""
    b0, k0 = r.baris or 1, r.kolom or 1
    return [(b, k) for b in range(b0, b0 + max(r.tinggi, 1)) for k in range(k0, k0 + max(r.lebar, 1))]


def gabung(pengguna, kode):
    """Gabung kotak-kotak bersebelahan satu rak jadi satu kotak (tingkat tanpa sekat / tanpa papan).

    Kotak yang dipilih harus membentuk persegi panjang penuh. Yang dipakai kotak kiri-bawah (kodenya tetap);
    kotak lain dihapus, jadi harus kosong (tidak ada barang/hitungan yang menunjuk ke sana).
    """
    kotak = list(Rak.objects.filter(kode__in=list(kode)))
    if len(kotak) < 2:
        raise Tolak("Pilih minimal 2 kotak yang bersebelahan.")
    induk = {r.induk for r in kotak}
    if len(induk) != 1 or not next(iter(induk)):
        raise Tolak("Kotak yang digabung harus dari satu rak yang sama.")
    sel = [p for r in kotak for p in _sel(r)]
    if len(sel) != len(set(sel)):
        raise Tolak("Ada kotak yang tumpang tindih.")
    bs, ks = [b for b, _ in sel], [k for _, k in sel]
    tinggi, lebar = max(bs) - min(bs) + 1, max(ks) - min(ks) + 1
    if tinggi * lebar != len(sel):
        raise Tolak("Kotak yang dipilih harus membentuk persegi panjang penuh (tanpa lubang).")
    jangkar = next(r for r in kotak if (r.baris or 1, r.kolom or 1) == (min(bs), min(ks)))
    lain = [r for r in kotak if r.pk != jangkar.pk]
    isi = sorted(_dipakai([r.kode for r in lain]))
    if isi:
        raise Tolak("Kotak ini masih berisi barang atau hitungan: " + ", ".join(isi[:6])
                    + ". Pindahkan barangnya ke " + jangkar.kode + " dulu, baru bisa digabung.")
    with transaction.atomic():
        Rak.objects.filter(pk__in=[r.pk for r in lain]).delete()
        Rak.objects.filter(pk=jangkar.pk).update(lebar=lebar, tinggi=tinggi)
        layanan.catat(pengguna, aksi="ubah", objek="rak", kolom="rak",
                      baru=f"{jangkar.kode}: gabung {len(kotak)} kotak ({tinggi} baris x {lebar} kolom)")
    return jangkar.kode


def pisah(pengguna, kode):
    """Kebalikan gabung: kotak gabungan dipecah lagi jadi kotak-kotak biasa (kotak baru kosong)."""
    r = Rak.objects.filter(pk=kode).first()
    if r is None or (r.lebar <= 1 and r.tinggi <= 1):
        raise Tolak("Kotak ini bukan kotak gabungan.")
    satu = r.kode == f"{r.induk}-{r.baris}"            # rak 1 kolom memakai kode pendek A-3
    baru = [Rak(kode=kode_kotak(r.induk, b, k, satu), nama=r.nama, tempat_id=r.tempat_id, ruang_id=r.ruang_id,
                pic_id=r.pic_id, langsung=r.langsung, jenis=r.jenis, induk=r.induk, baris=b, kolom=k)
            for b, k in _sel(r) if (b, k) != (r.baris or 1, r.kolom or 1)]
    bentrok = set(Rak.objects.filter(kode__in=[x.kode for x in baru]).values_list("kode", flat=True))
    if bentrok:
        raise Tolak("Kode sudah dipakai: " + ", ".join(sorted(bentrok)[:5]))
    with transaction.atomic():
        Rak.objects.filter(pk=r.pk).update(lebar=1, tinggi=1)
        Rak.objects.bulk_create(baru)
        layanan.catat(pengguna, aksi="ubah", objek="rak", kolom="rak", baru=f"{r.kode}: dipisah jadi {len(baru) + 1} kotak")
    return len(baru) + 1


def _referensi():
    """Semua tabel yang menunjuk ke rak (termasuk relasi tersembunyi): (model, nama kolom)."""
    return [(f.related_model, f.field.name) for f in Rak._meta.get_fields(include_hidden=True)
            if f.auto_created and not f.concrete and f.is_relation]


def _dipakai(kode):
    """Kode rak yang masih ditunjuk sesuatu (barang, rak tambahan, hitungan, usulan tugas)."""
    hasil = set()
    for model, kolom in _referensi():
        hasil |= set(model.objects.filter(**{f"{kolom}__in": kode}).values_list(f"{kolom}_id", flat=True))
    return hasil


def kode_terkini(kode):
    """Kode rak sekarang untuk kode yang mungkin sudah diganti (A-3 -> A-3-1 -> TK4-3-1)."""
    from master.models import RakGanti
    kode = str(kode or "")
    for _ in range(8):
        if not kode or Rak.objects.filter(pk=kode).exists():
            return kode
        g = RakGanti.objects.filter(lama=kode).first()
        if g is None:
            return kode
        kode = g.baru
    return kode


def peta_ganti(hari=30):
    """{kode lama: kode sekarang} untuk ganti kode beberapa hari terakhir (dipakai tablet saat Perbarui)."""
    from datetime import timedelta

    from django.utils import timezone

    from master.models import RakGanti
    lama = RakGanti.objects.filter(waktu__gte=timezone.now() - timedelta(days=hari)).values_list("lama", flat=True)
    return {k: kode_terkini(k) for k in set(lama) if not Rak.objects.filter(pk=k).exists()}


def _catat_ganti(peta, induk_lama="", induk_baru=""):
    """Sesudah kode kotak diganti: simpan jejaknya dan perbarui lingkup tugas hitung yang menyebut kode lama."""
    from master.models import RakGanti, Tiket
    if not peta:
        return
    ganti = dict(peta)
    RakGanti.objects.bulk_create([RakGanti(lama=a, baru=b) for a, b in peta])
    for t in Tiket.objects.filter(jenis="hitung"):
        s = t.saring or {}
        rak = s.get("rak") or []
        if any(k in ganti or (induk_lama and k == f"induk:{induk_lama}") for k in rak):
            s["rak"] = [f"induk:{induk_baru}" if induk_lama and k == f"induk:{induk_lama}" else ganti.get(k, k) for k in rak]
            Tiket.objects.filter(pk=t.pk).update(saring=s)


def _ganti_kode(lama, baru, induk=None):
    """Ganti kode satu kotak (kode = kunci utama): salin raknya, pindahkan semua yang menunjuk, hapus yang lama.

    Semua kolom ikut tersalin (ruangan, jenis, ukuran gabungan, dst.), jadi kolom baru di Rak tidak terlewat.
    """
    r = Rak.objects.get(pk=lama)
    isi = {f.attname: getattr(r, f.attname) for f in Rak._meta.concrete_fields if not f.primary_key}
    if induk is not None:
        isi["induk"] = induk
    salinan = Rak.objects.create(kode=baru, **isi)
    for model, kolom in _referensi():
        model.objects.filter(**{kolom: r}).update(**{kolom: salinan})
    r.delete()


def ganti_kode(pengguna, lama, baru):
    """Ganti kode rak yang salah ketik (15 Nov 2026).

    - Rak baris x kolom (induk): semua kotaknya ikut, TK3-2-1 jadi TK4-2-1.
    - Rak tunggal / area: kodenya saja.
    Barang, rak tambahan, hitungan, usulan tugas, denah ruangan, dan lingkup tugas hitung ikut ke kode baru.
    Boleh saat tugas hitung jalan: kode lama dari tablet diarahkan ke kode baru (RakGanti).
    Mengembalikan daftar (kode lama, kode baru).
    """
    lama = str(lama or "").strip()
    baru = kode_induk(baru)
    grup = list(Rak.objects.filter(induk=lama).order_by("kode")) if lama else []
    if grup:
        if any(not r.kode.startswith(lama + "-") for r in grup):
            raise Tolak(f"Ada kotak rak {lama} dengan kode tidak biasa; ganti kodenya satu per satu.")
        peta = [(r.kode, baru + r.kode[len(lama):]) for r in grup]
    else:
        r = Rak.objects.filter(pk=lama).first()
        if r is None:
            raise Tolak(f"Rak {lama} tidak ditemukan.")
        if r.induk:
            raise Tolak(f"{lama} adalah kotak rak {r.induk}; kode kotak mengikuti rak. Ganti kode rak {r.induk}.")
        peta = [(lama, baru)]
    if baru == lama:
        raise Tolak("Kode barunya sama dengan yang lama.")
    if any(len(b) > 20 for _, b in peta):
        raise Tolak("Kode baru terlalu panjang (kode kotak maksimal 20 huruf).")
    kode_lama = [a for a, _ in peta]
    bentrok = set(Rak.objects.filter(kode__in=[b for _, b in peta]).exclude(kode__in=kode_lama)
                  .values_list("kode", flat=True))
    if Rak.objects.filter(induk=baru).exclude(kode__in=kode_lama).exists():
        bentrok.add(f"rak {baru}")
    if bentrok:
        raise Tolak("Kode sudah dipakai: " + ", ".join(sorted(bentrok)[:5]) + ". Pilih kode lain.")
    with transaction.atomic():
        # Lewat nama sementara dulu supaya tukar kode (A ke B, B ke A) atau A ke A-1 tidak bentrok di tengah jalan.
        for i, (a, _) in enumerate(peta):
            _ganti_kode(a, f"~{i}~")
        for i, (_, b) in enumerate(peta):
            _ganti_kode(f"~{i}~", b, induk=baru if grup else None)
        for ru in Ruang.objects.all():
            blok = (ru.denah or {}).get("blok") or []
            ubah = False
            for d in blok:
                if d.get("t") in ("rak", "area") and (d.get("id") == lama):
                    d["id"] = baru
                    ubah = True
            if ubah:
                ru.save(update_fields=["denah"])
        _catat_ganti(peta, lama if grup else "", baru if grup else "")
        layanan.catat(pengguna, aksi="ubah", objek="rak", kolom="kode", lama=lama, baru=baru,
                      catatan=f"{len(peta)} kotak" if grup else "")
    return peta


def ubah_ukuran(pengguna, *, induk, baris, kolom, nama="", tempat=None, pic=None, langsung=False, kurangi=False):
    """Atur ukuran rak induk jadi baris x kolom.

    - Kotak baru dibuat (nama/lokasi/PIC ikut kotak yang sudah ada, kalau ada).
    - Rak 1 kolom yang ditambah kolomnya: kode pendek A-3 diganti jadi A-3-1 supaya semua kotak seragam;
      barang, rak tambahan, dan hitungan yang menunjuk ke kotak itu ikut pindah ke kode baru.
    - kurangi=True: kotak di luar ukuran baru dihapus, asal kosong (tidak ada barang/hitungan yang menunjuk).
    Hasil: {"dibuat": [...], "diganti": [(lama, baru)], "dihapus": [...]}.
    """
    induk = kode_induk(induk)
    if not 1 <= baris <= BATAS_BARIS:
        raise Tolak(f"Jumlah baris 1 sampai {BATAS_BARIS}.")
    if not 1 <= kolom <= BATAS_KOLOM:
        raise Tolak(f"Jumlah kolom 1 sampai {BATAS_KOLOM}.")
    ada = list(Rak.objects.filter(induk=induk))
    contoh = ada[0] if ada else None
    nama = layanan.rapikan_teks(nama) or (contoh.nama if contoh else f"Rak {induk}")
    if contoh is not None:
        tempat, pic, langsung = contoh.tempat, contoh.pic, contoh.langsung
    lebar = kolom if kurangi else max([kolom] + [r.kolom or 1 for r in ada])
    satu = lebar == 1
    if len(kode_kotak(induk, max(baris, 1), lebar, satu)) > 20:
        raise Tolak("Kode rak terlalu panjang (kode kotak maksimal 20 karakter).")
    posisi = {(r.baris or 1, r.kolom or 1): r for r in ada}
    tertutup = {p for r in ada for p in _sel(r)}           # termasuk sel yang tertutup kotak gabungan
    lewat = [r for r in ada if kurangi and (r.baris or 1) <= baris and (r.kolom or 1) <= kolom
             and ((r.baris or 1) + r.tinggi - 1 > baris or (r.kolom or 1) + r.lebar - 1 > kolom)]
    if lewat:
        raise Tolak(f"Kotak gabungan {lewat[0].kode} melewati ukuran baru. Pisahkan dulu kotaknya.")
    hapus = [r for (b, k), r in posisi.items() if kurangi and (b > baris or k > kolom)]
    tetap = [r for r in ada if r not in hapus]
    ganti = [(r.kode, kode_kotak(induk, r.baris or 1, r.kolom or 1, satu)) for r in tetap
             if r.kode != kode_kotak(induk, r.baris or 1, r.kolom or 1, satu)]
    # Kotak baru ikut ruangan rak yang sudah ada (15 Nov 2026: sebelumnya kosong, rak jadi terbelah dua ruangan).
    rencana = [Rak(kode=kode_kotak(induk, b, k, satu), nama=nama, tempat=tempat, pic=pic, langsung=langsung,
                   induk=induk, baris=b, kolom=k, ruang_id=contoh.ruang_id if contoh is not None else None)
               for b in range(1, baris + 1) for k in range(1, kolom + 1) if (b, k) not in tertutup]
    if hapus:
        isi = sorted(_dipakai([r.kode for r in hapus]))
        if isi:
            raise Tolak("Kotak ini masih berisi barang atau hitungan: " + ", ".join(isi[:6])
                        + ". Pindahkan barangnya dulu, baru rak bisa diperkecil.")
    kode_baru = [r.kode for r in rencana] + [b for _, b in ganti]
    lama_semua = {r.kode for r in ada}
    bentrok = set(Rak.objects.filter(kode__in=kode_baru).exclude(kode__in=lama_semua).values_list("kode", flat=True))
    if bentrok:
        raise Tolak("Kode sudah dipakai rak lain: " + ", ".join(sorted(bentrok)[:5])
                    + ". Pakai kode rak lain atau hapus rak itu dulu.")
    with transaction.atomic():
        for r in hapus:
            r.delete()
        # Ganti kode lewat nama sementara dulu, supaya A-1 -> A-1-1 tidak bentrok dengan kotak lain di tengah jalan.
        for lama, baru in ganti:
            _ganti_kode(lama, f"~{lama}"[:20])
        for lama, baru in ganti:
            _ganti_kode(f"~{lama}"[:20], baru)
        _catat_ganti(ganti)
        Rak.objects.bulk_create(rencana)
        if rencana or ganti or hapus:
            layanan.catat(pengguna, aksi="ubah" if ada else "tambah", objek="rak", kolom="rak",
                          baru=f"Rak {induk}: {baris} baris x {kolom} kolom ({len(rencana)} kotak baru"
                               + (f", {len(ganti)} kode diganti" if ganti else "")
                               + (f", {len(hapus)} kotak dihapus" if hapus else "") + ")")
    return {"dibuat": rencana, "diganti": ganti, "dihapus": [r.kode for r in hapus], "sudah_ada": len(ada) - len(hapus)}


def buat(pengguna, *, induk, nama, baris, kolom, tempat=None, pic=None, langsung=False):
    """Buat rak baris x kolom, atau tambah baris/kolom rak yang sudah ada (tidak pernah mengurangi).
    Hasil: (kotak dibuat, jumlah kotak yang sudah ada)."""
    h = ubah_ukuran(pengguna, induk=induk, baris=baris, kolom=kolom, nama=nama, tempat=tempat, pic=pic,
                    langsung=langsung)
    return h["dibuat"], h["sudah_ada"]


def urut(r):
    """Urutan tampil: per rak induk, lalu baris, lalu kolom; rak tunggal urut kode alami."""
    alami = [(0, int(x), "") if x.isdigit() else (1, 0, x.lower()) for x in re.split(r"(\d+)", r.induk or r.kode) if x]
    return (alami, r.baris or 0, r.kolom or 0, r.kode)


def pendek_dasar(r):
    """Kode rak/area untuk karyawan (17 Nov 2026): kode karyawan kalau diisi, kalau tidak kode tanpa awalan lokasi
    (GST-KC1 -> KC1, AT3-3 -> 3, GST-LA -> LA, TK1 -> TK1)."""
    if r.kode_karyawan:
        return r.kode_karyawan
    dasar = r.induk or r.kode
    return dasar.split("-", 1)[1] if "-" in dasar and dasar.split("-", 1)[1] else dasar


def cek_kode_karyawan(nilai, tempat_id, kecuali):
    """Rapikan + cek kode karyawan: unik per lokasi (dibandingkan dengan kode pendek rak lain di lokasi itu).
    `kecuali` = kode kotak milik rak yang sedang diubah. Mengembalikan kode (boleh kosong = otomatis)."""
    import re
    nilai = re.sub(r"\s+", "", str(nilai or "")).upper()
    if not nilai:
        return ""
    if len(nilai) > 20 or not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-/]*", nilai):
        raise Tolak("Kode karyawan hanya huruf, angka, titik, strip (maks 20).")
    for r in Rak.objects.filter(tempat_id=tempat_id).exclude(kode__in=kecuali):
        if pendek_dasar(r).upper() == nilai:
            raise Tolak(f"Kode karyawan {nilai} sudah dipakai rak {r.induk or r.kode} di lokasi ini.")
    return nilai


def kode_pendek(r):
    """Kode kotak untuk karyawan: GST-KC1-1-2 -> KC1-1-2."""
    dasar = r.induk or r.kode
    return pendek_dasar(r) + (r.kode[len(dasar):] if r.kode.startswith(dasar) else "")


def peta_pendek(kode_list):
    """{kode lengkap: kode pendek} untuk banyak kode sekaligus (template gudang)."""
    return {r.kode: kode_pendek(r) for r in Rak.objects.filter(kode__in=[k for k in set(kode_list) if k])}


def label(r):
    """Untuk karyawan: "Rak KC1 · baris 3 · kolom 2" (kolom tidak disebut untuk rak 1 kolom). Pakai kode pendek."""
    if not r.induk or not r.baris:
        return f"Rak {kode_pendek(r)}"
    return f"Rak {pendek_dasar(r)} · baris {r.baris}" + (f" · kolom {r.kolom}" if r.kode == f"{r.induk}-{r.baris}-{r.kolom}" else "")


def pilihan_tugas():
    """Pilihan rak di form buat tugas: satu pilihan per rak induk ("Rak G · 42 kotak", nilai "induk:G"),
    rak tunggal tetap sendiri. Diuraikan lagi jadi kode kotak oleh `uraikan`."""
    hasil, per = [], {}
    for r in sorted(Rak.objects.select_related("tempat"), key=urut):
        if r.induk:
            if r.induk not in per:
                per[r.induk] = {"nilai": f"induk:{r.induk}", "kode": r.induk, "nama": r.nama, "tempat": r.tempat,
                                "tempat_id": r.tempat_id, "n": 0}
                hasil.append(per[r.induk])
            per[r.induk]["n"] += 1
        else:
            hasil.append({"nilai": r.kode, "kode": r.kode, "nama": r.nama, "tempat": r.tempat, "tempat_id": r.tempat_id, "n": 1})
    return hasil


def uraikan(nilai):
    """["induk:G", "R1"] -> semua kode kotak rak G + "R1"."""
    nilai = list(nilai or [])
    induk = [n[6:] for n in nilai if str(n).startswith("induk:")]
    kode = [n for n in nilai if not str(n).startswith("induk:")]
    if induk:
        kode += list(Rak.objects.filter(induk__in=induk).values_list("kode", flat=True))
    return kode


# ---------------------------------------------------------------------------
# Ruangan (14 Nov 2026): pengelompokan posisi di dalam lokasi. Stok tetap per lokasi.
# ---------------------------------------------------------------------------

def tambah_ruang(pengguna, lokasi, nama):
    nama = layanan.rapikan_teks(nama)[:60]
    if lokasi is None:
        raise Tolak("Pilih lokasinya dulu.")
    if not nama:
        raise Tolak("Nama ruangan wajib diisi, mis. Ruangan 1.")
    if Ruang.objects.filter(lokasi=lokasi, nama__iexact=nama).exists():
        raise Tolak(f"Ruangan {nama} sudah ada di {lokasi.nama}.")
    r = Ruang.objects.create(lokasi=lokasi, nama=nama, urutan=Ruang.objects.filter(lokasi=lokasi).count())
    layanan.catat(pengguna, aksi="tambah", objek="ruang", kolom="ruang", baru=f"{lokasi.nama}: {nama}")
    return r


def ubah_ruang(pengguna, ruang, nama):
    nama = layanan.rapikan_teks(nama)[:60]
    if not nama:
        raise Tolak("Nama ruangan wajib diisi.")
    if Ruang.objects.filter(lokasi=ruang.lokasi, nama__iexact=nama).exclude(pk=ruang.pk).exists():
        raise Tolak(f"Ruangan {nama} sudah ada.")
    lama, ruang.nama = ruang.nama, nama
    ruang.save(update_fields=["nama"])
    layanan.catat(pengguna, objek="ruang", kolom="nama", lama=lama, baru=nama)


def pic_ruang(pengguna, ruang, pic_id):
    """PIC ruangan (21 Des 2026): id akun PIC gudang, kosong = ikut PIC lokasi."""
    from master.layanan.pembelian import penerima_boleh
    pic = {u.pk: u for u in penerima_boleh()}.get(int(pic_id)) if str(pic_id or "").isdigit() else None
    if str(pic_id or "").isdigit() and pic is None:
        raise Tolak("PIC harus karyawan yang dicentang PIC gudang.")
    if ruang.pic_id == (pic.pk if pic else None):
        return
    ruang.pic = pic
    ruang.save(update_fields=["pic"])
    layanan.catat(pengguna, objek="ruang", kolom="pic",
                  baru=f"{ruang.nama}: {(pic.first_name or pic.username) if pic else 'ikut lokasi'}")


def geser_ruang(pengguna, ruang, arah):
    """Naik/turunkan urutan ruangan di lokasinya (30 Nov 2026). Urutan dirapikan jadi 0..n-1."""
    semua = list(Ruang.objects.filter(lokasi=ruang.lokasi).order_by("urutan", "id"))
    i = next(i for i, r in enumerate(semua) if r.pk == ruang.pk)
    j = i - 1 if arah == "naik" else i + 1
    if 0 <= j < len(semua):
        semua[i], semua[j] = semua[j], semua[i]
    for n, r in enumerate(semua):
        if r.urutan != n:
            Ruang.objects.filter(pk=r.pk).update(urutan=n)
    layanan.catat(pengguna, objek="ruang", kolom="urutan", baru=" > ".join(r.nama for r in semua))


def hapus_ruang(pengguna, ruang):
    """Rak di dalamnya tidak ikut terhapus; hanya jadi "tanpa ruangan"."""
    n = ruang.rak.count()
    layanan.catat(pengguna, aksi="hapus", objek="ruang", kolom="ruang", lama=f"{ruang.lokasi.nama}: {ruang.nama}",
                  catatan=f"{n} rak jadi tanpa ruangan")
    ruang.delete()
    return n


def ruang_untuk(tempat, ruang_id):
    """Ruangan yang dipilih di form, hanya kalau memang ruangan di lokasi rak itu."""
    if not str(ruang_id or "").isdigit() or tempat is None:
        return None
    return Ruang.objects.filter(pk=int(ruang_id), lokasi=tempat).first()


def label_lengkap(r):
    """Untuk tombol di tablet: "Ruangan 1 · Rak A · baris 3 · kolom 2" / "Ruangan 2 · Area keramik"."""
    if r.jenis != "rak":
        dasar = r.nama or r.kode
    else:
        dasar = label(r)
    return f"{r.ruang.nama} · {dasar}" if r.ruang_id and r.ruang else dasar


# ---------------------------------------------------------------------------
# Rak dibuat PIC dari tablet gudang (21 Des 2026): kode otomatis, PIC tinggal isi ukuran.
# Kode lengkap = awalan lokasi + R<n> (rak) / L<n> (posisi lantai); karyawan melihat tanpa awalan:
# KR1-R3-2-1 tampil R3-2-1, KR1-L2 tampil L2.
# ---------------------------------------------------------------------------

def awalan_lokasi(lokasi):
    return re.sub(r"[^A-Z0-9]", "", (lokasi.kode or "").upper())[:8] or f"LOK{lokasi.pk}"


def _kode_berikut(lokasi, huruf):
    p = awalan_lokasi(lokasi)
    pendek = {pendek_dasar(r).upper() for r in Rak.objects.filter(tempat=lokasi)}
    dipakai = set(Rak.objects.filter(kode__startswith=f"{p}-").values_list("kode", flat=True)) | set(
        Rak.objects.filter(induk__startswith=f"{p}-").values_list("induk", flat=True))
    # Kode yang dicadangkan untuk tablet (buat rak tanpa sinyal, 22 Des 2026) juga dianggap terpakai.
    from master.models import KodeRakCadangan
    dipakai |= set(KodeRakCadangan.objects.filter(kode__startswith=f"{p}-").values_list("kode", flat=True))
    n = 1
    while f"{huruf}{n}" in pendek or f"{p}-{huruf}{n}" in dipakai:
        n += 1
    return f"{p}-{huruf}{n}"


def _kode_terpakai(lokasi, kode):
    """Kode dasar sudah dipakai rak/area (kode, induk, atau kode kotaknya) atau sama dengan kode pendek rak lain di
    lokasi itu."""
    from django.db.models import Q
    if Rak.objects.filter(Q(kode=kode) | Q(induk=kode) | Q(kode__startswith=f"{kode}-")).exists():
        return True
    return kode.split("-", 1)[-1].upper() in {pendek_dasar(r).upper() for r in Rak.objects.filter(tempat=lokasi)}


# ---------------------------------------------------------------------------
# Buat rak tanpa sinyal (22 Des 2026): tiap karyawan yang boleh menambah rak di satu lokasi selama sesi opname
# memegang beberapa kode cadangan. Tablet memakai kode itu saat membuat rak tanpa sinyal, jadi kode di stiker
# sudah final dan dua tablet tidak pernah membuat kode yang sama. Nomor yang dicadangkan bisa membuat nomor rak
# tampak loncat selama sesi; setelah dilepas, nomor itu dipakai lagi oleh penomoran otomatis (nomor bebas terkecil).
# ---------------------------------------------------------------------------

JUMLAH_CADANGAN = {"R": 3, "L": 2}


def cadangkan(pengguna, lokasi, sesi):
    """Pastikan akun ini memegang kode cadangan di lokasi itu untuk sesi ini. Mengembalikan {"R": [...], "L": [...]}
    (urut nomor). Sisa cadangan dari sesi lain (sudah ditutup) dilepas."""
    from master.models import KodeRakCadangan, Lokasi
    with transaction.atomic():
        lokasi = Lokasi.objects.select_for_update().get(pk=lokasi.pk)      # dua tablet bersamaan: kode tidak kembar
        punya = KodeRakCadangan.objects.filter(untuk=pengguna, lokasi=lokasi)
        punya.exclude(sesi=sesi).delete()
        ada = list(punya.filter(sesi=sesi, dipakai__isnull=True))
        for huruf, n in JUMLAH_CADANGAN.items():
            for _ in range(n - sum(1 for c in ada if c.huruf == huruf)):
                ada.append(KodeRakCadangan.objects.create(lokasi=lokasi, untuk=pengguna, sesi=sesi, huruf=huruf,
                                                          kode=_kode_berikut(lokasi, huruf)))
    nomor = lambda c: int(re.sub(r"\D", "", c.kode.rsplit("-", 1)[-1]) or 0)
    return {h: [c.kode for c in sorted((c for c in ada if c.huruf == h), key=nomor)] for h in JUMLAH_CADANGAN}


def lepas_cadangan(*, sesi=None, pengguna=None, lokasi_id=None):
    """Lepas kode cadangan (sesi ditutup / karyawan tidak punya tugas terbuka lagi di lokasi itu)."""
    from master.models import KodeRakCadangan
    qs = KodeRakCadangan.objects.all()
    if sesi is not None:
        qs = qs.filter(sesi=sesi)
    if pengguna is not None:
        qs = qs.filter(untuk=pengguna)
    if lokasi_id is not None:
        qs = qs.filter(lokasi_id=lokasi_id)
    return qs.delete()[0]


def lokasi_pic(pengguna):
    """Lokasi tempat akun ini boleh menambah rak dari tablet (21 Des 2026).
    Karyawan: hanya saat stock opname, di lokasi tugas hitung sesi yang sedang ia kerjakan (bukan hitung biasa),
    supaya rak tidak ditambah seenaknya. Pemilik (superuser) dan super admin kasir: semua lokasi aktif."""
    from master.models import Lokasi
    if not getattr(pengguna, "is_authenticated", False):
        return []
    qs = Lokasi.objects.filter(aktif=True).order_by("urutan", "id")
    if pengguna.is_superuser:
        return list(qs)
    from pos import pengaturan
    from master.layanan.akun_karyawan import worker_dari_user
    wid = worker_dari_user(pengguna)
    if wid and wid in pengaturan.super_kasir():
        return list(qs)
    from master.layanan.sesi_opname import sesi_buka
    from master.models import Tiket
    sesi = sesi_buka()
    if sesi is None:
        return []
    ids = set()
    for t in Tiket.objects.filter(sesi=sesi, untuk=pengguna, jenis="hitung", status="terbuka"):
        if t.bisa_diisi:
            ids.add((t.saring or {}).get("lokasi"))
    return [l for l in qs if l.pk in ids]


def buat_oleh_pic(pengguna, lokasi, *, jenis, ruang_id=None, baris=1, kolom=1, nama="", kode=None):
    """jenis "rak" (baris x kolom kotak) atau "lantai" (satu posisi). Hanya PIC lokasi itu. Mengembalikan kode.

    kode = kode cadangan yang dipakai tablet (rak dibuat tanpa sinyal, 22 Des 2026). Dipakai kalau dicadangkan
    untuk akun ini atau masih bebas; kiriman ulang untuk kode yang sudah dibuat akun ini dijawab kode itu juga
    (tidak dobel). Kalau kode itu ternyata sudah dipakai rak lain / dicadangkan akun lain, rak dibuat dengan kode
    berikutnya; pemanggil membandingkan hasilnya supaya tablet memindahkan hitungan dan karyawan mengganti stiker."""
    from django.utils import timezone

    from master.models import KodeRakCadangan, Lokasi
    with transaction.atomic():
        lokasi = Lokasi.objects.select_for_update().get(pk=lokasi.pk)      # dua PIC menekan bersamaan: nomor tidak kembar
        if not lokasi.aktif or lokasi.pk not in {l.pk for l in lokasi_pic(pengguna)}:
            raise Tolak("Hanya PIC lokasi ini yang bisa menambah rak di sini.")
        if jenis not in ("rak", "lantai"):
            raise Tolak("Pilih rak atau posisi lantai.")
        huruf = "R" if jenis == "rak" else "L"
        cadangan, bentrok = None, False
        kode = re.sub(r"\s+", "", str(kode or "")).upper() or None
        if kode:
            cadangan = KodeRakCadangan.objects.filter(kode=kode).first()
            if cadangan is not None and cadangan.untuk_id == pengguna.pk and cadangan.dipakai is not None:
                return kode                      # sudah dibuat; jawaban pertama tidak sampai ke tablet
            if cadangan is not None and cadangan.untuk_id != pengguna.pk:
                cadangan, kode, bentrok = None, None, True      # cadangan akun lain: jangan dipakai
            elif (not re.fullmatch(rf"{re.escape(awalan_lokasi(lokasi))}-{huruf}\d+", kode)
                  or _kode_terpakai(lokasi, kode)):
                if cadangan is not None:
                    cadangan.delete()
                cadangan, kode, bentrok = None, None, True
        if not kode and not bentrok:
            # Tanpa kode (tablet lama / cadangan di tablet habis): pakai cadangan akun ini dulu supaya nomor tidak loncat.
            for c in sorted(KodeRakCadangan.objects.filter(untuk=pengguna, lokasi=lokasi, huruf=huruf, dipakai__isnull=True),
                            key=lambda c: int(re.sub(r"\D", "", c.kode.rsplit("-", 1)[-1]) or 0)):
                if not _kode_terpakai(lokasi, c.kode):
                    cadangan, kode = c, c.kode
                    break
        ruang = ruang_untuk(lokasi, ruang_id) if ruang_id else None
        nama = layanan.rapikan_teks(nama)[:100]
        # Rak baru dipegang PIC yang membuatnya (21 Des 2026). Pemilik/super admin yang mencoba: ikut ruangan/lokasi.
        from master.akun.akses import hak_pengguna
        pic = pengguna if (not pengguna.is_superuser and "pic" in hak_pengguna(pengguna)) else None
        kode = kode or _kode_berikut(lokasi, huruf)
        if jenis == "rak":
            ubah_ukuran(pengguna, induk=kode, baris=baris, kolom=kolom, nama=nama or f"Rak {kode.split('-', 1)[1]}",
                        tempat=lokasi, pic=pic)
            Rak.objects.filter(induk=kode).update(ruang=ruang, dari_pic=True)
        else:
            Rak.objects.create(kode=kode, nama=nama or f"Lantai {kode.split('-', 1)[1]}", tempat=lokasi, ruang=ruang,
                               jenis="lantai", dari_pic=True, pic=pic)
            layanan.catat(pengguna, aksi="tambah", objek="rak", kolom="rak", baru=f"Posisi lantai {kode} (PIC)")
        if cadangan is not None:
            cadangan.dipakai = timezone.now()
            cadangan.save(update_fields=["dipakai"])
    return kode
