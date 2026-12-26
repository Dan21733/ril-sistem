import assert from 'node:assert/strict'
import test from 'node:test'

import { jedaKembali, pesanSalinan, sebabSalinan } from '../src/utils/salinanKatalog.js'

test('sebab salinan dibaca dari kode jawaban server', () => {
  assert.deepEqual([null, 502, 503, 504].map(sebabSalinan), ['putus', 'putus', 'putus', 'putus'])
  assert.deepEqual([401, 403].map(sebabSalinan), ['ditolak', 'ditolak'])
  assert.deepEqual([400, 404, 500].map(sebabSalinan), ['galat', 'galat', 'galat'])
})

test('server dicoba rapat di awal, lalu jarang; server bermasalah tidak dihujani', () => {
  assert.deepEqual([0, 1, 2, 3, 50].map((n) => jedaKembali(n)), [3000, 5000, 10000, 15000, 15000])
  assert.deepEqual([0, 1, 9].map((n) => jedaKembali(n, 'galat')), [3000, 60000, 60000])
  assert.equal(jedaKembali(4, 'ditolak'), 60000)
})

test('kalimatnya menyebut keadaan sebenarnya, juga saat tablet belum punya salinan', () => {
  assert.match(pesanSalinan({ umur: '6 jam lalu' }), /^Mode offline: .*disinkronkan 6 jam lalu/)
  assert.match(pesanSalinan(), /katalog perangkat belum tersimpan/)
  assert.equal(
    pesanSalinan({ sebab: 'ditolak', kode: 401, umur: '2 jam lalu' }),
    'Server menolak tablet ini (kode 401). Daftar dari salinan 2 jam lalu; harga dan stok bisa sudah berubah. Kabari pemilik.',
  )
  assert.equal(
    pesanSalinan({ sebab: 'galat', kode: 500 }),
    'Server sedang bermasalah (kode 500). Daftar barang belum bisa ditampilkan. Kabari pemilik.',
  )
})
