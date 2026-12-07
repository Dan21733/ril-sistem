import { resolveItemPrices } from './priceRange'

/*
 * Pemetaan satu item `GET /api/items/` ke bentuk yang dipakai layar kasir.
 *
 * Ada dua jalur yang harus menghasilkan bentuk yang sama persis: katalog online
 * di `App.vue` dan katalog tersimpan untuk offline
 * (`services/catalog/catalogCache.js`). Kalau keduanya memetakan sendiri-sendiri,
 * item yang sama bisa tampil dengan harga atau stok yang berbeda hanya karena
 * koneksi saat itu — dan bedanya baru ketahuan saat nota ditolak.
 *
 * Aturan harganya tetap di `resolveItemPrices()` (pricelist 0 berarti belum
 * diisi, bukan Rp 0); modul ini hanya menyatukan bentuk hasilnya.
 */
export function mapApiItem(item = {}) {
  const stockAlert = item.stock_alert

  return {
    item_name: item.item_name,
    variant: item.variant,
    ...resolveItemPrices({
      price: item.price,
      floor_price: item.floor_price,
    }),
    /*
     * Batas persetujuan: floor mentah dari master, juga untuk barang harga pas
     * dan pricelist 0 yang `floor_price`-nya dikosongkan (pil kode floor tidak
     * tampil). Harga di bawah angka ini boleh sampai 0, asal disetujui
     * (permintaan pemilik 7 Des 2026); tanpa batas ini barang harga pas tidak
     * bisa diubah harganya sama sekali dan server menolak "di bawah floor".
     */
    ...(item.floor_price != null && Number.isFinite(Number(item.floor_price))
      ? { batas_bawah: Number(item.floor_price) }
      : {}),
    /* null = stok sedang ditutup karena ada tugas hitung stok (hitung buta), bukan 0. */
    stock: item.stock === null || item.stock === undefined ? null : Number(item.stock),
    stock_alert: stockAlert === null || stockAlert === undefined ? null : Number(stockAlert),
    /* Satuan jual (m, kg) + kelipatan dari master; hanya untuk barang meteran/kiloan. */
    ...(item.satuan && Number(item.kelipatan) > 1
      ? { satuan: String(item.satuan), kelipatan: Number(item.kelipatan) }
      : {}),
    /* Kode rak dari master; kunci hanya ada kalau rak diisi. */
    ...(item.rak ? { rak: String(item.rak) } : {}),
    /* Alias pencarian dari master, dipakai pencarian offline; hanya kalau ada. */
    ...(item.alias ? { alias: String(item.alias) } : {}),
    /* Minimal DP khusus barang (persen); hanya kalau diatur di master. */
    ...(Number.isInteger(item.min_dp) && item.min_dp > 0 ? { min_dp: item.min_dp } : {}),
    /* Barang titipan (brand): pemilik barang, untuk label dan pemecahan nota. */
    ...(item.pemilik && Number.isInteger(item.pemilik.id)
      ? { pemilik_id: item.pemilik.id, pemilik_nama: String(item.pemilik.nama || '') }
      : {}),
  }
}

export default { mapApiItem }
