"""paths.py — lokasi state default tool dipsmbg.

Semua artefak sensitif (creds.env, cookie_line.txt, state_form.json, token, hasil
mentah) sengaja disimpan di luar repo, di state dir yang bisa dioverride:

    DIPSMBG_STATE_DIR   (default: ${XDG_STATE_HOME:-~/.local/state}/dipsmbg)

Isi umum state dir:
    creds.env         SSO_EMAIL=... / SSO_PASSWORD=...   (mode 600)
    state_form.json   storageState Playwright             (mode 600)
    cookie_line.txt   baris cookie form_app_session=...   (mode 600)
    tokens_live.txt   token Turnstile satu per baris      (mode 600)
    results/          artefak hasil / log mentah          (mode 700/600)
"""
from __future__ import annotations

import os
from pathlib import Path

ENV_STATE_DIR = "DIPSMBG_STATE_DIR"


def state_dir(create: bool = False) -> Path:
    raw = os.environ.get(ENV_STATE_DIR, "").strip()
    if raw:
        base = Path(raw).expanduser()
    else:
        xdg = os.environ.get("XDG_STATE_HOME", "").strip()
        root = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
        base = root / "dipsmbg"
    if create:
        base.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(base, 0o700)
        except OSError:
            pass
    return base


def state_path(*parts: str) -> str:
    """Path default di dalam state dir (tanpa membuat direktori)."""
    return str(state_dir().joinpath(*parts))
