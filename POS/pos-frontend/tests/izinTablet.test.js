import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import vm from 'node:vm'

/*
 * Perpanjangan izin (token) tablet, 26 Des 2026. Yang dijaga: hanya memperpanjang tablet yang sama,
 * tidak pernah mendaftarkan tablet baru, dan tidak menimpa pendaftaran yang terjadi di tengah jalan.
 */
const HARI = 24 * 60 * 60 * 1000
const tablet = (isi = {}) => ({ id: 1, device_id: 'a', device_code: 'T01', device_token: 'lama', ...isi })

async function harness({ simpanan = tablet(), jawab = () => ({ device_id: 'a', device_code: 'T01', device_token: 'baru' }) } = {}) {
  const permintaan = []
  const disimpan = []
  const keadaan = { simpanan }
  const context = vm.createContext({ AbortController, setTimeout, clearTimeout, console })
  const palsu = (isi) => new vm.SyntheticModule(Object.keys(isi), function () {
    for (const [nama, nilai] of Object.entries(isi)) { this.setExport(nama, nilai) }
  }, { context })
  const source = await readFile(new URL('../src/services/api/izinTablet.js', import.meta.url), 'utf8')
  const module = new vm.SourceTextModule(source, { context })
  await module.link((specifier) => (specifier === './deviceApi'
    ? palsu({ registerDevice: async (badan, opsi) => { permintaan.push({ badan, opsi }); return jawab(keadaan) } })
    : palsu({ default: {
      getDevice: async () => keadaan.simpanan,
      saveDevice: async (device) => { disimpan.push({ ...device }); keadaan.simpanan = { id: 1, ...device } },
    } })))
  await module.evaluate()
  return { izin: module.namespace, permintaan, disimpan, keadaan }
}

test('izin diperpanjang untuk tablet yang sama', async () => {
  const h = await harness()
  assert.equal((await h.izin.perpanjangIzin()).device_token, 'baru')
  assert.deepEqual({ ...h.permintaan[0].badan }, { device_id: 'a', device_token: 'lama' })
  assert.deepEqual(h.disimpan, [{ device_id: 'a', device_code: 'T01', device_token: 'baru' }])
})

test('pemanggil bersamaan berbagi satu permintaan', async () => {
  const h = await harness()
  await Promise.all([h.izin.perpanjangIzin(), h.izin.perpanjangIzin(), h.izin.jagaIzin()])
  assert.equal(h.permintaan.length, 1)
})

test('ditolak server: null, tablet lama dibiarkan, tidak mendaftar baru', async () => {
  const h = await harness({ jawab: () => { throw Object.assign(new Error('ditolak'), { status: 401 }) } })
  assert.equal(await h.izin.perpanjangIzin(), null)
  assert.equal(h.permintaan.length, 1)
  assert.equal(h.disimpan.length, 0)
  /* Percobaan berikutnya tetap jalan. */
  await h.izin.perpanjangIzin()
  assert.equal(h.permintaan.length, 2)
})

test('tablet yang didaftarkan ulang selagi menunggu tidak ditimpa', async () => {
  const h = await harness({ jawab: (keadaan) => {
    keadaan.simpanan = tablet({ device_id: 'b', device_code: 'T02', device_token: 'pendaftaran-baru' })
    return { device_id: 'a', device_code: 'T01', device_token: 'baru' }
  } })
  assert.equal(await h.izin.perpanjangIzin(), null)
  assert.equal(h.disimpan.length, 0)
  assert.equal(h.keadaan.simpanan.device_code, 'T02')
})

test('jawaban untuk tablet lain tidak dipakai; belum terdaftar tidak bertanya', async () => {
  const lain = await harness({ jawab: () => ({ device_id: 'c', device_code: 'T09', device_token: 'x' }) })
  assert.equal(await lain.izin.perpanjangIzin(), null)
  assert.equal(lain.disimpan.length, 0)

  const kosong = await harness({ simpanan: null })
  assert.equal(await kosong.izin.perpanjangIzin(), null)
  assert.equal(await kosong.izin.jagaIzin(), null)
  assert.equal(kosong.permintaan.length, 0)
})

test('izin dijaga seminggu sekali; tablet lama tanpa tanggal langsung diperpanjang', async () => {
  const sekarang = Date.UTC(2026, 11, 26, 3)
  const umur = async (hari) => {
    const h = await harness({ simpanan: tablet({ token_at: new Date(sekarang - hari * HARI).toISOString() }) })
    await h.izin.jagaIzin({ sekarang })
    return h.permintaan.length
  }
  assert.deepEqual([await umur(0), await umur(6.9), await umur(7), await umur(40)], [0, 0, 1, 1])
  /* Jam tablet pernah maju lalu dibetulkan: tanggalnya di masa depan, jadi tidak dipercaya. */
  assert.equal(await umur(-3), 1)

  const lama = await harness()
  await lama.izin.jagaIzin({ sekarang })
  assert.equal(lama.permintaan.length, 1)
})
