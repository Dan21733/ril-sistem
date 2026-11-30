"""Nama barang / varian dengan karakter rusak (30 Nov 2026).

Kemungkinan besar dari impor data lama (Moka/Excel) dengan encoding yang salah, mis. "Paku Beton 4ï¿½½"
(harusnya "4½"). Dicari pola rusak yang umum, diberi usulan perbaikan, pemilik mencentang (boleh mengubah
usulan) lalu nama diganti lewat ganti_nama_item / ganti_nama_varian supaya nota, kunci, dan alias ikut.
"""
import re

from master.layanan import inti
from master.models import ItemInfo, VarianInfo

# Tanda rusak: karakter pengganti (U+FFFD), bentuk UTF-8-nya yang terbaca sebagai cp1252 ("ï¿½"),
# dan pasangan khas UTF-8 dibaca cp1252/latin-1 ("Ã©", "Â½", "â€“", ...).
POLA = re.compile(r"�|ï¿½|Ã.|Â.|â€.?")


def rusak(teks):
    return bool(teks) and bool(POLA.search(teks))


def usulan(teks):
    """Tebakan perbaikan. Coba balikkan salah-baca cp1252 -> utf-8; sisa karakter pengganti dibuang."""
    t = teks
    for _ in range(3):
        try:
            baru = t.encode("cp1252").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            break
        if baru == t:
            break
        t = baru
    t = t.replace("ï¿½", "").replace("�", "")
    t = re.sub(r"Â(?=[^\w\s])", "", t)          # "Â½" -> "½", "Â°" -> "°"
    return re.sub(r"\s{2,}", " ", t).strip()


def daftar():
    """[{jenis: item/varian, id, nama (item), lama, usulan}] semua nama yang rusak (barang aktif & nonaktif)."""
    hasil = []
    for i in ItemInfo.objects.order_by("item_name"):
        if rusak(i.item_name):
            hasil.append({"jenis": "item", "id": i.pk, "nama": i.item_name, "lama": i.item_name,
                          "usulan": usulan(i.item_name)})
    for v in VarianInfo.objects.filter(sampah__isnull=True).order_by("item_name", "variant"):
        if rusak(v.variant):
            hasil.append({"jenis": "varian", "id": v.pk, "nama": v.item_name, "lama": v.variant,
                          "usulan": usulan(v.variant)})
    return hasil


def terapkan(pengguna, pilihan, *, hak):
    """pilihan: [(jenis, id, nama_baru)]. Varian dulu, lalu nama barang (nama barang dipakai sebagai kunci varian).
    Mengembalikan (berhasil, [(lama, pesan galat)])."""
    ok, gagal = 0, []
    urut = sorted(pilihan, key=lambda p: p[0] != "varian")
    for jenis, pk, baru in urut:
        try:
            if jenis == "varian":
                v = VarianInfo.objects.get(pk=pk)
                lama = v.variant
                if inti.ganti_nama_varian(pengguna, v, baru, hak=hak):
                    ok += 1
            else:
                i = ItemInfo.objects.get(pk=pk)
                lama = i.item_name
                if inti.ganti_nama_item(pengguna, i, baru, hak=hak):
                    ok += 1
        except (ItemInfo.DoesNotExist, VarianInfo.DoesNotExist):
            gagal.append((str(pk), "barang tidak ditemukan"))
        except inti.Tolak as e:
            gagal.append((lama, str(e)))
    return ok, gagal
