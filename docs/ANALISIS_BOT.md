# Analisis Automasi Bot — Pendaftaran Makanan Sehat

**Tanggal analisis:** 24 Desember 2026, sekitar 08:25–09:25 WIB  
**Target:** `https://form.undip.ac.id/makanansehat/pendaftaran` (dan `.../riwayat`)  
**Sesi:** akun uji mahasiswa dengan `form_app_session` aktif  
**Sifat:** read-only. GET halaman, render Chromium headless, 2× GET gambar captcha; tidak ada POST ke `validate_captcha` maupun `save`.  
**Catatan:** tidak ada nama, NIM, nomor telepon, atau cookie yang dicantumkan.

**Pembaruan pasca-uji:** hasil uji aktif `/save` (24 Des 2026, 10:04–10:12 WIB) ada di [HASIL_UJI_SAVE.md](HASIL_UJI_SAVE.md); status hipotesis M-01–M-08 diperbarui di sana.

---

## 1. Jawaban Singkat

Belum ada bukti yang cukup bahwa bot bisa submit tiket tanpa hambatan. Halaman ini memasang **dua lapis anti-bot**:

1. **Cloudflare Turnstile** di dalam form (sitekey produksi, widget tampil, skrip dimuat).
2. **Captcha gambar kustom** (JPEG 150×50, 5 karakter, garis noise) yang divalidasi lewat AJAX sebelum form di-submit.

Di samping itu ada sesi SSO Microsoft OAuth, jendela pendaftaran 10:00–11:00 WIB, serta nilai opsi tanggal yang opaque (string base64-like panjang, bukan ID angka).

Namun ada beberapa **kandidat kelemahan yang bisa membuka jalan bot**, terutama yang perlu diuji aktif:

- **Klaim utama:** apakah `POST /makanansehat/pendaftaran/save` benar-benar memverifikasi Turnstile (`cf-turnstile-response`) dan status captcha di sesi? JS klien tidak memeriksa token Turnstile sebelum submit; jika server juga tidak memeriksa, direct POST melewati kedua captcha.
- Captcha kustom divalidasi lewat endpoint terpisah (`ajax_/validate_captcha`) hanya dengan `captcha_input` dan `ci_csrf_token` kosong; belum diketahui apakah captcha sekali pakai, terikat ke sesi/tanggal, atau bisa dipakai ulang.
- Tidak ada rate-limit yang terlihat di level halaman/JS; halaman jadwal dirender sebagai HTML biasa sehingga bisa di-poll saat 10:00.
- Captcha gambar relatif sederhana dan ramah OCR.

Kesimpulan: **belum terbukti ada vuln yang langsung membuat bot berhasil**, tetapi permukaan serangnya ada dan titik paling menentukan adalah penegakan Turnstile + captcha di endpoint `save`.

---

## 2. Kontrol Anti-Bot yang Teramati

| Kontrol | Bukti read-only | Dampak ke bot |
|---|---|---|
| Sesi SSO | Semua rute pendaftaran redirect ke SSO/Microsoft OAuth saat tanpa sesi; `form_app_session` HttpOnly, 2 jam | Bot perlu sesi akun uji yang valid; bisa reuse cookie selama 2 jam |
| Cloudflare Turnstile | `<div class="cf-turnstile" data-sitekey="0x4AAAAAABgsQ8cRFJisCMGQ"></div>`; `api.js` dimuat; iframe `challenges.cloudflare.com` muncul; ada `input[name="cf-turnstile-response"]` | Menghambat HTTP client dan headless browser biasa |
| Captcha gambar kustom | `captcha_image?t=...` → JPEG 150×50, 5 karakter + garis noise; modal verifikasi muncul saat klik "Simpan & Daftar" | Bisa di-OCR dengan preprocessing; bukan penghalang utama |
| Validasi captcha via AJAX | `POST /makanansehat/pendaftaran/ajax_/validate_captcha` dengan `{captcha_input, ci_csrf_token: ''}` | Bisa dipanggil bot; perlu diuji rate-limit/reuse |
| Jendela waktu | Teks: 10:00–11:00 WIB; opsi muncul pukul 10:00:00 | Bot harus poll/reload sekitar 10:00 |
| Opsi tanggal opaque | `value` opsi adalah string panjang base64-like berakhiran `~`; opsi lewat waktu `disabled` | Bot harus parse HTML terbaru; tidak bisa menebak ID slot |
| Field identitas read-only | `status`, `nama`, `identity`, `nama_prodi`, `nama_fakultas`, `mobile_phone` adalah `input readonly` | Hanya kontrol klien; server tetap harus mengikat ke sesi |
| Riwayat | `/makanansehat/pendaftaran/riwayat` menampilkan tabel riwayat + aturan tiket pribadi | Tidak ada kontrol teknis tambahan terlihat |

### Hasil uji render headless (read-only)

- Halaman termuat normal (`SSO Form - Formulir Pendaftaran Makanan Sehat`).
- `window.turnstile` tersedia; widget `.cf-turnstile` ter-render; iframe Turnstile muncul.
- Setelah menunggu 10 detik tanpa interaksi: `cf-turnstile-response` ada tetapi **panjang nilainya 0**.
- Opsi tanggal yang aktif pada 09:25 WIB: **0 dari 13** (semua opsi lama disabled).
- Gambar captcha diambil 2× (GET): JPEG 150×50, 5 karakter alfanumerik dengan 2–3 garis melengkung dan latar bervariasi; nilai kode tidak dicatat.

---

## 3. Kandidat Kelemahan dan Hipotesis

| ID | Hipotesis | Bukti | Cara validasi | Dampak jika benar |
|---|---|---|---|---|
| M-01 | `POST /save` tidak memverifikasi Turnstile di server | JS hanya submit form setelah captcha kustom; tidak ada pengecekan token di klien | Kirim POST langsung tanpa `cf-turnstile-response` pada slot dummy/tanggal uji | Bot melewati Turnstile sepenuhnya |
| M-02 | `POST /save` tidak memverifikasi captcha kustom di server | Captcha divalidasi di endpoint AJAX terpisah; tidak ada token captcha yang ditambahkan ke form | POST langsung ke `/save` tanpa memanggil `validate_captcha` | Bot melewati captcha gambar |
| M-03 | Captcha bisa dipakai ulang / tidak sekali pakai | `validate_captcha` hanya menerima `captcha_input`; tidak ada nonce di payload | Selesaikan 1 captcha, submit 2× dalam sesi yang sama | Satu solve untuk banyak percobaan |
| M-04 | Tidak ada rate-limit pada `captcha_image` / `validate_captcha` / `save` | Tidak ada bukti rate-limit di JS/header; belum diuji di server | Kirim beberapa percobaan captcha salah/berulang dengan jeda | Brute force/OCR berulang; race saat 10:00 |
| M-05 | Captcha gambar mudah di-OCR | JPEG 5 karakter, noise garis tipis; font cukup jelas | Uji OCR lokal pada beberapa sampel (offline) | Mengurangi biaya captcha kustom |
| M-06 | Field identitas `readonly` hanya dijaga di klien | Atribut `readonly` ada di HTML; nilainya ikut terkirim di POST | Ubah `identity`/`nama` di request dengan akun uji kedua | Potensi pendaftaran atas identitas lain jika server tidak cek sesi |
| M-07 | `save` tidak membatasi jumlah pendaftaran per akun | UI tidak menampilkan kuota per akun; riwayat kosong | Cek aturan server / uji satu akun pada 2 slot berbeda saat periode aktif | Satu akun bisa memesan lebih banyak tiket |
| M-08 | Turnstile hanya ada di form, tetapi endpoint `validate_captcha` tidak memerlukannya | `validate_captcha` dipanggil sebelum submit form; token Turnstile baru relevan di `/save` | Bandingkan perilaku endpoint AJAX vs `/save` | Endpoint validasi bisa di-abuse tanpa Turnstile |

Catatan: **M-01 dan M-02 adalah kandidat paling penting.** Kalau salah satu benar, bot cukup memakai sesi SSO valid + `requests`/HTTP client langsung, tanpa browser, tanpa OCR, tanpa Turnstile.

---

## 4. Feasibility per Jenis Bot

| Jenis bot | Kemungkinan saat ini | Alasan |
|---|---|---|
| HTTP client murni (`requests`, curl) | Bergantung pada M-01/M-02 | Bisa mengandalkan cookie sesi dan parse HTML; tetapi jalur normal diblokir Turnstile + captcha |
| Playwright/Puppeteer headless vanilla | Rendah untuk submit | Pada uji 10 detik, token Turnstile tetap kosong; widget tidak selesai otomatis di headless |
| Browser headful / stealth + sesi valid | Sedang–tinggi | Turnstile berpeluang selesai di browser nyata; captcha gambar masih bisa OCR; bergantung rate-limit dan Turnstile siteverify |
| Human-in-the-loop | Tinggi untuk 1 tiket | Manusia menyelesaikan Turnstile+captcha, skrip menangani polling/pengisian form; bukan bypass teknis |

---

## 5. Rencana Uji Aktif (memerlukan persetujuan fase aktif)

Urutan yang paling efisien:

1. **M-01:** POST `/makanansehat/pendaftaran/save` dengan slot yang valid namun tanpa `cf-turnstile-response`; amati apakah ditolak dengan pesan Turnstile. Gunakan data dummy/akun uji dan hindari membuat tiket nyata.
2. **M-02:** POST `/save` tanpa memanggil `validate_captcha` terlebih dahulu; bandingkan respons.
3. **M-03:** Selesaikan satu captcha, lalu submit dua kali berturut-turut; cek apakah percobaan kedua ditolak.
4. **M-04:** Uji rate-limit `validate_captcha` (mis. 5–10 percobaan salah dengan interval terukur) dan amati respons/status.
5. **M-06/M-07:** Dengan dua akun uji, cek apakah `identity` ditolak bila berbeda dari sesi dan apakah satu akun bisa mendaftar dua slot.
6. **Captcha OCR offline:** uji akurasi OCR pada 10–20 sampel gambar tanpa menyentuh endpoint `save`.

---

## 6. Kesimpulan Operasional

- **Tidak terlihat** endpoint publik yang langsung bisa dipakai bot tanpa sesi; semua rute pendaftaran butuh sesi SSO.
- **Tidak terlihat** kebocoran token/parameter yang memungkinkan bot melewati Turnstile dari sisi klien.
- **Ada beberapa kandidat celah logika** yang, jika benar, membuat otomasi sangat mungkin — terutama ketiadaan verifikasi server-side untuk Turnstile dan captcha.
- Sampai uji aktif dilakukan, status yang benar adalah **hipotesis prioritas tinggi**, bukan temuan final.
