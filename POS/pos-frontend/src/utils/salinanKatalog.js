/*
 * Aturan daftar barang yang sedang memakai salinan tablet (26 Des 2026).
 *
 * Kejadiannya: server dinyalakan ulang (compose), tablet pindah ke salinan pagi hari, lalu tertahan di
 * situ walau pil sudah "Online". Barang yang baru diinput pemilik tampak hilang. Sejak itu daftar
 * kembali ke server sendiri (App.vue), dan keterangannya membedakan server mati dari server yang
 * menjawab tetapi menolak atau bermasalah.
 */

/* Jeda sebelum mencoba server lagi: rapat di awal (server dinyalakan ulang ±20 detik), lalu tiap 15 detik. */
const JEDA_KEMBALI_MS = [3000, 5000, 10000, 15000]

/* Server menjawab tetapi menolak atau bermasalah: tidak sembuh dalam hitungan detik, jadi jangan dihujani. */
const JEDA_BERMASALAH_MS = 60000

export function jedaKembali(percobaan, sebab = 'putus') {
  if (sebab !== 'putus' && percobaan > 0) {
    return JEDA_BERMASALAH_MS
  }

  return JEDA_KEMBALI_MS[Math.min(Math.max(0, percobaan), JEDA_KEMBALI_MS.length - 1)]
}

/*
 * Sebab salinan dipakai, dari kode jawaban `/api/items/` (null = tidak ada jawaban).
 * 502-504 datang dari proxy: server kasirnya sendiri mati, jadi sama dengan putus.
 */
export function sebabSalinan(status) {
  if (!status || (status >= 502 && status <= 504)) {
    return 'putus'
  }

  return status === 401 || status === 403 ? 'ditolak' : 'galat'
}

/* Kalimat di bawah jumlah barang. `umur` = teks umur salinan, kosong kalau tablet belum punya salinan. */
export function pesanSalinan({ sebab = 'putus', kode = null, umur = '' } = {}) {
  if (sebab === 'putus') {
    return umur
      ? `Mode offline: daftar dari katalog tersimpan (disinkronkan ${umur}). Harga dan stok adalah salinan terakhir, bukan angka saat ini.`
      : 'Server tidak terjangkau dan katalog perangkat belum tersimpan. Sambungkan ke server agar salinan pertama dibuat.'
  }

  const masalah = sebab === 'ditolak' ? 'Server menolak tablet ini' : 'Server sedang bermasalah'
  const daftar = umur ? ` Daftar dari salinan ${umur}; harga dan stok bisa sudah berubah.` : ' Daftar barang belum bisa ditampilkan.'

  return `${masalah} (kode ${kode}).${daftar} Kabari pemilik.`
}
