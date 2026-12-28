# Analisis Captcha & Solver — Makanan Sehat UNDIP

**Tanggal analisis:** 28 Desember 2026 (WIB)  
**Target:** `https://form.undip.ac.id/makanansehat/pendaftaran`  
**Skrip:** [`tools/captcha_solver.py`](../tools/captcha_solver.py), [`tools/makanansehat_live.py`](../tools/makanansehat_live.py)

---

## 1. Posisi captcha dalam alur pendaftaran

Urutan lengkap submit (terverifikasi 28 Des 2026):

```text
[1] GET  /makanansehat/pendaftaran           -> form #reg_ddart_covid + <select name="tanggal">
                                                  + <div class="cf-turnstile" data-sitekey="0x4AAAAAABgsQ8cRFJisCMGQ">
[2] Token Turnstile (widget Cloudflare)      -> hidden input cf-turnstile-response (single-use, TTL 300 dtk)
[3] Klik "Daftar" / submit form              -> modal #captchaModal terbuka (JS), gambar captcha di-refresh
[4] GET  /makanansehat/pendaftaran/captcha_image?t=<epoch_ms>
                                              -> JPEG 150x50, 5 karakter alfanumerik
[5] Ketik kode -> klik "Verifikasi & Submit" -> POST .../makanansehat/pendaftaran/ajax_/validate_captcha
      data: captcha_input=<kode>&ci_csrf_token=
      -> JSON {"status":"ok","payload":{"validated":true,"message":"Captcha valid"}}
      -> sukses: JS menutup modal lalu $('#reg_ddart_covid').submit()
[6] POST multipart /makanansehat/pendaftaran/save
      field: ci_csrf_token, status, nama, identity, nama_prodi, nama_fakultas,
             mobile_phone, tanggal (opaque ±204 char), cf-turnstile-response
      -> 303 -> GET /makanansehat/pendaftaran + toastr hasil
[7] Cek GET /makanansehat/pendaftaran/riwayat -> baris baru = tiket sukses
```

**Penting:** captcha kustom adalah lapisan **ketiga**, bukan pengganti Turnstile:

| Lapisan | Required? | Diverifikasi di | Catatan |
|---|---|---|---|
| Captcha kustom (gambar) | Ya | `validate_captcha` (set flag sesi) + dikonsumsi `/save` | tidak butuh Turnstile saat validate |
| Turnstile | Ya | saat `/save` (siteverify) | tanpa token valid → `Lengkapi captcha dengan baik.` |
| Jendela waktu | Ya | saat `/save` | di luar 10:00–11:00 WIB → `Gagal! Pendaftaran hanya dapat dilakukan mulai pukul 10:00:00 - 11:00:00` |

Karena Turnstile dan captcha berdiri sendiri, **token Turnstile bisa diambil lebih dulu**
(lewat browser), lalu captcha diselesaikan belakangan sebelum `/save` — selama masih
di dalam TTL token (300 detik).

---

## 2. Anatomi captcha

- **Endpoint:** `GET /makanansehat/pendaftaran/captcha_image?t=<epoch_ms>`
  - `Content-Type: image/jpeg`; `Cache-Control: no-store, no-cache, must-revalidate`
  - Tiap request menghasilkan gambar **baru** dan menimpa kode di sesi (`form_app_session`).
- **Spesifikasi gambar:** 150×50 px, JPEG ±2,8–6 KB.
- **Konten:** **5 karakter** alfanumerik campuran (huruf besar/kecil + angka).
  Contoh dari sampel: `X F q Q e`, `E T x n Y`, `Y J x s 4`, `O 4 a Y n`,
  `O Z q n d`, `T f Y E p`, `b g 9 p 4`, `l w H M O`, `M S w S u`, `k 7 z j c`.
- **Gaya:** font bervariasi (brush/handwritten/serif/monospace), ukuran & rotasi acak,
  warna glyph acak; background acak gelap/terang (hijau tua, krem, pink, putih, hitam);
  noise 2–5 garis kurva tipis berwarna kontras.
- **Penyimpanan & verifikasi:**
  - Kode disimpan di sesi server (bukan cookie/HTML) — tidak ada kebocoran di HTML/JS.
  - `POST .../ajax_/validate_captcha` (form-urlencoded `captcha_input`, `ci_csrf_token:''`,
    `X-Requested-With: XMLHttpRequest`) → JSON:
    - `{"status":"ok","payload":{"validated":true,"message":"Captcha valid"}}`
    - `{"status":"error","message":"Captcha tidak cocok. Silakan coba lagi."}`
    - `{"status":"error","message":"Captcha telah expired. Silakan refresh captcha."}`
  - Perbandingan **case-insensitive** (kode lowercase seperti `abxdc`/`pkx23` diterima
    untuk gambar berhuruf campuran).
  - Validasi **tidak butuh Turnstile** (M-08).
- **Siklus flag validasi (uji 28 Des 09:13 & 09:19 WIB):**
  - `validate_captcha` ok → flag `validated` tersimpan di sesi.
  - Flag **tidak ter-reset** oleh `GET /makanansehat/pendaftaran` (render ulang).
  - Flag terbukti masih hidup **≥ 79 detik** setelah validasi (dipakai `/save` 79 dtk
    kemudian → lolos cek captcha, ditolak hanya oleh jendela waktu).
  - Flag **sekali pakai**: sekali `/save` dikirim (sukses mem-validasi captcha atau
    tidak), `/save` berikutnya wajib `validate_captcha` ulang.
- **`tanggal` opaque:** string ±204 char = base64 varian (`~` sebagai padding) dari
  hex 192 char (96 byte acak). Berubah tiap render; harus diambil dari render terbaru
  dan dikirim bersama field form readonly lainnya. Tidak bisa dipalsukan/diprediksi.

---

## 3. Solver

### 3.1 Mesin OCR: ddddocr

- Library: [`ddddocr`](https://pypi.org/project/ddddocr/) 1.6.1 (ONNX Runtime, model
  klasifikasi captcha umum) — terpasang lewat `requirements.txt` (repo, bukan di luar):
  ```bash
  pip install -r requirements.txt
  ```
- Kecepatan: **12–33 ms/gambar** (CPU) — klasifikasi 16 sampel rata-rata ~13 ms.
- Output mentah 16 sampel (`c01..c16`): 9/16 langsung 5 karakter alfanumerik valid;
  sisanya kadang 3–5 karakter dengan simbol (`{fvac`, `qr;ck`, `>=u`) atau salah baca
  1–2 karakter (`rpco` vs `rpold`, `8ljtp`, dll).
- Karena itu `captcha_solver.py` menambahkan:
  - filter `[A-Za-z0-9]{5}`,
  - fallback preprocessing OpenCV (Otsu threshold, median blur, morphological opening
    untuk membuang garis tipis, upscale 2×) bila output mentah tidak valid,
  - `candidates()` mengembalikan kandidat unik berurutan.

### 3.2 Verifikasi pakai oracle server (kunci reliabilitas)

Akurasi ddddocr per gambar belum 100%, jadi solver **tidak menebak sekali lalu
berharap**. Alih-alih, `makanansehat_live.py` memakai `validate_captcha` sebagai
ground truth:

```text
loop (sampai status == ok, max 25 percobaan):
    img   = GET captcha_image?t=<ms>        # gambar + kode baru di sesi
    guess = ddddocr(img) (+ fallback)       # ~13 ms
    POST validate_captcha(guess)            # ~100–300 ms
    if status == ok: berhenti (flag valid)
```

- Rata-rata teramati: **1–2 percobaan** (live 28 Des: `abxdc` ok, `eiwEL` salah,
  `pkx23` ok 0.45 dtk total, `...` ok 0.19 dtk, dan 5 validasi live lain sukses
  percobaan pertama).
- Karena setiap percobaan memakai gambar baru, tebakan salah tidak memblokir.
- Hasil akhir tetap 100% terverifikasi server (bukan sekadar tebakan OCR).

### 3.3 Kapan dipakai di war

- **Pre-validasi sebelum 10:00:** jalankan loop di atas pada 09:59:4x WIB; flag
  valid terbawa sampai 10:00 (terbukti ≥79 dtk) dan tidak hilang oleh polling
  `GET /makanansehat/pendaftaran`.
- **Saat 10:00:** cukup poll halaman → opsi enabled muncul → langsung `POST /save`
  (tanpa menyentuh captcha lagi). Refresh hanya bila `/save` gagal (flag hangus).

### 3.4 Pemakaian

```bash
# validasi captcha saja (tes solver; sets flag di sesi)
python3 tools/makanansehat_live.py --prevalidate-only

# war lengkap (token Turnstile disiapkan dulu via tools/turnstile_get.js)
# state dir default ~/.local/state/dipsmbg (override: export DIPSMBG_STATE_DIR=...)
export DIPSMBG_STATE_DIR="${DIPSMBG_STATE_DIR:-$HOME/.local/state/dipsmbg}"
python3 tools/makanansehat_live.py \
  --lokasi "Auditorium Imam Bardjo" \
  --tokens-file "$DIPSMBG_STATE_DIR/tokens_live.txt" \
  --prevalidate-at 09:59:48 --poll-from 09:59:56 \
  --deadline 10:03:00 --poll 0.10 --allow-token-gen
```

Parameter `--prevalidate-at`, `--poll-from`, `--deadline` format `HH:MM:SS` WIB;
token Turnstile diambil dari file (satu per baris, dipakai berurutan) dan bila habis
bisa generate baru via browser headed (`--allow-token-gen`).

---

## 4. Ringkasan uji 28 Des 2026 (sebelum 10:00)

| Waktu WIB | Uji | Hasil |
|---|---|---|
| 09:08 | `validate_captcha` tebakan ddddocr `abxdc` | `{"status":"ok"}` |
| 09:09 | `/save` dengan token Turnstile valid + captcha tervalidasi, tanggal expired (sebelum 10:00) | toastr `Gagal! Pendaftaran hanya dapat dilakukan mulai pukul 10:00:00 - 11:00:00` → **Turnstile + captcha lolos** |
| 09:13 | Pre-validasi captcha → 29 dtk kemudian GET halaman + `/save` | lolos cek captcha (toastr jendela waktu) → flag tidak di-reset GET halaman |
| 09:17–09:19 | Token Turnstile umur ±100 dtk + flag captcha umur 79 dtk + GET halaman → `/save` | lolos keduanya (toastr jendela waktu) |
| 09:16 | `makanansehat_live.py --prevalidate-only` | captcha VALID percobaan 1 (0.19 dtk third-party) |
| 09:16 | `makanansehat_live.py` poll 3 dtk sebelum 10:00 | timeout wajar (0 opsi enabled) | 
| 09:11 | ddddocr tebakan `eiwEL` | ditolak (`Captcha tidak cocok`) → bukti perlu oracle loop |

**Catatan Turnstile:** token didapat dari Chromium **headed** (WSLg `DISPLAY=:0`)
yang membuka `form.undip.ac.id/makanansehat/pendaftaran`, scroll widget
`.cf-turnstile` ke viewport, tunggu `[name="cf-turnstile-response"]` terisi
(±20 dtk, token ±730 char). Mode headless dan probe tanpa scroll tidak
mendapat token (widget tidak dieksekusi). Token yang didapat diterima server
(terbukti sampai umur ±100 dtk). Skrip: `tools/turnstile_get.js`.
