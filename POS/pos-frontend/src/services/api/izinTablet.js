/*
 * Izin (token) tablet diperpanjang sendiri (26 Des 2026).
 *
 * Token tablet berlaku 30 hari di server. Dulu baru diperbarui setelah ada nota yang ditolak 401, jadi
 * tablet yang izinnya habis diam-diam memakai salinan barang lama sambil pilnya tetap "Online".
 *
 * Yang dilakukan di sini hanya **memperpanjang** token tablet yang sama: kode tablet tidak berubah dan
 * tablet baru tidak pernah dibuat. Kalau server menolak (tablet dinonaktifkan pemilik, atau tokennya
 * lewat 60 hari), hasilnya null dan pendaftaran ulang tetap lewat layar pendaftaran seperti biasa.
 */
import { registerDevice } from './deviceApi'
import deviceRepository from '../storage/deviceRepository'

/* Diperpanjang tiap minggu, jauh sebelum 30 hari. */
export const IZIN_SEGAR_MS = 7 * 24 * 60 * 60 * 1000

const BATAS_TUNGGU_MS = 8000

let berjalan = null

async function jalankan() {
  const lama = await deviceRepository.getDevice()

  if (!lama?.device_id || !lama?.device_token) {
    return null
  }

  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), BATAS_TUNGGU_MS)
  let baru

  try {
    baru = await registerDevice(
      { device_id: lama.device_id, device_token: lama.device_token },
      { signal: controller.signal },
    )
  } finally {
    clearTimeout(timer)
  }

  if (!baru?.device_token || baru.device_id !== lama.device_id) {
    return null
  }

  /* Tablet bisa didaftarkan ulang selagi menunggu: hasil ini tidak boleh menimpa pendaftaran baru. */
  const kini = await deviceRepository.getDevice()

  if (kini?.device_id !== lama.device_id) {
    return null
  }

  await deviceRepository.saveDevice({
    device_id: baru.device_id,
    device_code: baru.device_code,
    device_token: baru.device_token,
  })

  return baru
}

/* Perpanjang sekarang. Pemanggil yang bersamaan berbagi satu permintaan; gagal = null, tidak melempar. */
export function perpanjangIzin() {
  if (!berjalan) {
    berjalan = jalankan().catch(() => null).finally(() => {
      berjalan = null
    })
  }

  return berjalan
}

/*
 * Perpanjang kalau izinnya sudah lebih dari seminggu. Tablet yang terdaftar sebelum 26 Des 2026 belum
 * punya `token_at`, jadi langsung diperpanjang sekali. Hasil: token baru, atau null kalau tidak perlu/gagal.
 */
export async function jagaIzin({ sekarang = Date.now() } = {}) {
  let device = null

  try {
    device = await deviceRepository.getDevice()
  } catch {
    return null
  }

  if (!device?.device_token) {
    return null
  }

  const umur = sekarang - Date.parse(device.token_at ?? '')

  if (umur >= 0 && umur < IZIN_SEGAR_MS) {
    return null
  }

  return perpanjangIzin()
}
