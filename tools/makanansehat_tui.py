#!/usr/bin/env python3
"""makanansehat_tui.py — TUI war Makanan Sehat UNDIP (Textual, gaya minimal).

Alur:
  1. Pilih mode: Single account atau Batch (banyak akun).
  2. Single: isi kredensial SSO + pilih lokasi 1-4. Batch: tambah akun satu-satu
     atau muat file JSON; daftar tersimpan di $DIPSMBG_STATE_DIR/accounts.json.
  3. Dashboard: status sesi per akun (dipantau berkala + alert + login ulang
     otomatis bila habis), status token/captcha/status/tiket/QR, tombol
     MULAI WAR (satu tombol) menjalankan semuanya sampai QR siap:
       preflight sesi -> generate token Turnstile -> pre-validasi captcha ->
       poll GET -> POST /save -> verifikasi riwayat -> QR PNG + Telegram.
  4. Log berwarna di panel bawah; QR bisa dilihat dari tabel (tombol QR).

Pemakaian:
  python3 tools/makanansehat_tui.py
  python3 tools/makanansehat_tui.py --snapshot      # non-TUI, cek sesi + opsi

Jam target (default 10:00 WIB) diatur dari menu "Jam target" di TUI;
flag --target tetap ada hanya sebagai override opsional untuk scripting.

Dependensi: textual, segno (lihat requirements.txt). Bila dipasang di luar
site-packages (mis. /tmp/opencode/pylibs), set PYLIBS_DIR.
"""
from __future__ import annotations

import argparse
import os
import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
_pylibs = os.environ.get("PYLIBS_DIR", "")
if _pylibs and Path(_pylibs).is_dir() and _pylibs not in sys.path:
    sys.path.insert(0, _pylibs)

from rich.markup import escape  # noqa: E402
from rich.text import Text  # noqa: E402
from textual.app import App, ComposeResult  # noqa: E402
from textual.binding import Binding  # noqa: E402
from textual.containers import Horizontal, Vertical, VerticalScroll  # noqa: E402
from textual.screen import ModalScreen, Screen  # noqa: E402
from textual.widgets import (  # noqa: E402
    Button,
    DataTable,
    Footer,
    Input,
    LoadingIndicator,
    OptionList,
    RadioButton,
    RadioSet,
    RichLog,
    Static,
)
from textual.widgets.option_list import Option  # noqa: E402

import accounts as A  # noqa: E402
import makanansehat_war as W  # noqa: E402
import qr_utils as QR  # noqa: E402
import sessions as S  # noqa: E402
import telegram_sender as TG  # noqa: E402
import warlock  # noqa: E402
from makanansehat_batch import (  # noqa: E402
    WIB,
    WarConfig,
    WarEngine,
    next_war_target,
    now_wib,
)
from paths import state_dir  # noqa: E402

ACCENT = "#5eead4"
DIM = "#64748b"
TEXT = "#e2e8f0"
OK = "#34d399"
WARN = "#fbbf24"
ERR = "#fb7185"
INFO = "#7dd3fc"
ALIAS = "#c084fc"

LEVEL_ICON = {
    "ERR": ("✖", f"bold {ERR}"),
    "WARN": ("⚠", f"bold {WARN}"),
    "OK": ("✔", f"bold {OK}"),
    "INFO": ("›", INFO),
}

CSS = """
Screen { background: transparent; color: #e2e8f0; }

/* header satu baris + garis tipis */
.header { height: 2; padding: 0 1; border-bottom: solid #1e293b; }
.hdr-title { width: 1fr; height: 1; }
.hdr-wm { width: auto; height: 1; color: #5eead4; text-style: bold; }

/* tombol datar */
Button { height: 1; min-width: 0; width: auto; padding: 0 1; margin: 0;
         border: none; background: transparent; color: #cbd5e1; text-style: none; }
Button:hover { background: #1e293b; color: #f8fafc; }
Button:focus { background: #5eead4 22%; color: #f8fafc; text-style: bold; }
Button.-primary { color: #5eead4; text-style: bold; }
Button.-success { color: #34d399; text-style: bold; }
Button.-error { color: #fb7185; }
Button:disabled { color: #475569; background: transparent; text-style: none; }

/* input 1 baris tanpa kotak; fokus ditandai latar lembut */
Input { height: 1; padding: 0 1; border: none; background: transparent; color: #e2e8f0; }
Input:focus { background: #17263f; }
Input.-invalid { background: #33121f; }
Input > .input--placeholder { color: #475569; }

/* radio 2x2 */
RadioSet { layout: grid; grid-size: 2 2; grid-columns: 1fr 1fr; height: 2; width: 1fr;
           background: transparent; border: none; padding: 0; }
RadioSet:focus { background-tint: #ffffff 0%; }
RadioSet RadioButton { height: 1; padding: 0; background: transparent; border: none; width: 1fr; }
RadioSet RadioButton:focus { border: none; background-tint: #ffffff 0%; }
RadioSet > RadioButton > .toggle--button { background: transparent; color: #475569; }
RadioSet > RadioButton.-on > .toggle--button { background: transparent; color: #5eead4; }
RadioSet > RadioButton > .toggle--label { background: transparent; }
RadioSet:focus > RadioButton.-selected > .toggle--label { background: #5eead4 22%; color: #f8fafc; }

/* form */
#form-scroll { height: 1fr; padding: 1 2; }
#form { width: 80; max-width: 100%; height: auto; }
.field { height: auto; margin-bottom: 1; }
.field-label { width: 12; height: 1; color: #64748b; padding: 0 1; }
.field Input { width: 1fr; }
#form-error { height: 1; color: #fb7185; margin-top: 1; padding: 0 1; }
.btn-row { height: 1; margin-top: 1; padding: 0 1; }
.btn-row Button { margin-right: 1; }

/* menu utama */
#home { height: 1fr; padding: 2 3; }
#home-status { height: 1; margin-bottom: 1; color: #64748b; }
#menu { width: 64; height: auto; }
#menu > .option-list--option { padding: 0 1; }
#menu > .option-list--option-highlighted { background: #5eead4 18%; }
.hint { color: #475569; height: 1; margin-top: 1; }

/* batch */
#batch-body { height: 1fr; padding: 1 2; }
#accounts-table { height: 1fr; margin-bottom: 1; }
#batch-loc-row { height: auto; margin-bottom: 1; }
#json-row { height: 1; margin-top: 1; }
#json-row Input { width: 1fr; }
#json-row Button { margin-left: 1; }
#batch-error { height: 1; color: #fb7185; margin-top: 1; padding: 0 1; }

/* tabel datar */
DataTable { background: transparent; border: none; }
DataTable > .datatable--header { background: transparent; color: #64748b; text-style: none; }
DataTable > .datatable--cursor { background: #5eead4 18%; color: #f8fafc; }
DataTable > .datatable--even-row { background: transparent; }
DataTable > .datatable--fixed { background: transparent; }
DataTable:focus > .datatable--header { background: transparent; }
DataTable:focus > .datatable--cursor { background: #5eead4 22%; color: #f8fafc; }

/* dashboard */
#dash-root { height: 1fr; }
#info-row { height: 1; padding: 0 1; margin-bottom: 1; }
#countdown { width: 1fr; height: 1; color: #7dd3fc; }
#summary-box { width: auto; height: 1; color: #64748b; }
#status-table { height: 1fr; margin: 0 1; }
#controls { height: 1; padding: 0 1; margin-top: 1; }
#loading-row { height: 1; padding: 0 1; margin-top: 1; }
#loading-ind { width: 2; height: 1; color: #5eead4; }
#loading-text { width: 1fr; height: 1; padding-left: 1; color: #94a3b8; }
#last-err { height: 1; padding: 0 1; color: #fb7185; }
#log-pane { height: 9; margin: 1 1 0 1; padding: 0 1; background: transparent;
            border-top: solid #1e293b; }
#log-pane:focus { background-tint: #ffffff 0%; }

/* pengaturan & FAQ */
#settings-body { height: 1fr; padding: 1 2; }
#faq-scroll { height: 1fr; padding: 1 2; }
#faq-body { width: 100; max-width: 100%; height: auto; }

/* modal QR */
QRModal { align: center middle; background: #000000 70%; }
#qr-card { width: 76; max-width: 96%; height: 90%; background: #0b1220;
           border: round #5eead4; padding: 1 2; }
#qr-title { height: 1; }
#qr-info { height: 3; margin-top: 1; color: #e2e8f0; }
#qr-scroll { height: 1fr; }
#qr-art { width: 100%; height: auto; content-align: center top; }
#qr-meta { height: auto; color: #94a3b8; margin-top: 1; }
#qr-buttons { height: 1; margin-top: 1; }
#qr-buttons Button { margin-right: 1; }

Footer { background: transparent; }
"""


def _fmt_clock(ts: float) -> str:
    return datetime.fromtimestamp(ts, WIB).strftime("%H:%M:%S")


def _topbar(title: str) -> Horizontal:
    return Horizontal(
        Static(Text.assemble(("◆ dipsmbg", f"bold {ACCENT}"), (f"  {title}", "#94a3b8")),
               classes="hdr-title"),
        Static("◆ DHANXXII", classes="hdr-wm"),
        classes="header",
    )


def _tone(value: str) -> str:
    v = value.strip()
    if not v or v == "-":
        return DIM
    if v.startswith(("OK", "VALID", "QR OK", "SUKSES")):
        return OK
    if v.startswith(("HABIS", "GAGAL", "ERR", "FAIL", "LIBUR", "KUOTA HABIS")) or "TIDAK" in v:
        return ERR
    if v.startswith("SUDAH"):
        return WARN
    if v.startswith(("LOGIN", "CEK")) or v in ("menunggu", "WARN"):
        return WARN
    return TEXT


def _cell(value: str) -> Text:
    s = str(value)
    return Text(s, style=_tone(s))


def select_radio(radio: RadioSet, index: int) -> None:
    """Pilih RadioButton ke-index (0-3); RadioSet tidak punya setter pressed_index."""
    buttons = list(radio.query(RadioButton))
    if 0 <= index < len(buttons) and not buttons[index].value:
        buttons[index].value = True


def parse_target_hhmm(raw: str) -> str | None:
    """Normalisasi jam target 'HH:MM' (24 jam) → 'HH:MM'; None bila tidak valid."""
    import re
    m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*", raw or "")
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    return f"{hh:02d}:{mm:02d}"


# ---------------------------------------------------------------------------
# Menu utama
# ---------------------------------------------------------------------------

class HomeScreen(Screen):
    BINDINGS = [
        Binding("q", "quit_app", "Keluar"),
        Binding("f1", "faq", "FAQ"),
    ]

    def compose(self) -> ComposeResult:
        yield _topbar("makanan sehat war · form.undip.ac.id")
        with Vertical(id="home"):
            yield Static("", id="home-status")
            yield OptionList(
                Option(Text.assemble(("1", f"bold {ACCENT}"), ("  Single account      ", TEXT),
                                     ("satu akun", DIM)), id="single"),
                Option(Text.assemble(("2", f"bold {ACCENT}"), ("  Batch / banyak akun", TEXT),
                                     ("  N akun sekaligus", DIM)), id="batch"),
                Option(Text.assemble(("3", f"bold {ACCENT}"), ("  Jam target war      ", TEXT),
                                     ("atur HH:MM", DIM)), id="target"),
                Option(Text.assemble(("4", f"bold {ACCENT}"), ("  FAQ / panduan       ", TEXT),
                                     ("cara pakai", DIM)), id="faq"),
                Option(Text.assemble(("5", f"bold {DIM}"), ("  Keluar", "#94a3b8")), id="quit"),
                id="menu",
                compact=True,
            )
            yield Static("↑↓ pilih · enter buka · f1 FAQ · q keluar", classes="hint")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#menu", OptionList).focus()
        self._update_status()

    def on_screen_resume(self) -> None:
        self._update_status()

    def _update_status(self) -> None:
        target = getattr(self.app, "target_hhmm", "10:00")
        try:
            n = len(A.load_accounts(getattr(self.app, "accounts_file", "") or None))
        except ValueError:
            n = 0
        self.query_one("#home-status", Static).update(Text.assemble(
            ("target ", DIM), (target, f"bold {ACCENT}"), (" WIB", DIM),
            (f"  ·  {n} akun tersimpan", DIM)))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        oid = event.option.id
        if oid == "single":
            self.app.push_screen(CredentialsScreen(mode="single"))
        elif oid == "batch":
            self.app.push_screen(BatchScreen())
        elif oid == "target":
            self.app.push_screen(TargetScreen())
        elif oid == "faq":
            self.app.push_screen(FaqScreen())
        elif oid == "quit":
            self.app.exit()

    def action_quit_app(self) -> None:
        self.app.exit()

    def action_faq(self) -> None:
        self.app.push_screen(FaqScreen())


# ---------------------------------------------------------------------------
# Pengaturan jam target
# ---------------------------------------------------------------------------

class TargetScreen(Screen):
    BINDINGS = [Binding("escape", "back", "Kembali")]

    def compose(self) -> ComposeResult:
        yield _topbar("pengaturan · jam target war")
        with VerticalScroll(id="settings-body"):
            with Vertical(id="form"):
                yield Static(Text.assemble(
                    ("Jam target war (WIB)\n", f"bold {TEXT}"),
                    ("Format HH:MM 24 jam, default 10:00. Contoh: 10:00 atau 13:30.\n", DIM),
                    ("Disimpan untuk war berikutnya; bisa diubah kapan saja sebelum war dimulai.", DIM)))
                with Horizontal(classes="field"):
                    yield Static("Target", classes="field-label")
                    yield Input(value=getattr(self.app, "target_hhmm", "10:00"),
                                placeholder="10:00", id="in-target", compact=True)
                yield Static("", id="form-error")
                with Horizontal(classes="btn-row"):
                    yield Button("Simpan", id="btn-save-target", variant="primary")
                    yield Button("Batal", id="btn-cancel-target")
        yield Footer()

    def _error(self, msg: str) -> None:
        self.query_one("#form-error", Static).update(
            Text(f"✖ {msg}", style=ERR) if msg else Text(""))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-cancel-target":
            self.app.pop_screen()
            return
        if bid != "btn-save-target":
            return
        norm = parse_target_hhmm(self.query_one("#in-target", Input).value)
        if norm is None:
            self._error("Format jam tidak valid — pakai HH:MM (contoh 10:00).")
            return
        self.app.target_hhmm = norm
        self.app.notify(f"Jam target disimpan: {norm} WIB", severity="information")
        self.app.pop_screen()

    def action_back(self) -> None:
        self.app.pop_screen()


# ---------------------------------------------------------------------------
# FAQ / panduan
# ---------------------------------------------------------------------------

FAQ_TEXT = """[bold #5eead4]◆ Panduan cepat dipsmbg — war Makanan Sehat UNDIP[/]

[bold #e2e8f0]1. Alur singkat[/]
  1) Menu utama: pilih [bold]Single account[/] (satu akun) atau [bold]Batch / banyak akun[/].
  2) Single: isi Alias (opsional), Email SSO, Password, Lokasi 1–4, Fallback, Chat ID
     (opsional) → [bold]Simpan & Lanjut[/].
     Batch: kelola daftar akun di tabel (+ Tambah / Hapus / muat JSON) → [bold]Mulai War[/].
  3) Di dashboard, tunggu cek sesi awal selesai (kolom Sesi = OK …).
  4) Tekan [bold]s[/] (atau tombol ▶ MULAI WAR). Semua akun jalan paralel sampai QR siap.
  5) Pilih baris akun lalu tekan [bold]q[/] untuk melihat QR; di modal QR tekan [bold]s[/] simpan PNG.

[bold #e2e8f0]2. Jam target war[/]
  - Default [bold]10:00 WIB[/]. Ubah dari menu utama → [bold]Jam target war[/] (format HH:MM).
  - Urutan otomatis engine: token Turnstile ±target−200 dtk (09:56:40), prevalidasi
    captcha ±target−12 dtk (09:59:48), poll opsi ±target−4 dtk (09:59:56), submit /save
    begitu opsi lokasi enabled, retry maks 4× sampai target+180 dtk (10:03).
  - Tombol [bold]s[/] di dashboard memakai jam target yang berlaku saat itu.
    Jika sekarang masih di jendela target..target+60 menit, war langsung jalan;
    lewat dari itu, target dijadwalkan ke hari berikutnya.

[bold #e2e8f0]3. Lokasi & tiket[/]
  - 1 = Pendopo FSM, 2 = Student Center, 3 = Imam Bardjo (default), 4 = SA-MWA.
  - Fallback = urutan cadangan bila lokasi utama penuh, mis. ketik [bold]2,4[/].
  - Satu akun = satu tiket per tanggal.

[bold #e2e8f0]4. Sesi & login ulang[/]
  - Sesi tersimpan per alias; dashboard mengecek otomatis saat dibuka dan tiap 60 dtk.
  - Sesi habis → relogin otomatis (Chromium headed; butuh desktop aktif, ±20–60 dtk/akun).
  - Manual: [bold]r[/] cek sesi semua akun · [bold]l[/] login ulang akun yang dipilih di tabel.

[bold #e2e8f0]5. Tombol dashboard[/]
  s MULAI WAR · x batalkan war · r cek sesi · l login ulang · q lihat QR · v cek riwayat · t kirim Telegram · esc kembali

[bold #e2e8f0]6. Hasil & lokasi file[/]
  - QR PNG   : ~/.local/state/dipsmbg/tickets/<YYYYMMDD>/<alias>.png
  - Log TUI  : ~/.local/state/dipsmbg/results/tui_<YYYYMMDD>.log
  - Ringkasan: ~/.local/state/dipsmbg/results/batch_*.json

[bold #e2e8f0]7. Tips sebelum war[/]
  - Buka TUI minimal 10 menit sebelum jam target dan tunggu semua Sesi = OK.
  - Jangan tidurkan laptop / tutup terminal; jangan jalankan war lain untuk akun & tanggal sama.
  - Selesaikan perubahan lokasi/jam SEBELUM menekan s (tidak bisa diubah saat war berjalan).
  - Chat ID Telegram opsional: bila diisi, QR dikirim otomatis begitu tiket didapat.

[bold #e2e8f0]8. Kalau ada masalah[/]
  - Sesi HABIS → tekan l atau r; pastikan browser Chromium bisa terbuka (butuh desktop).
  - Captcha GAGAL → engine retry otomatis sampai batas waktu; cek log di panel bawah.
  - Tidak ada SLOT / kuota habis → tercatat di log; war berhenti di deadline.
  - Salah jadwal → esc ke menu, ubah Jam target, masuk lagi, tekan s.

[bold #e2e8f0]9. Tanpa TUI (opsional, untuk scripting)[/]
  python3 tools/makanansehat_tui.py --snapshot         cek sesi + opsi
  python3 tools/makanansehat_batch.py --check-sessions cek sesi semua akun
  python3 tools/makanansehat_batch.py                  war CLI (target default 10:00)
  python3 tools/makanansehat_batch.py --now            langsung jalan (dalam jendela)
"""


class FaqScreen(Screen):
    BINDINGS = [
        Binding("escape", "back", "Kembali"),
        Binding("q", "back", "Kembali"),
    ]

    def compose(self) -> ComposeResult:
        yield _topbar("FAQ · panduan pemakaian")
        with VerticalScroll(id="faq-scroll"):
            yield Static(FAQ_TEXT, id="faq-body")
        yield Footer()

    def action_back(self) -> None:
        self.app.pop_screen()


# ---------------------------------------------------------------------------
# Kredensial (single / tambah akun batch)
# ---------------------------------------------------------------------------

class CredentialsScreen(Screen):
    BINDINGS = [Binding("escape", "back", "Kembali")]

    def __init__(self, mode: str = "single", existing_aliases: tuple[str, ...] | list[str] = (),
                 on_saved=None):
        super().__init__()
        self.mode = mode
        self.existing_aliases = set(existing_aliases)
        self.on_saved = on_saved

    def compose(self) -> ComposeResult:
        title = ("single account · kredensial SSO" if self.mode == "single"
                 else "batch · tambah akun")
        yield _topbar(title)
        with VerticalScroll(id="form-scroll"):
            with Vertical(id="form"):
                with Horizontal(classes="field"):
                    yield Static("Alias", classes="field-label")
                    yield Input(placeholder="kosong = dari email", id="in-alias", compact=True)
                with Horizontal(classes="field"):
                    yield Static("Email SSO", classes="field-label")
                    yield Input(placeholder="nama@students.undip.ac.id", id="in-email", compact=True)
                with Horizontal(classes="field"):
                    yield Static("Password", classes="field-label")
                    yield Input(placeholder="tidak ditampilkan/dicatat", password=True,
                                id="in-pass", compact=True)
                with Horizontal(classes="field"):
                    yield Static("Lokasi", classes="field-label")
                    yield RadioSet(
                        RadioButton("1 · Pendopo FSM"),
                        RadioButton("2 · Student Center"),
                        RadioButton("3 · Imam Bardjo", value=True),
                        RadioButton("4 · SA-MWA"),
                        id="form-loc",
                        compact=True,
                    )
                with Horizontal(classes="field"):
                    yield Static("Fallback", classes="field-label")
                    yield Input(placeholder="opsional, mis. 2,4 (urutan prioritas bila lokasi utama penuh)",
                                id="in-fallback", compact=True)
                with Horizontal(classes="field"):
                    yield Static("Chat ID", classes="field-label")
                    yield Input(placeholder="opsional — QR otomatis dikirim ke Telegram chat ini",
                                id="in-chat", compact=True)
                yield Static("", id="form-error")
                with Horizontal(classes="btn-row"):
                    yield Button("Simpan & Lanjut" if self.mode == "single" else "Simpan Akun",
                                 id="btn-save", variant="primary")
                    yield Button("Batal", id="btn-cancel")
        yield Footer()

    def _error(self, msg: str) -> None:
        self.query_one("#form-error", Static).update(Text(f"✖ {msg}", style=ERR))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-cancel":
            self.app.pop_screen()
            return
        if bid != "btn-save":
            return
        alias_raw = self.query_one("#in-alias", Input).value
        email = self.query_one("#in-email", Input).value.strip()
        password = self.query_one("#in-pass", Input).value
        fallback = A.parse_fallback(self.query_one("#in-fallback", Input).value)
        chat_id = self.query_one("#in-chat", Input).value.strip()
        loc_set = self.query_one("#form-loc", RadioSet)
        idx = loc_set.pressed_index
        lokasi = idx + 1 if 0 <= idx <= 3 else 3

        if not email or "@" not in email:
            self._error("Email SSO tidak valid.")
            return
        if not password:
            self._error("Password wajib diisi.")
            return
        alias = A.normalize_alias(alias_raw, email)
        if not A.ALIAS_RE.match(alias):
            self._error("Alias tidak valid (huruf kecil/angka/_/- maks 24).")
            return
        if self.mode == "batch" and alias in self.existing_aliases:
            self._error(f"Alias '{alias}' sudah ada di daftar.")
            return
        acc = A.Account(
            alias=alias, email=email, password=password, lokasi=lokasi,
            chat_id=chat_id, fallback=fallback,
        )
        if self.mode == "single":
            try:
                existing = A.load_accounts(getattr(self.app, "accounts_file", "") or None)
            except ValueError:
                existing = []
            try:
                A.save_accounts(A.add_or_update(existing, acc))
            except OSError as exc:
                self._error(f"gagal menyimpan akun: {exc}")
                return
            self.app.push_screen(DashboardScreen([acc]))
        else:
            if self.on_saved is not None:
                self.on_saved(acc)
            self.app.pop_screen()

    def action_back(self) -> None:
        self.app.pop_screen()


# ---------------------------------------------------------------------------
# Batch: daftar akun
# ---------------------------------------------------------------------------

class BatchScreen(Screen):
    BINDINGS = [Binding("escape", "back", "Kembali")]

    def __init__(self) -> None:
        super().__init__()
        self.accounts: list[A.Account] = []
        self.accounts_path: str = ""
        self._row_keys: dict[str, Any] = {}
        self._col_keys: dict[str, Any] = {}
        self._table_ready = False

    def compose(self) -> ComposeResult:
        yield _topbar("batch · daftar akun")
        with Vertical(id="batch-body"):
            yield DataTable(id="accounts-table", cursor_type="row")
            with Horizontal(classes="field", id="batch-loc-row"):
                yield Static("Lokasi", classes="field-label")
                yield RadioSet(
                    RadioButton("1 · Pendopo FSM"),
                    RadioButton("2 · Student Center"),
                    RadioButton("3 · Imam Bardjo", value=True),
                    RadioButton("4 · SA-MWA"),
                    id="batch-loc",
                    compact=True,
                )
            yield Static("", id="batch-error")
            with Horizontal(id="json-row"):
                yield Static("JSON", classes="field-label")
                yield Input(placeholder="path JSON akun (default $STATE/accounts.json)",
                            id="json-path", compact=True)
                yield Button("Muat", id="btn-load-json")
            with Horizontal(classes="btn-row"):
                yield Button("+ Tambah", id="btn-add", variant="primary")
                yield Button("Hapus", id="btn-remove", variant="error")
                yield Button("▶ Mulai War", id="btn-start-batch", variant="success")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#accounts-table", DataTable)
        for label, key in (("Alias", "alias"), ("Email", "email"),
                           ("Lokasi", "lokasi"), ("Telegram", "chat")):
            self._col_keys[key] = table.add_column(label, key=key)
        self._table_ready = True
        accounts_file = getattr(self.app, "accounts_file", "") or ""
        self.accounts_path = accounts_file or str(A.accounts_file())
        self.query_one("#json-path", Input).value = str(A.accounts_file())
        try:
            self.accounts = A.load_accounts(accounts_file or None)
        except ValueError as exc:
            self._show_error(str(exc))
            self.accounts = []
        self._reload_rows()
        table.focus()

    def _show_error(self, msg: str) -> None:
        self.query_one("#batch-error", Static).update(
            Text(f"✖ {msg}", style=ERR) if msg else Text(""))

    def _reload_rows(self) -> None:
        if not self._table_ready:
            return
        table = self.query_one("#accounts-table", DataTable)
        table.clear()
        self._row_keys = {}
        for acc in self.accounts:
            rk = table.add_row(
                Text(acc.alias, style=ALIAS), acc.email, A.lokasi_label(acc.lokasi),
                acc.chat_id or "-", key=acc.alias,
            )
            self._row_keys[acc.alias] = rk
        if self.accounts:
            table.move_cursor(row=0)
        self._sync_radio_to_selected()

    def _selected_alias(self) -> str | None:
        table = self.query_one("#accounts-table", DataTable)
        if not self.accounts or table.row_count == 0:
            return None
        try:
            coord = table.cursor_coordinate
            cell_key = table.coordinate_to_cell_key(coord)
            alias = cell_key.row_key.value
            if alias in {a.alias for a in self.accounts}:
                return str(alias)
        except Exception:
            pass
        return self.accounts[0].alias

    def _selected_account(self) -> A.Account | None:
        alias = self._selected_alias()
        for a in self.accounts:
            if a.alias == alias:
                return a
        return None

    def _sync_radio_to_selected(self) -> None:
        acc = self._selected_account()
        if acc is None:
            return
        try:
            select_radio(self.query_one("#batch-loc", RadioSet), acc.lokasi - 1)
        except Exception:
            pass

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        alias = event.row_key.value if event.row_key is not None else None
        for acc in self.accounts:
            if acc.alias == alias:
                try:
                    select_radio(self.query_one("#batch-loc", RadioSet), acc.lokasi - 1)
                except Exception:
                    pass
                break

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        if event.radio_set.id != "batch-loc":
            return
        acc = self._selected_account()
        if acc is None:
            return
        idx = event.radio_set.pressed_index
        if not (0 <= idx <= 3):
            return
        new_loc = idx + 1
        if acc.lokasi == new_loc:
            return
        acc.lokasi = new_loc
        try:
            A.save_accounts(self.accounts, self.accounts_path)
        except OSError as exc:
            self._show_error(f"gagal simpan: {exc}")
            return
        table = self.query_one("#accounts-table", DataTable)
        if acc.alias in self._row_keys:
            table.update_cell(self._row_keys[acc.alias], self._col_keys["lokasi"],
                              A.lokasi_label(new_loc))

    def _on_added(self, acc: A.Account) -> None:
        self.accounts = A.add_or_update(self.accounts, acc)
        try:
            A.save_accounts(self.accounts, self.accounts_path)
        except OSError as exc:
            self._show_error(f"gagal simpan: {exc}")
            return
        self._reload_rows()
        self.app.notify(f"Akun '{acc.alias}' ditambahkan ({A.lokasi_label(acc.lokasi)})",
                        severity="information")

    def _remove_selected(self) -> None:
        acc = self._selected_account()
        if acc is None:
            self.app.notify("Pilih akun di tabel dulu.", severity="warning")
            return
        self.accounts = [a for a in self.accounts if a.alias != acc.alias]
        try:
            A.save_accounts(self.accounts, self.accounts_path)
        except OSError as exc:
            self._show_error(f"gagal simpan: {exc}")
            return
        self._reload_rows()
        self.app.notify(f"Akun '{acc.alias}' dihapus.")

    def _load_json(self) -> None:
        raw_path = self.query_one("#json-path", Input).value.strip()
        path = raw_path or str(A.accounts_file())
        try:
            loaded = A.load_accounts(path)
        except ValueError as exc:
            self._show_error(str(exc))
            self.app.notify("Gagal memuat JSON akun.", severity="error")
            return
        if not loaded:
            self._show_error("File akun kosong / tidak berisi akun.")
            return
        self.accounts = loaded
        self.accounts_path = path
        try:
            A.save_accounts(self.accounts, self.accounts_path)
        except OSError as exc:
            self._show_error(f"gagal simpan: {exc}")
            return
        self._show_error("")
        self._reload_rows()
        self.app.notify(f"{len(loaded)} akun dimuat dari {Path(path).name}",
                        severity="information")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-add":
            self.app.push_screen(CredentialsScreen(
                mode="batch",
                existing_aliases=[a.alias for a in self.accounts],
                on_saved=self._on_added,
            ))
        elif bid == "btn-remove":
            self._remove_selected()
        elif bid == "btn-load-json":
            self._load_json()
        elif bid == "btn-start-batch":
            if not self.accounts:
                self.app.notify("Belum ada akun. Tambah manual atau muat JSON.",
                                severity="warning")
                return
            try:
                A.save_accounts(self.accounts, self.accounts_path)
            except OSError as exc:
                self._show_error(f"gagal simpan: {exc}")
                return
            self.app.push_screen(DashboardScreen(self.accounts))
        elif bid == "btn-back-batch":
            self.app.pop_screen()

    def action_back(self) -> None:
        self.app.pop_screen()


# ---------------------------------------------------------------------------
# Dashboard / war
# ---------------------------------------------------------------------------

STATE_COLUMNS = (
    ("sesi", "Sesi"),
    ("token", "Token"),
    ("captcha", "Captcha"),
    ("status", "Status"),
    ("tiket", "Tiket"),
    ("qr", "QR"),
)


class DashboardScreen(Screen):
    BINDINGS = [
        Binding("s", "start_war", "Mulai"),
        Binding("x", "cancel_war", "Batal"),
        Binding("r", "check_sessions", "Cek sesi"),
        Binding("l", "relogin_selected", "Login ulang"),
        Binding("q", "show_qr", "QR"),
        Binding("v", "refresh_riwayat", "Riwayat"),
        Binding("t", "send_telegram", "Telegram"),
        Binding("escape", "back", "Kembali"),
    ]

    def __init__(self, accounts: list[A.Account]):
        super().__init__()
        self.accounts = list(accounts)
        self.by_alias = {a.alias: a for a in self.accounts}
        self.tickets_full: dict[str, QR.TicketInfo] = {}
        self.state: dict[str, dict[str, str]] = {
            a.alias: {
                "alias": a.alias, "lokasi": A.lokasi_label(a.lokasi),
                "sesi": "…", "token": "-", "captcha": "-", "status": "menunggu",
                "tiket": "-", "qr": "-",
            } for a in self.accounts
        }
        self._queue: "queue.Queue[tuple[str, str | None, dict[str, Any]]]" = queue.Queue()
        self._monitor_stop = threading.Event()
        self._session_lock = threading.Lock()
        self._initial_check_done = threading.Event()
        self.engine: WarEngine | None = None
        self.war_running = False
        self.monitor_paused = False
        self._row_keys: dict[str, Any] = {}
        self._col_keys: dict[str, Any] = {}
        self.tickets_meta: dict[str, dict[str, str]] = {}

    # -- compose ----------------------------------------------------------
    def compose(self) -> ComposeResult:
        with Vertical(id="dash-root"):
            yield _topbar(f"makanan sehat war · {len(self.accounts)} akun")
            with Horizontal(id="info-row"):
                yield Static("", id="countdown")
                yield Static("", id="summary-box")
            yield DataTable(id="status-table", cursor_type="row")
            with Horizontal(id="controls"):
                yield Button("▶ MULAI WAR", id="btn-start", variant="primary")
            with Horizontal(id="loading-row"):
                yield LoadingIndicator(id="loading-ind")
                yield Static("", id="loading-text")
            yield Static("", id="last-err")
            yield RichLog(id="log-pane", max_lines=500, markup=False, highlight=False, wrap=True)
        yield Footer()

    # -- mount / timers ---------------------------------------------------
    def on_mount(self) -> None:
        self.target_hhmm = getattr(self.app, "target_hhmm", "10:00")
        self.telegram_enabled = bool(getattr(self.app, "telegram_enabled", True))
        self.auto_relogin = bool(getattr(self.app, "auto_relogin", True))
        self.monitor_interval = float(getattr(self.app, "monitor_interval", 60.0))
        self.no_monitor = bool(getattr(self.app, "no_monitor", False))
        self.target = next_war_target(hhmm=self.target_hhmm)

        self.table = self.query_one("#status-table", DataTable)
        self.log_pane = self.query_one("#log-pane", RichLog)
        self.cd_static = self.query_one("#countdown", Static)
        self.summary_static = self.query_one("#summary-box", Static)
        self.last_err = self.query_one("#last-err", Static)
        self.loading_row = self.query_one("#loading-row", Horizontal)
        self.loading_text = self.query_one("#loading-text", Static)
        self.btn_start = self.query_one("#btn-start", Button)

        for label, key, width in (("Alias", "alias", 7), ("Lokasi", "lokasi", 15),
                                  ("Sesi", "sesi", 6), ("Token", "token", 5),
                                  ("Captcha", "captcha", 7), ("Status", "status", 8),
                                  ("Tiket", "tiket", 32), ("QR", "qr", 2)):
            self._col_keys[key] = self.table.add_column(label, key=key, width=width)
        for acc in self.accounts:
            st = self.state[acc.alias]
            rk = self.table.add_row(
                Text(acc.alias, style=ALIAS), st["lokasi"], _cell(st["sesi"]),
                _cell(st["token"]), _cell(st["captcha"]), _cell(st["status"]),
                _cell(st["tiket"]), _cell(st["qr"]), key=acc.alias,
            )
            self._row_keys[acc.alias] = rk
        self.table.focus()

        self.table.loading = True
        self.loading_row.display = True
        self.loading_text.update("Memeriksa sesi semua akun ...")
        self._append_log(None, {"level": "INFO", "ts": time.time(),
                                "msg": f"dashboard siap · {len(self.accounts)} akun · "
                                       f"target {self.target.strftime('%H:%M:%S')} WIB"})
        self._update_summary()
        self._update_countdown()

        self.set_interval(0.08, self._drain)
        self.set_interval(0.25, self._update_countdown)
        threading.Thread(target=self._monitor_thread, daemon=True, name="session-monitor").start()

    def on_unmount(self) -> None:
        self._monitor_stop.set()

    # -- queue / events ---------------------------------------------------
    def _push(self, kind: str, alias: str | None, data: dict[str, Any]) -> None:
        self._queue.put((kind, alias, data))

    def _engine_emit(self, kind: str, alias: str | None, data: dict[str, Any]) -> None:
        self._push(kind, alias, data)

    def _drain(self) -> None:
        for _ in range(300):
            try:
                kind, alias, data = self._queue.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self._append_log(alias, data)
            elif kind == "state":
                self._apply_state(alias, data)
            elif kind == "ticket":
                if alias:
                    self.tickets_meta[alias] = dict(data.get("ticket") or {})
            elif kind == "ui":
                self._apply_ui(data)
            elif kind == "notify":
                self.app.notify(data.get("msg", ""),
                                severity=data.get("severity", "information"),
                                timeout=data.get("timeout", 6))
            elif kind == "bell":
                try:
                    self.app.bell()
                except Exception:
                    pass
            elif kind == "done":
                self._on_done(data)

    def _log_file_path(self) -> Path:
        return state_dir(create=True) / "results" / f"tui_{now_wib().strftime('%Y%m%d')}.log"

    def _persist_log(self, ts: str, alias: str | None, level: str, msg: str) -> None:
        try:
            path = self._log_file_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(f"[{ts}] [{(alias or '-'):<10}] {level:<4} {msg}\n")
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        except OSError:
            pass

    def _persist_marker(self, text: str) -> None:
        try:
            path = self._log_file_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(f"=== {text}\n")
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        except OSError:
            pass

    def _append_log(self, alias: str | None, data: dict[str, Any]) -> None:
        ts = _fmt_clock(float(data.get("ts", time.time())))
        level = str(data.get("level", "INFO")).upper()
        icon, color = LEVEL_ICON.get(level, ("›", INFO))
        raw_msg = str(data.get("msg", ""))
        line = Text()
        line.append(f"{ts} ", style="#475569")
        if alias:
            line.append(f"{str(alias):<10} ", style=f"bold {ALIAS}")
        line.append(f"{icon} {level:<4} ", style=color)
        line.append(raw_msg, style=TEXT if level != "ERR" else ERR)
        self.log_pane.write(line)
        self._persist_log(ts, alias, level, raw_msg)
        if level == "ERR":
            shown = raw_msg if len(raw_msg) <= 110 else raw_msg[:107] + "..."
            prefix = f"{alias}: " if alias else ""
            self.last_err.update(Text(f"✖ {prefix}{shown}", style=ERR))

    def _set_cells(self, alias: str, mapping: dict[str, str]) -> None:
        for key, value in mapping.items():
            if key in self._col_keys and alias in self._row_keys:
                try:
                    self.table.update_cell(self._row_keys[alias], self._col_keys[key],
                                           _cell(str(value)))
                except Exception:
                    pass

    def _apply_state(self, alias: str | None, data: dict[str, Any]) -> None:
        if not alias or alias not in self.state:
            return
        self.state[alias].update({k: str(v) for k, v in data.items() if v is not None})
        mapping = {}
        for key, _label in STATE_COLUMNS:
            if key in data and data[key] is not None:
                mapping[key] = str(data[key])
        if mapping:
            self._set_cells(alias, mapping)
        self._update_summary()

    def _apply_ui(self, data: dict[str, Any]) -> None:
        action = data.get("action")
        if action == "loading":
            on = bool(data.get("on"))
            self.loading_row.display = on
            if data.get("text"):
                self.loading_text.update(str(data["text"]))
        elif action == "loading_text":
            self.loading_text.update(str(data.get("text", "")))
        elif action == "table_loading":
            self.table.loading = bool(data.get("on"))
        elif action == "engine_error":
            self._append_log(None, {"level": "ERR", "ts": time.time(),
                                    "msg": f"engine error: {data.get('msg', '')}"})

    def _update_summary(self) -> None:
        vals = list(self.state.values())
        n = len(vals)
        sesi_ok = sum(1 for v in vals if str(v.get("sesi", "")).startswith("OK"))
        token_ok = sum(1 for v in vals if v.get("token") == "OK")
        captcha_ok = sum(1 for v in vals if str(v.get("captcha", "")).startswith("VALID"))
        sukses = sum(1 for v in vals
                     if v.get("status") in ("QR OK", "SUKSES", "SUKSES (QR tunda)"))
        self.summary_static.update(
            f"sesi {sesi_ok}/{n} · token {token_ok}/{n} · captcha {captcha_ok}/{n} · "
            f"tiket {sukses}/{n}")

    def _update_countdown(self) -> None:
        if self.war_running:
            return
        rem = (self.target - now_wib()).total_seconds()
        if rem > 0:
            h = int(rem // 3600)
            m = int((rem % 3600) // 60)
            s = int(rem % 60)
            left = f"{h}j {m:02d}m {s:02d}d" if h else f"{m:02d}m {s:02d}d"
            if self.target.astimezone(WIB).date() != now_wib().date():
                text = f"target besok {self.target.strftime('%d %b %H:%M:%S')} WIB · mulai dalam {left}"
            else:
                text = f"target {self.target.strftime('%H:%M:%S')} WIB · mulai dalam {left}"
        elif rem > -3600:
            text = f"target {self.target.strftime('%H:%M:%S')} WIB · jendela berjalan"
        else:
            text = f"target {self.target.strftime('%H:%M:%S')} WIB · lewat (tekan Mulai untuk jadwal baru)"
        self.cd_static.update(text)

    # -- session monitor --------------------------------------------------
    def _monitor_thread(self) -> None:
        self._session_check_worker(relogin=True, initial=True)
        if self.no_monitor:
            return
        while not self._monitor_stop.wait(self.monitor_interval):
            if self.war_running or self.monitor_paused:
                continue
            self._session_check_worker(relogin=True, initial=False)

    def _session_check_worker(self, relogin: bool = True, initial: bool = False) -> None:
        if not self._session_lock.acquire(blocking=False):
            return
        try:
            if initial:
                self._push("ui", None, {"action": "table_loading", "on": True})
            for acc in self.accounts:
                if self.war_running or self._monitor_stop.is_set():
                    break
                self._push("state", acc.alias, {"sesi": "CEK…"})
                status, detail = S.check_account(acc.alias)
                if status == "ok":
                    age = S.session_age_label(acc.alias)
                    self._push("state", acc.alias, {"sesi": f"OK {age}".strip()})
                elif status == "ineligible":
                    self._push("state", acc.alias, {
                        "sesi": "TIDAK", "status": "TIDAK ELIGIBLE",
                        "error": detail[:120],
                    })
                    self._push("log", acc.alias, {
                        "level": "ERR", "ts": time.time(),
                        "msg": f"tidak memenuhi syarat Makanan Sehat: {detail}",
                    })
                elif status == "expired":
                    self._push("log", acc.alias, {
                        "level": "WARN", "ts": time.time(),
                        "msg": "sesi habis / cookie tidak valid",
                    })
                    if relogin and self.auto_relogin:
                        self._push("bell", None, {})
                        self._push("state", acc.alias, {"sesi": "LOGIN…"})
                        ok, msg = S.relogin_account(acc.alias, acc, timeout=240.0)
                        if ok:
                            age = S.session_age_label(acc.alias)
                            self._push("state", acc.alias, {"sesi": f"OK {age}".strip()})
                            self._push("log", acc.alias, {
                                "level": "OK", "ts": time.time(),
                                "msg": f"login ulang OK: {msg}",
                            })
                        else:
                            self._push("state", acc.alias, {"sesi": "HABIS"})
                            self._push("log", acc.alias, {
                                "level": "ERR", "ts": time.time(),
                                "msg": f"login ulang gagal: {msg}",
                            })
                            self._push("notify", None, {
                                "msg": f"Sesi '{acc.alias}' habis — login ulang gagal",
                                "severity": "error", "timeout": 8,
                            })
                    else:
                        self._push("bell", None, {})
                        self._push("state", acc.alias, {"sesi": "HABIS"})
                else:
                    self._push("state", acc.alias, {"sesi": "WARN"})
                    self._push("log", acc.alias, {
                        "level": "WARN", "ts": time.time(),
                        "msg": f"cek sesi error: {detail}",
                    })
        finally:
            self._push("ui", None, {"action": "loading", "on": False})
            if initial:
                self._push("ui", None, {"action": "table_loading", "on": False})
            self._session_lock.release()
            if initial:
                self._initial_check_done.set()

    def _relogin_worker(self, alias: str) -> None:
        acc = self.by_alias.get(alias)
        if acc is None:
            return
        if not self._session_lock.acquire(blocking=False):
            self._push("notify", None, {"msg": "Cek sesi lain sedang berjalan, coba lagi.",
                                        "severity": "warning"})
            return
        try:
            self._push("ui", None, {"action": "loading", "on": True,
                                    "text": f"Login ulang '{alias}' ..."})
            self._push("state", alias, {"sesi": "LOGIN…"})
            self._push("log", alias, {"level": "INFO", "ts": time.time(),
                                      "msg": "login ulang manual ..."})
            ok, msg = S.relogin_account(alias, acc, timeout=240.0)
            if ok:
                age = S.session_age_label(alias)
                self._push("state", alias, {"sesi": f"OK {age}".strip()})
                self._push("log", alias, {"level": "OK", "ts": time.time(),
                                          "msg": f"login ulang OK: {msg}"})
            else:
                self._push("state", alias, {"sesi": "HABIS"})
                self._push("log", alias, {"level": "ERR", "ts": time.time(),
                                          "msg": f"login ulang gagal: {msg}"})
        finally:
            self._push("ui", None, {"action": "loading", "on": False})
            self._session_lock.release()

    # -- war --------------------------------------------------------------
    def _selected_alias(self) -> str | None:
        try:
            cell_key = self.table.coordinate_to_cell_key(self.table.cursor_coordinate)
            alias = cell_key.row_key.value
            if alias in self.state:
                return str(alias)
        except Exception:
            pass
        return self.accounts[0].alias if self.accounts else None

    def _has_ticket(self, alias: str, day: str) -> bool:
        p = state_dir() / "tickets" / day / f"{alias}.png"
        try:
            return p.is_file() and p.stat().st_size > 0
        except OSError:
            return False

    def _all_have_ticket(self, day: str) -> bool:
        return bool(self.accounts) and all(self._has_ticket(a.alias, day) for a in self.accounts)

    def _start_war(self) -> None:
        if self.war_running:
            self.app.notify("War sedang berjalan.", severity="warning")
            return
        if self._session_lock.locked():
            self.app.notify("Cek sesi masih berjalan, tunggu sebentar.", severity="warning")
            return
        today = now_wib().date()
        today_day = today.strftime("%Y%m%d")
        self.target = next_war_target(hhmm=self.target_hhmm)
        planned_future = self.target.astimezone(WIB).date() != today
        if planned_future and self._all_have_ticket(today_day):
            n = len(self.accounts)
            self.app.notify(
                f"War hari ini sudah selesai: {n}/{n} akun sudah punya tiket ({today_day}). "
                f"Tidak dijadwalkan ulang.",
                severity="information", timeout=8)
            self._append_log(None, {
                "level": "OK", "ts": time.time(),
                "msg": f"war hari ini sudah selesai: {n}/{n} akun sudah punya tiket "
                       f"({today_day}) — tidak menjadwalkan war baru",
            })
            self._update_countdown()
            return
        day = self.target.astimezone(WIB).strftime("%Y%m%d")
        holder = warlock.holder(day)
        if holder:
            self.app.notify(
                f"War lain sedang berjalan (pid {holder.get('pid', '?')}) — tunggu selesai.",
                severity="warning")
            self._append_log(None, {
                "level": "WARN", "ts": time.time(),
                "msg": f"war ditolak: kunci tanggal {day} dipegang pid {holder.get('pid', '?')}",
            })
            return
        ineligible = [a.alias for a in self.accounts
                      if str(self.state.get(a.alias, {}).get("sesi", "")).startswith("TIDAK")]
        if ineligible:
            self._append_log(None, {
                "level": "WARN", "ts": time.time(),
                "msg": f"pra-war: akun tidak eligible akan dilewati: {', '.join(ineligible)}",
            })
        if planned_future:
            missing = [a.alias for a in self.accounts
                       if not self._has_ticket(a.alias, today_day)]
            self._append_log(None, {
                "level": "WARN", "ts": time.time(),
                "msg": f"jendela hari ini lewat; {', '.join(missing)} belum punya tiket "
                       f"hari ini — menjadwalkan target {self.target.strftime('%d %b %H:%M')} WIB "
                       f"(tekan X untuk batal)",
            })
            self.app.notify(
                f"Jendela hari ini lewat — war dijadwalkan "
                f"{self.target.strftime('%d %b %H:%M')} WIB. Tekan X untuk batal.",
                severity="warning", timeout=8)
        cfg = WarConfig(target=self.target, telegram=self.telegram_enabled)
        self.engine = WarEngine(self.accounts, cfg, emit=self._engine_emit)
        self.war_running = True
        self.monitor_paused = True
        for acc in self.accounts:
            self.state[acc.alias].update({
                "token": "-", "captcha": "-", "status": "menunggu", "tiket": "-", "qr": "-",
            })
            self._set_cells(acc.alias, {
                "token": "-", "captcha": "-", "status": "menunggu", "tiket": "-", "qr": "-",
            })
        self.btn_start.disabled = True
        self.loading_row.display = True
        self.last_err.update("")
        if planned_future:
            self.cd_static.update(
                f"war dijadwalkan {self.target.strftime('%d %b %H:%M:%S')} WIB · menunggu")
            self.loading_text.update(
                f"War dijadwalkan {self.target.strftime('%d %b %H:%M')} WIB — "
                f"menunggu (X batal) ...")
        else:
            self.cd_static.update(f"target {self.target.strftime('%H:%M:%S')} WIB · war berjalan")
            self.loading_text.update(f"War berjalan — target {self.target.strftime('%H:%M:%S')} WIB ...")
        self._persist_marker(
            f"run {now_wib().isoformat(timespec='seconds')} target "
            f"{self.target.isoformat(timespec='seconds')} akun "
            f"{', '.join(a.alias for a in self.accounts)}")
        self._append_log(None, {
            "level": "INFO", "ts": time.time(),
            "msg": f"war dimulai: target {self.target.strftime('%d %b %Y %H:%M:%S')} WIB · "
                   f"{len(self.accounts)} akun",
        })
        self._update_summary()
        threading.Thread(target=self._engine_run_thread, daemon=True, name="war-engine").start()

    def _engine_run_thread(self) -> None:
        try:
            assert self.engine is not None
            self.engine.run()
        except Exception as exc:  # noqa: BLE001
            self._push("ui", None, {"action": "engine_error", "msg": str(exc)[:160]})
            summary = self.engine.summary() if self.engine else {}
            self._push("done", None, {"summary": summary, "result_path": ""})

    def _on_done(self, data: dict[str, Any]) -> None:
        self.war_running = False
        self.monitor_paused = False
        self.btn_start.disabled = False
        self.loading_row.display = False
        s = data.get("summary") or {}
        sukses = int(s.get("sukses", 0))
        total = int(s.get("total", 0))
        acc_info = s.get("accounts") or {}
        sudah = sum(1 for v in acc_info.values() if str(v.get("status")) == "SUDAH ADA")
        already_done = bool(total) and sukses == 0 and sudah == total
        if already_done:
            self._append_log(None, {
                "level": "OK", "ts": time.time(),
                "msg": f"war hari ini sudah selesai: {sudah}/{total} akun sudah punya tiket "
                       f"— tidak ada yang diulang",
            })
            self.app.notify(
                f"War hari ini sudah selesai: {sudah}/{total} akun sudah punya tiket.",
                severity="information", timeout=8)
        else:
            self._append_log(None, {
                "level": "OK" if sukses else "WARN", "ts": time.time(),
                "msg": f"war selesai: sukses {sukses}/{total} · QR {s.get('qr_ok', 0)} · "
                       f"hasil {data.get('result_path') or '-'}",
            })
            self.app.notify(
                f"War selesai: {sukses}/{total} tiket · QR {s.get('qr_ok', 0)}",
                severity="information" if sukses else "warning", timeout=8,
            )
        self._update_summary()
        self._update_countdown()
        try:
            self.app.bell()
        except Exception:
            pass

    # -- actions ----------------------------------------------------------
    def action_start_war(self) -> None:
        self._start_war()

    def action_cancel_war(self) -> None:
        if not self.war_running or self.engine is None:
            self.app.notify("Tidak ada war yang sedang berjalan.", severity="information")
            return
        self.engine.stop_event.set()
        self._append_log(None, {
            "level": "WARN", "ts": time.time(),
            "msg": "war dibatalkan pengguna (X) — menunggu thread berhenti",
        })
        self.app.notify("Membatalkan war ...", severity="warning", timeout=6)

    def action_check_sessions(self) -> None:
        if self.war_running:
            self.app.notify("War sedang berjalan.", severity="warning")
            return
        self.loading_row.display = True
        self.loading_text.update("Memeriksa sesi semua akun ...")
        threading.Thread(target=self._session_check_worker, kwargs={"relogin": True},
                         daemon=True).start()

    def action_relogin_selected(self) -> None:
        if self.war_running:
            self.app.notify("War sedang berjalan.", severity="warning")
            return
        alias = self._selected_alias()
        if not alias:
            return
        threading.Thread(target=self._relogin_worker, args=(alias,), daemon=True).start()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id == "status-table":
            self.action_show_qr()

    def action_show_qr(self) -> None:
        alias = self._selected_alias()
        if not alias:
            return
        ticket = self.engine.ticket_for(alias) if self.engine else None
        if ticket is None:
            ticket = self.tickets_full.get(alias)
        if ticket is None:
            self.app.notify(f"QR untuk '{alias}' belum ada. Tekan v untuk cek riwayat.",
                            severity="warning")
            return
        acc = self.by_alias.get(alias)
        qr_path = self.state.get(alias, {}).get("qr_path", "") or ""
        self.app.push_screen(QRModal(alias, ticket, qr_path, acc.chat_id if acc else ""))

    def action_refresh_riwayat(self) -> None:
        if self.war_running:
            self.app.notify("War sedang berjalan.", severity="warning")
            return
        alias = self._selected_alias()
        acc = self.by_alias.get(alias) if alias else None
        if alias is None or acc is None:
            return
        threading.Thread(target=self._refresh_riwayat_worker, args=(alias, acc),
                         daemon=True).start()

    def _refresh_riwayat_worker(self, alias: str, acc: A.Account) -> None:
        self._push("log", alias, {"level": "INFO", "ts": time.time(),
                                  "msg": "cek riwayat terbaru ..."})
        cookies = S.load_cookie_for(alias)
        if not cookies:
            self._push("log", alias, {"level": "ERR", "ts": time.time(),
                                      "msg": "cookie sesi tidak ada; login ulang dulu"})
            return
        try:
            html = W.FormClient(cookies).riwayat()
        except W.WarError as exc:
            self._push("log", alias, {"level": "ERR", "ts": time.time(),
                                      "msg": f"gagal cek riwayat: {str(exc)[:120]}"})
            return
        ticket = QR.latest_ticket(html)
        if ticket is None:
            self._push("log", alias, {"level": "WARN", "ts": time.time(),
                                      "msg": "belum ada tiket dengan QR di riwayat"})
            self._push("notify", None, {"msg": f"Riwayat '{alias}': belum ada tiket ber-QR.",
                                        "severity": "warning"})
            return
        try:
            day = now_wib().strftime("%Y%m%d")
            png_path = state_dir(create=True) / "tickets" / day / f"{alias}.png"
            QR.save_qr_png(ticket.qr_data, png_path, ticket=ticket, alias=alias)
        except Exception as exc:  # noqa: BLE001
            self._push("log", alias, {"level": "WARN", "ts": time.time(),
                                      "msg": f"gagal menyimpan QR: {str(exc)[:100]}"})
            png_path = ""
        self.tickets_full[alias] = ticket
        if self.engine is not None:
            self.engine._tickets[alias] = ticket
        date_tail = ticket.date.split(",")[-1].strip() if "," in ticket.date else ticket.date
        label = f"#{ticket.no} · {date_tail} · {ticket.location}"[:52]
        self._push("state", alias, {
            "tiket": label, "qr": "OK", "qr_path": str(png_path) if png_path else "",
            "status": "QR OK", "error": "",
        })
        self._push("log", alias, {
            "level": "OK", "ts": time.time(),
            "msg": f"riwayat terbaru: TIKET #{ticket.no} {ticket.date} | {ticket.location}",
        })
        self._push("notify", None, {
            "msg": f"Tiket '{alias}' #{ticket.no} siap (tekan q untuk QR).",
            "severity": "information",
        })

    def action_send_telegram(self) -> None:
        alias = self._selected_alias()
        if not alias:
            return
        acc = self.by_alias.get(alias)
        qr_path = self.state.get(alias, {}).get("qr_path", "")
        if acc is None or not acc.chat_id:
            self.app.notify(f"Akun '{alias}' belum punya chat_id Telegram.", severity="warning")
            return
        if not qr_path or not Path(qr_path).exists():
            self.app.notify(f"QR untuk '{alias}' belum tersedia.", severity="warning")
            return
        ticket = self.engine.ticket_for(alias) if self.engine else None
        caption = ""
        if ticket is not None:
            caption = f"Tiket Makanan Sehat #{ticket.no} · {ticket.date} · {ticket.location}"
        threading.Thread(target=self._send_tg_worker, args=(alias, acc.chat_id, qr_path, caption),
                         daemon=True).start()

    def _send_tg_worker(self, alias: str, chat_id: str, qr_path: str, caption: str) -> None:
        ok, msg = TG.send_photo(chat_id, qr_path, caption)
        self._push("log", alias, {
            "level": "OK" if ok else "WARN", "ts": time.time(),
            "msg": "QR dikirim ke Telegram" if ok else f"kirim Telegram gagal: {msg}",
        })
        self._push("notify", None, {
            "msg": f"Telegram '{alias}': {'terkirim' if ok else msg}",
            "severity": "information" if ok else "error",
        })

    def action_back(self) -> None:
        if self.war_running:
            self.app.notify("War sedang berjalan; tunggu selesai.", severity="warning")
            return
        self.app.pop_screen()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-start":
            self._start_war()


# ---------------------------------------------------------------------------
# Modal QR
# ---------------------------------------------------------------------------

class QRModal(ModalScreen):
    BINDINGS = [
        Binding("s", "save_png", "Simpan PNG"),
        Binding("escape", "close", "Tutup"),
    ]

    def __init__(self, alias: str, ticket: QR.TicketInfo, qr_path: str, chat_id: str):
        super().__init__()
        self.alias = alias
        self.ticket = ticket
        self.qr_path = qr_path
        self.chat_id = chat_id

    def compose(self) -> ComposeResult:
        t = self.ticket
        with Vertical(id="qr-card"):
            yield Static(Text.assemble(
                ("TIKET ", f"bold {ACCENT}"), (self.alias, f"bold {TEXT}"),
                ("  #", DIM), (str(t.no), f"bold {TEXT}")), id="qr-title")
            yield Static(Text.assemble(
                ("No      : ", DIM), (f"#{t.no}", f"bold {TEXT}"),
                ("\nTanggal : ", DIM), (t.date, TEXT),
                ("\nLokasi  : ", DIM), (t.location, f"bold {ACCENT}")), id="qr-info")
            with VerticalScroll(id="qr-scroll"):
                yield Static(Text.from_markup(QR.qr_rich_markup(t.qr_data)), id="qr-art")
            yield Static(Text(f"PNG: {self.qr_path or '-'}"), id="qr-meta")
            with Horizontal(id="qr-buttons"):
                if self.chat_id:
                    yield Button("Kirim Telegram", id="qr-tg", variant="primary")
                yield Button("Simpan PNG", id="qr-save")
                yield Button("Tutup", id="qr-close")

    def _target_png(self) -> Path:
        if self.qr_path:
            return Path(self.qr_path)
        day = now_wib().strftime("%Y%m%d")
        return state_dir(create=True) / "tickets" / day / f"{self.alias}.png"

    def action_save_png(self) -> None:
        try:
            path = QR.save_qr_png(self.ticket.qr_data, self._target_png(),
                                  ticket=self.ticket, alias=self.alias)
        except Exception as exc:  # noqa: BLE001
            self.app.notify(f"Gagal simpan PNG: {str(exc)[:100]}", severity="error", timeout=6)
            return
        self.qr_path = str(path)
        self.query_one("#qr-meta", Static).update(Text(f"PNG: {path}"))
        self.app.notify(f"QR disimpan: {path}", severity="information", timeout=6)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "qr-close":
            self.dismiss()
        elif bid == "qr-save":
            self.action_save_png()
        elif bid == "qr-tg":
            t = self.ticket
            caption = f"Tiket Makanan Sehat #{t.no} · {t.date} · {t.location}"
            threading.Thread(target=self._tg_worker, args=(caption,),
                             daemon=True, name="qr-telegram").start()

    def _tg_worker(self, caption: str) -> None:
        ok, msg = TG.send_photo(self.chat_id, self.qr_path or "", caption)
        text = "QR dikirim ke Telegram." if ok else f"Kirim Telegram gagal: {msg}"
        sev = "information" if ok else "error"
        try:
            self.app.call_from_thread(self.app.notify, text, severity=sev, timeout=6)
        except Exception:  # noqa: BLE001
            pass

    def action_close(self) -> None:
        self.dismiss()


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

class DipsmbgApp(App):
    CSS = CSS
    TITLE = "dipsmbg"
    SUB_TITLE = "DHANXXII"

    def __init__(self, args: argparse.Namespace):
        super().__init__()
        raw_target = getattr(args, "target", "") or "10:00"
        self.target_hhmm = parse_target_hhmm(raw_target) or "10:00"
        self.telegram_enabled = not args.no_telegram
        self.auto_relogin = not args.no_auto_relogin
        self.no_monitor = args.no_monitor
        self.monitor_interval = args.monitor_interval
        self.accounts_file = args.accounts_file

    def on_mount(self) -> None:
        self.push_screen(HomeScreen())


# ---------------------------------------------------------------------------
# Snapshot non-TUI
# ---------------------------------------------------------------------------

def snapshot(accounts_file: str | None = None) -> int:
    try:
        accounts = A.load_accounts(accounts_file or None)
    except ValueError as exc:
        print(f"ERR: {exc}")
        return 2
    if not accounts:
        print(f"belum ada akun di {A.accounts_file()}")
        return 2
    target = next_war_target()
    print(f"# snapshot {now_wib().strftime('%Y-%m-%d %H:%M:%S')} WIB | target {target.strftime('%H:%M:%S')} WIB")
    rc = 0
    for acc in accounts:
        status, detail = S.check_account(acc.alias)
        age = S.session_age_label(acc.alias) if status == "ok" else ""
        extra = f" {age}" if age else ""
        tail = f" ({detail})" if detail else ""
        print(f"{acc.alias:<12} {A.lokasi_label(acc.lokasi):<18} sesi={status}{extra}{tail}")
        if status != "ok":
            rc = 1
            continue
        cookies = S.load_cookie_for(acc.alias)
        try:
            client = W.FormClient(cookies)
            html = client.get_page()
            _fields, opts, _t = W.parse_page(html)
            opt = W.pick_option(opts, acc.prefs())
            en = sum(1 for o in opts if not o.disabled)
            if opt:
                print(f"    target: {opt.date} | {opt.loc} | sisa kuota {opt.kuota}")
            else:
                print("    target: - (belum ada opsi enabled yang cocok)")
            print(f"    opsi={len(opts)} enabled={en}")
        except W.WarError as exc:
            print(f"    gagal fetch: {str(exc)[:100]}")
            rc = 1
    return rc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="TUI dipsmbg — single/batch war Makanan Sehat UNDIP sampai QR.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Contoh:\n"
            "  python3 tools/makanansehat_tui.py\n"
            "  python3 tools/makanansehat_tui.py --snapshot\n"
            "Jam target diatur di dalam TUI (menu \"Jam target war\"); --target opsional.\n"
        ),
    )
    p.add_argument("--target", default="",
                   help="opsional — override jam target WIB HH:MM (default 10:00; bisa diubah di TUI)")
    p.add_argument("--no-telegram", action="store_true",
                   help="jangan kirim QR otomatis ke Telegram walau chat_id terisi")
    p.add_argument("--no-monitor", action="store_true",
                   help="matikan monitor sesi berkala (cek awal tetap jalan)")
    p.add_argument("--monitor-interval", type=float, default=60.0,
                   help="interval monitor sesi dalam detik (default 60)")
    p.add_argument("--no-auto-relogin", action="store_true",
                   help="jangan login ulang otomatis saat monitor mendapati sesi habis")
    p.add_argument("--accounts-file", default="",
                   help="file JSON akun (default $DIPSMBG_STATE_DIR/accounts.json)")
    p.add_argument("--snapshot", action="store_true",
                   help="cetak status sesi + opsi halaman tanpa TUI lalu keluar")
    return p


def main() -> int:
    args = build_parser().parse_args()
    if args.snapshot:
        return snapshot(args.accounts_file or None)
    app = DipsmbgApp(args)
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
