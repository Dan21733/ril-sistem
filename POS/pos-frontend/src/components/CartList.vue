<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { createUuid } from '../services/id'
import { compressProofImage } from '../services/image/compressProofImage'
import {
  deletePaymentProof,
  getPaymentProof,
  savePaymentProof,
} from '../services/storage/paymentProofRepository'
import { findWorkerNameByPin } from '../services/workers/workerDirectory'
import { DEFAULT_SUGGESTION_COUNT, suggestCashAmounts } from '../utils/cashSuggestion'
import { shouldCloseCheckoutModal } from '../utils/checkoutModal'
import { PRICE_RANGE_PROBLEM, cartItemPriceProblem } from '../utils/priceRange'
import { catat } from '../services/catatan'
import { QUICK_DISCOUNTS, discountedPrice, parsePercent, percentOff } from '../utils/discount'
import { STATUS_BARANG, buildPiutangPayload, dpRules, dueDateFrom, masalahBayar, masalahHutang, metodeBayarRapi, minimalDp, perluTempo, pilihanBayar, statusNota } from '../utils/piutang'
import { groupByOwner } from '../utils/pecahNota'
import vModalFocus from '../directives/modalFocus'
import { akhiranSatuan, angkaJumlah, bacaJumlah, hargaPerSatuan, hargaTersimpan, jualPerRupiah, langkahJumlah, pakaiSatuan, teksJumlah, totalPas } from '../utils/satuan'
import {
  digitsOnly,
  formatRupiahInput,
  preventNonNumericInput,
} from '../utils/rupiahInput'
import {
  FLOOR_CODE_LEGEND,
  FLOOR_CODE_MNEMONIC,
  floorCodeFor,
  isRoundedFloorCode,
} from '../utils/floorCode'

const props = defineProps({
  cartItems: {
    type: Array,
    required: true,
  },
  checkoutStatus: {
    type: String,
    default: 'idle',
  },
  checkoutMessage: {
    type: String,
    default: '',
  },
  checkoutResult: {
    type: Object,
    default: null,
  },
  pendingReceipt: {
    type: Object,
    default: null,
  },
  retryAfterSeconds: {
    type: Number,
    default: 0,
  },
  /* Status bukti transfer, terpisah dari status notanya (bagian 7.2). */
  proofSyncMessage: {
    type: String,
    default: '',
  },
  /*
   * Antrean multi-nota dan hasil batch tidak lagi diterima di sini: sejak
   * 2026-10-09 notifikasi dan aksinya tinggal di modal Riwayat Nota supaya
   * kolom keranjang tidak kehilangan tinggi (permintaan pemilik). Kontraknya
   * sama, hanya pemilik tampilannya yang pindah.
   */
})

const emit = defineEmits([
  'increase',
  'decrease',
  'remove',
  'clear',
  'update-quantity',
  'update-price',
  'complete-transaction',
  'checkout-finished',
])

/*
 * Sisa versi lama: nama kasir dulu diketik dan disimpan di localStorage.
 * Dibersihkan supaya tidak ada nama basi yang mengesankan kasir masih terisi.
 */
/* Lebar yang sama dengan satu-kolom checkout (`@media (max-width: 900px)` di
   bawah): di layar kecil hanya tiga saran yang muat rapi (permintaan pemilik,
   2026-10-14). */
const NARROW_CASH_MEDIA_QUERY = '(max-width: 900px)'
const NARROW_CASH_SUGGESTION_COUNT = 3

const isNarrowCashLayout = ref(false)
let cashMediaQueryList = null

/*
 * Tablet tegak (lebar <= 900px, sama dengan ambang di atas): keranjang jadi
 * panel bawah yang dilipat (permintaan pemilik, 2026-11-06). Terlipat = hanya
 * judul, jumlah barang, total, dan BAYAR; daftar barang tetap luas untuk
 * mencari. Ketuk judul "Keranjang" untuk menaikkan panel (barang bisa
 * digulir di dalamnya), ketuk lagi untuk menurunkan. Layar mendatar tidak
 * terpengaruh: keranjang tetap kolom kanan penuh.
 */
const keranjangTerbuka = ref(false)
const keranjangTerlipat = computed(() => isNarrowCashLayout.value && !keranjangTerbuka.value)

function toggleKeranjang() {
  if (isNarrowCashLayout.value) keranjangTerbuka.value = !keranjangTerbuka.value
}

function syncCashLayout() {
  isNarrowCashLayout.value = Boolean(cashMediaQueryList?.matches)
}

onMounted(() => {
  try {
    localStorage.removeItem('cashierName')
  } catch {
    /* Penyimpanan diblokir: tidak ada yang perlu dibersihkan. */
  }
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    cashMediaQueryList = window.matchMedia(NARROW_CASH_MEDIA_QUERY)
    syncCashLayout()
    if (typeof cashMediaQueryList.addEventListener === 'function') {
      cashMediaQueryList.addEventListener('change', syncCashLayout)
    } else if (typeof cashMediaQueryList.addListener === 'function') {
      cashMediaQueryList.addListener(syncCashLayout)
    }
  }
})

/* ========================================
   CHECKOUT STATE
======================================== */

/*
 * Tiga langkah saja sejak permintaan pemilik 2026-09-29:
 *
 *   1. Konfirmasi Pesanan
 *   2. Pengambilan + metode bayar + pembayaran (satu layar)
 *   3. PIN Kasir
 */
const STEP_ORDER = 1
const STEP_PAYMENT = 2
const STEP_PIN = 3

const showConfirmation = ref(false)

const checkoutStep = ref(STEP_ORDER)

const transitionDirection = ref('forward')

const deliveryMethod = ref('')

const shippingCost = ref('')

/*
 * Data pelanggan per nota (keputusan pemilik 2026-10-14, CUSTOMER_DESIGN.md):
 * nama wajib diisi untuk penjualan baru, No. HP opsional. Pola HP sama
 * dengan yang ditegakkan serializer backend supaya pesan kasir konsisten.
 */
const customerName = ref('')
const customerPhone = ref('')
const CUSTOMER_PHONE_PATTERN = /^\+?[0-9][0-9\s()-]*$/
const CUSTOMER_PHONE_MAX_LENGTH = 20

const isCustomerPhoneValid = computed(() => {
  const phone = customerPhone.value.trim()
  return !phone
    || (phone.length <= CUSTOMER_PHONE_MAX_LENGTH && CUSTOMER_PHONE_PATTERN.test(phone))
})

const paymentMethod = ref('')

const cashReceived = ref('')

/*
 * Bayar campur (keputusan pemilik 2026-11-12): uang diterima per metode, urutan
 * isi bebas. Kembalian selalu tunai dari laci, boleh juga kalau pembeli transfer
 * lebih. Metode yang tampil diatur pemilik (Aturan kasir), salinannya ikut aturan DP.
 */
const campurTunai = ref('')
const campurTransfer = ref('')
const campurEdc = ref('')
const LABEL_METODE = { cash: 'Cash', edc: 'EDC', bank_transfer: 'Bank Transfer', campur: 'Campur' }

/*
 * DP & barang belum dibawa (rancangan DP 2026-10-31, fase 2). `dpMode` = bayar
 * sebagian; `statusBarang` 'sekarang' berarti dibawa/diantar seperti biasa.
 * Aturan (persen minimal, jatuh tempo, pelanggan tempo) dibaca dari salinan di
 * perangkat setiap kali modal dibuka, jadi tetap jalan offline.
 */
const dpMode = ref(false)
/* Hutang / tempo (23 Des 2026): tombol sendiri, terpisah dari DP. dpMode ikut menyala (bayar kurang dari total). */
const hutangMode = ref(false)
const dpAmount = ref('')
const statusBarang = ref('sekarang')
const pelangganTempoId = ref('')
const jatuhTempo = ref('')
const aturanDp = ref(dpRules())

/*
 * Keranjang campur barang toko + barang titipan dipecah jadi beberapa nota
 * (titipan fase 2). Keputusan pemilik 2026-11-02: keranjang campur tidak
 * boleh DP dan barangnya dibawa/diantar sekarang.
 */
const ownerGroups = computed(() => groupByOwner(props.cartItems))
const isMixedCart = computed(() => ownerGroups.value.length > 1)
const mixedOwnerNames = computed(() => ownerGroups.value
  .filter((group) => group.owner !== null).map((group) => group.nama).join(', '))

watch(isMixedCart, (mixed) => {
  if (mixed) {
    dpMode.value = false
    hutangMode.value = false
    statusBarang.value = 'sekarang'
  }
})

function resetDp() {
  dpMode.value = false
  hutangMode.value = false
  dpAmount.value = ''
  statusBarang.value = 'sekarang'
  pelangganTempoId.value = ''
  jatuhTempo.value = ''
}

const cashierPin = ref('')
const completing = ref(false)
const isRetry = computed(() => ['retryable', 'rate_limited'].includes(props.checkoutStatus))

/*
 * Blok hasil transaksi yang sukses, nomor nota, status cetak, dan tombol cetak
 * ulang sudah pindah ke Riwayat Nota (permintaan pemilik, 2026-10-10). Yang
 * tinggal di kolom keranjang hanya pesan yang menghalangi penjualan berikutnya
 * plus status bukti transfer nota terakhir yang belum terkirim.
 */
const cartFeedbackVisible = computed(() => Boolean(
  props.proofSyncMessage
  || (props.checkoutStatus !== 'success' && props.checkoutMessage),
))

const cartFeedbackIsProofOnly = computed(() => (
  props.checkoutStatus === 'success' || !props.checkoutMessage
))

/* ========================================
   NAMA KASIR DARI PIN

   Nama kasir tidak lagi diketik (KEPUTUSAN-10): ia diambil dari worker yang
   memiliki PIN, lewat daftar kasir yang disimpan tablet (services/workers/).
   Selama PIN belum lengkap atau belum cocok, nama dibiarkan kosong — nota yang
   dicetak tanpa nama lebih baik daripada nota yang mencetak nama yang salah.
======================================== */

const resolvedCashierName = ref('')
const pendingReceiptName = computed(() => props.pendingReceipt?.cashier_name || '')

/*
 * Hasil pencocokan bcrypt, terpisah dari namanya: inilah bukti bahwa perangkat
 * ini sendiri mengenali PIN-nya. Dipakai `App.vue` untuk memutuskan nota boleh
 * dicetak sekarang (PIN sudah membuktikan transaksinya final) atau harus
 * menunggu server menerima transaksinya (permintaan pemilik, 2026-09-30).
 */
const cashierPinMatched = ref(false)

/* Ketikan yang lebih baru membatalkan hasil pencarian yang lama. */
let cashierLookupToken = 0

async function resolveCashier(pin) {
  const submitted = String(pin ?? '')
  const token = (cashierLookupToken += 1)

  if (!/^\d{6}$/.test(submitted)) {
    resolvedCashierName.value = ''
    cashierPinMatched.value = false

    return { name: '', matched: false }
  }

  let name

  try {
    name = (await findWorkerNameByPin(submitted)) || ''
  } catch {
    name = ''
  }

  if (token !== cashierLookupToken) {
    return { name: resolvedCashierName.value, matched: cashierPinMatched.value }
  }

  resolvedCashierName.value = name
  cashierPinMatched.value = Boolean(name)

  return { name, matched: Boolean(name) }
}

/*
 * Pencarian dijalankan begitu 6 digit terisi, bukan saat tombol ditekan: kasir
 * melihat namanya lebih dulu dan bisa mengganti PIN sebelum nota tercetak.
 */
watch(cashierPin, (pin) => {
  void resolveCashier(pin)
})

/* Perangkat ini belum mengenal PIN tersebut (daftar kasir kosong atau basi). */
const cashierPinUnknown = computed(
  () => cashierPin.value.length === 6 && !cashierPinMatched.value,
)

/* ========================================
   KODE HARGA FLOOR
======================================== */

/*
 * Kasir melihat harga floor sebagai kode, bukan angka, karena layar ini juga
 * terlihat pelanggan (utils/floorCode.js).
 */
function floorCode(item) {
  return floorCodeFor(hargaPerSatuan(item.floor_price, item))
}

/*
 * Hanya sebagian harga yang perlu dibulatkan (misalnya 1.405.700); catatan
 * tanda "~" baru muncul kalau di keranjang memang ada kode seperti itu.
 */
const hasRoundedFloorCode = computed(() =>
  props.cartItems.some((item) => isRoundedFloorCode(floorCode(item))),
)

/*
 * Bukti transfer disimpan di Dexie sejak foto dipilih (KEPUTUSAN-4, bagian
 * 7.1), jadi yang dipegang komponen ini adalah `proof_id`, bukan berkas di
 * memori. `transferProofPreview` hanya URL pratinjau dari blob tersimpan.
 */
const transferProofId = ref(null)
/* Kapan layar bayar dibuka, untuk catatan lama bayar (services/catatan.js). */
let bayarDibukaMs = 0

const transferProofPreview = ref('')

const transferProofBusy = ref(false)

const transferProofError = ref('')

let transferProofPreviewUrl = ''

/* ========================================
   TOTAL PRICE
======================================== */

const totalPrice = computed(() => {
  return props.cartItems.reduce((total, item) => {
    return total + Number(item.unit_price ?? item.price) * Number(item.quantity)
  }, 0)
})

/*
 * Baris yang dijual di bawah pricelist (permintaan pemilik, 2026-11-24): di Konfirmasi Pesanan
 * harga pricelist tampil dicoret di samping harga jual, supaya sales bisa menunjukkan potongannya
 * ke pembeli dan menyalin harga sebelum potongan ke nota tulis tangan.
 */
function dipotong(item) {
  const pricelist = Number(item.price)
  const jual = Number(item.unit_price ?? item.price)
  return Number.isFinite(pricelist) && Number.isFinite(jual) && jual < pricelist
}

/*
 * Total potongan dari pricelist (permintaan pemilik, 2026-11-06): selisih harga
 * pricelist (`price`) dengan harga jual (`unit_price`) dikali jumlah, hanya
 * yang dijual lebih murah. Ditampilkan supaya pembeli melihat hematnya.
 * Contoh: A pricelist 50.000 dijual 48.000, B 100.000 dijual 80.000 = 22.000.
 */
const totalPotongan = computed(() => {
  return props.cartItems.reduce((total, item) => {
    const pricelist = Number(item.price)
    const jual = Number(item.unit_price ?? item.price)
    if (!Number.isFinite(pricelist) || !Number.isFinite(jual) || jual >= pricelist) return total
    return total + (pricelist - jual) * Number(item.quantity)
  }, 0)
})

const totalQuantity = computed(() => {
  return props.cartItems.reduce((total, item) => total + Number(item.quantity), 0)
})

const hasValidCashierPin = computed(() => cashierPin.value.length === 6)

/*
 * Harga di bawah floor (keputusan pemilik 2026-10-17): boleh, asal disetujui.
 * Pilihannya dua: PIN penyetuju (karyawan yang ditandai pemilik di master),
 * atau "tidak ada penyetuju" sehingga nota dikirim untuk ACC pemilik di master
 * (Nota perlu ACC). PIN penyetuju diperiksa server, bukan di tablet.
 */
const approverPin = ref('')
const mintaAcc = ref(false)

const needsFloorApproval = computed(() => props.cartItems.some(
  (item) => cartItemPriceProblem(item) === PRICE_RANGE_PROBLEM.BELOW,
))

/* Tempo/DP kurang (21 Des 2026): PIN super admin di sini langsung menyetujui piutangnya,
   tanpa menunggu ACC di master. Boleh kosong: piutang tetap menunggu ACC pemilik. */
/* Hutang / tempo (23 Des 2026) juga invoice: super admin boleh menyetujui di tablet, kosong = tunggu ACC pemilik. */
const perluPenyetuju = computed(() => needsFloorApproval.value || dpBelowMinimal.value
  || (hutangMode.value && dpSisa.value > 0))

const floorApprovalReady = computed(() => !needsFloorApproval.value
  || isRetry.value || approverPin.value.length === 6 || mintaAcc.value)

function updateApproverPin(event) {
  approverPin.value = event.target.value.replace(/\D/g, '').slice(0, 6)
  if (approverPin.value) {
    mintaAcc.value = false
  }
}

const isEditingLocked = computed(() => completing.value ||
  ['restoring', 'submitting', 'conflict', 'review']
    .includes(props.checkoutStatus)
  /*
   * Cooldown PIN lokal (App.vue) hanya menahan selama hitungannya berjalan:
   * begitu sisa waktunya nol, kolom dan tombolnya terbuka lagi tanpa perlu
   * status baru dari induk.
   */
  || (props.checkoutStatus === 'pin_cooldown' && props.retryAfterSeconds > 0),
)

/* ========================================
   FINAL TOTAL
======================================== */

const finalTotal = computed(() => {
  const shipping = deliveryMethod.value === 'delivery' ? Number(shippingCost.value || 0) : 0

  return totalPrice.value + shipping
})

/* ========================================
   CHANGE
======================================== */

/* Yang harus diterima kasir hari ini: total, atau DP kalau bayar sebagian. */
const metodeAktif = computed(() => metodeBayarRapi(aturanDp.value.metode_bayar))

const campurBayar = computed(() => [
  { method: 'bank_transfer', amount: Number(campurTransfer.value || 0) },
  { method: 'edc', amount: Number(campurEdc.value || 0) },
  { method: 'cash', amount: Number(campurTunai.value || 0) },
].filter((p) => p.amount > 0))

const campurDiterima = computed(() => campurBayar.value.reduce((sum, p) => sum + p.amount, 0))

const perluBuktiTransfer = computed(() => paymentMethod.value === 'bank_transfer'
  || (paymentMethod.value === 'campur' && Number(campurTransfer.value || 0) > 0))

watch(metodeAktif, (aktif) => {
  if (paymentMethod.value && !aktif.includes(paymentMethod.value)) {
    paymentMethod.value = ''
  }
})

const CAMPUR_ISIAN = { tunai: campurTunai, transfer: campurTransfer, edc: campurEdc }

function updateCampur(nama, event) {
  CAMPUR_ISIAN[nama].value = digitsOnly(event.target.value)
}

const amountDue = computed(() => (
  dpMode.value ? Math.min(Number(dpAmount.value || 0), finalTotal.value) : finalTotal.value
))

const dpMinimal = computed(() => minimalDp(props.cartItems, aturanDp.value.dp_minimal_persen))

const dpSisa = computed(() => Math.max(0, finalTotal.value - amountDue.value))

/*
 * Aturan bayar per jenis nota (SOP 12 Nov 2026, utils/piutang.js): dibawa = lunas
 * (sebagian hanya invoice pelanggan tempo), COD = bayar 0..lunas + wajib No. HP
 * dan tidak di daftar hitam, titip di toko = lunas, pesanan = DP minimal.
 */
const statusEfektif = computed(() => statusNota(statusBarang.value, deliveryMethod.value === 'delivery'))
const isCod = computed(() => dpMode.value && !hutangMode.value && statusEfektif.value === 'antar')
const pilihanBayarNota = computed(() => pilihanBayar(statusEfektif.value))
const pelangganBaru = computed(() => hutangMode.value && pelangganTempoId.value === 'baru')
/* Hutang tanpa uang masuk: metode pembayaran tidak perlu dipilih. */
const tanpaBayar = computed(() => hutangMode.value && amountDue.value === 0)

/* Pilihan pelanggan tempo (invoice, ACC pemilik) muncul hanya kalau aturannya membutuhkan. */
const dpBelowMinimal = computed(() => !hutangMode.value && perluTempo({
  status: statusEfektif.value, dpMode: dpMode.value, dp: dpAmount.value, minimal: dpMinimal.value,
}))

const dpProblem = computed(() => {
  if (dpMode.value && hutangMode.value) {
    return masalahHutang({
      dp: dpAmount.value,
      total: finalTotal.value,
      pelangganTempo: pelangganTempoId.value,
      pelangganBaru: pelangganBaru.value,
      nama: customerName.value,
      telepon: customerPhone.value,
      pelanggan: aturanDp.value.pelanggan,
    })
  }
  return masalahBayar({
    status: statusEfektif.value,
    dpMode: dpMode.value,
    dp: dpAmount.value,
    total: finalTotal.value,
    minimal: dpMinimal.value,
    pelangganTempo: pelangganTempoId.value,
    telepon: customerPhone.value,
    daftarHitam: aturanDp.value.daftar_hitam || [],
  })
})

/* Titip di toko wajib lunas: pilihan bayar sebagian ditutup. */
watch(statusBarang, (status) => {
  if (status === 'ambil' && dpMode.value) {
    dpMode.value = false
    hutangMode.value = false
  }
})

watch(tanpaBayar, (kosong) => {
  if (isEditingLocked.value) {
    return
  }
  if (kosong) {
    paymentMethod.value = 'cash'
    cashReceived.value = '0'
  } else if (paymentMethod.value === 'cash' && cashReceived.value === '0') {
    /* Isian otomatis untuk Rp 0 tadi dilepas: ada uang dibayar, kasir memilih metode sendiri seperti biasa. */
    paymentMethod.value = ''
    cashReceived.value = ''
  }
})

/* Jenis nota berubah saat bayar sebagian aktif: isi ulang dengan bawaan jenis barunya
   (COD 0, lainnya DP minimal), supaya angka DP lama tidak terbawa ke COD. Pilihan yang tidak
   tersedia untuk jenis barunya (mis. DP saat jadi dibawa) kembali ke Lunas. Hutang tetap. */
watch(statusEfektif, (status, sebelum) => {
  if (!dpMode.value || status === sebelum || isEditingLocked.value) {
    return
  }
  const pilihan = pilihanBayar(status)
  if (hutangMode.value) {
    if (!pilihan.includes('hutang')) {
      dpMode.value = false
      hutangMode.value = false
    }
    return
  }
  if (!pilihan.includes('dp')) {
    dpMode.value = false
    return
  }
  dpAmount.value = status === 'antar' ? '0' : String(dpMinimal.value)
})

const piutangPayload = computed(() => buildPiutangPayload({
  total: finalTotal.value,
  dpMode: dpMode.value,
  dp: dpAmount.value,
  statusBarang: statusBarang.value,
  delivery: deliveryMethod.value === 'delivery',
  pelangganId: pelangganTempoId.value,
  jatuhTempo: jatuhTempo.value,
  hutang: hutangMode.value,
  pelangganBaru: pelangganBaru.value,
}))

/* Cara bayar: 'lunas', 'dp' (DP pesanan / COD), atau 'hutang' (Hutang / tempo, 23 Des 2026). */
function setBayar(mode) {
  if (isEditingLocked.value) {
    return
  }
  if (mode !== 'lunas' && statusBarang.value === 'ambil') {
    return
  }
  const sebelum = hutangMode.value ? 'hutang' : dpMode.value ? 'dp' : 'lunas'
  dpMode.value = mode !== 'lunas'
  hutangMode.value = mode === 'hutang'
  if (dpMode.value && !jatuhTempo.value) {
    jatuhTempo.value = dueDateFrom(aturanDp.value.jatuh_tempo_hari)
  }
  if (mode === 'hutang' && sebelum !== 'hutang') {
    /* Hutang: dibayar sekarang kosong = 0. */
    dpAmount.value = ''
  }
  if (mode === 'dp' && (sebelum !== 'dp' || dpAmount.value === '')) {
    /* COD: bawaan 0 (semua ditagih di tempat); pesanan: DP minimal. */
    dpAmount.value = statusEfektif.value === 'antar' ? '0' : String(dpMinimal.value)
  }
}

function updateDpAmount(event) {
  if (isEditingLocked.value) {
    return
  }
  dpAmount.value = digitsOnly(event.target.value)
}

function pickPelangganTempo(event) {
  pelangganTempoId.value = event.target.value
  const pelanggan = aturanDp.value.pelanggan.find((c) => String(c.id) === String(event.target.value))
  if (pelanggan) {
    if (!customerName.value.trim()) {
      customerName.value = pelanggan.nama
    }
    if (!customerPhone.value.trim() && pelanggan.telepon) {
      customerPhone.value = pelanggan.telepon
    }
  }
}

const changeAmount = computed(() => {
  const received = paymentMethod.value === 'campur' ? campurDiterima.value : Number(cashReceived.value || 0)

  if (received < amountDue.value) {
    return 0
  }

  return received - amountDue.value
})

/* ========================================
   SARAN NOMINAL UANG TUNAI

   Satu tap mengisi kolom "Uang Diterima". Saran disusun dari kombinasi uang
   rupiah yang beredar (utils/cashSuggestion.js); semua saran selalu >= total,
   jadi tombol ini tidak pernah membuat transaksi gagal validasi.

   Empat tombol di layar lebar (permintaan pemilik, 2026-10-09), yaitu bawaan
   modul (`DEFAULT_SUGGESTION_COUNT`); tiga tombol di layar kecil
   (permintaan pemilik, 2026-10-14) supaya muat tanpa memadatkan baris.
   Sebelumnya komponen meminta 8, dan untuk total 307.000 itu menampilkan
   keenam nominal yang mungkin sekaligus.
======================================== */

const suggestedCashAmounts = computed(() => {
  if (paymentMethod.value !== 'cash' || amountDue.value <= 0) {
    return []
  }

  return suggestCashAmounts(amountDue.value, {
    max: isNarrowCashLayout.value
      ? NARROW_CASH_SUGGESTION_COUNT
      : DEFAULT_SUGGESTION_COUNT,
  })
})

function fillCashReceived(amount) {
  if (isEditingLocked.value) {
    return
  }

  cashReceived.value = String(amount)
}

/* ========================================
   FORMAT PRICE
======================================== */

function formatPrice(price) {
  return new Intl.NumberFormat('id-ID', {
    style: 'currency',
    currency: 'IDR',
    maximumFractionDigits: 0,
  }).format(Number(price))
}

/* ========================================
   QUANTITY
======================================== */

function increaseQuantity(item) {
  emit('increase', item)
}

function decreaseQuantity(item) {
  emit('decrease', item)
}

function updateQuantity(item, event) {
  /* Barang meteran/kiloan: ketikan "1,5" (m) jadi jumlah tersimpan 15 (utils/satuan.js). */
  const quantity = pakaiSatuan(item)
    ? (bacaJumlah(event.target.value, item) ?? item.quantity)
    : event.target.value
  if (pakaiSatuan(item)) {
    event.target.value = angkaJumlah(quantity, item)
  }
  emit('update-quantity', { item, quantity })
}

/*
 * Kolom harga satuan menampilkan angka bertitik ribuan seperti kolom uang lain
 * (audit tampilan, 2026-10-09): "95000" dan "950000" hanya beda satu nol, dan
 * itu uang. Nilai yang dikirim tetap digit polos lewat `digitsOnly`.
 */
function formatCartPriceInput(event) {
  event.target.value = formatRupiahInput(event.target.value)
}

function updatePrice(item, event) {
  const input = event.target
  /* Harga diketik per satuan (Rp/m untuk barang meteran); disimpan per kelipatan. */
  const price = Number(digitsOnly(input.value))
  const ceilingPrice = Number(hargaPerSatuan(item.price, item))

  /*
   * Di bawah floor boleh diketik sampai 0, termasuk barang harga pas
   * (permintaan pemilik 7 Des 2026): baris ditandai merah dan butuh
   * persetujuan saat bayar. Yang tetap ditolak hanya di atas pricelist dan
   * barang yang pricelist-nya belum ada.
   */
  if (
    item.price == null ||
    !Number.isSafeInteger(price) ||
    !Number.isSafeInteger(ceilingPrice) ||
    price < 0 ||
    price > ceilingPrice
  ) {
    /*
     * Pesan tidak boleh memuat angka floor/ceiling: layar kasir terlihat
     * pelanggan, jadi batas harga cukup disebut tanpa angka.
     */
    input.setCustomValidity(
      item.price == null
        ? 'Harga pricelist belum tersedia.'
        : 'Harga di atas harga pricelist.',
    )
    input.reportValidity()
    input.value = formatRupiahInput(hargaPerSatuan(item.unit_price ?? item.price ?? '', item))
    return
  }

  input.setCustomValidity('')
  emit('update-price', { item, price: hargaTersimpan(price, item) })
}

/* ========================================
   DISKON PERSEN
======================================== */

const discountOpenId = ref(null)

function toggleDiscount(item) {
  discountOpenId.value = discountOpenId.value === item.cartId ? null : item.cartId
}

function formatPercent(persen) {
  return String(persen).replace('.', ',')
}

function applyDiscount(item, persen) {
  /* Pembulatan diskon dihitung pada harga per satuan (Rp/m), bukan per 0,1 m. */
  const harga = discountedPrice(hargaPerSatuan(item.price, item), persen)
  if (harga == null || isEditingLocked.value) {
    return
  }
  emit('update-price', { item, price: hargaTersimpan(harga, item) })
  discountOpenId.value = null
}

function applyCustomDiscount(item, event) {
  const input = event.target
  const persen = parsePercent(input.value)
  if (input.value.trim() === '') {
    return
  }
  if (persen == null) {
    input.setCustomValidity('Isi angka persen 0 sampai 100, misalnya 7 atau 2,5.')
    input.reportValidity()
    return
  }
  input.setCustomValidity('')
  applyDiscount(item, persen)
}

/*
 * Isian rupiah di panel diskon (9 Nov 2026). Barang meteran/kiloan: "Beli Rp 5.000" ->
 * jumlah dihitung, harga satuan turun sedikit supaya total pas. Barang biasa: "Total Rp"
 * untuk tawar total pas, jumlah tetap. Harga di bawah floor tetap butuh persetujuan.
 */
function applyRupiah(item, event) {
  const input = event.target
  if (input.value.trim() === '' || isEditingLocked.value) {
    return
  }
  const rupiah = Number(digitsOnly(input.value))
  const hasil = pakaiSatuan(item) ? jualPerRupiah(rupiah, item) : totalPas(rupiah, item)
  if (!hasil) {
    input.setCustomValidity(pakaiSatuan(item) ? 'Isi rupiah yang dibeli.' : 'Total di atas harga pricelist.')
    input.reportValidity()
    return
  }
  input.setCustomValidity('')
  if (hasil.quantity !== Number(item.quantity)) {
    emit('update-quantity', { item, quantity: hasil.quantity })
  }
  emit('update-price', { item, price: hasil.unit_price })
  input.value = ''
  discountOpenId.value = null
}

function openRetryCheckout() {
  retryTransaction()
}

function retryTransaction() {
  if (props.checkoutStatus !== 'retryable' && props.checkoutStatus !== 'rate_limited') {
    return
  }

  if (props.checkoutStatus === 'rate_limited' && props.retryAfterSeconds > 0) {
    return
  }

  emit('complete-transaction', {})
}

watch(() => props.pendingReceipt, (sale) => {
  if (!sale) {
    return
  }
  deliveryMethod.value = sale.fulfillment
  shippingCost.value = String(sale.shipping_amount || 0)
  customerName.value = sale.cust_name || ''
  customerPhone.value = sale.phone_no || ''
  paymentMethod.value = sale.payment_method
  cashReceived.value = String(sale.payment_amount)
  const bagian = Object.fromEntries((sale.payments || []).map((p) => [p.method, String(p.amount)]))
  campurTunai.value = bagian.cash || ''
  campurTransfer.value = bagian.bank_transfer || ''
  campurEdc.value = bagian.edc || ''

  resolvedCashierName.value = sale.cashier_name || ''
  const piutang = sale.piutang || null
  dpMode.value = Boolean(piutang && Number(piutang.dibayar) < Number(sale.total_amount))
  hutangMode.value = dpMode.value && Boolean(piutang?.hutang)
  dpAmount.value = piutang ? String(piutang.dibayar) : ''
  statusBarang.value = piutang && ['ambil', 'pesan'].includes(piutang.status_barang) ? piutang.status_barang : 'sekarang'
  pelangganTempoId.value = piutang?.pelanggan_baru ? 'baru' : piutang?.pelanggan_id ? String(piutang.pelanggan_id) : ''
  jatuhTempo.value = piutang?.jatuh_tempo || ''
}, { immediate: true })

watch(() => props.checkoutStatus, (status, previousStatus) => {
  if (status === 'success') {
    cashierPin.value = ''
    /*
     * Nama pelanggan tidak boleh bocor ke penjualan berikutnya: nota baru
     * berarti pelanggan baru, dan nama basi yang tercetak salah lebih
     * berbahaya daripada mengetik ulang (CUSTOMER_DESIGN.md).
     */
    customerName.value = ''
    customerPhone.value = ''
    resetDp()
    /*
     * Bukti sudah dikaitkan ke nota oleh App.vue, jadi fungsi ini hanya
     * mereset tampilan — record-nya tetap menunggu giliran diunggah.
     */
    void discardUnusedTransferProof()
    showConfirmation.value = false
  } else if (status !== 'submitting') {
    if (status === 'pending' || status === 'unknown' || status === 'syncing') {
      return
    }
    if (status === 'idle') {
      /*
       * Nota sebelumnya selesai lewat jalur apa pun (pending, review, antrean):
       * bukti yang sudah menempel padanya tidak boleh terbawa ke nota berikut.
       */
      void lepasBuktiTerpakai()
    }
    if (status === 'idle' && ['submitting', 'restoring'].includes(previousStatus)) {
      /*
       * Jalur offline: nota (beserta buktinya) sudah masuk antrean dan
       * keranjang dilepas. Tampilan bukti dikosongkan supaya penjualan
       * transfer berikutnya memakai foto dan bukti baru, bukan bukti nota tadi.
       */
      customerName.value = ''
      customerPhone.value = ''
      resetDp()
      void discardUnusedTransferProof()
    }
    cashierPin.value = ''
    /*
     * Keputusan menutup modal ada di satu tempat (`utils/checkoutModal.js`) —
     * termasuk jalur offline: nota sudah masuk antrean, status induk kembali
     * `idle`, dan modal harus keluar supaya kasir bisa mulai nota berikutnya.
     */
    if (shouldCloseCheckoutModal(status, previousStatus)) {
      showConfirmation.value = false
    }
  }
})

function preventInvalidQuantity(event) {
  if (
    event.key === 'e' ||
    event.key === 'E' ||
    event.key === '+' ||
    event.key === '-' ||
    event.key === '.'
  ) {
    event.preventDefault()
  }
}

/* ========================================
   CLEAR CART
======================================== */

function clearCart() {
  if (isEditingLocked.value) {
    return
  }

  emit('clear')

  /* Cart kosong berarti bukti yang sudah dipilih tidak punya nota lagi. */
  void discardUnusedTransferProof()
}

/* ========================================
   OPEN CHECKOUT
======================================== */

function openConfirmation() {
  if (
    props.cartItems.length === 0 || isEditingLocked.value || props.pendingReceipt
  ) {
    return
  }

  /*
   * Selesaikan status sukses/error sebelumnya agar checkout baru mulai bersih.
   */
  if (['success', 'error'].includes(props.checkoutStatus)) {
    emit('checkout-finished')
  }

  checkoutStep.value = STEP_ORDER
  transitionDirection.value = 'forward'
  aturanDp.value = dpRules()
  void lepasBuktiTerpakai()
  bayarDibukaMs = Date.now()
  catat('bayar_buka', { barang: props.cartItems.length })

  showConfirmation.value = true
}

/* ========================================
   LANGKAH 1 → LANGKAH 2
======================================== */

function confirmOrder() {
  transitionDirection.value = 'forward'

  checkoutStep.value = STEP_PAYMENT
}

/* ========================================
   KELENGKAPAN LANGKAH 2
======================================== */

/*
 * Semua syarat langkah gabungan (pengambilan + metode bayar + pembayaran)
 * dicek sekaligus karena kasir melihatnya dalam satu layar. Server tetap
 * memvalidasi ulang; ini hanya menjaga tombol konfirmasi tidak aktif sia-sia.
 */
const isPaymentStepComplete = computed(() => {
  if (!deliveryMethod.value) {
    return false
  }

  if (deliveryMethod.value === 'delivery' && !shippingCost.value) {
    return false
  }

  if (!customerName.value.trim()) {
    return false
  }

  if (!isCustomerPhoneValid.value) {
    return false
  }

  if (!paymentMethod.value) {
    return false
  }

  if (dpProblem.value) {
    return false
  }

  if (paymentMethod.value === 'cash' && Number(cashReceived.value) < amountDue.value) {
    return false
  }

  if (paymentMethod.value === 'campur' && (!campurBayar.value.length || campurDiterima.value < amountDue.value)) {
    return false
  }

  if (perluBuktiTransfer.value && !transferProofId.value) {
    return false
  }

  return true
})

/* ========================================
   LANGKAH 2 → LANGKAH 3 (PIN)
======================================== */

function confirmPayment() {
  if (!isPaymentStepComplete.value) {
    return
  }

  transitionDirection.value = 'forward'

  checkoutStep.value = STEP_PIN
}

/* ========================================
   BACK
======================================== */

function goBack() {
  if (isEditingLocked.value || checkoutStep.value <= STEP_ORDER) {
    return
  }

  transitionDirection.value = 'back'

  checkoutStep.value = checkoutStep.value === STEP_PIN ? STEP_PAYMENT : STEP_ORDER
}

/* ========================================
   CLOSE CHECKOUT
======================================== */

function closeConfirmation() {
  if (!completing.value && props.checkoutStatus !== 'submitting' && !props.pendingReceipt) {
    showConfirmation.value = false
  }
}

/* ========================================
   SHIPPING INPUT
======================================== */

function updateShippingCost(event) {
  if (isEditingLocked.value) {
    return
  }
  shippingCost.value = event.target.value.replace(/\D/g, '')
}

/* ========================================
   CASH INPUT
======================================== */

function updateCashReceived(event) {
  if (isEditingLocked.value) {
    return
  }
  cashReceived.value = digitsOnly(event.target.value)
}

/* ========================================
   CASHIER PIN
======================================== */

function updateCashierPin(event) {
  cashierPin.value = event.target.value.replace(/\D/g, '').slice(0, 6)
}

/* ========================================
   TRANSFER PROOF
======================================== */

function setTransferProofPreview(blob) {
  if (transferProofPreviewUrl) {
    URL.revokeObjectURL(transferProofPreviewUrl)
  }

  transferProofPreviewUrl = URL.createObjectURL(blob)
  transferProofPreview.value = transferProofPreviewUrl
}

function resetTransferProofUi() {
  if (transferProofPreviewUrl) {
    URL.revokeObjectURL(transferProofPreviewUrl)
    transferProofPreviewUrl = ''
  }

  transferProofId.value = null
  transferProofPreview.value = ''
  transferProofError.value = ''
  transferProofBusy.value = false
}

/*
 * Membuang bukti yang belum terpakai (notanya belum ada). Bukti yang sudah
 * menempel pada nota tidak dihapus dari sini: antrean unggah yang mengurusnya,
 * dan bukti yang sudah diterima server tidak pernah dihapus (append-only).
 */
async function discardUnusedTransferProof() {
  const proofId = transferProofId.value

  try {
    if (proofId) {
      const proof = await getPaymentProof(proofId)

      if (proof && !proof.sync_id) {
        await deletePaymentProof(proofId)
      }
    }
  } catch {
    /*
     * Kegagalan membersihkan pratinjau lama tidak boleh menghalangi checkout.
     */
  }

  resetTransferProofUi()
}

/* Bukti masih boleh dipakai nota ini: ada di perangkat dan belum menempel ke nota lain. */
async function buktiMasihBisaDipakai(proofId) {
  if (!proofId) {
    return false
  }
  try {
    const proof = await getPaymentProof(proofId)
    return Boolean(proof && !proof.sync_id)
  } catch {
    /* IndexedDB bermasalah: biarkan penyimpanan nota yang memutuskan. */
    return true
  }
}

/* Pratinjau bukti yang sudah menempel ke nota lain dikosongkan (bukan dihapus). */
async function lepasBuktiTerpakai() {
  const proofId = transferProofId.value
  if (proofId && !(await buktiMasihBisaDipakai(proofId)) && transferProofId.value === proofId) {
    catat('foto_lama_dibuang', { proof_id: proofId, saat: 'buka' })
    resetTransferProofUi()
  }
}

async function updateTransferProof(event) {
  if (isEditingLocked.value) {
    return
  }
  const [file] = event.target.files || []

  /* Direset supaya memilih berkas yang sama dua kali tetap memicu `change`. */
  event.target.value = ''

  if (!file) {
    catat('foto_batal')
    return
  }

  catat('foto_dipilih', {
    ukuran: file.size,
    tipe: file.type,
    nama: file.name,
    umur_detik: file.lastModified ? Math.round((Date.now() - file.lastModified) / 1000) : null,
    ganti: Boolean(transferProofId.value),
  })
  const fotoMulai = Date.now()
  transferProofBusy.value = true
  transferProofError.value = ''

  try {
    const compressed = await compressProofImage(file)
    const previous = transferProofId.value
      ? await getPaymentProof(transferProofId.value)
      : null

    /*
     * Bukti yang sudah diterima server tidak pernah ditimpa: foto baru berarti
     * `proof_id` baru. Selama belum terunggah, mengganti foto cukup memperbarui
     * record yang sama supaya satu nota tidak punya dua bukti kembar.
     */
    /*
     * Bukti yang sudah menempel pada nota lain (mis. nota sebelumnya masuk
     * antrean offline) tidak boleh dipakai ulang: fotonya akan menimpa bukti
     * nota itu dan checkout ini ditolak "sudah dipakai nota lain"
     * (dilaporkan pemilik 2 Nov 2026). Hanya bukti yang belum punya nota yang
     * diperbarui di tempat.
     */
    const reusable = previous && !previous.sync_id && previous.upload_status !== 'uploaded'
    const proofId = reusable ? previous.proof_id : createUuid()
    const now = new Date().toISOString()

    await savePaymentProof({
      ...(reusable ? previous : {}),
      proof_id: proofId,
      sync_id: null,
      transaction_id: null,
      blob: compressed.blob,
      content_type: compressed.contentType,
      byte_size: compressed.byteSize,
      width: compressed.width,
      height: compressed.height,
      /* `false` = berkas diteruskan apa adanya (KEPUTUSAN-8). */
      recompressed: compressed.reencoded,
      captured_at: now,
      created_at: (reusable && previous.created_at) || now,
      upload_status: 'captured',
      upload_attempts: 0,
      last_attempt_at: null,
      next_attempt_at: null,
      server_sha256: null,
      uploaded_at: null,
      detail: null,
    })

    transferProofId.value = proofId
    setTransferProofPreview(compressed.blob)
    catat('foto_siap', { proof_id: proofId, ms: Date.now() - fotoMulai, pakai_ulang: Boolean(reusable), ukuran: compressed.byteSize })
  } catch (error) {
    catat('foto_galat', { pesan: error?.message, ms: Date.now() - fotoMulai })
    transferProofError.value =
      error.message || 'Foto bukti tidak dapat diproses. Ambil ulang foto.'
  } finally {
    transferProofBusy.value = false
  }
}

onBeforeUnmount(() => {
  if (transferProofPreviewUrl) {
    URL.revokeObjectURL(transferProofPreviewUrl)
  }
  if (cashMediaQueryList) {
    if (typeof cashMediaQueryList.removeEventListener === 'function') {
      cashMediaQueryList.removeEventListener('change', syncCashLayout)
    } else if (typeof cashMediaQueryList.removeListener === 'function') {
      cashMediaQueryList.removeListener(syncCashLayout)
    }
    cashMediaQueryList = null
  }
})

/* ========================================
   COMPLETE TRANSACTION
======================================== */

async function completeTransaction() {
  if (isEditingLocked.value || transferProofBusy.value
    || (props.checkoutStatus === 'rate_limited' && props.retryAfterSeconds > 0)
    || !isPaymentStepComplete.value || !hasValidCashierPin.value || !floorApprovalReady.value) {
    return
  }

  // Claim the click before bcrypt/IndexedDB awaits, not only after the parent emits.
  completing.value = true

  /*
   * Bukti transfer di layar harus masih milik nota ini. Kalau ternyata sudah
   * menempel ke nota sebelumnya (atau hilang), tampilannya dikosongkan dan
   * kasir diminta foto ulang — dulu checkout gagal "Bukti transfer tidak
   * tersedia atau sudah dipakai nota lain" lalu kasir terkunci (10 Des 2026).
   * Bayar tunai/EDC tidak membawa bukti sama sekali.
   */
  if (perluBuktiTransfer.value && !(await buktiMasihBisaDipakai(transferProofId.value))) {
    catat('foto_lama_dibuang', { proof_id: transferProofId.value, saat: 'simpan' })
    resetTransferProofUi()
    transferProofError.value = 'Foto bukti tadi sudah terpakai nota sebelumnya. Ambil foto bukti transfer lagi.'
    completing.value = false
    return
  }

  const pin = cashierPin.value
  const snapshot = {
    paymentMethod: paymentMethod.value,
    deliveryMethod: deliveryMethod.value,
    shippingCost: deliveryMethod.value === 'delivery' ? Number(shippingCost.value) : 0,
    customerName: customerName.value.trim(),
    customerPhone: customerPhone.value.trim(),
    cashReceived: paymentMethod.value === 'cash' ? Number(cashReceived.value)
      : paymentMethod.value === 'campur' ? campurDiterima.value : 0,
    change: ['cash', 'campur'].includes(paymentMethod.value) ? changeAmount.value : 0,
    payments: paymentMethod.value === 'campur' ? campurBayar.value.map((p) => ({ ...p })) : null,
    total: finalTotal.value,
    piutang: piutangPayload.value,
    proofId: perluBuktiTransfer.value ? transferProofId.value : null,
  }
  try {
    const { name: cashierName, matched: pinVerifiedLocally } = await resolveCashier(pin)
    if (cashierPin.value !== pin || !hasValidCashierPin.value
      || ['restoring', 'submitting', 'review', 'conflict'].includes(props.checkoutStatus)) {
      return
    }
    catat('bayar_kirim', {
      metode: snapshot.paymentMethod,
      total: snapshot.total,
      barang: props.cartItems.length,
      proof_id: snapshot.proofId,
      ms_sejak_buka: bayarDibukaMs ? Date.now() - bayarDibukaMs : null,
      setuju_floor: needsFloorApproval.value,
    })
    emit('complete-transaction', {
      ...snapshot,
      cashierName,
      pin,
      pinVerifiedLocally,
      approverPin: perluPenyetuju.value && approverPin.value.length === 6 ? approverPin.value : null,
      mintaAcc: needsFloorApproval.value && !approverPin.value && mintaAcc.value,
    })
    cashierPin.value = ''
    approverPin.value = ''
    mintaAcc.value = false
  } finally {
    completing.value = false
  }
}

</script>

<template>
  <aside class="cart" :class="{ 'is-collapsed': keranjangTerlipat, 'is-sheet': isNarrowCashLayout }">
    <!-- ==================================
         CART HEADER (di tablet tegak: tombol naik/turun panel keranjang)
    =================================== -->

    <div
      class="cart-header"
      :role="isNarrowCashLayout ? 'button' : undefined"
      :tabindex="isNarrowCashLayout ? 0 : undefined"
      :aria-expanded="isNarrowCashLayout ? keranjangTerbuka : undefined"
      @click="toggleKeranjang"
      @keydown.enter.prevent="toggleKeranjang"
      @keydown.space.prevent="toggleKeranjang"
    >
      <h2>Keranjang</h2>

      <span v-if="cartItems.length" class="cart-count">{{ totalQuantity }} barang</span>

      <span v-if="isNarrowCashLayout" class="cart-toggle">
        {{ keranjangTerbuka ? 'Tutup' : 'Lihat' }}
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" :class="{ 'is-open': keranjangTerbuka }"><path d="m6 15 6-6 6 6" /></svg>
      </span>
    </div>

    <p v-if="hasRoundedFloorCode" class="floor-legend">
      Tanda ~ pada kode berarti harga floor dibulatkan.
    </p>

    <!-- ==================================
         CART ITEMS

         Tata letak 31 Okt 2026 (permintaan pemilik): keranjang jadi panel
         samping penuh seperti sidebar master; barang dipisah garis tipis, bukan
         kartu, supaya lebih banyak baris terlihat. Satu baris kontrol:
         jumlah, harga, diskon %, hapus. Kode floor kecil di bawahnya.
    =================================== -->

    <div class="cart-items">
      <div
        v-for="item in cartItems"
        :key="item.cartId"
        class="cart-item"
        :class="{ 'is-discount-open': discountOpenId === item.cartId }"
      >
        <div class="cart-item-top">
          <h3>
            {{ item.item_name }}
            <span v-if="item.variant && item.variant !== 'N/A'" class="cart-item-variant">{{ item.variant }}</span>
            <span v-if="item.pemilik_nama" class="cart-item-owner">{{ item.pemilik_nama }}</span>
            <span v-if="pakaiSatuan(item)" class="cart-item-satuan">{{ teksJumlah(item.quantity, item) }} × {{ formatPrice(hargaPerSatuan(item.unit_price ?? item.price, item)) }}{{ akhiranSatuan(item) }}</span>
          </h3>

          <strong class="cart-item-total">
            {{ formatPrice(Number(item.unit_price ?? item.price) * Number(item.quantity)) }}
          </strong>
        </div>

        <div class="cart-item-row">
          <div class="qty-stepper">
            <button
              type="button"
              :disabled="Number(item.quantity) - langkahJumlah(item) < 1 || isEditingLocked"
              aria-label="Kurangi jumlah"
              @click="decreaseQuantity(item)"
            >
              −
            </button>

            <input
              v-if="pakaiSatuan(item)"
              class="quantity-input"
              type="text"
              :value="angkaJumlah(item.quantity, item)"
              :disabled="isEditingLocked"
              inputmode="decimal"
              autocomplete="off"
              :aria-label="`Jumlah (${item.satuan})`"
              @change="updateQuantity(item, $event)"
            />
            <input
              v-else
              class="quantity-input"
              type="number"
              :value="item.quantity"
              :disabled="isEditingLocked"
              min="1"
              inputmode="numeric"
              aria-label="Jumlah"
              @keydown="preventInvalidQuantity"
              @change="updateQuantity(item, $event)"
            />

            <button
              type="button"
              :disabled="isEditingLocked"
              aria-label="Tambah jumlah"
              @click="increaseQuantity(item)"
            >
              +
            </button>
          </div>

          <!--
            Teks, bukan `type="number"`: batas harga sudah dicek di JavaScript
            (pesannya sengaja tidak menyebut angka floor), dan angka bertitik
            ribuan tidak sah di kolom number.
          -->
          <label class="cart-price-input">
            <span class="at" aria-hidden="true">@</span>
            <input
              type="text"
              inputmode="numeric"
              autocomplete="off"
              :value="formatRupiahInput(hargaPerSatuan(item.unit_price ?? item.price ?? '', item))"
              :disabled="isEditingLocked"
              :class="{ 'price-input-invalid': cartItemPriceProblem(item) != null }"
              :aria-label="`Harga satuan ${item.item_name}`"
              @keydown="preventNonNumericInput"
              @input="formatCartPriceInput"
              @change="updatePrice(item, $event)"
            />
          </label>

          <button
            type="button"
            class="discount-button"
            :class="{ 'is-active': percentOff(item.price, item.unit_price ?? item.price) > 0 }"
            :disabled="isEditingLocked || item.price == null"
            :title="item.price == null ? 'Pricelist belum ada; diskon belum bisa dipakai' : 'Diskon persen'"
            :aria-expanded="discountOpenId === item.cartId"
            :aria-label="`Diskon persen ${item.item_name}`"
            @click="toggleDiscount(item)"
          >
            {{ percentOff(item.price, item.unit_price ?? item.price) > 0
              ? `−${formatPercent(percentOff(item.price, item.unit_price ?? item.price))}%`
              : '%' }}
          </button>

          <button
            type="button"
            class="remove-button"
            :disabled="isEditingLocked"
            aria-label="Hapus item"
            @click="emit('remove', item)"
          >
            ×
          </button>
        </div>

        <!--
          Harga floor hanya tampil sebagai kode supaya tidak terbaca langsung
          oleh pelanggan di depan kasir. Dibuat kecil: kasir yang butuh, bukan
          pelanggan.
        -->
        <div
          v-if="floorCode(item) || percentOff(item.price, item.unit_price ?? item.price) > 0"
          class="cart-item-meta"
        >
          <span v-if="percentOff(item.price, item.unit_price ?? item.price) > 0" class="discount-note">
            dari {{ formatPrice(hargaPerSatuan(item.price, item)) }}
          </span>

          <span
            v-if="floorCode(item)"
            class="floor-code"
            :title="`Kode harga floor. Kata kunci ${FLOOR_CODE_MNEMONIC}: ${FLOOR_CODE_LEGEND}. Tanda ~ berarti harga dibulatkan.`"
          >
            F <strong>{{ floorCode(item) }}</strong>
          </span>
        </div>

        <!--
          Diskon persen: pilihan cepat + isian bebas. Hasilnya harga pricelist
          dikurangi persen, dibulatkan ke atas (kelipatan dari master). Batas
          floor tetap berlaku: di bawah floor tetap butuh persetujuan.
        -->
        <div v-if="discountOpenId === item.cartId" class="discount-panel" role="group" aria-label="Pilih diskon">
          <button
            v-for="persen in QUICK_DISCOUNTS"
            :key="persen"
            type="button"
            class="discount-chip"
            @click="applyDiscount(item, persen)"
          >
            {{ persen }}%
          </button>

          <input
            class="discount-custom"
            type="text"
            inputmode="decimal"
            autocomplete="off"
            placeholder="lain"
            aria-label="Diskon persen lain"
            @keydown.enter.prevent="applyCustomDiscount(item, $event)"
            @change="applyCustomDiscount(item, $event)"
          />

          <input
            class="discount-custom discount-rupiah"
            type="text"
            inputmode="numeric"
            autocomplete="off"
            :placeholder="pakaiSatuan(item) ? 'beli Rp' : 'total Rp'"
            :aria-label="pakaiSatuan(item) ? `Beli ${item.item_name} senilai rupiah` : `Total ${item.item_name} pas rupiah`"
            @input="formatCartPriceInput"
            @keydown.enter.prevent="applyRupiah(item, $event)"
            @change="applyRupiah(item, $event)"
          />

          <button type="button" class="discount-chip is-reset" @click="applyDiscount(item, 0)">
            Tanpa diskon
          </button>
        </div>
      </div>

      <p v-if="cartItems.length === 0" class="empty-cart">
        Keranjang kosong.<br />Cari barang di kiri lalu ketuk untuk menambah.
      </p>
    </div>

    <!-- ==================================
         CART FOOTER
    =================================== -->

    <div class="cart-footer">
      <div
        v-if="cartFeedbackVisible"
        class="checkout-feedback"
        :class="[`is-${checkoutStatus}`, { 'is-proof-only': cartFeedbackIsProofOnly }]"
        role="alert"
      >
        <span v-if="checkoutStatus !== 'success' && checkoutMessage">
          {{ checkoutMessage }}
        </span>
        <span v-if="(checkoutStatus === 'conflict' || checkoutStatus === 'review'
          || checkoutStatus === 'error') && pendingReceipt">
          Jangan kirim ulang. Nota dan bukti tetap tersimpan; minta penanggung jawab memeriksa sebelum membuat transaksi baru.
        </span>
        <span v-if="checkoutStatus !== 'success' && checkoutResult?.transaction_id">
          Nota {{ checkoutResult.transaction_id }}
        </span>
        <span v-if="pendingReceipt">
          Kasir {{ pendingReceipt.cashier_name || 'belum dikenal lokal' }} ·
          {{ pendingReceipt.payment_method }} · Total {{ formatPrice(pendingReceipt.total_amount) }}
        </span>
        <span v-if="proofSyncMessage">
          {{ proofSyncMessage }}
        </span>
        <span v-if="checkoutStatus === 'rate_limited'">
          Tunggu {{ retryAfterSeconds }} detik sebelum mencoba lagi.
        </span>
        <button
          v-if="checkoutStatus === 'error' && cartItems.length === 0"
          type="button"
          @click="emit('checkout-finished')"
        >
          Tutup pesan
        </button>
        <template v-else-if="checkoutStatus === 'retryable' || (checkoutStatus === 'rate_limited' && retryAfterSeconds === 0)">
          <button
            type="button"
            :disabled="checkoutStatus === 'rate_limited' && retryAfterSeconds > 0"
            @click="openRetryCheckout"
          >
            Kirim ulang nota yang sama
          </button>
        </template>
      </div>

      <!--
        Antrean multi-nota tidak lagi ditampilkan di kolom ini (permintaan
        pemilik, 2026-10-09): banernya memakan tinggi layar kasir. Notifikasi,
        "Kirim semua", dan kirim ulang per nota sekarang ada di modal Riwayat
        Nota, dengan lencana jumlah di tombol "Riwayat Nota" di header.
      -->

      <div class="total-row">
        <div class="total">
          <span> Total </span>

          <span class="total-angka">
            <strong>
              {{ formatPrice(totalPrice) }}
            </strong>

            <small v-if="totalPotongan > 0" class="total-hemat">hemat {{ formatPrice(totalPotongan) }}</small>
          </span>
        </div>

        <button
          class="clear-cart-button"
          :disabled="cartItems.length === 0 || isEditingLocked"
          title="Kosongkan keranjang"
          aria-label="Kosongkan keranjang"
          @click="clearCart"
        >
          <img src="/trash-can-10417.svg" alt="" />
        </button>
      </div>

      <button
        class="pay-button"
        :disabled="cartItems.length === 0 || isEditingLocked"
        @click="openConfirmation"
      >
        BAYAR
      </button>
    </div>

    <!-- ==================================
         CHECKOUT MODAL
    =================================== -->

    <div
      v-if="showConfirmation"
      v-modal-focus="{ onEscape: closeConfirmation, step: checkoutStep }"
      class="modal-overlay"
      @click.self="checkoutStatus !== 'submitting' && closeConfirmation()"
    >
      <div
        class="confirmation-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="checkout-title"
        tabindex="-1"
      >
        <ol class="checkout-progress" aria-label="Langkah pembayaran">
          <li
            v-for="(label, index) in ['Pesanan', 'Pembayaran', 'PIN kasir']"
            :key="label"
            :aria-current="checkoutStep === index + 1 ? 'step' : undefined"
            :class="{ 'is-complete': checkoutStep > index + 1 }"
          >
            <span aria-hidden="true">{{ index + 1 }}</span>
            {{ label }}
          </li>
        </ol>
        <Transition
          :name="transitionDirection === 'forward' ? 'slide-forward' : 'slide-back'"
          mode="out-in"
        >
          <!-- ==================================
               LANGKAH 1: KONFIRMASI PESANAN
          =================================== -->

          <div v-if="checkoutStep === STEP_ORDER" key="step-1" class="checkout-step">
            <div class="modal-header">
              <h2 id="checkout-title">Konfirmasi Pesanan</h2>
            </div>

            <div class="modal-body">
              <div class="checkout-columns">
                <div class="checkout-pane">
                  <p class="pane-title">Daftar barang</p>

                  <p class="step-description">Periksa kembali pesanan sebelum melanjutkan.</p>

                  <div class="confirmation-list">
                    <div
                      v-for="item in cartItems"
                      :key="item.cartId"
                      class="confirmation-item"
                    >
                      <div class="confirmation-item-info">
                        <strong>
                          {{ item.item_name }}

                          <span v-if="item.variant && item.variant !== 'N/A'">
                            -
                            {{ item.variant }}
                          </span>
                        </strong>

                        <span>
                          {{ teksJumlah(item.quantity, item) }}
                          ×
                          <s v-if="dipotong(item)" class="harga-coret">{{ formatPrice(hargaPerSatuan(item.price, item)) }}</s>
                          {{ formatPrice(hargaPerSatuan(item.unit_price ?? item.price, item)) }}{{ akhiranSatuan(item) }}
                        </span>
                      </div>

                      <div class="confirmation-item-total">
                        <s v-if="dipotong(item)" class="harga-coret">{{ formatPrice(Number(item.price) * Number(item.quantity)) }}</s>
                        <strong>{{ formatPrice(Number(item.unit_price ?? item.price) * Number(item.quantity)) }}</strong>
                        <small v-if="dipotong(item)" class="potongan-baris">
                          potong {{ formatPrice((Number(item.price) - Number(item.unit_price)) * Number(item.quantity)) }}
                        </small>
                      </div>
                    </div>
                  </div>
                </div>

                <div class="checkout-pane summary-pane">
                  <p class="pane-title">Ringkasan</p>

                  <div class="summary-row">
                    <span>Jumlah baris</span>
                    <strong>{{ cartItems.length }}</strong>
                  </div>

                  <template v-if="totalPotongan > 0">
                    <div class="summary-row">
                      <span>Harga pricelist</span>
                      <strong>{{ formatPrice(totalPrice + totalPotongan) }}</strong>
                    </div>

                    <div class="summary-row summary-potongan">
                      <span>Total potongan</span>
                      <strong>−{{ formatPrice(totalPotongan) }}</strong>
                    </div>
                  </template>

                  <div v-else class="summary-row">
                    <span>Total barang</span>
                    <strong>{{ formatPrice(totalPrice) }}</strong>
                  </div>

                  <div class="summary-row summary-total">
                    <span>Total</span>
                    <strong>{{ formatPrice(totalPrice) }}</strong>
                  </div>
                </div>
              </div>
            </div>

            <div class="confirmation-footer">
              <div class="confirmation-total">
                <span>Total</span>

                <strong>
                  {{ formatPrice(totalPrice) }}
                </strong>
              </div>

              <div class="confirmation-actions">
                <button type="button" class="cancel-button" @click="closeConfirmation">
                  BATAL
                </button>

                <button type="button" class="confirm-button" @click="confirmOrder">
                  KONFIRMASI
                </button>
              </div>
            </div>
          </div>

          <!-- ==================================
               LANGKAH 2: PENGAMBILAN + PEMBAYARAN
          =================================== -->

          <div v-else-if="checkoutStep === STEP_PAYMENT" key="step-2" class="checkout-step">
            <div class="modal-header step-header">
              <button type="button" class="back-button" aria-label="Kembali" title="Kembali" @click="goBack">
                <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 5-7 7 7 7M5 12h14" /></svg>
              </button>

              <div>
                <h2 id="checkout-title">Pengambilan &amp; Pembayaran</h2>
              </div>
            </div>

            <div class="modal-body">
              <div class="checkout-columns">
                <!-- Pengambilan -->

                <div class="checkout-pane">
                  <p class="pane-title">Pengambilan pesanan</p>

                  <label
                    class="option-card"
                    :class="{ selected: deliveryMethod === 'pickup' }"
                  >
                    <input v-model="deliveryMethod" type="radio" value="pickup" />

                    <span> Ambil Sendiri </span>
                  </label>

                  <label
                    class="option-card"
                    :class="{ selected: deliveryMethod === 'delivery' }"
                  >
                    <input v-model="deliveryMethod" type="radio" value="delivery" />

                    <span> Antar </span>
                  </label>

                  <div v-if="deliveryMethod === 'delivery'" class="field-block">
                    <label for="shipping"> Ongkos Kirim </label>

                    <input
                      id="shipping"
                      :value="shippingCost ? `Rp ${formatRupiahInput(shippingCost)}` : ''"
                      type="text"
                      inputmode="numeric"
                      pattern="[0-9]*"
                      autocomplete="off"
                      placeholder="Rp 0"
                      @keydown="preventNonNumericInput"
                      @input="updateShippingCost"
                    />
                  </div>

                  <!-- Barang belum dibawa: ambil nanti di toko / pesan dulu (DP fase 2). -->
                  <div class="field-block">
                    <span class="field-label">Barang</span>
                    <div class="dp-chips" role="radiogroup" aria-label="Status barang">
                      <button
                        v-for="opsi in STATUS_BARANG"
                        :key="opsi.value"
                        type="button"
                        class="dp-chip"
                        :class="{ selected: statusBarang === opsi.value }"
                        role="radio"
                        :aria-checked="statusBarang === opsi.value"
                        :disabled="isEditingLocked || (isMixedCart && opsi.value !== 'sekarang')"
                        @click="statusBarang = opsi.value"
                      >
                        {{ opsi.label }}
                      </button>
                    </div>
                    <p v-if="statusBarang === 'pesan'" class="dp-hint">Stok berkurang saat barang diserahkan.</p>
                    <p v-else-if="statusBarang === 'ambil'" class="dp-hint">Titip di toko: wajib lunas, menunggu ACC pemilik.</p>
                  </div>

                  <!--
                    Data pelanggan (keputusan pemilik 2026-10-14): nama wajib,
                    No. HP opsional. Selalu tampil untuk ambil maupun antar
                    karena nama tercetak di setiap struk.
                  -->
                  <div class="field-block">
                    <label for="customer-name"> Nama Pelanggan </label>

                    <input
                      id="customer-name"
                      v-model.trim="customerName"
                      type="text"
                      autocomplete="off"
                      placeholder="Wajib diisi"
                      maxlength="120"
                      :disabled="isEditingLocked"
                    />
                  </div>

                  <div class="field-block">
                    <label for="customer-phone"> No. HP {{ isCod ? '(wajib untuk COD)' : pelangganBaru ? '(wajib untuk orang baru)' : '(opsional)' }} </label>

                    <input
                      id="customer-phone"
                      v-model.trim="customerPhone"
                      type="tel"
                      autocomplete="off"
                      :placeholder="isCod ? 'Wajib untuk COD' : pelangganBaru ? 'Wajib untuk orang baru' : 'Opsional'"
                      maxlength="20"
                      :disabled="isEditingLocked"
                    />
                  </div>
                </div>

                <!-- Metode bayar + pembayaran -->

                <div class="checkout-pane">
                  <p class="pane-title">Pembayaran</p>

                  <div class="dp-chips dp-mode" role="radiogroup" aria-label="Cara bayar">
                    <button type="button" class="dp-chip" :class="{ selected: !dpMode }" role="radio"
                      :aria-checked="!dpMode" :disabled="isEditingLocked" @click="setBayar('lunas')">Lunas</button>
                    <button v-if="pilihanBayarNota.includes('dp')" type="button" class="dp-chip" :class="{ selected: dpMode && !hutangMode }" role="radio"
                      :aria-checked="dpMode && !hutangMode" :disabled="isEditingLocked || isMixedCart" @click="setBayar('dp')">{{ statusEfektif === 'antar' ? 'COD / bayar di tempat' : 'DP' }}</button>
                    <button v-if="pilihanBayarNota.includes('hutang')" type="button" class="dp-chip" :class="{ selected: hutangMode }" role="radio"
                      :aria-checked="hutangMode" :disabled="isEditingLocked || isMixedCart" @click="setBayar('hutang')">Hutang / tempo</button>
                  </div>

                  <p v-if="isMixedCart" class="dp-hint mixed-note">
                    Keranjang campur dengan barang {{ mixedOwnerNames }}: dibayar sekali, dicetak jadi
                    {{ ownerGroups.length }} nota. Harus lunas dan barang dibawa/diantar sekarang.
                  </p>

                  <!-- Hutang / tempo (23 Des 2026): pelanggan tempo atau orang baru, dibayar sekarang boleh kosong. -->
                  <div v-if="hutangMode" class="dp-block">
                    <div class="field-block">
                      <label for="hutang-pelanggan"> Pelanggan </label>
                      <select id="hutang-pelanggan" :value="pelangganTempoId" :disabled="isEditingLocked" @change="pickPelangganTempo">
                        <option value="">Pilih pelanggan tempo…</option>
                        <option v-for="c in aturanDp.pelanggan" :key="c.id" :value="String(c.id)">
                          {{ c.nama }}{{ c.telepon ? ` · ${c.telepon}` : '' }}
                        </option>
                        <option value="baru">+ Orang baru</option>
                      </select>
                      <p v-if="pelangganBaru" class="dp-hint">Nama dan No. HP pembeli wajib diisi. Jadi pelanggan tempo setelah ACC pemilik.</p>
                    </div>

                    <div class="field-block">
                      <label for="hutang-bayar"> Dibayar sekarang (kosong = 0) </label>
                      <input
                        id="hutang-bayar"
                        :value="dpAmount ? `Rp ${formatRupiahInput(dpAmount)}` : ''"
                        type="text"
                        inputmode="numeric"
                        pattern="[0-9]*"
                        autocomplete="off"
                        placeholder="Rp 0"
                        :disabled="isEditingLocked"
                        @keydown="preventNonNumericInput"
                        @input="updateDpAmount"
                      />
                      <p class="dp-hint">Sisa hutang <strong>{{ formatPrice(dpSisa) }}</strong> · nota menunggu ACC pemilik.</p>
                    </div>

                    <div class="field-block">
                      <label for="hutang-tempo"> Jatuh tempo </label>
                      <input id="hutang-tempo" v-model="jatuhTempo" type="date" :disabled="isEditingLocked" />
                    </div>

                    <!-- Belum memilih pelanggan bukan kesalahan: cukup tombol lanjut yang belum aktif, seperti isian wajib lain. -->
                    <p v-if="dpProblem && pelangganTempoId" class="checkout-inline-message" role="alert">{{ dpProblem }}</p>
                  </div>

                  <div v-if="dpMode && !hutangMode" class="dp-block">
                    <div class="field-block">
                      <label for="dp-amount"> {{ statusEfektif === 'antar' ? 'Dibayar di toko (boleh 0)' : 'DP dibayar sekarang' }} </label>
                      <input
                        id="dp-amount"
                        :value="dpAmount ? `Rp ${formatRupiahInput(dpAmount)}` : ''"
                        type="text"
                        inputmode="numeric"
                        pattern="[0-9]*"
                        autocomplete="off"
                        placeholder="Rp 0"
                        :disabled="isEditingLocked"
                        @keydown="preventNonNumericInput"
                        @input="updateDpAmount"
                      />
                      <p v-if="statusEfektif === 'antar'" class="dp-hint">
                        Ditagih sopir di tempat: <strong>{{ formatPrice(dpSisa) }}</strong>. Tidak dibayar penuh = barang dibawa pulang.
                      </p>
                      <p v-else class="dp-hint">
                        {{ statusEfektif === 'pesan' ? `Minimal ${formatPrice(dpMinimal)} · ` : '' }}sisa <strong>{{ formatPrice(dpSisa) }}</strong>
                      </p>
                    </div>

                    <div v-if="dpBelowMinimal" class="field-block">
                      <label for="dp-tempo"> Pelanggan tempo (invoice) </label>
                      <select id="dp-tempo" :value="pelangganTempoId" :disabled="isEditingLocked" @change="pickPelangganTempo">
                        <option value="">Pilih pelanggan tempo…</option>
                        <option v-for="c in aturanDp.pelanggan" :key="c.id" :value="String(c.id)">
                          {{ c.nama }}{{ c.telepon ? ` · ${c.telepon}` : '' }}
                        </option>
                      </select>
                      <p v-if="!aturanDp.pelanggan.length" class="dp-hint">Belum ada pelanggan tempo di master.</p>
                      <p v-else-if="pelangganTempoId" class="dp-hint">Nota menunggu ACC pemilik.</p>
                    </div>

                    <div v-if="statusEfektif !== 'antar'" class="field-block">
                      <label for="dp-due"> Jatuh tempo </label>
                      <input id="dp-due" v-model="jatuhTempo" type="date" :disabled="isEditingLocked" />
                    </div>

                    <p v-if="dpProblem" class="checkout-inline-message" role="alert">{{ dpProblem }}</p>
                  </div>

                  <p v-if="tanpaBayar" class="dp-hint">Belum ada uang yang dibayar, jadi metode pembayaran tidak perlu dipilih.</p>
                  <template v-if="!tanpaBayar">
                  <p class="pane-title">Metode pembayaran</p>

                  <div class="payment-options">
                    <label
                      v-for="m in metodeAktif"
                      :key="m"
                      class="option-card"
                      :class="{ selected: paymentMethod === m }"
                    >
                      <input v-model="paymentMethod" type="radio" :value="m" />

                      <span> {{ LABEL_METODE[m] }} </span>
                    </label>
                  </div>

                  <!-- Cash -->

                  <div v-if="paymentMethod === 'cash'" class="field-block">
                    <label for="cash-received"> Uang Diterima </label>

                    <input
                      id="cash-received"
                      :value="cashReceived ? `Rp ${formatRupiahInput(cashReceived)}` : ''"
                      type="text"
                      inputmode="numeric"
                      pattern="[0-9]*"
                      autocomplete="off"
                      placeholder="Rp 0"
                      @keydown="preventNonNumericInput"
                      @input="updateCashReceived"
                    />

                    <div v-if="suggestedCashAmounts.length > 0" class="cash-suggestions">
                      <p class="cash-suggestions-hint">Nominal uang diterima</p>

                      <div class="cash-suggestion-list">
                        <button
                          v-for="suggestion in suggestedCashAmounts"
                          :key="suggestion.amount"
                          type="button"
                          class="cash-suggestion"
                          :class="{ selected: Number(cashReceived) === suggestion.amount }"
                          :disabled="isEditingLocked"
                          :title="
                            suggestion.exact
                              ? 'Uang pas, tanpa kembalian'
                              : `Kembalian ${formatPrice(suggestion.change)}`
                          "
                          @click="fillCashReceived(suggestion.amount)"
                        >
                          {{ formatPrice(suggestion.amount) }}
                        </button>
                      </div>

                    </div>

                    <div v-if="Number(cashReceived) >= amountDue" class="change-row">
                      <span> Kembalian </span>

                      <strong>
                        {{ formatPrice(changeAmount) }}
                      </strong>
                    </div>
                  </div>

                  <!-- EDC -->

                  <p v-else-if="paymentMethod === 'edc'" class="step-description">
                    Pastikan pembayaran melalui mesin EDC telah berhasil diselesaikan sebelum
                    mengonfirmasi transaksi.
                  </p>

                  <!-- Bayar campur -->

                  <div v-else-if="paymentMethod === 'campur'" class="field-block campur-bayar">
                    <div class="campur-baris">
                      <label for="campur-transfer"> Transfer </label>
                      <input
                        id="campur-transfer"
                        :value="campurTransfer ? `Rp ${formatRupiahInput(campurTransfer)}` : ''"
                        type="text" inputmode="numeric" pattern="[0-9]*" autocomplete="off" placeholder="Rp 0"
                        :disabled="isEditingLocked"
                        @keydown="preventNonNumericInput"
                        @input="updateCampur('transfer', $event)"
                      />
                    </div>
                    <div v-if="metodeAktif.includes('edc')" class="campur-baris">
                      <label for="campur-edc"> EDC </label>
                      <input
                        id="campur-edc"
                        :value="campurEdc ? `Rp ${formatRupiahInput(campurEdc)}` : ''"
                        type="text" inputmode="numeric" pattern="[0-9]*" autocomplete="off" placeholder="Rp 0"
                        :disabled="isEditingLocked"
                        @keydown="preventNonNumericInput"
                        @input="updateCampur('edc', $event)"
                      />
                    </div>
                    <div class="campur-baris">
                      <label for="campur-tunai"> Tunai diterima </label>
                      <input
                        id="campur-tunai"
                        :value="campurTunai ? `Rp ${formatRupiahInput(campurTunai)}` : ''"
                        type="text" inputmode="numeric" pattern="[0-9]*" autocomplete="off" placeholder="Rp 0"
                        :disabled="isEditingLocked"
                        @keydown="preventNonNumericInput"
                        @input="updateCampur('tunai', $event)"
                      />
                    </div>
                    <div class="change-row">
                      <span> Total diterima </span>
                      <strong>{{ formatPrice(campurDiterima) }}</strong>
                    </div>
                    <div v-if="campurDiterima < amountDue" class="change-row campur-kurang">
                      <span> Kurang </span>
                      <strong>{{ formatPrice(amountDue - campurDiterima) }}</strong>
                    </div>
                    <div v-else-if="changeAmount > 0" class="change-row">
                      <span> Kembalian (tunai) </span>
                      <strong>{{ formatPrice(changeAmount) }}</strong>
                    </div>
                  </div>

                  <!-- Bukti transfer (transfer penuh, atau bagian transfer bayar campur) -->

                  <div v-if="perluBuktiTransfer" class="transfer-proof">
                    <p class="step-description">
                      Ambil foto bukti transfer dengan kamera atau pilih foto yang sudah tersimpan.
                    </p>

                    <input
                      id="transfer-proof-camera"
                      class="transfer-proof-input"
                      type="file"
                      accept="image/*"
                      capture="environment"
                      @change="updateTransferProof"
                    />

                    <input
                      id="transfer-proof-gallery"
                      class="transfer-proof-input"
                      type="file"
                      accept="image/*"
                      @change="updateTransferProof"
                    />

                    <div class="proof-actions">
                      <label for="transfer-proof-camera" class="proof-select-button">
                        {{ transferProofId ? 'AMBIL FOTO BARU' : 'AMBIL FOTO' }}
                      </label>

                      <label for="transfer-proof-gallery" class="proof-select-button">
                        PILIH DARI GALERI
                      </label>
                    </div>

                    <p v-if="transferProofBusy" class="step-description">
                      Memproses foto...
                    </p>

                    <p v-if="transferProofError" class="checkout-inline-message" role="alert">
                      {{ transferProofError }}
                    </p>

                    <div v-if="transferProofPreview" class="transfer-proof-preview">
                      <img :src="transferProofPreview" alt="Pratinjau bukti transfer" />
                    </div>
                  </div>

                  </template>

                  <div class="payment-total">
                    <span> {{ dpMode ? 'Dibayar sekarang' : 'Total Pembayaran' }} </span>

                    <strong>
                      {{ formatPrice(amountDue) }}
                    </strong>
                  </div>
                  <div v-if="dpMode" class="payment-total dp-total-note">
                    <span> Total nota {{ formatPrice(finalTotal) }} · sisa </span>
                    <strong>{{ formatPrice(dpSisa) }}</strong>
                  </div>

                  <!--
                    Tombol konfirmasi tinggal di kolom pembayaran (permintaan
                    pemilik 2026-10-14): kolom pengambilan memakai penuh
                    ruangnya, dan aksi ada tepat di bawah total yang dibayar.
                  -->
                  <button
                    type="button"
                    class="confirm-button payment-confirm"
                    :disabled="!isPaymentStepComplete"
                    @click="confirmPayment"
                  >
                    KONFIRMASI PEMBAYARAN
                  </button>
                </div>
              </div>
            </div>
          </div>

          <!-- ==================================
               LANGKAH 3: PIN KASIR
          =================================== -->

          <div v-else-if="checkoutStep === STEP_PIN" key="step-3" class="checkout-step">
            <div class="modal-header step-header">
              <button type="button" class="back-button" aria-label="Kembali" title="Kembali" @click="goBack">
                <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 5-7 7 7 7M5 12h14" /></svg>
              </button>

              <div>
                <h2 id="checkout-title">PIN Kasir</h2>
              </div>
            </div>

            <div class="modal-body">
              <div class="checkout-columns">
                <div class="checkout-pane summary-pane">
                  <p class="pane-title">Ringkasan transaksi</p>

                  <div class="summary-row">
                    <span>Jumlah barang</span>
                    <strong>{{ totalQuantity }}</strong>
                  </div>

                  <div class="summary-row">
                    <span>Pengambilan</span>
                    <strong>
                      {{ { pickup: 'Ambil Sendiri', delivery: 'Antar' }[deliveryMethod] || '-' }}
                    </strong>
                  </div>

                  <div class="summary-row">
                    <span>Metode bayar</span>
                    <strong>
                      {{
                        tanpaBayar ? 'Belum bayar' : LABEL_METODE[paymentMethod] || '-'
                      }}
                    </strong>
                  </div>

                  <div v-if="piutangPayload && statusBarang !== 'sekarang'" class="summary-row">
                    <span>Barang</span>
                    <strong>{{ { ambil: 'Titip di toko', pesan: 'Pesan dulu' }[statusBarang] }}</strong>
                  </div>

                  <div v-if="totalPotongan > 0" class="summary-row summary-potongan">
                    <span>Total potongan</span>
                    <strong>−{{ formatPrice(totalPotongan) }}</strong>
                  </div>

                  <div class="summary-row summary-total">
                    <span>Total</span>
                    <strong>{{ formatPrice(finalTotal) }}</strong>
                  </div>

                  <template v-if="dpMode">
                    <div class="summary-row">
                      <span>{{ isCod ? 'Dibayar di toko' : hutangMode ? 'Dibayar sekarang' : 'DP dibayar' }}</span>
                      <strong>{{ formatPrice(amountDue) }}</strong>
                    </div>
                    <div class="summary-row">
                      <span>{{ isCod ? 'Tagih di tempat' : hutangMode ? 'Sisa hutang' : 'Sisa tagihan' }}</span>
                      <strong>{{ formatPrice(dpSisa) }}</strong>
                    </div>
                  </template>
                </div>

                <div class="checkout-pane">
                  <p class="pane-title">Masukkan PIN</p>

                  <p class="step-description">
                    {{ isRetry ? 'Mengirim ulang nota tersimpan atas nama kasir yang sama.' : 'Masukkan PIN kasir 6 digit untuk menyelesaikan transaksi.' }}
                  </p>
                  <p v-if="isRetry && pendingReceipt" class="step-description">
                    Nota {{ props.checkoutResult?.transaction_id || '' }} · Kasir {{ pendingReceiptName || 'nama belum dikenal lokal' }}
                  </p>

                  <p v-if="checkoutMessage" class="checkout-inline-message" role="alert">
                    {{ checkoutMessage }}
                    <span v-if="['rate_limited', 'pin_cooldown'].includes(checkoutStatus)">
                      Tunggu {{ retryAfterSeconds }} detik.
                    </span>
                  </p>

                  <div class="cashier-pin-input">
                    <label for="cashier-pin">{{ isRetry ? 'PIN asli nota (tidak diganti)' : 'PIN Kasir' }}</label>

                    <input
                      id="cashier-pin"
                      :value="cashierPin"
                      :disabled="isEditingLocked"
                      type="password"
                      inputmode="numeric"
                      pattern="[0-9]*"
                      maxlength="6"
                      autocomplete="off"
                      placeholder="••••••"
                      aria-describedby="cashier-pin-hint"
                      @keydown="preventNonNumericInput"
                      @input="updateCashierPin"
                    />

                    <p id="cashier-pin-hint">{{ cashierPin.length }}/6 digit</p>

                    <!--
                      Nama kasir datang dari daftar kasir di perangkat. Kalau PIN
                      yang diketik belum dikenal di sini, server tetap memverifikasi
                      saat nota dikirim — jadi peringatan ini menjelaskan kenapa
                      nama di atas masih kosong, bukan menolak transaksi.
                    -->
                    <p v-if="cashierPinUnknown" class="pin-unknown" role="status">
                      PIN ini belum ada di daftar kasir perangkat ini, jadi nama kasir
                      pada nota belum terisi. Nota hanya dapat diselesaikan kalau server
                      terjangkau; saat perangkat offline, PIN yang belum dikenal tidak
                      boleh menyelesaikan penjualan.
                    </p>
                  </div>

                  <div v-if="perluPenyetuju && !isRetry" class="floor-approval" role="group" aria-labelledby="floor-approval-title">
                    <p id="floor-approval-title" class="floor-approval-title">{{ needsFloorApproval ? 'Ada harga di bawah batas floor' : hutangMode ? 'Hutang / tempo: boleh disetujui super admin di sini (kosong = tunggu ACC pemilik)' : 'Tempo / DP kurang: boleh disetujui super admin di sini (kosong = tunggu ACC pemilik)' }}</p>
                    <label for="approver-pin">PIN penyetuju</label>
                    <input
                      id="approver-pin"
                      :value="approverPin"
                      :disabled="isEditingLocked || mintaAcc"
                      type="password"
                      inputmode="numeric"
                      pattern="[0-9]*"
                      maxlength="6"
                      autocomplete="off"
                      placeholder="••••••"
                      @keydown="preventNonNumericInput"
                      @input="updateApproverPin"
                    />
                    <label v-if="needsFloorApproval" class="floor-approval-alt">
                      <input v-model="mintaAcc" type="checkbox" :disabled="isEditingLocked || approverPin.length > 0" />
                      Tidak ada penyetuju: kirim nota untuk ACC pemilik
                    </label>
                  </div>
                </div>
              </div>
            </div>

            <div class="modal-footer">
              <button
                v-if="!['conflict', 'review', 'restoring'].includes(checkoutStatus)"
                type="button"
                class="confirm-button"
                :disabled="isRetry || isEditingLocked || transferProofBusy || !hasValidCashierPin
                  || !floorApprovalReady
                  || (checkoutStatus === 'rate_limited' && retryAfterSeconds > 0)"
                @click="completeTransaction"
              >
                {{ checkoutStatus === 'submitting' ? 'MENGIRIM...' : isRetry ? 'KIRIM ULANG NOTA YANG SAMA' : 'SELESAIKAN TRANSAKSI' }}
              </button>
              <div v-else class="checkout-conflict-actions">
                <p class="checkout-inline-message" role="alert">
                  Nota ditahan. Jangan kirim ulang atau membuat transaksi pengganti; minta penanggung jawab memeriksa.
                </p>
                <button type="button" class="cancel-button" @click="closeConfirmation">
                  TUTUP
                </button>
              </div>
            </div>
          </div>
        </Transition>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.cart-item-owner {
  display: inline-block;
  margin-left: 6px;
  padding: 0 6px;
  border-radius: 4px;
  background: var(--pos-accent-soft);
  font-size: 12px;
  font-weight: 600;
  vertical-align: middle;
}

.dp-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.dp-chips.dp-mode {
  margin-bottom: 12px;
}

.dp-chip {
  flex: 1 1 auto;
  min-height: 44px;
  padding: 8px 14px;
  border: 1px solid var(--pos-border);
  border-radius: 10px;
  background: var(--pos-field-bg);
  color: inherit;
  font: inherit;
  font-weight: 600;
  cursor: pointer;
}

.dp-chip.selected {
  border-color: var(--pos-accent);
  background: var(--pos-accent-soft);
  color: var(--pos-text);
}

.dp-chip:disabled {
  opacity: .55;
  cursor: default;
}

.dp-block {
  display: grid;
  gap: 10px;
  margin-bottom: 14px;
  padding: 12px;
  border-radius: 12px;
  background: var(--pos-surface-alt);
}

.dp-hint {
  margin: 6px 0 0;
  font-size: 0.85rem;
  color: var(--pos-text-muted);
}

.field-label {
  display: block;
  margin-bottom: 6px;
  font-weight: 600;
}

.mixed-note {
  margin: -4px 0 12px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--pos-warning-bg);
  color: var(--pos-warning-text);
}

.dp-total-note {
  font-size: 0.9rem;
}

.floor-approval {
  margin-top: 14px;
  text-align: left;
  padding: 12px;
  border: 1px solid var(--pos-danger, #d93a3a);
  border-radius: 10px;
  background: rgba(217, 58, 58, 0.06);
}

.floor-approval label[for='approver-pin'] {
  display: block;
  margin-bottom: 6px;
  color: var(--pos-text-muted);
  font-size: 14px;
  font-weight: 600;
}

#approver-pin {
  width: 100%;
  height: 56px;
  padding: 0 16px;
  box-sizing: border-box;
  border: 1px solid var(--pos-border);
  border-radius: 10px;
  background: var(--pos-field-bg);
  color: var(--pos-text);
  font-size: 26px;
  letter-spacing: 0.45em;
  text-align: center;
  outline: none;
}

#approver-pin:focus {
  border-color: var(--pos-accent);
  box-shadow: 0 0 0 3px var(--pos-accent-soft);
}

#approver-pin:disabled {
  opacity: 0.5;
}

.floor-approval-title {
  margin: 0 0 8px;
  font-weight: 600;
  color: var(--pos-danger, #d93a3a);
}

.floor-approval-alt input[type='checkbox'] {
  width: 20px;
  height: 20px;
  margin: 0;
}

.floor-approval-alt {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-top: 10px;
  font-weight: 400;
}

/* ========================================
   CART CONTAINER

   Keranjang sengaja tidak lagi berbentuk kartu penuh: hanya dibatasi garis
   di sisi kirinya supaya tidak memakan layar kanan (permintaan pemilik).
======================================== */

/*
 * Keranjang = panel samping penuh tinggi (31 Okt 2026), seperti sidebar di
 * master: latarnya sendiri, menempel ke tepi kanan layar. Jarak dalam diatur
 * di sini; App.vue hanya memberi kolomnya.
 */
.cart {
  position: sticky;
  top: 0;
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  padding: 14px 16px 14px;
  box-sizing: border-box;
}

/* ========================================
   CART HEADER
======================================== */

.cart-header {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-shrink: 0;
  padding: 2px 0 10px;
  border-bottom: 1px solid var(--pos-divider);
}

.cart-header h2 {
  margin: 0;
  color: var(--pos-text);
  font-size: 22px;
  font-weight: 700;
}

.cart-count {
  margin-left: auto;
  color: var(--pos-text-muted);
  font-size: 14px;
  font-variant-numeric: tabular-nums;
}

.floor-legend {
  flex-shrink: 0;
  margin: 6px 0 0;
  color: var(--pos-text-muted);
  font-size: 12px;
  line-height: 1.4;
}

/* ========================================
   CART ITEMS
   Baris dipisah garis tipis, bukan kartu: tiap barang sekitar 96px, kira-kira
   empat barang terlihat di tablet 601px.
======================================== */

.cart-items {
  flex: 1;
  min-height: 0;
  margin: 0 -16px;
  padding: 0 16px;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.cart-item {
  padding: 10px 0 10px;
  border-bottom: 1px solid var(--pos-divider);
}

.cart-item.is-discount-open {
  margin: 0 -16px;
  padding: 10px 16px;
  background: var(--pos-surface-alt);
}

.cart-item-top {
  display: flex;
  align-items: baseline;
  gap: 10px;
}

.cart-item-top h3 {
  flex: 1;
  min-width: 0;
  margin: 0;
  color: var(--pos-text);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.3;
  overflow-wrap: anywhere;
}

/* Barang meteran/kiloan: "1,5 m × Rp 25.000/m" di bawah nama, supaya jelas arti angka jumlahnya. */
.cart-item-satuan {
  display: block;
  margin-top: 2px;
  color: var(--pos-text-muted);
  font-size: 13px;
  font-weight: 600;
}

.cart-item-variant {
  display: block;
  color: var(--pos-text-muted);
  font-size: 13px;
  font-weight: 500;
}

.cart-item-total {
  flex-shrink: 0;
  color: var(--pos-text);
  font-size: 16px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

/* Satu baris kontrol: jumlah | harga | % | hapus. Semua tinggi 44px. */
.cart-item-row {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
}

.cart-item-row button {
  display: flex;
  justify-content: center;
  align-items: center;
  flex-shrink: 0;
  height: 44px;
  padding: 0;
  border: 1px solid var(--pos-border);
  border-radius: 8px;
  background: var(--pos-surface);
  color: var(--pos-text);
  font-size: 20px;
  line-height: 1;
  cursor: pointer;
  transition:
    background-color 0.15s ease,
    border-color 0.15s ease,
    opacity 0.15s ease;
}

.cart-item-row button:hover:not(:disabled) {
  background: var(--pos-hover);
  border-color: var(--pos-accent);
}

.cart-item-row button:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}

/* Stepper jumlah: tiga bagian menyatu jadi satu kontrol. */
.qty-stepper {
  display: flex;
  flex-shrink: 0;
}

.qty-stepper button {
  width: 38px;
}

.qty-stepper button:first-child {
  border-right: none;
  border-radius: 8px 0 0 8px;
}

.qty-stepper button:last-child {
  border-left: none;
  border-radius: 0 8px 8px 0;
}

.quantity-input {
  width: 44px;
  height: 44px;
  padding: 0;
  box-sizing: border-box;
  border: 1px solid var(--pos-border);
  border-radius: 0;
  background: var(--pos-field-bg);
  color: var(--pos-text);
  font-size: 17px;
  font-weight: 700;
  text-align: center;
  outline: none;
  cursor: text;
}

.quantity-input::-webkit-inner-spin-button,
.quantity-input::-webkit-outer-spin-button {
  margin: 0;
  -webkit-appearance: none;
}

.quantity-input[type='number'] {
  appearance: textfield;
}

.quantity-input:focus {
  border-color: var(--pos-accent);
}

/* Harga satuan: mengisi sisa ruang baris. */
.cart-price-input {
  position: relative;
  display: flex;
  flex: 1;
  min-width: 0;
}

.cart-price-input .at {
  position: absolute;
  left: 9px;
  top: 50%;
  transform: translateY(-50%);
  color: var(--pos-text-muted);
  font-size: 13px;
  pointer-events: none;
}

.cart-price-input input {
  width: 100%;
  min-width: 0;
  height: 44px;
  padding: 0 9px 0 24px;
  box-sizing: border-box;
  border: 1px solid var(--pos-border);
  border-radius: 8px;
  background: var(--pos-field-bg);
  color: var(--pos-text);
  font-size: 15px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  text-align: right;
}

.cart-price-input input:focus {
  border-color: var(--pos-accent);
  outline: none;
}

.cart-price-input input.price-input-invalid {
  border-color: var(--pos-danger);
  background: var(--pos-outstock-bg);
  color: var(--pos-outstock-text);
}

/* Tombol diskon: "%" saat belum ada diskon, "−10%" saat sudah. */
.cart-item-row .discount-button {
  min-width: 48px;
  padding: 0 8px;
  color: var(--pos-accent);
  font-size: 15px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.cart-item-row .discount-button.is-active {
  border-color: var(--pos-accent);
  background: var(--pos-accent-soft);
}

.cart-item-row .remove-button {
  width: 40px;
  color: var(--pos-danger);
}

.cart-item-row .remove-button:hover:not(:disabled) {
  background: var(--pos-outstock-bg);
  border-color: var(--pos-danger);
}

/* Baris kecil di bawah: harga asal kalau didiskon, lalu kode floor. */
.cart-item-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 5px;
  color: var(--pos-text-muted);
  font-size: 12px;
}

.discount-note {
  text-decoration: line-through;
  font-variant-numeric: tabular-nums;
}

.floor-code {
  margin-left: auto;
  color: var(--pos-text-muted);
  font-size: 11px;
  letter-spacing: 0.04em;
  white-space: nowrap;
}

.floor-code strong {
  margin-left: 3px;
  color: var(--pos-text);
  font-family: 'SFMono-Regular', ui-monospace, 'Roboto Mono', Menlo, monospace;
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.08em;
}

/* Panel pilihan diskon di bawah barang yang sedang diubah. */
.discount-panel {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.discount-chip {
  min-width: 52px;
  height: 40px;
  padding: 0 10px;
  border: 1px solid var(--pos-border);
  border-radius: 999px;
  background: var(--pos-surface);
  color: var(--pos-text);
  font-size: 15px;
  font-weight: 600;
  cursor: pointer;
}

.discount-chip:hover {
  border-color: var(--pos-accent);
  background: var(--pos-hover);
}

.discount-chip.is-reset {
  color: var(--pos-text-muted);
  font-weight: 500;
}

.discount-custom {
  width: 64px;
  height: 40px;
  padding: 0 10px;
  box-sizing: border-box;
  border: 1px solid var(--pos-border);
  border-radius: 999px;
  background: var(--pos-field-bg);
  color: var(--pos-text);
  font-size: 15px;
  text-align: center;
}

.discount-rupiah {
  width: 104px;
}

.discount-custom:focus {
  border-color: var(--pos-accent);
  outline: none;
}

/* ========================================
   EMPTY CART
======================================== */

.empty-cart {
  margin-top: 48px;
  color: var(--pos-text-muted);
  font-size: 15px;
  line-height: 1.5;
  text-align: center;
}

/* ========================================
   CHECKOUT FEEDBACK
======================================== */

.checkout-feedback,
.checkout-inline-message {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  margin: 0 0 10px;
  border: 1px solid var(--pos-border);
  border-radius: 8px;
  color: var(--pos-text);
  font-size: 14px;
}

.checkout-feedback.is-error,
.checkout-feedback.is-conflict,
.checkout-feedback.is-review,
.checkout-feedback.is-retryable,
.checkout-feedback.is-rate_limited,
.checkout-inline-message {
  border-color: var(--pos-danger);
  background: var(--pos-outstock-bg);
  color: var(--pos-outstock-text);
}

/*
 * Bukti transfer yang belum terkirim bukan penolakan: blok ini satu-satunya
 * isinya, jadi warnanya memakai token peringatan, bukan bahaya. Dipisah dari
 * `is-${checkoutStatus}` supaya nota sukses tidak lagi dicat hijau di keranjang
 * sementara kesalahan nyata tetap merah.
 */
.checkout-feedback.is-proof-only {
  border-color: var(--pos-warning-border);
  background: var(--pos-warning-bg);
  color: var(--pos-warning-text);
}

.checkout-feedback button {
  align-self: flex-start;

  min-height: 44px;

  padding: 0 14px;

  border: 1px solid var(--pos-border);

  border-radius: 8px;

  background: var(--pos-surface);

  color: var(--pos-text);

  font-size: 14px;

  font-weight: 600;

  cursor: pointer;
}

.checkout-feedback .discard-button {
  border-color: var(--pos-danger);
  color: var(--pos-danger);
}

/*
 * Gaya baner antrean dihapus bersama banernya (2026-10-09): notifikasi antrean
 * sekarang hidup di `TransactionHistory.vue` dan memakai token peringatan POS.
 */

/* ========================================
   CART FOOTER
======================================== */

.checkout-conflict-actions {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.checkout-conflict-actions .cancel-button {
  align-self: flex-end;
}

.cart-footer {
  flex-shrink: 0;
  padding: 12px 0 0;
  border-top: 1px solid var(--pos-divider);
}

.total-row {
  display: flex;

  align-items: center;

  width: 100%;

  margin-bottom: 12px;
}

.total {
  display: flex;

  align-items: center;

  gap: 10px;

  color: var(--pos-text-muted);

  font-size: 16px;
}

.total strong {
  color: var(--pos-text);

  font-size: 26px;

  font-weight: 700;
}

/* ========================================
   CLEAR CART
======================================== */

.clear-cart-button {
  display: flex;

  justify-content: center;

  align-items: center;

  width: 48px;

  height: 48px;

  margin-left: auto;

  padding: 12px;

  border: 1px solid var(--pos-border);

  border-radius: 10px;

  background: var(--pos-surface);

  cursor: pointer;

  transition:
    background-color 0.15s ease,
    border-color 0.15s ease,
    opacity 0.15s ease;
}

.clear-cart-button img {
  width: 20px;

  height: 20px;

  object-fit: contain;
}

.clear-cart-button:hover:not(:disabled) {
  background: var(--pos-hover);

  border-color: var(--pos-danger);
}

.clear-cart-button:disabled {
  opacity: 0.35;

  cursor: not-allowed;
}

/* ========================================
   PAY BUTTON

   Satu-satunya tombol aksen teal bersama tombol konfirmasi di modal.
======================================== */

.pay-button {
  width: 100%;

  height: 56px;

  border: none;

  border-radius: 10px;

  background: var(--pos-accent);

  color: var(--pos-accent-contrast);

  font-size: 20px;

  font-weight: 700;

  letter-spacing: 0.04em;

  cursor: pointer;

  transition:
    background-color 0.15s ease,
    opacity 0.15s ease;
}

.pay-button:hover:not(:disabled) {
  background: var(--pos-accent-hover);
}

.pay-button:disabled {
  opacity: 0.4;

  cursor: not-allowed;
}

/* ========================================
   MODAL OVERLAY
======================================== */

.modal-overlay {
  position: fixed;

  inset: 0;

  z-index: 1000;

  display: flex;

  justify-content: center;

  align-items: center;

  padding: 16px;

  background: var(--pos-overlay);
}

/* ========================================
   MODAL

   Hampir memenuhi layar tablet: keputusan pemilik 2026-09-29 supaya
   pengambilan + metode bayar + pembayaran bisa berdampingan.
======================================== */

.confirmation-modal {
  display: flex;

  flex-direction: column;

  width: min(1240px, 96vw);

  height: min(780px, 92vh);

  background: var(--pos-surface);

  border: 1px solid var(--pos-border);

  border-radius: 12px;

  box-shadow: var(--pos-shadow);

  overflow: hidden;

  box-sizing: border-box;
}

/* ========================================
   CHECKOUT STEP
======================================== */

.checkout-progress {
  display: flex;
  flex-shrink: 0;
  gap: 20px;
  margin: 0;
  padding: 12px 22px 0;
  list-style: none;
  color: var(--pos-text-muted);
  font-size: 13px;
}

.checkout-progress li {
  display: flex;
  align-items: center;
  gap: 7px;
}

.checkout-progress li > span {
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border: 1px solid var(--pos-border);
  border-radius: 50%;
  font-variant-numeric: tabular-nums;
}

.checkout-progress [aria-current='step'] {
  color: var(--pos-text);
  font-weight: 700;
}

.checkout-progress [aria-current='step'] > span {
  background: var(--pos-text);
  border-color: var(--pos-text);
  color: var(--pos-surface);
}

.checkout-progress .is-complete > span {
  background: var(--pos-surface-alt);
}

.checkout-step {
  display: flex;

  flex-direction: column;

  width: 100%;

  flex: 1;
  min-height: 0;
}

/* ========================================
   MODAL HEADER
======================================== */

.modal-header {
  flex-shrink: 0;

  padding: 18px 22px;

  border-bottom: 1px solid var(--pos-border);
}

.modal-header h2 {
  margin: 0;

  color: var(--pos-text);

  font-size: 24px;

  font-weight: 700;
}

/* ========================================
   STEP HEADER
======================================== */

.step-header {
  display: flex;

  align-items: center;

  gap: 12px;
}

/* ========================================
   BACK BUTTON
======================================== */

.back-button {
  display: flex;

  justify-content: center;

  align-items: center;

  width: 44px;

  height: 44px;

  flex-shrink: 0;

  padding: 0;

  border: 1px solid var(--pos-border);

  border-radius: 10px;

  background: var(--pos-surface);

  color: var(--pos-text);

  font-size: 22px;

  line-height: 1;

  cursor: pointer;
}

.back-button:hover {
  background: var(--pos-hover);

  border-color: var(--pos-accent);
}

/* ========================================
   MODAL BODY
======================================== */

.modal-body {
  flex: 1;

  min-height: 0;

  padding: 18px 22px;

  overflow-y: auto;
}

/*
 * Dua kolom di layar lebar, satu kolom di layar sempit. Modal yang lebar
 * membuat pengambilan dan pembayaran bisa dibaca bersamaan.
 */

/*
 * Tinggi kolom = setinggi isinya, minimal setinggi badan modal (2026-11-06).
 * Dulu `height: 100%` + `min-height: 0` di kolom: begitu layar memendek
 * (keyboard Samsung terbuka di tablet tegak, tinggi tinggal ~600px) baris grid
 * diperas di bawah tinggi isinya dan bagian Pembayaran menimpa Nama Pelanggan.
 * Sekarang yang menggulir adalah `.modal-body`, isi tidak pernah bertumpuk.
 */
.checkout-columns {
  display: grid;

  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);

  gap: 22px;

  min-height: 100%;
}

.checkout-pane {
  display: flex;

  flex-direction: column;

  min-width: 0;
}

.pane-title {
  margin: 0 0 10px;

  color: var(--pos-text-muted);

  font-size: 13px;

  font-weight: 700;

  letter-spacing: 0.06em;

  text-transform: uppercase;
}

.step-description {
  margin: 0 0 14px;

  color: var(--pos-text-muted);

  font-size: 15px;

  line-height: 1.5;
}

/* ========================================
   DAFTAR BARANG (LANGKAH 1)
======================================== */

.confirmation-list {
  min-height: 0;

  overflow-y: auto;
}

.confirmation-item {
  display: flex;

  justify-content: space-between;

  gap: 16px;

  padding: 12px 14px;

  margin-bottom: 8px;

  background: var(--pos-surface-alt);

  border: 1px solid var(--pos-border);

  border-radius: 10px;
}

.confirmation-item-info {
  display: flex;

  flex-direction: column;

  gap: 4px;

  min-width: 0;
}

.confirmation-item-info strong {
  color: var(--pos-text);

  font-size: 16px;

  line-height: 1.4;
}

.confirmation-item-info span {
  color: var(--pos-text-muted);

  font-size: 14px;
}

.confirmation-item-total {
  flex-shrink: 0;

  align-self: center;

  color: var(--pos-text);

  font-size: 16px;
}

/* ========================================
   RINGKASAN
======================================== */

/* Harga pricelist dicoret + potongan per baris di Konfirmasi Pesanan (2026-11-24). */
.confirmation-item-total {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
  text-align: right;
}

.harga-coret {
  color: var(--pos-text-muted);
  font-weight: 400;
}

.confirmation-item-total .harga-coret {
  font-size: 0.85em;
}

.potongan-baris {
  color: var(--pos-success-text);
  font-size: 0.8em;
  font-weight: 600;
}

/* Potongan dari pricelist: warna sukses supaya terbaca sebagai keuntungan pembeli. */
.summary-row.summary-potongan strong {
  color: var(--pos-success-text);
}

.total-angka {
  display: flex;
  flex-direction: column;
  line-height: 1.15;
}

.total-hemat {
  color: var(--pos-success-text);
  font-size: 13px;
  font-weight: 600;
}

.summary-pane {
  align-self: start;

  padding: 16px;

  background: var(--pos-surface-alt);

  border: 1px solid var(--pos-border);

  border-radius: 10px;
}

.summary-row {
  display: flex;

  justify-content: space-between;

  align-items: center;

  gap: 12px;

  padding: 8px 0;

  color: var(--pos-text-muted);

  font-size: 15px;
}

.summary-row strong {
  color: var(--pos-text);

  font-size: 16px;
}

.summary-total {
  margin-top: 6px;

  padding-top: 12px;

  border-top: 1px solid var(--pos-border);

  color: var(--pos-text);

  font-weight: 600;
}

.summary-total strong {
  font-size: 22px;

  font-weight: 700;
}

/* ========================================
   CONFIRMATION FOOTER
======================================== */

.confirmation-footer {
  flex-shrink: 0;

  padding: 16px 22px;

  border-top: 1px solid var(--pos-border);

  background: var(--pos-surface);
}

.confirmation-total {
  display: flex;

  justify-content: space-between;

  align-items: center;

  margin-bottom: 14px;

  color: var(--pos-text-muted);

  font-size: 15px;
}

.confirmation-total strong {
  color: var(--pos-text);

  font-size: 24px;

  font-weight: 700;
}

/* ========================================
   CONFIRMATION ACTIONS
======================================== */

.confirmation-actions {
  display: flex;

  gap: 12px;

  width: 100%;

  max-width: 460px;

  margin-left: auto;
}

/* ========================================
   OPTION CARD (PENGAMBILAN / METODE BAYAR)
======================================== */

.option-card {
  display: flex;

  align-items: center;

  gap: 12px;

  width: 100%;

  box-sizing: border-box;

  min-height: 56px;

  padding: 14px 16px;

  margin-bottom: 10px;

  border: 1px solid var(--pos-border);

  border-radius: 10px;

  background: var(--pos-surface);

  color: var(--pos-text);

  font-size: 16px;

  cursor: pointer;

  transition:
    background-color 0.15s ease,
    border-color 0.15s ease;
}

.option-card:hover {
  background: var(--pos-hover);

  border-color: var(--pos-accent);
}

/* Pilihan aktif memakai aksen teal yang sama dengan tombol Bayar. */
.option-card.selected {
  border-color: var(--pos-accent);

  background: var(--pos-accent-soft);

  font-weight: 600;
}

.option-card input {
  width: 20px;

  height: 20px;

  margin: 0;

  accent-color: var(--pos-accent);
}

/* ========================================
   METODE PEMBAYARAN SEBARIS

   Permintaan pemilik 2026-10-08: tiga pilihan pembayaran berdampingan, bukan
   bertumpuk. Kartu di dalam baris membagi lebar pane sama rata, jadi tingginya
   ikut sama walau labelnya dua baris.

   Ambang `min-width` diukur, bukan ditebak: kata terpanjang di sini
   "Transfer" ≈ 65px pada huruf 16px, ditambah radio 20px, jarak 12px, dan
   padding terkecil 2x14px (aturan layar pendek) = 125px. Ambangnya dipasang
   136px supaya perbedaan huruf antar perangkat tidak memecah tata letak.
   Di bawah jumlah itu barisnya pecah sendiri (di panel tersempit ketiganya
   kembali bertumpuk seperti sebelumnya), jadi tidak ada label yang perlu
   dipotong dan tidak ada kontrol yang menggantung separuh baris.
======================================== */

.payment-options {
  display: flex;

  flex-wrap: wrap;

  gap: 10px;
}

.payment-options .option-card {
  flex: 1 1 0;

  width: auto;

  min-width: 136px;

  margin-bottom: 0;

  justify-content: center;

  text-align: center;
}

/*
 * Di dalam baris ini huruf pilihan aktif sengaja tidak ditebalkan. Diukur pada
 * 601x1007: "Bank Transfer" 94px saat biasa dan ~103px saat tebal, sedangkan
 * ruang teksnya 98px — menebalkan saja cukup untuk memaksa baris kedua, jadi
 * tinggi kartu berubah (56px -> 72px) tepat saat kasir memilih. Penanda
 * aktifnya tetap tiga: border aksen, latar aksen lembut, dan titik radio yang
 * terisi (`.option-card.selected` di atas tetap berlaku untuk pilihan lain).
 */
.payment-options .option-card.selected {
  font-weight: 400;
}

/* ========================================
   KOLOM ISIAN
======================================== */

.field-block {
  margin-top: 14px;
}

.field-block label {
  display: block;

  margin-bottom: 6px;

  color: var(--pos-text-muted);

  font-size: 14px;

  font-weight: 600;
}

.field-block input,
.field-block select {
  width: 100%;

  height: 52px;

  padding: 0 14px;

  box-sizing: border-box;

  border: 1px solid var(--pos-border);

  border-radius: 10px;

  background: var(--pos-field-bg);

  color: var(--pos-text);

  font-size: 18px;

  outline: none;
}

.field-block input:focus,
.field-block select:focus {
  border-color: var(--pos-accent);
  box-shadow: 0 0 0 3px var(--pos-accent-soft);
}

/* ========================================
   SARAN NOMINAL UANG TUNAI

   Tombol jari minimal 44px seperti kontrol lain; warnanya tetap dari token,
   tanpa aksen teal karena aksen itu hanya untuk Bayar, Konfirmasi, dan fokus
   kotak pencarian.
======================================== */

.cash-suggestions {
  margin-top: 12px;
}

.cash-suggestions-hint {
  margin: 0 0 6px;

  color: var(--pos-text-muted);

  font-size: 12px;
}

/*
 * Jarak antar chip nominal (permintaan pemilik, 2026-10-07): 8px membuat
 * empat chip bertumpuk terlihat seperti satu balok, terutama chip yang
 * terpilih dengan border tebal. 12px memberi jarak yang jelas tanpa membuat
 * barisnya patah lebih awal di keranjang sempit.
 */
.cash-suggestion-list {
  display: flex;

  flex-wrap: wrap;

  justify-content: center;

  gap: 12px;
}

.cash-suggestion {
  min-height: 44px;

  padding: 0 14px;

  border: 1px solid var(--pos-border);

  border-radius: 8px;

  background: var(--pos-surface-alt);

  color: var(--pos-text);

  font-size: 15px;

  font-weight: 600;

  cursor: pointer;

  transition:
    background-color 0.15s ease,
    border-color 0.15s ease,
    opacity 0.15s ease;
}

.cash-suggestion:hover:not(:disabled) {
  background: var(--pos-hover);
}

.cash-suggestion.selected {
  border-color: var(--pos-text);
  background: var(--pos-field-bg);
}

.cash-suggestion:disabled {
  opacity: 0.4;

  cursor: not-allowed;
}

/* ========================================
   CHANGE
======================================== */

.campur-bayar {
  display: grid;
  gap: 10px;
}

.campur-baris {
  display: grid;
  grid-template-columns: minmax(110px, 0.8fr) 1.2fr;
  gap: 10px;
  align-items: center;
}

.campur-baris input {
  min-width: 0;
}

.campur-kurang strong {
  color: var(--danger, #b42318);
}

.change-row {
  display: flex;

  justify-content: space-between;

  align-items: center;

  margin-top: 14px;

  padding-top: 12px;

  border-top: 1px solid var(--pos-border);

  color: var(--pos-text-muted);

  font-size: 15px;
}

.change-row strong {
  color: var(--pos-text);

  font-size: 22px;

  font-weight: 700;
}

/* ========================================
   PAYMENT TOTAL
======================================== */

.payment-total {
  display: flex;

  justify-content: space-between;

  align-items: center;

  margin-top: 18px;

  padding: 14px 16px;

  border: 1px solid var(--pos-border);

  border-radius: 10px;

  background: var(--pos-surface-alt);

  color: var(--pos-text-muted);

  font-size: 15px;
}

.payment-total strong {
  color: var(--pos-text);

  font-size: 24px;

  font-weight: 700;
}

/* ========================================
   CASHIER PIN
======================================== */

.cashier-pin-input label {
  display: block;

  margin-bottom: 8px;

  color: var(--pos-text-muted);

  font-size: 14px;

  font-weight: 600;
}

.cashier-pin-input input {
  width: 100%;

  height: 72px;

  padding: 0 16px;

  box-sizing: border-box;

  border: 1px solid var(--pos-border);

  border-radius: 10px;

  background: var(--pos-field-bg);

  color: var(--pos-text);

  font-size: 32px;

  letter-spacing: 0.45em;

  text-align: center;

  outline: none;
}

.cashier-pin-input input:focus {
  border-color: var(--pos-accent);
  box-shadow: 0 0 0 3px var(--pos-accent-soft);
}

.cashier-pin-input p {
  margin: 8px 0 0;

  color: var(--pos-text-muted);

  font-size: 14px;

  text-align: right;
}

/*
 * Peringatan "PIN belum dikenal" rata kiri: isinya kalimat, bukan angka.
 */
.cashier-pin-input .pin-unknown {
  padding: 8px 10px;

  border: 1px solid var(--pos-border);
  border-radius: 8px;

  background: var(--pos-surface-alt);

  color: var(--pos-text-muted);

  font-size: 13px;
  line-height: 1.45;

  text-align: left;
}

/* ========================================
   TRANSFER PROOF
======================================== */

.transfer-proof-input {
  position: absolute;

  width: 1px;

  height: 1px;

  overflow: hidden;

  clip: rect(0, 0, 0, 0);

  white-space: nowrap;

  clip-path: inset(50%);
}

.proof-select-button {
  display: flex;

  justify-content: center;

  align-items: center;

  min-height: 54px;

  padding: 0 16px;

  box-sizing: border-box;

  border: 1px solid var(--pos-border);

  border-radius: 10px;

  background: var(--pos-surface);

  color: var(--pos-text);

  font-size: 15px;

  font-weight: 700;

  cursor: pointer;
}

.proof-actions {
  display: grid;

  grid-template-columns: repeat(2, minmax(0, 1fr));

  gap: 10px;
}

.proof-select-button:hover {
  background: var(--pos-hover);

  border-color: var(--pos-accent);
}

.transfer-proof-preview {
  display: flex;

  justify-content: center;

  margin-top: 14px;

  padding: 8px;

  border: 1px solid var(--pos-border);

  border-radius: 10px;

  background: var(--pos-surface-alt);
}

.transfer-proof-preview img {
  display: block;

  width: 100%;

  max-height: 260px;

  object-fit: contain;

  border-radius: 6px;
}

/* ========================================
   MODAL FOOTER
======================================== */

.modal-footer {
  display: flex;

  align-items: center;

  gap: 16px;

  flex-shrink: 0;

  padding: 14px 22px;

  border-top: 1px solid var(--pos-border);
}

/* ========================================
   MODAL BUTTONS
======================================== */

.cancel-button,
.confirm-button {
  flex: 1;

  min-height: 56px;

  padding: 0 20px;

  border-radius: 10px;

  font-size: 16px;

  font-weight: 700;

  cursor: pointer;
}

.cancel-button {
  background: var(--pos-surface);

  color: var(--pos-text);

  border: 1px solid var(--pos-border);
}

.cancel-button:hover {
  background: var(--pos-hover);

  border-color: var(--pos-accent);
}

/* Tombol aksen teal: konfirmasi pembayaran dan penyelesaian transaksi. */
.confirm-button {
  margin-left: auto;

  min-width: 260px;

  background: var(--pos-accent);

  color: var(--pos-accent-contrast);

  border: 1px solid var(--pos-accent);
}

.confirm-button:hover:not(:disabled) {
  background: var(--pos-accent-hover);
}

/*
 * Tombol konfirmasi di kolom pembayaran: selebar kolom, menempel ke dasar
 * pane (`margin-top: auto`) supaya sejajar dengan dasar kolom pengambilan
 * yang lebih tinggi; `margin-bottom` total di bawah menjaga jarak minimum
 * 14px saat pane memendek (satu kolom di layar sempit).
 */
.payment-confirm {
  /* `flex: none` membatalkan `flex: 1` era footer (tombol memenuhi baris)
     yang di kolom vertikal malah membuat tombol setinggi sisa pane. */
  flex: none;
  width: 100%;
  min-width: 0;
  margin: auto 0 0;
}

/* Total satu-satunya pemakai kelas ini adalah langkah pembayaran, yang kini
   selalu diikuti tombol `.payment-confirm`: jarak minimum 14px bahkan saat
   pane memendek dan `margin-top: auto` tombol menjadi nol. */
.payment-total {
  margin-bottom: 14px;
}

/* Umpan balik tekan (bukan gerak otomatis): tombol terasa ditekan kasir. */
.confirm-button:active:not(:disabled) {
  transform: translateY(1px);
}

.confirm-button:disabled {
  opacity: 0.4;

  cursor: not-allowed;
}

/* ========================================
   CHECKOUT STEP TRANSITION
======================================== */

.slide-forward-enter-active,
.slide-forward-leave-active {
  transition:
    transform 0.25s ease,
    opacity 0.25s ease;
}

.slide-forward-enter-from {
  opacity: 0;

  transform: translateX(35px);
}

.slide-forward-leave-to {
  opacity: 0;

  transform: translateX(-35px);
}

.slide-back-enter-active,
.slide-back-leave-active {
  transition:
    transform 0.25s ease,
    opacity 0.25s ease;
}

.slide-back-enter-from {
  opacity: 0;

  transform: translateX(-35px);
}

.slide-back-leave-to {
  opacity: 0;

  transform: translateX(35px);
}

/* ========================================
   TABLET TEGAK: KERANJANG DI BAWAH DAFTAR

   Ambang 900px mengikuti App.vue: Galaxy Tab A7 Lite (1007x601) tetap dua
   kolom, jadi tumpukan hanya untuk layar yang benar-benar sempit.
======================================== */

@media (max-width: 900px) {
  .cart {
    position: static;
  }

  /* Panel bawah: judul keranjang = tombol naik/turun (lihat keranjangTerbuka). */
  .cart.is-sheet {
    height: auto;
    padding-top: 6px;
  }

  .cart.is-sheet .cart-header {
    min-height: 48px;
    align-items: center;
    padding: 0 0 6px;
    cursor: pointer;
    -webkit-tap-highlight-color: transparent;
  }

  .cart-toggle {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    min-height: 40px;
    padding: 0 12px;
    border: 1px solid var(--pos-border);
    border-radius: 999px;
    color: var(--pos-text);
    font-size: 15px;
    font-weight: 600;
  }

  .cart-count + .cart-toggle {
    margin-left: 0;
  }

  .cart-header > h2 + .cart-toggle {
    margin-left: auto;
  }

  .cart-toggle svg {
    transition: transform 0.15s ease;
  }

  .cart-toggle svg.is-open {
    transform: rotate(180deg);
  }

  /*
   * Terbuka: daftar barang dalam panel setinggi maksimal 58% layar dan
   * menggulir sendiri; daftar barang di atasnya mengecil (diatur App.vue).
   */
  .cart.is-sheet .cart-items {
    flex: none;
    max-height: 58dvh;
  }

  .cart.is-collapsed .cart-items,
  .cart.is-collapsed .floor-legend {
    display: none;
  }

  .cart.is-collapsed .cart-header {
    border-bottom: none;
  }

  /*
   * Tablet tegak (2026-11-06): keranjang ada di bawah daftar barang dan
   * halaman yang menggulir, jadi begitu ada 2-3 barang tombol BAYAR turun
   * keluar layar (diukur 601x1007: BAYAR di y=1066). Total + BAYAR sekarang
   * menempel di dasar layar dan selalu terlihat, tanpa perlu menggeser.
   * Satu baris: total di kiri, BAYAR di kanan (hemat tinggi ~60px).
   */
  .cart-footer {
    position: sticky;
    bottom: 0;
    z-index: 5;
    margin: 0 -16px;
    padding: 10px 16px calc(10px + env(safe-area-inset-bottom, 0px));
    background: var(--pos-surface);
    box-shadow: var(--pos-shadow-soft);
  }

  .cart-footer .total-row {
    margin-bottom: 0;
  }

  .cart-footer:has(.total-row) {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(160px, 45%);
    align-items: center;
    column-gap: 12px;
  }

  .cart-footer > .checkout-feedback {
    grid-column: 1 / -1;
    margin-bottom: 8px;
  }

  .cart-footer .pay-button {
    margin: 0;
  }
}

/*
 * Jendela tersempit (365px): total "Rp 106.000" (26px tebal, ~150px) + tombol
 * hapus 48px tidak muat di samping BAYAR 160px; total terpotong. Di sini
 * kembali bertumpuk: baris total di atas, BAYAR selebar layar di bawahnya.
 */
@media (max-width: 480px) {
  .cart-footer:has(.total-row) {
    grid-template-columns: minmax(0, 1fr);
    row-gap: 8px;
  }
}

/* ========================================
   LAYAR PENDEK: MODAL TETAP MUAT

   Tablet mendatar hanya sekitar 600px tinggi, sementara modal checkout
   memuat pengambilan + metode bayar + pembayaran sekaligus. Yang dirapatkan
   hanya jarak dan tinggi kolom isian; ukuran huruf dan tombol tetap besar.
======================================== */

@media (max-height: 720px) {
  .confirmation-modal {
    height: min(780px, 94vh);
  }

  .modal-header {
    padding: 12px 18px;
  }

  .modal-header h2 {
    font-size: 21px;
  }

  .modal-body {
    padding: 12px 18px;
  }

  .pane-title {
    margin-bottom: 8px;
  }

  .step-description {
    margin-bottom: 10px;
    font-size: 14px;
  }

  .option-card {
    min-height: 48px;

    padding: 10px 14px;
    margin-bottom: 8px;
  }

  .field-block input {
    height: 46px;
  }

  .payment-total {
    margin-top: 12px;

    padding: 10px 14px;
  }

  .payment-total strong {
    font-size: 20px;
  }

  .summary-pane {
    padding: 12px;
  }

  .summary-row {
    padding: 5px 0;
  }

  .cashier-pin-input input {
    height: 60px;

    font-size: 26px;
  }

  .modal-footer {
    padding: 10px 18px;
  }

  .cancel-button,
  .confirm-button {
    min-height: 50px;
  }
}

/* ========================================
   LAYAR SEMPIT: SATU KOLOM
======================================== */

/*
 * Tablet mendatar (2026-11-06): daftar barang 4+ baris membuat badan modal
 * menggulir dan ringkasan ikut hilang ke atas. Ringkasan sekarang menempel di
 * atas kolom kanan selama kolom kiri digulir. Hanya dua kolom; di layar tegak
 * ringkasan ada di bawah daftar dan ikut menggulir seperti biasa.
 */
@media (min-width: 901px) {
  .summary-pane {
    position: sticky;
    top: 0;
  }
}

@media (max-width: 900px) {
  .checkout-progress {
    justify-content: space-between;
    gap: 8px;
    padding: 12px 16px 0;
    font-size: 12px;
  }

  .checkout-progress li {
    gap: 5px;
  }

  .checkout-columns {
    grid-template-columns: minmax(0, 1fr);
  }

  .confirmation-actions {
    max-width: none;
  }

  .confirm-button {
    min-width: 0;
    width: 100%;
  }

  .modal-footer {
    flex-direction: column;
    align-items: stretch;
    gap: 10px;
  }
}
@media (prefers-reduced-motion: reduce) {
  .slide-forward-enter-active,
  .slide-forward-leave-active,
  .slide-back-enter-active,
  .slide-back-leave-active {
    transition: none;
  }
}
</style>
