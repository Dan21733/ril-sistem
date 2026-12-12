[33mcommit c5ad687be9e0b981ce60e4eb393bb6a3a176a658[m[33m ([m[1;36mHEAD[m[33m -> [m[1;32mmain[m[33m)[m
Author: Dan21733 <daniel34639@gmail.com>
Date:   Tue Nov 3 14:30:31 2026 +0700

    Kas laci per toko: buka/tutup kas, uang keluar, cadangan, ACC tutup kas; opname kolom Dihitung oleh
    
    - Tablet: tab Kas di menu Transaksi (PIN). Semua tablet catat uang keluar (antrean offline); tablet kas buka kas, tambah modal, tutup kas. Hitungan buta, tablet tidak melihat selisih.
    
    - Tutup kas: lembar 100rb/50rb diambil + uang sisa (modal besok), cadangan Rp400.000, ditahan selama ada tablet dengan antrean, selalu menunggu ACC (notif HP).
    
    - Master: Penjualan > Kas laci + detail/ACC; Perangkat > Tablet kolom Buka & tutup kas; hak baru kas. HP: /hp/kas/, kartu Tunai di laci dan ACC tutup kas di beranda.
    
    - Opname: kolom Dihitung oleh (teks bebas), wajib saat kirim hitungan.
    
    - Migrasi: master 0036, pos 0007.

 POS/pos-backend/master/akun/akses.py               |  13 [32m+[m[31m-[m
 POS/pos-backend/master/layanan/karyawan.py         |   3 [32m+[m[31m-[m
 POS/pos-backend/master/layanan/kas.py              | 188 [32m+++++++[m
 POS/pos-backend/master/layanan/opname.py           |  11 [32m+[m[31m-[m
 POS/pos-backend/master/layanan/push.py             |   6 [32m+[m[31m-[m
 .../master/migrations/0036_opname_dihitung_oleh.py |  18 [32m+[m
 POS/pos-backend/master/models.py                   |   2 [32m+[m
 .../master/templates/gudang/tiket_hitung.html      |   1 [32m+[m
 POS/pos-backend/master/templates/hp/beranda.html   |  15 [32m+[m
 POS/pos-backend/master/templates/hp/kas.html       | 104 [32m++++[m
 .../master/templates/hp/kas_detail.html            |  57 [32m++[m
 .../master/templates/hp/tugas_detail.html          |   3 [32m+[m[31m-[m
 POS/pos-backend/master/templates/master/base.html  |   5 [32m+[m[31m-[m
 POS/pos-backend/master/templates/master/kas.html   | 102 [32m++++[m
 .../master/templates/master/kas_detail.html        |  47 [32m++[m
 .../master/templates/master/kasir_tablet.html      |   9 [32m+[m[31m-[m
 .../master/templates/master/opname.html            |   2 [32m+[m[31m-[m
 .../master/templates/master/opname_detail.html     |   2 [32m+[m[31m-[m
 POS/pos-backend/master/templatetags/master_tags.py |  11 [32m+[m
 POS/pos-backend/master/tests/test_kas.py           | 257 [32m+++++++++[m
 POS/pos-backend/master/tests/test_stok.py          |  12 [32m+[m[31m-[m
 POS/pos-backend/master/urls/hp.py                  |   2 [32m+[m
 POS/pos-backend/master/urls/master.py              |   3 [32m+[m
 POS/pos-backend/master/views/gudang.py             |   3 [32m+[m[31m-[m
 POS/pos-backend/master/views/hp.py                 |  74 [32m++[m[31m-[m
 POS/pos-backend/master/views/kas.py                |  54 [32m++[m
 POS/pos-backend/master/views/kasir.py              |   5 [32m+[m
 POS/pos-backend/pos/kas.py                         | 425 [32m++++++++++++++[m
 POS/pos-backend/pos/migrations/0007_kas.py         | 165 [32m++++++[m
 POS/pos-backend/pos/models.py                      |  92 [32m++++[m
 POS/pos-backend/pos/urls.py                        |   8 [32m+[m
 POS/pos-backend/pos/views.py                       | 120 [32m+++[m[31m-[m
 POS/pos-frontend/package.json                      |   2 [32m+[m[31m-[m
 POS/pos-frontend/src/App.vue                       | 101 [32m+++[m[31m-[m
 POS/pos-frontend/src/components/KasPanel.vue       | 613 [32m+++++++++++++++++++++[m
 .../src/components/TransactionHistory.vue          |  26 [32m+[m[31m-[m
 POS/pos-frontend/src/services/api/kasApi.js        |  58 [32m++[m
 POS/pos-frontend/src/services/storage/db.js        |  18 [32m+[m
 POS/pos-frontend/src/services/storage/kasQueue.js  |  84 [32m+++[m
 POS/pos-frontend/src/utils/kas.js                  | 106 [32m++++[m
 POS/pos-frontend/tests/checkout.test.js            |   8 [32m+[m[31m-[m
 POS/pos-frontend/tests/kas.test.js                 |  63 [32m+++[m
 42 files changed, 2868 insertions(+), 30 deletions(-)
