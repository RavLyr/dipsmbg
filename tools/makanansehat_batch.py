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
import os
import json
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
        self._used_tokens = {a.alias: 0 for a in self.accounts}
        self._token_results: dict[str, bool] = {}
        self._token_stage_done = threading.Event()
        self._token_stage_done_at: float | None = None

        self._solver: CaptchaSolver | None = None
        self._solver_error = ""
        self._solver_lock = threading.Lock()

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

    def _fail(self, alias: str, msg: str, status: str = "GAGAL") -> None:
        self.set_state(alias, status=status, error=msg)
        self.log(alias, msg, "ERR")

    def _riwayat_marker(self, alias: str) -> tuple[int | None, str | None]:
        client = self._client(alias)
        if client is None:
            return None, None
        try:
            html = client.riwayat()
        except W.WarError:
            return None, None
        rows = W.count_riwayat_rows(html)
        t = QR.latest_ticket(html)
        return rows, (t.no if t else None)

    def _relogin_inline(self, acc: Account) -> bool:
        alias = acc.alias
        self.set_state(alias, sesi="LOGIN…")
        self.log(alias, "login ulang SSO (form_cookie.js) ...", "WARN")
        ok, msg = S.relogin_account(alias, acc, timeout=self.cfg.login_timeout)
        if ok:
            self.set_state(alias, sesi=self._sesi_label(alias))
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
        if status == "ok":
            self.set_state(alias, sesi=self._sesi_label(alias), error="")
            base, prev_no = self._riwayat_marker(alias)
            self._baseline[alias] = base
            self._prev_ticket_no[alias] = prev_no
            self.log(alias, f"sesi OK | riwayat awal: {base if base is not None else '?'} baris")
            return True
        if status == "expired":
            if self.cfg.auto_relogin:
                self.log(alias, "sesi habis/tidak ada; login SSO otomatis ...", "WARN")
                self.set_state(alias, sesi="LOGIN…")
                ok, msg = S.relogin_account(alias, acc, timeout=self.cfg.login_timeout)
                if ok:
                    self.set_state(alias, sesi=self._sesi_label(alias), error="")
                    self.log(alias, f"login SSO OK: {msg}", "OK")
                    base, prev_no = self._riwayat_marker(alias)
                    self._baseline[alias] = base
                    self._prev_ticket_no[alias] = prev_no
                    return True
                self.set_state(alias, sesi="HABIS", status="GAGAL", error=f"login: {msg}")
                self.log(alias, f"login SSO gagal: {msg}", "ERR")
                return False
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
            if not self._wait_until(start_ts):
                return
            if not accounts or self.stop_event.is_set():
                return
            # Checkpoint sesi sebelum generate token (sesi bisa habis sejak preflight).
            jobs = []
            for acc in accounts:
                alias = acc.alias
                status, detail = S.check_account(alias)
                if status != "ok":
                    if status == "expired" and self.cfg.auto_relogin:
                        self.log(alias, "sesi habis sebelum token; login ulang SSO ...", "WARN")
                        self.set_state(alias, sesi="LOGIN…")
                        ok_login, msg_login = S.relogin_account(
                            alias, acc, timeout=self.cfg.login_timeout)
                        if ok_login:
                            self.set_state(alias, sesi=self._sesi_label(alias))
                            self.log(alias, f"login ulang OK: {msg_login}", "OK")
                            status = "ok"
                        else:
                            self.set_state(alias, sesi="HABIS", token="ERR")
                            self.log(alias, f"login ulang gagal: {msg_login}", "ERR")
                    else:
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

        Return (token, waited): waited=True bila sempat menunggu.
        """
        idx = self._used_tokens[alias]
        waited = False
        while not self.stop_event.is_set() and time.time() < deadline_ts:
            toks = S.read_tokens(alias)
            if len(toks) > idx:
                self._used_tokens[alias] = idx + 1
                return toks[idx], waited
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
    def _verify_ticket(self, client: W.FormClient, alias: str,
                       baseline: int | None, prev_no: str | None,
                       deadline_ts: float) -> tuple[QR.TicketInfo | None, int | None]:
        last_rows: int | None = None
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
                time.sleep(0.25)
                continue
            rows = W.count_riwayat_rows(html)
            last_rows = rows
            t = QR.latest_ticket(html)
            is_new = False
            if baseline is not None and rows > baseline:
                is_new = True
            if t is not None and prev_no is not None and t.no != prev_no:
                is_new = True
            if baseline is None and prev_no is None and t is not None:
                is_new = True
            if is_new and t is not None:
                return t, rows
            if time.time() >= deadline_ts:
                break
            time.sleep(0.25 if i < 4 else 0.5)
        return None, last_rows

    # -- war worker per akun ---------------------------------------------
    def _war_worker(self, acc: Account) -> None:
        alias = acc.alias
        cfg = self.cfg
        target_ts = cfg.target.timestamp()
        deadline_ts = target_ts + cfg.deadline_s
        try:
            # 0) Checkpoint sesi T-2 menit (sebelum pre-validasi captcha)
            cp_ts = target_ts - 120.0
            if time.time() < cp_ts:
                if not self._wait_until(cp_ts):
                    return
                status, _detail = S.check_account(alias)
                if status == "ok":
                    self.set_state(alias, sesi=self._sesi_label(alias))
                    self.log(alias, "checkpoint T-2 menit: sesi OK")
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
            self.set_state(alias, captcha="VALIDASI…")
            self.log(alias, "pre-validasi captcha ...")
            try:
                ok, att, dur, err = self._prevalidate(client, cfg.captcha_max_attempts, deadline_ts)
            except W.SessionExpired as exc:
                self.log(alias, f"sesi habis saat pre-validasi: {exc}", "WARN")
                if not self._relogin_inline(acc):
                    return
                client = self._client(alias)
                if client is None:
                    self._fail(alias, "cookie sesi tidak ada")
                    return
                try:
                    ok, att, dur, err = self._prevalidate(client, cfg.captcha_max_attempts, deadline_ts)
                except W.SessionExpired as exc2:
                    self._fail(alias, f"sesi habis: {exc2}")
                    return
            if not ok:
                self.set_state(alias, captcha="GAGAL")
                self._fail(alias, f"pre-validasi captcha gagal: {err}")
                return
            self.set_state(alias, captcha=f"VALID {att}x")
            self.log(alias, f"captcha VALID ({att} percobaan, {dur:.2f} dtk)", "OK")

            # 2) Poll halaman sampai opsi lokasi pilihan enabled
            poll_ts = max(time.time(), target_ts - cfg.poll_lead_s)
            if not self._wait_until(poll_ts):
                return
            self.set_state(alias, status="POLL")
            baseline = self._baseline.get(alias)
            prev_no = self._prev_ticket_no.get(alias)
            found: tuple[dict[str, str], W.Option] | None = None
            reqs = 0
            last_note = 0.0
            while not self.stop_event.is_set() and time.time() < deadline_ts:
                try:
                    html = client.get_page()
                except W.SessionExpired as exc:
                    self.log(alias, f"sesi habis saat poll: {exc}", "WARN")
                    if not self._relogin_inline(acc):
                        return
                    client = self._client(alias)
                    if client is None:
                        self._fail(alias, "cookie sesi tidak ada")
                        return
                    self.set_state(alias, captcha="VALIDASI…")
                    try:
                        ok, att, dur, err = self._prevalidate(client, cfg.captcha_max_attempts, deadline_ts)
                    except W.SessionExpired as exc2:
                        self._fail(alias, f"sesi habis: {exc2}")
                        return
                    if not ok:
                        self.set_state(alias, captcha="GAGAL")
                        self._fail(alias, f"pre-validasi captcha gagal: {err}")
                        return
                    self.set_state(alias, captcha=f"VALID {att}x")
                    continue
                except W.WarError as exc:
                    self.log(alias, f"poll error: {str(exc)[:100]}", "WARN")
                    time.sleep(max(cfg.poll_interval, 0.2))
                    continue
                reqs += 1
                try:
                    fields, opts, _cap_t = W.parse_page(html)
                except W.WarError as exc:
                    self.log(alias, f"parse error: {str(exc)[:100]}", "WARN")
                    time.sleep(max(cfg.poll_interval, 0.2))
                    continue
                opt = W.pick_option(opts, acc.prefs())
                if opt:
                    found = (fields, opt)
                    self.log(alias, f"SLOT DITEMUKAN (req {reqs}): {opt.date} | {opt.loc} | "
                                    f"sisa kuota {opt.kuota}", "OK")
                    break
                now_ts = time.time()
                if now_ts - last_note >= 3.0:
                    en = sum(1 for o in opts if not o.disabled)
                    self.log(alias, f"menunggu opsi {lokasi_name(acc.lokasi)} ... "
                                    f"(req {reqs}, opsi {len(opts)}, enabled {en})")
                    last_note = now_ts
                time.sleep(max(0.02, cfg.poll_interval))
            if not found:
                self._fail(alias, "timeout: opsi enabled lokasi pilihan tidak muncul", status="TIMEOUT")
                return
            fields, opt = found
            self.set_state(alias, status="SAVE…")

            # 3) POST /save + retry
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
                    except W.WarError as exc:
                        self.log(alias, f"render ulang gagal: {str(exc)[:100]}", "WARN")
                        continue
                    if not opt2:
                        last_error = "opsi lokasi tidak tersedia lagi saat render ulang"
                        break
                    fields, opt = f2, opt2
                attempt += 1
                t_save = time.time()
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
                    last_error = f"/save #{attempt} error: {str(exc)[:120]}"
                    self.log(alias, last_error, "WARN")
                    continue
                msgs = W.extract_toastr(resp.text)
                dur_ms = (time.time() - t_save) * 1000
                self.log(alias, f"/save #{attempt}: HTTP {resp.status_code} | {dur_ms:.0f} ms | "
                                f"toastr: {' | '.join(msgs) or '-'}")
                low = " ".join(msgs).lower()
                if any(k in low for k in ("berhasil", "sukses")):
                    ticket, rows_now = self._verify_ticket(client, alias, baseline, prev_no, deadline_ts)
                    if rows_now is not None and baseline is not None and rows_now > baseline:
                        self._baseline[alias] = rows_now
                    if ticket is not None:
                        self._prev_ticket_no[alias] = ticket.no
                    success = True
                    break
                last_error = (" | ".join(msgs) or f"HTTP {resp.status_code} tanpa pesan")[:200]
                if attempt >= cfg.max_attempts or time.time() >= deadline_ts:
                    break
                # Flag captcha selalu dikonsumsi /save → re-validasi captcha.
                self.set_state(alias, captcha="VALIDASI…")
                self.log(alias, "save gagal; re-validasi captcha ...", "WARN")
                try:
                    ok2, att2, dur2, err2 = self._prevalidate(
                        client, cfg.captcha_max_attempts, deadline_ts)
                except W.SessionExpired as exc:
                    self.log(alias, f"sesi habis saat re-validasi: {exc}", "WARN")
                    if not self._relogin_inline(acc):
                        break
                    client = self._client(alias)
                    if client is None:
                        break
                    try:
                        ok2, att2, dur2, err2 = self._prevalidate(
                            client, cfg.captcha_max_attempts, deadline_ts)
                    except W.SessionExpired as exc2:
                        last_error = f"sesi habis: {exc2}"
                        break
                if not ok2:
                    self.set_state(alias, captcha="GAGAL")
                    last_error = f"re-validasi captcha gagal: {err2}"
                    break
                self.set_state(alias, captcha=f"VALID {att2}x")
                self.log(alias, f"captcha VALID lagi ({att2} percobaan, {dur2:.2f} dtk)", "OK")

            if not success:
                self._fail(alias, last_error or "save gagal")
                return

            # 4) QR + Telegram
            if ticket is not None:
                try:
                    day = cfg.target.astimezone(WIB).strftime("%Y%m%d")
                    png_path = state_dir(create=True) / "tickets" / day / f"{alias}.png"
                    QR.save_qr_png(ticket.qr_data, png_path)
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
    engine.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
