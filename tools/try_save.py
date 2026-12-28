#!/usr/bin/env python3
"""try_save.py — uji terkontrol POST /makanansehat/pendaftaran/save (akun uji sendiri).

Default TIDAK mengirim POST. Mode:
  --dry-run        parse halaman, tampilkan opsi tanggal (tanpa nilai form/PII), tidak POST
  --post           kirim POST multipart ke /save dengan field dari halaman + tanggal terpilih
  --riwayat        cek tabel riwayat setelah POST

Pilihan tanggal (--tanggal):
  auto         opsi enabled pertama di halaman (butuh jendela 10:00-11:00 WIB)
  index:N      opsi ke-N dari daftar <option> (0-based, termasuk yang disabled)
  literal:STR  pakai nilai STR apa adanya
  raw:VALUE    pakai VALUE base64-like apa adanya

Contoh:
  python3 tools/try_save.py --dry-run
  python3 tools/try_save.py --post --tanggal index:8
  python3 tools/try_save.py --post --tanggal auto

Catatan:
- Tidak mencetak nama/NIM/telepon/cookie. Output hanya status, panjang field, potongan pesan error.
- State default: $DIPSMBG_STATE_DIR/state_form.json (~/.local/state/dipsmbg/state_form.json).
- Respons mentah disimpan ke $OUT_DIR (default $DIPSMBG_STATE_DIR/results/captcha_solver_test) — jangan di-commit.
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone, timedelta

import requests

from paths import state_path

BASE = "https://form.undip.ac.id"
PAGE = BASE + "/makanansehat/pendaftaran"
SAVE = BASE + "/makanansehat/pendaftaran/save"
RIWAYAT = BASE + "/makanansehat/pendaftaran/riwayat"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
WIB = timezone(timedelta(hours=7))


def now_wib():
    return datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S WIB")


def load_session(state_path):
    st = json.load(open(state_path))
    s = requests.Session()
    s.headers.update({
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
    })
    n = 0
    for c in st.get("cookies", []):
        if c["domain"].lstrip(".") == "form.undip.ac.id":
            s.cookies.set(c["name"], c["value"], domain=c["domain"], path=c.get("path", "/"))
            n += 1
    if not any(c.name == "form_app_session" for c in s.cookies):
        sys.exit("ERR: form_app_session tidak ada di state; refresh sesi dulu")
    return s, n


def parse_form(html):
    m = re.search(r'<form id="reg_ddart_covid".*?</form>', html, re.S)
    if not m:
        sys.exit("ERR: form #reg_ddart_covid tidak ditemukan (sesi kedaluwarsa?)")
    seg = m.group(0)
    fields = {}
    for name, attrs in re.findall(r"<(input|select|textarea)\b([^>]*)>", seg):
        nm = re.search(r'name="([^"]*)"', attrs)
        if not nm:
            continue
        nm = nm.group(1)
        if nm == "tanggal":
            continue
        val = re.search(r'value="([^"]*)"', attrs)
        fields[nm] = val.group(1) if val else ""
    opts = []
    sm = re.search(r'<select[^>]*name="tanggal"[^>]*>(.*?)</select>', seg, re.S)
    if sm:
        for v, attrs, txt in re.findall(r'<option\s+value="([^"]*)"([^>]*)>(.*?)</option>', sm.group(1), re.S):
            if not v:
                continue
            clean = " ".join(re.sub(r"<[^>]+>", " ", txt).split())
            opts.append({
                "value": v,
                "disabled": "disabled" in attrs,
                "label": clean[:160],
            })
    return fields, opts


def pick_tanggal(opts, how):
    if how.startswith("literal:"):
        return {"value": how[len("literal:"):], "label": "(literal)", "disabled": None}
    if how.startswith("raw:"):
        return {"value": how[len("raw:"):], "label": "(raw)", "disabled": None}
    if how == "auto":
        en = [o for o in opts if not o["disabled"]]
        if not en:
            sys.exit("Tidak ada opsi tanggal enabled (di luar jendela 10:00-11:00 WIB atau jadwal belum terbit)")
        return en[0]
    if how.startswith("index:"):
        i = int(how.split(":", 1)[1])
        if i >= len(opts):
            sys.exit(f"index {i} di luar jumlah opsi ({len(opts)})")
        return opts[i]
    sys.exit(f"--tanggal tidak dikenal: {how}")


def sanitize_msg(text, limit=400):
    """Buang tag, rapikan spasi; jangan sampai memuat PII (dipotong pendek)."""
    t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", text, flags=re.S)
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit]


def find_alerts(html):
    out = []
    for pat in (r'class="alert[^"]*"[^>]*>(.*?)</div>',
                r'class="[^"]*swal[^"]*"[^>]*>(.*?)</div>'):
        for m in re.finditer(pat, html, re.S):
            t = sanitize_msg(m.group(1), 300)
            if t:
                out.append(t)
    return out[:6]


def card_fingerprint(html):
    """Cari penanda sukses/gagal umum tanpa mencetak isi halaman."""
    keys = ["berhasil", "gagal", "kesalahan", "error", "captcha", "turnstile",
            "kuota", "sudah mendaftar", "belum", "di luar", "jam", "lewat"]
    low = html.lower()
    return {k: low.count(k) for k in keys if low.count(k)}


def show_state(s, out_dir=None):
    r = s.get(PAGE, timeout=30)
    fields, opts = parse_form(r.text)
    en = [o for o in opts if not o["disabled"]]
    print(f"[{now_wib()}] GET {PAGE} -> {r.status_code} ({len(r.content)} B)")
    print("field:", {k: len(v) for k, v in fields.items()})
    print(f"opsi tanggal: total {len(opts)}, enabled {len(en)}")
    for i, o in enumerate(opts):
        print(f"  [{i}] {'DIS' if o['disabled'] else 'EN '} {o['label']} (len {len(o['value'])})")
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        open(os.path.join(out_dir, "page.html"), "w").write(r.text)
    return r, fields, opts


def check_riwayat(s, out_dir=None):
    r = s.get(RIWAYAT, timeout=30)
    tables = re.findall(r"<table.*?</table>", r.text, re.S)
    rows = 0
    for t in tables:
        rows += len(re.findall(r"<tr\b", t))
    print(f"[{now_wib()}] GET riwayat -> {r.status_code}, tabel={len(tables)}, baris(termasuk header)={rows}")
    if out_dir:
        open(os.path.join(out_dir, "riwayat_after.html"), "w").write(r.text)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default=os.environ.get("STATE", state_path("state_form.json")))
    ap.add_argument("--out-dir", default=os.environ.get("OUT_DIR", state_path("results", "try_save")))
    ap.add_argument("--tanggal", default="auto",
                    help="auto | index:N | literal:STR | raw:B64")
    ap.add_argument("--post", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--riwayat", action="store_true")
    ap.add_argument("--turnstile", default="", help="nilai cf-turnstile-response (default kosong)")
    ap.add_argument("--captcha", action="store_true", help="sertakan field captcha_input kosong (default tidak)")
    args = ap.parse_args()
    if not args.post and not args.dry_run and not args.riwayat:
        ap.error("pilih --dry-run, --post, atau --riwayat")

    os.makedirs(args.out_dir, exist_ok=True)
    s, nc = load_session(args.state)
    print(f"[{now_wib()}] state OK, cookie form={nc}")

    r, fields, opts = show_state(s, args.out_dir)
    if args.dry_run and not args.post:
        return

    if args.post:
        t = pick_tanggal(opts, args.tanggal)
        if t["disabled"]:
            print(f"CATATAN: opsi terpilih DISABLED di UI -> {t['label']}")
        data = dict(fields)
        data["tanggal"] = t["value"]
        if args.captcha:
            data["captcha_input"] = ""
        if args.turnstile:
            data["cf-turnstile-response"] = args.turnstile
        files = {}
        # multipart/form-data seperti submit browser; field teks sebagai bagian form
        files = {k: (None, v) for k, v in data.items()}
        print(f"[{now_wib()}] POST {SAVE} (tanggal {t['label']}, cf-turnstile-response={'ada' if args.turnstile else 'tidak'}, captcha={'ada' if args.captcha else 'tidak'})")
        t0 = time.time()
        pr = s.post(SAVE, files=files, timeout=40, allow_redirects=True,
                    headers={"Referer": PAGE, "Origin": BASE})
        ms = int((time.time() - t0) * 1000)
        stamp = datetime.now(WIB).strftime("%Y%m%d_%H%M%S")
        open(os.path.join(args.out_dir, f"save_response_{stamp}.html"), "w").write(pr.text)
        open(os.path.join(args.out_dir, f"save_response_{stamp}.meta.json"), "w").write(json.dumps({
            "time_wib": now_wib(), "status": pr.status_code,
            "final_url": pr.url.split("?")[0], "ms": ms,
            "redirects": [(h.status_code, h.headers.get("Location", "")[:200]) for h in pr.history],
            "request_turnstile": bool(args.turnstile), "request_captcha": bool(args.captcha),
            "tanggal_disabled_in_ui": t["disabled"], "tanggal_label": t["label"],
            "content_type": pr.headers.get("content-type", ""),
        }, indent=1))
        print(f"[{now_wib()}] respons: status={pr.status_code} final={pr.url.split('?')[0]} ({len(pr.content)} B, {ms} ms)")
        for code, loc in [(h.status_code, h.headers.get("Location", "")) for h in pr.history]:
            print(f"  redirect {code} -> {loc[:160]}")
        alerts = find_alerts(pr.text)
        if alerts:
            print("  alert:", alerts)
        print("  finger:", card_fingerprint(pr.text))
        if pr.url.split("?")[0] != SAVE:
            print("  (redirected away from /save — kemungkinan diproses)")
        else:
            print("  (tetap di /save — kemungkinan ditolak / validasi gagal)")

    if args.riwayat or args.post:
        check_riwayat(s, args.out_dir)


if __name__ == "__main__":
    main()
