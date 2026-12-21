{% comment %}Service worker aplikasi gudang (21 Des 2026). Dilayani /gudang/sw.js (views.gudang.sw), cakupan /gudang/.
Hanya dua alamat yang disentuh; halaman lain (Siapkan, masuk, dll.) dibiarkan lewat jaringan seperti biasa, jadi
layar galat sambungan Ril tetap muncul di sana.
- Halaman opname (Hitung stok): disimpan di Cache Storage sekali saat dipasang dan setiap kali terbuka dengan sinyal.
  Membukanya: tunggu jaringan sebentar (sinyal lemah), lalu pakai simpanan; jaringan tetap memperbaruinya.
- Beranda gudang (/gudang/, alamat awal Ril) tanpa sinyal: diarahkan ke halaman opname kalau sudah tersimpan.
Ganti VERSI kalau isi berkas ini berubah supaya simpanan lama dibuang.{% endcomment %}
const VERSI = 'gudang-opname-1';
const HAL = '{% url "gudang:opname" %}';
const AWAL = '{% url "gudang:beranda" %}';
const TUNGGU = 4000;

async function simpan(r){
  if (r && r.ok && !r.redirected && r.type === 'basic') await (await caches.open(VERSI)).put(HAL, r);
}

self.addEventListener('install', e => {
  e.waitUntil((async () => {
    try { await simpan(await fetch(HAL, {credentials: 'same-origin', cache: 'no-store'})); } catch (err) {}
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', e => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) if (k.startsWith('gudang-') && k !== VERSI) await caches.delete(k);
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET' || req.mode !== 'navigate') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  const iniHal = url.pathname === HAL, beranda = url.pathname === AWAL;
  if (!iniHal && !beranda) return;
  const jaringan = fetch(req);
  // Salinan disimpan sebelum halaman membaca isinya (callback ini terdaftar lebih dulu).
  e.waitUntil(iniHal ? jaringan.then(r => simpan(r.clone())).catch(() => {}) : jaringan.catch(() => {}));
  e.respondWith((async () => {
    const simpanan = await caches.match(HAL, {cacheName: VERSI});
    if (iniHal && simpanan) {
      const lambat = new Promise(ok => setTimeout(() => ok(null), TUNGGU));
      try { return (await Promise.race([jaringan, lambat])) || simpanan; } catch (err) { return simpanan; }
    }
    try { return await jaringan; } catch (err) {
      if (beranda && simpanan) return Response.redirect(new URL(HAL, self.location.origin).href, 302);
      return Response.error();   // galat sambungan biasa: Ril menampilkan layar galatnya sendiri
    }
  })());
});
