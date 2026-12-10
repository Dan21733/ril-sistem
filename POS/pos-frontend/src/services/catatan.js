/*
 * Catatan kejadian kasir (10 Des 2026).
 *
 * Karyawan jarang melapor kalau alur terasa lambat atau aneh ("gapapa ko"),
 * jadi tablet mencatat sendiri kejadian penting — buka layar bayar, foto bukti,
 * status checkout, galat, aplikasi dimuat ulang — lalu mengirimnya berkala ke
 * server. Pemilik membacanya di master → Karyawan → Catatan tablet.
 *
 * Aturan:
 * - `catat()` tidak pernah melempar dan tidak pernah ditunggu: mencatat tidak
 *   boleh memperlambat atau menggagalkan penjualan.
 * - Tidak pernah memuat PIN atau isi foto; hanya angka dan teks pendek.
 * - Disimpan di perangkat paling banyak BATAS_SIMPAN baris; yang terlama dibuang.
 */
import { API_BASE_URL, deviceAuthHeader } from './api/deviceApi'
import db from './storage/db'
import deviceRepository from './storage/deviceRepository'

const BATAS_SIMPAN = 3000
const PER_KIRIM = 200
const KUNCI_TERLARANG = new Set(['pin', 'approverPin', 'approver_pin', 'cashier_pin', 'token', 'blob'])

function rapikan(data) {
  const hasil = {}
  for (const [kunci, nilai] of Object.entries(data || {}).slice(0, 30)) {
    if (KUNCI_TERLARANG.has(kunci) || nilai === undefined) {
      continue
    }
    hasil[kunci] = nilai === null || ['number', 'boolean'].includes(typeof nilai)
      ? nilai
      : String(nilai).slice(0, 300)
  }
  return hasil
}

export function catat(jenis, data = {}) {
  try {
    const baris = { waktu: new Date().toISOString(), jenis, data: rapikan(data) }
    void Promise.resolve(db.catatan?.add(baris)).catch(() => {})
  } catch {
    /* Mencatat tidak boleh mengganggu kasir. */
  }
}

let kirimBerjalan = null

/* Kirim catatan tertua ke server; dipanggil berkala bersama antrean lain. */
export function kirimCatatan() {
  if (!kirimBerjalan) {
    kirimBerjalan = jalankanKirim().catch(() => false).finally(() => { kirimBerjalan = null })
  }
  return kirimBerjalan
}

async function jalankanKirim() {
  if (!db.catatan) {
    return false
  }
  const jumlah = await db.catatan.count()
  if (jumlah > BATAS_SIMPAN) {
    const buang = await db.catatan.orderBy('id').limit(jumlah - BATAS_SIMPAN).primaryKeys()
    await db.catatan.bulkDelete(buang)
  }
  const token = (await deviceRepository.getDevice())?.device_token
  if (!token) {
    return false
  }
  for (let putaran = 0; putaran < 5; putaran += 1) {
    const baris = await db.catatan.orderBy('id').limit(PER_KIRIM).toArray()
    if (baris.length === 0) {
      return true
    }
    const response = await fetch(`${API_BASE_URL}/api/catatan/`, {
      method: 'POST',
      headers: { ...deviceAuthHeader(token), 'Content-Type': 'application/json' },
      body: JSON.stringify({ catatan: baris.map(({ waktu, jenis, data }) => ({ waktu, jenis, data })) }),
    })
    if (!response.ok) {
      return false
    }
    await db.catatan.bulkDelete(baris.map((b) => b.id))
  }
  return true
}
