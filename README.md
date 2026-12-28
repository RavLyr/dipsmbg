# dipsmbg

Toolkit otomasi pendaftaran **Makanan Sehat (Food Truck) UNDIP** di
`https://form.undip.ac.id/makanansehat/pendaftaran`.

Repo ini berisi kumpulan tool yang bisa dipakai ulang untuk:

- login SSO UNDIP → `form.undip.ac.id` → sesi `form_app_session` (Playwright/Chromium),
- mengambil token **Cloudflare Turnstile** lewat browser headed,
- menyelesaikan **captcha gambar 5 karakter** dengan ddddocr + oracle server,
- memantau opsi tanggal/lokasi dan mengirim `POST /save` saat jendela 10:00–11:00 WIB,
- TUI interaktif untuk pemakaian manual dan CLI untuk scripting/terjadwal.

Semua state sensitif (kredensial, cookie, token, hasil mentah) disimpan di **luar repo**,
pada state dir `~/.local/state/dipsmbg` (bisa dioverride lewat `DIPSMBG_STATE_DIR`).

---

## Struktur repo

```text
dipsmbg/
├── tools/
│   ├── paths.py                 # resolusi state dir default
│   ├── form_cookie.js           # login SSO -> form_app_session (state + cookie line)
│   ├── turnstile_get.js         # ambil token Turnstile via Chromium headed
│   ├── captcha_solver.py        # solver captcha ddddocr + fallback OpenCV
│   ├── makanansehat_war.py      # core client + CLI dasar (dry-run/execute)
│   ├── makanansehat_live.py     # fast runner: pre-validasi captcha -> poll -> /save
│   ├── makanansehat_tui.py      # TUI interaktif (curses) + --snapshot
│   └── try_save.py              # uji terkontrol POST /save (default dry-run)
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

- **Python 3.10+** — `requests`, `beautifulsoup4`, `ddddocr` (menarik onnxruntime + OpenCV headless)
- **Node.js 18+** — `playwright` (untuk `form_cookie.js` & `turnstile_get.js`)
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

---

## State dir & kredensial

Default: `~/.local/state/dipsmbg` (atau `$XDG_STATE_HOME/dipsmbg`), override dengan:

```bash
export DIPSMBG_STATE_DIR="$HOME/.local/state/dipsmbg"
```

Isi yang dibuat tool:

| File | Isi | Mode |
|---|---|---|
| `creds.env` | `SSO_EMAIL=...`, `SSO_PASSWORD=...` (dibuat manual) | 600 |
| `state_form.json` | storageState Playwright (sesi SSO/form) | 600 |
| `cookie_line.txt` | satu baris cookie `form_app_session=...; TS...=...` | 600 |
| `tokens_live.txt` | token Turnstile, satu per baris | 600 |
| `results/` | HTML mentah / JSON hasil / gambar captcha | 700/600 |

Siapkan kredensial sekali (jangan pernah commit):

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
- **Timing** — pada 28 Des 2026 opsi enabled sudah tampil di render 09:59:59.046 WIB dan
  tiket berhasil didapat 10:00:02.682 WIB (1× `POST /save`, kuota masih 100).

---

## Quick start

Semua perintah dari root repo. Waktu memakai **WIB** (`Asia/Jakarta`).

### 1. Login SSO → simpan sesi form

```bash
node tools/form_cookie.js
# sesi lama masih valid -> skip; kalau tidak -> login SSO penuh (SSO_EMAIL/SSO_PASSWORD dari env)
# opsional: --headed (lihat browser), --print-cookie (stdout, hati-hati log)
```

Atau biar Python yang memanggil login otomatis: pakai `--auto-login` pada
`makanansehat_war.py` / `makanansehat_tui.py` / `makanansehat_live.py`.

### 2. Cek halaman (dry-run, tanpa POST)

```bash
python3 tools/makanansehat_war.py --dry-run
python3 tools/makanansehat_tui.py --snapshot     # ringkasan opsi + riwayat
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

### 4. War live (contoh 28 Des 2026)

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

### 5. TUI manual

```bash
python3 tools/makanansehat_tui.py --auto-login
# auto-war:
python3 tools/makanansehat_tui.py --auto-login --auto-war \
  --lokasi "Auditorium Imam Bardjo" \
  --turnstile-token-file "$DIPSMBG_STATE_DIR/tokens_live.txt"
```

Tombol: `↑/↓` pilih opsi, `Enter`/`s` submit (konfirmasi), `w` toggle auto-war,
`r` refresh, `v` cek riwayat, `L` login ulang, `o` buka gambar captcha, `q` keluar.
TUI memakai sesi & helper yang sama dengan CLI; opsi dicocokkan ulang lewat
`(tanggal, lokasi)` karena nilai `tanggal` berubah tiap render.

---

## Jadi apa isi "suruh masukin huruf-huruf"?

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

Catatan: `--captcha-mode ocr` di CLI/TUI memakai Tesseract (best-effort, belum terkalibrasi);
solver yang teruji live adalah `tools/captcha_solver.py` (ddddocr) di `tools/makanansehat_live.py`.

---

## Catatan

- Token Turnstile hanya keluar di browser **headed** dengan widget `.cf-turnstile`
  ter-scroll ke viewport; headless tidak dapat token. Token single-use, TTL ±300 dtk.
- Waktu `tanggal` adalah string opaque ±204 char yang berubah tiap render; selalu
  ambil dari render terakhir yang sama dengan deteksi opsi.
- Opsi tanggal/lokasi muncul saat jendela pendaftaran buka (10:00–11:00 WIB; saat uji
  28 Des opsi sudah tampil di render 09:59:59.046).
- Jangan commit/`bagikan` isi state dir: `creds.env`, `state_form.json`,
  `cookie_line.txt`, `tokens_live.txt`, `results/` berisi sesi/PII.

## Lisensi

MIT — lihat [`LICENSE`](LICENSE).
