# SERAH TERIMA NOVA: rancangan yang siap dieksekusi (12 Nov 2026)

Untuk Nova di chat lain (project "Toko!!"). Ditulis padat untuk Nova, bukan untuk Daniel.
Asal: chat Claude Code "Aplikasi installation setup" (762 giliran, 9–11 Nov). Kutipan Daniel = kata aslinya.
Baca juga:
- `claude/rancangan-tim-siapkan-po.md` (A, ringkas)
- `claude/rancangan-tanggung-jawab-barang.md` (dasar D, aturan tanggung jawab)
- `claude/rancangan-ril-offline-lan.md` (rancangan chat lain: Ril cetak, gudang offline, sync LAN)
- `claude/antrian-fitur.md` (antrian lama). Bagian Siapkan & "Urutan kerja" di sana **sudah usang**; yang berlaku dokumen ini.

---

## 0. Status sekarang

- **Repo.** Device `E:\Project\ril-sistem` (bridge: `~/mnt/ril-sistem`), branch `main`. HEAD `85537a8` "Tim gudang, PIC per rak, Siapkan tanpa login (PIN), PO per PIC". Daniel sudah commit + push sendiri.
- **Migrasi master terakhir:** `0048_pic_rak_tim`. Berikutnya mulai **0049**.
- **Status deploy ke server rumah:** tidak diketahui. Tanya kalau perlu, jangan berasumsi.
- **Tes saat HEAD:**
  - master 486 lulus (PG + SQLite);
  - kasir `npm test` 212 lulus;
  - POS `tools/run_pg_tests.py` 289, 2 gagal **lama** (`ItemAliasSearchTests` pagination & fallback). Bukan regresi, abaikan.
- **Alat kerja Nova** (skrip tes, Postgres, DB uji sintetis, skrip QA) ada di device `~/mnt/ril-sistem/_nova/alat.tgz`. Lihat §8.

## 1. Urutan kerja (keputusan Daniel 11 Nov)

**A** (selesai) → **D** → **B** → **G** → **E**.

- **D:** opname. Deadline: **sebelum opname Desember**; toko tutup 3–5 hari, semua barang semua lokasi.
- **B:** HP menu + mode simpel/lanjutan.
- **G:** gaji.
- **E:** bayar campur, **setelah opname** karena menyentuh jalur uang kasir.

**Bentrok yang perlu dicek dengan Daniel.** Chat lain punya urutan sendiri (`rancangan-ril-offline-lan.md` §4):
1. Ril cetak langsung + cari printer;
2. gudang offline-first, mulai dari hitung/opname;
3. sync LAN.

Saran: D duluan. D kecil, di sisi master, dan wajib sebelum Desember. Halaman hitung sesi opname **sudah jalan tanpa sinyal** (antrean lokal), jadi rewrite gudang offline bukan syarat opname Desember. Tanyakan sekali ke Daniel, jangan memutuskan sendiri.

**Gaya kerja.** Daniel bilang "kamu bantu kerjain dulu yang sudah fix". Bagian berlabel [FIX] langsung dikerjakan. Bagian [USULAN] adalah pilihan desain Nova yang belum dikonfirmasi: boleh dikerjakan dengan default itu, lalu sebut di laporan. Bagian [TANYA] ditanyakan dulu.

---

## 2. D: persiapan opname Desember

### Kondisi kode sekarang (sesi opname, master 0045)

- **Layanan:** `master/layanan/sesi_opname.py`. Fungsi:
  - `buka`, `batal`, `rak_lokasi`, `barang_tablet`, `hitungan_tugas`, `simpan`, `kirim`, `kembalikan`;
  - `_hitungan_sah`, `rekap`, `hapus_hitungan`, `_pasangan`, `anggap_nol`, `tugas_ulang`, `tandai_nonaktif`, `acc`, `_isi_rak`, `hasil_ringkas`.
- **Model:**
  - `SesiOpname`: nama, status buka/disetujui/…, dibuka_oleh/waktu, diputus_*, `nonaktifkan` JSON.
  - `HitungTempat`: sesi, tiket (null = ditetapkan pemilik), varian(VarianInfo), lokasi, rak, jumlah (satuan dasar/kelipatan), oleh, waktu, catatan.
  - `SesiHasil`: sesi, varian, lokasi, sistem, hitung, modal.
  - `VarianRak`: rak tambahan.
  - `Tiket.sesi` FK.
- **`rekap(sesi)`** mengembalikan dict:
  - `baris`: `{v, lokasi, sistem, hitung, selisih, modal, nilai, nilai_selisih, tempat[HitungTempat]}`. Modal = `VarianInfo.modal_rata`, kalau kosong `Item.cost_amount`. Baris diurut nama.
  - `beda`, `konflik`, `belum`, `tak_ditemukan`, `nilai`, `nilai_selisih`, `tanpa_modal`, `jumlah_barang`, `transaksi_kasir`, `nonaktifkan`.
  - **Konflik** = tempat yang sama (varian, lokasi, rak) dihitung lebih dari satu tiket. Ini memblokir ACC dan pemilik harus "Buang" salah satu.
- **`acc(pengguna, sesi, hak)`:**
  - butuh hak `opname`;
  - menolak kalau masih ada tiket terbuka, konflik, atau belum;
  - menyesuaikan stok per lokasi lewat `layanan.sesuaikan_stok` (gudang dulu, lalu toko);
  - membuat `SesiHasil`, `_isi_rak`, nonaktifkan, menutup tiket.
- **View:** `master/views/opname.py`. Aksi: kembalikan, hapus_hitungan, anggap_nol, tugas_ulang, nonaktif/batal_nonaktif, acc, batal.
- **Template:** `master/templates/master/opname_sesi.html`. Bagian: kepala sesi, Tugas, Selesaikan (Dihitung dua kali / Belum dihitung / Tidak ditemukan / tabel hasil + selisih).
- **Tablet:** `gudang/sesi_hitung.html` (offline, antrean). URL master: `master:opname_sesi` (`opname/sesi/<id>/`).
- **HP** punya `hp:opname` hanya untuk opname lama (model `Opname`), **belum ada halaman sesi opname**.
- **Harga/modal:**
  - `Item.cost_amount` = modal terakhir, `VarianInfo.modal_rata` = modal rata, `Item.max_price` = harga jual, `Item.min_price` = floor.
  - Ubah lewat `master/layanan/inti.py ubah_varian(pengguna, info, kolom, nilai, *, hak, sumber, batch, catatan)`. Fungsi ini mencatat log dan menolak floor barang titipan (`titipan.floor_dikunci`).
  - Mengubah `cost_amount` hanya ikut mengubah `modal_rata` kalau `modal_rata` kosong/sama. Jadi set `modal_rata` **eksplisit**.
  - Hak: `ubah_harga`, `ubah_modal`.
  - Harga per satuan: `master/layanan/satuan.py baca_harga(teks, kelipatan)`, `harga_per_satuan`, `baca_jumlah`.
- **Kategori barang** = string `Item.category`. Tidak ada model Kategori.

### D1. Hitung ulang = sorting [FIX]

Kata Daniel: "lebih ke sorting ga sih itu? sorting mana yang punya total modal paling gede".

- **Daftar hasil hitung** diurut **nilai = jumlah hitung × modal**, terbesar dulu. Ada centang per baris dan tombol **"ambil acak N baris"**.
  - Acak juga mengambil baris yang cocok dengan sistem.
  - Barang yang tidak rawan ikut ("[Daniel: dua-duanya]").
- **Barang rawan selalu ikut 100%.** Contoh: semen, besi, kawat, paku, alat kecil. Ditandai **per kategori**.
- **Baris tercentang memblokir ACC** sampai dihitung ulang. **Hasil hitung ulang = angka final.**
- **Hitung ulang = pemeriksa.** Jangan dianggap "dihitung dua kali" atau konflik.
- **Simpan hitungan awal vs ulang** untuk akurasi per orang.
  - Tampilkan sebagai pola, bukan vonis satu kejadian: "beda, tidak terjelaskan".
  - Selisih yang mengikuti orangnya = masalah orang. Selisih yang tetap di satu lokasi = masalah akses lokasi.
- **Input hitung ulang** paling gampang lewat **HP** (pemilik/Mama), dan bisa juga diubah di master.
- **Penghitung tidak tahu** baris mana yang dipilih. Pilihan dibuat setelah dikirim dan tidak pernah tampil di tablet gudang.
- **Nice to have, tahap berikutnya (jangan dikerjakan sekarang):**
  - tanda "rak selesai dihitung" (rak dibekukan sampai ACC);
  - cek acak setelah opname yang menandai barang **lebih**.

**[USULAN] implementasi:**

- **Model baru `PeriksaUlang`:**
  - kolom: `sesi` FK, `varian` FK VarianInfo, `lokasi` FK, `awal` int (jumlah hitung saat dipilih), `ulang` int null, `alasan_pilih` (manual/acak/rawan), `dipilih_oleh`, `diisi_oleh`, `diisi_waktu`, `catatan`;
  - unique (sesi, varian, lokasi);
  - model terpisah dari HitungTempat, jadi logika konflik tidak tersentuh dan syarat "pemeriksa" terpenuhi otomatis.
- **`rekap()`:** kalau ada `PeriksaUlang.ulang`, `hitung` final = `ulang`. Simpan `awal` untuk tampilan.
- **`acc()`:** tolak kalau ada `PeriksaUlang` dengan `ulang` null. Pesan: "Ada N baris menunggu hitung ulang".
- **Kategori rawan:** simpan di PosSetting `kategori_rawan` (JSON list). Bisa juga field di sesi, tapi setelan global lebih praktis untuk opname berikutnya. Diatur di halaman sesi; baris barang rawan otomatis ikut terpilih (alasan "rawan").
- **Master, halaman sesi:** bagian baru "Hitung ulang".
  - Tabel diurut nilai: centang, barang, lokasi, rak (dari tempat), hitungan awal, nilai, status (menunggu / ulang = X / beda Y), input ulang.
  - Tombol: Pilih untuk hitung ulang, Ambil acak N (isian N), Batalkan pilihan.
  - Ringkasan akurasi per penghitung: baris diperiksa, baris beda, nilai beda. Penghitung diambil dari `tempat` (oleh / tiket.untuk). Satu baris bisa punya banyak penghitung, maka semua namanya ikut.
- **HP:**
  - kartu beranda "Hitung ulang opname: N baris" (hak opname);
  - halaman daftar baris menunggu dikelompokkan lokasi → rak; isian angka besar per baris; simpan per baris lewat fetch (pola `kirim()` + `_jawab()` di `views/hp.py`);
  - **hitungan awal disembunyikan sampai pemeriksa mengisi** (buta juga untuk pemeriksa), lalu ditampilkan berikut bedanya. [USULAN, sebutkan ke Daniel.]
- **Jumlah dalam satuan dasar:** tampil lewat filter `qty`, baca lewat `satuan.baca_jumlah(teks, kelipatan)`, sama seperti HitungTempat.

### D2. Harga & modal baru saat ACC [FIX]

- Tabel barang yang dihitung dengan kolom **modal baru, harga jual baru, floor baru**.
- Disimpan sebagai **draf**, diterapkan **sekaligus saat ACC**. Isian kosong = nilai tetap.
- **Modal baru mengisi `cost_amount` (modal terakhir) DAN `modal_rata` sekaligus.** Kata Daniel: "langsung yang aku input aja pokoknya terakhir".
- Sesudah itu keduanya tetap dihitung terpisah seperti sekarang. Keputusan terkunci lama: modal terakhir untuk floor/harga, modal rata untuk laba. Daniel tidak membatalkannya.
- Tujuannya agar Daniel tidak mengubah satu per satu. Data Nov–Des adalah data uji; Januari 2027 mulai sungguhan.

**[USULAN] implementasi:**

- **Model `SesiHarga`:** sesi, varian unique, `modal`/`jual`/`floor` int null (per kelipatan, dasar).
- **UI** di halaman sesi (PC): bagian "Harga & modal baru".
  - Baris = varian unik yang dihitung, diurut nilai.
  - Tampilkan modal terakhir, modal rata, jual, floor sekarang; isian per satuan (`satuan.baca_harga`).
  - Simpan draf (satu tombol atau simpan per baris).
- **Saat `acc`** (di dalam transaksi yang sama, setelah stok), panggil `ubah_varian` dengan sumber "opname" dan satu `batch`:
  - `cost_amount`, lalu `modal_rata` eksplisit;
  - `max_price`, lalu `min_price`.
  - Barang titipan: floor dikunci, jadi lewati floor-nya dengan peringatan, jangan gagalkan ACC. Pastikan floor ≤ jual; cek validasi `ubah_varian`/`_siapkan_nilai`.
  - Hak: `hak | {"ubah_harga", "ubah_modal"}`.
- **`SesiHasil.modal`** memakai modal baru supaya nilai stok sesudah opname benar.

### D3. Saklar "alasan selisih wajib" per sesi [FIX]

Kata Daniel: "buat opsi toggle aja … incase kedepan ada cerita yang mirip jadi bisa buat tanpa alasan".

- **Mati untuk Desember** (opname pemutihan: hampir semua baris selisih, alasannya tidak bermakna).
- **Pilihan alasan** (dari rancangan 9 Nov): rusak, dipakai toko, diambil tanpa catatan, salah hitung sebelumnya, salah input jual, tidak tahu. Diisi PIC lokasi.

**[USULAN]:**
- field `SesiOpname.alasan_wajib` (default False), centang di form buka sesi dan halaman sesi;
- kalau nyala, setiap baris selisih ≠ 0 butuh alasan sebelum ACC; diisi di master (pemilik mengisi setelah bertanya ke PIC);
- input oleh PIC di aplikasi gudang menyusul;
- simpan alasan di model kecil per (sesi, varian, lokasi), atau jadikan satu dengan PeriksaUlang kalau rapi.

### D tes minimum

- sorting nilai;
- acak N;
- rawan otomatis ikut;
- ACC terblokir sampai ulang terisi; hasil final = ulang;
- PeriksaUlang tidak memicu konflik;
- akurasi tercatat;
- draf harga diterapkan saat ACC (modal terakhir = rata = input; kosong tetap; titipan aman);
- saklar alasan (mati = bisa ACC; nyala = tertolak sampai diisi);
- halaman HP hitung ulang;
- jumlah berkoma untuk barang meteran.

---

## 3. B: HP menu + mode simpel/lanjutan [FIX]

- **Tab bawah sekarang:** Beranda (`hp:beranda`), Barang (`hp:barang`), Tugas (`hp:tugas`), Input (`hp:input`, input beli), Transaksi (`hp:transaksi`).
  - Halaman lain tanpa tab: po, piutang, kas, biaya, transfer, setelan, stok, pilih_toko, opname.
  - HP **tidak punya halaman Laporan**; grafik jual ada di beranda.
- **Tab ke-5 "Transaksi" diganti "Menu".** Isinya kumpulan fitur: Transaksi, PO, Piutang, Kas, Biaya, Bukti transfer, Tim/Gaji (setelah G), Setelan, dan lainnya. Transaksi pindah ke dalam Menu.
- **Mode simpel / lanjutan** dipilih di **Setelan**, tersimpan **per akun**, dan **hanya mengatur tampilan, bukan hak**.
  - Belum ada model preferensi HP. [USULAN] model kecil `SetelanHp(user, mode)` atau sejenis.
  - **Simpel (Mama):** minim noise. Beranda (kas, bukti transfer, ACC), Barang, laporan/transaksi. Menu hanya berisi laporan + transaksi.
  - **Lanjutan (Daniel):** semuanya.
- **Arah UI HP untuk orang tua:**
  - sedikit angka, lebih suka grafik;
  - tombol ganti toko, bukan semua toko sekaligus;
  - filter tanggal lewat ikon kalender yang sudah ada.

## 4. G: gaji [FIX kecuali yang ditandai]

- **Satu daftar semua karyawan.**
  - Pelayan = `pos.Worker` (punya PIN, dikelola di master Karyawan & hak akses).
  - Karyawan lapangan = `master.KaryawanLapangan` (cowok, tanpa akun).
- **Per orang:**
  - **gaji pokok**;
  - **tunjangan** (makan, dll.). [USULAN] nominal tetap atau per hari masuk;
  - **periode harian / mingguan / bulanan + hari gajian** (mingguan: hari, misalnya Sabtu; bulanan: tanggal).
- **Notifikasi push jam 12:00 di hari gajian**, isi "X gajian hari ini" (nama + nominal).
  - Push HP sudah ada: `master/layanan/push.py`. `menunggu()` mengembalikan (kunci, jenis, judul, isi, url), dedup lewat `PushTerkirim`, dijalankan `master_jadwal` tiap 60 detik.
  - [USULAN] tambahkan item ber-kunci `gaji:<tanggal>` kalau jam lokal ≥ 12:00 dan ada yang gajian.
- **Tombol "Sudah dibayar"** → otomatis menjadi **Biaya toko kategori Gaji** (model `Biaya` + `KategoriBiaya`). Sumbernya laci atau luar laci. Catat pembayaran per orang per periode.
- **Belum dibuat:** kolom bonus (mingguan, opname). Aturan bonus baru Januari; data tugas dari Siapkan sudah terkumpul.
- **Mama boleh melihat dan menandai sudah dibayar.**
- **Gaji hanya untuk akun pemilik** (Daniel + Mama). Tampil di master dan HP (Menu → Gaji).
- **[TANYA]** Ide "gaji berdasarkan persentase" terpotong di pesan Daniel. Tanyakan saat mengerjakan G; jangan dibuat sebelum dijawab.
- **Struktur gaji jangka panjang** ada di `rancangan-tanggung-jawab-barang.md` §2:
  - gaji pokok per **peran**, bukan per jenis kelamin;
  - bonus mingguan = kehadiran/disiplin;
  - bonus SOP bulanan, dibagi pribadi/tim;
  - satu pelanggaran satu sanksi;
  - potongan maks. 50%.
  - Berlaku Januari, tidak dibangun sekarang.

## 5. E: bayar campur (setelah opname) [FIX garis besar]

- **Sekarang kasir hanya bisa satu metode per nota:** `Transactions.payment_method` CharField (tunai/EDC/transfer).
- **Keputusan:** **multi input**, yaitu isian tunai, transfer, dan EDC sekaligus.
  - Kalau isian transfer diisi → **wajib foto bukti** (alur bukti transfer sudah ada; lihat `PAYMENT_PROOF_DESIGN.md` di pos).
  - Kas laci hanya menghitung bagian tunai.
  - Laporan per metode terpisah.
  - Berlaku juga untuk DP dan pelunasan.
- **Retur:** kasir memilih uang dikembalikan lewat apa (sistem retur sudah menyimpan metode).
  - Daniel mau "wajib acc jadi peng acc pun tau", tapi lalu bilang "saat ini uangnya lewat aku … skip dulu, simpan untuk rancangan selanjutnya".
  - Jadi aturan ACC retur **belum** dikerjakan.
- **Menyentuh:**
  - kode POS (Vue offline-first, IndexedDB, sync `sync_id`): payload transaksi, struk ESC/POS (`printBridge.js`), kas (KasSesi), laporan master, HP;
  - data: [USULAN] rincian pembayaran `[{metode, jumlah}]` di payload/transaksi, sementara `payment_method` lama tetap untuk kompatibilitas ("campur").
- **[TANYA]** sebelum mulai: urutan isi, kembalian dari bagian tunai, tampilan struk.

---

## 6. Pertanyaan terbuka (jangan diputuskan sendiri)

1. **ACC retur:** uang retur sekarang lewat Daniel; di-skip.
2. **DP vs aturan terkunci "tidak ada barang keluar tanpa DP / COD wajib DP".** Kasus nyata Daniel: (i) titip dulu, bayar waktu ambil; (ii) COD. Dua-duanya DP 0. Pilihan:
   - (a) aturan tetap, dicatat sebagai pelanggan tempo + ACC;
   - (b) pilihan "Bayar nanti" di kasir, selalu ACC + batas hari (misalnya titip 3 hari lalu pengingat).
   - Nova condong ke (b). **Belum dijawab.**
   - Catatan: DP sudah ada (lunas / DP ≥ 50%; status barang dibawa/diantar/ambil nanti/pesan dulu; di bawah minimal hanya pelanggan tempo dengan ACC; pelunasan di kasir & HP). Batasan diketahui: DP tidak bisa untuk keranjang campur barang toko + titipan brand.
3. **Gaji persentase** (terpotong).
4. **Rincian bayar campur** (lihat E).
5. **Bobot tugas Siapkan:** 50 sak semen ≠ 1 keran; untuk awal dihitung 1 tugas.
6. **Dari rancangan lama, masih terbuka:** ambang nilai & persen sampel hitung ulang (sekarang manual + acak N); toleransi susut per kategori (dari data Des–Mar); toleransi meteran.
7. **Dari chat offline (§5 dokumen itu):** seberapa sering internet putus saat listrik nyala; kejadian dalam tiket yang terkirim setelah tiket habis (terima atau ACC); respons TM-U220B; tablet menjangkau printer LAN saat Tailscale aktif.

## 7. A (sudah dibangun, 85537a8): jangan dikerjakan ulang

- **Siapkan barang:**
  - Menu aplikasi gudang `/gudang/siapkan/`, server-rendered: view `master/views/gudang.py siapkan`, layanan `master/layanan/siapkan.py`, template `gudang/siapkan.html` + `_siapkan_daftar.html`.
  - Setiap nota kasir otomatis masuk lewat `tarik_nota()` (lazy, jendela dari PosSetting `siapkan_mulai`, paling lama kemarin). Nota DP ambil nanti / pesan tidak masuk; void membatalkan.
  - Kelompok = (lokasi rak, **PIC efektif rak**) → `SiapkanTugas(lokasi, pic, pengambil, sendiri, rekomendasi, ikut_rekomendasi, status menunggu/diambil/selesai/batal, ditugaskan_oleh, selesai_oleh, diambil_alih, perangkat)`.
  - `SiapkanLewat(tugas, karyawan, alasan tidak_ada/sibuk/menolak, oleh, perangkat)`.
- **Tanpa login, PIN di titik tanggung jawab.** Koreksi keras Daniel: "kalau … tabnya di pinjam, otomatis jadi kacau dong? dengan pemikiran ini kamu merusak semua sistem".
  - Diserahkan / Semua diserahkan / Menolak = PIN (`verifikasi_pin`: `pos.worker_verification.verify_worker_pin` + `pos.pin_throttle`, kunci `ops.perangkat-<pk>`).
  - Tugaskan / sendiri / tidak ada / sibuk = tanpa PIN; dicatat atas nama kasir nota + perangkat.
  - PIN ≠ kasir nota → `diambil_alih`.
  - Akses halaman: `_boleh_siapkan` = perangkat disetujui (gerbang) **atau** akun gudang **atau** gerbang tidak wajib (dev).
  - Fetch dengan header `X-Siapkan: 1` → JSON; poll tiap 12 detik, berhenti saat disentuh atau dialog/select terbuka.
- **Rak "langsung":** `Rak.langsung`. Tidak disiapkan kecuali nota ≥ `siapkan_min_baris` (PosSetting, bawaan 5; diatur di Tim gudang). Barang tanpa rak selalu disiapkan. Nota yang semua barangnya langsung → otomatis selesai "langsung (rak display)" dan tidak tampil di "Selesai hari ini". Ada tombol "semua rak di satu lokasi" di menu Rak.
- **PIC per rak:** `Rak.pic`, kosong = `Lokasi.pic`. Properti `Rak.pic_efektif_id`.
- **Tim gudang** (master `kasir/lapangan/`, nama url `master:lapangan`, menu "Tim gudang & siapkan"):
  - kartu per PIC (centang lokasi = `pegang_lokasi`, anak buah: tambah/pindah/nonaktif);
  - kartu "Belum ada tim"; setelan min baris;
  - tab "Rekap & sedang disiapkan" (rekap per tim PIC, per kasir nota, tutup nota tertinggal).
  - `KaryawanLapangan.ketua` FK user; `Lokasi.tim` M2M dihapus.
  - PIC = `pembelian.penerima_boleh()` (akun aktif non-superuser dengan hak gudang).
  - Halaman Lokasi: PIC hanya tampil (`simpan_lokasi` pakai sentinel `_TETAP`).
- **Rekomendasi:**
  - urutan: anggota tim PIC kelompok yang tidak sedang mengambil → tugas hari ini paling sedikit → paling lama menganggur;
  - pemerataan: tim ≥ 3 tugas lebih banyak dari luar tim yang paling jarang → luar tim; tim sibuk semua → luar tim;
  - barang tanpa rak → tim kasir pembuat nota (akun `ops-<kasir_id>`);
  - rekap: "jarang" < 60% nilai tengah; penolakan dicatat atas nama PIN pencatat dan dibaca sebagai pola.
- **PO per PIC:**
  - `penerima_otomatis(po)`: PIC rak terbanyak, dihitung ulang tiap baris berubah kecuali `penerima_manual`.
  - Pilihan "Diterima oleh (PIC)": otomatis / PIC / belum ditugaskan. "Datang ke" dihapus dari UI; `Pembelian.lokasi` diisi otomatis.
  - `pecah_per_pic`, `rincian_pic`, `akan_datang(user, toko)` → gudang "Akan datang ke areamu" (nomor + nama barang saja, tanpa supplier/harga/jumlah).
  - PO belum ditugaskan tidak tampil di gudang siapa pun.
  - HP: `hp:po`, `hp:po_detail`, kartu beranda "PO belum ditugaskan".
- **Kasir:** tombol "Siapkan" di header `App.vue` (div `.header-nav` bersama tombol Transaksi). Membuka `${protocol}//${hostname}:8443/gudang/siapkan/` di tab bernama "siapkan"; bisa ditimpa `VITE_SIAPKAN_URL`.
- **Checklist deploy A** (sampaikan kalau Daniel deploy/bertanya):
  1. Migrasi 0048 jalan otomatis (layanan `migrasi` di compose). Tim lokasi lama → ketua; PO lama yang punya penerima → `penerima_manual=True`.
  2. Build ulang kasir (vite build) supaya tombol Siapkan muncul.
  3. **Tiap tablet kasir harus membuka `https://<host>:8443/gudang/siapkan/` sekali lalu disetujui di master → Perangkat.** Kalau tidak: 403 "Perangkat ini belum disetujui".
  4. Cek kartu Tim gudang; centang "Langsung" untuk rak display; isi PIC rak yang beda dari PIC lokasinya.
- **Batasan A yang diketahui:**
  - halaman Siapkan butuh server (bukan offline). Rancangan sync LAN di chat lain menjadikan nota kasir permintaan ambil di tablet gudang; nanti Siapkan perlu di-port ke sana;
  - kasir tanpa login, jadi tidak ada filter "nota saya" dari kasir (`?kasir=ID` didukung);
  - **menu gudang lain masih pakai login sesi 10 jam**. Daniel mengakui itu kelemahan yang sama; kandidat pembenahan nanti (PIN per aksi);
  - stok per lokasi belum dikurangi dari Siapkan; slip cetak belum ada (keduanya setelah opname, rancangan tanggung jawab §8).

---

## 8. Lingkungan kerja & alur kirim

### Bangun ulang lingkungan di container baru

1. **Repo dari bundle:**
   - di device: `cd $HOME/mnt/ril-sistem && git bundle create _nova/ril.bundle main`;
   - `device_stage_files ~/mnt/ril-sistem/_nova/ril.bundle`;
   - di container: `git clone /mnt/user-data/uploads/ril-sistem/_nova/ril.bundle /home/claude/kerja/ril`. Origin = bundle; `git fetch -q origin` membereskan peringatan "unpushed".
2. **Alat:** stage `~/mnt/ril-sistem/_nova/alat.tgz` → `tar -xzf … -C /home/claude/kerja`. Isinya: uji.sh, pgup.sh, perf/ (perf.dump **sintetis**, uji_set settings gudang tanpa gerbang, srv_pos.sh, isi_gudang.py), qa/*.py (Playwright), qa/sesi.py (cookie gudangqa). Baca BACA.md di dalamnya.
3. **Python:** `python3 -m venv /home/claude/kerja/venv && venv/bin/pip install -r ril/POS/pos-backend/requirements.txt openpyxl`. openpyxl tidak ada di requirements tapi dipakai.
4. **Postgres 16:** `pgup.sh` (port 55432, `-k /tmp`, trust). Pulihkan perf:
   ```
   createdb -h /tmp -p 55432 -U postgres perf
   pg_restore -h /tmp -p 55432 -U postgres -d perf --no-owner perf/perf.dump
   ```
   Lalu `manage.py migrate --settings=master.settings`. Buat DB `pos_uji` untuk tes POS.
5. **Frontend:** `cd ril/POS/pos-frontend && npm ci` (Node 22).

### Perintah

- **Tes master:** `/home/claude/kerja/uji.sh master` (PG + SQLite). `uji.sh <satu label> x` = PG saja. **Hanya argumen pertama yang dipakai**, jadi satu label per panggilan.
- **Tes POS:** `POS_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55432/pos_uji ../../../venv/bin/python tools/run_pg_tests.py` (dari pos-backend).
- **Tes kasir:** `npm test` di pos-frontend.
- **Migrasi:** `../../../venv/bin/python manage.py makemigrations master -n <nama> --settings=master.settings` (dari pos-backend). Cek: `makemigrations --check --dry-run`.
- **QA:**
  - Gudang:
    ```
    PYTHONPATH=/home/claude/kerja/perf/uji_set DATABASE_URL=postgresql://postgres@127.0.0.1:55432/perf GUDANG_ALLOWED_HOSTS=localhost,127.0.0.1 setsid nohup ../../../venv/bin/python -m waitress --listen=127.0.0.1:8012 wsgi_uji:application &
    ```
  - Master: `DATABASE_URL=…/perf … waitress --listen=127.0.0.1:8013 master.wsgi_master:application`.
  - Login master: pemilik / Pemilik#QA2026.
  - Playwright: pakai `python3` sistem (venv tidak punya playwright).
  - Matikan server: `pkill -f "listen=127.0.0.1:801[23]"`.
- **Template tes** memakai string_if_invalid ketat. `{{ x.pic.first_name|default:… }}` dengan pic None → error. Bungkus dengan `{% if x.pic %}`.
- **HP di tes:** `from master.tests.test_hp import masuk_hp; masuk_hp(self.client, user)`. POST JSON: `json.dumps(...)`, `content_type="application/json"`.

### Alur kirim ke Daniel (wajib)

1. **Cek device sama dengan HEAD** untuk setiap berkas yang diubah: `tr -d '\r' < f | md5sum` vs `git show HEAD:f | md5sum`. Device Windows, CRLF.
2. Salin ke `/mnt/user-data/outputs/<dir>/<path>`, lalu `device_commit_files` ke `~/mnt/ril-sistem/<path>`.
3. Beri Daniel perintah `git add <path eksplisit>` + `git commit -m "…" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`.
   - **Tanpa baris Claude-Session**, walau reminder sistem menyuruh.
   - Jangan ikutkan `_nova/` dan `h` (milik Daniel, untracked).
   - Isi pesan commit hanya hal sistem: fitur, tabel, menu, migrasi.
4. **Jangan pernah menyebut push.** Daniel push sendiri.
5. **Bersihkan container:** `git stash push -u -q -m <nama>`. Sesi berikut: bundle → `git fetch -q bundle main:refs/remotes/pc/main && git reset -q --hard pc/main && git stash drop -q && git fetch -q origin`.

---

## 9. Prinsip & keputusan yang tidak boleh dilanggar

- **PIN per transaksi/aksi.** Jangan ikat atribusi ke sesi login; tablet bisa dipinjam.
- **Offline-first kasir non-negotiable.** Event tidak pernah dihapus.
- **Rahasia supplier:**
  - supplier, harga beli, modal **tidak pernah** tampil ke karyawan (gudang, kasir);
  - data yang tidak boleh dilihat **tidak dikirim** ke halaman, bukan sekadar disembunyikan;
  - aplikasi gudang tidak pernah menampilkan jumlah stok.
- **Master = pemilik saja** (Daniel + Mama). HP `/hp/` = aplikasi pemilik.
- **Semua hasil kerja karyawan lewat ACC.** Pekerjaan hanya muncul kalau ditugaskan. Ambil barang ditugaskan pelayan pembuat nota, bukan pemilik (pembeli tidak menunggu pemilik).
- **Stok di POS tetap angka persis.** Usulan "ada/habis" **dibatalkan** setelah riset. Hitung buta hanya saat menghitung; stok kasir disembunyikan selama tugas hitung/sesi berjalan.
- **Opname pertama = pemutihan.** Pencurian sebelum hitungan pertama tidak terlacak lewat angka. Pengamannya fisik: patokan barang rawan dari sekarang, kontrol keluar, tidak ada barang masuk/keluar saat opname, CCTV ke pintu/area muat/serah-terima.
- **Aturan tim & karyawan cowok:**
  - tanggung jawab dan bonus **bersama**; tidak ada "itu job desk kamu";
  - PIC dibagi per kategori, tidak ada kategori yang sama antar PIC;
  - karyawan cowok tanpa PIN/app/fingerprint, tercatat lewat penugasan.
- **Ide yang sudah ditolak** (jangan diusulkan lagi):
  - stok "ada/habis";
  - Siapkan berbasis login sesi;
  - tabel centang tim × lokasi;
  - memecah supplier jadi "Supplier A (sanitary)" (merusak hutang/faktur);
  - tombol "perlu disiapkan" di kasir (sekarang otomatis semua nota);
  - bonus berbasis "di bawah rata-rata";
  - fingerprint/pengenal wajah sebagai log;
  - aplikasi ketiga untuk Siapkan (cukup menu di gudang + tombol di kasir).
- **Server di rumah; tidak ada PC/box di toko.** Perangkat: tablet Samsung (Ril kiosk). Gudang memakai tablet toko, bukan HP karyawan.
- **Data:** tidak ada data produksi di pengembangan; DB perf sintetis. Jangan cetak isi .env/rahasia.

## 10. Cara bekerja dengan Daniel (ringkas, detail di memory ways-of-working)

- Panggil dia Daniel; dia memanggil Nova. Bahasa Indonesia santai. Langsung, jujur, berani membantah. Data benar, bukan asumsi; kalau tidak tahu, bilang.
- **Desain/aturan baru:** "jangan langsung eksekusi, beri tau rencanamu" → rencana dulu, tunggu jawaban. **UI/perbaikan kecil:** langsung bangun lalu tunjukkan hasilnya. Dia tidak bisa membaca wireframe teks.
- **UI:**
  - aplikasi karyawan: rapat, tanpa teks SOP di halaman (SOP di halaman Panduan; update panduan gudang kalau alur berubah);
  - master/HP untuk orang tua: lega, huruf besar, minim noise.
- **Jangan:** balasan kosong "Oke"; menyebut push; Claude-Session di commit.
- **Laporan selesai:** ringkas. Apa yang berubah, tes, perintah git, satu langkah berikut.
