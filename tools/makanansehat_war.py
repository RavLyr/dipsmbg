#!/usr/bin/env python3
"""makanansehat_war.py — bot war pendaftaran Makanan Sehat UNDIP (endpoint langsung + sesi SSO otomatis).

Alur:
  1. Sesi `form_app_session` didapat otomatis lewat `form_cookie.js` (SSO -> Microsoft -> form),
     atau dibaca dari --cookie / env FORM_COOKIE / --cookie-file / --state (storageState Playwright).
  2. Poll `GET /makanansehat/pendaftaran` sampai ada <option name="tanggal"> enabled
     (opsi baru terbit pukul 10:00 WIB; jendela pendaftaran 10:00-11:00 WIB).
  3. Pilih lokasi sesuai --lokasi (mis. "Student Center"; urutan = prioritas) atau enabled pertama.
  4. Captcha kustom 5 karakter: mode prompt / ocr / api -> POST ajax_/validate_captcha.
  5. Token Cloudflare Turnstile: --turnstile-token(-file) sekali pakai, --turnstile-cmd,
     atau --turnstile-api (2captcha TurnstileTaskProxyless).
  6. POST multipart /makanansehat/pendaftaran/save + cf-turnstile-response -> cek riwayat.

Mode:
  --dry-run (default)  GET + parse opsi saja; tidak POST apa pun
  --execute            jalankan war (butuh slot enabled + captcha + token Turnstile valid)

Artefak mentah (HTML respons berisi data identitas) disimpan ke --out-dir
(default: $DIPSMBG_STATE_DIR/results, mode 700/600) — di luar repo, jangan dibagikan.
State dir default: ~/.local/state/dipsmbg (atau env DIPSMBG_STATE_DIR).
Log tidak mencetak nama/NIM/telepon/cookie/nilai tanggal.

Contoh:
  source "$DIPSMBG_STATE_DIR/creds.env"   # default ~/.local/state/dipsmbg/creds.env
  python3 tools/makanansehat_war.py --dry-run
  python3 tools/makanansehat_war.py --auto-login --dry-run
  python3 tools/makanansehat_war.py --auto-login --execute --lokasi "Student Center" \
      --captcha-mode prompt --turnstile-cmd '~/bin/get_turnstile_token.sh'
"""
from __future__ import annotations

import argparse
import base64
import html as html_lib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from paths import state_path

BASE = "https://form.undip.ac.id"
PAGE_PATH = "/makanansehat/pendaftaran"
PAGE = BASE + PAGE_PATH
SAVE_PATH = "/makanansehat/pendaftaran/save"
VALIDATE_PATH = "/makanansehat/pendaftaran/ajax_/validate_captcha"
CAPTCHA_PATH = "/makanansehat/pendaftaran/captcha_image"
RIWAYAT_PATH = "/makanansehat/pendaftaran/riwayat"
SITEKEY = "0x4AAAAAABgsQ8cRFJisCMGQ"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
WIB = timezone(timedelta(hours=7))

FORM_RE = re.compile(r'<form[^>]*id="reg_ddart_covid".*?</form>', re.S | re.I)
INPUT_RE = re.compile(r"<(input|textarea|select)\b([^>]*)>", re.I)
NAME_RE = re.compile(r'\bname="([^"]*)"')
VALUE_RE = re.compile(r'\bvalue="([^"]*)"')
OPTION_RE = re.compile(r"<option\b([^>]*)>(.*?)</option>", re.S | re.I)
TOASTR_RE = re.compile(r'toastr\.(error|success|warning|info)\(\s*([`\'"])(.*?)\2', re.S)


class WarError(RuntimeError):
    pass


class SessionExpired(WarError):
    pass


class NotEligible(WarError):
    """Akun login valid tetapi tidak memenuhi syarat layanan (mis. bukan mahasiswa aktif)."""


@dataclass
class Option:
    value: str
    label: str
    disabled: bool
    expired: bool
    kuota: int | None
    date: str
    loc: str


def now_wib() -> str:
    return datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S WIB")


def log(msg: str) -> None:
    print(f"[{datetime.now(WIB).strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------------------------------------------------------------------
# Sesi / login otomatis
# ---------------------------------------------------------------------------

def parse_cookie_line(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (raw or "").split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if name:
            out[name] = value.strip()
    return out


def parse_creds_file(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    p = Path(path)
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        out[k.strip()] = v
    return out


def load_cookies(args: argparse.Namespace) -> dict[str, str]:
    cookies: dict[str, str] = {}
    if args.cookie:
        cookies = parse_cookie_line(args.cookie)
    elif os.environ.get("FORM_COOKIE"):
        cookies = parse_cookie_line(os.environ["FORM_COOKIE"])
    elif args.cookie_file and Path(args.cookie_file).exists():
        for line in Path(args.cookie_file).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                cookies.update(parse_cookie_line(line))
    elif args.state and Path(args.state).exists():
        try:
            st = json.loads(Path(args.state).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st = {}
        for c in st.get("cookies", []):
            if str(c.get("domain", "")).lstrip(".").lower() == "form.undip.ac.id":
                name = str(c.get("name", ""))
                if name:
                    cookies[name] = str(c.get("value", ""))
    if cookies and "form_app_session" not in cookies:
        cookies = {}
    return cookies


def do_login(args: argparse.Namespace) -> None:
    script = Path(__file__).resolve().parent / "form_cookie.js"
    if not script.exists():
        raise WarError(f"form_cookie.js tidak ditemukan di {script}")
    env = os.environ.copy()
    if args.creds_file:
        env.update(parse_creds_file(args.creds_file))
    cmd = ["node", str(script), "--out", args.state, "--cookie-file", args.cookie_file]
    log("login otomatis: node form_cookie.js ...")
    try:
        r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=args.login_timeout)
    except subprocess.TimeoutExpired:
        raise WarError("form_cookie.js timeout")
    except FileNotFoundError:
        raise WarError("node tidak ditemukan di PATH")
    lines = (r.stdout or "").strip().splitlines() + (r.stderr or "").strip().splitlines()
    for line in lines[-3:]:
        log("  " + line[:200])
    if r.returncode != 0:
        raise WarError(f"form_cookie.js gagal (exit {r.returncode})")


def make_client(args: argparse.Namespace, *, allow_login: bool = True) -> "FormClient":
    cookies = load_cookies(args)
    if not cookies and allow_login and args.auto_login:
        do_login(args)
        cookies = load_cookies(args)
    if not cookies:
        raise WarError(
            "cookie form belum ada. Pakai --auto-login (butuh SSO_EMAIL/SSO_PASSWORD) "
            "atau sediakan --cookie-file/--state."
        )
    return FormClient(cookies)


# ---------------------------------------------------------------------------
# HTTP client
# ---------------------------------------------------------------------------

class FormClient:
    def __init__(self, cookies: dict[str, str]):
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
        })
        for name, value in cookies.items():
            self.s.cookies.set(name, value, domain="form.undip.ac.id", path="/")

    def _request(self, method: str, url: str, *, ajax: bool = False,
                 data: dict[str, str] | None = None, files: dict[str, Any] | None = None,
                 timeout: float = 30.0, extra_headers: dict[str, str] | None = None) -> requests.Response:
        if not url.startswith("http"):
            url = BASE + url
        headers: dict[str, str] = {"Referer": PAGE}
        if ajax:
            headers["X-Requested-With"] = "XMLHttpRequest"
        if extra_headers:
            headers.update(extra_headers)
        try:
            r = self.s.request(method, url, headers=headers, data=data, files=files,
                               timeout=timeout, allow_redirects=True)
        except requests.RequestException as exc:
            raise WarError(f"request gagal: {method} {urlparse(url).path}: {exc}") from exc

        final = urlparse(r.url)
        if final.netloc != "form.undip.ac.id":
            raise SessionExpired(f"dialihkan keluar form.undip.ac.id ({final.netloc}{final.path[:70]}); sesi tidak valid.")
        if "/auth/user/login" in final.path or "/sso/" in final.path:
            raise SessionExpired("dialihkan ke login SSO; sesi form_app_session tidak valid.")
        if r.status_code >= 400:
            snippet = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text[:300])).strip()[:160]
            raise WarError(f"HTTP {r.status_code} {method} {final.path}: {snippet}")
        return r

    def get_page(self) -> str:
        return self._request("GET", PAGE_PATH, timeout=30).text

    def get_captcha(self, t: str) -> bytes:
        r = self._request("GET", f"{CAPTCHA_PATH}?t={t}", timeout=30,
                          extra_headers={"Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"})
        return r.content

    def validate_captcha(self, code: str) -> dict[str, Any]:
        r = self._request(
            "POST", VALIDATE_PATH, ajax=True,
            data={"captcha_input": code, "ci_csrf_token": ""},
            extra_headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
            timeout=25,
        )
        try:
            value = r.json()
        except ValueError:
            return {"status": "error", "message": f"respons bukan JSON (HTTP {r.status_code})"}
        return value if isinstance(value, dict) else {"status": "error", "message": str(value)[:120]}

    def save(self, fields: dict[str, str], tanggal: str, turnstile: str) -> requests.Response:
        data = dict(fields)
        data["tanggal"] = tanggal
        data["cf-turnstile-response"] = turnstile
        files = {k: (None, v) for k, v in data.items()}
        return self._request(
            "POST", SAVE_PATH, files=files, timeout=60,
            extra_headers={"Origin": BASE},
        )

    def riwayat(self) -> str:
        return self._request("GET", RIWAYAT_PATH, timeout=30).text


class War:
    """Pembungkus client dengan relogin otomatis sekali bila sesi kedaluwarsa."""

    def __init__(self, args: argparse.Namespace, client: FormClient):
        self.args = args
        self.client = client

    def call(self, fn):
        try:
            return fn(self.client)
        except SessionExpired:
            if not self.args.auto_login:
                raise
            log("sesi kedaluwarsa; login ulang otomatis ...")
            do_login(self.args)
            self.client = make_client(self.args, allow_login=False)
            return fn(self.client)


# ---------------------------------------------------------------------------
# Parser halaman
# ---------------------------------------------------------------------------

def _clean(text: str) -> str:
    t = html_lib.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    return re.sub(r"\s+", " ", t).strip()


def parse_page(html: str) -> tuple[dict[str, str], list[Option], str]:
    if "tidak memenuhi syarat" in (html or "").lower():
        seg = re.search(r"Maaf,?\s*anda tidak memenuhi syarat.*?(?=Verifikasi Keamanan|$)",
                        html or "", re.I | re.S)
        reason = _clean(seg.group(0))[:220] if seg else "akun tidak memenuhi syarat Makanan Sehat"
        raise NotEligible(reason)
    m = FORM_RE.search(html or "")
    if not m:
        raise WarError("form #reg_ddart_covid tidak ditemukan (sesi bermasalah atau halaman berubah)")
    seg = m.group(0)

    fields: dict[str, str] = {}
    for tag, attrs in INPUT_RE.findall(seg):
        if tag.lower() == "select":
            continue
        nm = NAME_RE.search(attrs)
        if not nm:
            continue
        name = nm.group(1)
        if name == "tanggal":
            continue
        val = VALUE_RE.search(attrs)
        fields[name] = html_lib.unescape(val.group(1)) if val else ""

    options: list[Option] = []
    sm = re.search(r'<select[^>]*name="tanggal"[^>]*>(.*?)</select>', seg, re.S | re.I)
    if sm:
        for attrs, raw in OPTION_RE.findall(sm.group(1)):
            vm = VALUE_RE.search(attrs)
            if not vm:
                continue
            value = html_lib.unescape(vm.group(1))
            if not value:
                continue
            disabled = bool(re.search(r"\bdisabled\b", attrs, re.I))
            full = _clean(raw)
            expired = "sudah lewat jadwal" in full.lower()
            display = re.sub(r"##\s*sudah lewat jadwal", "", full, flags=re.I).strip()
            km = re.search(r"sisa kuota\s*(\d+)", display, re.I)
            kuota = int(km.group(1)) if km else None
            dm = re.match(r"^(.*?)\s+-\s+Lokasi\s+(.*)$", display)
            if dm:
                date, loc = dm.group(1).strip(), dm.group(2).strip()
            else:
                date, loc = "", display
            i = loc.lower().find(" (sisa kuota")
            if i >= 0:
                loc = loc[:i].strip()
            options.append(Option(
                value=value, label=display, disabled=disabled, expired=expired,
                kuota=kuota, date=date, loc=loc,
            ))

    cm = re.search(r"captcha_image\?t=(\d+)", html or "")
    captcha_t = cm.group(1) if cm else ""
    return fields, options, captcha_t


_HARI_ID = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
_BULAN_ID = ("Januari", "Februari", "Maret", "April", "Mei", "Juni",
             "Juli", "Agustus", "September", "Oktober", "November", "Desember")


def tanggal_label_id(dt: datetime) -> str:
    """Label tanggal gaya opsi halaman, mis. 'Selasa, 29 Desember 2026'."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(WIB)
    return f"{_HARI_ID[dt.weekday()]}, {dt.day} {_BULAN_ID[dt.month - 1]} {dt.year}"


def _short_loc(name: str) -> str:
    low = (name or "").lower()
    if "pendopo" in low:
        return "Pendopo"
    if "sa-mwa" in low:
        return "SA-MWA"
    if "student" in low:
        return "Student Center"
    if "bardjo" in low:
        return "Imam Bardjo"
    return (name or "?").split(" (")[0][:18]


def quota_summary(opts: list[Option]) -> str:
    return ", ".join(
        f"{_short_loc(o.loc)} {('?' if o.kuota is None else o.kuota)}" for o in opts
    )


def diagnose_options(opts: list[Option], prefs: list[str], now: datetime,
                     target: datetime | None = None,
                     taken_today: bool | None = None) -> str:
    """Diagnosis kenapa tidak ada opsi yang dipilih; string siap tempel ke log."""
    if not opts:
        return " | halaman tidak memuat opsi tanggal (kemungkinan libur/belum ada jadwal)"
    today = tanggal_label_id(now)
    today_opts = [o for o in opts if o.date == today]
    if not today_opts:
        dates = sorted({o.date for o in opts if o.date})
        tail = f"; tanggal lain: {', '.join(dates[:2])}" if dates else ""
        return f" | tidak ada jadwal hari ini ({today}) — kemungkinan libur{tail}"
    qtxt = quota_summary(today_opts)
    enabled_today = [o for o in today_opts if not o.disabled]
    if enabled_today:
        locs = ", ".join(_short_loc(o.loc) for o in enabled_today)
        pref_txt = ", ".join(prefs or []) or "-"
        return f" | lokasi pilihan tidak cocok; enabled: {locs} (prefs: {pref_txt})"
    if taken_today:
        return (f" | semua opsi hari ini disabled — akun sudah terdaftar hari ini "
                f"(1 tiket/tanggal); sisa kuota: {qtxt}")
    if target is not None and now < target:
        return f" | jendela belum buka (target {target.strftime('%H:%M:%S')} WIB); sisa kuota: {qtxt}"
    quotas = [o.kuota for o in today_opts if o.kuota is not None]
    if quotas and max(quotas) <= 0:
        return f" | KUOTA HABIS di semua lokasi (sisa kuota: {qtxt})"
    return (f" | semua opsi hari ini disabled (sisa kuota: {qtxt}; "
            f"kemungkinan sudah terdaftar atau belum dibuka)")


def pick_option(opts: list[Option], prefs: list[str]) -> Option | None:
    enabled = [o for o in opts if not o.disabled]
    if not enabled:
        return None
    clean_prefs = [p.strip().lower() for p in (prefs or []) if p and p.strip()]
    if clean_prefs:
        for pref in clean_prefs:
            for o in enabled:
                if pref in o.loc.lower() or pref in o.label.lower():
                    return o
        return None
    return enabled[0]


def count_riwayat_rows(html: str) -> int:
    soup = BeautifulSoup(html or "", "html.parser")
    tbody_rows = sum(len(tb.find_all("tr")) for tb in soup.find_all("tbody"))
    if tbody_rows:
        return tbody_rows
    tables = soup.find_all("table")
    if not tables:
        return 0
    return max(0, sum(len(t.find_all("tr")) for t in tables) - len(tables))


TOASTR_STATIC = {
    "Tidak ditemukan.",
    "Gunakan filter dahulu sebelum melanjutkan.",
    "penerima selesai dipilih",
    "error",
}


def extract_toastr(html: str) -> list[str]:
    out: list[str] = []
    for _lvl, _q, body in TOASTR_RE.findall(html or ""):
        txt = _clean(body)
        if txt and txt not in out and txt not in TOASTR_STATIC:
            out.append(txt[:200])
    return out


# ---------------------------------------------------------------------------
# Solver captcha (kustom)
# ---------------------------------------------------------------------------

def solve_captcha(args: argparse.Namespace, img_bytes: bytes) -> str:
    if args.captcha_mode == "prompt":
        return solve_captcha_prompt(args, img_bytes)
    if args.captcha_mode == "ocr":
        return solve_captcha_ocr(img_bytes)
    if args.captcha_mode == "api":
        return solve_captcha_api(args, img_bytes)
    raise WarError(f"captcha mode tidak dikenal: {args.captcha_mode}")


def solve_captcha_prompt(args: argparse.Namespace, img_bytes: bytes) -> str:
    _ensure_dir(args.out_dir)
    path = os.path.join(args.out_dir, "captcha_terakhir.jpg")
    with open(path, "wb") as f:
        f.write(img_bytes)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    log(f"captcha image -> {path}")
    try:
        code = input("  masukkan kode captcha: ").strip()
    except EOFError:
        raise WarError("tidak ada input captcha (stdin non-interaktif)")
    return re.sub(r"\s+", "", code)


def solve_captcha_ocr(img_bytes: bytes) -> str:
    if not shutil.which("tesseract"):
        raise WarError("tesseract tidak terpasang")
    try:
        from PIL import Image
    except ImportError:
        raise WarError("PIL (Pillow) tidak terpasang")
    try:
        im = Image.open(io.BytesIO(img_bytes)).convert("L")
    except Exception as exc:
        raise WarError(f"gambar captcha tidak bisa dibaca: {exc}")
    candidates: dict[str, int] = {}
    for scale in (5, 8):
        big = im.resize((im.width * scale, im.height * scale), Image.LANCZOS)
        for th in (None, 120, 140, 160, 180):
            x = big if th is None else big.point(lambda p: 0 if p < th else 255)
            try:
                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                    x.save(tmp.name)
                    path = tmp.name
            except OSError:
                continue
            try:
                out = subprocess.run(
                    ["tesseract", path, "-", "--psm", "7",
                     "-c", "tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"],
                    capture_output=True, text=True, timeout=20,
                ).stdout
            except (OSError, subprocess.SubprocessError):
                out = ""
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
            guess = re.sub(r"[^A-Za-z0-9]", "", out or "")
            if guess:
                candidates[guess] = candidates.get(guess, 0) + 1
    fives = [g for g in candidates if len(g) == 5]
    if fives:
        return max(fives, key=lambda g: candidates[g])
    if candidates:
        return max(candidates, key=lambda g: candidates[g])[:5]
    raise WarError("OCR tidak menghasilkan kandidat (coba mode prompt)")


def solve_captcha_api(args: argparse.Namespace, img_bytes: bytes) -> str:
    key = args.captcha_api_key or os.environ.get("TWO_CAPTCHA_KEY", "")
    if not key:
        raise WarError("TWO_CAPTCHA_KEY / --captcha-api-key kosong")
    b64 = base64.b64encode(img_bytes).decode()
    try:
        r = requests.post("https://2captcha.com/in.php", data={
            "key": key, "method": "base64", "body": b64, "json": 1,
        }, timeout=30)
        j = r.json()
    except (requests.RequestException, ValueError) as exc:
        raise WarError(f"2captcha in.php gagal: {exc}")
    if int(j.get("status", 0)) != 1:
        raise WarError("2captcha in.php ditolak: " + str(j.get("request", ""))[:100])
    req_id = str(j.get("request"))
    deadline = time.time() + 90
    while time.time() < deadline:
        time.sleep(4)
        try:
            jj = requests.get("https://2captcha.com/res.php", params={
                "key": key, "action": "get", "id": req_id, "json": 1,
            }, timeout=30).json()
        except (requests.RequestException, ValueError):
            continue
        if int(jj.get("status", 0)) == 1:
            return re.sub(r"\s+", "", str(jj.get("request", "")))
        req = str(jj.get("request", ""))
        if req.startswith("ERROR"):
            raise WarError("2captcha: " + req[:100])
    raise WarError("2captcha image timeout")


# ---------------------------------------------------------------------------
# Solver Turnstile
# ---------------------------------------------------------------------------

def solve_turnstile_2captcha(key: str) -> str:
    if not key:
        raise WarError("TWO_CAPTCHA_KEY / --turnstile-api-key kosong")
    payload = {
        "clientKey": key,
        "task": {
            "type": "TurnstileTaskProxyless",
            "websiteURL": PAGE,
            "websiteKey": SITEKEY,
        },
    }
    try:
        r = requests.post("https://2captcha.com/createTask", json=payload, timeout=30)
        j = r.json()
    except (requests.RequestException, ValueError) as exc:
        raise WarError(f"2captcha createTask gagal: {exc}")
    if int(j.get("errorId", 1)) != 0:
        raise WarError("2captcha createTask: " + str(j.get("errorDescription") or j)[:120])
    task_id = j.get("taskId")
    deadline = time.time() + 150
    while time.time() < deadline:
        time.sleep(4)
        try:
            jj = requests.post("https://2captcha.com/getTaskResult", json={
                "clientKey": key, "taskId": task_id,
            }, timeout=30).json()
        except (requests.RequestException, ValueError):
            continue
        st = jj.get("status")
        if st == "ready":
            token = str((jj.get("solution") or {}).get("token") or "")
            if token:
                return token
            raise WarError("2captcha: solution tanpa token")
        if st == "processing":
            continue
        if int(jj.get("errorId", 0)) != 0:
            raise WarError("2captcha getTaskResult: " + str(jj.get("errorDescription") or jj)[:120])
    raise WarError("2captcha Turnstile timeout")


def get_turnstile_token(args: argparse.Namespace, state: dict[str, Any]) -> str:
    static = (args.turnstile_token or "").strip()
    if not static and args.turnstile_token_file:
        p = Path(args.turnstile_token_file)
        if p.exists():
            static = p.read_text(encoding="utf-8").strip()
    if static:
        if state.get("static_token_spent"):
            raise WarError("token Turnstile statis sudah dipakai (single-use); sediakan token baru")
        return static
    if args.turnstile_cmd:
        try:
            r = subprocess.run(args.turnstile_cmd, shell=True, capture_output=True, text=True,
                               timeout=args.turnstile_cmd_timeout)
        except subprocess.TimeoutExpired:
            raise WarError("turnstile-cmd timeout")
        if r.returncode != 0:
            raise WarError(f"turnstile-cmd exit {r.returncode}: {(r.stderr or '').strip()[:120]}")
        for line in (r.stdout or "").splitlines():
            if line.strip():
                return line.strip()
        raise WarError("turnstile-cmd tidak mencetak token")
    if args.turnstile_api:
        return solve_turnstile_2captcha(args.turnstile_api_key or os.environ.get("TWO_CAPTCHA_KEY", ""))
    return ""


# ---------------------------------------------------------------------------
# Eksekusi
# ---------------------------------------------------------------------------

def _ensure_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def save_artifact(args: argparse.Namespace, attempt: int, resp: requests.Response,
                  meta: dict[str, Any]) -> None:
    try:
        _ensure_dir(args.out_dir)
        stamp = datetime.now(WIB).strftime("%Y%m%d_%H%M%S")
        base = os.path.join(args.out_dir, f"save_{stamp}_a{attempt}")
        for suffix, content in ((".html", resp.text), (".meta.json", json.dumps(meta, indent=1))):
            path = base + suffix
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except OSError as exc:
        log(f"catatan: gagal simpan artefak mentah: {exc}")


def execute_war(war: War, args: argparse.Namespace) -> int:
    deadline = time.time() + args.deadline_minutes * 60

    def rows_now() -> int | None:
        try:
            return count_riwayat_rows(war.call(lambda c: c.riwayat()))
        except WarError as exc:
            log(f"cek riwayat gagal: {exc}")
            return None

    baseline = rows_now()
    if baseline is None:
        baseline = 0
    log(f"riwayat awal: {baseline} baris | deadline {args.deadline_minutes:.0f} menit | maks {args.attempts} percobaan")

    state: dict[str, Any] = {"static_token_spent": False}
    attempt = 0
    warned_no_token = False

    while attempt < args.attempts and time.time() < deadline:
        # 1) Tunggu opsi tanggal enabled yang cocok dengan preferensi lokasi.
        found: tuple[dict[str, str], list[Option], str, Option] | None = None
        last_note = 0.0
        while time.time() < deadline:
            try:
                html = war.call(lambda c: c.get_page())
            except SessionExpired:
                raise
            except WarError as exc:
                log(f"poll error: {exc}")
                time.sleep(max(0.2, args.poll))
                continue
            fields, opts, cap_t = parse_page(html)
            opt = pick_option(opts, args.lokasi)
            if opt:
                found = (fields, opts, cap_t, opt)
                break
            now = time.time()
            if now - last_note >= 5:
                en = sum(1 for o in opts if not o.disabled)
                log(f"menunggu slot ... (opsi {len(opts)}, enabled {en})")
                last_note = now
            time.sleep(max(0.05, args.poll))
        if not found:
            log("timeout menunggu slot enabled.")
            return 2
        _fields, _opts, cap_t, opt = found

        attempt += 1
        log(f"percobaan {attempt}/{args.attempts}: {opt.date} | {opt.loc} (sisa kuota {opt.kuota})")

        # 2) Token Turnstile (bisa lama -> ambil sebelum render ulang halaman).
        try:
            token = get_turnstile_token(args, state)
        except WarError as exc:
            log(f"gagal mendapatkan token Turnstile: {exc}")
            return 1
        if not token and not warned_no_token:
            warned_no_token = True
            log("catatan: tanpa token Turnstile; /save akan ditolak server ('Lengkapi captcha dengan baik.')")

        # 3) Render ulang: fields, tanggal opaque, opsi, dan captcha dari render yang sama.
        html = war.call(lambda c: c.get_page())
        fields, opts, cap_t = parse_page(html)
        opt2 = pick_option(opts, args.lokasi)
        if not opt2:
            log("  slot enabled tidak ada lagi di render ulang; kembali menunggu ...")
            continue
        if opt2.value != opt.value:
            log(f"  opsi berganti ke {opt2.date} | {opt2.loc} (sisa kuota {opt2.kuota})")
        opt = opt2

        # 4) Captcha kustom -> validate_captcha.
        t_param = cap_t or str(int(time.time() * 1000))
        try:
            img = war.call(lambda c: c.get_captcha(t_param))
        except WarError as exc:
            log(f"  gagal ambil captcha: {exc}")
            continue
        try:
            code = solve_captcha(args, img)
        except WarError as exc:
            log(f"  captcha gagal di-solve: {exc}")
            continue
        if not code:
            log("  kode captcha kosong; ulangi")
            continue
        try:
            vr = war.call(lambda c: c.validate_captcha(code))
        except WarError as exc:
            log(f"  validate_captcha error: {exc}")
            continue
        if str(vr.get("status")) != "ok":
            msg = str(vr.get("message") or vr)[:160]
            log(f"  captcha ditolak: {msg}")
            continue
        log("  captcha valid; kirim /save ...")

        # 5) POST /save multipart + cf-turnstile-response.
        try:
            resp = war.call(lambda c: c.save(fields, opt.value, token))
        except WarError as exc:
            log(f"  /save error: {exc}")
            continue
        if token and (args.turnstile_token or args.turnstile_token_file):
            state["static_token_spent"] = True

        msgs = extract_toastr(resp.text)
        final_path = urlparse(resp.url).path
        log(f"  /save -> HTTP {resp.status_code}, final={final_path}")
        if msgs:
            log("  pesan server: " + " | ".join(msgs))
        save_artifact(args, attempt, resp, {
            "time_wib": now_wib(),
            "attempt": attempt,
            "option": f"{opt.date} | {opt.loc}",
            "sisa_kuota": opt.kuota,
            "status": resp.status_code,
            "final_path": final_path,
            "toastr": msgs,
            "turnstile_sent": bool(token),
            "captcha_mode": args.captcha_mode,
            "riwayat_baseline": baseline,
        })

        # 6) Verifikasi lewat riwayat.
        rows = rows_now()
        if rows is not None and rows > baseline:
            log(f"  SUKSES: riwayat {baseline} -> {rows} baris")
            return 0
        log(f"  belum ada tiket baru (riwayat {rows if rows is not None else '?'} baris); lanjut ...")
        if state.get("static_token_spent"):
            log("token Turnstile statis sudah terpakai (single-use); berikan token baru untuk percobaan berikutnya.")
            return 1

    log("selesai tanpa sukses.")
    return 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Bot war pendaftaran Makanan Sehat UNDIP (endpoint langsung + sesi SSO otomatis).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Contoh:\n"
            "  python3 makanansehat_war.py --auto-login --dry-run\n"
            "  python3 makanansehat_war.py --auto-login --execute --lokasi 'Student Center' \\\n"
            "      --captcha-mode prompt --turnstile-token-file \"$DIPSMBG_STATE_DIR/tokens_live.txt\"\n"
        ),
    )
    p.add_argument("--cookie", help="string cookie form 'a=b; c=d'")
    p.add_argument("--cookie-file", default=state_path("cookie_line.txt"))
    p.add_argument("--state", default=state_path("state_form.json"))
    p.add_argument("--auto-login", action="store_true",
                   help="jalankan form_cookie.js (login SSO otomatis) bila cookie tidak ada/kedaluwarsa")
    p.add_argument("--creds-file", default=state_path("creds.env"))
    p.add_argument("--login-timeout", type=float, default=240.0)
    p.add_argument("--dry-run", action="store_true", help="tampilkan opsi tanggal tanpa POST (default)")
    p.add_argument("--execute", action="store_true", help="jalankan war (POST validate_captcha + /save)")
    p.add_argument("--lokasi", action="append", default=[],
                   help="preferensi lokasi (boleh berulang; urutan = prioritas; substring case-insensitive)")
    p.add_argument("--captcha-mode", choices=["prompt", "ocr", "api"], default="prompt")
    p.add_argument("--captcha-api-key", default=os.environ.get("TWO_CAPTCHA_KEY", ""))
    p.add_argument("--turnstile-token", default="", help="token cf-turnstile-response (sekali pakai)")
    p.add_argument("--turnstile-token-file", default="")
    p.add_argument("--turnstile-cmd", default="",
                   help="perintah shell yang mencetak token Turnstile di stdout (dipanggil tiap percobaan)")
    p.add_argument("--turnstile-cmd-timeout", type=float, default=120.0)
    p.add_argument("--turnstile-api", action="store_true",
                   help="solve Turnstile via 2captcha TurnstileTaskProxyless (butuh key)")
    p.add_argument("--turnstile-api-key", default=os.environ.get("TWO_CAPTCHA_KEY", ""))
    p.add_argument("--poll", type=float, default=0.35, help="interval polling detik (default 0.35)")
    p.add_argument("--deadline-minutes", type=float, default=65.0)
    p.add_argument("--attempts", type=int, default=8)
    p.add_argument("--out-dir", default=state_path("results"))
    return p


def run(args: argparse.Namespace) -> int:
    if args.execute and args.dry_run:
        raise SystemExit("Pilih salah satu: --dry-run atau --execute.")

    client = make_client(args)
    html = ""
    for attempt in range(2):
        try:
            html = client.get_page()
            break
        except SessionExpired as exc:
            if not args.auto_login or attempt == 1:
                raise SystemExit(f"{exc} (gunakan --auto-login untuk login ulang otomatis)")
            log("sesi form tidak valid; login ulang otomatis ...")
            do_login(args)
            client = make_client(args, allow_login=False)

    fields, opts, _cap_t = parse_page(html)
    en = [o for o in opts if not o.disabled]
    log(f"GET {PAGE_PATH}: form OK | field={len(fields)} | opsi tanggal={len(opts)} | enabled={len(en)}")

    if args.dry_run or not args.execute:
        if args.lokasi:
            log("preferensi lokasi: " + " > ".join(args.lokasi))
        for i, o in enumerate(opts):
            kuota = "" if o.kuota is None else f" | sisa kuota {o.kuota}"
            tail = " | sudah lewat jadwal" if o.expired else ""
            log(f"  [{i:2d}] {'DIS' if o.disabled else 'EN '} {o.date} | {o.loc}{kuota}{tail}")
        sel = pick_option(opts, args.lokasi)
        if sel:
            log(f"-> kandidat terpilih: {sel.date} | {sel.loc} (sisa kuota {sel.kuota})")
        elif not en:
            log("-> belum ada opsi enabled (di luar jendela 10:00-11:00 WIB / jadwal belum terbit)")
        else:
            log("-> ada opsi enabled tetapi tidak ada yang cocok dengan --lokasi")
        return 0

    war = War(args, client)
    return execute_war(war, args)


def main() -> int:
    args = build_parser().parse_args()
    try:
        return run(args)
    except KeyboardInterrupt:
        log("dihentikan manual.")
        return 130
    except SessionExpired as exc:
        log(str(exc))
        return 3
    except WarError as exc:
        log(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
