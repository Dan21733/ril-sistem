from django import template

register = template.Library()


@register.filter
def ribuan(nilai):
    """17000 -> 17.000 ; None -> kosong."""
    if nilai is None or nilai == "":
        return ""
    try:
        return f"{int(nilai):,}".replace(",", ".")
    except (TypeError, ValueError):
        return nilai


@register.filter
def rupiah(nilai):
    teks = ribuan(nilai)
    if isinstance(teks, str) and teks.startswith("-"):
        return f"−Rp{teks[1:]}"     # -25000 -> −Rp25.000 (bukan Rp-25.000)
    return f"Rp{teks}" if teks != "" else "-"


@register.filter
def varian(nilai):
    """Varian 'N/A' di tabel POS berarti barang tanpa varian."""
    return "tanpa varian" if nilai in (None, "", "N/A") else nilai


@register.filter
def dalam(nilai, daftar):
    """{% if menu|dalam:"stok opname" %}: cocok utuh per kata, bukan potongan teks."""
    return nilai in str(daftar).split()


@register.filter
def singkat(nilai):
    """Rupiah singkat untuk label grafik: 1.250.000 -> 1,3 jt; 85.000 -> 85 rb."""
    try:
        n = int(nilai or 0)
    except (TypeError, ValueError):
        return ""
    tanda = "-" if n < 0 else ""
    n = abs(n)
    if n >= 1_000_000_000:
        return f"{tanda}{n / 1_000_000_000:.1f} M".replace(".", ",").replace(",0 ", " ")
    if n >= 1_000_000:
        return f"{tanda}{n / 1_000_000:.1f} jt".replace(".", ",").replace(",0 ", " ")
    if n >= 1_000:
        return f"{tanda}{round(n / 1_000)} rb"
    return f"{tanda}{n}"


@register.filter
def get(kamus, kunci):
    """{{ hitung|get:k }}: ambil isi dict per kunci di template."""
    try:
        return kamus.get(kunci, "")
    except AttributeError:
        return ""


@register.filter
def kurang(a, b):
    """a - b untuk angka (kosong kalau bukan angka)."""
    try:
        return int(a) - int(b)
    except (TypeError, ValueError):
        return ""


# Satuan (meter/kg) di layar gudang, PO, transfer: `{{ jumlah|qty:varian }}` -> "12,5 m".
@register.filter
def qty(jumlah, x):
    from master.layanan.satuan import format_jumlah, satuan_dari
    s, k = satuan_dari(x)
    if k <= 1 or jumlah in (None, ""):
        return ribuan(jumlah)
    return format_jumlah(jumlah, s, k)


@register.filter
def qty_isi(jumlah, x):
    """Nilai awal isian jumlah (tanpa satuan, koma desimal): 125 -> "12,5"."""
    from master.layanan.satuan import angka_teks, satuan_dari
    s, k = satuan_dari(x)
    if jumlah in (None, ""):
        return ""
    return angka_teks(jumlah, k) if k > 1 else jumlah


@register.filter
def harga_qty(harga, x):
    """Harga tersimpan per kelipatan -> harga per satuan (2.500 -> 25.000)."""
    from master.layanan.satuan import satuan_dari
    s, k = satuan_dari(x)
    return harga * k if (k > 1 and harga is not None) else harga


@register.filter
def akhiran(x):
    from master.layanan.satuan import satuan_dari
    s, k = satuan_dari(x)
    return f"/{s}" if k > 1 else ""


@register.filter
def berkoma(x):
    from master.layanan.satuan import satuan_dari
    return satuan_dari(x)[1] > 1


@register.filter
def nama_satuan(x):
    from master.layanan.satuan import satuan_dari
    s, k = satuan_dari(x)
    return s if k > 1 else ""


@register.filter
def metode_bayar(kode):
    from master.layanan.laporan import label_metode
    return label_metode(kode)


@register.simple_tag
def denah_pemilih():
    """JSON denah untuk pemilih rak (lihat layanan/denah.py). Kosong kalau belum ada ruangan."""
    import json

    from django.utils.html import format_html
    from django.utils.safestring import mark_safe

    from master.layanan.denah import data_pemilih
    data = data_pemilih()
    if not data:
        return ""
    teks = json.dumps(data).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return format_html('<script type="application/json" id="data-denah-rak">{}</script>', mark_safe(teks))


@register.filter
def rak_pendek(kode):
    """Kode rak lengkap -> kode yang dilihat karyawan (17 Nov 2026): GST-KC1-1-2 -> KC1-1-2."""
    if not kode:
        return kode
    from master.layanan.rak import peta_pendek
    return peta_pendek([kode]).get(kode, kode)


@register.filter
def harga_isi(b):
    """Nilai awal isian harga di faktur: harga tertulis berkoma kalau ada ("331.455,2"), selain itu harga biasa."""
    from decimal import Decimal
    from master.layanan.satuan import satuan_dari
    h = getattr(b, "harga_faktur", None)
    if h is None:
        s, k = satuan_dari(b)
        return ribuan(b.harga * k if k > 1 else b.harga)
    h = Decimal(h).normalize()
    bulat, _, koma = f"{h:f}".partition(".")
    return ribuan(int(bulat)) + ("," + koma if koma else "")


@register.filter
def rp_koma(nilai):
    """Rupiah dengan sampai 2 angka di belakang koma (nilai baris faktur yang belum dibulatkan)."""
    from decimal import ROUND_HALF_UP, Decimal
    if nilai is None:
        return ""
    d = Decimal(nilai).quantize(Decimal("0.01"), ROUND_HALF_UP)
    bulat, _, koma = f"{d:f}".partition(".")
    koma = koma.rstrip("0")
    return ribuan(int(bulat)) + ("," + koma if koma else "")


@register.filter
def per_kelompok(daftar):
    """Lokasi dikelompokkan seperti halaman Gudang & lokasi (21 Des 2026): [(judul, [lokasi])] untuk <optgroup>."""
    from master.layanan.lokasi import kelompok_lokasi
    grup = kelompok_lokasi([{"lokasi": l, "unit": 0} for l in daftar or []])
    return [(g["nama"] or "Tanpa kelompok", [d["lokasi"] for d in g["baris"]]) for g in grup]
