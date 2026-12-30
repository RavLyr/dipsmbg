#!/usr/bin/env python3
"""check_env.py — environment checker (doctor) + installer opsional untuk dipsmbg.

Pemakaian:
  python3 tools/check_env.py            # cek lokal (read-only)
  python3 tools/check_env.py --online   # + cek koneksi TLS form.undip.ac.id
  python3 tools/check_env.py --json     # output JSON untuk TUI/scripting
  python3 tools/check_env.py --fix      # pasang dependensi yang kurang (pip/npm/chromium)

Read-only secara default: --fix yang menjalankan instalasi. Paket sistem
(tesseract, sudo apt) hanya disarankan sebagai perintah, tidak dieksekusi.
Tidak pernah mencetak kredensial/cookie/token.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
REQ_FILE = REPO / "requirements.txt"
FONT_DIR = HERE / "fonts"
BROWSER_ENV_JS = HERE / "browser_env.js"
JS_FILES = ("browser_env.js", "form_cookie.js", "turnstile_get.js", "turnstile_multi.js")
FONT_FILES = (
    "LiberationSerif-Regular.ttf",
    "LiberationSerif-Bold.ttf",
    "LiberationSerif-Italic.ttf",
)
IMPORT_NAME = {
    "beautifulsoup4": "bs4",
    "pillow": "PIL",
}
PYTHON_MIN = (3, 10)
NODE_MIN = 18


@dataclass
class Check:
    id: str
    label: str
    status: str  # OK | WARN | FAIL
    detail: str
    fix: str = ""


def _clean(text: str, limit: int = 180) -> str:
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _tail(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return _clean(lines[-1], 140) if lines else ""


def _ver_tuple(text: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", text or "")
    return tuple(int(x) for x in nums[:4]) if nums else (0,)


def _parse_requirements() -> list[tuple[str, str, str]]:
    """Return [(distribution, spec, raw_line)] dari requirements.txt."""
    out: list[tuple[str, str, str]] = []
    try:
        lines = REQ_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*(\[[^\]]+\])?\s*(.*)$", line)
        if m:
            out.append((m.group(1).lower(), m.group(3).strip(), line))
    return out


def _check_python_packages() -> list[Check]:
    checks: list[Check] = []
    reqs = _parse_requirements()
    if not reqs:
        checks.append(Check(
            "packages", "paket Python", "FAIL",
            f"requirements.txt tidak terbaca: {REQ_FILE}",
            "pastikan menjalankan dari repo dipsmbg yang utuh",
        ))
        return checks
    for dist, spec, _raw in reqs:
        mod = IMPORT_NAME.get(dist, dist.replace("-", "_"))
        try:
            ver = importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            checks.append(Check(
                f"pkg:{dist}", f"paket {dist}", "FAIL",
                f"belum terpasang (butuh {dist}{spec})",
                "python3 -m pip install -r requirements.txt (atau check_env.py --fix)",
            ))
            continue
        if spec.startswith(">="):
            need = spec[2:].strip()
            if _ver_tuple(ver) < _ver_tuple(need):
                checks.append(Check(
                    f"pkg:{dist}", f"paket {dist}", "FAIL",
                    f"versi {ver} terlalu lama (butuh {dist}{spec})",
                    "python3 -m pip install -U -r requirements.txt",
                ))
                continue
        if importlib.util.find_spec(mod) is None:
            checks.append(Check(
                f"pkg:{dist}", f"paket {dist}", "FAIL",
                f"{dist} {ver} terpasang tapi modul '{mod}' tidak bisa di-import",
                "python3 -m pip install --force-reinstall -r requirements.txt",
            ))
            continue
        checks.append(Check(f"pkg:{dist}", f"paket {dist}", "OK", f"{ver} (import {mod})"))
    # Modul pendukung fallback captcha (biasanya terbawa ddddocr).
    for mod, label in (("cv2", "cv2 (fallback captcha)"), ("numpy", "numpy (fallback captcha)")):
        if importlib.util.find_spec(mod) is None:
            checks.append(Check(
                f"pkg:{mod}", label, "WARN",
                f"modul {mod} belum ada — fallback preprocessing captcha nonaktif",
                "python3 -m pip install -r requirements.txt",
            ))
    return checks


def _check_python() -> Check:
    cur = sys.version_info[:3]
    ver = ".".join(str(x) for x in cur)
    if (cur[0], cur[1]) < PYTHON_MIN:
        return Check("python", "Python", "FAIL",
                     f"{ver} ({sys.executable}); butuh >= {PYTHON_MIN[0]}.{PYTHON_MIN[1]}",
                     "pasang Python >= 3.10 atau pakai venv Python yang lebih baru")
    return Check("python", "Python", "OK", f"{ver} ({sys.executable})")


def _check_fonts() -> Check:
    missing = [n for n in FONT_FILES if not (FONT_DIR / n).is_file()]
    if missing:
        return Check("fonts", "font kartu", "FAIL",
                     f"tidak ada: {', '.join(missing)} ({FONT_DIR})",
                     "pulihkan tools/fonts/ dari repo (git checkout -- tools/fonts)")
    return Check("fonts", "font kartu", "OK",
                 f"{len(FONT_FILES)} file Liberation Serif ({FONT_DIR})")


def _check_js_files() -> Check:
    missing = [n for n in JS_FILES if not (HERE / n).is_file()]
    if missing:
        return Check("jsfiles", "skrip JS", "FAIL",
                     f"tidak ada: {', '.join(missing)}",
                     "pulihkan tools/ dari repo (git checkout -- tools)")
    return Check("jsfiles", "skrip JS", "OK", f"{len(JS_FILES)} skrip ada ({HERE})")


def _run(cmd: list[str], timeout: float = 20.0, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True,
        timeout=timeout, stdin=subprocess.DEVNULL,
    )


def _node_info() -> tuple[str, str, str]:
    """Return (node_path, version, error)."""
    node = shutil.which("node")
    if not node:
        return "", "", "node tidak ditemukan di PATH"
    try:
        r = _run([node, "--version"], timeout=5)
    except Exception as exc:  # noqa: BLE001
        return node, "", f"node --version gagal: {_clean(str(exc), 80)}"
    if r.returncode != 0:
        return node, "", f"node --version rc={r.returncode}"
    return node, (r.stdout or "").strip().lstrip("v"), ""


def _check_node() -> Check:
    node, ver, err = _node_info()
    if not node:
        return Check("node", "Node.js", "FAIL", err,
                     "pasang Node.js >= 18 (mis. via nvm/apt) lalu buka terminal baru")
    if err:
        return Check("node", "Node.js", "FAIL", f"{node}: {err}",
                     f"pasang ulang Node.js >= {NODE_MIN}")
    major = _ver_tuple(ver)[0] if ver else 0
    if major < NODE_MIN:
        return Check("node", "Node.js", "FAIL",
                     f"v{ver} ({node}); butuh >= {NODE_MIN}",
                     f"naikkan Node.js ke >= {NODE_MIN}")
    return Check("node", "Node.js", "OK", f"v{ver} ({node})")


def _browser_probe() -> tuple[dict | None, str]:
    """Jalankan browser_env.js --json. Return (data, error)."""
    node, _ver, err = _node_info()
    if not node:
        return None, err
    if not BROWSER_ENV_JS.is_file():
        return None, f"{BROWSER_ENV_JS.name} tidak ada"
    try:
        r = _run([node, str(BROWSER_ENV_JS), "--json"], timeout=25, cwd=REPO)
    except subprocess.TimeoutExpired:
        return None, "browser_env.js timeout"
    except Exception as exc:  # noqa: BLE001
        return None, f"browser_env.js gagal: {_clean(str(exc), 100)}"
    out = (r.stdout or "").strip().splitlines()
    for line in reversed(out):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line), ""
            except ValueError:
                continue
    return None, _tail(r.stderr) or f"browser_env.js rc={r.returncode} tanpa JSON"


def _check_browser(data: dict | None, probe_err: str) -> list[Check]:
    checks: list[Check] = []
    if data is None:
        detail = probe_err or "probe Playwright/Chromium gagal"
        checks.append(Check(
            "playwright", "Playwright", "FAIL", detail,
            "npm install (atau set PLAYWRIGHT_MODULE)",
        ))
        checks.append(Check(
            "chromium", "Chromium", "FAIL", detail,
            "npx playwright install chromium",
        ))
        return checks
    pw = data.get("playwright") or {}
    if pw.get("ok"):
        checks.append(Check("playwright", "Playwright", "OK",
                            f"{pw.get('source')}: {pw.get('resolved')}"))
    else:
        checks.append(Check(
            "playwright", "Playwright", "FAIL",
            _clean(pw.get("error") or "modul playwright tidak ditemukan", 160),
            "npm install di repo (atau set PLAYWRIGHT_MODULE=/path/ke/playwright)",
        ))
    ch = data.get("chromium") or {}
    if ch.get("ok"):
        checks.append(Check("chromium", "Chromium", "OK",
                            f"{ch.get('path')} ({ch.get('source')})"))
    else:
        checks.append(Check(
            "chromium", "Chromium", "FAIL",
            "binary Chromium tidak ditemukan",
            "npx playwright install chromium (atau CHROME_BIN=/path/ke/chrome)",
        ))
    return checks


def _check_display() -> Check:
    display = (os.environ.get("DISPLAY") or "").strip()
    wayland = (os.environ.get("WAYLAND_DISPLAY") or "").strip()
    if display:
        m = re.match(r"^:(\d+)", display)
        if m:
            sock = Path(f"/tmp/.X11-unix/X{m.group(1)}")
            if sock.exists():
                return Check("display", "Display (Turnstile)", "OK",
                             f"DISPLAY={display} (socket {sock})")
            return Check("display", "Display (Turnstile)", "FAIL",
                         f"DISPLAY={display} tetapi socket {sock} tidak ada",
                         "aktifkan desktop/WSLg; mis. export DISPLAY=:0")
        return Check("display", "Display (Turnstile)", "OK", f"DISPLAY={display}")
    if wayland:
        raw = Path(wayland)
        if not raw.is_absolute():
            raw = Path(os.environ.get("XDG_RUNTIME_DIR", "/run/user") or "/run/user") / wayland
        if raw.exists():
            return Check("display", "Display (Turnstile)", "OK",
                         f"WAYLAND_DISPLAY={wayland} ({raw})")
    return Check("display", "Display (Turnstile)", "FAIL",
                 "tidak ada DISPLAY/WAYLAND_DISPLAY — browser headed tidak bisa dibuka",
                 "jalankan di desktop/WSLg; mis. export DISPLAY=:0")


def _state_dir() -> Path:
    raw = (os.environ.get("DIPSMBG_STATE_DIR") or "").strip()
    if raw:
        return Path(raw).expanduser()
    xdg = (os.environ.get("XDG_STATE_HOME") or "").strip()
    root = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return root / "dipsmbg"


def _check_state_dir() -> list[Check]:
    checks: list[Check] = []
    d = _state_dir()
    if d.exists():
        if not d.is_dir():
            checks.append(Check("statedir", "state dir", "FAIL",
                                f"{d} ada tetapi bukan direktori",
                                "pindahkan/hapus file itu atau set DIPSMBG_STATE_DIR lain"))
        else:
            mode = stat.S_IMODE(d.stat().st_mode)
            writable = os.access(d, os.W_OK)
            if not writable:
                checks.append(Check("statedir", "state dir", "FAIL",
                                    f"{d} (mode {mode:o}) tidak bisa ditulis",
                                    f"chmod u+rwx {d} atau set DIPSMBG_STATE_DIR lain"))
            elif mode & 0o077:
                checks.append(Check("statedir", "state dir", "WARN",
                                    f"{d} (mode {mode:o}) terbuka untuk user lain",
                                    f"chmod 700 {d}"))
            else:
                checks.append(Check("statedir", "state dir", "OK", f"{d} (mode {mode:o})"))
    else:
        parent = d.parent
        if parent.exists() and os.access(parent, os.W_OK):
            checks.append(Check("statedir", "state dir", "OK",
                                f"{d} (belum ada; siap dibuat di {parent})"))
        else:
            checks.append(Check("statedir", "state dir", "FAIL",
                                f"{d} belum ada dan {parent} tidak bisa ditulis",
                                "set DIPSMBG_STATE_DIR ke direktori yang bisa ditulis"))
    accounts = d / "accounts.json"
    if accounts.exists():
        mode = stat.S_IMODE(accounts.stat().st_mode)
        try:
            data = json.loads(accounts.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            checks.append(Check("accounts", "accounts.json", "FAIL",
                                f"{accounts}: JSON invalid ({_clean(str(exc), 80)})",
                                "perbaiki JSON akun (atau hapus dan tambah ulang via TUI)"))
        else:
            if not isinstance(data, list):
                checks.append(Check("accounts", "accounts.json", "FAIL",
                                    f"{accounts}: harus berupa array JSON",
                                    "perbaiki format accounts.json"))
            elif mode & 0o077:
                checks.append(Check("accounts", "accounts.json", "WARN",
                                    f"{len(data)} akun ({accounts}, mode {mode:o}) terbuka",
                                    f"chmod 600 {accounts}"))
            else:
                checks.append(Check("accounts", "accounts.json", "OK",
                                    f"{len(data)} akun ({accounts}, mode {mode:o})"))
    else:
        checks.append(Check("accounts", "accounts.json", "WARN",
                            f"belum ada ({accounts}) — belum ada akun tersimpan",
                            "tambah akun lewat TUI atau salin accounts.json ke state dir"))
    return checks


def _check_tesseract() -> Check:
    path = shutil.which("tesseract")
    if path:
        return Check("tesseract", "tesseract (opsional)", "OK", path)
    return Check("tesseract", "tesseract (opsional)", "WARN",
                 "tidak ada — fallback captcha manual nonaktif",
                 "sudo apt-get install -y tesseract-ocr")


def _check_online() -> Check:
    host = "form.undip.ac.id"
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, 443), timeout=8) as raw:
            with ctx.wrap_socket(raw, server_hostname=host):
                pass
        return Check("online", "jaringan", "OK", f"TLS {host}:443 tersambung")
    except Exception as exc:  # noqa: BLE001
        return Check("online", "jaringan", "FAIL",
                     f"{host}:443 gagal ({_clean(str(exc), 100)})",
                     "cek koneksi internet/DNS")


def run_checks(online: bool = False) -> list[Check]:
    """Jalankan semua pemeriksaan lokal (read-only)."""
    checks: list[Check] = [_check_python()]
    checks.extend(_check_python_packages())
    checks.append(_check_fonts())
    checks.append(_check_js_files())
    checks.append(_check_node())
    data, err = _browser_probe()
    checks.extend(_check_browser(data, err))
    checks.append(_check_display())
    checks.extend(_check_state_dir())
    checks.append(_check_tesseract())
    if online:
        checks.append(_check_online())
    return checks


def preflight_failures(online: bool = False) -> list[Check]:
    """Hanya item FAIL (blocking) — untuk preflight TUI/CLI."""
    return [c for c in run_checks(online=online) if c.status == "FAIL"]


def format_report(checks: list[Check], color: bool = True) -> str:
    palette = {"OK": "32", "WARN": "33", "FAIL": "31"}
    lines: list[str] = []
    for c in checks:
        tag = f"[{c.status}]"
        tag = f"\033[{palette[c.status]}m{tag}\033[0m" if color and c.status in palette else tag
        lines.append(f"{tag:<9} {c.label:<24} {c.detail}")
        if c.status != "OK" and c.fix:
            lines.append(f"          → {c.fix}")
    counts = {k: sum(1 for c in checks if c.status == k) for k in ("OK", "WARN", "FAIL")}
    lines.append("")
    lines.append(f"ringkasan: {counts['OK']} OK · {counts['WARN']} WARN · {counts['FAIL']} FAIL")
    return "\n".join(lines)


def report_dict(checks: list[Check]) -> dict:
    counts = {k: sum(1 for c in checks if c.status == k) for k in ("OK", "WARN", "FAIL")}
    return {
        "ok": counts["FAIL"] == 0,
        "counts": counts,
        "checks": [asdict(c) for c in checks],
    }


# ---------------------------------------------------------------------------
# Installer opsional (--fix)
# ---------------------------------------------------------------------------

def _run_fix(cmd: list[str], cwd: Path | None = None, timeout: float = 600.0) -> tuple[bool, str]:
    print(f"[FIX] {' '.join(cmd)}", flush=True)
    try:
        r = subprocess.run(cmd, cwd=str(cwd) if cwd else None, timeout=timeout)
    except FileNotFoundError:
        print("      gagal: perintah tidak ditemukan", flush=True)
        return False, "tidak ditemukan"
    except subprocess.TimeoutExpired:
        print(f"      gagal: timeout {int(timeout)} dtk", flush=True)
        return False, "timeout"
    if r.returncode == 0:
        print("      selesai", flush=True)
        return True, ""
    print(f"      gagal (rc={r.returncode})", flush=True)
    return False, f"rc={r.returncode}"


def fix_env(checks: list[Check]) -> list[str]:
    """Coba pasang dependensi yang gagal. Return daftar catatan (aksi manual)."""
    notes: list[str] = []
    by_id = {c.id: c for c in checks}

    if any(c.status == "FAIL" and c.id.startswith("pkg:") for c in checks):
        if not REQ_FILE.is_file():
            notes.append("requirements.txt tidak ada; pip install dilewati")
        else:
            _run_fix([sys.executable, "-m", "pip", "install", "-r", str(REQ_FILE)])

    pw_fail = by_id.get("playwright")
    if pw_fail is not None and pw_fail.status == "FAIL":
        npm = shutil.which("npm")
        if npm and (REPO / "package.json").is_file():
            _run_fix([npm, "install"], cwd=REPO, timeout=900)
        else:
            notes.append("npm/package.json tidak tersedia; pasang Playwright manual "
                         "atau set PLAYWRIGHT_MODULE")

    ch_fail = by_id.get("chromium")
    if ch_fail is not None and ch_fail.status == "FAIL":
        node, _ver, _err = _node_info()
        data, _perr = _browser_probe()
        cli = None
        try:
            resolved = ((data or {}).get("playwright") or {}).get("resolved") or ""
            cand = Path(resolved).parent / "cli.js"
            if resolved.endswith("index.js") and cand.is_file():
                cli = str(cand)
        except OSError:
            cli = None
        if node and cli:
            _run_fix([node, cli, "install", "chromium"], cwd=REPO, timeout=900)
        else:
            npx = shutil.which("npx")
            if npx:
                _run_fix([npx, "--yes", "playwright", "install", "chromium"],
                         cwd=REPO, timeout=900)
            else:
                notes.append("npx tidak ada; pasang Chromium manual lalu set CHROME_BIN")
        notes.append("bila Chromium gagal jalan karena library sistem: "
                     "sudo npx playwright install-deps chromium")

    if by_id.get("node") and by_id["node"].status == "FAIL":
        notes.append("Node.js tidak bisa dipasang otomatis; pasang Node >= 18 manual")

    if by_id.get("display") and by_id["display"].status == "FAIL":
        notes.append("Display tidak bisa dipasang otomatis; jalankan di desktop/WSLg "
                     "(mis. export DISPLAY=:0)")

    if by_id.get("tesseract") and by_id["tesseract"].status == "WARN":
        notes.append("opsional: sudo apt-get install -y tesseract-ocr")

    return notes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Cek environment dipsmbg (Python/Node/Playwright/Chromium/display/state).")
    ap.add_argument("--json", action="store_true", help="output JSON")
    ap.add_argument("--online", action="store_true", help="tambahan cek TLS form.undip.ac.id")
    ap.add_argument("--fix", action="store_true",
                    help="pasang dependensi yang kurang (pip/npm/chromium Playwright)")
    ap.add_argument("--no-color", action="store_true", help="matikan warna ANSI")
    args = ap.parse_args(argv)

    checks = run_checks(online=args.online)
    if args.fix:
        if not args.json:
            print("== memperbaiki dependensi yang gagal ==")
        notes = fix_env(checks)
        checks = run_checks(online=args.online)
        if notes:
            for n in notes:
                print(f"[CATATAN] {n}")
    if args.json:
        print(json.dumps(report_dict(checks), indent=2, ensure_ascii=False))
    else:
        color = (not args.no_color) and sys.stdout.isatty()
        print(format_report(checks, color=color))
    return 0 if all(c.status != "FAIL" for c in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
