#!/usr/bin/env python3
"""makanansehat_live.py — runner war Makanan Sehat UNDIP dengan captcha solver otomatis.

Alur (teruji otomatis 28 Des 2026):
  1. Pre-validasi captcha SEBELUM 10:00 (loop ddddocr -> validate_captcha sampai ok).
     Flag validasi di sesi bertahan >= 29 dtk dan tidak ter-reset oleh GET halaman.
  2. Poll GET /makanansehat/pendaftaran sejak 10:00:00 (interval 0.12 dtk) sampai
     opsi enabled yang cocok --lokasi muncul (opsi terbit tepat pukul 10:00 WIB).
  3. POST /save multipart memakai `tanggal` dari render terbaru + token Turnstile
     hasil browser headed (lihat turnstile_get.js). Cek riwayat: baris bertambah
     = tiket berhasil dibuat.
  4. Bila gagal (captcha/turnstile), cepat re-validate captcha + pakai token
     cadangan berikutnya, lalu POST ulang.

Tidak mencetak PII (nama/NIM/telepon), cookie, maupun token/nilai `tanggal`.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import makanansehat_war as W  # noqa: E402
from captcha_solver import CaptchaSolver  # noqa: E402
from paths import state_path  # noqa: E402

WIB = timezone(timedelta(hours=7))
TOKEN_GETTER = str(SCRIPT_DIR / "turnstile_get.js")


def find_chrome() -> str:
    """Cari binary Chromium: CHROME_BIN -> cache Playwright -> binary sistem."""
    env = os.environ.get("CHROME_BIN", "").strip()
    if env and pathlib.Path(env).exists():
        return env
    root = pathlib.Path.home() / ".cache" / "ms-playwright"
    try:
        for d in sorted(root.glob("chromium-*"), reverse=True):
            for rel in ("chrome-linux64/chrome", "chrome-linux/chrome"):
                p = d / rel
                if p.exists():
                    return str(p)
    except OSError:
        pass
    for cand in ("/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome"):
        if pathlib.Path(cand).exists():
            return cand
    return ""


FOUND_CHROME = find_chrome()


def log(msg: str) -> None:
    print(f"[{datetime.now(WIB).strftime('%H:%M:%S.%f')[:-3]}] {msg}", flush=True)


def now_wib() -> datetime:
    return datetime.now(WIB)


def parse_hms(value: str) -> datetime:
    """'HH:MM:SS' (boleh ada koma.fff) -> datetime hari ini WIB."""
    if not value:
        return now_wib()
    m = re.fullmatch(r"(\d{1,2}):(\d{2}):(\d{2})(?:\.(\d{1,3}))?", value.strip())
    if not m:
        raise SystemExit(f"format waktu salah: {value!r} (pakai HH:MM:SS)")
    hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3))
    frac = int((m.group(4) or "0").ljust(3, "0"))
    n = now_wib()
    return n.replace(hour=hh, minute=mm, second=ss, microsecond=frac * 1000)


def sleep_until(target: datetime) -> None:
    while True:
        remain = (target - now_wib()).total_seconds()
        if remain <= 0:
            return
        time.sleep(min(remain, 0.25))


def read_cookie_line(path: str) -> dict[str, str]:
    p = pathlib.Path(path)
    if not p.exists():
        raise SystemExit(f"cookie file tidak ada: {path}")
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            ck = W.parse_cookie_line(line)
            if "form_app_session" in ck:
                return ck
    raise SystemExit(f"cookie form_app_session tidak ditemukan di {path}")


def relogin(args: argparse.Namespace) -> None:
    script = SCRIPT_DIR / "form_cookie.js"
    env = os.environ.copy()
    if args.creds_file and pathlib.Path(args.creds_file).exists():
        env.update(W.parse_creds_file(args.creds_file))
    if "CHROME_BIN" not in env and FOUND_CHROME:
        env["CHROME_BIN"] = FOUND_CHROME
    log("sesi kedaluwarsa -> login ulang via form_cookie.js ...")
    r = subprocess.run(
        ["node", str(script), "--out", args.state, "--cookie-file", args.cookie_file],
        env=env, capture_output=True, text=True, timeout=args.login_timeout,
    )
    if r.returncode != 0:
        raise SystemExit(f"login ulang gagal (exit {r.returncode}): {(r.stderr or r.stdout)[-200:]}")
    log("login ulang OK")


def make_client(args: argparse.Namespace) -> W.FormClient:
    return W.FormClient(read_cookie_line(args.cookie_file))


def prevalidate_captcha(client: W.FormClient, solver: CaptchaSolver,
                       max_attempts: int = 25, deadline_ts: float | None = None) -> tuple[bool, int]:
    """Loop: ambil gambar captcha baru -> ddddocr -> validate_captcha sampai status ok."""
    t0 = time.time()
    for attempt in range(1, max_attempts + 1):
        if deadline_ts and time.time() > deadline_ts:
            break
        img = client.get_captcha(str(int(time.time() * 1000)))
        cands = solver.candidates(img, limit=2)
        if not cands:
            log(f"  captcha #{attempt}: solver tidak menghasilkan kandidat valid")
            continue
        for cand in cands:
            try:
                vr = client.validate_captcha(cand)
            except W.WarError as exc:
                log(f"  captcha #{attempt}: error {str(exc)[:80]}")
                continue
            if str(vr.get("status")) == "ok":
                log(f"  captcha VALID pada percobaan {attempt} ({time.time() - t0:.2f} dtk)")
                return True, attempt
            msg = str(vr.get("message") or "")[:80]
            log(f"  captcha #{attempt}: ditolak ({msg})")
            break  # gambar dianggap hangus, ambil gambar baru
        time.sleep(0.03)
    return False, attempt if 'attempt' in locals() else 0


def read_tokens(path: str) -> list[str]:
    p = pathlib.Path(path)
    if not p.exists():
        return []
    return [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.startswith("#")]


def gen_fresh_token(args: argparse.Namespace, out_path: str) -> str:
    env = os.environ.copy()
    if "CHROME_BIN" not in env and FOUND_CHROME:
        env["CHROME_BIN"] = FOUND_CHROME
    if "DISPLAY" not in env and pathlib.Path("/tmp/.X11-unix/X0").exists():
        env["DISPLAY"] = ":0"
    log("token cadangan habis -> generate token Turnstile baru (browser headed) ...")
    r = subprocess.run(
        ["node", TOKEN_GETTER, "--out", out_path, "--timeout", str(args.token_gen_timeout),
         "--state", args.state],
        env=env, capture_output=True, text=True, timeout=args.token_gen_timeout + 30,
    )
    if r.returncode != 0:
        log("  generate token gagal: " + (r.stderr or r.stdout)[-150:])
        return ""
    lines = read_tokens(out_path)
    return lines[-1] if lines else ""


def count_rows(client: W.FormClient) -> int | None:
    try:
        return W.count_riwayat_rows(client.riwayat())
    except Exception as exc:  # noqa: BLE001
        log(f"  cek riwayat gagal: {str(exc)[:80]}")
        return None


def save_result(args: argparse.Namespace, payload: dict) -> str:
    outdir = pathlib.Path(args.out_dir)
    outdir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(outdir, 0o700)
    except OSError:
        pass
    path = outdir / f"live_{now_wib().strftime('%Y%m%d_%H%M%S')}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return str(path)


def main() -> int:
    ap = argparse.ArgumentParser(description="Runner war Makanan Sehat UNDIP (captcha solver otomatis).")
    ap.add_argument("--lokasi", action="append", default=[],
                    help="substring lokasi (boleh berulang, urutan prioritas); default Auditorium Imam Bardjo")
    ap.add_argument("--cookie-file", default=state_path("cookie_line.txt"))
    ap.add_argument("--state", default=state_path("state_form.json"))
    ap.add_argument("--creds-file", default=state_path("creds.env"))
    ap.add_argument("--tokens-file", default=state_path("tokens_live.txt"))
    ap.add_argument("--prevalidate-at", default="", help="HH:MM:SS WIB; kosong = langsung")
    ap.add_argument("--poll-from", default="", help="HH:MM:SS WIB; kosong = setelah prevalidasi")
    ap.add_argument("--deadline", default="", help="HH:MM:SS WIB; kosong = poll-start + deadline-seconds")
    ap.add_argument("--deadline-seconds", type=float, default=300.0)
    ap.add_argument("--poll", type=float, default=0.12)
    ap.add_argument("--max-attempts", type=int, default=8)
    ap.add_argument("--captcha-max-attempts", type=int, default=25)
    ap.add_argument("--prevalidate-only", action="store_true")
    ap.add_argument("--allow-token-gen", action="store_true",
                    help="generate token Turnstile baru via browser bila cadangan habis")
    ap.add_argument("--token-gen-timeout", type=float, default=45.0)
    ap.add_argument("--login-timeout", type=float, default=240.0)
    ap.add_argument("--out-dir", default=state_path("results"))
    args = ap.parse_args()
    if not args.lokasi:
        args.lokasi = ["Auditorium Imam Bardjo"]

    solver = CaptchaSolver()
    client = make_client(args)
    result: dict = {
        "tanggal": now_wib().strftime("%Y-%m-%d"),
        "zona": "WIB",
        "lokasi_preferensi": args.lokasi,
        "events": [],
    }

    baseline = count_rows(client)
    log(f"sesi OK | riwayat awal: {baseline} baris | preferensi lokasi: {' > '.join(args.lokasi)}")

    # 1) Pre-validasi captcha
    if args.prevalidate_at:
        target = parse_hms(args.prevalidate_at)
        if (target - now_wib()).total_seconds() > 0:
            log(f"menunggu pre-validasi captcha sampai {args.prevalidate_at} WIB ...")
            sleep_until(target)
    t_pv = time.time()
    ok, pv_attempts = prevalidate_captcha(
        client, solver, max_attempts=args.captcha_max_attempts,
        deadline_ts=(parse_hms(args.deadline).timestamp()
                     if args.deadline else time.time() + args.deadline_seconds + 60),
    )
    result["prevalidate"] = {"ok": ok, "attempts": pv_attempts,
                             "duration_s": round(time.time() - t_pv, 2)}
    if not ok:
        log("GAGAL pre-validasi captcha")
        save_result(args, result)
        return 1
    if args.prevalidate_only:
        log("prevalidate-only selesai (flag captcha valid di sesi).")
        return 0

    # 2) Poll halaman sampai opsi enabled cocok
    if args.poll_from:
        target = parse_hms(args.poll_from)
        if (target - now_wib()).total_seconds() > 0:
            log(f"menunggu jendela poll sampai {args.poll_from} WIB ...")
            sleep_until(target)
    poll_start_ts = time.time()
    deadline_ts = (parse_hms(args.deadline).timestamp() if args.deadline
                   else poll_start_ts + args.deadline_seconds)
    poll_started = now_wib()
    found = None
    req_count = 0
    last_log = 0.0
    while time.time() < deadline_ts:
        try:
            html = client.get_page()
        except W.SessionExpired:
            try:
                relogin(args)
                client = make_client(args)
            except SystemExit as exc:
                log(str(exc))
                result["error"] = "session_expired_relogin_failed"
                save_result(args, result)
                return 3
            continue
        except W.WarError as exc:
            log(f"poll error: {str(exc)[:100]}")
            time.sleep(max(args.poll, 0.2))
            continue
        req_count += 1
        try:
            fields, opts, cap_t = W.parse_page(html)
        except W.WarError as exc:
            log(f"parse error: {str(exc)[:100]}")
            time.sleep(max(args.poll, 0.2))
            continue
        opt = W.pick_option(opts, args.lokasi)
        if opt:
            found = (fields, opts, opt, html)
            break
        now = time.time()
        if now - last_log >= 3.0:
            en = sum(1 for o in opts if not o.disabled)
            log(f"menunggu opsi enabled ... (req {req_count}, opsi {len(opts)}, enabled {en})")
            last_log = now
        time.sleep(max(0.02, args.poll))

    if not found:
        log("timeout: opsi enabled yang cocok tidak muncul sampai deadline")
        result["error"] = "no_enabled_option"
        result["poll"] = {"requests": req_count, "start": poll_started.isoformat()}
        save_result(args, result)
        return 2

    fields, opts, opt, html = found
    t_found = time.time()
    log(f"SLOT DITEMUKAN (+{t_found - poll_start_ts:.2f} dtk dari poll start, req {req_count}): "
        f"{opt.date} | {opt.loc} | sisa kuota {opt.kuota}")
    result["poll"] = {"requests": req_count, "start": poll_started.isoformat(),
                      "found_at": now_wib().isoformat(),
                      "found_offset_s": round(t_found - poll_start_ts, 2)}
    result["option"] = {"date": opt.date, "loc": opt.loc, "kuota": opt.kuota}

    # 3) Submit + retry
    tokens = read_tokens(args.tokens_file)
    log(f"token Turnstile tersedia: {len(tokens)}")
    tok_idx = 0
    attempts_log: list[dict] = []
    success = False
    attempt = 0
    while attempt < args.max_attempts and time.time() < deadline_ts:
        attempt += 1
        if tok_idx < len(tokens):
            token = tokens[tok_idx]
        elif args.allow_token_gen:
            token = gen_fresh_token(args, str(pathlib.Path(args.tokens_file).with_suffix(".extra.txt")))
            if token:
                tokens.append(token)
        else:
            token = ""
        if not token:
            log("token Turnstile habis; tidak ada cadangan (pakai --allow-token-gen)")
            break
        tok_idx += 1

        t0 = time.time()
        try:
            resp = client.save(fields, opt.value, token)
        except W.WarError as exc:
            log(f"  /save #{attempt} error: {str(exc)[:120]}")
            attempts_log.append({"attempt": attempt, "error": str(exc)[:120]})
            continue
        msgs = W.extract_toastr(resp.text)
        rows = count_rows(client)
        entry = {
            "attempt": attempt,
            "time": now_wib().strftime("%H:%M:%S.%f")[:-3],
            "http": resp.status_code,
            "final_path": str(resp.url).split("form.undip.ac.id")[-1],
            "toastr": msgs,
            "riwayat_rows": rows,
            "duration_ms": round((time.time() - t0) * 1000),
        }
        attempts_log.append(entry)
        log(f"  /save #{attempt}: HTTP {resp.status_code} | {entry['duration_ms']} ms | "
            f"toastr={msgs} | riwayat={rows}")

        if rows is not None and baseline is not None and rows > baseline:
            success = True
            break
        low = " ".join(msgs).lower()
        if any(k in low for k in ("berhasil", "sukses")):
            time.sleep(0.25)
            rows2 = count_rows(client)
            if rows2 is not None and baseline is not None and rows2 > baseline:
                success = True
                break
            # anggap sukses bila server menyatakan berhasil tapi riwayat belum ke-update
            success = True
            entry["note"] = "toastr sukses; verifikasi riwayat tertunda"
            break

        # Gagal: flag captcha selalu dikonsumsi /save (berhasil atau tidak).
        # Render ulang halaman untuk `tanggal` segar, lalu re-validasi captcha
        # sebelum percobaan berikutnya.
        try:
            html2 = client.get_page()
            f2, opts2, _ = W.parse_page(html2)
            opt2 = W.pick_option(opts2, args.lokasi)
            if not opt2:
                log("  opsi enabled tidak ada lagi saat render ulang; berhenti.")
                break
            fields, opt = f2, opt2
        except W.WarError as exc:
            log(f"  render ulang gagal: {str(exc)[:100]}")
        log("  re-validasi captcha ...")
        ok2, pv2 = prevalidate_captcha(client, solver,
                                       max_attempts=args.captcha_max_attempts,
                                       deadline_ts=deadline_ts)
        log(f"  re-validasi captcha: {'OK' if ok2 else 'GAGAL'} ({pv2} percobaan)")
        if not ok2:
            break
        time.sleep(0.03)

    result["attempts"] = attempts_log
    result["success"] = success
    result["finished_at"] = now_wib().isoformat()
    rpath = save_result(args, result)
    if success:
        log(f"SUKSES: tiket {opt.date} | {opt.loc} didapat (riwayat {baseline} -> "
            f"{attempts_log[-1].get('riwayat_rows')} baris)")
        log(f"hasil disimpan: {rpath}")
        return 0
    log("GAGAL: tidak ada tiket baru sampai batas percobaan/deadline")
    log(f"hasil disimpan: {rpath}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
