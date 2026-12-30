# dipsmbg

Toolkit otomasi pendaftaran **Makanan Sehat (Food Truck) UNDIP** di
`https://form.undip.ac.id/makanansehat/pendaftaran`.

Repo ini berisi kumpulan tool yang bisa dipakai ulang untuk:

- login SSO UNDIP → `form.undip.ac.id` → sesi `form_app_session` (Playwright/Chromium),
- mengambil token **Cloudflare Turnstile** lewat browser headed, termasuk banyak akun sekaligus,
- menyelesaikan **captcha gambar 5 karakter** dengan ddddocr + oracle server,
- memantau opsi tanggal/lokasi dan mengirim `POST /save` saat jendela 10:00–11:00 WIB,
- **TUI Textual** (single & batch): kelola akun, monitor sesi + alert/login ulang otomatis,
  satu tombol untuk menjalankan war sampai QR tiket siap, log berwarna, QR ASCII/PNG,
  dan kirim QR ke Telegram per akun.

Semua state sensitif (kredensial, cookie, token, hasil mentah, tiket/QR) disimpan di
**luar repo**, pada state dir `~/.local/state/dipsmbg` (bisa dioverride lewat
`DIPSMBG_STATE_DIR`).

---

## Struktur repo

```text
dipsmbg/
├── tools/
│   ├── paths.py                 # resolusi state dir default
│   ├── accounts.py              # model akun + accounts.json + pemetaan lokasi 1-4
│   ├── sessions.py              # sesi per akun: cek, login ulang, token Turnstile
│   ├── form_cookie.js           # login SSO -> form_app_session (state + cookie line)
│   ├── turnstile_get.js         # ambil token Turnstile via Chromium headed (single)
│   ├── turnstile_multi.js       # token Turnstile banyak akun (1 browser, context per akun)
│   ├── captcha_solver.py        # solver captcha ddddocr + fallback OpenCV
│   ├── makanansehat_war.py      # core client + CLI dasar (dry-run/execute)
│   ├── makanansehat_live.py     # fast runner: pre-validasi captcha -> poll -> /save
│   ├── makanansehat_batch.py    # orkestrator batch (CLI + engine untuk TUI)
│   ├── makanansehat_tui.py      # TUI Textual (single/batch) + --snapshot
│   ├── qr_utils.py              # parse tiket dari riwayat + QR PNG/ASCII
│   ├── fonts/                   # Liberation Serif (Regular/Bold/Italic) + lisensi — font kartu kupon
│   ├── telegram_sender.py       # kirim PNG QR ke Telegram (opsional)
│   ├── warlock.py               # kunci eksklusif war per tanggal (flock, cegah TUI+CLI tumpang tindih)
│   └── try_save.py              # uji terkontrol POST /save (default dry-run)
├── tests/
│   └── test_war.py              # unit test inti (tanpa jaringan/kredensial)
├── requirements.txt
├── package.json
├── LICENSE
└── README.md
```

Catatan riset/analisis lengkap (anti-bot, bukti uji, kronologi war) tidak dipublikasikan
di repo ini — disimpan sebagai arsip lokal.

---

## Instalasi

Kebutuhan:

- **Python 3.10+** — `requests`, `beautifulsoup4`, `ddddocr` (menarik onnxruntime + OpenCV headless),
  `textual` (TUI), `segno` (QR PNG + ASCII)
- **Node.js 18+** — `playwright` (untuk `form_cookie.js`, `turnstile_get.js`, `turnstile_multi.js`)
- **Chromium** — via Playwright (`npx playwright install chromium`) atau browser sistem
  (`CHROME_BIN=/path/ke/chrome`). Untuk Turnstile butuh **mode headed** (ada display X11/Wayland;
  di WSL pakai WSLg, mis. `DISPLAY=:0`).

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
npm install                # playwright (atau set PLAYWRIGHT_MODULE ke instalasi lain)
```

Bila Chromium Playwright belum ada: `npx playwright install chromium`.
`CHROME_BIN` dan `PLAYWRIGHT_MODULE` opsional; semua skrip mencari lokasi standar dulu.
Bila dependensi Python dipasang di direktori terpisah (bukan site-packages aktif),
set `PYLIBS_DIR=/path/ke/site-packages` supaya modulnya ikut di-import.

---

## State dir & kredensial

Default: `~/.local/state/dipsmbg` (atau `$XDG_STATE_HOME/dipsmbg`), override dengan:

```bash
export DIPSMBG_STATE_DIR="$HOME/.local/state/dipsmbg"
```

Isi yang dibuat tool (semua di luar repo, file sensitif mode 600):

| File / Dir | Isi | Mode |
|---|---|---|
| `creds.env` | `SSO_EMAIL=...`, `SSO_PASSWORD=...` (dibuat manual, untuk single CLI) | 600 |
| `state_form.json` | storageState Playwright sesi single akun | 600 |
| `cookie_line.txt` | satu baris cookie `form_app_session=...; TS...=...` | 600 |
| `tokens_live.txt` | token Turnstile single akun, satu per baris | 600 |
| `accounts.json` | daftar akun batch (email, password, lokasi, chat_id, fallback) | 600 |
| `accounts/<alias>/` | sesi terisolasi per akun: `state_form.json`, `cookie_line.txt`, `tokens_live.txt`, `session.json` | 700/600 |
| `tickets/<YYYYMMDD>/<alias>.png` | QR tiket hasil war per akun | 600 |
| `telegram.env` | `TELEGRAM_BOT_TOKEN=...` (opsional, dibuat manual) | 600 |
| `locks/war-<YYYYMMDD>.lock` | kunci eksklusif war per tanggal (pid/target/started_at) | 600 |
| `results/` | JSON hasil batch, HTML mentah, `tui_YYYYMMDD.log` (tanpa password/cookie/token/payload QR) | 700/600 |

Siapkan kredensial single akun sekali (jangan pernah commit):

```bash
mkdir -p ~/.local/state/dipsmbg && chmod 700 ~/.local/state/dipsmbg
cat > ~/.local/state/dipsmbg/creds.env <<'EOF'
SSO_EMAIL=email-mahasiswa@students.undip.ac.id
SSO_PASSWORD=password-sso
EOF
chmod 600 ~/.local/state/dipsmbg/creds.env
```

---

## Alur pendaftaran (3 gerbang)

```text
[1] Sesi      login SSO -> form.undip.ac.id           (form_cookie.js)
[2] Turnstile widget Cloudflare -> cf-turnstile-response  (browser headed, single-use, TTL 300 dtk)
[3] Captcha   gambar 5 karakter -> validate_captcha   (flag sesi sekali pakai)
[4] Submit    POST /makanansehat/pendaftaran/save     (hanya 10:00:00–11:00:00 WIB)
[5] Verifikasi GET /makanansehat/pendaftaran/riwayat  (baris baru = tiket didapat)
[6] QR        ambil data-id .qr-container di riwayat -> PNG/ASCII
```

Ketiganya independen: captcha tidak butuh Turnstile saat divalidasi, dan flag captcha
bertahan melewati `GET` halaman (uji ≥79 dtk). Karena itu token + captcha bisa
disiapkan sebelum 10:00, dan jalur kritis saat jendela buka hanya 1× `GET` + 1× `POST /save`.

Catatan teknis:
- **Turnstile** — token hanya keluar di browser headed yang men-scroll widget `.cf-turnstile`
  ke viewport (headless kosong). Token single-use, TTL ±300 dtk, dan tidak terikat proses:
  token dari browser bisa dipakai oleh request HTTP Python dengan sesi yang sama.
- **Captcha** — kode 5 karakter disimpan di sesi server; `validate_captcha` men-set flag
  `validated` sekali pakai yang dikonsumsi `/save`. Solver: ddddocr + fallback OpenCV,
  diverifikasi lewat oracle `validate_captcha` (loop sampai `status:"ok"`).
- **`tanggal`** — string opaque ±204 char, berubah tiap render; harus dikirim dari render
  yang sama dengan deteksi opsi enabled.
- **QR tiket** — di halaman `riwayat`, tiket terbaru punya
  `<div class="qr-container" data-id="...">` (payload dirender client-side oleh qrcodejs).
  Tool mengambil `data-id`, lalu menggambar QR sendiri dengan `segno` (PNG + ASCII half-block).
  PNG tiket (`$STATE/tickets/<YYYYMMDD>/<alias>.png`) berbentuk **kartu kupon** gaya
  kartu fisik UNDIP (referensi 708×481, dirender 2× menjadi 1416×974): bingkai hitam
  tipis, QR di kiri atas, kolom kanan berisi judul `Kupon Makanan Sehat`, nomor kupon
  biru bergaris bawah, tanggal ISO (`2026-12-30`) dengan ikon kalender, dan lokasi
  dengan ikon pin; di bawahnya disclaimer miring `*Harap membawa kupon ini dalam bentuk
  digital ataupun cetak` serta peringatan terakota tentang kupon pribadi. Font
  **Liberation Serif** (Regular/Bold/Italic, dibundel di `tools/fonts/`). QR di kartu
  tetap bisa dipindai (quiet zone + kontras). Payload QR bersifat pribadi (setara
  tiket) — tidak pernah ditulis ke log/JSON hasil. Modal QR TUI tetap menampilkan baris
  `No / Tanggal / Lokasi` di atas QR.
- **Timing** — pada 28 Des 2026 opsi enabled sudah tampil di render 09:59:59.046 WIB dan
  tiket berhasil didapat 10:00:02.682 WIB (1× `POST /save`, kuota masih 100).

---

## Mode batch: `accounts.json`

Batch = N sesi terisolasi (sesi, cookie, token, captcha, dan slot sendiri per akun).
Kuota per lokasi diperhitungkan; **1 akun = 1 tiket per tanggal**.

Lokasi selalu dipilih dari 4 opsi bernomor (bukan teks bebas):

| No | Lokasi |
|---|---|
| 1 | Pendopo FSM |
| 2 | Student Center |
| 3 | Imam Bardjo (`Auditorium Imam Bardjo, S.H.`) |
| 4 | SA-MWA (`Halaman Parkir Gedung SA-MWA`) |

File `$DIPSMBG_STATE_DIR/accounts.json` (mode 600), format list akun (atau
`{"accounts": [...]}`):

```json
[
  {
    "alias": "aku",
    "email": "email1@students.undip.ac.id",
    "password": "password-sso",
    "lokasi": 3,
    "fallback": [1, 2],
    "chat_id": "",
    "enabled": true
  },
  {
    "alias": "teman",
    "email": "email2@students.undip.ac.id",
    "password": "password-sso",
    "lokasi": 2,
    "chat_id": "123456789"
  }
]
```

Aturan:

- `alias` unik, huruf kecil/angka/`_`/`-`, maksimal 24 karakter (kosong = otomatis dari email).
- `lokasi` wajib angka 1–4 (string `"3"` atau nama lokasi juga dinormalisasi saat load).
- **Strict per akun**: war hanya memilih opsi lokasi yang diminta dan sedang `enabled`
  (kuota tersedia). Bila tidak ada, akun itu gagal — tidak diam-diam pindah lokasi.
- `fallback` opsional (list angka, mis. `[1, 2]`): urutan prioritas alternatif yang
  **diizinkan** dicoba bila lokasi utama penuh/disabled.
- `chat_id` opsional: kalau diisi dan `telegram.env`/`TELEGRAM_BOT_TOKEN` tersedia,
  PNG QR otomatis dikirim ke chat tersebut setelah tiket didapat.
- `enabled: false` membuat akun dilewati tanpa dihapus.

Bot Telegram (opsional):

```bash
cat > ~/.local/state/dipsmbg/telegram.env <<'EOF'
TELEGRAM_BOT_TOKEN=token-bot-telegram
EOF
chmod 600 ~/.local/state/dipsmbg/telegram.env
```

---

## Quick start

Semua perintah dari root repo. Waktu memakai **WIB** (`Asia/Jakarta`).

### 1. Login SSO → simpan sesi form (single akun CLI)

```bash
node tools/form_cookie.js
# sesi lama masih valid -> skip; kalau tidak -> login SSO penuh (SSO_EMAIL/SSO_PASSWORD dari env)
# opsional: --headed (lihat browser), --print-cookie (stdout, hati-hati log)
```

`makanansehat_war.py` / `makanansehat_live.py` punya `--auto-login` untuk memanggil login
otomatis. Untuk mode batch/TUI, login ulang per akun memakai `accounts/<alias>/` dan
dipicu otomatis saat sesi habis.

### 2. Cek halaman (dry-run, tanpa POST)

```bash
python3 tools/makanansehat_war.py --dry-run
python3 tools/makanansehat_tui.py --snapshot     # ringkasan sesi + opsi tiap akun (non-TUI)
python3 tools/makanansehat_batch.py --check-sessions
```

### 3. Ambil token Turnstile (headed, ~20–27 dtk/token)

```bash
node tools/turnstile_get.js --out ~/.local/state/dipsmbg/tokens_live.txt --timeout 50
```

Ambil beberapa token berurutan sebagai cadangan (token single-use, TTL ±300 dtk):

```bash
: > ~/.local/state/dipsmbg/tokens_live.txt
for i in 1 2 3 4; do
  node tools/turnstile_get.js --out /tmp/tok_$i.txt --timeout 50
done
# simpan yang terbaru dulu ke tokens_live.txt (1 token per baris)
```

Untuk batch, `turnstile_multi.js` mengambil token banyak akun sekaligus (satu browser
Chromium headed, satu context per akun dengan `storageState` masing-masing):

```bash
# jobs-file JSON (mode 600), token hanya ditulis ke file `out`, tidak pernah ke stdout
node tools/turnstile_multi.js --jobs-file /path/jobs.json --timeout 45 --concurrency 2
```

### 4. War live single akun (contoh 28 Des 2026)

```bash
export DIPSMBG_STATE_DIR="$HOME/.local/state/dipsmbg"

# pre-validasi captcha ~12 dtk sebelum 10:00, poll cepat mulai 4 dtk sebelum 10:00
python3 tools/makanansehat_live.py \
  --lokasi "Auditorium Imam Bardjo" \
  --tokens-file "$DIPSMBG_STATE_DIR/tokens_live.txt" \
  --prevalidate-at 09:59:48 --poll-from 09:59:56 \
  --deadline 10:03:00 --poll 0.06 --allow-token-gen
```

Runner akan:
1. pre-validasi captcha (loop `ddddocr` → `validate_captcha` sampai `{"status":"ok"}`),
2. poll `GET /makanansehat/pendaftaran` sampai opsi enabled cocok `--lokasi`,
3. `POST /save` multipart dengan field form + nilai `tanggal` opaque dari render terbaru
   + token Turnstile; cek `riwayat` (baris bertambah = sukses),
4. kalau gagal: render ulang, re-validasi captcha, pakai token cadangan berikutnya.

### 5. Batch headless (CLI)

```bash
python3 tools/makanansehat_batch.py --check-sessions
python3 tools/makanansehat_batch.py --target 10:00
python3 tools/makanansehat_batch.py --now          # langsung jalan (dalam jendela 10:00-11:00)
```

Opsi lain: `--accounts-file PATH` (default `$DIPSMBG_STATE_DIR/accounts.json`),
`--only alias1,alias2` (batasi akun tertentu), `--no-telegram`, `--no-auto-relogin`,
`--poll 0.12`, `--max-attempts 4`, `--out-dir DIR`.
Bila war lain untuk tanggal yang sama sedang berjalan (lock `locks/war-<YYYYMMDD>.lock`),
CLI berhenti dengan exit code 3 dan pesan pemegang lock — tidak ada `/save` ganda.
Tiap akun dijalankan di thread sendiri dan kegagalan satu akun tidak menghentikan akun lain.
Hasil ditulis ke `$STATE/results/batch_<tanggal>_<jam>.json` (tanpa password/cookie/token/payload QR).

### 6. TUI Textual (single & batch)

```bash
python3 tools/makanansehat_tui.py
python3 tools/makanansehat_tui.py --accounts-file ~/.local/state/dipsmbg/accounts.json
python3 tools/makanansehat_tui.py --no-monitor --monitor-interval 60
```

Jam target (default `10:00` WIB) diatur di dalam TUI lewat menu **Jam target war**
(format `HH:MM`), jadi tidak perlu flag CLI. `--target HH:MM` tetap tersedia sebagai
override opsional untuk scripting.

Alur TUI:

1. **Menu utama** (tampilan datar/minimal): status `target <HH:MM> WIB · N akun tersimpan`
   di atas menu, lalu `↑↓` pilih dan `Enter` — `1 Single account`, `2 Batch / banyak akun`,
   `3 Jam target war`, `4 FAQ / panduan`, `5 Keluar` (`q` juga keluar, `F1` buka FAQ).
   Semua layar memakai header satu baris dengan watermark `◆ DHANXXII` dan footer berisi
   tombol pintas. **FAQ / panduan** berisi ringkasan alur, jadwal engine, arti lokasi &
   fallback, tombol dashboard, lokasi file hasil, tips sebelum war, dan troubleshooting
   (bisa di-scroll, `Esc`/`q` kembali).
2. **Single**: isi alias, email SSO, password, pilih lokasi 1–4 (radio 2×2), fallback
   opsional, `chat_id` Telegram opsional → simpan → dashboard.
   **Batch**: tambah akun satu per satu lewat form, atau muat file JSON.
   Tabel akun menampilkan alias, email, lokasi, chat id; arahkan kursor ke baris lalu
   ubah lokasi via pilihan 1–4, hapus akun, atau muat ulang JSON. Satu tombol
   `▶ Mulai War` membawa semua akun ke dashboard.
3. **Dashboard**: saat dibuka langsung memeriksa sesi semua akun (loading state + spinner),
   lalu monitor berkala ±60 dtk. Sesi hijau `OK <umur>`; merah `HABIS` + alert + login ulang
   otomatis (bisa juga manual dengan `L`). Status per akun:
   `Sesi → Token → Captcha → Poll → Save → QR`.
4. Tekan **`S` / tombol ▶ MULAI WAR** (satu tombol) untuk menjalankan orkestrator:
   - preflight + checkpoint sesi (termasuk T-2 menit sebelum target),
   - generate token Turnstile per akun (`turnstile_multi.js`, headed) sekitar T-3m20,
   - pre-validasi captcha ~T-12 dtk, poll `GET` mulai ~T-4 dtk,
   - `POST /save` paralel per akun saat opsi lokasi enabled,
   - verifikasi `riwayat` → ambil QR → simpan PNG di `$STATE/tickets/<YYYYMMDD>/<alias>.png`
     → kirim Telegram bila `chat_id` dan bot token tersedia.
   Kegagalan tiap akun terisolasi; akun lain lanjut.
   Pengaman tambahan: preflight wajib bisa membaca riwayat (baseline), tiket dianggap sah
   hanya bila tanggalnya == tanggal target dan nomor/baris riwayat berubah; setelah
   `/save` timeout/5xx riwayat dicek dulu sebelum retry (tidak ada `/save` ganda);
   akun yang tidak memenuhi syarat ditandai `TIDAK` / `TIDAK ELIGIBLE` dan dilewati;
   lock per tanggal mencegah war ganda; poll memakai backoff eksponensial + jitter;
   deteksi `LIBUR`/`KUOTA HABIS` menunggu 3× poll berturut-turut (≥2 dtk) setelah
   jendela buka; token Turnstile >260 dtk dibuang; sesi >2,5 jam di-refresh sebelum
   token; gap waktu besar (suspend/loncat jam) menghentikan poll dengan error jelas.
5. **Log berwarna** di panel bawah (`[jam] [alias] [OK|WARN|ERR] pesan`), auto-scroll;
   error terakhir ditempel di baris merah di atas log; log juga ditulis ke
   `$STATE/results/tui_<YYYYMMDD>.log` (tanpa password/cookie/token/payload QR).
6. Setelah selesai: `q` atau `Enter` (di tabel) membuka QR ASCII; di modal QR:
   `s` / tombol **Simpan PNG** menyimpan ulang PNG, tombol **Kirim Telegram** mengirim QR.
   Di dashboard: `v` refresh riwayat akun terpilih, `r` cek sesi, `l` login ulang akun
   terpilih, `t` kirim Telegram, `Esc` kembali.

Binding dashboard: `S` Mulai · `R` Cek sesi · `L` Login ulang · `Q` QR · `V` Riwayat ·
`T` Telegram · `Esc` Kembali. Modal QR: `S` Simpan PNG · `Esc` Tutup.

Opsi CLI TUI: `--accounts-file`, `--no-telegram`, `--no-monitor`, `--monitor-interval`,
`--no-auto-relogin`, `--snapshot`, dan `--target HH:MM` (opsional; override jam target
yang diatur di menu TUI).

---

## Captcha 5 karakter

Captcha kustom di halaman form:

- `GET /makanansehat/pendaftaran/captcha_image?t=<ms>` → **JPEG 150×50**, **5 karakter
  alfanumerik** campuran huruf besar/kecil + angka, font/warna/background/noise acak.
- Kode disimpan di sesi server (`form_app_session`); setiap request gambar = kode baru.
- User mengetik 5 karakter → `POST .../ajax_/validate_captcha`
  (`captcha_input`, `ci_csrf_token:''`) → JSON `{"status":"ok","payload":{"validated":true}}`
  atau error `Captcha tidak cocok. / Captcha telah expired.`
- Perbandingan **case-insensitive**. Validasi tidak butuh Turnstile; sukses memasang
  flag `validated` di sesi yang **sekali pakai** (dikonsumsi saat `POST /save`).
- Solver di repo: `tools/captcha_solver.py` — ddddocr ~13 ms/gambar + fallback
  preprocessing OpenCV; akurasi per-tebakan belum 100%, jadi runner memakai
  **oracle loop** (gambar baru → tebak → `validate_captcha` → ulangi sampai ok;
  rata-rata 1–2 percobaan, ~0.2–0.45 dtk).

Catatan: `--captcha-mode ocr` di CLI single memakai Tesseract (best-effort, belum
terkalibrasi); solver yang teruji live adalah `tools/captcha_solver.py` (ddddocr) dan
dipakai juga oleh orkestrator batch/TUI.

---

## Catatan

- Token Turnstile hanya keluar di browser **headed** dengan widget `.cf-turnstile`
  ter-scroll ke viewport; headless tidak dapat token. Token single-use, TTL ±300 dtk.
- Waktu `tanggal` adalah string opaque ±204 char yang berubah tiap render; selalu
  ambil dari render terakhir yang sama dengan deteksi opsi.
- Opsi tanggal/lokasi muncul saat jendela pendaftaran buka (10:00–11:00 WIB; saat uji
  28 Des opsi sudah tampil di render 09:59:59.046).
- Sesi `form_app_session` diduga TTL ±2 jam; TUI memantau umur sesi + menampilkan WARN
  bila tua dan relogin otomatis saat terdeteksi habis. Tidak ada keep-alive paksa.
- Jangan commit/`bagikan` isi state dir: `creds.env`, `state_form.json`,
  `cookie_line.txt`, `tokens_live.txt`, `accounts.json`, `accounts/`, `tickets/`,
  `telegram.env`, `results/` berisi sesi/PII/tiket.

## Lisensi

MIT — lihat [`LICENSE`](LICENSE).

## Tes

```bash
python3 -m unittest discover -s tests -v
```

Unit test tanpa jaringan/kredensial: `next_war_target`, `parse_page` (termasuk akun
tidak eligible), `pick_option`, `diagnose_options`, verifikasi tiket anti-false-positive,
skenario `/save` timeout → cek riwayat sebelum retry, dan lock war per tanggal.
