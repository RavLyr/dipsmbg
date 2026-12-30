#!/usr/bin/env python3
"""tests/test_war.py — unit test inti dipsmbg (tanpa jaringan, tanpa kredensial).

Jalankan: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent / "tools"
sys.path.insert(0, str(TOOLS))

_TMP = tempfile.TemporaryDirectory(prefix="dipsmbg-test-")
os.environ["DIPSMBG_STATE_DIR"] = _TMP.name

import accounts as A  # noqa: E402
import makanansehat_batch as B  # noqa: E402
import makanansehat_war as W  # noqa: E402
import qr_utils as QR  # noqa: E402
import warlock  # noqa: E402

WIB = timezone(timedelta(hours=7))
TARGET = datetime(2026, 12, 30, 10, 0, 0, tzinfo=WIB)
TODAY_LABEL = W.tanggal_label_id(TARGET)
YESTERDAY_LABEL = W.tanggal_label_id(TARGET - timedelta(days=1))


def page_html(options: list[dict]) -> str:
    opts = []
    for o in options:
        attrs = " disabled" if o.get("disabled") else ""
        opts.append(f'<option value="{o["value"]}"{attrs}>{o["label"]}</option>')
    return (
        '<form id="reg_ddart_covid" method="post">'
        '<input name="nama" value="A">'
        '<input name="tanggal" value="opaque-lama">'
        '<select name="tanggal">' + "".join(opts) + "</select>"
        '<img src="/makanansehat/pendaftaran/captcha_image?t=123">'
        "</form>"
    )


def riwayat_html(rows: list[tuple[str, str, str]]) -> str:
    body = []
    for no, date, loc in rows:
        body.append(
            f"<tr><td>{no}</td><td>{date}</td><td>{loc}</td>"
            f'<td><div class="qr-container" data-id="QR-{no}"></div></td></tr>'
        )
    return (
        '<table class="table table-hover"><thead><tr><th>No</th></tr></thead>'
        "<tbody>" + "".join(body) + "</tbody></table>"
    )


class TestNextWarTarget(unittest.TestCase):
    def test_before_target_returns_today(self):
        now = datetime(2026, 12, 30, 9, 30, tzinfo=WIB)
        self.assertEqual(B.next_war_target(now), TARGET)

    def test_inside_window_returns_now(self):
        now = datetime(2026, 12, 30, 10, 20, tzinfo=WIB)
        self.assertEqual(B.next_war_target(now), now)

    def test_after_window_returns_tomorrow(self):
        now = datetime(2026, 12, 30, 11, 30, tzinfo=WIB)
        self.assertEqual(B.next_war_target(now), TARGET + timedelta(days=1))

    def test_custom_hhmm(self):
        now = datetime(2026, 12, 30, 7, 0, tzinfo=WIB)
        got = B.next_war_target(now, hhmm="08:15")
        self.assertEqual(got.strftime("%H:%M"), "08:15")


class TestParsePage(unittest.TestCase):
    def test_options_and_fields(self):
        html = page_html([
            {"value": "v1", "label": f"{TODAY_LABEL} - Lokasi Auditorium Imam Bardjo, S.H. (sisa kuota 100)"},
            {"value": "v2", "label": f"{TODAY_LABEL} - Lokasi Student Center (sisa kuota 0)",
             "disabled": True},
            {"value": "v3", "label": f"{YESTERDAY_LABEL} - Lokasi Pendopo FSM (sisa kuota 0) ## sudah lewat jadwal",
             "disabled": True},
        ])
        fields, opts, cap = W.parse_page(html)
        self.assertEqual(fields.get("nama"), "A")
        self.assertNotIn("tanggal", fields)
        self.assertEqual(cap, "123")
        self.assertEqual(len(opts), 3)
        self.assertEqual(opts[0].kuota, 100)
        self.assertFalse(opts[0].disabled)
        self.assertEqual(opts[0].date, TODAY_LABEL)
        self.assertIn("Imam Bardjo", opts[0].loc)
        self.assertTrue(opts[1].disabled)
        self.assertTrue(opts[2].expired)

    def test_not_eligible(self):
        html = ("<html><body>Maaf, anda tidak memenuhi syarat untuk pengambilan makanan sehat. "
                "Saat ini layanan hanya untuk mahasiswa aktif [data anda = Undur Diri ] "
                "Verifikasi Keamanan</body></html>")
        with self.assertRaises(W.NotEligible):
            W.parse_page(html)

    def test_pick_option_priority_and_fallback(self):
        opts = [
            W.Option("a", TODAY_LABEL, False, False, 5, TODAY_LABEL, "Student Center"),
            W.Option("b", TODAY_LABEL, False, False, 5, TODAY_LABEL, "Auditorium Imam Bardjo, S.H."),
        ]
        got = W.pick_option(opts, ["imam bardjo", "student center"])
        self.assertEqual(got.value, "b")
        got_fb = W.pick_option(opts, ["pendopo fsm", "student center"])
        self.assertEqual(got_fb.value, "a")
        self.assertIsNone(W.pick_option(opts, ["sa-mwa"]))


class TestDiagnose(unittest.TestCase):
    def _opt(self, date, loc, kuota, disabled=True):
        return W.Option("v", loc, disabled, False, kuota, date, loc)

    def test_libur(self):
        txt = W.diagnose_options([self._opt(YESTERDAY_LABEL, "Student Center", 0)],
                                 ["imam bardjo"], TARGET)
        self.assertIn("libur", txt.lower())

    def test_kuota_habis(self):
        txt = W.diagnose_options([self._opt(TODAY_LABEL, "Student Center", 0),
                                  self._opt(TODAY_LABEL, "Imam Bardjo", 0)],
                                 ["imam bardjo"], TARGET)
        self.assertIn("KUOTA HABIS", txt)

    def test_taken(self):
        txt = W.diagnose_options([self._opt(TODAY_LABEL, "Student Center", 40)],
                                 ["imam bardjo"], TARGET, taken_today=True)
        self.assertIn("sudah terdaftar", txt)

    def test_lokasi_lain_enabled(self):
        txt = W.diagnose_options([self._opt(TODAY_LABEL, "Student Center", 40, disabled=False)],
                                 ["imam bardjo"], TARGET)
        self.assertIn("Student Center", txt)


class TestVerifyTicket(unittest.TestCase):
    def _engine(self):
        acc = A.Account(alias="t", email="t@x", password="p", lokasi=3)
        cfg = B.WarConfig(target=TARGET, use_lock=False)
        return B.WarEngine([acc], cfg)

    def test_rejects_when_no_baseline(self):
        eng = self._engine()
        client = mock.Mock()
        client.riwayat.return_value = riwayat_html([("40", TODAY_LABEL, "Imam Bardjo")])
        t, _rows = eng._verify_ticket(client, "t", None, None, TARGET.timestamp() + 5,
                                      max_wait_s=0)
        self.assertIsNone(t)

    def test_rejects_old_date_ticket_even_if_rows_grew(self):
        eng = self._engine()
        client = mock.Mock()
        client.riwayat.return_value = riwayat_html([
            ("39", YESTERDAY_LABEL, "Imam Bardjo"),
            ("38", YESTERDAY_LABEL, "Imam Bardjo"),
        ])
        t, rows = eng._verify_ticket(client, "t", 1, "38", TARGET.timestamp() + 5, max_wait_s=0)
        self.assertIsNone(t)
        self.assertEqual(rows, 2)

    def test_accepts_new_target_date_ticket(self):
        eng = self._engine()
        client = mock.Mock()
        client.riwayat.return_value = riwayat_html([
            ("40", TODAY_LABEL, "Imam Bardjo"),
            ("39", YESTERDAY_LABEL, "Imam Bardjo"),
        ])
        t, rows = eng._verify_ticket(client, "t", 1, "39", TARGET.timestamp() + 5, max_wait_s=0)
        self.assertIsNotNone(t)
        self.assertEqual(t.no, "40")
        self.assertEqual(rows, 2)

    def test_rejects_unchanged_old_ticket(self):
        eng = self._engine()
        client = mock.Mock()
        client.riwayat.return_value = riwayat_html([("39", YESTERDAY_LABEL, "Imam Bardjo")])
        t, _ = eng._verify_ticket(client, "t", 1, "39", TARGET.timestamp() + 5, max_wait_s=0)
        self.assertIsNone(t)


class FakeSaveClient:
    def __init__(self, page: str, riwayat: str, fail_save: bool = True):
        self.page = page
        self.riwayat_html = riwayat
        self.fail_save = fail_save
        self.saved = 0
        self.riwayat_calls = 0

    def get_page(self) -> str:
        return self.page

    def save(self, fields, opt, token):
        self.saved += 1
        if self.fail_save:
            raise W.WarError("request gagal: POST /save: timeout")
        resp = mock.Mock()
        resp.status_code = 200
        resp.text = "toastr.success('Simpan berhasil.')"
        return resp

    def riwayat(self) -> str:
        self.riwayat_calls += 1
        return self.riwayat_html


class TestSaveAmbiguous(unittest.TestCase):
    def _setup_engine(self, client, max_attempts=4):
        acc = A.Account(alias="t", email="t@x", password="p", lokasi=3)
        now = B.now_wib().replace(microsecond=0)
        cfg = B.WarConfig(target=now, deadline_s=10.0, max_attempts=max_attempts,
                          allow_token_gen=False, telegram=False, use_lock=False)
        eng = B.WarEngine([acc], cfg)
        eng._baseline["t"] = 0
        eng._prev_ticket_no["t"] = None
        eng._client = lambda alias: client
        eng._revalidate_captcha = lambda c, a, d: (c, True, "")
        eng._next_token = lambda alias, d: ("tok", False)
        return eng, acc

    def _page(self):
        return page_html([{"value": "v1",
                           "label": f"{TODAY_LABEL} - Lokasi Auditorium Imam Bardjo, S.H. (sisa kuota 100)"}])

    def test_timeout_then_riwayat_shows_ticket_is_success(self):
        client = FakeSaveClient(self._page(), riwayat_html([("41", TODAY_LABEL, "Imam Bardjo")]))
        eng, acc = self._setup_engine(client)
        with mock.patch.object(QR, "save_qr_png",
                               side_effect=lambda data, p, **kw: (
                                   Path(p).parent.mkdir(parents=True, exist_ok=True),
                                   Path(p).write_bytes(b"PNG"), Path(p))[2]):
            eng._war_worker(acc)
        self.assertEqual(client.saved, 1, "tidak boleh retry /save setelah riwayat membuktikan sukses")
        self.assertEqual(eng.state["t"]["status"], "QR OK")
        self.assertIn("t", eng._tickets)

    def test_timeout_without_new_ticket_fails_without_blind_retry(self):
        client = FakeSaveClient(self._page(), riwayat_html([("39", YESTERDAY_LABEL, "Imam Bardjo")]))
        eng, acc = self._setup_engine(client, max_attempts=1)
        with mock.patch.object(QR, "save_qr_png",
                               side_effect=lambda data, p, **kw: Path(p)):
            eng._war_worker(acc)
        self.assertEqual(client.saved, 1)
        self.assertEqual(eng.state["t"]["status"], "GAGAL")


class TestLock(unittest.TestCase):
    def test_lock_exclusive_and_release(self):
        day = "20991231"
        p = warlock.lock_path(day)
        if p.exists():
            p.unlink()
        self.assertIsNone(warlock.holder(day))
        w1 = warlock.WarLock(day, target="2099-12-31 10:00")
        w1.acquire()
        try:
            self.assertEqual(warlock.holder(day).get("pid"), os.getpid())
            w2 = warlock.WarLock(day, target="x")
            with self.assertRaises(warlock.WarLockBusy):
                w2.acquire()
        finally:
            w1.release()
        self.assertIsNone(warlock.holder(day))
        with warlock.WarLock(day, target="y") as w3:
            self.assertIsNotNone(warlock.holder(day))
        self.assertIsNone(warlock.holder(day))


class TestQrCard(unittest.TestCase):
    def _ticket(self):
        return QR.TicketInfo(
            no="32", date="Selasa, 29 Desember 2026",
            location="Auditorium Imam Bardjo, S.H.", qr_data="QR-TEST-PAYLOAD")

    def test_ticket_card_png_created_mode_600_and_wide(self):
        from PIL import Image

        t = self._ticket()
        with tempfile.TemporaryDirectory() as td:
            p = QR.save_qr_png(t.qr_data, Path(td) / "card.png", ticket=t, alias="1")
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            im = Image.open(p)
            self.assertGreater(im.size[0], 800)
            self.assertGreater(im.size[1], 300)

    def test_plain_qr_without_ticket_still_works(self):
        from PIL import Image

        t = self._ticket()
        with tempfile.TemporaryDirectory() as td:
            p = QR.save_qr_png(t.qr_data, Path(td) / "plain.png")
            im = Image.open(p)
            self.assertLess(im.size[0], 800)

    def test_bundled_serif_fonts_exist(self):
        root = Path(QR.__file__).resolve().parent / "fonts"
        for name in ("LiberationSerif-Regular.ttf", "LiberationSerif-Bold.ttf",
                     "LiberationSerif-Italic.ttf", "LiberationSerif-LICENSE.txt"):
            self.assertTrue((root / name).is_file(), name)

    def test_ticket_card_matches_reference_layout(self):
        t = self._ticket()
        img = QR.render_ticket_card(t, t.qr_data, alias="1")
        self.assertEqual(img.size[0], 1416)
        self.assertGreaterEqual(img.size[1], 900)

    def test_iso_date_conversion(self):
        self.assertEqual(QR._iso_date("Rabu, 30 Desember 2026"), "2026-12-30")
        self.assertEqual(QR._iso_date("2026-12-30"), "2026-12-30")
        self.assertEqual(QR._iso_date("30/12/2026"), "30/12/2026")

    def test_render_ticket_card_keeps_long_location_wrapped(self):
        t = QR.TicketInfo(
            no="104", date="Rabu, 30 Desember 2026",
            location="Auditorium Imam Bardjo, S.H. Gedung Prof. Soedarto Lantai 2",
            qr_data="QR-TEST-PAYLOAD-2")
        img = QR.render_ticket_card(t, t.qr_data, alias="dewi")
        self.assertGreaterEqual(img.size[0], 1000)


class TestTuiTicketGuard(unittest.TestCase):
    """Dasar deteksi 'war hari ini sudah selesai' di TUI."""

    def test_all_have_ticket_checks_ticket_png(self):
        import makanansehat_tui as T

        accs = [
            A.Account(alias="a", email="a@x", password="p", lokasi=3),
            A.Account(alias="b", email="b@x", password="p", lokasi=3),
        ]
        s = T.DashboardScreen(accs)
        day = "20991231"
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(T, "state_dir", lambda create=False: Path(td)):
                self.assertFalse(s._all_have_ticket(day))
                d = Path(td) / "tickets" / day
                d.mkdir(parents=True)
                (d / "a.png").write_bytes(b"x")
                self.assertFalse(s._all_have_ticket(day))
                (d / "b.png").write_bytes(b"x")
                self.assertTrue(s._all_have_ticket(day))


if __name__ == "__main__":
    unittest.main()
