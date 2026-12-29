#!/usr/bin/env python3
"""telegram_sender.py — kirim PNG tiket QR ke chat Telegram per akun.

Bot token dibaca dari (urutan):
  1. env `TELEGRAM_BOT_TOKEN`
  2. file `$DIPSMBG_STATE_DIR/telegram.env` berisi `TELEGRAM_BOT_TOKEN=...` (mode 600)

`chat_id` per akun diisi di accounts.json. Token bot tidak pernah ikut log.
"""
from __future__ import annotations

import os
from pathlib import Path

import requests

from paths import state_dir


def load_bot_token() -> str:
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if tok:
        return tok
    envf = state_dir() / "telegram.env"
    if envf.exists():
        try:
            for line in envf.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == "TELEGRAM_BOT_TOKEN":
                    return v.strip().strip('"').strip("'")
        except OSError:
            return ""
    return ""


def send_photo(chat_id: str, png_path: str, caption: str = "", timeout: float = 30.0) -> tuple[bool, str]:
    token = load_bot_token()
    if not token:
        return False, "TELEGRAM_BOT_TOKEN belum diset (env atau $STATE/telegram.env)"
    if not str(chat_id or "").strip():
        return False, "chat_id kosong"
    p = Path(png_path)
    if not p.exists():
        return False, "file PNG QR tidak ditemukan"
    url = f"https://api.telegram.org/bot{token}/sendPhoto"
    try:
        with p.open("rb") as f:
            r = requests.post(
                url,
                data={"chat_id": str(chat_id), "caption": caption[:1024]},
                files={"photo": (p.name, f, "image/png")},
                timeout=timeout,
            )
    except (requests.RequestException, OSError) as exc:
        return False, str(exc).replace(token, "[token]")[:160]
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code == 200 and body.get("ok"):
        return True, "terkirim"
    desc = str(body.get("description") or f"HTTP {r.status_code}")[:160]
    return False, desc.replace(token, "[token]")
