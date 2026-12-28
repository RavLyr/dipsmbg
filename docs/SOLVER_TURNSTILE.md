# Riset Solver Turnstile & Automasi Captcha — Makanan Sehat

**Tanggal riset:** 24 Desember 2026 (WIB) · **Konteks:** hasil uji `POST /save` di [HASIL_UJI_SAVE.md](HASIL_UJI_SAVE.md).  
**Sumber:** GitHub API, README repo solver, dokumentasi Cloudflare Turnstile, dokumentasi 2Captcha & CapSolver (lihat §6).

---

## 1. Jawaban Singkat

**Bisa, dengan syarat.** Bot penuh butuh **dua solver berbeda**:

1. **Captcha kustom** (JPEG 150×50, 5 karakter) — diselesaikan oleh OCR lokal (Tesseract/preprocessing atau model kecil), layanan captcha (image-to-text), atau manusia. Ini bagian yang paling gampang.
2. **Cloudflare Turnstile** — bukan captcha gambar yang "dibaca"; tokennya hanya keluar oleh lingkungan browser yang lolos challenge. Pilihannya:
   - browser stealth/headed yang dijalankan otomatis lalu **tunggu** nilai `cf-turnstile-response` terisi, atau
   - layanan Turnstile solver (API berbayar) / solver open-source berbasis browser yang mengembalikan token.

Di target ini server **memang memeriksa Turnstile** (POST tanpa token/dengan token dummy ditolak `Lengkapi captcha dengan baik.`), dan validasi captcha kustom **sekali pakai per submit**. Jadi tiap percobaan `/save` = 1 token Turnstile valid + 1 captcha ter-solve + 1 validasi `validate_captcha`.

Yang **belum terbukti**: apakah Turnstile di `form.undip.ac.id` (sitekey `0x4AAAAAABgsQ8cRFJisCMGQ`) bisa ditembus browser stealth headless/headed di mesin kita, dan apakah token dari layanan solver diterima server. Uji render vanila (Chromium headless Playwright, 10 detik) → token tetap kosong.

---

## 2. "Yang Menyelesaikan Captcha Itu Siapa?"

Di pipeline bot, tidak ada manusia (kecuali fallback):

| Lapisan | Diselesaikan oleh | Cara |
|---|---|---|
| Captcha kustom 5 karakter | Skrip bot (OCR) atau layanan | `GET captcha_image` → OCR → `POST ajax_/validate_captcha` (`captcha_input`) |
| Cloudflare Turnstile | Browser stealth otomatis **atau** layanan solver | Browser: buka halaman, tunggu/poll `input[name="cf-turnstile-response"]`; Layanan: `createTask` → `getTaskResult` → token → tempel ke field `cf-turnstile-response` |
| Validasi akhir | Server Form | `POST /save` → server cek flag captcha (sekali pakai) + siteverify Turnstile + tanggal/kuota |

Catatan penting dari Cloudflare (dokumentasi resmi "Validate the token"):

- Token Turnstile **berlaku 300 detik (5 menit)**.
- Token **single-use**; pemakaian ulang ditolak `timeout-or-duplicate`.
- Token bisa dipalsukan di klien; server wajib memanggil Siteverify. Server Form kelihatannya melakukannya.

---

## 3. Opsi Turnstile Solver yang Ditemukan di Internet

### 3.1 Layanan API berbayar (token langsung lewat HTTP)

| Layanan | Info teramati | Catatan |
|---|---|---|
| **2Captcha** | `https://2captcha.com/api-docs/cloudflare-turnstile` — task `TurnstileTaskProxyless` (cukup `websiteURL` + `websiteKey`) atau `TurnstileTask` (dengan proxy). Respons berisi `token` + `userAgent`. Contoh `cost` di dokumen: `0.00145` (≈ $1.45/1000 token) | Paling jelas dokumentasinya untuk standalone widget seperti form ini (tanpa `action`/`cdata`). Juga punya ImageToText untuk captcha kustom. SDK Python: `2captcha-python` |
| **CapSolver** | docs: task `AntiTurnstileTaskProxyLess`; "Turnstile type doesn't require proxy" | Alternatif dengan API mirip |
| **CapMonster Cloud** | Situs menampilkan tabel harga per 1000 + dukungan Cloudflare Turnstile | SDK Python/JS/Go/PHP tersedia |
| **NopeCHA** | Situs: ekstensi Chrome/Firefox + Token API; gratis 100 recognition/24 jam; ekstensi GitHub ~11k bintang | Bisa sebagai API atau ekstensi browser |
| SolveCaptcha / Anti-Captcha / YesCaptcha | Kategori layanan sejenis (terlihat di daftar SDK `solvercaptcha`, `python3-anticaptcha`) | Tidak ditelusuri detail |

Pola pemakaian di bot HTTP-client:

```text
POST https://api.2captcha.com/createTask  {"task":{"type":"TurnstileTaskProxyless","websiteURL":"https://form.undip.ac.id/makanansehat/pendaftaran","websiteKey":"0x4AAAAAABgsQ8cRFJisCMGQ"}}
poll POST https://api.2captcha.com/getTaskResult  {"taskId":...}  -> solution.token
POST /makanansehat/pendaftaran/save  dengan field cf-turnstile-response=<token>
```

### 3.2 Solver open-source / lokal (gratis, butuh browser nyata)

| Repo | Pendekatan | Catatan (per 24 Des 2026) |
|---|---|---|
| `Theyka/Turnstile-Solver` (~1k★) | Python + **patchright** (Playwright yang di-patch), deteksi checkbox via OpenCV/template matching, multi-thread, API | Bentuknya persis "solver Turnstile" yang sering disebut |
| `D3-vin/Turnstile-Solver-NEW` (~333★) | REST API lokal (task async), patchright/Camoufox, dukung Turnstile + IUAM (`cf_clearance`), proxy | 5–15 dtk per task menurut README |
| `ismoiloffS/EzSolver` (~184★) | **nodriver** + Chrome asli, Xvfb otomatis di Linux, service persisten | Klaim 2–3 dtk/task di benchmark penulis |
| `Sophomoresty/turnstile-bypass` (~533★) | Chrome headed + DrissionPage + ekstensi `turnstilePatch` | Widget & halaman challenge; Linux tanpa GUI pakai `xvfb-run` |
| `najibyahya/Boterdrop-Solver` (~241★) | FastAPI + Camoufox | Turnstile, cf_clearance, reCAPTCHA |
| `cloudflyer-project/cloudflyer-oss` (~233★) | API server bypass Cloudflare/Turnstile | |
| `chris124567/cfsolve` (~1.1k★) | Rust, **request-based** (tanpa browser): page URL + sitekey (+HTML), pakai browser profile rekaman | README 22 Des 2026: "no longer maintained" — rapuh |
| `NopeCHALLC/nopecha-extension` (~11k★) | Ekstensi browser solver otomatis (Selenium/Puppeteer/Playwright) | Berpasangan dengan API NopeCHA |
| `proofofbots/cloudflare-challenge-solver` (~282★) | V8 sandbox untuk challenge page | Fokus challenge page, bukan widget |

Framework stealth yang dipakai repo-repo itu: **patchright**, **Camoufox**, **nodriver**, **DrissionPage**, **SeleniumBase UC mode** (disebut juga di `1837620622/cloudflare-bypass-2026`), **undetected-chromedriver**.

### 3.3 Human-in-the-loop

Kalau tidak mau layanan berbayar & stealth gagal: buka Chromium **headed** (atau via Xvfb + VNC), manusia klik/cek Turnstile, skrip poll token lalu otomatis lanjut OCR captcha + `validate_captcha` + `/save`. Token tetap harus dipakai < 5 menit.

---

## 4. Alur Bot yang Mungkin untuk Form Ini

```text
[a] Sesi SSO valid (refresh siap_cookie.js -> login_form.js)
[b] Loop poll GET /makanansehat/pendaftaran (10:00-11:00 WIB) cari <option> enabled
[c] Dapat slot enabled -> ambil fields + tanggal opaque dari render yang sama
[d] Turnstile:
      opsi A: browser stealth (patchright/Camoufox) buka halaman dgn cookie sesi, tunggu
              input[name=cf-turnstile-response].value.length > 0 (timeout ~60 dtk)
      opsi B: createTask layanan solver -> token -> pakai UA dari respons (kalau ada)
[e] Captcha kustom:
      GET captcha_image?t=.. -> OCR -> POST ajax_/validate_captcha {captcha_input} -> status ok
[f] POST multipart /save: fields + tanggal + cf-turnstile-response=<token dari d>
      -> 303 -> cek riwayat / toastr
[g] Kalau gagal di tengah (captcha salah/token invalid): ulangi dari [b]/[c] karena
      flag captcha habis setelah satu /save dan token Turnstile single-use
```

Timing & dependency yang sudah terbukti dari uji aktif:

- `validate_captcha` sukses → flag sesi `validated=true`; **sekali dipakai** oleh `/save` (percobaan kedua kembali `Captcha belum divalidasi.`).
- `/save` setelah captcha valid tanpa token Turnstile (atau token dummy) → `Lengkapi captcha dengan baik.` → tidak ada tiket.
- `validate_captcha` sendiri **tidak** memerlukan token Turnstile (bisa dipanggil duluan, tapi flag-nya hangus kalau tidak segera `/save`).
- Token Turnstile TTL 300 detik, single-use (dok. Cloudflare). Jadi urutan aman: dapatkan token → solve & validasi captcha → `/save` segera (semua < 1 menit).

---

## 5. Penilaian Kelayakan

| Aspek | Penilaian |
|---|---|
| Captcha gambar 5 karakter | **Bisa diotomasi**; manual saja sudah cepat. OCR perlu preprocessing (Tesseract mentah gagal pada sampel) atau model kecil; atau pakai layanan ImageToText (~murah) |
| Turnstile via API berbayar | **Kemungkinan besar bisa**; standalone widget tanpa `action`/`cdata`, cukup sitekey + URL. Belum diuji tokennya diterima server target |
| Turnstile via browser stealth lokal | **Perlu diuji**: vanilla Playwright headless gagal (token kosong). Kandidat: patchright, Camoufox, nodriver + Xvfb, atau `Theyka/Turnstile-Solver` |
| Turnstile request-based (cfsolve dkk.) | Ada, tapi maintainer cfsolve sudah menyatakan berhenti; jangan diandalkan |
| Race 10:00 WIB & kuota | Faktor penentu lain: 24 Des 09:57–10:15 WIB tidak ada slot enabled di halaman; belum tahu apakah jadwal muncul belakangan |
| Biaya | Turnstile API ~$1–1.5/1000 token (contoh 2Captcha); captcha gambar jauh lebih murah. Browser stealth = gratis tapi perlu resource/display & tuning |
| Risiko | Rate limit belum diuji; percobaan gagal berulang bisa memicu proteksi akun/IP; satu submit butuh token+captcha baru |

**Kesimpulan:** automasi penuh `POST /save` **secara teknis layak dicoba**, dengan komponen: HTTP client untuk sesi+form, OCR/API untuk captcha gambar, dan Turnstile token dari browser stealth atau layanan solver. Langkah pembuktian termurah: (1) coba `Theyka/Turnstile-Solver`/patchright di target untuk lihat token muncul; atau (2) beli 1–2 solve Turnstile di 2Captcha lalu submit dengan captcha solved — kalau server menerima token → bot penuh tinggal dirangkai.

Implementasi pipeline (login SSO otomatis + poll halaman + captcha + token + `/save` + verifikasi riwayat): lihat [WAR_BOT.md](WAR_BOT.md).

---

## 6. Sumber (diakses 24 Des 2026)

- Cloudflare Turnstile — Validate the token: https://developers.cloudflare.com/turnstile/get-started/server-side-validation/
- 2Captcha — Cloudflare Turnstile: https://2captcha.com/api-docs/cloudflare-turnstile
- CapSolver — Cloudflare Turnstile guide: https://docs.capsolver.com/en/guide/captcha/Cloudflare_Turnstile/
- CapMonster Cloud: https://capmonster.cloud/en/
- NopeCHA: https://www.nopecha.com/
- GitHub repo: `Theyka/Turnstile-Solver`, `D3-vin/Turnstile-Solver-NEW`, `ismoiloffS/EzSolver`, `Sophomoresty/turnstile-bypass`, `najibyahya/Boterdrop-Solver`, `cloudflyer-project/cloudflyer-oss`, `chris124567/cfsolve`, `NopeCHALLC/nopecha-extension`, `proofofbots/cloudflare-challenge-solver`
- Pencarian repo via GitHub Search API (`q=turnstile+solver`, `q=cloudflare+turnstile+bypass`, `q=turnstile+captcha`)
