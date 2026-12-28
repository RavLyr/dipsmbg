# Referensi Repo `myudak/siapdips` — relevansi untuk war Makanan Sehat

**Dianalisis:** 28 Desember 2026 (read-only, clone sementara (tidak disertakan), commit `2ed792f`, v1.6.0)  
**Sumber:** `https://github.com/myudak/siapdips.git`

## Ringkasan

Browser extension "Siap Dips" (React/TypeScript, MV3) untuk mahasiswa UNDIP. Punya fitur
**Food Truck (beta)** yang melakukan auto-select lokasi dan auto-submit pada halaman
`https://form.undip.ac.id/makanansehat/pendaftaran`. Tidak ada LICENSE (`private: true`)
→ jangan salin kode verbatim; ambil konsepnya saja. Ada Todoist API token hardcoded di
repo (tidak disalin).

## Yang relevan

| File (di clone) | Isi |
|---|---|
| `src/content-ft.js` | Content script Food Truck: parse target jam `HH:MM:SS.mmm` (default `10:00:00.000`), `setTimeout` → `location.reload()` (auto refresh) atau `form.submit()` (auto submit), auto-scroll ke `#tanggal`. Form yang dipakai: `form#reg_ddart_covid`. |
| `src/background/features/food-truck.ts` | `initFoodTruckAutoSelect(tabId)`: baca `chrome.storage.local` key `selectedLokasiFT`, cari `<select id="tanggal">`, cocokkan `option.textContent.trim().includes(lokasi)` (case-sensitive), set `select.value = option.value`, dispatch `change`, toast bila `option.disabled`. |
| `src/background/listeners/tab-update-listener.ts` | Memicu auto-select saat tab `form.undip.ac.id/makanansehat/pendaftaran` selesai load. |
| `src/pages/option/components/Settings/Settingcard.ft.tsx` | Daftar lokasi terdaftar di extension (6 lokasi, versi lama): Auditorium Imam Bardjo, Student Center, Auditorium FPIK, Halaman Parkir Gedung SA-MWA, Gedung ART Center, `- Pilih Lokasi -`. |
| `src/pages/landing/data/tutorials.ts` | Tutorial fitur "Food Truck (makanan sehat) Undip", catatan "Slot ... cepat habis". |
| `src/manifest-chrome.json` | Content script `content-ft.js` di-inject untuk `https://form.undip.ac.id/makanansehat/*`. |

## Yang TIDAK ada di repo

- Tidak ada penanganan Cloudflare Turnstile, captcha gambar 5 karakter (`validate_captcha`),
  OTP, maupun cookie `form_app_session`.
- Tidak ada pemanggilan API langsung (`fetch`/XHR) ke `form.undip.ac.id`; murni DOM automation
  mengandalkan sesi browser yang sudah login.
- Tidak ada modul `/ticketing/kegiatan`.
- Tidak ada info kuota/jadwal server-side.

## Implikasi untuk runner kita (`makanansehat_live.py`)

- Konfirmasi bahwa `<select name="tanggal">` = **pilihan lokasi + jadwal**, `value` opaque
  harus diambil dari DOM/render terbaru (kita sudah begitu).
- `option.disabled` = slot belum buka / penuh / lewat jadwal (kita sudah treat `disabled`
  sebagai belum tersedia).
- Jam target war memang **10:00:00.000 WIB**; extension hanya pakai jam lokal tanpa
  sinkronisasi NTP — kita poll halaman mulai 09:59:56 WIB sehingga tidak bergantung presisi jam.
- Jangan tiru pola extension yang memicu `location.reload()` karena menghapus timer submit;
  runner kita melakukan GET halaman berulang di proses yang sama.
- Catatan ekstensi: parse teks lokasi dinamis (jangan hardcode daftar 6 lokasi di atas).

## 6. Yang bisa diimplementasikan di repo `siapdips` (usulan patch)

Dari pembuktian live 28 Des 2026 (lihat [`HASIL_WAR_20261228.md`](HASIL_WAR_20261228.md)),
alur foodtruck sekarang punya **3 lapis gate**: Turnstile → captcha gambar + `validate_captcha`
→ `POST /save` (jendela 10:00–11:00, `tanggal` opaque per render). Fitur Food Truck
`siapdips` saat ini hanya auto-select `<select id="tanggal">` + `form.submit()` polos,
jadi masih melompati captcha dan tidak punya handler modal verifikasi. Celah yang bisa
ditambal di repo (tanpa menyalin kode kita, tulis ulang dalam TS idiomatik):

1. **Ganti `form.submit()` polos dengan klik `#btn_submit_pendaftaran`**
   (`src/content-ft.js` `submitRegistrationForm()`) supaya handler jQuery halaman jalan
   (validasi tanggal → `refreshCaptchaImage()` → `$('#captchaModal').modal('show')`).
   Saat ini `form.submit()` langsung ke `/save` → server menolak `Captcha belum divalidasi`.
2. **Helper captcha di kartu melayang** (`content-ft.js`): listener `shown.bs.modal`
   pada `#captchaModal`, tampilkan gambar captcha ukuran besar + input + tombol
   "Verifikasi" (atau langsung isi `#captcha_input` lalu klik `#btn_verify_captcha`),
   dan setelah respons `{"status":"ok"}` biarkan handler halaman yang memanggil
   `$('#reg_ddart_covid').submit()`. Bisa juga ditambah auto-submit Enter.
3. **OCR auto (opsional):** sulit untuk MV3 tanpa model ONNX besar; lebih ringan
   menyediakan tombol "kirim ke solver lokal" (POST gambar ke `http://127.0.0.1:PORT/solve`
   yang menjalankan ddddocr, balas kode 5 karakter) atau cukup fokus otomatis ke
   `#captcha_input` dan tombol verifikasi sekali klik.
   Captcha sekali pakai: kalau kode salah, server menampilkan error + refresh gambar
   (`refreshCaptchaImage(false)`), jadi ulangi cepat.
4. **Turnstile:** di browser asli widget `.cf-turnstile` sudah dieksekusi sendiri
   (selama halaman di-scroll ke widget dan sesi login valid); extension cukup
   memastikan widget ter-scroll masuk viewport dan menunggu
   `input[name="cf-turnstile-response"]` berisi (bukan kosong) sebelum klik submit.
   Token ±730 char, TTL ±300 dtk, single-use — reload halaman mereset dan butuh
   ±20 dtk untuk token baru, jadi timer refresh sebaiknya dijadwalkan ~35–60 dtk
   *sebelum* 10:00 (mis. 09:59:25), bukan tepat 10:00:00.
5. **Timer reload 10:00 di `content-ft.js`:** `location.reload()` pada 10:00:00
   menghapus state timer & halaman butuh ±20 dtk untuk Turnstile — lebih aman
   "Auto Refresh" di 09:59:25 lalu "Auto Select" saat DOM ready (listener
   `tab-update-listener.ts`), dan baru klik submit 10:00:00.
6. **Daftar lokasi:** `Settingcard.ft.tsx` masih hardcode 6 lokasi lama (termasuk
   `Auditorium FPIK`, `ART Center`), sementara halaman 28 Des menampilkan
   `Pendopo FSM (seberang pintu masuk FPIK)` — jadikan parsing dinamis dari option
   halaman (sudah ada logikanya di `food-truck.ts`) tanpa dropdown hardcode.
7. **Jangan andalkan `option.textContent.includes()` case-sensitive** untuk
   `"Auditorium Imam Bardjo"` vs teks opsi `"Senin, 28 Desember 2026 - Auditorium Imam Bardjo, S.H."`
   → pakai `toLowerCase().includes(trimmed.toLowerCase())` agar tahan variasi spasi/kapital.

Catatan legal repo: tanpa `LICENSE`, `private: true` → usulan di atas adalah ide
implementasi, bukan salinan kode.
