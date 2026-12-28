# Hasil Uji Aktif `POST /makanansehat/pendaftaran/save`

**Tanggal:** 24 Desember 2026, 10:04–10:12 WIB  
**Target:** `https://form.undip.ac.id/makanansehat/pendaftaran/save` (+ `ajax_/validate_captcha`)  
**Akun:** akun uji mahasiswa (sesi `form_app_session` milik penguji)  
**Data:** field identitas diambil dari halaman sesi sendiri; tanggal yang dikirim adalah opsi **disabled** (Senin, 21 Des 2026, sisa kuota 47) karena tidak ada opsi enabled saat pengujian.  
**Tidak ada** nama/NIM/telepon/cookie/nilai `tanggal` yang ditulis di dokumen ini. Tidak ada tiket yang dibuat (riwayat tetap kosong).

---

## 1. Ringkasan

| Pertanyaan | Hasil |
|---|---|
| Apakah `POST /save` bisa langsung tanpa captcha kustom? | **Tidak.** Server membalas `303 → /makanansehat/pendaftaran` dengan toastr `Terjadi kesalahan. Captcha belum divalidasi.` |
| Apakah `POST /save` bisa setelah captcha kustom tervalidasi, tanpa Turnstile? | **Tidak.** Server membalas toastr `Terjadi kesalahan. Lengkapi captcha dengan baik.` |
| Apakah flag validasi captcha bisa dipakai ulang? | **Tidak.** Setelah satu POST `/save` (gagal pun), POST berikutnya kembali ditolak `Captcha belum divalidasi.` |
| Apakah `validate_captcha` butuh Turnstile? | **Tidak** — endpoint AJAX captcha bisa dipanggil dan sukses tanpa token Turnstile. |
| Apakah ada tiket terbentuk? | **Tidak** — `/makanansehat/pendaftaran/riwayat` tetap hanya header (0 data) sebelum dan sesudah semua percobaan. |
| Apakah ada opsi tanggal enabled saat diuji? | **Tidak** — sepanjang 09:57–10:13 WIB tidak ada opsi aktif (12 opsi 21–23 Des semuanya disabled `##sudah lewat jadwal`; daftar "Jadwal berikutnya" kosong). |

Kesimpulan: hipotesis **M-01** (Turnstile tidak diverifikasi server) dan **M-02** (captcha tidak diverifikasi server) **tidak terbukti** — keduanya justru teramati ditolak di sisi server. Jalur direct POST tanpa browser gagal.

---

## 2. Kronologi Pengujian

Semua waktu WIB, 24 Des 2026.

| # | Waktu | Aksi | Kondisi | Respons server |
|---|---|---|---|---|
| 1 | 09:57–10:03 | Poll `GET /makanansehat/pendaftaran` | Sesi valid | 12 opsi tanggal, **0 enabled** |
| 2 | 10:04:00 | `POST /save` | Tanpa validasi captcha, tanpa `cf-turnstile-response`, `tanggal` = opsi disabled (21 Des, kuota 47) | `303` → `GET /makanansehat/pendaftaran` `200`; toastr: **`Terjadi kesalahan. Captcha belum divalidasi.`**; riwayat 0 baris |
| 3 | 10:08–10:09 | `POST validate_captcha` | Kode captcha yang sudah kedaluwarsa | `200` JSON `{"status":"error","message":"Captcha telah expired. Silakan refresh captcha."}` |
| 4 | 10:10:23 | `GET` halaman + `GET captcha_image?t=…` | — | Halaman 200; captcha JPEG 150×50 (dibaca manual) |
| 5 | 10:10:44 | `POST validate_captcha` (`captcha_input`, `ci_csrf_token: ''`) | Kode captcha benar | `200` JSON `{"status":"ok","payload":{"validated":true,"message":"Captcha valid"}}` |
| 6 | 10:10:44 | `POST /save` | **Captcha tervalidasi**, tanpa `cf-turnstile-response`, `tanggal` = opsi disabled yang sama | `303` → `200`; toastr: **`Terjadi kesalahan. Lengkapi captcha dengan baik.`**; riwayat 0 baris |
| 7 | 10:11:25 | `POST /save` | Tanpa validasi captcha baru, tanpa Turnstile | toastr: **`Captcha belum divalidasi.`** → flag captcha sudah terpakai |
| 8 | 10:11:26 | `POST /save` | Tanpa validasi captcha baru, `cf-turnstile-response: dummy-token-123` | toastr: **`Captcha belum divalidasi.`** |
| 9 | 10:11:56 | `GET` halaman + `GET captcha_image?t=…` | — | Captcha baru (dibaca manual) |
| 10 | 10:12:25 | `POST validate_captcha` | Kode captcha benar | `{"status":"ok","payload":{"validated":true,"message":"Captcha valid"}}` |
| 11 | 10:12:25 | `POST /save` | Captcha tervalidasi, `cf-turnstile-response: dummy-token-123` | toastr: **`Terjadi kesalahan. Lengkapi captcha dengan baik.`** |
| 12 | 10:13:48 | `GET /makanansehat/pendaftaran/riwayat` + halaman | — | Riwayat 0 baris; halaman tetap 12 opsi disabled |

Catatan teknis:

- Respons `/save` selalu `303 See Other` kembali ke `/makanansehat/pendaftaran`, lalu halaman `200` menyisipkan pesan toastr di script (pola CI `flashdata`).
- Opsi `tanggal` berupa string opaque ±204 karakter; nilainya **berubah di setiap render halaman** (dibandingkan antara dua render berturut-turut).
- `POST /save` dikirim sebagai `multipart/form-data` dengan field form apa adanya (`ci_csrf_token` kosong, field identitas readonly dari halaman) + `tanggal`.
- `POST validate_captcha` dikirim sebagai form-urlencoded `captcha_input` + `ci_csrf_token: ''` dengan header `X-Requested-With: XMLHttpRequest`.

---

## 3. Status Hipotesis (pembaruan dari `ANALISIS_BOT.md`)

| ID | Hipotesis | Status setelah uji | Bukti |
|---|---|---|---|
| M-01 | `/save` tidak memverifikasi Turnstile di server | **Tidak terbukti (ditolak)** | Tanpa token Turnstile, dan dengan token dummy, `/save` setelah captcha tervalidasi ditolak `Lengkapi captcha dengan baik.`; tidak ada tiket. Server memeriksa sesuatu selain keberadaan token kosong. |
| M-02 | `/save` tidak memverifikasi captcha kustom di server | **Tidak terbukti (ditolak)** | Tanpa validasi captcha → `Captcha belum divalidasi.` |
| M-03 | Captcha bisa dipakai ulang | **Tidak terbukti (ditolak)** | Setelah satu `POST /save` (meski gagal), validasi captcha hangus; `/save` berikutnya kembali `Captcha belum divalidasi.` |
| M-04 | Tidak ada rate-limit di captcha/validate/save | Belum diuji | Tidak dilakukan burst/percobaan salah berulang. |
| M-05 | Captcha gambar mudah di-OCR | Belum diuji formal | Dua captcha berhasil dibaca manual dalam < 1 menit; sampel lain bervariasi (font/warna acak). |
| M-06 | Field identitas readonly hanya dijaga klien | Belum diuji | Tidak ada percobaan mengubah `identity`/`nama`. |
| M-07 | Satu akun bisa mendaftar beberapa slot | Belum diuji | Tidak ada slot enabled; tidak ada submit sukses. |
| M-08 | `validate_captcha` tidak butuh Turnstile | **Terbukti sebagian** | `validate_captcha` → `{"status":"ok"}` tanpa `cf-turnstile-response`. Dampak rendah karena `/save` tetap menolak tanpa Turnstile. |

---

## 4. Keterbatasan Uji

- **Tidak ada slot enabled** selama 09:57–10:13 WIB. Semua uji `/save` memakai opsi tanggal disabled (21 Des 2026). Karena itu validasi tanggal/kuota/jendela waktu, pendaftaran ganda, dan alur sukses end-to-end belum teruji.
- **Token Turnstile valid** tidak pernah didapat (Chromium headless tidak menyelesaikan widget). Jadi yang terbukti adalah penolakan token kosong/dummy, bukan perilaku terhadap token valid.
- **Hanya 2 siklus captcha sukses** (1 captcha kedaluwarsa) pada satu akun uji, dari satu sesi.
- Uji tidak menyentuh endpoint tulis lain (`bpjs`, `vaksinasi`, `ticketing`, `ddart_covid`, `pengajuan UKT`, `pernyataan pajak`).

---

## 5. Cara Mengulang

Skrip: [`tools/try_save.py`](../tools/try_save.py). State sesi dibaca dari env `STATE` (di luar repo; jangan di-commit).

```bash
# 1. Lihat status opsi tanggal (tanpa POST)
STATE=$DIPSMBG_STATE_DIR/state_form.json \
  python3 tools/try_save.py --dry-run

# 2. POST /save langsung tanpa validasi captcha (uji M-02)
STATE=$DIPSMBG_STATE_DIR/state_form.json \
  python3 tools/try_save.py --post --tanggal index:8

# 3. Uji setelah captcha tervalidasi (M-01): butuh captcha_image terbaru + validate_captcha manual
#    (lihat kronologi langkah 4–6 di atas; 1 captcha = 1 kali submit)
```

Output skrip tidak mencetak nilai PII/cookie; respons mentah disimpan ke `$OUT_DIR` (default `$DIPSMBG_STATE_DIR/results/try_save`) dan tidak boleh di-commit.
