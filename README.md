# dipsmbg

Toolkit otomasi pendaftaran **Makanan Sehat (Food Truck) UNDIP** di
`https://form.undip.ac.id/makanansehat/pendaftaran`.

Isi ringkas:

- login SSO UNDIP → sesi `form_app_session` via Playwright/Chromium headed,
- token **Cloudflare Turnstile** (browser headed, single & multi akun),
- solver **captcha 5 karakter** ddddocr + fallback OpenCV dengan oracle server,
- engine war: poll opsi tanggal/lokasi, `POST /save` di jendela 10:00–11:00 WIB,
- **TUI Textual** single/batch: kelola akun, monitor sesi + relogin otomatis, satu tombol
  war sampai QR tiket siap, kirim Telegram,
- **kartu kupon QR** PNG (Liberation Serif, 1416×974) + QR ASCII.

Semua state sensitif (kredensial, cookie, token, hasil, tiket/QR) ada di luar repo:
`~/.local/state/dipsmbg` (override `DIPSMBG_STATE_DIR`).

---

## Struktur repo

```text
dipsmbg/
├── tools/
│   ├── paths.py                 # resolusi state dir default
│   ├── accounts.py              # model akun + accounts.json + lokasi 1-4
│   ├── sessions.py              # cek sesi, login ulang, token Turnstile
│   ├── browser_env.js           # resolver tunggal Playwright + Chromium (dipakai semua JS)
│   ├── form_cookie.js           # login SSO -> form_app_session
│   ├── turnstile_get.js         # token Turnstile single akun
│   ├── turnstile_multi.js       # token Turnstile banyak akun (1 browser, context per akun)
│   ├── captcha_solver.py        # solver captcha ddddocr + fallback OpenCV
│   ├── makanansehat_war.py      # core client + CLI dasar (dry-run/execute)
│   ├── makanansehat_live.py     # fast runner: prevalidasi captcha -> poll -> /save
│   ├── makanansehat_batch.py    # orkestrator batch (CLI + engine TUI)
│   ├── makanansehat_tui.py      # TUI Textual (single/batch) + --snapshot
│   ├── qr_utils.py              # parse tiket + render kartu kupon PNG/ASCII
│   ├── fonts/                   # Liberation Serif (Regular/Bold/Italic) + lisensi
│   ├── telegram_sender.py       # kirim PNG QR ke Telegram (opsional)
│   ├── warlock.py               # lock eksklusif war per tanggal (flock)
│   ├── try_save.py              # uji terkontrol POST /save (default dry-run)
│   └── check_env.py             # doctor environment + --fix opsional
├── tests/test_war.py            # unit test inti (tanpa jaringan/kredensial)
├── requirements.txt · package.json · LICENSE · README.md
```

---

## Instalasi

Kebutuhan: **Python 3.10+** (`requests`, `beautifulsoup4`, `ddddocr`, `textual`, `segno`,
`pillow`), **Node.js 18+** + `playwright`, **Chromium** (Playwright atau `CHROME_BIN`),
dan **display X11/Wayland** untuk browser headed (di WSL pakai WSLg, mis. `DISPLAY=:0`).

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
npm install                              # playwright
npx playwright install chromium          # bila Chromium belum ada
```

Env opsional: `CHROME_BIN=/path/ke/chrome`, `PLAYWRIGHT_MODULE=/path/ke/playwright`,
`PYLIBS_DIR=/path/ke/site-packages` (dependensi Python di lokasi terpisah).

### Cek environment (`check_env.py`)

Read-only secara default — menampilkan `OK / WARN / FAIL` + path/versi + perintah perbaikan,
exit 1 bila ada blocker:

```bash
python3 tools/check_env.py              # cek lokal
python3 tools/check_env.py --online     # + TLS form.undip.ac.id
python3 tools/check_env.py --json       # output JSON
python3 tools/check_env.py --fix        # pasang pip/npm/chromium yang kurang
```

Yang dicek: versi Python/Node, paket `requirements.txt`, `cv2`/`numpy`, font kartu, skrip JS,
resolusi Playwright + Chromium (lewat `browser_env.js`), display headed, state dir +
`accounts.json`, dan tesseract (opsional). `--fix` tidak menjalankan `sudo`; paket sistem
(`tesseract`, `playwright install-deps`) hanya disarankan sebagai perintah.

---

## State dir

Default `~/.local/state/dipsmbg` (atau `$XDG_STATE_HOME/dipsmbg`), override `DIPSMBG_STATE_DIR`.
File sensitif mode 600, direktori 700:

| Path | Isi |
|---|---|
| `creds.env` | `SSO_EMAIL=...`, `SSO_PASSWORD=...` (single CLI) |
| `state_form.json`, `cookie_line.txt` | sesi single akun |
| `tokens_live.txt` | token Turnstile, satu per baris |
| `accounts.json` | daftar akun batch |
| `accounts/<alias>/` | sesi terisolasi per akun |
| `tickets/<YYYYMMDD>/<alias>.png` | kartu kupon QR hasil war |
| `telegram.env` | `TELEGRAM_BOT_TOKEN=...` (opsional) |
| `locks/war-<YYYYMMDD>.lock` | lock eksklusif war per tanggal |
| `results/` | JSON hasil, HTML, `tui_<YYYYMMDD>.log` (tanpa rahasia/payload QR) |

---

## Alur pendaftaran

```text
[1] Sesi      login SSO -> form_app_session            (form_cookie.js)
[2] Turnstile widget Cloudflare -> cf-turnstile-response (headed, single-use, TTL ~300 dtk)
[3] Captcha   5 karakter -> validate_captcha            (flag sesi sekali pakai)
[4] Submit    POST /makanansehat/pendaftaran/save       (10:00–11:00 WIB)
[5] Verifikasi GET .../riwayat                          (baris baru = tiket)
[6] QR        .qr-container[data-id] -> kartu kupon PNG/ASCII
```

Ketiga gerbang independen: token Turnstile dan captcha bisa disiapkan sebelum 10:00,
jadi saat jendela buka jalur kritis hanya 1× `GET` + 1× `POST /save`.

Catatan teknis:

- **Turnstile** — token hanya keluar di browser headed yang men-scroll `.cf-turnstile`
  ke viewport; single-use, TTL ±300 dtk, bisa dipakai request HTTP Python dengan sesi sama.
- **Captcha** — JPEG 150×50, 5 karakter alfanumerik case-insensitive; setiap gambar = kode
  baru di sesi; `validate_captcha` sukses memasang flag `validated` sekali pakai.
  Solver: ddddocr (~13 ms) + fallback OpenCV, diverifikasi oracle loop sampai `status:"ok"`.
- **`tanggal`** — string opaque ±204 char yang berubah tiap render; harus dari render yang
  sama dengan deteksi opsi enabled.
- **QR tiket** — `data-id` di `.qr-container` digambar ulang dengan `segno`. PNG berupa
  **kartu kupon** (referensi 708×481, render 2× = 1416×974): bingkai hitam, QR kiri atas
  427×427 diskalakan integer (tanpa interpolasi), kolom kanan berisi judul
  `Kupon Makanan Sehat`, nomor kupon biru bergaris bawah, tanggal ISO + ikon kalender,
  lokasi + ikon pin, disclaimer miring, dan peringatan terakota. Font **Liberation Serif**
  di `tools/fonts/`. Payload QR tidak pernah ditulis ke log/JSON hasil.
- **Timing** — 28 Des 2026 opsi enabled tampil 09:59:59.046 WIB, tiket didapat
  10:00:02.682 WIB (1× `/save`).

---

## Batch & `accounts.json`

Batch = N sesi terisolasi; **1 akun = 1 tiket per tanggal**. Lokasi selalu bernomor:

| No | Lokasi |
|---|---|
| 1 | Pendopo FSM |
| 2 | Student Center |
| 3 | Imam Bardjo (`Auditorium Imam Bardjo, S.H.`) — default |
| 4 | SA-MWA (`Halaman Parkir Gedung SA-MWA`) |

`$DIPSMBG_STATE_DIR/accounts.json` (mode 600), list akun atau `{"accounts": [...]}`:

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
  }
]
```

- `alias` unik (huruf kecil/angka/`_`/`-`, ≤24).
- `lokasi` wajib 1–4; **strict**: hanya opsi yang diminta dan enabled yang dipilih, tidak
  pindah diam-diam. `fallback` opsional = urutan alternatif yang boleh dicoba.
- `chat_id` + `telegram.env` → PNG QR dikirim otomatis setelah tiket didapat.
- `enabled: false` → akun dilewati.
- `telegram.env`: `TELEGRAM_BOT_TOKEN=...` (mode 600).

---

## Quick start

Semua dari root repo; waktu memakai **WIB**.

**Login SSO (single):**

```bash
node tools/form_cookie.js
# sesi lama valid -> skip; opsi: --headed, --print-cookie
```

**Cek halaman (dry-run, tanpa POST):**

```bash
python3 tools/makanansehat_war.py --dry-run
python3 tools/makanansehat_tui.py --snapshot
python3 tools/makanansehat_batch.py --check-sessions
```

**Token Turnstile (headed):**

```bash
node tools/turnstile_get.js --out ~/.local/state/dipsmbg/tokens_live.txt --timeout 50
node tools/turnstile_multi.js --jobs-file /path/jobs.json --timeout 45 --concurrency 2
```

Token single-use TTL ±300 dtk — ambil beberapa cadangan kalau perlu.

**War single akun:**

```bash
python3 tools/makanansehat_live.py \
  --lokasi "Auditorium Imam Bardjo" \
  --tokens-file "$DIPSMBG_STATE_DIR/tokens_live.txt" \
  --prevalidate-at 09:59:48 --poll-from 09:59:56 \
  --deadline 10:03:00 --poll 0.06 --allow-token-gen
```

Runner: prevalidasi captcha → poll `GET` sampai opsi cocok → `POST /save` (field form +
`tanggal` opaque + token Turnstile) → verifikasi riwayat; gagal → render ulang, revalidasi
captcha, token cadangan berikutnya.

**Batch headless:**

```bash
python3 tools/makanansehat_batch.py --target 10:00
python3 tools/makanansehat_batch.py --now        # langsung jalan (dalam jendela)
```

Opsi: `--accounts-file PATH`, `--only a,b`, `--no-telegram`, `--no-auto-relogin`,
`--poll 0.12`, `--max-attempts 4`, `--out-dir DIR`. Lock per tanggal mencegah `/save` ganda
(exit 3 bila war lain memegang lock). Hasil ke `$STATE/results/batch_<tanggal>_<jam>.json`.

**TUI Textual:**

```bash
python3 tools/makanansehat_tui.py
python3 tools/makanansehat_tui.py --accounts-file ~/.local/state/dipsmbg/accounts.json
python3 tools/makanansehat_tui.py --no-monitor --monitor-interval 60
```

Opsi: `--accounts-file`, `--no-telegram`, `--no-monitor`, `--monitor-interval`,
`--no-auto-relogin`, `--snapshot`, `--target HH:MM` (override; jam target normal diatur
dari menu TUI).

Alur TUI:

1. **Menu**: status `target <HH:MM> WIB · N akun`, `↑↓` + `Enter` — Single, Batch, Jam target,
   FAQ, Keluar (`q`, `F1` FAQ). Header watermark `◆ DHANXXII`.
2. **Single/Batch**: isi akun (alias, email, password, lokasi 1–4, fallback, chat_id) atau
   muat JSON; satu tombol `▶ Mulai War` ke dashboard.
3. **Dashboard**: cek sesi awal + monitor ±60 dtk; status per akun
   `Sesi → Token → Captcha → Poll → Save → QR`; relogin otomatis saat `HABIS`.
4. **`S` / ▶ MULAI WAR**: preflight → token Turnstile (~T-3m20) → prevalidasi captcha
   (~T-12 dtk) → poll `GET` (~T-4 dtk) → `/save` paralel → verifikasi riwayat → PNG kartu
   kupon → Telegram bila diatur. Kegagalan per akun terisolasi.
   Pengaman: preflight baseline riwayat, tiket sah bila tanggal cocok + nomor berubah,
   cek riwayat sebelum retry (tanpa `/save` ganda), akun tidak eligible dilewati, deteksi
   `LIBUR`/`KUOTA HABIS` setelah 3 poll (≥2 dtk), token >260 dtk dibuang, sesi >2,5 jam
   di-refresh, loncat jam besar menghentikan poll.
5. **Log**: berwarna, auto-scroll, error terakhir di baris merah, juga ke
   `$STATE/results/tui_<YYYYMMDD>.log`.
6. **Hasil**: `q`/`Enter` buka QR ASCII; modal `s`/Simpan PNG, Kirim Telegram. Dashboard:
   `x` batalkan war · `v` riwayat · `r` cek sesi · `l` relogin · `t` Telegram · `Esc` kembali.
   Menekan `S` setelah semua akun punya tiket hari ini tidak menjadwalkan ulang; bila jendela
   hari ini lewat dan tiket belum lengkap, war dijadwalkan untuk hari berikutnya dengan notif
   (bisa dibatalkan via `x`).

---

## Tes

```bash
python3 -m unittest discover -s tests -v
```

Unit test tanpa jaringan/kredensial: `next_war_target`, `parse_page`, `pick_option`,
`diagnose_options`, verifikasi tiket anti-false-positive, `/save` timeout → cek riwayat
sebelum retry, lock war per tanggal, dan `TestQrCard`.

## Lisensi

MIT — lihat [`LICENSE`](LICENSE).

Catatan riset/analisis lengkap disimpan sebagai arsip lokal, tidak dipublikasikan.
Jangan pernah commit isi state dir (sesi, kredensial, token, tiket/QR).
