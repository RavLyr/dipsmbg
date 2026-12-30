#!/usr/bin/env python3
"""warlock.py — kunci eksklusif war per tanggal (flock) agar TUI/CLI/guard tidak tumpang tindih.

Dua proses yang menjalankan war untuk tanggal yang sama (mis. TUI + fallback CLI)
bisa mengirim /save ganda atau saling menimpa state. Lock ini mencegahnya:
proses kedua mendapat WarLockBusy dan berhenti dengan pesan jelas.

File lock: $STATE/locks/war-<YYYYMMDD>.lock (mode 600). Isi JSON hanya pid,
target, label, started_at — tanpa kredensial.
"""
from __future__ import annotations

import fcntl
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from paths import state_dir

WIB = timezone(timedelta(hours=7))


class WarLockBusy(RuntimeError):
    def __init__(self, holder: dict, path: Path):
        self.holder = holder or {}
        self.path = path
        pid = self.holder.get("pid", "?")
        target = self.holder.get("target", "?")
        super().__init__(f"war lain sedang berjalan (pid {pid}, target {target})")


def lock_path(day: str) -> Path:
    return state_dir() / "locks" / f"war-{day}.lock"


def _read_holder(f) -> dict:
    try:
        f.seek(0)
        raw = f.read()
    except OSError:
        return {}
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def holder(day: str) -> dict | None:
    """Info pemegang lock aktif untuk tanggal `day`, atau None bila bebas."""
    p = lock_path(day)
    if not p.exists():
        return None
    try:
        f = p.open("r+", encoding="utf-8")
    except OSError:
        return None
    try:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            info = _read_holder(f)
            info.setdefault("pid", None)
            return info
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        return None
    finally:
        try:
            f.close()
        except OSError:
            pass


class WarLock:
    """Context manager: acquire() melempar WarLockBusy bila sudah dipegang proses lain."""

    def __init__(self, day: str, target: str = "", label: str = "war"):
        self.day = day
        self.target = target
        self.label = label
        self.path = lock_path(day)
        self._f = None

    def acquire(self) -> "WarLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        f = os.fdopen(fd, "r+", encoding="utf-8")
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            info = _read_holder(f)
            try:
                f.close()
            except OSError:
                pass
            raise WarLockBusy(info, self.path)
        f.seek(0)
        f.truncate()
        json.dump({
            "pid": os.getpid(),
            "target": self.target,
            "label": self.label,
            "started_at": datetime.now(WIB).isoformat(timespec="seconds"),
        }, f, ensure_ascii=False)
        f.flush()
        try:
            os.fchmod(f.fileno(), 0o600)
        except OSError:
            pass
        self._f = f
        return self

    def release(self) -> None:
        f, self._f = self._f, None
        if f is None:
            return
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            f.close()
        except OSError:
            pass

    def __enter__(self) -> "WarLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()
