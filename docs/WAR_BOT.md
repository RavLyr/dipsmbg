# Bot War Makanan Sehat — `makanansehat_war.py` + `makanansehat_tui.py` + `form_cookie.js`

**Tanggal:** 24 Desember 2026 (WIB), diperbarui 28 Desember 2026 · **Status:** teruji live — tiket berhasil didapat 28 Des 2026 10:00:02 WIB lewat [`makanansehat_live.py`](../tools/makanansehat_live.py) (lihat [HASIL_WAR_20261228.md](HASIL_WAR_20261228.md)). Dokumen ini mendokumentasikan CLI/TUI dasar.

Skrip:
- [`tools/form_cookie.js`](../tools/form_cookie.js) — login otomatis SSO UNDIP → `form.undip.ac.id` → `form_app_session`. Tanpa salin cookie manual.
- [`tools/makanansehat_war.py`](../tools/makanansehat_war.py) — bot war CLI: sesi otomatis → poll `GET /makanansehat/pendaftaran` → pilih lokasi → captcha → `validate_captcha` → `POST /save` multipart + `cf-turnstile-response` → cek `riwayat`.
- [`tools/makanansehat_tui.py`](../tools/makanansehat_tui.py) — TUI interaktif (curses): daftar opsi live, auto-war, token Turnstile manual/solver, captcha (gambar dibuka via `xdg-open` + saran OCR), verifikasi riwayat.

---

## 1. Alur

```text
[1] Sesi form_app_session
    ├─ --auto-login  -> node form_cookie.js (SSO -> Microsoft -> /sso/auth form)  [otomatis]
    └─ atau --cookie / FORM_COOKIE / --cookie-file / --state (storageState)
[2] Poll GET /makanansehat/pendaftaran (interval 0.35 dtk) sampai ada <option name="tanggal"> enabled
    └─ opsi baru terbit 10:00 WIB; 4 lokasi per hari; nilai `tanggal` opaque ±204 char per render
[3] Pilih opsi: --lokasi "Student Center" (urutan = prioritas) atau enabled pertama
[4] Token Turnstile (single-use, TTL 300 dtk):
    ├─ --turnstile-token / --turnstile-token-file   (sekali pakai)
    ├─ --turnstile-cmd "perintah"                   (stdout = token, dipanggil tiap percobaan)
    └─ --turnstile-api                              (2captcha TurnstileTaskProxyless)
[5] Render ulang GET halaman (ambil fields + tanggal opaque + captcha_image?t= dari render yang sama)
[6] Captcha kustom 5 karakter:
    ├─ --captcha-mode prompt   (gambar disimpan -> ketik manual; akurat)
    ├─ --captcha-mode ocr      (tesseract + preprocessing; best-effort, belum terkalibrasi)
    └─ --captcha-mode api      (2captcha method=base64; butuh TWO_CAPTCHA_KEY)
    -> POST ajax_/validate_captcha {captcha_input, ci_csrf_token:''} -> {"status":"ok"}
[7] POST /makanansehat/pendaftaran/save (multipart: fields + tanggal + cf-turnstile-response)
    -> 303 -> halaman /makanansehat/pendaftaran -> pesan toastr
[8] Verifikasi: GET /makanansehat/pendaftaran/riwayat; jumlah baris tbody > baseline = SUKSES
```

Urutan penting:
- `validate_captcha` **tidak** butuh Turnstile, tetapi flag captcha di sesi **sekali pakai** oleh `/save`.
- Token Turnstile TTL 300 detik + single-use. Karena itu alur skrip: token dulu → render ulang → captcha → `validate` → `/save` segera (semua < 1 menit).
- Jika `/save` gagal (captcha salah/token invalid), percobaan berikutnya butuh captcha baru; token statis hanya bisa satu kali kirim.

---

## 2. Pemakaian

State dir default `~/.local/state/dipsmbg` (override dengan `export DIPSMBG_STATE_DIR=...`).
Semua file sensitif (creds, cookie, state, token, hasil) berada di luar repo.

```bash
# 0) Kredensial akun uji (di luar repo, mode 600)
source "$DIPSMBG_STATE_DIR/creds.env"   # default ~/.local/state/dipsmbg/creds.env

# 1) Dry-run (default; tanpa POST) — login otomatis + tampilkan opsi tanggal
python3 tools/makanansehat_war.py --auto-login --dry-run

# 2) War saat jendela 10:00-11:00 WIB (jalankan sebelum 10:00; poll sampai slot enabled muncul)
python3 tools/makanansehat_war.py --auto-login --execute \
  --lokasi "Student Center" --lokasi "Auditorium Imam Bardjo" \
  --captcha-mode prompt \
  --turnstile-token-file $DIPSMBG_STATE_DIR/turnstile.txt \
  --deadline-minutes 65 --attempts 8

# 3) Alternatif token Turnstile dari solver eksternal per percobaan
python3 .../makanansehat_war.py --auto-login --execute \
  --captcha-mode prompt --turnstile-cmd 'bash ~/bin/turnstile_token.sh'

# 4) Alternatif 2captcha (image captcha + Turnstile)
export TWO_CAPTCHA_KEY=...
python3 .../makanansehat_war.py --auto-login --execute \
  --captcha-mode api --turnstile-api
```

Opsi penting:
- `--dry-run` (default) / `--execute` — `--execute` satu-satunya yang mengirim POST `validate_captcha` & `/save`.
- `--auto-login` — jalankan `form_cookie.js` bila cookie belum ada/kedaluwarsa (juga saat sesi habis di tengah jalan).
- `--lokasi PREF` (boleh berulang) — substring case-insensitive; urutan = prioritas; tanpa ini → enabled pertama.
- `--state PATH` default `$DIPSMBG_STATE_DIR/state_form.json`; `--cookie-file PATH` default `$DIPSMBG_STATE_DIR/cookie_line.txt`; `--creds-file` default `$DIPSMBG_STATE_DIR/creds.env`.
- `--poll 0.35`, `--deadline-minutes 65`, `--attempts 8`.
- `--out-dir` default `$DIPSMBG_STATE_DIR/results` (raw HTML + meta; mode 700/600; di luar repo).

`form_cookie.js` bisa dipakai berdiri sendiri:

```bash
node tools/form_cookie.js \
  [--out $DIPSMBG_STATE_DIR/state_form.json] \
  [--cookie-file $DIPSMBG_STATE_DIR/cookie_line.txt] [--headed]
```

Perilaku: kalau state lama masih valid → skip login; kalau tidak → login SSO penuh (`#identity` → Microsoft email/password/consent → `https://form.undip.ac.id/sso/auth?t=...`) → simpan `state_form.json` + baris cookie `form_app_session=...; TS015dbc23=...`. Tidak mencetak kredensial/cookie (kecuali `--print-cookie`).

---

## 2b. TUI interaktif — `makanansehat_tui.py`

Untuk dipakai manual di terminal (sedangkan `makanansehat_war.py` tetap untuk scripting/terjadwal). TUI memakai sesi & helper yang sama dengan CLI.

```bash
source "$DIPSMBG_STATE_DIR/creds.env"   # default ~/.local/state/dipsmbg/creds.env

# start biasa (poll halaman tiap 1 dtk; pilih opsi dengan panah; Enter = submit)
python3 tools/makanansehat_tui.py --auto-login

# auto-war: begitu ada opsi enabled yang cocok --lokasi, langsung jalankan alur submit
python3 tools/makanansehat_tui.py --auto-login --auto-war \
  --lokasi "Student Center" --lokasi "Auditorium Imam Bardjo" \
  --turnstile-token-file $DIPSMBG_STATE_DIR/turnstile.txt

# full otomatis (2captcha image + Turnstile)
export TWO_CAPTCHA_KEY=...
python3 tools/makanansehat_tui.py --auto-login --auto-war \
  --captcha-mode api --turnstile-api

# snapshot tanpa TUI (untuk scripting/verifikasi)
python3 tools/makanansehat_tui.py --snapshot
```

Tombol:

| Tombol | Fungsi |
|---|---|
| `↑`/`↓` atau `j`/`k`, PgUp/PgDn, `g`/`G` | pindah opsi tanggal/lokasi |
| `Enter` / `s` | submit opsi terpilih ke `/save` (dialog konfirmasi `y`/`n`; opsi disabled minta konfirmasi khusus) |
| `w` | toggle **auto-war** (sekali jalan: begitu ada opsi enabled yang cocok `--lokasi`, alur submit langsung dimulai; nonaktif setelah percobaan) |
| `r` | refresh halaman sekarang |
| `v` | cek ulang jumlah baris `riwayat` |
| `L` | login ulang SSO via `form_cookie.js` (sesi baru) |
| `o` | buka ulang gambar captcha terakhir (`xdg-open`) |
| `q` | keluar |

Alur satu percobaan submit di TUI:

1. Token Turnstile diambil berurutan: `--turnstile-token` → `--turnstile-token-file` (dibaca ulang; ditolak kalau sama dengan token yang sudah terpakai) → `--turnstile-cmd` → `--turnstile-api`; kalau tidak ada sumber, TUI meminta tempel manual (boleh kosong = lanjut tanpa token; token di-mask dan tidak pernah masuk log).
2. Render ulang `GET /makanansehat/pendaftaran`; opsi dicocokkan ulang lewat **(tanggal, lokasi)** — nilai `tanggal` opaque berubah tiap render dan nilai dari render terbaru yang dikirim ke `/save`.
3. `captcha_image` diambil → disimpan `captcha_terakhir.jpg` (mode 600) → otomatis dibuka via `xdg-open` (matikan dengan `--no-open`) → OCR dihitung sebagai **saran default** Enter; kode diketik/diedit manual (`--captcha-mode prompt`), langsung OCR (`ocr`), atau 2captcha (`api`).
4. `POST ajax_/validate_captcha` → `POST /save` multipart (`cf-turnstile-response` ikut) → toastr server ditampilkan di log → cek `riwayat`; naik = `SUKSES`.

Opsi TUI penting:
- `--auto-sec 1.0` interval auto-refresh halaman (0 = manual `r`; default 1.0 dtk; saat auto-war ON dan `--auto-sec 0`, poll efektif 0.6 dtk).
- `--auto-war` + `--lokasi PREF` (berulang, urutan prioritas) — target auto-war; tanpa `--lokasi` = enabled pertama.
- `--captcha-mode prompt|ocr|api`, `--turnstile-*` sama seperti CLI.
- `--state`, `--cookie-file`, `--creds-file`, `--auto-login`, `--out-dir`, `--snapshot`, `--no-open`.

Tampilan: baris status (jumlah opsi/enabled/riwayat/fetch/poll, war ON/off, sesi OK/HABIS), panel kiri daftar opsi (`EN`/`DIS`, tanggal singkat, lokasi, sisa kuota, tanda `lewat`), panel kanan detail opsi terpilih + status sesi + sumber token + pesan server terakhir, panel log 4 baris, baris help.

---

## 3. Hal yang tidak dicetak / keamanan artefak

- Log hanya: waktu, status HTTP, path, jumlah field, label opsi (tanggal/lokasi/kuota), pesan toastr server, jumlah baris riwayat. **Tidak** mencetak nama/NIM/telepon, cookie, maupun nilai `tanggal` opaque.
- HTML respons `/save` dan state Playwright berisi PII → disimpan di `$DIPSMBG_STATE_DIR/` (mode 600) dan **jangan** di-commit/dibagikan.
- `form_cookie.js` menulis cookie line mode 0600.

---

## 4. Hasil uji 24 Des 2026 (11:08–11:10 WIB)

| Uji | Hasil |
|---|---|
| `node form_cookie.js` (state belum ada → login SSO penuh) | **Sukses**; cookie form tersimpan (`TS015dbc23, form_app_session`), state + cookie line mode 600 |
| `makanansehat_war.py --dry-run` (pakai cookie baru) | **Sukses**; `form OK`, field=7, 12 opsi tanggal, **enabled=0** (semua 21–23 Des `sudah lewat jadwal`) |
| `--auto-login --dry-run` dari kondisi cookie tidak ada | **Sukses**; login otomatis ±51 dtk → cookie → GET halaman |
| `--execute --deadline-minutes 0.05` (3 dtk) | Riwayat awal 0 baris → poll 3 dtk → `timeout menunggu slot enabled` (exit 2); **tanpa POST** |
| `POST /save` sukses end-to-end | **Belum teruji**: tidak ada slot enabled; token Turnstile valid belum pernah didapat |
| Mode `--captcha-mode api` / `--turnstile-api` | **Belum teruji**: butuh `TWO_CAPTCHA_KEY` |
| Mode `--captcha-mode ocr` | Belum terkalibrasi; Tesseract mentah pada sampel lama belum konsisten (mode `prompt` disarankan sampai ada model/proses lebih baik) |

Catatan pengamatan: halaman 11:08 WIB tetap hanya memuat opsi 21–23 Des (12 opsi); tidak ada opsi 24 Des atau berikutnya. Ini konsisten dengan dugaan jadwal belum diterbitkan (cuti); opsi baru semestinya muncul pukul 10:00:00 di hari kerja saat jadwal aktif.

### Uji TUI `makanansehat_tui.py` (24 Des 2026, 11:23–11:27 WIB)

| Uji | Hasil |
|---|---|
| `--snapshot` live | **Sukses**: form field=7, opsi=12, enabled=0, riwayat=0, fetch 303 ms |
| `--auto-login --snapshot` dengan cookie stale (sesi palsu) | **Sukses**: `SessionExpired` → login ulang via `form_cookie.js` ±60 dtk → cookie baru mode 600 → snapshot OK |
| Smoke test pty 36×112 (`j/v/g`, toggle `w`, `Enter` → dialog konfirmasi `y` → prompt token → `Esc`) | **Sukses**: layar render, dialog & prompt muncul, `Esc` → `dibatalkan sebelum kirim` (tanpa POST), `q` exit 0, tanpa traceback |
| Simulasi `do_attempt` (client palsu, dua render beda nilai opaque) | **Sukses**: opsi dicocokkan via (tanggal, lokasi), `tanggal` dari render baru yang dikirim; `validate` → `save` → riwayat 0→1 = SUKSES |
| `POST /save` nyata lewat TUI | **Belum teruji** (enabled=0; token Turnstile valid belum ada) — sama seperti batasan CLI |

---

## 5. Uji sukses live (28 Des 2026)

Jalur `/save` sukses end-to-end sudah terbukti pada 28 Des 2026 pukul 10:00:02 WIB:
satu tiket **Auditorium Imam Bardjo, S.H.** didapat lewat [`makanansehat_live.py`](../tools/makanansehat_live.py)
(captcha ddddocr + oracle `validate_captcha` pre-validasi, token Turnstile hasil
`tools/turnstile_get.js`, poll 0.06 dtk). Kronologi lengkap + pelajaran timing ada di
[HASIL_WAR_20261228.md](HASIL_WAR_20261228.md).

Yang masih belum teruji: mode `--captcha-mode api`/`--turnstile-api` (butuh
`TWO_CAPTCHA_KEY`), mode `ocr` Tesseract, serta hipotesis M-04/M-06/M-07.
