#!/usr/bin/env python3
"""makanansehat_batch.py — orkestrator war Makanan Sehat UNDIP untuk banyak akun.

Per akun:
  - sesi SSO terisolasi di $STATE/accounts/<alias>/ (state_form.json, cookie_line.txt)
  - token Turnstile sendiri (turnstile_multi.js, headed)
  - pre-validasi captcha (ddddocr + oracle validate_captcha)
  - poll GET /makanansehat/pendaftaran sampai opsi lokasi pilihan enabled, lalu
    POST /save multipart (tanggal opaque dari render terbaru + token)
  - verifikasi riwayat → QR tiket (data-id) → PNG di
    $STATE/tickets/<YYYYMMDD>/<alias>.png (opsional kirim Telegram)

Dipakai TUI (WarEngine + emit callback) dan CLI headless:
  python3 tools/makanansehat_batch.py --check-sessions
  python3 tools/makanansehat_batch.py --target 10:00

Tidak pernah mencetak/menyimpan password, cookie, token Turnstile, tanggal opaque,
maupun payload QR ke log/result JSON.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import accounts as A
import makanansehat_war as W
import qr_utils as QR
import sessions as S
import telegram_sender as TG
import warlock
from accounts import Account, lokasi_label, lokasi_name
from captcha_solver import CaptchaSolver
from paths import state_dir

WIB = timezone(timedelta(hours=7))


def now_wib() -> datetime:
    return datetime.now(WIB)


def format_hms(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}j {m:02d}m {sec:02d}d"
    return f"{m:02d}m {sec:02d}d"


def next_war_target(now: datetime | None = None, hhmm: str = "10:00",
                    window_minutes: int = 60) -> datetime:
    """Target waktu WIB berikutnya.

    Sebelum jam target → target hari ini.
    Di dalam jendela (target s.d. target+window) → sekarang (langsung jalan).
    Setelah jendela → target besok.
    """
    now = now or now_wib()
    if now.tzinfo is None:
        now = now.replace(tzinfo=WIB)
    now = now.astimezone(WIB)
    hh, mm = (int(x) for x in hhmm.split(":"))
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if now < target:
        return target
    if now < target + timedelta(minutes=window_minutes):
        return now
    return target + timedelta(days=1)


@dataclass
class WarConfig:
    target: datetime
    token_lead_s: float = 200.0        # mulai generate token di target-200s (±09:56:40)
    prevalidate_lead_s: float = 12.0   # pre-validasi captcha di target-12s (±09:59:48)
    poll_lead_s: float = 4.0           # mulai poll di target-4s (±09:59:56)
    deadline_s: float = 180.0          # batas akhir percobaan setelah target
    poll_interval: float = 0.12
    max_attempts: int = 4
    captcha_max_attempts: int = 25
    token_timeout: float = 45.0
    token_concurrency: int = 2
    allow_token_gen: bool = True
    telegram: bool = True
    auto_relogin: bool = True
    login_timeout: float = 240.0
    use_lock: bool = True
    session_refresh_age_s: float = 150 * 60.0  # sesi lebih tua dari ini di-refresh sebelum token
    token_max_age_s: float = 260.0             # token Turnstile TTL ±300 dtk
    out_dir: Path = field(default_factory=lambda: state_dir() / "results")


class WarEngine:
    """Orkestrator war banyak akun. `emit(kind, alias, data)` dipanggil dari thread."""

    def __init__(self, accounts: list[Account], cfg: WarConfig,
                 emit: Callable[[str, str | None, dict[str, Any]], None] | None = None):
        self.accounts = [a for a in accounts if a.enabled]
        self._by_alias = {a.alias: a for a in self.accounts}
        self.cfg = cfg
        self.emit_cb = emit
        self.stop_event = threading.Event()

        self._state_lock = threading.Lock()
        self.state: dict[str, dict[str, Any]] = {
            a.alias: {
                "alias": a.alias,
                "lokasi": lokasi_label(a.lokasi),
                "sesi": "?", "token": "-", "captcha": "-",
                "status": "menunggu", "tiket": "-", "qr": "-",
                "qr_path": "", "error": "",
            } for a in self.accounts
        }
        self._tickets: dict[str, QR.TicketInfo] = {}
        self._baseline: dict[str, int | None] = {}
        self._prev_ticket_no: dict[str, str | None] = {}
        self._had_target_ticket: dict[str, QR.TicketInfo | None] = {}
        self._used_tokens = {a.alias: 0 for a in self.accounts}
        self._token_results: dict[str, bool] = {}
        self._token_stage_done = threading.Event()
        self._token_stage_done_at: float | None = None

        self._solver: CaptchaSolver | None = None
        self._solver_error = ""
        self._solver_lock = threading.Lock()
        self._login_lock = threading.Lock()
        self._lock: warlock.WarLock | None = None
        self._lock_error = ""

        self._started_at: float | None = None
        self._finished_at: float | None = None

    # -- event / state ----------------------------------------------------
    def _emit(self, kind: str, alias: str | None = None, **data: Any) -> None:
        if self.emit_cb is None:
            return
        try:
            self.emit_cb(kind, alias, data)
        except Exception:
            pass

    def log(self, alias: str | None, msg: str, level: str = "INFO") -> None:
        self._emit("log", alias, msg=str(msg), level=level, ts=time.time())

    def set_state(self, alias: str, **fields: Any) -> None:
        with self._state_lock:
            if alias in self.state:
                self.state[alias].update(fields)
        self._emit("state", alias, **fields)

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._state_lock:
            return {k: dict(v) for k, v in self.state.items()}

    def ticket_for(self, alias: str) -> QR.TicketInfo | None:
        return self._tickets.get(alias)

    def stop(self) -> None:
        self.stop_event.set()

    # -- helpers ----------------------------------------------------------
    def _client(self, alias: str) -> W.FormClient | None:
        cookies = S.load_cookie_for(alias)
        if not cookies:
            return None
        return W.FormClient(cookies)

    def _wait_until(self, ts: float) -> bool:
        while not self.stop_event.is_set():
            rem = ts - time.time()
            if rem <= 0:
                return not self.stop_event.is_set()
            time.sleep(min(0.1, rem))
        return False

    @staticmethod
    def _sesi_label(alias: str) -> str:
        age = S.session_age_label(alias)
        return f"OK {age}".strip()

    @staticmethod
    def _session_age_s(alias: str) -> float | None:
        info = S.session_info(alias)
        ts = info.get("logged_in_at")
        try:
            return max(0.0, time.time() - float(ts)) if ts else None
        except (TypeError, ValueError):
            return None

    def _fail(self, alias: str, msg: str, status: str = "GAGAL") -> None:
        self.set_state(alias, status=status, error=msg)
        self.log(alias, msg, "ERR")

    def _riwayat_marker(self, alias: str, attempts: int = 3) -> tuple[int | None, str | None, QR.TicketInfo | None]:
        """Baca jumlah baris + tiket terbaru riwayat (retry singkat, None bila gagal)."""
        for i in range(max(1, attempts)):
            client = self._client(alias)
            if client is None:
                return None, None, None
            try:
                html = client.riwayat()
            except W.WarError:
                if i + 1 < attempts:
                    time.sleep(0.4 * (i + 1))
                continue
            rows = W.count_riwayat_rows(html)
            t = QR.latest_ticket(html)
            return rows, (t.no if t else None), t
        return None, None, None

    def _ticket_for_target_date(self, ticket: QR.TicketInfo | None) -> bool:
        """True bila tiket terbaru sudah untuk tanggal target war (1 tiket/tanggal)."""
        if ticket is None:
            return False
        target_label = W.tanggal_label_id(self.cfg.target)
        return (ticket.date or "").strip().lower() == target_label.lower()

    def _already_registered(self, alias: str, ticket: QR.TicketInfo) -> bool:
        """Catat + laporkan akun yang sudah punya tiket di tanggal target."""
        self._had_target_ticket[alias] = ticket
        label = f"#{ticket.no} · {ticket.date} · {ticket.location}"
        self.set_state(alias, status="SUDAH ADA", tiket=label[:52], error="")
        self.log(alias, f"sudah punya tiket tanggal target ({label}) — "
                        f"1 akun = 1 tiket per tanggal, war dilewati", "WARN")
        return False

    def _relogin(self, acc: Account) -> tuple[bool, str]:
        """Login ulang terserialisasi — hanya satu browser login pada satu waktu."""
        with self._login_lock:
            self.set_state(acc.alias, sesi="LOGIN…")
            return S.relogin_account(acc.alias, acc, timeout=self.cfg.login_timeout)

    def _relogin_inline(self, acc: Account) -> bool:
        alias = acc.alias
        self.log(alias, "login ulang SSO (form_cookie.js) ...", "WARN")
        ok, msg = self._relogin(acc)
        if ok:
            self.set_state(alias, sesi=self._sesi_label(alias), error="")
            self.log(alias, f"login ulang OK: {msg}", "OK")
            return True
        self.set_state(alias, sesi="HABIS", error=f"login: {msg}")
        self.log(alias, f"login ulang gagal: {msg}", "ERR")
        return False

    # -- preflight --------------------------------------------------------
    def _preflight(self, acc: Account) -> bool:
        alias = acc.alias
        S.ensure_account_dir(alias)
        self.set_state(alias, sesi="CEK…")
        status, detail = S.check_account(alias)
        if status == "expired" and self.cfg.auto_relogin:
            self.log(alias, "sesi habis/tidak ada; login SSO otomatis ...", "WARN")
            ok, msg = self._relogin(acc)
            if ok:
                self.log(alias, f"login SSO OK: {msg}", "OK")
                status, detail = S.check_account(alias)
            else:
                self.set_state(alias, sesi="HABIS", status="GAGAL", error=f"login: {msg}")
                self.log(alias, f"login SSO gagal: {msg}", "ERR")
                return False
        if status == "ineligible":
            self.set_state(alias, sesi="TIDAK", status="TIDAK ELIGIBLE", error=detail)
            self.log(alias, f"tidak memenuhi syarat Makanan Sehat: {detail}", "ERR")
            return False
        if status == "ok":
            self.set_state(alias, sesi=self._sesi_label(alias), error="")
            base, prev_no, last_t = self._riwayat_marker(alias)
            if base is None:
                self._fail(alias, "riwayat tidak bisa dibaca — preflight dibatalkan")
                return False
            self._baseline[alias] = base
            self._prev_ticket_no[alias] = prev_no
            self.log(alias, f"sesi OK | riwayat awal: {base} baris")
            if self._ticket_for_target_date(last_t):
                assert last_t is not None
                return self._already_registered(alias, last_t)
            return True
        if status == "expired":
            if self.cfg.auto_relogin:
                self.set_state(alias, sesi="HABIS", status="GAGAL", error=f"login: {detail}")
                self.log(alias, f"login SSO gagal: {detail}", "ERR")
            else:
                self.set_state(alias, sesi="HABIS", status="GAGAL", error="sesi habis")
                self.log(alias, f"sesi habis: {detail} (auto-relogin nonaktif)", "ERR")
            return False
        self.set_state(alias, sesi="WARN", status="GAGAL", error=detail)
        self.log(alias, f"cek sesi error: {detail}", "ERR")
        return False

    # -- token Turnstile --------------------------------------------------
    def _run_token_stage(self, accounts: list[Account]) -> None:
        try:
            target_ts = self.cfg.target.timestamp()
            n = len(accounts)
            concurrency = min(4, max(self.cfg.token_concurrency, (n + 5) // 6)) if n else self.cfg.token_concurrency
            # Banyak akun butuh waktu lebih panjang; tetap dibatasi agar token pertama
            # belum kedaluwarsa (TTL ±300 dtk) saat jendela buka.
            est_lead = 40.0 + (n + concurrency - 1) // max(1, concurrency) * 30.0
            lead = max(self.cfg.token_lead_s, min(240.0, est_lead))
            start_ts = max(time.time(), target_ts - lead)
            # Checkpoint sesi lebih awal (T-(lead+180s)) supaya relogin terserialisasi
            # tidak memakan waktu generate token di menit terakhir.
            refresh_ts = max(time.time(), min(start_ts, target_ts - (lead + 180.0)))
            if not self._wait_until(refresh_ts):
                return
            if not accounts or self.stop_event.is_set():
                return
            # Checkpoint sesi sebelum generate token (sesi bisa habis sejak preflight).
            jobs = []
            for acc in accounts:
                alias = acc.alias
                status, detail = S.check_account(alias)
                if status == "ok":
                    age_s = self._session_age_s(alias)
                    if (self.cfg.auto_relogin and age_s is not None
                            and age_s > self.cfg.session_refresh_age_s):
                        self.log(alias, f"sesi lama ({int(age_s // 60)}m) — refresh login "
                                        f"sebelum token ...", "WARN")
                        ok_login, msg_login = self._relogin(acc)
                        if ok_login:
                            self.log(alias, f"refresh login OK: {msg_login}", "OK")
                            status, detail = S.check_account(alias)
                        else:
                            status, detail = "expired", msg_login
                            self.set_state(alias, sesi="HABIS")
                            self.log(alias, f"refresh login gagal: {msg_login}", "ERR")
                elif status == "expired" and self.cfg.auto_relogin:
                    self.log(alias, "sesi habis sebelum token; login ulang SSO ...", "WARN")
                    ok_login, msg_login = self._relogin(acc)
                    if ok_login:
                        self.log(alias, f"login ulang OK: {msg_login}", "OK")
                        status, detail = S.check_account(alias)
                    else:
                        status, detail = "expired", msg_login
                        self.set_state(alias, sesi="HABIS")
                        self.log(alias, f"login ulang gagal: {msg_login}", "ERR")
                if status == "ineligible":
                    self.set_state(alias, sesi="TIDAK", status="TIDAK ELIGIBLE", error=detail)
                    self.log(alias, f"tidak memenuhi syarat: {detail}", "WARN")
                elif status != "ok":
                    self.log(alias, f"cek sesi sebelum token: {status} {detail}".strip(), "WARN")
                if status != "ok":
                    self._token_results[alias] = False
                    self.set_state(alias, token="ERR")
                    continue
                self.set_state(alias, sesi=self._sesi_label(alias), token="GEN…")
                paths = S.ensure_account_dir(alias)
                jobs.append({
                    "alias": alias,
                    "state": str(paths["state"]),
                    "out": str(paths["tokens"]),
                    "append": False,
                })
            if not jobs:
                return
            if not self._wait_until(start_ts):
                return
            self.log(None, f"generate token Turnstile {len(jobs)} akun "
                           f"(headed, concurrency {concurrency}, ±20-27 dtk/akun) ...")
            results, tail = S.generate_tokens(
                jobs, timeout=self.cfg.token_timeout, concurrency=concurrency)
            for acc in accounts:
                r = results.get(acc.alias, {"ok": False, "elapsed": 0.0,
                                            "error": tail or "tidak ada hasil"})
                self._token_results[acc.alias] = bool(r.get("ok"))
                if r.get("ok"):
                    self.set_state(acc.alias, token="OK")
                    self.log(acc.alias, f"token Turnstile OK ({r.get('elapsed', 0):.1f} dtk)", "OK")
                else:
                    self.set_state(acc.alias, token="ERR")
                    self.log(acc.alias, f"token Turnstile GAGAL: {r.get('error') or tail or '-'}", "ERR")
        finally:
            self._token_stage_done_at = time.time()
            self._token_stage_done.set()

    def _gen_extra_token(self, acc: Account, deadline_ts: float) -> bool:
        alias = acc.alias
        paths = S.ensure_account_dir(alias)
        job = {
            "alias": alias,
            "state": str(paths["state"]),
            "out": str(paths["tokens"]),
            "append": True,
        }
        self.set_state(alias, token="GEN…")
        self.log(alias, "generate token Turnstile tambahan (headed) ...")
        remaining = max(5.0, min(self.cfg.token_timeout, deadline_ts - time.time()))
        results, tail = S.generate_tokens([job], timeout=remaining, concurrency=1)
        r = results.get(alias, {"ok": False, "error": tail or "tidak ada hasil"})
        if r.get("ok"):
            self.set_state(alias, token="OK")
            self.log(alias, f"token tambahan OK ({r.get('elapsed', 0):.1f} dtk)", "OK")
            return True
        self.set_state(alias, token="ERR")
        self.log(alias, f"token tambahan GAGAL: {r.get('error') or tail or '-'}", "ERR")
        return False

    def _next_token(self, alias: str, deadline_ts: float) -> tuple[str, bool]:
        """Ambil token berikutnya dari file; tunggu token stage selesai bila perlu.

        Token yang umurnya melewati TTL ±300 dtk (mtime file) dibuang agar tidak
        dipakai saat /save. Return (token, waited): waited=True bila sempat menunggu.
        """
        idx = self._used_tokens[alias]
        waited = False
        tok_path = S.account_paths(alias)["tokens"]
        while not self.stop_event.is_set() and time.time() < deadline_ts:
            try:
                mtime = tok_path.stat().st_mtime
            except OSError:
                mtime = 0.0
            toks = S.read_tokens(alias)
            if len(toks) > idx:
                age = (time.time() - mtime) if mtime else 0.0
                if age <= self.cfg.token_max_age_s:
                    self._used_tokens[alias] = idx + 1
                    return toks[idx], waited
                if self._token_stage_done.is_set():
                    self.log(alias, f"token Turnstile kedaluwarsa ({age:.0f} dtk) — "
                                    f"dibuang, perlu regenerasi", "WARN")
                    try:
                        tok_path.write_text("", encoding="utf-8")
                        os.chmod(tok_path, 0o600)
                    except OSError:
                        pass
                    self._used_tokens[alias] = 0
                    return "", waited
            if self._token_stage_done.is_set():
                done_at = self._token_stage_done_at or 0.0
                if time.time() - done_at > 0.3:
                    return "", waited
            waited = True
            time.sleep(0.05)
        return "", waited

    # -- captcha ----------------------------------------------------------
    def _get_solver(self) -> tuple[CaptchaSolver | None, str]:
        with self._solver_lock:
            if self._solver is None and not self._solver_error:
                try:
                    self._solver = CaptchaSolver()
                except Exception as exc:  # noqa: BLE001
                    self._solver_error = str(exc)[:160]
            return self._solver, self._solver_error

    def _prevalidate(self, client: W.FormClient, max_attempts: int,
                     deadline_ts: float) -> tuple[bool, int, float, str]:
        solver, err = self._get_solver()
        if solver is None:
            return False, 0, 0.0, f"solver captcha tidak tersedia: {err}"
        t0 = time.time()
        attempt = 0
        for attempt in range(1, max_attempts + 1):
            if self.stop_event.is_set() or time.time() > deadline_ts:
                break
            try:
                img = client.get_captcha(str(int(time.time() * 1000)))
            except W.SessionExpired:
                raise
            except W.WarError:
                time.sleep(0.05)
                continue
            with self._solver_lock:
                cands = solver.candidates(img, limit=2)
            if not cands:
                continue
            for cand in cands:
                try:
                    vr = client.validate_captcha(cand)
                except W.SessionExpired:
                    raise
                except W.WarError:
                    continue
                if str(vr.get("status")) == "ok":
                    return True, attempt, time.time() - t0, ""
            time.sleep(0.03)
        return False, attempt, time.time() - t0, "captcha tidak valid sampai batas percobaan"

    # -- verifikasi riwayat ----------------------------------------------
    def _ticket_matches_target(self, ticket: QR.TicketInfo | None) -> bool:
        if ticket is None:
            return False
        target_label = W.tanggal_label_id(self.cfg.target)
        return (ticket.date or "").strip().lower() == target_label.lower()

    def _verify_ticket(self, client: W.FormClient, alias: str,
                       baseline: int | None, prev_no: str | None,
                       deadline_ts: float,
                       max_wait_s: float | None = None) -> tuple[QR.TicketInfo | None, int | None]:
        """Tiket baru = tanggal == tanggal target DAN (baris nambah atau nomor berubah).

        Tidak menerima tiket lama sebagai bukti sukses: baseline & prev_no dari preflight
        wajib diketahui; bila keduanya None verifikasi dianggap gagal.
        """
        last_rows: int | None = None
        end_ts = deadline_ts if max_wait_s is None else min(deadline_ts, time.time() + max_wait_s)
        last_warn = 0.0
        for i in range(12):
            if self.stop_event.is_set():
                break
            try:
                html = client.riwayat()
            except W.SessionExpired as exc:
                self.log(alias, f"sesi habis saat cek riwayat: {exc}", "WARN")
                return None, last_rows
            except W.WarError as exc:
                self.log(alias, f"cek riwayat gagal: {str(exc)[:100]}", "WARN")
                if time.time() + 0.25 >= end_ts:
                    break
                time.sleep(0.25)
                continue
            rows = W.count_riwayat_rows(html)
            last_rows = rows
            t = QR.latest_ticket(html)
            if t is not None:
                changed = ((baseline is not None and rows > baseline)
                           or (prev_no is not None and t.no != prev_no))
                if changed and self._ticket_matches_target(t):
                    return t, rows
                if changed and not self._ticket_matches_target(t) and time.time() - last_warn >= 2.0:
                    last_warn = time.time()
                    self.log(alias, f"riwayat berubah tapi tiket terbaru bukan tanggal target "
                                    f"({t.date}) — belum dianggap sukses", "WARN")
            if time.time() >= end_ts:
                break
            time.sleep(0.25 if i < 4 else 0.5)
        return None, last_rows

    def _revalidate_captcha(self, client: W.FormClient, acc: Account,
                            deadline_ts: float) -> tuple[W.FormClient | None, bool, str]:
        """Pre-validasi captcha; bila sesi habis, relogin sekali lalu ulangi."""
        alias = acc.alias
        self.set_state(alias, captcha="VALIDASI…")
        err = ""
        try:
            ok, att, dur, err = self._prevalidate(client, self.cfg.captcha_max_attempts, deadline_ts)
        except W.SessionExpired as exc:
            self.log(alias, f"sesi habis saat pre-validasi: {exc}", "WARN")
            if not self._relogin_inline(acc):
                return None, False, "sesi habis saat pre-validasi"
            client = self._client(alias)
            if client is None:
                return None, False, "cookie sesi tidak ada"
            try:
                ok, att, dur, err = self._prevalidate(
                    client, self.cfg.captcha_max_attempts, deadline_ts)
            except W.SessionExpired as exc2:
                return client, False, f"sesi habis: {exc2}"
        if not ok:
            self.set_state(alias, captcha="GAGAL")
            return client, False, err
        self.set_state(alias, captcha=f"VALID {att}x")
        self.log(alias, f"captcha VALID ({att} percobaan, {dur:.2f} dtk)", "OK")
        return client, True, ""

    # -- war worker per akun ---------------------------------------------
    def _war_worker(self, acc: Account) -> None:
        alias = acc.alias
        cfg = self.cfg
        target_ts = cfg.target.timestamp()
        deadline_ts = target_ts + cfg.deadline_s
        try:
            baseline = self._baseline.get(alias)
            if baseline is None or alias not in self._prev_ticket_no:
                self._fail(alias, "baseline riwayat belum terbaca — war dibatalkan", status="GAGAL")
                return

            # 0) Checkpoint sesi T-2 menit (sebelum pre-validasi captcha)
            cp_ts = target_ts - 120.0
            if time.time() < cp_ts:
                if not self._wait_until(cp_ts):
                    return
                status, detail = S.check_account(alias)
                if status == "ok":
                    self.set_state(alias, sesi=self._sesi_label(alias))
                    self.log(alias, "checkpoint T-2 menit: sesi OK")
                elif status == "ineligible":
                    self.set_state(alias, sesi="TIDAK", status="TIDAK ELIGIBLE", error=detail)
                    self.log(alias, f"tidak memenuhi syarat: {detail}", "ERR")
                    return
                elif status == "expired" and cfg.auto_relogin:
                    self.log(alias, "checkpoint T-2 menit: sesi habis; login ulang SSO ...", "WARN")
                    if not self._relogin_inline(acc):
                        return
                else:
                    self.log(alias, f"checkpoint T-2 menit: sesi {status}", "WARN")

            # 1) Pre-validasi captcha
            pv_ts = max(time.time(), target_ts - cfg.prevalidate_lead_s)
            if not self._wait_until(pv_ts):
                return
            client = self._client(alias)
            if client is None:
                self._fail(alias, "cookie sesi tidak ada")
                return
            self.log(alias, "pre-validasi captcha ...")
            client, ok, err = self._revalidate_captcha(client, acc, deadline_ts)
            if client is None or not ok:
                self._fail(alias, f"pre-validasi captcha gagal: {err}")
                return

            # 2) Poll halaman sampai opsi lokasi pilihan enabled
            poll_ts = target_ts - cfg.poll_lead_s
            _w0, _m0 = time.time(), time.monotonic()
            if not self._wait_until(max(time.time(), poll_ts)):
                return
            if (time.time() - _w0) - (time.monotonic() - _m0) > 8.0:
                self._fail(alias, "gap waktu besar sebelum poll (suspend/loncat jam) — dibatalkan")
                return
            # Pemanasan koneksi/DNS/TLS + pastikan sesi masih hidup tepat sebelum poll.
            try:
                W.parse_page(client.get_page())
                self.log(alias, "koneksi hangat: GET halaman OK")
            except W.NotEligible as exc:
                self._fail(alias, f"tidak memenuhi syarat: {exc}", status="TIDAK ELIGIBLE")
                return
            except W.SessionExpired as exc:
                self.log(alias, f"sesi habis saat pemanasan: {exc}", "WARN")
                client, ok, err = self._revalidate_captcha(client, acc, deadline_ts)
                if client is None or not ok:
                    self._fail(alias, f"captcha gagal setelah relogin: {err}")
                    return
            except W.WarError as exc:
                self.log(alias, f"pemanasan koneksi gagal (lanjut poll): {str(exc)[:100]}", "WARN")

            self.set_state(alias, status="POLL")
            prev_no = self._prev_ticket_no.get(alias)
            found: tuple[dict[str, str], W.Option] | None = None
            reqs = 0
            last_note = 0.0
            err_streak = 0
            libur_streak = 0
            libur_since = 0.0
            quota_streak = 0
            quota_since = 0.0
            target_date_label = W.tanggal_label_id(cfg.target)
            last_wall, last_mono = time.time(), time.monotonic()
            while not self.stop_event.is_set() and time.time() < deadline_ts:
                now_ts = time.time()
                wall_dt = now_ts - last_wall
                mono_dt = time.monotonic() - last_mono
                if wall_dt - mono_dt > 8.0:
                    self._fail(alias, f"gap waktu {wall_dt - mono_dt:.0f} dtk terdeteksi "
                                      f"(suspend/loncat jam) — poll dihentikan", status="GAGAL")
                    return
                last_wall, last_mono = now_ts, time.monotonic()
                try:
                    html = client.get_page()
                except W.SessionExpired as exc:
                    self.log(alias, f"sesi habis saat poll: {exc}", "WARN")
                    client, ok, err = self._revalidate_captcha(client, acc, deadline_ts)
                    if client is None or not ok:
                        self._fail(alias, f"pre-validasi captcha gagal: {err}")
                        return
                    continue
                except W.WarError as exc:
                    err_streak += 1
                    if err_streak <= 2 or err_streak % 10 == 0:
                        self.log(alias, f"poll error #{err_streak}: {str(exc)[:100]}", "WARN")
                    backoff = min(2.0, max(cfg.poll_interval, 0.15 * (2 ** min(err_streak, 4))))
                    time.sleep(backoff + random.uniform(0.0, 0.05))
                    continue
                err_streak = 0
                reqs += 1
                try:
                    fields, opts, _cap_t = W.parse_page(html)
                except W.NotEligible as exc:
                    self._fail(alias, f"tidak memenuhi syarat: {exc}", status="TIDAK ELIGIBLE")
                    return
                except W.WarError as exc:
                    err_streak += 1
                    if err_streak <= 2 or err_streak % 10 == 0:
                        self.log(alias, f"parse error #{err_streak}: {str(exc)[:100]}", "WARN")
                    time.sleep(min(1.0, max(cfg.poll_interval, 0.1 * err_streak)))
                    continue
                opt = W.pick_option(opts, acc.prefs())
                if opt:
                    found = (fields, opt)
                    self.log(alias, f"SLOT DITEMUKAN (req {reqs}): {opt.date} | {opt.loc} | "
                                    f"sisa kuota {opt.kuota}", "OK")
                    break
                # Deteksi dini setelah jendela buka (+5 dtk grace): libur / kuota habis.
                # Wajib 3x poll berturut-turut dalam rentang >=2 dtk agar tidak salah bunuh.
                if now_ts >= target_ts + 5.0:
                    today_opts = [o for o in opts if o.date == target_date_label]
                    if opts and not today_opts:
                        if libur_streak == 0:
                            libur_since = now_ts
                        libur_streak += 1
                        if libur_streak >= 3 and now_ts - libur_since >= 2.0:
                            self._fail(alias, f"LIBUR: tidak ada jadwal untuk {target_date_label}",
                                       status="LIBUR")
                            return
                    else:
                        libur_streak = 0
                    if today_opts and all(o.disabled for o in today_opts):
                        quotas = [o.kuota for o in today_opts if o.kuota is not None]
                        if quotas and max(quotas) <= 0:
                            if quota_streak == 0:
                                quota_since = now_ts
                            quota_streak += 1
                            if quota_streak >= 3 and now_ts - quota_since >= 2.0:
                                self._fail(alias, "KUOTA HABIS: sisa kuota semua lokasi 0 "
                                                  f"({W.quota_summary(today_opts)})",
                                           status="KUOTA HABIS")
                                return
                        else:
                            quota_streak = 0
                    else:
                        quota_streak = 0
                if now_ts - last_note >= 3.0:
                    en = sum(1 for o in opts if not o.disabled)
                    extra = ""
                    if en == 0:
                        extra = W.diagnose_options(
                            opts, acc.prefs(), datetime.fromtimestamp(now_ts, WIB),
                            target=cfg.target,
                            taken_today=bool(self._had_target_ticket.get(alias)),
                        )
                    self.log(alias, f"menunggu opsi {lokasi_name(acc.lokasi)} ... "
                                    f"(req {reqs}, opsi {len(opts)}, enabled {en}){extra}")
                    last_note = now_ts
                time.sleep(max(0.02, cfg.poll_interval))
            if not found:
                self._fail(alias, "timeout: opsi enabled lokasi pilihan tidak muncul", status="TIMEOUT")
                return
            fields, opt = found
            self.set_state(alias, status="SAVE…")

            # 3) POST /save + retry (verifikasi riwayat dulu sebelum retry bila ambigu)
            attempt = 0
            success = False
            ticket: QR.TicketInfo | None = None
            rows_now: int | None = None
            last_error = ""
            while (attempt < cfg.max_attempts and not self.stop_event.is_set()
                   and time.time() < deadline_ts):
                token, waited = self._next_token(alias, deadline_ts)
                if not token and cfg.allow_token_gen and (deadline_ts - time.time()) > 8:
                    if self._gen_extra_token(acc, deadline_ts):
                        token, waited = self._next_token(alias, deadline_ts)
                if not token:
                    last_error = "token Turnstile tidak tersedia"
                    break
                if attempt > 0 or waited:
                    # render ulang agar field + `tanggal` opaque segar
                    try:
                        html2 = client.get_page()
                        f2, opts2, _ = W.parse_page(html2)
                        opt2 = W.pick_option(opts2, acc.prefs())
                    except W.SessionExpired as exc:
                        self.log(alias, f"sesi habis saat render ulang: {exc}", "WARN")
                        if not self._relogin_inline(acc):
                            break
                        client = self._client(alias)
                        if client is None:
                            break
                        continue
                    except W.NotEligible as exc:
                        self._fail(alias, f"tidak memenuhi syarat: {exc}", status="TIDAK ELIGIBLE")
                        return
                    except W.WarError as exc:
                        self.log(alias, f"render ulang gagal: {str(exc)[:100]}", "WARN")
                        continue
                    if not opt2:
                        last_error = "opsi lokasi tidak tersedia lagi saat render ulang"
                        break
                    fields, opt = f2, opt2
                attempt += 1
                t_save = time.time()
                msgs: list[str] = []
                save_error = ""
                resp = None
                try:
                    resp = client.save(fields, opt.value, token)
                except W.SessionExpired as exc:
                    self.log(alias, f"sesi habis saat /save: {exc}", "WARN")
                    if not self._relogin_inline(acc):
                        break
                    client = self._client(alias)
                    last_error = "sesi habis saat /save"
                    continue
                except W.WarError as exc:
                    save_error = f"/save #{attempt} error: {str(exc)[:120]}"
                    last_error = save_error
                    self.log(alias, last_error, "WARN")
                if resp is not None:
                    msgs = W.extract_toastr(resp.text)
                    dur_ms = (time.time() - t_save) * 1000
                    self.log(alias, f"/save #{attempt}: HTTP {resp.status_code} | {dur_ms:.0f} ms | "
                                    f"toastr: {' | '.join(msgs) or '-'}")
                low = " ".join(msgs).lower()
                explicit_ok = bool(resp is not None and any(k in low for k in ("berhasil", "sukses")))
                # Timeout/5xx/toastr error bisa berarti server sudah mencatat tiket:
                # cek riwayat dulu sebelum memutuskan retry.
                if not explicit_ok and time.time() < deadline_ts:
                    t_chk, rows_chk = self._verify_ticket(
                        client, alias, baseline, prev_no, deadline_ts, max_wait_s=1.5)
                    if t_chk is not None:
                        ticket, rows_now = t_chk, rows_chk
                        self._baseline[alias] = rows_chk if rows_chk is not None else baseline
                        self._prev_ticket_no[alias] = t_chk.no
                        last_error = ""
                        self.log(alias, f"riwayat berisi tiket baru #{t_chk.no} — "
                                        f"save dianggap sukses", "OK")
                        success = True
                        break
                if explicit_ok:
                    ticket, rows_now = self._verify_ticket(
                        client, alias, baseline, prev_no, deadline_ts)
                    if rows_now is not None and baseline is not None and rows_now > baseline:
                        self._baseline[alias] = rows_now
                    if ticket is not None:
                        self._prev_ticket_no[alias] = ticket.no
                    success = True
                    break
                if not save_error:
                    last_error = (" | ".join(msgs) or
                                  (f"HTTP {resp.status_code} tanpa pesan" if resp is not None
                                   else "save gagal tanpa respons"))[:200]
                if attempt >= cfg.max_attempts or time.time() >= deadline_ts:
                    break
                # Flag captcha selalu dikonsumsi /save → re-validasi captcha.
                self.log(alias, "save gagal; re-validasi captcha ...", "WARN")
                client, ok2, err2 = self._revalidate_captcha(client, acc, deadline_ts)
                if client is None or not ok2:
                    if err2:
                        last_error = f"re-validasi captcha gagal: {err2}"
                    break

            if not success:
                self._fail(alias, last_error or "save gagal")
                return

            # 4) QR + Telegram
            if ticket is not None:
                try:
                    day = cfg.target.astimezone(WIB).strftime("%Y%m%d")
                    png_path = state_dir(create=True) / "tickets" / day / f"{alias}.png"
                    QR.save_qr_png(ticket.qr_data, png_path, ticket=ticket, alias=alias)
                    self._tickets[alias] = ticket
                    date_tail = ticket.date.split(",")[-1].strip() if "," in ticket.date else ticket.date
                    tiket_label = f"#{ticket.no} · {date_tail} · {ticket.location}"[:52]
                    self.set_state(alias, tiket=tiket_label, qr="OK", qr_path=str(png_path),
                                   status="QR OK", error="")
                    self.log(alias, f"TIKET #{ticket.no} {ticket.date} | {ticket.location}", "OK")
                    self.log(alias, f"QR tersimpan: {png_path}", "OK")
                    self._emit("ticket", alias, ticket=ticket.public_dict(), qr_path=str(png_path))
                    if cfg.telegram and acc.chat_id:
                        caption = f"Tiket Makanan Sehat #{ticket.no} · {ticket.date} · {ticket.location}"
                        ok_tg, msg_tg = TG.send_photo(acc.chat_id, str(png_path), caption)
                        if ok_tg:
                            self.log(alias, "QR dikirim ke Telegram", "OK")
                        else:
                            self.log(alias, f"kirim Telegram gagal: {msg_tg}", "WARN")
                except Exception as exc:  # noqa: BLE001
                    self.set_state(alias, qr="ERR", status="SUKSES", error=str(exc)[:120])
                    self.log(alias, f"gagal membuat QR: {str(exc)[:120]}", "WARN")
            else:
                self.set_state(alias, status="SUKSES (QR tunda)", tiket="?", qr="?")
                self.log(alias, "tiket tersimpan tapi QR belum muncul di riwayat; cek riwayat nanti", "WARN")
        except Exception as exc:  # noqa: BLE001
            self._fail(alias, f"error internal: {exc}")

    # -- run / result -----------------------------------------------------
    def run(self) -> dict[str, Any]:
        self._started_at = time.time()
        accounts = list(self.accounts)
        if self.cfg.use_lock and accounts:
            day = self.cfg.target.astimezone(WIB).strftime("%Y%m%d")
            lock = warlock.WarLock(day, target=self.cfg.target.strftime("%Y-%m-%d %H:%M"),
                                   label="war-engine")
            try:
                lock.acquire()
            except warlock.WarLockBusy as exc:
                self._lock_error = str(exc)
                self.log(None, f"kunci war: {exc} — proses ini berhenti", "ERR")
                self._finished_at = time.time()
                summary = self.summary()
                summary["lock_error"] = self._lock_error
                self._emit("done", None, summary=summary, result_path="")
                return summary
            self._lock = lock
        try:
            return self._run_locked(accounts)
        finally:
            if self._lock is not None:
                self._lock.release()
                self._lock = None

    def _run_locked(self, accounts: list[Account]) -> dict[str, Any]:
        # Buang token lama supaya tidak pernah terpakai sebelum tahap token selesai.
        for acc in accounts:
            try:
                p = S.ensure_account_dir(acc.alias)["tokens"]
                p.write_text("", encoding="utf-8")
                os.chmod(p, 0o600)
            except OSError:
                pass
            self._used_tokens[acc.alias] = 0
        if not accounts:
            summary = self.summary()
            path = self.write_result()
            self._emit("done", None, summary=summary, result_path=str(path))
            return summary

        with ThreadPoolExecutor(max_workers=min(2, len(accounts))) as pool:
            ok_map = dict(zip(
                [a.alias for a in accounts],
                pool.map(self._preflight, accounts),
            ))
        alive = [a for a in accounts if ok_map.get(a.alias)]

        token_thread = threading.Thread(
            target=self._run_token_stage, args=(alive,), daemon=True, name="token-stage")
        token_thread.start()

        workers: list[threading.Thread] = []
        for acc in alive:
            th = threading.Thread(target=self._war_worker, args=(acc,), daemon=True,
                                  name=f"war-{acc.alias}")
            th.start()
            workers.append(th)
        for th in workers:
            while th.is_alive():
                th.join(timeout=0.2)
                if self.stop_event.is_set():
                    break
        while token_thread.is_alive():
            token_thread.join(timeout=0.2)
            if self.stop_event.is_set():
                break

        self._finished_at = time.time()
        summary = self.summary()
        path = self.write_result()
        self._emit("done", None, summary=summary, result_path=str(path))
        return summary

    def summary(self) -> dict[str, Any]:
        st = self.snapshot()
        total = len(self.accounts)
        return {
            "total": total,
            "sesi_ok": sum(1 for v in st.values() if str(v.get("sesi", "")).startswith("OK")),
            "token_ok": sum(1 for v in st.values() if v.get("token") == "OK"),
            "captcha_ok": sum(1 for v in st.values() if str(v.get("captcha", "")).startswith("VALID")),
            "sukses": sum(1 for v in st.values()
                          if v.get("status") in ("QR OK", "SUKSES", "SUKSES (QR tunda)")),
            "qr_ok": sum(1 for v in st.values() if v.get("qr") == "OK"),
            "lock_error": self._lock_error,
            "accounts": {
                alias: {
                    "status": v.get("status"),
                    "qr": v.get("qr"),
                    "tiket": v.get("tiket"),
                    "error": v.get("error"),
                } for alias, v in st.items()
            },
        }

    def write_result(self) -> Path:
        out_dir = Path(self.cfg.out_dir)
        existed = out_dir.exists()
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            if not existed or out_dir.resolve() == state_dir().resolve():
                os.chmod(out_dir, 0o700)
        except OSError:
            pass
        accounts_payload = []
        for acc in self.accounts:
            st = self.state.get(acc.alias, {})
            t = self._tickets.get(acc.alias)
            accounts_payload.append({
                "alias": acc.alias,
                "lokasi": lokasi_name(acc.lokasi),
                "status": st.get("status"),
                "sesi": st.get("sesi"),
                "token": st.get("token"),
                "captcha": st.get("captcha"),
                "tiket": t.public_dict() if t else None,
                "qr_ok": st.get("qr") == "OK",
                "qr_path": st.get("qr_path") or "",
                "error": st.get("error") or "",
            })
        ended = self._finished_at or time.time()
        payload = {
            "tanggal": now_wib().isoformat(timespec="seconds"),
            "target": self.cfg.target.isoformat(timespec="seconds"),
            "duration_s": round(ended - (self._started_at or ended), 2),
            "accounts": accounts_payload,
        }
        path = out_dir / f"batch_{now_wib().strftime('%Y%m%d_%H%M%S')}.json"
        fd, tmp = tempfile_mkstemp(out_dir)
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
        return path


def tempfile_mkstemp(directory: Path) -> tuple[int, str]:
    import tempfile
    return tempfile.mkstemp(prefix=".batch-", suffix=".json", dir=str(directory))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Batch war Makanan Sehat UNDIP (akun dari accounts.json).")
    ap.add_argument("--accounts-file", default="",
                    help="file JSON akun (default $DIPSMBG_STATE_DIR/accounts.json)")
    ap.add_argument("--target", default="10:00", help="HH:MM WIB (default 10:00)")
    ap.add_argument("--now", action="store_true", help="target = sekarang (lewati jadwal)")
    ap.add_argument("--check-sessions", action="store_true", help="cek sesi tiap akun lalu keluar")
    ap.add_argument("--only", default="", help="hanya akun alias ini (pisahkan koma)")
    ap.add_argument("--no-telegram", action="store_true")
    ap.add_argument("--no-auto-relogin", action="store_true")
    ap.add_argument("--poll", type=float, default=0.12)
    ap.add_argument("--max-attempts", type=int, default=4)
    ap.add_argument("--out-dir", default=str(state_dir() / "results"))
    return ap


def main() -> int:
    args = build_parser().parse_args()
    try:
        accounts = A.load_accounts(args.accounts_file or None)
    except ValueError as exc:
        print(f"ERR: {exc}")
        return 2
    only = [x.strip() for x in (args.only or "").split(",") if x.strip()]
    if only:
        known = {a.alias for a in accounts}
        missing = [x for x in only if x not in known]
        if missing:
            print(f"ERR: alias tidak dikenal: {', '.join(missing)}")
            return 2
        accounts = [a for a in accounts if a.alias in only]
    if not accounts:
        print(f"belum ada akun di {A.accounts_file()}")
        return 2
    if args.check_sessions:
        rc = 0
        for acc in accounts:
            status, detail = S.check_account(acc.alias)
            age = S.session_age_label(acc.alias) if status == "ok" else ""
            extra = f" {age}" if age else ""
            tail = f" ({detail})" if detail else ""
            print(f"{acc.alias:<12} {lokasi_label(acc.lokasi):<18} sesi={status}{extra}{tail}")
            if status != "ok":
                rc = 1
        return rc

    target = now_wib() if args.now else next_war_target(hhmm=args.target)
    cfg = WarConfig(
        target=target,
        telegram=not args.no_telegram,
        auto_relogin=not args.no_auto_relogin,
        poll_interval=args.poll,
        max_attempts=args.max_attempts,
        out_dir=Path(args.out_dir),
    )

    def emit(kind: str, alias: str | None, data: dict[str, Any]) -> None:
        if kind == "log":
            ts = datetime.fromtimestamp(data.get("ts", time.time()), WIB).strftime("%H:%M:%S")
            print(f"[{ts}] [{(alias or '-'):<10}] {data.get('level', 'INFO'):<4} {data.get('msg', '')}",
                  flush=True)
        elif kind == "done":
            s = data.get("summary", {})
            print(f"=== selesai: sukses {s.get('sukses', 0)}/{s.get('total', 0)} | "
                  f"QR {s.get('qr_ok', 0)} | hasil: {data.get('result_path', '-')}", flush=True)

    engine = WarEngine(accounts, cfg, emit=emit)
    print(f"target {target.strftime('%Y-%m-%d %H:%M:%S')} WIB | {len(accounts)} akun", flush=True)
    summary = engine.run()
    if summary.get("lock_error"):
        print(f"ERR: {summary['lock_error']}")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
