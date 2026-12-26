"""Pembelian: PO -> barang datang -> ACC -> pembayaran.

Aturan yang dipegang:
- Stok, hutang, dan modal baru berubah saat ACC, tidak sebelumnya.
- Tidak ada penerimaan sebagian: kalau barang datang kurang, jumlahnya diubah
  ke yang datang dan wajib diberi catatan.
- Angka harga diketik seperti tertulis di faktur; pilihan PPN di faktur yang
  menentukan cara memisahkannya.
- Selama toko belum PKP, PPN yang dibayar ke supplier ikut menjadi modal.
- Ongkir dibagi ke tiap baris menurut nilainya dan ikut menjadi modal. Ongkir
  masuk hutang hanya kalau ditagih supplier di faktur yang sama.
- Stok dan modal hanya berubah untuk toko yang stoknya ada di kasir. Toko lain
  hanya dicatat hutangnya, sampai toko itu punya kasir sendiri.
- Retur hanya untuk pembelian yang sudah di-ACC: stok turun, hutang berkurang,
  dan modal rata dihitung mundur dengan modal pembelian itu.
"""
from datetime import date, datetime
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from pos.models import Item

from master.layanan import inti as layanan
from master.layanan.inti import Tolak, baca_angka, rapikan_teks
from master.layanan.satuan import baca_harga_qty, baca_qty, satuan_dari
from master.models import (
    MutasiStok,
    Pembayaran,
    Pembelian,
    PembelianBaris,
    Retur,
    ReturBaris,
    Supplier,
    TarifPPN,
    Toko,
    VarianInfo,
)


def baca_jenis_tagihan(nilai, nomor=""):
    """Jenis dasar tagihan (15 Des 2026). Tidak dipilih tapi nomor diisi = faktur; dua-duanya kosong = tidak diisi."""
    nilai = (nilai or "").strip()
    if nilai and nilai not in dict(Pembelian.JENIS_TAGIHAN):
        raise Tolak("Jenis tagihan tidak dikenal.")
    if nilai == "belum" and nomor:
        raise Tolak("Tagihan \"belum ada\" tapi nomornya diisi. Pilih jenisnya (faktur/nota/SO/kwitansi) atau kosongkan nomornya.")
    return nilai or ("faktur" if nomor else "")


def isi_nomor_so(pengguna, po, data):
    """Nomor SO / pesanan supplier (15 Des 2026): diisi di pesanan, form barang datang, data faktur, atau
    Ubah tagihan. Hanya kalau isiannya ada di form; dicatat di log kalau berubah."""
    if "nomor_so" not in data:
        return
    baru = rapikan_teks(data.get("nomor_so"))[:60]
    if baru != po.nomor_so:
        layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="nomor SO",
                      lama=po.nomor_so or "-", baru=baru or "-", catatan=po.nomor)
        po.nomor_so = baru
        if po.pk:
            Pembelian.objects.filter(pk=po.pk).update(nomor_so=baru)


def ubah_tagihan(pengguna, po, data):
    """Data tagihan sesudah ACC (15 Des 2026): jenis, nomor, SO, tanggal faktur, jatuh tempo, dan nomor surat jalan
    (yang tidak terikat kiriman) boleh dibetulkan kapan saja. Angka hutang, harga, dan PPN tidak berubah: tarif PPN
    sudah disimpan saat ACC, jadi tanggal faktur yang diubah tidak menghitung ulang apa pun."""
    if po.status != "diterima":
        raise Tolak("Sebelum ACC, isi data tagihan lewat formulir data faktur.")
    nomor = rapikan_teks(data.get("nomor_faktur"))[:60]
    jenis = baca_jenis_tagihan(data.get("jenis_tagihan"), nomor)
    tgl = baca_tanggal(data.get("tanggal_faktur"), label="Tanggal faktur") if "tanggal_faktur" in data else po.tanggal_faktur
    tempo = baca_tanggal(data.get("jatuh_tempo"), label="Jatuh tempo")
    dasar = tgl or po.tanggal_terima
    if tempo and dasar and tempo < dasar:
        raise Tolak("Jatuh tempo lebih awal dari tanggal faktur/datang.")
    sj = rapikan_teks(data.get("nomor_surat_jalan"))[:60] if "nomor_surat_jalan" in data and not po.kiriman_id else po.nomor_surat_jalan
    f = lambda d: d.isoformat() if d else "-"
    lama = (po.get_jenis_tagihan_display() if po.jenis_tagihan else "-", po.nomor_faktur or "-",
            f(po.tanggal_faktur), f(po.jatuh_tempo), po.nomor_surat_jalan or "-")
    po.jenis_tagihan, po.nomor_faktur, po.tanggal_faktur, po.jatuh_tempo, po.nomor_surat_jalan = jenis, nomor, tgl, tempo, sj
    po.save(update_fields=["jenis_tagihan", "nomor_faktur", "tanggal_faktur", "jatuh_tempo", "nomor_surat_jalan"])
    isi_nomor_so(pengguna, po, data)
    baru = (po.get_jenis_tagihan_display() if jenis else "-", nomor or "-", f(tgl), f(tempo), sj or "-")
    if lama != baru:
        layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="tagihan",
                      lama=" · ".join(lama), baru=" · ".join(baru), catatan=po.nomor)
    return po


def peringatan_lunasi():
    """{supplier_id: {"sisa", "sejak", "n"}} untuk supplier "lunasi dulu sebelum pesan lagi" yang masih berhutang."""
    hasil = {}
    for p in hutang_terbuka():
        if not p.supplier.lunasi_dulu:
            continue
        tgl = getattr(p, "tanggal_faktur", None) or getattr(p, "tanggal_terima", None)
        r = hasil.setdefault(p.supplier_id, {"sisa": 0, "sejak": tgl, "n": 0})
        r["sisa"] += p.sisa
        r["n"] += 1
        if tgl and (r["sejak"] is None or tgl < r["sejak"]):
            r["sejak"] = tgl
    return hasil


def baca_tanggal(nilai, *, wajib=False, label="Tanggal"):
    teks = str(nilai or "").strip()
    if not teks:
        if wajib:
            raise Tolak(f"{label} wajib diisi.")
        return None
    try:
        return datetime.strptime(teks, "%Y-%m-%d").date()
    except ValueError:
        raise Tolak(f"{label} tidak dikenali.") from None


def tarif_pada(tanggal):
    tarif = TarifPPN.objects.filter(mulai__lte=tanggal).order_by("-mulai").first()
    return tarif.persen if tarif else None


def pisah_pajak(jumlah, mode, persen):
    """(dpp, ppn) untuk satu baris. `jumlah` = harga x qty seperti di faktur."""
    if mode == "tanpa" or not persen:
        return jumlah, 0
    r = Decimal(persen) / Decimal(100)
    if mode == "termasuk":
        dpp = int((Decimal(jumlah) / (1 + r)).quantize(Decimal("1")))
        return dpp, jumlah - dpp
    ppn = int((Decimal(jumlah) * r).quantize(Decimal("1")))
    return jumlah, ppn


def pisah_pajak_total(jumlah, mode, persen):
    """(dpp, ppn) untuk total satu faktur; `jumlah` boleh berkoma, dibulatkan sekali di sini (3 Des 2026)."""
    from decimal import ROUND_HALF_UP
    satu = Decimal("1")
    jumlah = Decimal(jumlah)
    total = int(jumlah.quantize(satu, ROUND_HALF_UP))
    if mode == "tanpa" or not persen:
        return total, 0
    r = Decimal(persen) / Decimal(100)
    if mode == "termasuk":
        dpp = int((jumlah / (1 + r)).quantize(satu, ROUND_HALF_UP))
        return dpp, total - dpp
    return total, int((jumlah * r).quantize(satu, ROUND_HALF_UP))


def baca_desimal(teks, label="Angka"):
    """Angka gaya Indonesia: titik = ribuan, koma = desimal ("331.455,2" -> 331455.2). Kosong -> None."""
    t = str(teks if teks is not None else "").strip().replace(" ", "").replace("Rp", "").replace("%", "")
    if not t:
        return None
    try:
        return Decimal(t.replace(".", "").replace(",", "."))
    except Exception:
        raise Tolak(f"{label} tidak terbaca: {teks}")


def baca_diskon(teks):
    """Diskon bertingkat: "53+5", "52,65", "53 5" -> [53, 5] (persen)."""
    import re
    hasil = []
    for x in re.split(r"[+;/\s]+", str(teks or "").replace("%", "").strip()):
        if not x:
            continue
        d = baca_desimal(x, "Diskon")
        if d < 0 or d >= 100:
            raise Tolak("Diskon harus antara 0 dan 100%.")
        hasil.append(d)
    return hasil


def harga_bersih(teks, x, nama):
    """Harga beli per satuan dari isian pesanan (boleh koma) -> (harga bulat per kelipatan, harga_tepat/None, ketikan)."""
    from decimal import ROUND_HALF_UP
    h = baca_desimal(teks, f"{nama}: harga beli")
    if h is None or h < 0:
        raise Tolak(f"{nama}: harga beli belum benar.")
    k = satuan_dari(x)[1] or 1
    per_kel = (h / k).quantize(Decimal("0.00000001"), ROUND_HALF_UP)
    bulat = int(per_kel.quantize(Decimal("1"), ROUND_HALF_UP))
    return bulat, (None if per_kel == bulat else per_kel), h.quantize(Decimal("0.0001"), ROUND_HALF_UP)


def _isi_harga_faktur(b, data):
    return isi_harga(b, data.get(f"harga_{b.id}"), data.get(f"diskon_{b.id}"))


def isi_harga(b, harga, diskon):
    """Harga satuan di faktur (boleh koma) + diskon bertingkat -> harga bersih tanpa pembulatan, diisi ke baris `b`
    (belum disimpan). Mengembalikan nama kolom yang diisi."""
    from decimal import ROUND_HALF_UP
    nama = f"{b.item_name} {'' if b.variant == 'N/A' else b.variant}".strip()
    h = baca_desimal(harga, f"{nama}: harga")
    if h is None:
        raise Tolak(f"{nama}: harga wajib diisi.")
    if h < 0:
        raise Tolak(f"{nama}: harga tidak boleh minus.")
    diskon = rapikan_teks(diskon)[:40]
    bersih = h
    for d in baca_diskon(diskon):
        bersih = bersih * (1 - d / 100)
    k = satuan_dari(b)[1] or 1
    per_kel = (bersih / k).quantize(Decimal("0.00000001"), ROUND_HALF_UP)
    b.harga_faktur = h.quantize(Decimal("0.0001"), ROUND_HALF_UP)
    b.diskon = diskon
    b.harga = int(per_kel.quantize(Decimal("1"), ROUND_HALF_UP))
    b.harga_tepat = None if per_kel == b.harga else per_kel
    return ["harga", "harga_faktur", "diskon", "harga_tepat"]


def hitung(po, *, tarif=None, toko_pkp=None, daftar=None):
    """Hitung baris dan total PO tanpa menyimpan. Dipakai untuk pratinjau dan ACC.
    `daftar`: baris pengganti yang belum disimpan (koreksi sesudah ACC); bawaan = baris PO di database."""
    tanggal = po.tanggal_faktur or po.tanggal_terima or po.tanggal_pesan
    if tarif is None:
        tarif = po.tarif_ppn if po.status == "diterima" else (tarif_pada(tanggal) or Decimal(0))
    if toko_pkp is None:
        toko_pkp = po.toko_pkp if po.status == "diterima" else _toko(po).pkp_pada(tanggal)
    baris = []
    total_dpp = total_ppn = 0
    # 3 Des 2026: harga boleh berkoma (diskon %), jadi nilai baris tidak dibulatkan. Faktur dibulatkan sekali
    # di total (DPP & PPN), lalu dibagi kembali ke baris sebanding nilainya supaya jumlah baris = total faktur.
    for b in (po.baris.select_related("varian") if daftar is None else daftar):
        qty = b.jumlah_terima if b.jumlah_terima is not None else b.jumlah_pesan
        harga = b.harga_tepat if b.harga_tepat is not None else Decimal(b.harga)
        baris.append({"objek": b, "qty": qty, "kotor": harga * qty, "dpp": 0, "ppn": 0, "pembulatan": 0,
                      "ongkir": 0, "bongkar": 0,
                      "berubah": b.jumlah_terima is not None and b.jumlah_terima != b.jumlah_pesan})
    total_dpp, total_ppn = pisah_pajak_total(sum((h["kotor"] for h in baris), Decimal(0)), po.mode_ppn, tarif)
    ongkir_hutang = (po.ongkir or 0) if po.ongkir_ke_supplier else 0
    pembulatan = 0
    if po.total_faktur is not None and baris:
        # Total akhir di faktur dipakai apa adanya (pembulatan cara supplier); selisihnya masuk DPP / modal.
        pembulatan = po.total_faktur - ongkir_hutang - total_dpp - total_ppn
        total_dpp += pembulatan
    bobot = [h["kotor"] for h in baris]
    _bagi(baris, total_dpp, bobot, "dpp")
    _bagi(baris, total_ppn, bobot, "ppn")
    for h in baris:
        h["jumlah"] = h["dpp"] + h["ppn"]
        # PKP boleh mengkreditkan PPN berfaktur, jadi PPN bukan modal. Belum PKP: PPN ikut modal.
        h["dasar_modal"] = h["dpp"] if toko_pkp else h["dpp"] + h["ppn"]
    kurang_berat = _bagi_biaya(baris, po)
    for h in baris:
        kirim = h["ongkir"] + h["bongkar"]
        h["kirim"] = kirim
        h["modal_satuan"] = int(round((h["dasar_modal"] + kirim) / h["qty"])) if h["qty"] > 0 else 0
        h["modal_barang"] = int(round(h["dasar_modal"] / h["qty"])) if h["qty"] > 0 else 0
        h["kirim_satuan"] = h["modal_satuan"] - h["modal_barang"]
    return {"baris": baris, "total_dpp": total_dpp, "total_ppn": total_ppn, "ongkir": po.ongkir or 0,
            "pembulatan": pembulatan, "total_hitung": total_dpp - pembulatan + total_ppn + ongkir_hutang,
            "bongkar": po.bongkar or 0, "kurang_berat": kurang_berat,
            "ongkir_kiriman": po.ongkir_kiriman or 0, "bongkar_kiriman": po.bongkar_kiriman or 0,
            "ongkir_hutang": ongkir_hutang, "total": total_dpp + total_ppn + ongkir_hutang,
            "tarif": tarif, "toko_pkp": toko_pkp}


def _bobot(h, cara):
    """Dasar pembagian satu baris. Jumlah dihitung per satuan jual (fiber 12,5 m = 12,5), bukan per kelipatan."""
    b = h["objek"]
    k = satuan_dari(b)[1] or 1
    jumlah = Decimal(h["qty"]) / k
    if cara == "berat":
        return jumlah * b.berat if b.berat else Decimal(0)
    if cara == "rata":
        return jumlah
    if cara == "manual":
        return Decimal(b.ongkir_isi or 0)
    return Decimal(h["dasar_modal"])


def _bagi(kena, total, bobot, kunci):
    """Bagi `total` sebanding bobot. Sisa pembulatan masuk baris terakhir yang berbobot."""
    berbobot = [(h, w) for h, w in zip(kena, bobot) if w > 0]
    if not total or not berbobot:
        return
    dasar = sum(w for _, w in berbobot)
    terpakai = 0
    for h, w in berbobot[:-1]:
        h[kunci] = int(round(Decimal(total) * w / dasar))
        terpakai += h[kunci]
    berbobot[-1][0][kunci] = total - terpakai


def _bagi_biaya(baris, po):
    """Bagi ongkir dan bongkar ke baris yang datang menurut cara pilihan (24 Nov 2026).

    nilai: sebanding nilai barang (cara lama). berat: berat kg per satuan x jumlah. rata: per jumlah barang.
    manual: ongkir per baris diisi sendiri (total ongkir = jumlahnya); bongkar dibagi sebanding ongkir itu.
    Baris tanpa bobot (mis. berat belum diisi) tidak kebagian; dikembalikan supaya bisa diperingatkan.
    Kalau tidak ada satu pun bobot, kembali ke cara nilai supaya ongkir tidak hilang dari modal.
    """
    kena = [h for h in baris if h["qty"] > 0]
    if not kena:
        return []
    cara = po.cara_bagi or "nilai"
    bobot = [_bobot(h, cara) for h in kena]
    kurang = [h["objek"] for h, w in zip(kena, bobot) if w <= 0] if cara == "berat" else []
    if cara == "manual":
        for h in kena:
            h["ongkir"] = int(h["objek"].ongkir_isi or 0)
    if not any(w > 0 for w in bobot):
        bobot = [_bobot(h, "nilai") for h in kena]
        if not any(w > 0 for w in bobot):
            bobot = [Decimal(h["qty"]) for h in kena]
    if cara != "manual":
        _bagi(kena, po.ongkir or 0, bobot, "ongkir")
    _bagi(kena, po.bongkar or 0, bobot, "bongkar")
    # Bagian faktur ini dari ongkir/bongkar surat jalan (13 Des 2026): dibagi ke barang dengan bobot yang sama.
    # Cara manual tanpa isian ongkir per barang: pakai nilai barang supaya bagian kiriman tidak hilang.
    bobot_k = bobot if any(w > 0 for w in bobot) else [Decimal(h["qty"]) for h in kena]
    if cara == "manual" and not any(Decimal(h["objek"].ongkir_isi or 0) > 0 for h in kena):
        bobot_k = [_bobot(h, "nilai") or Decimal(h["qty"]) for h in kena]
    for kunci in ("ongkir", "bongkar"):
        total = getattr(po, f"{kunci}_kiriman", 0) or 0
        if total:
            for h in kena:
                h["_k"] = 0
            _bagi(kena, total, bobot_k, "_k")
            for h in kena:
                h[kunci] += h.pop("_k", 0)
    return kurang


def _isi_biaya(po, data):
    """Baca isian ongkir, bongkar, cara bagi, surat jalan, dan berat / ongkir per baris dari form faktur."""
    def angka(nama):
        n = baca_angka(data.get(nama), boleh_kosong=True) or 0
        if n < 0:
            raise Tolak("Ongkir dan bongkar tidak boleh minus.")
        return n
    cara = data.get("cara_bagi") or "nilai"
    if cara not in dict(Pembelian.CARA_BAGI):
        raise Tolak("Pilih cara membagi ongkir.")
    total_manual = 0
    for b in po.baris.all():
        ubah = []
        if f"berat_{b.id}" in data:
            teks = (data.get(f"berat_{b.id}") or "").strip().replace(",", ".")
            try:
                berat = Decimal(teks) if teks else None
            except Exception:
                raise Tolak(f"Berat {b.item_name} tidak terbaca.") from None
            if berat is not None and berat < 0:
                raise Tolak(f"Berat {b.item_name} tidak boleh minus.")
            b.berat = berat
            ubah.append("berat")
        if f"ongkir_{b.id}" in data:
            b.ongkir_isi = baca_angka(data.get(f"ongkir_{b.id}"), boleh_kosong=True)
            if b.ongkir_isi is not None and b.ongkir_isi < 0:
                raise Tolak("Ongkir tidak boleh minus.")
            ubah.append("ongkir_isi")
        if ubah:
            b.save(update_fields=ubah)
        total_manual += b.ongkir_isi or 0
    po.cara_bagi = cara
    lama = po.ongkir
    po.ongkir = total_manual if cara == "manual" else angka("ongkir")
    if po.ongkir != lama:
        po.ongkir_ket = ""
    po.bongkar = angka("bongkar")
    po.ongkir_ke_supplier = data.get("ongkir_tagihan") != "terpisah"
    if not po.kiriman_id:   # nomor surat jalan & ekspedisi faktur di dalam kiriman ikut kirimannya
        po.nomor_surat_jalan = rapikan_teks(data.get("nomor_surat_jalan"))[:60]
        if "ekspedisi" in data:
            po.ekspedisi = rapikan_teks(data.get("ekspedisi"))[:100]
        if "pengirim" in data:
            po.pengirim = baca_pengirim(data.get("pengirim"))
    if "total_faktur" in data:
        t = baca_angka(data.get("total_faktur"), boleh_kosong=True)
        if t is not None and t <= 0:
            raise Tolak("Total akhir di faktur harus lebih dari nol, atau kosongkan.")
        po.total_faktur = t


def _nomor_baru(tanggal):
    awalan = f"PO-{tanggal:%y%m}-"
    terakhir = Pembelian.objects.filter(nomor__startswith=awalan).order_by("-nomor").values_list("nomor", flat=True).first()
    urut = int(terakhir.rsplit("-", 1)[1]) + 1 if terakhir else 1
    return f"{awalan}{urut:04d}"


def baca_pengirim(nilai):
    nilai = str(nilai or "")
    if nilai and nilai not in dict(Pembelian.PENGIRIM):
        raise Tolak("Pilih siapa yang mengantar barang.")
    return nilai


def teks_pengirim(x):
    """"Diantar PT X" / "Ekspedisi JNE" / "Sopir Pak Udin" untuk tampilan (Pembelian atau Kiriman)."""
    nama = x.ekspedisi
    if x.pengirim == "supplier":
        sup = getattr(x, "supplier", None)
        return "Diantar " + (nama or (sup.nama if sup else "supplier"))
    if x.pengirim == "ekspedisi":
        return "Ekspedisi " + nama if nama else "Ekspedisi"
    if x.pengirim == "sopir":
        return "Sopir " + nama if nama else "Sopir panggilan"
    return nama


def daftar_ekspedisi():
    """Nama ekspedisi yang pernah dipakai, untuk pilihan cepat (yang terakhir dipakai dulu)."""
    from master.models import Kiriman
    nama = list(Pembelian.objects.exclude(ekspedisi="").order_by("-id").values_list("ekspedisi", flat=True)[:300])
    nama += list(Kiriman.objects.exclude(ekspedisi="").order_by("-id").values_list("ekspedisi", flat=True)[:300])
    hasil, lihat = [], set()
    for n in nama:
        if n.lower() not in lihat:
            lihat.add(n.lower()); hasil.append(n)
    return hasil[:60]


def beli_terakhir(info, kecuali=None):
    """Patokan harga beli (13 Des 2026): {"harga", "tanggal", "supplier"} dari PO diterima terakhir untuk barang ini.

    Tanpa pembelian sama sekali: modal di kasir (tanpa tanggal/supplier). `kecuali` = PO yang sedang diisi.
    """
    qs = PembelianBaris.objects.filter(varian=info, pembelian__status="diterima").select_related("pembelian__supplier")
    if kecuali is not None:
        qs = qs.exclude(pembelian=kecuali)
    b = qs.order_by("-pembelian__acc_waktu", "-id").first()
    if b:
        p = b.pembelian
        return {"harga": b.harga, "tanggal": p.tanggal_faktur or p.tanggal_terima or p.tanggal_pesan, "supplier": p.supplier.nama}
    modal = Item.objects.filter(item_name=info.item_name, variant=info.variant).values_list("cost_amount", flat=True).first()
    return {"harga": modal, "tanggal": None, "supplier": ""} if modal else None


def ket_beli_terakhir(info, k=1, kecuali=None):
    """Teks kecil di bawah isian harga beli: "terakhir 12.500 · 3 Des · PT Maju" (per satuan isian)."""
    t = beli_terakhir(info, kecuali=kecuali)
    if not t or not t["harga"]:
        return ""
    harga = t["harga"] * (k if k > 1 else 1)
    bagian = ["terakhir " + f"{harga:,}".replace(",", ".")]
    if t["tanggal"]:
        bagian.append(f"{t['tanggal'].day} {BULAN_PENDEK[t['tanggal'].month - 1]} {t['tanggal']:%y}")
    if t["supplier"]:
        bagian.append(t["supplier"])
    elif not t["tanggal"]:
        bagian.append("modal di kasir")
    return " · ".join(bagian)


BULAN_PENDEK = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]


def harga_beli_terakhir(info):
    b = (PembelianBaris.objects.filter(varian=info, pembelian__status="diterima")
         .order_by("-pembelian__acc_waktu").first())
    if b:
        return b.harga
    return Item.objects.filter(item_name=info.item_name, variant=info.variant).values_list("cost_amount", flat=True).first()


def _toko(po):
    return po.toko or Toko.objects.filter(stok_di_kasir=True).first() or Toko.objects.first()


def _isi_lokasi(po, b, data):
    """Lokasi tujuan per baris dari formulir: lokasi_<id baris>, atau lokasi_semua. Kosong = Toko."""
    if not stok_ikut(po):
        return
    from master.layanan.lokasi import baca
    nilai = data.get(f"lokasi_{b.id}")
    if nilai in (None, ""):
        nilai = data.get("lokasi_semua")
    lokasi = baca(nilai)
    b.lokasi = lokasi if lokasi.jenis == "gudang" else None
    # Sebagian ke tempat lain (25 Nov 2026): jumlah2_<id> + lokasi2_<id>. Kosong = semua di satu tempat.
    teks = (data.get(f"jumlah2_{b.id}") or "").strip()
    if teks:
        b.jumlah_lokasi2 = baca_qty(teks, b, nama=b.item_name)
        lok2 = baca(data.get(f"lokasi2_{b.id}"))
        b.lokasi2 = lok2 if lok2.jenis == "gudang" else None
        if b.jumlah_lokasi2 <= 0:
            b.jumlah_lokasi2 = b.lokasi2 = None
        elif b.lokasi2_id == b.lokasi_id:
            raise Tolak(f"{b.item_name}: tempat kedua sama dengan tempat pertama.")
    else:
        b.jumlah_lokasi2 = b.lokasi2 = None
    # Sebagian untuk toko lain (19 Des 2026): jumlah_tl_<id> + toko_lain_<id>. Langsung dipisah saat datang,
    # tidak masuk stok toko ini; faktur dan hutang tetap utuh di PO ini.
    b.jumlah_toko_lain = b.toko_lain = None
    teks = (data.get(f"jumlah_tl_{b.id}") or "").strip()
    if teks:
        n = baca_qty(teks, b, nama=b.item_name)
        if n > 0:
            tid = str(data.get(f"toko_lain_{b.id}") or "")
            sendiri = _toko(po)
            t = Toko.objects.filter(pk=tid, aktif=True).exclude(pk=sendiri.pk if sendiri else None).first() if tid.isdigit() else None
            if t is None:
                raise Tolak(f"{b.item_name}: pilih toko tujuan bagian toko lain.")
            if n > (b.jumlah_terima or 0):
                raise Tolak(f"{b.item_name}: bagian untuk {t.nama} ({n}) lebih banyak dari yang datang.")
            b.jumlah_toko_lain, b.toko_lain = n, t
    b.save(update_fields=["lokasi", "lokasi2", "jumlah_lokasi2", "jumlah_toko_lain", "toko_lain"])


def stok_ikut(po):
    """Apakah PO ini mengubah stok dan modal (hanya toko yang stoknya ada di kasir)."""
    t = _toko(po)
    return bool(t and t.stok_di_kasir)


def buat(pengguna, *, supplier_id, tanggal_pesan, catatan="", toko=None):
    from master.layanan import toko as svc_toko
    supplier = Supplier.objects.filter(pk=supplier_id, aktif=True).first()
    if supplier is None:
        raise Tolak("Pilih supplier.")
    toko = toko if isinstance(toko, Toko) else svc_toko.ambil(toko)
    tanggal = baca_tanggal(tanggal_pesan, wajib=True, label="Tanggal pesan")
    # Penerima ditentukan dari barangnya (PIC rak terbanyak), dihitung ulang tiap baris berubah.
    with transaction.atomic():
        po = Pembelian.objects.create(
            nomor=_nomor_baru(tanggal), toko=toko, supplier=supplier, tanggal_pesan=tanggal,
            catatan=rapikan_teks(catatan), dibuat_oleh=pengguna.username,
            mode_ppn="termasuk" if supplier.pkp else "tanpa",
        )
        layanan.catat(pengguna, aksi="tambah", sumber="pembelian", objek="pembelian", kolom="pembelian",
                      baru=f"{po.nomor} - {supplier.nama}")
    return po


def penerima_boleh():
    """PIC gudang: akun yang bisa memegang lokasi/rak, punya tim, dan ditugaskan menerima barang.

    Sejak 12 Nov 2026 hanya yang dicentang **PIC gudang** di Karyawan & hak akses (sebelumnya semua akun
    aplikasi gudang, sehingga daftar PIC berisi semua orang).
    """
    from django.contrib.auth import get_user_model

    from master.akun.akses import hak_pengguna
    return [u for u in get_user_model().objects.filter(is_active=True, is_superuser=False).order_by("first_name", "username")
            if "pic" in hak_pengguna(u)]


def _pic_baris(po):
    """[(baris, id PIC efektif rak barangnya, id lokasi rak)]; PIC None = barang tanpa rak / rak tanpa PIC."""
    hasil = []
    for b in po.baris.select_related("varian__rak__tempat", "varian__rak__ruang"):
        rak = b.varian.rak if b.varian_id else None
        hasil.append((b, rak.pic_efektif_id if rak else None, rak.tempat_id if rak else None))
    return hasil


def usulan_penerima(po):
    """(PIC, lokasi) yang paling banyak barangnya di PO ini. Hanya PIC yang memakai aplikasi gudang."""
    from collections import Counter
    boleh = {u.pk: u for u in penerima_boleh()}
    baris = [(pic, lok) for _, pic, lok in _pic_baris(po) if pic in boleh]
    if not baris:
        return None, None
    hitung_pic = Counter(pic for pic, _ in baris)
    urutan = {pic: i for i, (pic, _) in reversed(list(enumerate(baris)))}
    pic = max(hitung_pic, key=lambda x: (hitung_pic[x], -urutan[x]))
    lokasi = Counter(lok for p, lok in baris if p == pic and lok).most_common(1)
    return boleh[pic], (lokasi[0][0] if lokasi else None)


def penerima_otomatis(po):
    """Dipanggil setiap baris PO berubah: penerima ikut barang, kecuali sudah diatur tangan."""
    if po.penerima_manual or po.status != "dibuat":
        return po
    u, lokasi_id = usulan_penerima(po)
    if (po.penerima_id, po.lokasi_id) != ((u.pk if u else None), lokasi_id):
        po.penerima, po.lokasi_id = u, lokasi_id
        po.save(update_fields=["penerima", "lokasi"])
    return po


def atur_penerima(pengguna, po, *, penerima):
    """Pemilik mengatur penerima PO. "otomatis" = ikut barang; "" = belum ditugaskan (tidak tampil di gudang)."""
    _harus(po, "dibuat")
    lama = _nama(po.penerima)
    if penerima == "otomatis":
        po.penerima_manual = False
        po.save(update_fields=["penerima_manual"])
        penerima_otomatis(po)
    else:
        boleh = {u.pk: u for u in penerima_boleh()}
        u = boleh.get(int(penerima)) if str(penerima or "").isdigit() else None
        if str(penerima or "").isdigit() and u is None:
            raise Tolak("Penerima harus karyawan yang memakai aplikasi gudang.")
        po.penerima, po.penerima_manual = u, True
        po.save(update_fields=["penerima", "penerima_manual"])
    layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="penerima", lama=lama,
                  baru=_nama(po.penerima) + ("" if po.penerima_manual else " (otomatis)"), catatan=po.nomor)
    return po


def rincian_pic(po):
    """Untuk tombol Pecah per PIC: [{pic, n}] urut terbanyak. pic None = tanpa PIC."""
    from collections import Counter
    boleh = {u.pk: u for u in penerima_boleh()}
    n = Counter((pic if pic in boleh else None) for _, pic, _ in _pic_baris(po))
    return [{"pic": boleh.get(pic), "n": jumlah} for pic, jumlah in n.most_common()]


def pecah_per_pic(pengguna, po):
    """Satu PO berisi barang beberapa PIC (supplier banyak kategori) -> satu PO per PIC.

    Supplier, toko, tanggal, dan harga sama; hutang tetap ke supplier yang sama (per PO). PO asal
    menyimpan kelompok terbanyak (dan barang tanpa PIC).
    """
    _harus(po, "dibuat")
    boleh = {u.pk: u for u in penerima_boleh()}
    kelompok = {}
    for b, pic, lok in _pic_baris(po):
        kelompok.setdefault(pic if pic in boleh else None, []).append((b, lok))
    ber_pic = sorted((k for k in kelompok if k is not None), key=lambda k: -len(kelompok[k]))
    if len(ber_pic) < 2:
        raise Tolak("Barang PO ini sudah satu PIC, tidak perlu dipecah.")
    baru = []
    with transaction.atomic():
        for pic in ber_pic[1:]:
            from collections import Counter
            lok = Counter(l for _, l in kelompok[pic] if l).most_common(1)
            p2 = Pembelian.objects.create(
                nomor=_nomor_baru(po.tanggal_pesan), toko=po.toko, supplier=po.supplier, tanggal_pesan=po.tanggal_pesan,
                catatan=f"Pecahan dari {po.nomor}" + (f". {po.catatan}" if po.catatan else ""),
                dibuat_oleh=pengguna.username, mode_ppn=po.mode_ppn, penerima=boleh[pic], penerima_manual=True,
                nomor_so=po.nomor_so,
                lokasi_id=lok[0][0] if lok else None)
            PembelianBaris.objects.filter(pk__in=[b.pk for b, _ in kelompok[pic]]).update(pembelian=p2)
            baru.append(p2)
        po.penerima_manual = False
        po.save(update_fields=["penerima_manual"])
        penerima_otomatis(po)
        layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="pecah", lama=po.nomor,
                      baru=", ".join(f"{p.nomor} ({_nama(p.penerima)})" for p in baru))
    return baru


def akan_datang(user, toko):
    """PO milik PIC lain yang berisi barang area akun ini: [{po, barang}]. Tanpa supplier dan harga."""
    hasil = []
    pesanan = (Pembelian.objects.filter(status="dibuat", toko=toko).exclude(penerima=None).exclude(penerima=user)
               .order_by("tanggal_pesan", "id"))
    for po in pesanan:
        barang = [b for b, pic, _ in _pic_baris(po) if pic == user.pk]
        if barang:
            hasil.append({"po": po, "penerima": _nama(po.penerima), "barang": barang})
    return hasil


def _nama(u):
    return (u.first_name or u.username) if u else "belum ditugaskan"


def _harus(po, *status):
    if po.status not in status:
        raise Tolak(f"Tidak bisa dilakukan saat status {po.get_status_display()}.")


def harga_jual_baris(po):
    """{id baris: {"jual", "floor", "kunci"}} harga jual & floor sekarang (per kelipatan) untuk tabel PO.
    kunci = floor barang titipan (dihitung dari diskon maks pemilik, tidak diisi manual)."""
    from master.layanan import titipan
    baris = list(po.baris.select_related("varian"))
    harga = {(i["item_name"], i["variant"]): i for i in Item.objects.filter(
        item_name__in={b.item_name for b in baris}).values("item_name", "variant", "max_price", "min_price")}
    hasil = {}
    for b in baris:
        h = harga.get((b.item_name, b.variant)) or {}
        hasil[b.id] = {"jual": h.get("max_price"), "floor": h.get("min_price"), "kunci": titipan.floor_dikunci(b.varian)}
    return hasil


def _ubah_jual(pengguna, info, teks, *, hak, po, floor=None):
    """Harga jual & floor baru dari isian PO, langsung berlaku di kasir (keputusan pemilik 3 Des 2026).
    Kosong atau sama dengan sekarang = tidak diubah. Butuh hak ubah_harga.
    Mengembalikan 1 kalau ada yang berubah, 0 kalau tidak."""
    from master.layanan import titipan
    if pengguna is None:
        return 0
    jual = baca_harga_qty(teks, info, boleh_kosong=True)
    kunci = titipan.floor_dikunci(info)
    fl = None if kunci else baca_harga_qty(floor, info, boleh_kosong=True)
    if (jual is not None and jual < 0) or (fl is not None and fl < 0):
        raise Tolak(f"{info.item_name}: harga tidak boleh minus.")
    sekarang = Item.objects.filter(item_name=info.item_name, variant=info.variant).values("max_price", "min_price").first()
    if sekarang is None:
        return 0
    if jual == sekarang["max_price"]:
        jual = None
    if fl == sekarang["min_price"]:
        fl = None
    if jual is None and fl is None:
        return 0
    akhir_jual = jual if jual is not None else sekarang["max_price"]
    akhir_floor = fl if fl is not None else sekarang["min_price"]
    if not kunci and akhir_jual and akhir_floor and akhir_floor > akhir_jual:
        nama = f"{info.item_name} {'' if info.variant == 'N/A' else info.variant}".strip()
        raise Tolak(f"{nama}: floor lebih tinggi dari harga jual.")
    catatan = f"harga dari {po.nomor}"
    berubah = False
    if jual is not None:
        berubah |= layanan.ubah_varian(pengguna, info, "max_price", jual, hak=hak, catatan=catatan)[1]
    if fl is not None:
        berubah |= layanan.ubah_varian(pengguna, info, "min_price", fl, hak=hak, catatan=catatan)[1]
    return int(berubah)


def tambah_baris(po, *, varian_id, jumlah, harga, jual=None, floor=None, pengguna=None, hak=frozenset()):
    _harus(po, "dibuat")
    info = VarianInfo.objects.filter(pk=varian_id).first()
    if info is None:
        raise Tolak("Pilih barang dari hasil pencarian.")
    qty = baca_qty(jumlah, info)
    if qty <= 0:
        raise Tolak("Jumlah harus lebih dari nol.")
    if po.baris.filter(varian=info).exists():
        raise Tolak("Barang itu sudah ada di PO ini. Ubah jumlahnya di tabel.")
    baris = PembelianBaris.objects.create(
        pembelian=po, varian=info, item_name=info.item_name, variant=info.variant,
        jumlah_pesan=qty, harga=baca_harga_qty(harga, info),
    )
    _ubah_jual(pengguna, info, jual, floor=floor, hak=hak, po=po)
    penerima_otomatis(po)
    return baris


def simpan_pesanan(pengguna, po, data, berkas=(), *, hak=frozenset(), toko=None):
    """Simpan seluruh isi halaman pesanan (3 Des 2026): kepala + semua baris + foto sekaligus.

    po None = pesanan baru (PO baru dibuat di sini, jadi tidak ada draf kosong).
    data["baris_json"] = [{varian_id, qty, harga, jual, floor}] dalam teks seperti yang diketik.
    Baris yang tidak ada lagi di daftar dihapus. Harga jual/floor langsung berlaku (lihat _ubah_jual).
    """
    import json
    try:
        daftar = json.loads(data.get("baris_json") or "[]")
        assert isinstance(daftar, list)
    except (ValueError, AssertionError):
        raise Tolak("Data barang tidak terbaca. Muat ulang halaman.")
    if not daftar:
        raise Tolak("Tambahkan minimal satu barang.")
    with transaction.atomic():
        if po is None:
            po = buat(pengguna, supplier_id=data.get("supplier"), tanggal_pesan=data.get("tanggal_pesan"),
                      catatan=data.get("catatan"), toko=toko)
        else:
            _harus(po, "dibuat")
            _ubah_kepala(pengguna, po, data)
        isi_nomor_so(pengguna, po, data)
        ada = {b.varian_id: b for b in po.baris.all()}
        info_semua = {v.id: v for v in VarianInfo.objects.filter(
            pk__in=[int(r.get("varian_id")) for r in daftar if str(r.get("varian_id") or "").isdigit()])}
        dilihat = set()
        for r in daftar:
            info = info_semua.get(int(r["varian_id"])) if str(r.get("varian_id") or "").isdigit() else None
            if info is None:
                raise Tolak("Ada barang yang sudah tidak ada. Hapus barisnya lalu cari lagi.")
            nama = f"{info.item_name} {'' if info.variant == 'N/A' else info.variant}".strip()
            if info.id in dilihat:
                raise Tolak(f"{nama} ada dua kali. Gabungkan jumlahnya di satu baris.")
            dilihat.add(info.id)
            qty = baca_qty(r.get("qty"), info, nama=nama)
            if qty <= 0:
                raise Tolak(f"{nama}: jumlah harus lebih dari nol.")
            harga, tepat, ketik = harga_bersih(r.get("harga"), info, nama)
            b = ada.get(info.id)
            if b is None:
                PembelianBaris.objects.create(pembelian=po, varian=info, item_name=info.item_name,
                                              variant=info.variant, jumlah_pesan=qty, harga=harga, harga_tepat=tepat,
                                              harga_faktur=ketik if tepat is not None else None)
            else:
                ubah = []
                if b.jumlah_pesan != qty:
                    b.jumlah_pesan = qty
                    ubah.append("jumlah_pesan")
                lama = b.harga_tepat if b.harga_tepat is not None else Decimal(b.harga)
                # Harga yang tidak diubah dibiarkan (diskon dari kiriman sebelumnya tetap tersimpan).
                if lama != (tepat if tepat is not None else Decimal(harga)):
                    b.harga, b.harga_tepat, b.diskon = harga, tepat, ""
                    b.harga_faktur = ketik if tepat is not None else None
                    ubah += ["harga", "harga_tepat", "diskon", "harga_faktur"]
                if ubah:
                    b.save(update_fields=ubah)
            _ubah_jual(pengguna, info, r.get("jual"), floor=r.get("floor"), hak=hak, po=po)
        for vid, b in ada.items():
            if vid not in dilihat:
                b.delete()
        penerima = data.get("penerima")
        if penerima is not None:
            sekarang = "otomatis" if not po.penerima_manual else str(po.penerima_id or "")
            if penerima != sekarang:
                atur_penerima(pengguna, po, penerima=penerima)
        penerima_otomatis(po)
        tambah_foto(pengguna, po, berkas)
    return po


def _ubah_kepala(pengguna, po, data):
    """Supplier, tanggal pesan, dan catatan PO yang belum datang."""
    ubah = []
    sid = data.get("supplier")
    if sid is not None and str(sid) != str(po.supplier_id):
        s = Supplier.objects.filter(pk=sid, aktif=True).first() if str(sid).isdigit() else None
        if s is None:
            raise Tolak("Pilih supplier.")
        layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="supplier",
                      lama=po.supplier.nama, baru=s.nama, catatan=po.nomor)
        po.supplier, po.mode_ppn = s, ("termasuk" if s.pkp else "tanpa")
        ubah += ["supplier", "mode_ppn"]
    if data.get("tanggal_pesan") is not None:
        t = baca_tanggal(data.get("tanggal_pesan"), wajib=True, label="Tanggal pesan")
        if t != po.tanggal_pesan:
            po.tanggal_pesan = t
            ubah.append("tanggal_pesan")
    if data.get("catatan") is not None and rapikan_teks(data.get("catatan")) != po.catatan:
        po.catatan = rapikan_teks(data.get("catatan"))
        ubah.append("catatan")
    if ubah:
        po.save(update_fields=ubah)


def simpan_baris(po, data, *, pengguna=None, hak=frozenset()):
    """Simpan jumlah pesan dan harga semua baris dari form (qty_<id>, harga_<id>).
    jual_<id> / floor_<id> (kalau ada) = harga jual / floor baru, langsung berlaku.
    Mengembalikan jumlah barang yang harganya berubah."""
    _harus(po, "dibuat")
    ganti_jual = 0
    with transaction.atomic():
        for b in po.baris.select_related("varian"):
            if f"hapus_{b.id}" in data:
                b.delete()
                continue
            qty = baca_qty(data.get(f"qty_{b.id}"), b, nama=b.item_name)
            if qty <= 0:
                raise Tolak(f"{b.item_name}: jumlah harus lebih dari nol.")
            b.jumlah_pesan = qty
            b.harga = baca_harga_qty(data.get(f"harga_{b.id}"), b)
            b.save(update_fields=["jumlah_pesan", "harga"])
            if f"jual_{b.id}" in data or f"floor_{b.id}" in data:
                ganti_jual += _ubah_jual(pengguna, b.varian, data.get(f"jual_{b.id}"), floor=data.get(f"floor_{b.id}"),
                                         hak=hak, po=po)
        penerima_otomatis(po)
    return ganti_jual


def catat_datang(pengguna, po, data):
    """Barang datang: isi jumlah yang datang dan data faktur, lalu minta ACC."""
    _harus(po, "dibuat")
    if not po.baris.exists():
        raise Tolak("PO ini belum punya barang.")
    mode = data.get("mode_ppn")
    if mode not in dict(Pembelian.MODE_PPN):
        raise Tolak("Pilih cara PPN ditulis di faktur.")
    tanggal_terima = baca_tanggal(data.get("tanggal_terima"), wajib=True, label="Tanggal barang datang")
    tanggal_faktur = baca_tanggal(data.get("tanggal_faktur"), label="Tanggal faktur")
    if mode != "tanpa" and tarif_pada(tanggal_faktur or tanggal_terima) is None:
        raise Tolak("Tarif PPN untuk tanggal itu belum diisi di Pengaturan.")
    catatan = rapikan_teks(data.get("catatan_terima"))
    with transaction.atomic():
        ada_beda = False
        ada_isi = False
        for b in po.baris.select_related("varian"):
            terima = baca_qty(data.get(f"terima_{b.id}"), b, nama=b.item_name)
            b.jumlah_terima = terima
            b.save(update_fields=["jumlah_terima"] + _isi_harga_faktur(b, data))
            _isi_lokasi(po, b, data)
            ada_beda = ada_beda or terima != b.jumlah_pesan
            ada_isi = ada_isi or terima > 0
        if not ada_isi:
            raise Tolak("Tidak ada barang yang datang. Kalau memang batal, batalkan PO-nya.")
        if ada_beda and not catatan:
            raise Tolak("Jumlah yang datang beda dari pesanan. Isi catatan perubahannya.")
        po.status = "menunggu"
        po.tanggal_terima = tanggal_terima
        po.diterima_oleh = pengguna.username
        po.catatan_terima = catatan
        po.nomor_faktur = rapikan_teks(data.get("nomor_faktur"))[:60]
        po.jenis_tagihan = baca_jenis_tagihan(data.get("jenis_tagihan"), po.nomor_faktur)
        isi_nomor_so(pengguna, po, data)
        po.tanggal_faktur = tanggal_faktur
        po.jatuh_tempo = baca_tanggal(data.get("jatuh_tempo"), label="Jatuh tempo")
        po.mode_ppn = mode
        po.nomor_faktur_pajak = rapikan_teks(data.get("nomor_faktur_pajak"))[:60]
        _isi_biaya(po, data)
        bagi_ongkir_bersama(pengguna, po, data.getlist("ongkir_bersama") if hasattr(data, "getlist") else (data.get("ongkir_bersama") or []))
        po.save()
        from master.layanan import kiriman as svc_kiriman
        po.faktur_baru = svc_kiriman.pecah_dari_form(pengguna, po, data)
        _bagi_kiriman(po)
        layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="status",
                      lama="Dipesan", baru="Menunggu ACC", catatan=po.nomor)


def tambah_di_luar_pesanan(pengguna, po, *, varian_id, jumlah):
    """Gudang mencatat barang yang datang tapi tidak ada di pesanan. Harganya diisi pemilik sebelum ACC."""
    _harus(po, "dibuat")
    if po.hitung_ulang:
        raise Tolak("Selesaikan hitung ulang dulu.")
    info = VarianInfo.objects.filter(pk=varian_id or 0, sampah__isnull=True).first()
    if info is None:
        raise Tolak("Pilih barang dari hasil pencarian.")
    qty = baca_qty(jumlah, info)
    if qty <= 0:
        raise Tolak("Jumlah harus lebih dari nol.")
    if po.baris.filter(varian=info).exists():
        raise Tolak("Barang itu sudah ada di daftar pesanan. Isi jumlahnya di daftar.")
    b = PembelianBaris.objects.create(
        pembelian=po, varian=info, item_name=info.item_name, variant=info.variant, jumlah_pesan=0,
        jumlah_terima=qty, jumlah_hitung1=qty, harga=harga_beli_terakhir(info) or 0, di_luar_pesanan=True)
    layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="di luar pesanan",
                  baru=f"{po.nomor}: {info.item_name} / {info.variant} x {qty}")
    return b


def hapus_di_luar_pesanan(pengguna, po, baris_id):
    _harus(po, "dibuat")
    po.baris.filter(pk=baris_id, di_luar_pesanan=True).delete()


def catat_datang_gudang(pengguna, po, data):
    """Barang datang dicatat gudang tanpa melihat jumlah pesanan (terima buta).

    Tahap 1: semua baris diisi. Baris pesanan yang jumlahnya beda dari pesanan diminta
    dihitung ulang sekali (gudang tidak diberi tahu angka seharusnya, lebih atau kurangnya).
    Tahap 2: hitungan ulang dipakai dan catatan wajib. Lalu menunggu ACC pemilik.
    Hasil: "ulang" (masih ada yang harus dihitung ulang) atau "selesai".
    """
    _harus(po, "dibuat")
    if not po.baris.exists():
        raise Tolak("Pesanan ini belum punya barang.")
    surat_jalan = rapikan_teks(data.get("surat_jalan"))[:60]
    catatan = rapikan_teks(data.get("catatan_terima"))
    ulang = set(po.hitung_ulang or [])
    with transaction.atomic():
        po = Pembelian.objects.select_for_update().get(pk=po.pk)
        if ulang:
            baris = list(po.baris.filter(pk__in=ulang).select_related("varian"))
            for b in baris:
                mentah = data.get(f"terima_{b.id}")
                if mentah is None or not str(mentah).strip():
                    raise Tolak(f"{b.item_name} / {b.variant}: hitungan ulang belum diisi.")
                b.jumlah_terima = baca_qty(mentah, b, nama=f"{b.item_name} / {b.variant}")
                if b.jumlah_terima < 0:
                    raise Tolak("Jumlah tidak boleh minus.")
                b.save(update_fields=["jumlah_terima"])
            if not catatan:
                raise Tolak("Isi catatan untuk pemilik, mis. ada yang rusak, sobek, atau memang kurang.")
        else:
            ada_isi = False
            for b in po.baris.select_related("varian"):
                mentah = data.get(f"terima_{b.id}")
                if mentah is None or not str(mentah).strip():
                    raise Tolak(f"{b.item_name} / {b.variant}: jumlah yang datang belum diisi. Isi 0 kalau tidak datang.")
                terima = baca_qty(mentah, b, nama=f"{b.item_name} / {b.variant}")
                if terima < 0:
                    raise Tolak("Jumlah tidak boleh minus.")
                b.jumlah_terima = b.jumlah_hitung1 = terima
                b.save(update_fields=["jumlah_terima", "jumlah_hitung1"])
                _isi_lokasi(po, b, data)
                ada_isi = ada_isi or terima > 0
            if not ada_isi:
                raise Tolak("Tidak ada barang yang datang. Kalau pesanannya batal, beri tahu pemilik.")
            po.tanggal_terima = baca_tanggal(data.get("tanggal_terima"), label="Tanggal barang datang") or timezone.localdate()
            po.catatan_terima = " ".join(x for x in (f"Surat jalan {surat_jalan}." if surat_jalan else "", catatan) if x)
            beda = [b.id for b in po.baris.filter(di_luar_pesanan=False) if b.jumlah_terima != b.jumlah_pesan]
            if beda:
                po.hitung_ulang = beda
                po.diterima_oleh = (pengguna.first_name or pengguna.username)[:150]
                po.save()
                layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="hitung ulang",
                              baru=f"{po.nomor}: {len(beda)} barang diminta dihitung ulang")
                return "ulang"
        if ulang:
            po.catatan_terima = " ".join(x for x in (po.catatan_terima, f"Hitung ulang: {catatan}") if x)
        po.hitung_ulang = []
        po.status = "menunggu"
        po.diterima_oleh = (pengguna.first_name or pengguna.username)[:150]
        po.save()
        layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="status",
                      lama="Dipesan", baru="Menunggu ACC", catatan=f"{po.nomor}: dicatat gudang")
    return "selesai"


def sisa_belum_datang(po):
    """Baris pesanan yang datang kurang dari pesanan: [(baris, sisa)]."""
    return [(b, b.jumlah_pesan - (b.jumlah_terima or 0)) for b in po.baris.filter(di_luar_pesanan=False)
            if b.jumlah_terima is not None and b.jumlah_terima < b.jumlah_pesan]


def _buat_lanjutan(pengguna, po, sisa):
    """PO baru untuk sisa yang belum datang (kiriman sebagian): pemasok, toko, harga sama."""
    hari_ini = timezone.localdate()
    baru = Pembelian.objects.create(
        nomor=_nomor_baru(hari_ini), toko=po.toko, supplier=po.supplier, tanggal_pesan=hari_ini,
        catatan=f"Sisa dari {po.nomor}", dibuat_oleh=pengguna.username, mode_ppn=po.mode_ppn, lanjutan_dari=po,
        nomor_so=po.nomor_so,
        lokasi=po.lokasi, penerima=po.penerima, penerima_manual=po.penerima_manual)
    for b, n in sisa:
        PembelianBaris.objects.create(pembelian=baru, varian=b.varian, item_name=b.item_name, variant=b.variant,
                                      jumlah_pesan=n, harga=b.harga, harga_faktur=b.harga_faktur, diskon=b.diskon,
                                      harga_tepat=b.harga_tepat)
    layanan.catat(pengguna, aksi="tambah", sumber="pembelian", objek="pembelian", kolom="pembelian",
                  baru=f"{baru.nomor} - sisa dari {po.nomor} ({len(sisa)} barang)")
    return baru


# ---------------------------------------------------------------------------
# Kiriman bertahap & ongkir gabungan (3 Des 2026)
# ---------------------------------------------------------------------------


def rantai(po):
    """PO asal + semua PO lanjutannya (kiriman sebagian), urut nomor."""
    akar = po
    lihat = {po.pk}
    while akar.lanjutan_dari_id and akar.lanjutan_dari_id not in lihat:
        akar = akar.lanjutan_dari
        lihat.add(akar.pk)
    hasil, antre = [], [akar]
    while antre:
        x = antre.pop(0)
        hasil.append(x)
        antre.extend(x.lanjutan.all().order_by("id"))
    return hasil


def riwayat_kedatangan(po):
    """Ringkasan kiriman bertahap satu pesanan: tiap kedatangan (tanggal, faktur, barang, ongkir, bongkar)
    dan per barang: dipesan vs sudah datang. None kalau PO ini tidak punya lanjutan."""
    daftar = rantai(po)
    if len(daftar) < 2:
        return None
    akar = daftar[0]
    pesan = {}
    for b in akar.baris.all():
        if not b.di_luar_pesanan:
            pesan.setdefault(b.varian_id, {"nama": b.item_name, "varian": b.variant, "objek": b, "pesan": 0, "datang": 0})
            pesan[b.varian_id]["pesan"] += b.jumlah_pesan
    kedatangan = []
    for x in daftar:
        if x.status not in ("menunggu", "diterima"):
            continue
        isi = []
        for b in x.baris.all():
            n = b.jumlah_terima or 0
            if n <= 0:
                continue
            r = pesan.setdefault(b.varian_id, {"nama": b.item_name, "varian": b.variant, "objek": b, "pesan": 0, "datang": 0})
            r["datang"] += n
            isi.append((b, n))
        kedatangan.append({"po": x, "isi": isi, "ongkir": x.ongkir or 0, "bongkar": x.bongkar or 0})
    tunggu = [x for x in daftar if x.status == "dibuat"]
    return {"akar": akar, "kedatangan": kedatangan, "barang": list(pesan.values()), "tunggu": tunggu,
            "ongkir": sum(k["ongkir"] for k in kedatangan), "bongkar": sum(k["bongkar"] for k in kedatangan)}


# ---------------------------------------------------------------------------
# Daftar Pembelian dikelompokkan per pesanan (13 Des 2026)
# Satu pesanan = PO asal + faktur yang dipisah darinya (pesanan_asal) + PO sisa (lanjutan_dari), turun-temurun.
# ---------------------------------------------------------------------------


def akar_pesanan(po):
    """PO asal paling atas dari sebuah faktur."""
    x, lihat = po, {po.pk}
    while True:
        induk = x.pesanan_asal_id or x.lanjutan_dari_id
        if not induk or induk in lihat:
            return x
        lihat.add(induk)
        x = x.pesanan_asal if x.pesanan_asal_id else x.lanjutan_dari


def keluarga_pesanan(akar):
    """[(po, lewat_sisa)]: semua faktur satu pesanan. lewat_sisa = PO itu (turunan dari) PO sisa,
    jadi jumlah pesannya bukan pesanan baru."""
    hasil, antre, lihat = [], [(akar, False)], {akar.pk}
    while antre:
        x, sisa = antre.pop(0)
        hasil.append((x, sisa))
        for y in x.pecahan.all().order_by("id"):
            if y.pk not in lihat:
                lihat.add(y.pk)
                antre.append((y, sisa))
        for y in x.lanjutan.all().order_by("id"):
            if y.pk not in lihat:
                lihat.add(y.pk)
                antre.append((y, True))
    return hasil


def ringkas_pesanan(akar):
    """Ringkasan satu pesanan untuk baris kepala di daftar: jumlah faktur, barang lengkap / barang dipesan,
    kiriman yang masih ditunggu, total faktur yang sudah diterima."""
    kel = [(x, s) for x, s in keluarga_pesanan(akar) if x.status != "batal"]
    pesan, datang = {}, {}
    for x, sisa in kel:
        for b in x.baris.all():
            if not sisa and not b.di_luar_pesanan:
                pesan[b.varian_id] = pesan.get(b.varian_id, 0) + (b.jumlah_pesan or 0)
            if x.status in ("menunggu", "diterima") and b.jumlah_terima:
                datang[b.varian_id] = datang.get(b.varian_id, 0) + b.jumlah_terima
    return {"faktur": len(kel), "barang": len(pesan),
            "lengkap": sum(1 for v, n in pesan.items() if datang.get(v, 0) >= n),
            "tunggu": sum(1 for x, _ in kel if x.status == "dibuat"),
            "total": sum(x.total or 0 for x, _ in kel if x.status == "diterima"),
            "sisa": sum(x.sisa or 0 for x, _ in kel if x.status == "diterima")}


def kelompokkan(daftar):
    """Urutan daftar tetap. Faktur satu pesanan dikumpulkan di bawah kemunculan pertamanya.
    [{"akar", "anggota": [po], "ringkas": dict atau None (pesanan satu faktur)}]."""
    grup, urut = {}, []
    for po in daftar:
        a = akar_pesanan(po) if (po.pesanan_asal_id or po.lanjutan_dari_id) else po
        if a.pk not in grup:
            grup[a.pk] = {"akar": a, "anggota": [], "ringkas": None}
            urut.append(grup[a.pk])
        grup[a.pk]["anggota"].append(po)
    ids = list(grup)
    berkeluarga = set(Pembelian.objects.filter(pesanan_asal_id__in=ids).values_list("pesanan_asal_id", flat=True)) \
        | set(Pembelian.objects.filter(lanjutan_dari_id__in=ids).values_list("lanjutan_dari_id", flat=True))
    for g in urut:
        if g["akar"].pk in berkeluarga or len(g["anggota"]) > 1:
            g["ringkas"] = ringkas_pesanan(g["akar"])
        g["anggota"].sort(key=lambda p: (p.pk != g["akar"].pk, p.pk))             # pesanan asal dulu
        g["buka"] = any(p.status in ("dibuat", "menunggu") for p in g["anggota"])   # masih perlu diurus = terbuka
    return urut


def calon_ongkir_bersama(po):
    """PO lain dari supplier yang sama yang belum di-ACC: bisa ikut menanggung satu ongkir."""
    return list(Pembelian.objects.filter(supplier_id=po.supplier_id, status__in=("dibuat", "menunggu"))
                .exclude(pk=po.pk).order_by("-tanggal_pesan", "-id")[:30])


def _nilai_barang(x):
    total = Decimal(0)
    for b in x.baris.all():
        qty = b.jumlah_terima if b.jumlah_terima is not None else b.jumlah_pesan
        total += (b.harga_tepat if b.harga_tepat is not None else Decimal(b.harga)) * (qty or 0)
    return total


def bagi_ongkir_bersama(pengguna, po, ids):
    """Ongkir PO ini (po.ongkir, sudah diisi total kiriman) dibagi ke PO lain dari supplier yang sama
    sebanding nilai barang. PO ini menyimpan bagiannya sendiri; PO lain ongkirnya diganti bagiannya."""
    total = po.ongkir or 0
    ids = {int(i) for i in ids if str(i).isdigit()} - {po.pk}
    if not ids or not total:
        return
    lain = list(Pembelian.objects.filter(pk__in=ids, supplier_id=po.supplier_id, status__in=("dibuat", "menunggu")))
    if len(lain) != len(ids):
        raise Tolak("Ongkir hanya bisa dibagi ke PO supplier yang sama yang belum di-ACC.")
    semua = [po] + lain
    isi = [{"po": x, "bagian": 0} for x in semua]
    _bagi(isi, total, [_nilai_barang(x) or Decimal(1) for x in semua], "bagian")
    nomor = ", ".join(x.nomor for x in semua)
    for r in isi:
        x = r["po"]
        x.ongkir, x.ongkir_ke_supplier = r["bagian"], po.ongkir_ke_supplier
        x.ongkir_ket = f"bagian ongkir gabungan Rp{total:,} ({nomor})".replace(",", ".")[:200]
        if x is not po:
            x.save(update_fields=["ongkir", "ongkir_ke_supplier", "ongkir_ket"])
    layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="ongkir", baru=total,
                  catatan=f"ongkir gabungan dibagi ke {nomor}")


def rincian_modal(pasangan):
    """Modal dari pembelian terakhir yang di-ACC, dipisah: harga barang vs ongkir + bongkar (per satuan simpan).

    pasangan: kumpulan (item_name, variant). Hasil {(item_name, variant): {"barang", "kirim", "nomor", "tanggal"}}."""
    nama = {n for n, _ in pasangan}
    hasil = {}
    qs = (PembelianBaris.objects.filter(item_name__in=nama, pembelian__status="diterima", jumlah_terima__gt=0)
          .select_related("pembelian").order_by("-pembelian__tanggal_terima", "-id"))
    for b in qs:
        kunci = (b.item_name, b.variant)
        if kunci in hasil or kunci not in pasangan:
            continue
        kirim = int(round(((b.ongkir or 0) + (b.bongkar or 0)) / b.jumlah_terima))
        hasil[kunci] = {"barang": b.modal_satuan - kirim, "kirim": kirim, "nomor": b.pembelian.nomor,
                        "tanggal": b.pembelian.tanggal_terima}
    return hasil


def lengkapi_faktur(pengguna, po, data):
    """Sebelum ACC: pemilik mengisi atau membetulkan harga dan data faktur. Jumlah datang tidak diubah di sini."""
    _harus(po, "menunggu")
    mode = data.get("mode_ppn")
    if mode not in dict(Pembelian.MODE_PPN):
        raise Tolak("Pilih cara PPN ditulis di faktur.")
    tanggal_faktur = baca_tanggal(data.get("tanggal_faktur"), label="Tanggal faktur")
    if mode != "tanpa" and tarif_pada(tanggal_faktur or po.tanggal_terima) is None:
        raise Tolak("Tarif PPN untuk tanggal itu belum diisi di Pengaturan.")
    with transaction.atomic():
        for b in po.baris.select_related("varian"):
            b.save(update_fields=_isi_harga_faktur(b, data))
            if f"lokasi_{b.id}" in data:
                _isi_lokasi(po, b, data)
        po.nomor_faktur = rapikan_teks(data.get("nomor_faktur"))[:60]
        po.jenis_tagihan = baca_jenis_tagihan(data.get("jenis_tagihan"), po.nomor_faktur)
        isi_nomor_so(pengguna, po, data)
        po.tanggal_faktur = tanggal_faktur
        po.jatuh_tempo = baca_tanggal(data.get("jatuh_tempo"), label="Jatuh tempo")
        po.mode_ppn = mode
        po.nomor_faktur_pajak = rapikan_teks(data.get("nomor_faktur_pajak"))[:60]
        _isi_biaya(po, data)
        bagi_ongkir_bersama(pengguna, po, data.getlist("ongkir_bersama") if hasattr(data, "getlist") else (data.get("ongkir_bersama") or []))
        po.save()
        from master.layanan import kiriman as svc_kiriman
        po.faktur_baru = svc_kiriman.pecah_dari_form(pengguna, po, data)
        _bagi_kiriman(po)


def _bagi_kiriman(po):
    if po.kiriman_id:
        from master.layanan import kiriman as svc_kiriman
        svc_kiriman.bagi(po.kiriman)


def kembalikan(pengguna, po):
    _harus(po, "menunggu")
    po.status = "dibuat"
    po.hitung_ulang = []
    po.save(update_fields=["status", "hitung_ulang"])
    layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="status",
                  lama="Menunggu ACC", baru="Dipesan", catatan=f"{po.nomor}: dikembalikan untuk diperbaiki")


def batal(pengguna, po, alasan):
    _harus(po, "dibuat", "menunggu")
    alasan = rapikan_teks(alasan)
    if not alasan:
        raise Tolak("Isi alasan pembatalan.")
    lama = po.get_status_display()
    po.status = "batal"
    po.catatan = (po.catatan + "\n" if po.catatan else "") + f"Dibatalkan: {alasan}"
    po.save(update_fields=["status", "catatan"])
    if po.kiriman_id:
        from master.layanan import kiriman as svc_kiriman
        svc_kiriman.bagi(po.kiriman)
    layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="status", lama=lama, baru="Batal",
                  catatan=f"{po.nomor}: {alasan}")


def acc(pengguna, po, sisa=None):
    """ACC: di sinilah stok, modal, dan hutang berubah.

    Kiriman sebagian: kalau ada barang yang datang kurang dari pesanan, `sisa` wajib dipilih:
    "tunggu" = dibuatkan PO lanjutan untuk sisanya, "batal" = sisanya tidak jadi.
    """
    from master.layanan.lokasi import ubah_gudang
    with transaction.atomic():
        po = Pembelian.objects.select_for_update().get(pk=po.pk)
        _harus(po, "menunggu")
        if po.kiriman_id:   # bagian ongkir surat jalan dihitung ulang sekali lagi sebelum dibekukan
            from master.layanan import kiriman as svc_kiriman
            svc_kiriman.bagi(po.kiriman)
            po.refresh_from_db()
        kurang = sisa_belum_datang(po)
        if kurang and sisa not in ("tunggu", "batal"):
            raise Tolak("Ada barang yang datang kurang dari pesanan. Pilih: sisanya ditunggu (PO lanjutan) atau tidak jadi.")
        tanggal = po.tanggal_faktur or po.tanggal_terima
        tarif = tarif_pada(tanggal) or Decimal(0)
        if po.mode_ppn != "tanpa" and not tarif:
            raise Tolak("Tarif PPN untuk tanggal faktur belum diisi di Pengaturan.")
        toko_pkp = _toko(po).pkp_pada(tanggal)
        hasil = hitung(po, tarif=tarif, toko_pkp=toko_pkp)
        if hasil["kurang_berat"] and (po.ongkir or po.bongkar or po.ongkir_kiriman or po.bongkar_kiriman):
            raise Tolak("Ongkir dibagi menurut berat, tapi berat belum diisi untuk: "
                        + ", ".join(f"{b.item_name} {b.variant}".strip() for b in hasil["kurang_berat"][:5])
                        + ". Isi beratnya atau ganti cara bagi.")
        ubah_stok = stok_ikut(po)

        for h in hasil["baris"]:
            b, qty = h["objek"], h["qty"]
            b.dpp, b.ppn, b.modal_satuan, b.ongkir = h["dpp"], h["ppn"], h["modal_satuan"], h["ongkir"]
            b.bongkar = h["bongkar"]
            b.save(update_fields=["dpp", "ppn", "modal_satuan", "ongkir", "bongkar"])
            if b.berat:   # diingat untuk faktur berikutnya
                VarianInfo.objects.filter(pk=b.varian_id).exclude(berat=b.berat).update(berat=b.berat)
            # Bagian untuk toko lain (19 Des 2026) tidak masuk stok & modal toko ini.
            qty -= (b.jumlah_toko_lain or 0) if b.toko_lain_id else 0
            if qty <= 0 or not ubah_stok:
                continue
            info = VarianInfo.objects.select_for_update().get(pk=b.varian_id)
            baris_item = Item.objects.select_for_update().filter(item_name=info.item_name, variant=info.variant)
            sekarang = baris_item.values("in_stock", "cost_amount").first()
            if sekarang is None:
                raise Tolak(f"{b.item_name} / {b.variant} sudah tidak ada di tabel item.")
            stok_lama = sekarang["in_stock"] or 0
            modal_lama = sekarang["cost_amount"]
            modal_baru = h["modal_satuan"]

            # Modal rata: rata-rata tertimbang dengan stok yang ada. Stok minus dianggap nol.
            dasar = max(stok_lama, 0)
            rata_lama = info.modal_rata if info.modal_rata is not None else (modal_lama if modal_lama is not None else modal_baru)
            rata_baru = int(round((dasar * rata_lama + qty * modal_baru) / (dasar + qty)))

            baris_item.update(in_stock=stok_lama + qty, cost_amount=modal_baru)
            # Dibagi ke dua tempat kalau diisi (25 Nov 2026); satu mutasi per tempat.
            n2 = b.jumlah_lokasi2 or 0
            if n2 >= qty:
                raise Tolak(f"{b.item_name}: jumlah di tempat kedua ({n2}) harus kurang dari yang masuk toko ini ({qty}).")
            bagian = [(b.lokasi, qty - n2)] + ([(b.lokasi2, n2)] if n2 else [])
            jalan = stok_lama
            for lok, n in bagian:
                MutasiStok.objects.create(
                    pengguna=pengguna, nama_pengguna=pengguna.username, varian=info,
                    item_name=info.item_name, variant=info.variant, jenis="beli", jumlah=n,
                    stok_sebelum=jalan, stok_sesudah=jalan + n, catatan=po.nomor, lokasi=lok,
                )
                jalan += n
                ubah_gudang(info, lok, n)
            if modal_lama != modal_baru:
                layanan.catat(pengguna, sumber="pembelian", item_name=info.item_name, variant=info.variant,
                              kolom="cost_amount", lama=modal_lama, baru=modal_baru, catatan=po.nomor)
            if info.modal_rata != rata_baru:
                layanan.catat(pengguna, sumber="pembelian", item_name=info.item_name, variant=info.variant,
                              kolom="modal_rata", lama=info.modal_rata, baru=rata_baru, catatan=po.nomor)
                info.modal_rata = rata_baru
                info.save(update_fields=["modal_rata"])

        if kurang and sisa == "tunggu":
            po.lanjutan_baru = _buat_lanjutan(pengguna, po, kurang)
        po.status = "diterima"
        po.acc_oleh = pengguna.username
        po.acc_waktu = timezone.now()
        po.tarif_ppn = tarif if po.mode_ppn != "tanpa" else Decimal(0)
        po.toko_pkp = toko_pkp
        po.total_dpp, po.total_ppn, po.total = hasil["total_dpp"], hasil["total_ppn"], hasil["total"]
        po.save()
        layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="status",
                      lama="Menunggu ACC", baru="Diterima", catatan=f"{po.nomor}: hutang {po.total}")
    return po


def bayar(pengguna, po, *, tanggal, jumlah, cara, catatan=""):
    with transaction.atomic():
        po = Pembelian.objects.select_for_update().get(pk=po.pk)
        _harus(po, "diterima")
        nilai = baca_angka(jumlah, boleh_kosong=False)
        if nilai <= 0:
            raise Tolak("Jumlah bayar harus lebih dari nol.")
        if nilai > po.sisa:
            raise Tolak(f"Jumlah bayar melebihi sisa hutang ({po.sisa}).")
        if cara not in dict(Pembayaran.CARA):
            raise Tolak("Pilih cara bayar.")
        Pembayaran.objects.create(
            pembelian=po, tanggal=baca_tanggal(tanggal, wajib=True, label="Tanggal bayar"),
            jumlah=nilai, cara=cara, catatan=rapikan_teks(catatan)[:300], oleh=pengguna.username,
        )
        po.terbayar = po.pembayaran.aggregate(t=Sum("jumlah"))["t"] or 0
        po.save(update_fields=["terbayar"])
        layanan.catat(pengguna, aksi="tambah", sumber="pembelian", objek="pembayaran", kolom="pembayaran",
                      baru=nilai, catatan=f"{po.nomor}: sisa {po.sisa}")
    return po


def sisa_retur(po):
    """{baris_id: jumlah yang masih bisa diretur}."""
    sudah = dict(ReturBaris.objects.filter(retur__pembelian=po).values_list("baris_id").annotate(t=Sum("jumlah")))
    # Bagian untuk toko lain tidak pernah masuk stok toko ini, jadi tidak bisa diretur dari sini.
    return {b.id: (b.jumlah_terima or 0) - ((b.jumlah_toko_lain or 0) if b.toko_lain_id else 0) - (sudah.get(b.id) or 0)
            for b in po.baris.all()}


def retur(pengguna, po, data):
    """Retur ke supplier. `data` berisi retur_<id baris>, tanggal, alasan."""
    alasan = rapikan_teks(data.get("alasan"))[:300]
    if not alasan:
        raise Tolak("Isi alasan retur.")
    tanggal = baca_tanggal(data.get("tanggal"), wajib=True, label="Tanggal retur")
    with transaction.atomic():
        po = Pembelian.objects.select_for_update().get(pk=po.pk)
        _harus(po, "diterima")
        boleh = sisa_retur(po)
        dok = Retur.objects.create(pembelian=po, tanggal=tanggal, alasan=alasan, oleh=pengguna.username)
        nilai_total = 0
        for b in po.baris.select_related("varian"):
            qty = baca_qty(data.get(f"retur_{b.id}"), b, boleh_kosong=True) or 0
            if qty == 0:
                continue
            if qty < 0:
                raise Tolak(f"{b.item_name}: jumlah retur tidak boleh minus.")
            if qty > boleh[b.id]:
                raise Tolak(f"{b.item_name} / {b.variant}: paling banyak bisa diretur {boleh[b.id]}.")
            # Nilai retur sebanding dengan yang ditagih. Retur terakhir mengambil sisa,
            # supaya total retur tidak pernah beda serupiah dari nilai baris.
            lalu = ReturBaris.objects.filter(baris=b).aggregate(d=Sum("dpp"), p=Sum("ppn"))
            if qty == boleh[b.id]:
                dpp, ppn = b.dpp - (lalu["d"] or 0), b.ppn - (lalu["p"] or 0)
            else:
                dpp = int(round(Decimal(b.dpp) * qty / b.jumlah_terima))
                ppn = int(round(Decimal(b.ppn) * qty / b.jumlah_terima))
            lokasi_retur = None
            if stok_ikut(po):
                from master.layanan.lokasi import baca
                nilai_lok = data.get(f"lokasi_{b.id}")
                lokasi_retur = baca(nilai_lok) if nilai_lok not in (None, "") else b.lokasi
                if lokasi_retur is not None and lokasi_retur.jenis != "gudang":
                    lokasi_retur = None
            ReturBaris.objects.create(retur=dok, baris=b, jumlah=qty, dpp=dpp, ppn=ppn, lokasi=lokasi_retur)
            nilai_total += dpp + ppn
            if not stok_ikut(po):
                continue

            info = VarianInfo.objects.select_for_update().get(pk=b.varian_id)
            baris_item = Item.objects.select_for_update().filter(item_name=info.item_name, variant=info.variant)
            stok_lama = baris_item.values_list("in_stock", flat=True).first()
            if stok_lama is None and not baris_item.exists():
                raise Tolak(f"{b.item_name} / {b.variant} sudah tidak ada di tabel item.")
            stok_lama = stok_lama or 0
            baris_item.update(in_stock=stok_lama - qty)
            MutasiStok.objects.create(
                pengguna=pengguna, nama_pengguna=pengguna.username, varian=info,
                item_name=info.item_name, variant=info.variant, jenis="retur_beli", jumlah=-qty,
                stok_sebelum=stok_lama, stok_sesudah=stok_lama - qty, catatan=f"{po.nomor}: {alasan}",
                lokasi=lokasi_retur,
            )
            from master.layanan.lokasi import ubah_gudang
            ubah_gudang(info, lokasi_retur, -qty)
            # Modal rata dihitung mundur: keluarkan barang itu dengan modal pembeliannya.
            # Kalau stok tidak cukup untuk dihitung (habis/minus) atau hasilnya tidak masuk akal, biarkan.
            dasar = max(stok_lama, 0)
            if info.modal_rata is not None and dasar - qty > 0:
                rata_baru = int(round((dasar * info.modal_rata - qty * b.modal_satuan) / (dasar - qty)))
                if rata_baru > 0 and rata_baru != info.modal_rata:
                    layanan.catat(pengguna, sumber="pembelian", item_name=info.item_name, variant=info.variant,
                                  kolom="modal_rata", lama=info.modal_rata, baru=rata_baru, catatan=f"Retur {po.nomor}")
                    info.modal_rata = rata_baru
                    info.save(update_fields=["modal_rata"])
        if nilai_total == 0 and not dok.baris.exists():
            raise Tolak("Isi jumlah barang yang diretur.")
        dok.nilai = nilai_total
        dok.save(update_fields=["nilai"])
        po.diretur = po.retur.aggregate(t=Sum("nilai"))["t"] or 0
        po.save(update_fields=["diretur"])
        layanan.catat(pengguna, aksi="tambah", sumber="pembelian", objek="retur", kolom="retur",
                      baru=nilai_total, catatan=f"{po.nomor}: {alasan}")
    return dok


def uang_kembali(pengguna, po, *, tanggal, jumlah, cara, catatan=""):
    """Supplier mengembalikan uang (retur setelah faktur dibayar). Dicatat sebagai pembayaran minus."""
    with transaction.atomic():
        po = Pembelian.objects.select_for_update().get(pk=po.pk)
        _harus(po, "diterima")
        nilai = baca_angka(jumlah, boleh_kosong=False)
        if nilai <= 0:
            raise Tolak("Jumlah harus lebih dari nol.")
        if nilai > po.lebih_bayar:
            raise Tolak(f"Jumlah melebihi uang yang harus dikembalikan supplier ({po.lebih_bayar}).")
        if cara not in dict(Pembayaran.CARA):
            raise Tolak("Pilih cara.")
        Pembayaran.objects.create(
            pembelian=po, tanggal=baca_tanggal(tanggal, wajib=True, label="Tanggal"),
            jumlah=-nilai, cara=cara, catatan=(rapikan_teks(catatan) or "Uang kembali dari supplier")[:300],
            oleh=pengguna.username,
        )
        po.terbayar = po.pembayaran.aggregate(t=Sum("jumlah"))["t"] or 0
        po.save(update_fields=["terbayar"])
        layanan.catat(pengguna, aksi="tambah", sumber="pembelian", objek="pembayaran", kolom="uang_kembali",
                      baru=nilai, catatan=po.nomor)
    return po


def hutang_terbuka(toko=None):
    """Semua faktur yang belum lunas: dari PO dan dari faktur manual. Urut jatuh tempo."""
    from master.models import FakturManual
    po = Pembelian.objects.filter(status="diterima").select_related("supplier", "toko")
    fm = FakturManual.objects.select_related("supplier", "toko")
    if toko:
        po, fm = po.filter(toko=toko), fm.filter(toko=toko)
    aktif = [p for p in po if p.sisa > 0] + [f for f in fm if f.sisa > 0]
    # 15 Des 2026: tanpa jatuh tempo tertulis -> perkiraan dari tempo bawaan supplier (x.tempo).
    aktif.sort(key=lambda x: (x.tempo is None, x.tempo or date.max, x.supplier.nama))
    return aktif


def ringkasan_hutang(hari_ini=None, toko=None):
    hari_ini = hari_ini or timezone.localdate()
    aktif = hutang_terbuka(toko)
    return {
        "jumlah": len(aktif),
        "total": sum(p.sisa for p in aktif),
        "lewat": [p for p in aktif if p.tempo and p.tempo < hari_ini],
        "segera": [p for p in aktif if p.tempo and 0 <= (p.tempo - hari_ini).days <= 7],
    }


def tambah_foto(pengguna, po, berkas):
    """Simpan foto nota/faktur distributor untuk PO ini (aturan berkas sama dengan faktur manual)."""
    import os
    import uuid
    from django.core.files.storage import default_storage
    from master.layanan.faktur import JENIS_BERKAS, MAKS_FOTO, MAKS_UKURAN
    from master.models import FotoPembelian
    berkas = [b for b in berkas if b]
    if not berkas:
        return 0
    if len(berkas) + po.foto.count() > MAKS_FOTO:
        raise Tolak(f"Paling banyak {MAKS_FOTO} foto per pembelian.")
    for f in berkas:
        if f.content_type not in JENIS_BERKAS:
            raise Tolak(f"{f.name}: hanya foto JPG/PNG/WEBP atau PDF.")
        if f.size > MAKS_UKURAN:
            raise Tolak(f"{f.name}: lebih dari 15 MB.")
    for f in berkas:
        kunci = default_storage.save(f"master/pembelian/{po.pk}/{uuid.uuid4().hex}{JENIS_BERKAS[f.content_type]}", f)
        FotoPembelian.objects.create(pembelian=po, object_key=kunci, content_type=f.content_type,
                                     nama_asli=os.path.basename(f.name)[:200], ukuran=f.size, oleh=pengguna.username)
    layanan.catat(pengguna, sumber="pembelian", objek="pembelian", kolom="foto", baru=f"{po.nomor}: {len(berkas)} foto")
    return len(berkas)
