#!/usr/bin/env python3
"""accounts.py — model akun, pemetaan lokasi 1-4, dan penyimpanan akun.

Semua data sensitif (email, password, chat_id) disimpan di luar repo:
    $DIPSMBG_STATE_DIR/accounts.json   (default ~/.local/state/dipsmbg, mode 600)

Format:
    [{"alias": "aku", "email": "...", "password": "...", "lokasi": 3,
      "chat_id": "", "fallback": [], "enabled": true}, ...]

`lokasi` selalu angka 1-4 (lihat LOCATIONS); string teks juga diterima saat load
lalu dinormalisasi ke angka.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from paths import state_dir

LOCATIONS: dict[int, dict[str, Any]] = {
    1: {"name": "Pendopo FSM", "short": "Pendopo", "keywords": ["pendopo fsm"]},
    2: {"name": "Student Center", "short": "Student", "keywords": ["student center"]},
    3: {"name": "Imam Bardjo", "short": "Imam Bardjo", "keywords": ["imam bardjo"]},
    4: {"name": "SA-MWA", "short": "SA-MWA", "keywords": ["sa-mwa"]},
}

ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")


def lokasi_name(n: int) -> str:
    return LOCATIONS[n]["name"]


def lokasi_label(n: int) -> str:
    """Label pendek untuk tabel TUI, mis. '3 · Imam Bardjo'."""
    return f"{n} · {LOCATIONS[n]['short']}"


def parse_lokasi(value: Any) -> int:
    """Normalisasi lokasi ke angka 1-4 (angka, '3', atau teks keyword)."""
    if isinstance(value, bool):
        raise ValueError("lokasi tidak valid")
    if isinstance(value, int):
        n = value
    else:
        s = str(value or "").strip().lower()
        if s.isdigit():
            n = int(s)
        else:
            n = 0
            for num, info in LOCATIONS.items():
                if any(k in s for k in info["keywords"]) or info["name"].lower() in s:
                    n = num
                    break
    if n not in LOCATIONS:
        raise ValueError("lokasi harus 1-4: 1 Pendopo FSM, 2 Student Center, 3 Imam Bardjo, 4 SA-MWA")
    return n


def parse_fallback(value: Any) -> list[int]:
    """Terima list/sengaja string '2,4' → list angka unik."""
    if value is None or value == "":
        return []
    items: Iterable[Any]
    if isinstance(value, str):
        items = [x for x in re.split(r"[,\s]+", value.strip()) if x]
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        items = [value]
    out: list[int] = []
    for item in items:
        try:
            n = parse_lokasi(item)
        except ValueError:
            continue
        if n not in out:
            out.append(n)
    return out


def normalize_alias(raw: str, email: str = "") -> str:
    base = (raw or "").strip().lower()
    if not base and email:
        base = email.split("@")[0].strip().lower()
    base = re.sub(r"[^a-z0-9_-]+", "-", base).strip("-_")
    base = base[:24] or "akun"
    return base


@dataclass
class Account:
    alias: str
    email: str
    password: str
    lokasi: int = 3
    chat_id: str = ""
    fallback: list[int] = field(default_factory=list)
    enabled: bool = True

    def prefs(self) -> list[str]:
        """Daftar keyword substring untuk pick_option: lokasi utama lalu fallback."""
        nums = [self.lokasi] + [n for n in self.fallback if n != self.lokasi]
        out: list[str] = []
        for n in nums:
            for kw in LOCATIONS[n]["keywords"]:
                if kw not in out:
                    out.append(kw)
        return out

    def public_dict(self) -> dict[str, Any]:
        """Tanpa password — aman untuk log/tampilan."""
        return {
            "alias": self.alias,
            "email": self.email,
            "lokasi": self.lokasi,
            "lokasi_label": lokasi_label(self.lokasi),
            "chat_id": self.chat_id,
            "fallback": list(self.fallback),
            "enabled": self.enabled,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "alias": self.alias,
            "email": self.email,
            "password": self.password,
            "lokasi": self.lokasi,
            "chat_id": self.chat_id,
            "fallback": list(self.fallback),
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], index: int = 0) -> "Account":
        if not isinstance(data, dict):
            raise ValueError(f"akun #{index + 1}: harus objek JSON")
        email = str(data.get("email", "")).strip()
        password = str(data.get("password", ""))
        if not email or "@" not in email:
            raise ValueError(f"akun #{index + 1}: email tidak valid")
        if not password:
            raise ValueError(f"akun #{index + 1}: password wajib diisi")
        alias_raw = str(data.get("alias", "")).strip() or email.split("@")[0]
        alias = normalize_alias(alias_raw, email)
        if not ALIAS_RE.match(alias):
            raise ValueError(f"akun #{index + 1}: alias tidak valid")
        try:
            lokasi = parse_lokasi(data.get("lokasi", 3))
        except ValueError as exc:
            raise ValueError(f"akun #{index + 1} ({alias}): {exc}") from exc
        enabled_raw = data.get("enabled", True)
        if isinstance(enabled_raw, str):
            enabled = enabled_raw.strip().lower() not in ("false", "0", "no", "off", "")
        else:
            enabled = bool(enabled_raw)
        return cls(
            alias=alias,
            email=email,
            password=password,
            lokasi=lokasi,
            chat_id=str(data.get("chat_id", "") or "").strip(),
            fallback=parse_fallback(data.get("fallback")),
            enabled=enabled,
        )


def accounts_file() -> Path:
    return state_dir() / "accounts.json"


def load_accounts(path: str | os.PathLike | None = None) -> list[Account]:
    p = Path(path) if path else accounts_file()
    if not p.exists():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"gagal membaca {p.name}: {exc}") from exc
    items = raw.get("accounts") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError(f"{p.name}: format harus list akun atau {{\"accounts\": [...]}}")
    out: list[Account] = []
    seen: set[str] = set()
    for i, item in enumerate(items):
        acc = Account.from_dict(item, i)
        if acc.alias in seen:
            raise ValueError(f"akun #{i + 1}: alias '{acc.alias}' duplikat")
        seen.add(acc.alias)
        out.append(acc)
    return out


def save_accounts(accounts: Iterable[Account], path: str | os.PathLike | None = None) -> Path:
    p = Path(path) if path else accounts_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    # Jangan ubah permission direktori sembarang di luar state dir (mis. path custom).
    try:
        if p.parent.resolve() == state_dir().resolve():
            os.chmod(p.parent, 0o700)
    except OSError:
        pass
    payload = [a.to_dict() for a in accounts]
    fd, tmp = tempfile.mkstemp(prefix=".accounts-", suffix=".json", dir=str(p.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, p)
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return p


def add_or_update(accounts: list[Account], acc: Account) -> list[Account]:
    out = list(accounts)
    for i, cur in enumerate(out):
        if cur.alias == acc.alias:
            out[i] = acc
            return out
    out.append(acc)
    return out
