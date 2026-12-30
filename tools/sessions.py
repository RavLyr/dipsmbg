#!/usr/bin/env python3
"""sessions.py — sesi per akun: cek validitas, login ulang SSO, token Turnstile.

Layout state per akun (di luar repo):
    $STATE/accounts/<alias>/state_form.json    storageState Playwright (mode 600)
    $STATE/accounts/<alias>/cookie_line.txt    cookie form_app_session + TS... (mode 600)
    $STATE/accounts/<alias>/tokens_live.txt    token Turnstile, satu per baris (mode 600)
    $STATE/accounts/<alias>/session.json       metadata login terakhir {logged_in_at} (mode 600)
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import makanansehat_war as W
from accounts import Account
from paths import state_dir

HERE = Path(__file__).resolve().parent
WIB = timezone(timedelta(hours=7))


def account_paths(alias: str) -> dict[str, Path]:
    d = state_dir() / "accounts" / alias
    return {
        "dir": d,
        "state": d / "state_form.json",
        "cookie": d / "cookie_line.txt",
        "tokens": d / "tokens_live.txt",
        "session": d / "session.json",
    }


def ensure_account_dir(alias: str) -> dict[str, Path]:
    paths = account_paths(alias)
    paths["dir"].mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(paths["dir"], 0o700)
    except OSError:
        pass
    return paths


def _write_json_secure(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _cookies_from_storage_state(path: Path) -> dict[str, str]:
    try:
        st = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, str] = {}
    for c in st.get("cookies", []):
        if str(c.get("domain", "")).lstrip(".").lower() == "form.undip.ac.id":
            name = str(c.get("name", ""))
            if name:
                out[name] = str(c.get("value", ""))
    return out


def load_cookie_for(alias: str) -> dict[str, str]:
    """Baca cookie form akun: cookie_line.txt dulu, fallback storageState."""
    paths = account_paths(alias)
    cookies: dict[str, str] = {}
    if paths["cookie"].exists():
        try:
            for line in paths["cookie"].read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    cookies.update(W.parse_cookie_line(line))
        except OSError:
            cookies = {}
    if not cookies.get("form_app_session") and paths["state"].exists():
        cookies = _cookies_from_storage_state(paths["state"])
    if cookies and "form_app_session" not in cookies:
        return {}
    return cookies


def check_account(alias: str) -> tuple[str, str]:
    """Cek sesi lewat GET halaman form.

    Return: ("ok", "") | ("expired", alasan) | ("ineligible", alasan) | ("error", alasan).
    """
    cookies = load_cookie_for(alias)
    if not cookies:
        return "expired", "cookie form belum ada"
    try:
        client = W.FormClient(cookies)
        html = client.get_page()
        W.parse_page(html)
        return "ok", ""
    except W.SessionExpired as exc:
        return "expired", str(exc)[:160]
    except W.NotEligible as exc:
        return "ineligible", str(exc)[:220]
    except W.WarError as exc:
        return "error", str(exc)[:160]


def _sanitize(text: str, account: Account) -> str:
    out = text or ""
    if account.email:
        out = out.replace(account.email, "[email]")
    if account.password:
        out = out.replace(account.password, "[password]")
    return re.sub(r"\s+", " ", out).strip()


def relogin_account(alias: str, account: Account, timeout: float = 240.0) -> tuple[bool, str]:
    """Jalankan form_cookie.js untuk akun ini (login SSO penuh bila sesi invalid)."""
    paths = ensure_account_dir(alias)
    script = HERE / "form_cookie.js"
    if not script.exists():
        return False, f"form_cookie.js tidak ditemukan di {script}"
    env = os.environ.copy()
    env["SSO_EMAIL"] = account.email
    env["SSO_PASSWORD"] = account.password
    cmd = [
        "node", str(script),
        "--out", str(paths["state"]),
        "--cookie-file", str(paths["cookie"]),
    ]
    try:
        r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "form_cookie.js timeout"
    except FileNotFoundError:
        return False, "node tidak ditemukan di PATH"
    lines = []
    for ln in ((r.stdout or "") + "\n" + (r.stderr or "")).splitlines():
        ln = _sanitize(ln, account)
        if ln:
            lines.append(ln[:200])
    tail = lines[-1] if lines else f"exit {r.returncode}"
    if r.returncode != 0:
        return False, tail
    if not paths["cookie"].exists() and not paths["state"].exists():
        return False, "login selesai tapi file sesi tidak terbentuk"
    _write_json_secure(paths["session"], {
        "alias": alias,
        "logged_in_at": time.time(),
        "logged_in_iso": datetime.now(WIB).isoformat(timespec="seconds"),
    })
    return True, tail


def session_info(alias: str) -> dict[str, Any]:
    paths = account_paths(alias)
    info: dict[str, Any] = {}
    if paths["session"].exists():
        try:
            info = json.loads(paths["session"].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
    if "logged_in_at" not in info:
        for key in ("state", "cookie"):
            if paths[key].exists():
                info["logged_in_at"] = paths[key].stat().st_mtime
                break
    return info


def session_age_label(alias: str) -> str:
    """Umur sesi ringkas, mis. '42m' atau '2j' atau '' bila tak diketahui."""
    info = session_info(alias)
    ts = info.get("logged_in_at")
    if not ts:
        return ""
    try:
        minutes = max(0, int((time.time() - float(ts)) / 60))
    except (TypeError, ValueError):
        return ""
    if minutes >= 120:
        return f"{minutes // 60}j{minutes % 60:02d}m"
    return f"{minutes}m"


def read_tokens(alias: str) -> list[str]:
    p = account_paths(alias)["tokens"]
    try:
        return [
            ln.strip() for ln in p.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.startswith("#")
        ]
    except OSError:
        return []


# ---------------------------------------------------------------------------
# Token Turnstile via turnstile_multi.js
# ---------------------------------------------------------------------------

def generate_tokens(
    jobs: list[dict[str, Any]],
    timeout: float = 45.0,
    concurrency: int = 2,
) -> tuple[dict[str, dict[str, Any]], str]:
    """Jalankan turnstile_multi.js untuk beberapa akun sekaligus.

    jobs: [{"alias": ..., "state": path_state, "out": path_tokens, "append": bool}]
    Return: ({alias: {"ok": bool, "elapsed": float, "error": str}}, tail_pesan)
    Tidak pernah mengembalikan nilai token (hanya ditulis ke file out mode 600).
    """
    script = HERE / "turnstile_multi.js"
    if not script.exists():
        return {j["alias"]: {"ok": False, "elapsed": 0.0, "error": "turnstile_multi.js tidak ada"} for j in jobs}, ""
    tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix="tsjobs-", suffix=".json",
                                      dir=str(state_dir(create=True)), delete=False)
    try:
        os.fchmod(tmp.fileno(), 0o600)
        json.dump(jobs, tmp)
        tmp.close()
        jobs_file = tmp.name
        env = os.environ.copy()
        if "DISPLAY" not in env and Path("/tmp/.X11-unix/X0").exists():
            env["DISPLAY"] = ":0"
        rounds = max(1, (len(jobs) + max(1, concurrency) - 1) // max(1, concurrency))
        hard_timeout = max(60.0, timeout + 25.0) * rounds + 30.0
        cmd = [
            "node", str(script),
            "--jobs-file", jobs_file,
            "--timeout", str(timeout),
            "--concurrency", str(max(1, concurrency)),
        ]
        try:
            r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=hard_timeout)
        except subprocess.TimeoutExpired:
            err = {"ok": False, "elapsed": hard_timeout, "error": "timeout"}
            return {j["alias"]: dict(err) for j in jobs}, "timeout"
        except FileNotFoundError:
            err = {"ok": False, "elapsed": 0.0, "error": "node tidak ditemukan"}
            return {j["alias"]: dict(err) for j in jobs}, "node tidak ditemukan"

        results: dict[str, dict[str, Any]] = {
            j["alias"]: {"ok": False, "elapsed": 0.0, "error": "tidak ada hasil"} for j in jobs
        }
        for line in (r.stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            alias = str(item.get("alias", ""))
            if alias in results:
                results[alias] = {
                    "ok": bool(item.get("ok")),
                    "elapsed": float(item.get("elapsed", 0.0) or 0.0),
                    "error": str(item.get("error", "") or "")[:160],
                }
        tail_lines = [ln.strip() for ln in (r.stderr or "").splitlines() if ln.strip()]
        tail = tail_lines[-1][:200] if tail_lines else ""
        return results, tail
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
