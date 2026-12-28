#!/usr/bin/env python3
"""makanansehat_tui.py — TUI war pendaftaran Makanan Sehat UNDIP (form.undip.ac.id).

Untuk dipakai manual: sesi SSO otomatis (form_cookie.js), daftar opsi tanggal
ter-update tiap poll, pilih tanggal/lokasi, lalu submit lewat endpoint langsung:
  GET  /makanansehat/pendaftaran                (fields + opsi tanggal + captcha t)
  GET  /makanansehat/pendaftaran/captcha_image
  POST /makanansehat/pendaftaran/ajax_/validate_captcha
  POST /makanansehat/pendaftaran/save           (multipart + cf-turnstile-response)
  GET  /makanansehat/pendaftaran/riwayat        (verifikasi tiket baru)

Cara pakai singkat (dari root repo):
  source "$DIPSMBG_STATE_DIR/creds.env"    # default ~/.local/state/dipsmbg/creds.env
  python3 tools/makanansehat_tui.py --auto-login
  python3 tools/makanansehat_tui.py --auto-login --auto-war --lokasi "Student Center" \
      --turnstile-token-file "$DIPSMBG_STATE_DIR/tokens_live.txt"
  python3 tools/makanansehat_tui.py --snapshot

Tombol:
  ↑/↓/jk pilih opsi   PgUp/PgDn   g/G awal/akhir
  Enter/s submit opsi terpilih (konfirmasi y/n; opsi disabled minta konfirmasi khusus)
  w       toggle auto-war: begitu ada opsi enabled yang cocok --lokasi, langsung submit
  r       refresh halaman sekarang        v  cek jumlah baris riwayat
  L       login ulang SSO (form_cookie.js)   o  buka gambar captcha terakhir
  q       keluar

Token Turnstile (single-use, TTL ±300 dtk) diambil berurutan dari:
  --turnstile-token  |  --turnstile-token-file  |  --turnstile-cmd  |  --turnstile-api
  jika tidak ada semua: diminta tempel manual saat submit (boleh kosong = tanpa token).
Captcha kustom 5 karakter:
  --captcha-mode prompt  (default: gambar dibuka via xdg-open, OCR dipakai sebagai saran Enter)
  --captcha-mode ocr     (langsung pakai saran OCR)
  --captcha-mode api     (2captcha image; butuh TWO_CAPTCHA_KEY)

Log tidak mencetak nama/NIM/telepon/cookie/nilai `tanggal`/token.
HTML respons /save dan gambar captcha disimpan di --out-dir (mode 600, di luar repo).
"""
from __future__ import annotations

import argparse
import contextlib
import curses
import io
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

from makanansehat_war import (  # noqa: E402
    FormClient,
    Option,
    SessionExpired,
    WarError,
    count_riwayat_rows,
    do_login,
    extract_toastr,
    load_cookies,
    make_client,
    now_wib,
    parse_page,
    pick_option,
    save_artifact,
    solve_captcha_api,
    solve_captcha_ocr,
    solve_turnstile_2captcha,
)
from paths import state_path  # noqa: E402


# ---------------------------------------------------------------------------
# Utilitas
# ---------------------------------------------------------------------------

def ensure_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def option_key(o: Option) -> tuple[str, str]:
    """Identitas stabil opsi antar-render (nilai `tanggal` opaque berubah tiap render)."""
    norm = lambda s: re.sub(r"\s+", " ", s or "").strip().lower()
    return norm(o.date), norm(o.loc)


def short_date(d: str) -> str:
    m = re.match(r"^(\w+),\s*(\d+)\s+(\w+)\s+(\d{4})$", (d or "").strip())
    if m:
        return f"{m.group(1)[:3]} {m.group(2)} {m.group(3)[:3]} {m.group(4)}"
    return d or "?"


def login_quiet(args: argparse.Namespace) -> tuple[bool, list[str]]:
    """Jalankan do_login (form_cookie.js) tanpa mencetak ke stdout (aman di dalam curses)."""
    buf = io.StringIO()
    ok = True
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            do_login(args)
    except WarError as exc:
        ok = False
        buf.write(f"\nGAGAL: {exc}\n")
    lines = [ln.strip() for ln in buf.getvalue().splitlines() if ln.strip()]
    return ok, lines[-3:]


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

class App:
    def __init__(self, args: argparse.Namespace, client: FormClient):
        self.args = args
        self.client = client
        self.stdscr: Any = None
        self.color = False

        self.fields: dict[str, str] = {}
        self.options: list[Option] = []
        self.captcha_t: str = ""
        self.riwayat_rows: int | None = None
        self.fetch_ms: float = 0.0
        self.last_fetch: float = 0.0
        self.session_dead: bool = False

        self.cursor: int = 0
        self.scroll: int = 0
        self.logs: list[str] = []
        self.auto_war: bool = bool(args.auto_war)
        self.busy: bool = False
        self.attempt_no: int = 0
        self.last_toastr: list[str] = []
        self.last_captcha: str = ""
        self.last_static_token: str = ""  # token statis yang sudah dikirim ke /save

    # -- logging --------------------------------------------------------
    def log(self, msg: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.logs.append(f"[{stamp}] {msg}")
        if len(self.logs) > 200:
            del self.logs[:-200]

    def paint(self) -> None:
        self.draw()

    # -- sesi -----------------------------------------------------------
    def relogin(self) -> bool:
        self.log("login SSO otomatis via form_cookie.js ...")
        self.paint()
        ok, tail = login_quiet(self.args)
        for line in tail:
            self.log("  " + line[:150])
        if not ok:
            self.session_dead = True
            self.log("login gagal; sesi masih belum valid")
            self.paint()
            return False
        cookies = load_cookies(self.args)
        if not cookies or "form_app_session" not in cookies:
            self.session_dead = True
            self.log("login selesai tapi cookie form_app_session tidak ditemukan")
            self.paint()
            return False
        self.client = FormClient(cookies)
        self.session_dead = False
        self.log(f"login selesai; cookie form OK ({len(cookies)} nama)")
        self.paint()
        return True

    def on_session_expired(self, exc: Exception) -> None:
        self.session_dead = True
        self.log(f"SESI HABIS: {exc}")
        self.paint()
        if self.args.auto_login and self.relogin():
            self.log("sesi baru siap; ulangi aksi terakhir (r / Enter)")
        else:
            self.log("tekan L untuk login ulang")
        self.paint()

    # -- fetch ----------------------------------------------------------
    def refresh(self, initial: bool = False, allow_relogin: bool = True) -> bool:
        prev_key = option_key(self.options[self.cursor]) if 0 <= self.cursor < len(self.options) else None
        t0 = time.perf_counter()
        try:
            html = self.client.get_page()
        except SessionExpired as exc:
            if allow_relogin and self.args.auto_login:
                self.session_dead = True
                self.log(f"sesi kedaluwarsa ({exc}); login ulang otomatis ...")
                self.paint()
                if self.relogin():
                    return self.refresh(initial, allow_relogin=False)
                return False
            self.session_dead = True
            self.log(f"SESI HABIS: {exc} (tekan L untuk login ulang)")
            self.paint()
            return False
        except WarError as exc:
            self.log(f"refresh error: {exc}")
            self.paint()
            return False

        self.fetch_ms = (time.perf_counter() - t0) * 1000.0
        self.last_fetch = time.time()
        try:
            fields, opts, cap_t = parse_page(html)
        except WarError as exc:
            self.log(f"parse error: {exc}")
            self.paint()
            return False
        self.fields, self.options, self.captcha_t = fields, opts, cap_t
        self.session_dead = False

        if prev_key:
            for i, o in enumerate(self.options):
                if option_key(o) == prev_key:
                    self.cursor = i
                    break
        self.clamp_cursor()
        if initial:
            en = self.enabled_count()
            self.log(f"fetch {self.fetch_ms:.0f}ms: form OK | field {len(self.fields)} | "
                     f"opsi {len(self.options)} | enabled {en}")
            if self.refresh_riwayat():
                self.log(f"riwayat: {self.riwayat_rows} baris")
        return True

    def refresh_riwayat(self) -> bool:
        try:
            html = self.client.riwayat()
        except SessionExpired as exc:
            self.session_dead = True
            self.log(f"SESI HABIS saat cek riwayat: {exc}")
            return False
        except WarError as exc:
            self.log(f"cek riwayat gagal: {exc}")
            return False
        self.riwayat_rows = count_riwayat_rows(html)
        return True

    # -- kursor ---------------------------------------------------------
    def clamp_cursor(self) -> None:
        if not self.options:
            self.cursor = 0
            self.scroll = 0
            return
        self.cursor = max(0, min(self.cursor, len(self.options) - 1))
        self.scroll = max(0, min(self.scroll, max(0, len(self.options) - 1)))

    def current_option(self) -> Option | None:
        if 0 <= self.cursor < len(self.options):
            return self.options[self.cursor]
        return None

    def enabled_count(self) -> int:
        return sum(1 for o in self.options if not o.disabled)

    def move(self, delta: int) -> None:
        if not self.options:
            return
        self.cursor = max(0, min(len(self.options) - 1, self.cursor + delta))

    def move_home(self) -> None:
        self.cursor = 0
        self.scroll = 0

    def move_end(self) -> None:
        self.cursor = max(0, len(self.options) - 1)

    # -- token Turnstile ------------------------------------------------
    def turnstile_desc(self) -> str:
        a = self.args
        if a.turnstile_token:
            return "arg --turnstile-token (single-use)"
        if a.turnstile_token_file:
            p = Path(a.turnstile_token_file)
            if not p.exists():
                return f"file {p.name} (tidak ada)"
            try:
                n = len(p.read_text(encoding="utf-8").strip())
            except OSError:
                n = 0
            if n == 0:
                return f"file {p.name} (kosong)"
            if self.last_static_token and self.last_static_token in p.read_text(encoding="utf-8", errors="replace"):
                return f"file {p.name} (token lama sudah dipakai)"
            return f"file {p.name} (isi {n} char)"
        if a.turnstile_cmd:
            return "cmd (dipanggil tiap percobaan)"
        if a.turnstile_api:
            return "2captcha TurnstileTaskProxyless"
        return "manual (diminta saat submit)"

    def acquire_token(self) -> tuple[bool, str, str]:
        """Kembalikan (ok, token, sumber). ok=False berarti dibatalkan/gagal."""
        a = self.args
        if a.turnstile_token:
            tok = a.turnstile_token.strip()
            if tok and tok == self.last_static_token:
                self.log("token --turnstile-token sudah pernah dipakai (single-use)")
                return False, "", "arg"
            return True, tok, "arg"
        if a.turnstile_token_file:
            p = Path(a.turnstile_token_file)
            try:
                tok = p.read_text(encoding="utf-8").strip()
            except OSError as exc:
                self.log(f"token file error: {exc}")
                return False, "", "file"
            if not tok:
                self.log(f"token file kosong: {p}")
                return False, "", "file"
            if tok == self.last_static_token:
                self.log("token di file sama dengan yang sudah dipakai (single-use); tunggu token baru")
                return False, "", "file"
            return True, tok, "file"
        if a.turnstile_cmd:
            try:
                r = subprocess.run(a.turnstile_cmd, shell=True, capture_output=True, text=True,
                                   timeout=a.turnstile_cmd_timeout)
            except subprocess.TimeoutExpired:
                self.log("turnstile-cmd timeout")
                return False, "", "cmd"
            except OSError as exc:
                self.log(f"turnstile-cmd error: {exc}")
                return False, "", "cmd"
            if r.returncode != 0:
                err = re.sub(r"\s+", " ", (r.stderr or "").strip())[:120]
                self.log(f"turnstile-cmd exit {r.returncode}: {err}")
                return False, "", "cmd"
            for line in (r.stdout or "").splitlines():
                if line.strip():
                    return True, line.strip(), "cmd"
            self.log("turnstile-cmd tidak mencetak token")
            return False, "", "cmd"
        if a.turnstile_api:
            try:
                tok = solve_turnstile_2captcha(a.turnstile_api_key or os.environ.get("TWO_CAPTCHA_KEY", ""))
                return True, tok, "api"
            except WarError as exc:
                self.log(f"turnstile-api gagal: {exc}")
                return False, "", "api"
        self.log("sumber token Turnstile tidak diset; tempel manual (TTL ±300 dtk, sekali pakai)")
        self.paint()
        val = self.prompt("Tempel token Turnstile (kosongkan = tanpa token)", mask=True)
        if val is None:
            return False, "", "prompt"
        tok = val.strip()
        if tok and tok == self.last_static_token:
            self.log("token itu sudah pernah dipakai (single-use); tempel token baru")
            return False, "", "prompt"
        if not tok:
            self.log("catatan: tanpa token Turnstile -> /save akan ditolak ('Lengkapi captcha dengan baik.')")
        return True, tok, "prompt"

    # -- captcha helpers ------------------------------------------------
    def open_captcha(self, path: str, force: bool = False) -> None:
        if self.args.no_open and not force:
            return
        if not os.path.exists(path):
            return
        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            opener = shutil.which("xdg-open")
            if opener:
                try:
                    subprocess.Popen([opener, path], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
                    return
                except OSError:
                    pass
        if force:
            self.log(f"buka manual: {path}")

    def open_last_captcha(self) -> None:
        if not self.last_captcha:
            self.log("belum ada gambar captcha (diambil saat submit)")
            self.paint()
            return
        if not os.path.exists(self.last_captcha):
            self.log(f"file captcha tidak ada: {self.last_captcha}")
            self.paint()
            return
        self.log(f"buka captcha: {self.last_captcha}")
        self.open_captcha(self.last_captcha, force=True)
        self.paint()

    # -- aksi -----------------------------------------------------------
    def toggle_auto_war(self) -> None:
        if self.auto_war:
            self.auto_war = False
            self.log("auto-war OFF")
            return
        if self.session_dead:
            self.log("sesi habis; tekan L untuk login ulang dulu")
            return
        self.auto_war = True
        pref = " > ".join(self.args.lokasi) if self.args.lokasi else "enabled pertama"
        self.log(f"auto-war ON (target: {pref}); menunggu opsi enabled ...")

    def maybe_auto_war(self) -> bool:
        if not self.auto_war or self.busy or self.session_dead:
            return False
        target = pick_option(self.options, self.args.lokasi)
        if not target:
            return False
        self.auto_war = False
        for i, o in enumerate(self.options):
            if o is target:
                self.cursor = i
                break
        self.log(f"auto-war: slot enabled -> {target.date} | {target.loc} (sisa {target.kuota})")
        self.log("auto-war nonaktif setelah percobaan ini")
        self.paint()
        self.do_attempt(target, auto=True)
        self.last_fetch = 0.0
        self.paint()
        return True

    def manual_submit(self) -> None:
        opt = self.current_option()
        if not opt:
            self.log("belum ada opsi (tekan r refresh)")
            self.paint()
            return
        if self.session_dead:
            self.log("sesi habis; tekan L untuk login ulang")
            self.paint()
            return
        if self.busy:
            return
        kuota = "-" if opt.kuota is None else str(opt.kuota)
        if opt.disabled:
            why = "sudah lewat jadwal" if opt.expired else "disabled"
            q = f"Opsi DISABLED ({why}). Tetap submit /save ke {opt.date} | {opt.loc} (sisa {kuota})?"
        else:
            q = f"Submit /save ke {opt.date} | {opt.loc} (sisa kuota {kuota})?"
        if not self.confirm(q):
            self.log("submit dibatalkan")
            self.paint()
            return
        self.do_attempt(opt, auto=False)
        self.last_fetch = 0.0
        self.paint()

    def do_attempt(self, opt: Option, auto: bool = False) -> bool:
        if self.session_dead or self.busy:
            return False
        self.busy = True
        try:
            self.attempt_no += 1
            attempt = self.attempt_no
            self.log(f"percobaan {attempt}: {opt.date} | {opt.loc} (sisa kuota {opt.kuota})")
            self.paint()

            # 1) Token Turnstile dulu (TTL 300 dtk, single-use).
            ok, token, source = self.acquire_token()
            if not ok:
                self.log("dibatalkan sebelum kirim")
                self.paint()
                return False
            if token:
                self.log(f"token Turnstile siap (sumber: {source}, {len(token)} char)")
            self.paint()

            # 2) Render ulang halaman: fields + tanggal opaque + captcha t dari render yang sama.
            try:
                html = self.client.get_page()
            except SessionExpired as exc:
                self.on_session_expired(exc)
                return False
            except WarError as exc:
                self.log(f"render ulang gagal: {exc}")
                self.paint()
                return False
            try:
                fields, opts, cap_t = parse_page(html)
            except WarError as exc:
                self.log(f"parse halaman gagal: {exc}")
                self.paint()
                return False
            self.fields, self.options, self.captcha_t = fields, opts, cap_t
            self.session_dead = False
            # Nilai `tanggal` berubah tiap render -> cocokkan opsi lewat (tanggal, lokasi).
            match = next((o for o in opts if option_key(o) == option_key(opt)), None)
            if not match:
                self.log("opsi terpilih tidak ada di render terbaru; daftar di-refresh, pilih ulang")
                self.last_fetch = 0.0
                self.paint()
                return False
            for i, o in enumerate(opts):
                if o is match:
                    self.cursor = i
                    break
            if match.disabled and not auto:
                if not self.confirm(f"Opsi jadi DISABLED ({match.date} | {match.loc}). Tetap kirim /save?"):
                    self.log("dibatalkan (opsi disabled)")
                    self.paint()
                    return False
            opt = match

            # 3) Captcha kustom (flag sesi sekali pakai; tidak butuh Turnstile saat validate).
            t_param = cap_t or str(int(time.time() * 1000))
            try:
                img = self.client.get_captcha(t_param)
            except SessionExpired as exc:
                self.on_session_expired(exc)
                return False
            except WarError as exc:
                self.log(f"gagal ambil captcha: {exc}")
                self.paint()
                return False
            path = os.path.join(self.args.out_dir, "captcha_terakhir.jpg")
            try:
                ensure_dir(self.args.out_dir)
                with open(path, "wb") as f:
                    f.write(img)
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass
                self.last_captcha = path
            except OSError as exc:
                self.log(f"gagal simpan captcha: {exc}")
                self.paint()
                return False
            self.log(f"captcha disimpan: {path}")
            self.open_captcha(path)
            self.paint()

            mode = self.args.captcha_mode
            guess = ""
            if mode in ("prompt", "ocr"):
                try:
                    guess = solve_captcha_ocr(img)
                except WarError:
                    guess = ""
            code = ""
            try:
                if mode == "ocr":
                    code = guess
                    if not code:
                        self.log("OCR tidak yakin; beralih ke input manual")
                        mode = "prompt"
                elif mode == "api":
                    code = solve_captcha_api(self.args, img)
                if mode == "prompt":
                    val = self.prompt("Kode captcha", default=guess)
                    if val is None:
                        self.log("input captcha dibatalkan")
                        self.paint()
                        return False
                    code = re.sub(r"\s+", "", val)
            except WarError as exc:
                self.log(f"captcha gagal di-solve: {exc}")
                self.paint()
                return False
            if not code:
                self.log("kode captcha kosong; tidak kirim")
                self.paint()
                return False
            self.log(f"validasi captcha ({len(code)} char) ...")
            self.paint()

            try:
                vr = self.client.validate_captcha(code)
            except SessionExpired as exc:
                self.on_session_expired(exc)
                return False
            except WarError as exc:
                self.log(f"validate_captcha error: {exc}")
                self.paint()
                return False
            if str(vr.get("status")) != "ok":
                msg = str(vr.get("message") or vr)[:160]
                self.log(f"captcha ditolak: {msg}")
                self.paint()
                return False
            self.log("captcha valid; kirim /save ...")
            self.paint()

            # 4) POST /save multipart + cf-turnstile-response.
            baseline = self.riwayat_rows
            meta = {
                "time_wib": now_wib(),
                "source": "tui",
                "attempt": attempt,
                "option": f"{opt.date} | {opt.loc}",
                "sisa_kuota": opt.kuota,
                "status": None,
                "final_path": "",
                "toastr": [],
                "turnstile_sent": bool(token),
                "turnstile_source": source,
                "captcha_mode": self.args.captcha_mode,
                "riwayat_baseline": baseline,
            }
            try:
                resp = self.client.save(fields, opt.value, token)
            except SessionExpired as exc:
                self.on_session_expired(exc)
                return False
            except WarError as exc:
                self.log(f"/save error: {exc}")
                self.paint()
                return False
            finally:
                if token and source in ("arg", "file", "prompt"):
                    self.last_static_token = token

            msgs = extract_toastr(resp.text)
            final_path = urlparse(resp.url).path
            meta.update({"status": resp.status_code, "final_path": final_path, "toastr": msgs})
            save_artifact(self.args, attempt, resp, meta)
            self.last_toastr = msgs[:3]
            self.log(f"/save -> HTTP {resp.status_code}, final={final_path}")
            if msgs:
                self.log("pesan server: " + " | ".join(msgs))
            self.paint()

            # 5) Verifikasi lewat riwayat.
            if not self.refresh_riwayat():
                self.log("verifikasi riwayat gagal dicek; cek manual dengan v")
                self.paint()
                return False
            after = self.riwayat_rows
            if after is not None and after > (baseline or 0):
                self.log(f"SUKSES: riwayat {baseline} -> {after} baris")
                self.paint()
                return True
            self.log(f"belum ada tiket baru (riwayat {after if after is not None else '?'} baris)")
            self.paint()
            return False
        finally:
            self.busy = False

    # -- input ----------------------------------------------------------
    def _timeout_ms(self) -> int:
        return max(30, int(round(float(self.args.poll) * 1000)))

    def prompt(self, label: str, default: str = "", mask: bool = False, maxlen: int = 4096) -> str | None:
        """Line editor curses: Enter=selesai, Esc/Ctrl-C=batal, input panjang tidak wrap. None = batal."""
        s = self.stdscr
        if s is None:
            return None
        s.timeout(-1)
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        buf = ""

        def render() -> None:
            H, W = s.getmaxyx()
            y = H - 1
            hint = label + (f" [Enter={default}]" if default else "") + ": "
            if mask:
                shown = "*" * min(len(buf), 24)
                if len(buf) > 24:
                    shown += f"…({len(buf)})"
            else:
                shown = buf
            text = hint + shown
            room = max(4, W - 2)
            if len(text) > room:
                text = "…" + text[-(room - 1):]
            try:
                s.move(y, 0)
                s.clrtoeol()
                s.addnstr(y, 0, text, W - 1)
                s.refresh()
            except curses.error:
                pass

        render()
        try:
            while True:
                ch = s.getch()
                if ch == -1:
                    continue
                if ch in (10, 13, curses.KEY_ENTER):
                    val = buf.strip()
                    return val or default
                if ch in (27, 3):  # Esc / Ctrl-C
                    return None
                if ch in (curses.KEY_BACKSPACE, 127, 8):
                    buf = buf[:-1]
                    render()
                    continue
                if ch in (curses.KEY_DC,):
                    buf = ""
                    render()
                    continue
                if 32 <= ch <= 126 or ch >= 160:
                    try:
                        c = chr(ch)
                    except ValueError:
                        continue
                    if maxlen and len(buf) >= maxlen:
                        continue
                    buf += c
                    render()
                # tombol lain diabaikan
        finally:
            try:
                curses.curs_set(0)
            except curses.error:
                pass
            s.timeout(self._timeout_ms())

    def confirm(self, prompt: str) -> bool:
        s = self.stdscr
        if s is None:
            return False
        H, W = s.getmaxyx()
        bw = min(max(44, W - 4), 88)
        inner = bw - 4
        lines = textwrap.wrap(prompt, width=max(10, inner))[:3] or [""]
        bh = len(lines) + 4
        y = max(0, (H - bh) // 2)
        x = max(0, (W - bw) // 2)
        s.timeout(-1)
        try:
            s.addnstr(y, x, "+" + "-" * (bw - 2) + "+", bw, self._attr(6))
            for i, ln in enumerate(lines):
                s.addnstr(y + 1 + i, x, "| " + ln.ljust(inner) + " |", bw)
            s.addnstr(y + 1 + len(lines), x, "| " + "".ljust(inner) + " |", bw)
            s.addnstr(y + 2 + len(lines), x, "| " + "[y] submit   [n] batal".ljust(inner) + " |", bw)
            s.addnstr(y + 3 + len(lines), x, "+" + "-" * (bw - 2) + "+", bw, self._attr(6))
            s.refresh()
        except curses.error:
            pass
        ans = False
        while True:
            ch = s.getch()
            if ch in (ord("y"), ord("Y")):
                ans = True
                break
            if ch in (ord("n"), ord("N"), ord("q"), 27, 10, 13):
                break
        s.timeout(self._timeout_ms())
        return ans

    # -- drawing --------------------------------------------------------
    def _init_colors(self) -> None:
        self.color = curses.has_colors()
        if not self.color:
            return
        curses.start_color()
        try:
            curses.use_default_colors()
        except curses.error:
            pass
        curses.init_pair(1, curses.COLOR_BLACK, curses.COLOR_CYAN)   # title
        curses.init_pair(2, curses.COLOR_CYAN, -1)                    # header
        curses.init_pair(3, curses.COLOR_GREEN, -1)                   # ok/enabled
        curses.init_pair(4, curses.COLOR_RED, -1)                     # error/dead
        curses.init_pair(5, curses.COLOR_YELLOW, -1)                  # warning
        curses.init_pair(6, curses.COLOR_MAGENTA, -1)                 # dim/accent
        curses.init_pair(7, curses.COLOR_BLACK, curses.COLOR_WHITE)   # highlight

    def _attr(self, pair: int, bold: bool = False, dim: bool = False, rev: bool = False) -> int:
        if self.color:
            a = curses.color_pair(pair)
        else:
            a = {
                1: curses.A_REVERSE,
                2: curses.A_BOLD,
                3: curses.A_BOLD,
                4: curses.A_BOLD,
                5: curses.A_BOLD,
                6: curses.A_DIM,
                7: curses.A_REVERSE,
            }.get(pair, 0)
        if bold:
            a |= curses.A_BOLD
        if dim:
            a |= curses.A_DIM
        if rev:
            a |= curses.A_REVERSE
        return a

    def _put(self, y: int, x: int, text: str, attr: int = 0, maxw: int | None = None) -> None:
        s = self.stdscr
        if s is None:
            return
        H, W = s.getmaxyx()
        if y < 0 or y >= H or x < 0 or x >= W:
            return
        limit = (W - x - 1) if maxw is None else min(maxw, W - x - 1)
        if limit <= 0:
            return
        try:
            s.addnstr(y, x, text[:limit], limit, attr)
        except curses.error:
            pass

    def _detail_lines(self) -> list[tuple[str, int]]:
        out: list[tuple[str, int]] = []
        a_hdr = self._attr(2)
        a_ok = self._attr(3)
        a_bad = self._attr(4)
        a_warn = self._attr(5)
        a_dim = self._attr(6)

        opt = self.current_option()
        out.append(("OPSI TERPILIH", a_hdr))
        if not opt:
            out.append(("(tidak ada opsi)", a_dim))
        else:
            out.append((f"Tanggal : {opt.date or '-'}", 0))
            out.append((f"Lokasi  : {opt.loc or '-'}", 0))
            out.append((f"Kuota   : {opt.kuota if opt.kuota is not None else '-'}", 0))
            if not opt.disabled:
                out.append(("Status  : ENABLED (bisa didaftar)", a_ok))
            elif opt.expired:
                out.append(("Status  : DISABLED - sudah lewat jadwal", a_bad))
            else:
                out.append(("Status  : DISABLED", a_warn))
            out.append((f"Nilai   : opaque {len(opt.value)} char (disembunyikan)", a_dim))
        out.append(("", 0))
        out.append(("SESI & KONTROL", a_hdr))
        out.append(("Cookie  : " + ("OK" if not self.session_dead else "HABIS (tekan L)"),
                    a_bad if self.session_dead else a_ok))
        out.append((f"Riwayat : {self.riwayat_rows if self.riwayat_rows is not None else '?'} baris", 0))
        out.append((f"Captcha : t={self.captcha_t or '-'} | mode {self.args.captcha_mode}", 0))
        out.append((f"Turnstile: {self.turnstile_desc()}", a_dim))
        if self.last_toastr:
            out.append(("", 0))
            out.append(("PESAN TERAKHIR", a_hdr))
            for m in self.last_toastr[:3]:
                bad = ("kesalahan" in m.lower()) or ("salah" in m.lower()) or ("expired" in m.lower())
                out.append((m, a_warn if bad else 0))
        return out

    def draw(self) -> None:
        s = self.stdscr
        if s is None:
            return
        try:
            s.erase()
        except curses.error:
            return
        H, W = s.getmaxyx()
        if H < 16 or W < 72:
            self._put(0, 0, "Terminal terlalu kecil (minimal 72x16). Resize atau tekan q.", 0)
            try:
                s.refresh()
            except curses.error:
                pass
            return

        # Baris 0: judul
        title = " MAKANAN SEHAT WAR — form.undip.ac.id · pilih tanggal/lokasi lalu submit /save "
        self._put(0, 0, title.ljust(W - 1), self._attr(1))

        # Baris 1: status
        en = self.enabled_count()
        rw = self.riwayat_rows if self.riwayat_rows is not None else "?"
        eff = self.args.auto_sec if self.args.auto_sec > 0 else (0.6 if self.auto_war else 0.0)
        st = (f" opsi {len(self.options)} | enabled {en} | riwayat {rw} baris | "
              f"fetch {self.fetch_ms:.0f}ms | poll {eff:g}s")
        self._put(1, 0, st, 0)
        x = len(st) + 1
        war = "war ON" if self.auto_war else "war off"
        seg = f" | {war}"
        self._put(1, x, seg, self._attr(3 if self.auto_war else 6, bold=self.auto_war))
        x += len(seg)
        if self.session_dead:
            seg2 = " | SESI HABIS (L=login)"
            self._put(1, x, seg2, self._attr(4, bold=True))
        else:
            seg2 = " | sesi OK"
            self._put(1, x, seg2, self._attr(3))
        x += len(seg2)
        if eff and not self.auto_war:
            nxt = max(0.0, self.last_fetch + eff - time.time())
            self._put(1, x, f" | next {nxt:.1f}s", self._attr(6))

        # Baris 2: konteks
        pref = " > ".join(self.args.lokasi) if self.args.lokasi else "(enabled pertama)"
        ctx = f" target: {pref} | captcha: {self.args.captcha_mode} | turnstile: {self.turnstile_desc()}"
        self._put(2, 0, ctx, self._attr(6))
        self._put(3, 0, "-" * (W - 1), self._attr(6))

        # Layout
        main_top = 4
        log_rows = 4
        help_row = H - 1
        sep_row = H - 2
        logs_top = sep_row - log_rows
        main_h = max(1, logs_top - main_top)
        left_w = max(44, min(int(W * 0.60), W - 30))
        right_x = left_w + 2
        right_w = W - right_x - 1

        for y in range(main_top, logs_top):
            self._put(y, left_w, "|", self._attr(6))

        # Daftar opsi (kiri)
        rows_n = len(self.options)
        cur = self.cursor if rows_n else 0
        scroll = self.scroll
        if cur < scroll:
            scroll = cur
        if cur >= scroll + main_h:
            scroll = cur - main_h + 1
        scroll = max(0, min(scroll, max(0, rows_n - main_h)))
        self.scroll = scroll

        if not rows_n:
            self._put(main_top, 1, "(kosong — tekan r untuk refresh)", self._attr(6), left_w - 1)
        for vi in range(main_h):
            oi = scroll + vi
            if oi >= rows_n:
                break
            o = self.options[oi]
            mark = "EN " if not o.disabled else "DIS"
            kuota = "-" if o.kuota is None else str(o.kuota)
            tail = " | lewat" if o.expired else ""
            txt = f" >[{oi:2d}] {mark} {short_date(o.date)} | {o.loc} | sisa {kuota}{tail}"
            if oi != cur:
                txt = "  " + txt[4:]
            if o.disabled and o.expired:
                attr = self._attr(6)
            elif o.disabled:
                attr = self._attr(5)
            else:
                attr = self._attr(3, bold=True)
            if oi == cur:
                txt = txt.ljust(left_w - 1)
                attr = self._attr(7)
            self._put(main_top + vi, 0, txt, attr, left_w - 1)

        # Detail (kanan)
        dy = main_top
        self._put(main_top, right_x, "DETAIL", self._attr(2, bold=True), right_w)
        dy += 1
        for text, attr in self._detail_lines():
            if dy >= logs_top:
                break
            wrapped = textwrap.wrap(text, width=max(12, right_w - 1)) if text else [""]
            for wl in wrapped:
                if dy >= logs_top:
                    break
                self._put(dy, right_x, wl, attr, right_w)
                dy += 1

        # Log panel
        self._put(sep_row, 0, "-" * (W - 1), self._attr(6))
        vis_logs = self.logs[-log_rows:]
        for i in range(log_rows):
            y = logs_top + i
            txt = vis_logs[i] if i < len(vis_logs) else ""
            self._put(y, 0, txt, 0 if i == len(vis_logs) - 1 else self._attr(6), W - 1)

        # Help
        help_txt = " ↑↓ pilih | Enter submit | w war | r refresh | v riwayat | L login | o captcha | q keluar "
        self._put(help_row, 0, help_txt, self._attr(1))
        try:
            s.refresh()
        except curses.error:
            pass

    # -- loop -----------------------------------------------------------
    def tick(self) -> None:
        if self.busy:
            return
        now = time.time()
        interval = self.args.auto_sec
        if self.auto_war and interval <= 0:
            interval = 0.6
        if interval and (now - self.last_fetch) >= interval:
            self.refresh(initial=False)
        if self.auto_war and not self.session_dead:
            self.maybe_auto_war()

    def manual_refresh(self) -> None:
        if self.refresh(initial=False):
            en = self.enabled_count()
            rw = self.riwayat_rows if self.riwayat_rows is not None else "?"
            self.log(f"refresh {self.fetch_ms:.0f}ms: opsi {len(self.options)} | enabled {en} | riwayat {rw} baris")
        self.paint()

    def run(self) -> int:
        self.stdscr = curses.initscr()
        try:
            curses.set_escdelay(25)
        except (AttributeError, curses.error):
            pass
        curses.noecho()
        curses.cbreak()
        self.stdscr.keypad(True)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self._init_colors()
        self.stdscr.timeout(self._timeout_ms())
        self.refresh(initial=True)
        try:
            while True:
                self.tick()
                self.draw()
                ch = self.stdscr.getch()
                if ch == -1:
                    continue
                if ch in (ord("q"), ord("Q")):
                    break
                elif ch in (curses.KEY_UP, ord("k")):
                    self.move(-1)
                elif ch in (curses.KEY_DOWN, ord("j")):
                    self.move(1)
                elif ch == curses.KEY_PPAGE:
                    self.move(-8)
                elif ch == curses.KEY_NPAGE:
                    self.move(8)
                elif ch in (curses.KEY_HOME, ord("g")):
                    self.move_home()
                elif ch in (curses.KEY_END, ord("G")):
                    self.move_end()
                elif ch in (10, 13, curses.KEY_ENTER, ord("s"), ord("S")):
                    self.manual_submit()
                elif ch in (ord("w"), ord("W")):
                    self.toggle_auto_war()
                elif ch in (ord("r"), ord("R")):
                    self.manual_refresh()
                elif ch in (ord("v"), ord("V")):
                    if self.refresh_riwayat():
                        self.log(f"riwayat: {self.riwayat_rows} baris")
                    self.paint()
                elif ch in (ord("L"),):
                    if self.relogin():
                        self.refresh(initial=False, allow_relogin=False)
                    self.paint()
                elif ch in (ord("o"), ord("O")):
                    self.open_last_captcha()
                elif ch == curses.KEY_RESIZE:
                    pass
                else:
                    continue
        except KeyboardInterrupt:
            pass
        finally:
            try:
                curses.curs_set(1)
            except curses.error:
                pass
            try:
                self.stdscr.keypad(False)
            except curses.error:
                pass
            curses.nocbreak()
            curses.echo()
            curses.endwin()
        return 0


# ---------------------------------------------------------------------------
# Snapshot (non-TUI, untuk scripting/verifikasi)
# ---------------------------------------------------------------------------

def snapshot(app: App) -> int:
    if not app.refresh(initial=True, allow_relogin=True):
        if app.session_dead:
            print(f"sesi habis / tidak valid: {app.logs[-1] if app.logs else ''}")
            return 3
        print(f"gagal fetch: {app.logs[-1] if app.logs else ''}")
        return 1
    en = app.enabled_count()
    print(f"# snapshot {now_wib()} | form field={len(app.fields)} | opsi={len(app.options)} | "
          f"enabled={en} | riwayat={app.riwayat_rows} | fetch={app.fetch_ms:.0f}ms")
    for i, o in enumerate(app.options):
        kuota = "-" if o.kuota is None else str(o.kuota)
        tail = " | sudah lewat jadwal" if o.expired else ""
        print(f"[{i:2d}] {'EN ' if not o.disabled else 'DIS'} {o.date} | {o.loc} | sisa kuota {kuota}{tail}")
    if app.args.lokasi:
        print("# preferensi lokasi: " + " > ".join(app.args.lokasi))
    sel = pick_option(app.options, app.args.lokasi)
    if sel:
        print(f"# target auto-war: {sel.date} | {sel.loc} (sisa kuota {sel.kuota})")
    else:
        print("# target auto-war: - (" + ("tidak ada enabled yang cocok" if en else "enabled=0") + ")")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="TUI war Makanan Sehat UNDIP: pilih tanggal/lokasi lalu submit ke /makanansehat/pendaftaran/save.",
        epilog=(
            "Contoh:\n"
            "  source \"$DIPSMBG_STATE_DIR/creds.env\"   # default ~/.local/state/dipsmbg/creds.env\n"
            "  python3 tools/makanansehat_tui.py --auto-login\n"
            "  python3 tools/makanansehat_tui.py --auto-login --auto-war --lokasi 'Student Center' \\\n"
            "      --turnstile-token-file \"$DIPSMBG_STATE_DIR/tokens_live.txt\"\n"
            "  python3 tools/makanansehat_tui.py --auto-login --captcha-mode api --turnstile-api\n"
            "  python3 tools/makanansehat_tui.py --snapshot\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--cookie", help="string cookie form 'a=b; c=d'")
    p.add_argument("--cookie-file", default=state_path("cookie_line.txt"))
    p.add_argument("--state", default=state_path("state_form.json"))
    p.add_argument("--auto-login", action="store_true",
                   help="jalankan form_cookie.js (login SSO otomatis) bila cookie tidak ada/kedaluwarsa")
    p.add_argument("--creds-file", default=state_path("creds.env"))
    p.add_argument("--login-timeout", type=float, default=240.0)
    p.add_argument("--lokasi", action="append", default=[],
                   help="preferensi lokasi untuk auto-war (boleh berulang; urutan = prioritas)")
    p.add_argument("--captcha-mode", choices=["prompt", "ocr", "api"], default="prompt",
                   help="mode captcha (default prompt: gambar dibuka + ketik kode, saran OCR)")
    p.add_argument("--captcha-api-key", default=os.environ.get("TWO_CAPTCHA_KEY", ""))
    p.add_argument("--turnstile-token", default="", help="token cf-turnstile-response (sekali pakai)")
    p.add_argument("--turnstile-token-file", default="",
                   help="file berisi token Turnstile; dibaca ulang tiap percobaan (single-use per token)")
    p.add_argument("--turnstile-cmd", default="",
                   help="perintah shell yang mencetak token Turnstile di stdout (dipanggil tiap percobaan)")
    p.add_argument("--turnstile-cmd-timeout", type=float, default=120.0)
    p.add_argument("--turnstile-api", action="store_true",
                   help="solve Turnstile via 2captcha TurnstileTaskProxyless (butuh key)")
    p.add_argument("--turnstile-api-key", default=os.environ.get("TWO_CAPTCHA_KEY", ""))
    p.add_argument("--auto-sec", type=float, default=1.0,
                   help="interval auto-refresh halaman dalam detik (0=manual refresh; default 1.0)")
    p.add_argument("--auto-war", action="store_true",
                   help="langsung submit begitu ada opsi enabled yang cocok (sekali; nonaktif setelah percobaan)")
    p.add_argument("--no-open", action="store_true",
                   help="jangan auto-buka gambar captcha via xdg-open")
    p.add_argument("--poll", type=float, default=0.2,
                   help="timeout getch dalam detik (responsivitas tombol; default 0.2)")
    p.add_argument("--out-dir", default=state_path("results"))
    p.add_argument("--snapshot", action="store_true",
                   help="cetak state (opsi tanggal, riwayat) tanpa TUI lalu keluar")
    return p


def main() -> int:
    args = build_parser().parse_args()
    try:
        client = make_client(args)
    except WarError as exc:
        if args.snapshot:
            print(f"error: {exc}")
        else:
            print(f"gagal menyiapkan sesi: {exc}")
        return 1
    app = App(args, client)
    if args.snapshot:
        return snapshot(app)
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
