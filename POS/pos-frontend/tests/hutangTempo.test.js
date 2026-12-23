import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import vm from 'node:vm'

import { buildPiutangPayload, masalahHutang, pilihanBayar } from '../src/utils/piutang.js'

/*
 * Hutang / tempo di kasir (permintaan pemilik 23 Des 2026): tombol sendiri, terpisah dari DP;
 * dibayar sekarang boleh kosong (= 0); pelanggan tempo atau orang baru (nama + No. HP) yang jadi
 * pelanggan tempo setelah ACC pemilik. Diantar + hutang = invoice, bukan COD.
 */

test('pilihan bayar per jenis nota', () => {
  assert.deepEqual(pilihanBayar('bawa'), ['lunas', 'hutang'])
  assert.deepEqual(pilihanBayar('antar'), ['lunas', 'dp', 'hutang'])
  assert.deepEqual(pilihanBayar('pesan'), ['lunas', 'dp', 'hutang'])
  assert.deepEqual(pilihanBayar('ambil'), ['lunas'])
})

const daftar = [{ id: 3, nama: 'Pak Joko', telepon: '0812-1111-2222' }]
const dasar = { dp: '', total: 50000, pelangganTempo: '', pelangganBaru: false, nama: '', telepon: '', pelanggan: daftar }

test('hutang: kosong berarti 0, pelanggan wajib dipilih', () => {
  assert.match(masalahHutang(dasar), /Pilih pelanggan tempo, atau Orang baru/)
  assert.equal(masalahHutang({ ...dasar, pelangganTempo: '3' }), '')
  assert.equal(masalahHutang({ ...dasar, pelangganTempo: '3', dp: '20000' }), '')
  assert.match(masalahHutang({ ...dasar, pelangganTempo: '3', dp: '50000' }), /pilih Lunas/)
})

test('hutang orang baru: wajib nama dan No. HP, nomor yang sudah terdaftar dipilih dari daftar', () => {
  const baru = { ...dasar, pelangganTempo: 'baru', pelangganBaru: true }
  assert.match(masalahHutang(baru), /isi nama/)
  assert.match(masalahHutang({ ...baru, nama: 'Bu Sari' }), /isi No\. HP/)
  assert.equal(masalahHutang({ ...baru, nama: 'Bu Sari', telepon: '0813 5555 6666' }), '')
  assert.match(masalahHutang({ ...baru, nama: 'Joko', telepon: '+62 812 1111 2222' }), /sudah terdaftar sebagai pelanggan tempo Pak Joko/)
})

test('payload hutang: tanda hutang, orang baru tanpa id, diantar tetap bertempo', () => {
  const umum = { total: 50000, dpMode: true, dp: '', statusBarang: 'sekarang', jatuhTempo: '2027-01-06' }
  assert.deepEqual(buildPiutangPayload({ ...umum, delivery: false, pelangganId: '3', hutang: true }), {
    dibayar: 0, status_barang: 'bawa', jatuh_tempo: '2027-01-06', pelanggan_id: 3, hutang: true, pelanggan_baru: false,
  })
  assert.deepEqual(buildPiutangPayload({ ...umum, delivery: true, pelangganId: 'baru', hutang: true, pelangganBaru: true }), {
    dibayar: 0, status_barang: 'antar', jatuh_tempo: '2027-01-06', pelanggan_id: null, hutang: true, pelanggan_baru: true,
  })
  // COD (bukan hutang) tetap tanpa jatuh tempo dan tanpa tanda hutang.
  assert.deepEqual(buildPiutangPayload({ ...umum, dp: '0', delivery: true, pelangganId: '' }), {
    dibayar: 0, status_barang: 'antar', jatuh_tempo: null, pelanggan_id: null,
  })
})

const context = vm.createContext({ console, Intl })
let receipt = null
async function loadReceipt() {
  if (receipt) {
    return receipt
  }
  const escpos = new vm.SourceTextModule(await readFile(new URL('../src/services/printer/escpos.js', import.meta.url), 'utf8'), { context })
  await escpos.link(() => { throw new Error('unexpected import') })
  await escpos.evaluate()
  receipt = new vm.SourceTextModule(await readFile(new URL('../src/services/printer/receipt.js', import.meta.url), 'utf8'), { context })
  await receipt.link((specifier) => {
    if (specifier === './escpos') {
      return escpos
    }
    throw new Error(`unexpected import ${specifier}`)
  })
  await receipt.evaluate()
  return receipt
}

function nota(piutang, lain = {}) {
  return {
    transaction_id: 'T01-000009', transaction_time: '2026-12-23T10:00:00+07:00', cashier_name: 'Sari',
    fulfillment: 'delivery',
    items: [{ item_name: 'Semen Padang', variant: '50 kg', quantity: 1, unit_price: 50000, discount: 0, subtotal: 50000 }],
    item_amount: 50000, shipping_amount: 0, total_amount: 50000, payment_method: 'cash', payment_amount: 0,
    change_amount: 0, cust_name: 'Bu Sari', phone_no: '081355556666', piutang, ...lain,
  }
}

test('struk hutang diantar: NOTA TEMPO, sisa tagihan + jatuh tempo, tanpa COD dan tanpa baris bayar 0', async () => {
  const { buildReceiptLines, buildDeliverySlipLines, receiptWidthIssues } = (await loadReceipt()).namespace
  const n = nota({ dibayar: 0, status_barang: 'antar', jatuh_tempo: '2027-01-06', hutang: true, pelanggan_baru: true })
  const lines = buildReceiptLines(n, {})
  const teks = lines.map((l) => l.text).join('\n')
  assert.match(teks, /NOTA TEMPO - BELUM LUNAS/)
  assert.match(teks, /SISA TAGIHAN\s+50\.000/)
  assert.match(teks, /Jatuh tempo/)
  assert.doesNotMatch(teks, /COD|TAGIH DI TEMPAT/)
  assert.doesNotMatch(teks, /Bayar CASH|Kembali|DP CASH/i)
  assert.equal(receiptWidthIssues(lines).length, 0)
  assert.doesNotMatch(buildDeliverySlipLines(n, {}).map((l) => l.text).join('\n'), /TAGIH DI TEMPAT/)
  // Dibayar sebagian: tercetak "Dibayar", bukan "DP".
  const sebagian = buildReceiptLines(nota({ dibayar: 20000, status_barang: 'bawa', jatuh_tempo: '2027-01-06', hutang: true },
    { payment_amount: 20000, fulfillment: 'pickup' }), {}).map((l) => l.text).join('\n')
  assert.match(sebagian, /Dibayar CASH\s+20\.000/)
  assert.match(sebagian, /SISA TAGIHAN\s+30\.000/)
})
