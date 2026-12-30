#!/usr/bin/env python3
"""qr_utils.py — parse tiket dari halaman riwayat + gambar QR (PNG & Rich markup).

Payload QR ada di `<div class="qr-container" data-id="...">` pada halaman
`/makanansehat/pendaftaran/riwayat`. Nilai `data-id` bersifat pribadi
(setara tiket): jangan pernah dicetak ke log atau disimpan di result JSON;
hanya dirender ke PNG/QR layar.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path

from bs4 import BeautifulSoup

_pylibs = os.environ.get("PYLIBS_DIR", "")
if _pylibs and Path(_pylibs).is_dir():
    import sys
    if _pylibs not in sys.path:
        sys.path.insert(0, _pylibs)


@dataclass
class TicketInfo:
    no: str
    date: str
    location: str
    qr_data: str

    def public_dict(self) -> dict[str, str]:
        return {"no": self.no, "date": self.date, "location": self.location}


def _main_table(soup: BeautifulSoup):
    tables = soup.find_all("table")
    for t in tables:
        classes = " ".join(t.get("class") or [])
        if "table-header" in classes or "table-hover" in classes:
            return t
    return tables[0] if tables else None


def parse_tickets(html: str) -> list[TicketInfo]:
    """Semua tiket yang punya QR di halaman riwayat (urutan terbaru dulu)."""
    soup = BeautifulSoup(html or "", "html.parser")
    table = _main_table(soup)
    if table is None:
        return []
    body = table.find("tbody") or table
    out: list[TicketInfo] = []
    for tr in body.find_all("tr", recursive=False):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 3:
            continue
        qr = tr.select_one(".qr-container[data-id]")
        if qr is None:
            continue
        payload = str(qr.get("data-id") or "").strip()
        if not payload:
            continue
        out.append(TicketInfo(
            no=tds[0].get_text(" ", strip=True),
            date=tds[1].get_text(" ", strip=True),
            location=tds[2].get_text(" ", strip=True),
            qr_data=payload,
        ))
    return out


def latest_ticket(html: str) -> TicketInfo | None:
    tickets = parse_tickets(html)
    return tickets[0] if tickets else None


_FONT_DIR = Path(__file__).resolve().parent / "fonts"

# Liberation Serif (SIL OFL 1.1, ikut dibundel di tools/fonts/) — serif
# metric-compatible Times New Roman, sesuai kartu kupon referensi.
_SERIF_CANDIDATES = {
    "regular": [
        str(_FONT_DIR / "LiberationSerif-Regular.ttf"),
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
    ],
    "bold": [
        str(_FONT_DIR / "LiberationSerif-Bold.ttf"),
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    ],
    "italic": [
        str(_FONT_DIR / "LiberationSerif-Italic.ttf"),
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Italic.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf",
    ],
}


def _serif(style: str, size: int):
    from PIL import ImageFont

    for cand in _SERIF_CANDIDATES.get(style, _SERIF_CANDIDATES["regular"]):
        if Path(cand).exists():
            try:
                return ImageFont.truetype(cand, size)
            except OSError:
                continue
    return ImageFont.load_default()


_MONTHS_ID = {
    "januari": "01", "jan": "01",
    "februari": "02", "feb": "02",
    "maret": "03", "mar": "03",
    "april": "04", "apr": "04",
    "mei": "05",
    "juni": "06", "jun": "06",
    "juli": "07", "jul": "07",
    "agustus": "08", "agu": "08", "agt": "08",
    "september": "09", "sep": "09",
    "oktober": "10", "okt": "10",
    "november": "11", "nov": "11",
    "desember": "12", "des": "12",
}


def _iso_date(date_str: str) -> str:
    """`Rabu, 30 Desember 2026` -> `2026-12-30`; format lain dibiarkan apa adanya."""
    import re

    s = (date_str or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", s)
    if m:
        mm = _MONTHS_ID.get(m.group(2).lower())
        if mm:
            return f"{m.group(3)}-{mm}-{int(m.group(1)):02d}"
    return s


def _calendar_icon(size: int, color=(0, 0, 0)):
    """Ikon kalender hitam (digambar supersampled agar tepi halus)."""
    from PIL import Image, ImageDraw

    S = 4
    s = size * S
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    col = color + (255,)
    white = (255, 255, 255, 255)
    pad = round(s * 0.07)
    top = round(s * 0.16)
    bot = round(s * 0.94)
    # badan kalender
    d.rounded_rectangle([pad, top, s - pad, bot], radius=round(s * 0.11), fill=col)
    # ring binder
    rw = round(s * 0.085)
    for cx in (round(s * 0.32), round(s * 0.68)):
        d.rounded_rectangle([cx - rw // 2, round(s * 0.03), cx + rw // 2, round(s * 0.32)],
                            radius=rw // 2, fill=col)
        d.rounded_rectangle([cx - rw // 3, round(s * 0.12), cx + rw // 3, round(s * 0.26)],
                            radius=rw // 3, fill=white)
    # jendela putih + grid tanggal
    wx0, wy0 = pad + round(s * 0.10), round(s * 0.36)
    wx1, wy1 = s - pad - round(s * 0.10), bot - round(s * 0.10)
    d.rounded_rectangle([wx0, wy0, wx1, wy1], radius=round(s * 0.04), fill=white)
    dot = max(2, round(s * 0.095))
    gap_x = (wx1 - wx0 - 4 * dot) / 5
    gap_y = (wy1 - wy0 - 3 * dot) / 4
    for row in range(3):
        for col_i in range(4):
            dx0 = wx0 + gap_x + col_i * (dot + gap_x)
            dy0 = wy0 + gap_y + row * (dot + gap_y)
            d.rounded_rectangle([dx0, dy0, dx0 + dot, dy0 + dot],
                                radius=max(1, dot // 5), fill=col)
    return im.resize((size, size), Image.LANCZOS)


def _pin_icon(width: int, height: int, color=(0, 0, 0)):
    """Ikon pin lokasi (lingkaran + ekor, lubang putih)."""
    from PIL import Image, ImageDraw

    S = 4
    w, h = width * S, height * S
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    col = color + (255,)
    white = (255, 255, 255, 255)
    r = w * 0.47
    cx, cy = w / 2, w * 0.48
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=col)
    d.polygon([(cx - r * 0.83, cy + r * 0.50),
               (cx + r * 0.83, cy + r * 0.50),
               (cx, h - 2 * S)], fill=col)
    # ekor menyatu: isi celah antara lingkaran dan segitiga
    d.polygon([(cx - r * 0.92, cy + r * 0.18),
               (cx + r * 0.92, cy + r * 0.18),
               (cx, h * 0.90)], fill=col)
    hr = w * 0.19
    d.ellipse([cx - hr, cy - hr, cx + hr, cy + hr], fill=white)
    return im.resize((width, height), Image.LANCZOS)


def _wrap_text(draw, text: str, font, max_w: float) -> list[str]:
    words = (text or "").split()
    if not words:
        return [""]
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        cand = f"{cur} {w}"
        if draw.textlength(cand, font=font) <= max_w:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


def _bbox(draw, text: str, font) -> tuple[int, int, int, int]:
    return draw.textbbox((0, 0), text, font=font)


def _draw_at_top(draw, x: float, y_top: float, text: str, font, fill) -> int:
    """Gambar teks sehingga tepi atas glyph (bbox top) jatuh di y_top."""
    b = _bbox(draw, text, font)
    draw.text((x - b[0], y_top - b[1]), text, font=font, fill=fill)
    return b[3] - b[1]


def render_ticket_card(ticket: "TicketInfo", qr_data: str, alias: str = ""):
    """Kartu kupon gaya kartu fisik UNDIP (referensi 708x481, dirender 2x).

    Susunan: bingkai hitam tipis; QR di kiri atas; kolom kanan berisi judul
    "Kupon Makanan Sehat", nomor kupon biru bergaris bawah, tanggal (ikon
    kalender), dan lokasi (ikon pin); di bawahnya disclaimer miring dan
    peringatan berwarna terakota. Font Liberation Serif (dibundel).
    """
    import io

    import segno
    from PIL import Image, ImageDraw

    W = 1416                 # 2x dari lebar referensi 708
    BG = (255, 255, 255)
    INK = (0, 0, 0)
    LINK = (0, 0, 238)       # biru tautan
    WARN = (196, 82, 50)     # terakota peringatan

    MARGIN = 16
    BORDER = 7
    X_RIGHT = 508
    X_TEXT = 44
    MAX_W = W - X_TEXT * 2   # 1328

    TITLE = "Kupon Makanan Sehat"
    DISCLAIMER = ("*Harap membawa kupon ini dalam bentuk digital ataupun cetak")
    WARNING = (
        "Kupon/tiket ini bersifat pribadi, diperuntukan mahasiswa yang "
        "membutuhkan. Segala bentuk pemindahtanganan, dijualbelikan dan/atau "
        "penyalahgunaan kupon/tiket dapat dikenakan sanksi sesuai ketentuan "
        "yang berlaku."
    )

    f_title = _serif("regular", 54)
    f_code = _serif("regular", 54)
    f_date = _serif("bold", 58)
    f_loc = _serif("bold", 58)
    f_disc = _serif("italic", 54)
    f_warn = _serif("regular", 54)

    probe = ImageDraw.Draw(Image.new("RGB", (W, 10), BG))
    X_LOC_TEXT = 592
    loc_avail = W - X_TEXT - X_LOC_TEXT
    loc_lines = _wrap_text(probe, ticket.location, f_loc, loc_avail)
    extra_loc = (len(loc_lines) - 1) * 68
    disc_lines = _wrap_text(probe, DISCLAIMER, f_disc, MAX_W)
    warn_lines = _wrap_text(probe, WARNING, f_warn, MAX_W)

    Y_TITLE = 62
    Y_CODE = 138
    Y_DATE = 236
    Y_LOC = 360
    Y_DISC = 508 + extra_loc
    Y_WARN = 646 + extra_loc
    LINE_H = 70
    last_warn_top = Y_WARN + (len(warn_lines) - 1) * LINE_H
    H = last_warn_top + 52 + 50 + MARGIN   # glyph + padding bawah

    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([MARGIN, MARGIN, W - 1 - MARGIN, H - 1 - MARGIN],
                outline=INK, width=BORDER)

    # QR kiri atas: skala modul bilangan bulat (tanpa resize) agar tepi modul
    # tetap hitam/putih tajam — QR hasil interpolasi bisa gagal dipindai HP.
    qr = segno.make(qr_data, error="m")
    n = qr.symbol_size(border=0)[0]
    qb = 2
    qscale = max(2, round(414 / (n + 2 * qb)))
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=qscale, border=qb)
    buf.seek(0)
    qimg = Image.open(buf).convert("RGB")
    img.paste(qimg, (54, 54))

    # Kolom kanan: judul
    _draw_at_top(d, X_RIGHT, Y_TITLE, TITLE, f_title, INK)

    # Nomor kupon biru + garis bawah
    code = str(ticket.no or "").strip() or "-"
    cb = _bbox(d, code, f_code)
    _draw_at_top(d, X_RIGHT, Y_CODE, code, f_code, LINK)
    cw = cb[2] - cb[0]
    ch = cb[3] - cb[1]
    d.rectangle([X_RIGHT, Y_CODE + ch + 10, X_RIGHT + cw - 1, Y_CODE + ch + 13],
                fill=LINK)

    # Ikon kalender + tanggal ISO
    cal = _calendar_icon(56, INK)
    img.paste(cal, (X_RIGHT - 2, Y_DATE - 4), cal)
    _draw_at_top(d, 600, Y_DATE, _iso_date(ticket.date), f_date, INK)

    # Ikon pin + lokasi
    pin = _pin_icon(54, 68, INK)
    img.paste(pin, (X_RIGHT - 2, Y_LOC - 8), pin)
    for i, ln in enumerate(loc_lines):
        _draw_at_top(d, X_LOC_TEXT, Y_LOC + i * 68, ln, f_loc, INK)

    # Disclaimer miring
    for i, ln in enumerate(disc_lines):
        _draw_at_top(d, X_TEXT, Y_DISC + i * 68, ln, f_disc, INK)

    # Peringatan terakota
    for i, ln in enumerate(warn_lines):
        _draw_at_top(d, X_TEXT, Y_WARN + i * LINE_H, ln, f_warn, WARN)

    return img


def save_qr_png(qr_data: str, path: str | os.PathLike, scale: int = 10, border: int = 4,
                attempts: int = 3, ticket: TicketInfo | None = None,
                alias: str = "") -> Path:
    """Simpan QR sebagai PNG (mode 600, retry 3x). Return path.

    Bila `ticket` diberikan, PNG berisi kartu kupon (QR + judul, nomor, tanggal,
    lokasi, disclaimer) sehingga lokasi pengambilan langsung terlihat saat kupon
    ditunjukkan. Tanpa `ticket`, perilaku lama dipertahankan: QR polos saja.
    """
    import segno

    p = Path(path)
    parent_existed = p.parent.exists()
    p.parent.mkdir(parents=True, exist_ok=True)
    if not parent_existed:
        try:
            os.chmod(p.parent, 0o700)
        except OSError:
            pass
    last: Exception | None = None
    for i in range(max(1, attempts)):
        try:
            if ticket is not None:
                img = render_ticket_card(ticket, qr_data, alias=alias)
                img.save(str(p), format="PNG", optimize=True)
            else:
                qr = segno.make(qr_data, error="m")
                qr.save(str(p), scale=scale, border=border)
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass
            return p
        except Exception as exc:  # noqa: BLE001
            last = exc
            if i + 1 < attempts:
                time.sleep(0.15 * (i + 1))
    assert last is not None
    raise last


def qr_rich_markup(qr_data: str, border: int = 2) -> str:
    """QR sebagai Rich markup memakai half-block (▀), modul tetap persegi.

    Satu sel karakter = dua modul vertikal; lebar = satu modul.
    Modul gelap = hitam, terang = putih (termasuk quiet zone) supaya bisa
    discan dari layar, bukan inversi.
    """
    import segno

    qr = segno.make(qr_data, error="m")
    matrix = [[1 if v else 0 for v in row] for row in qr.matrix]
    n = len(matrix)
    size = n + 2 * border
    if size % 2:
        size += 1
    grid = [[0] * size for _ in range(size)]
    for y in range(n):
        for x in range(n):
            grid[y + border][x + border] = matrix[y][x]

    def style(top: int, bottom: int) -> str:
        fg = "black" if top else "white"
        bg = "black" if bottom else "white"
        return f"{fg} on {bg}"

    lines: list[str] = []
    for y in range(0, size, 2):
        row_top = grid[y]
        row_bot = grid[y + 1]
        parts: list[str] = []
        x = 0
        while x < size:
            st = style(row_top[x], row_bot[x])
            run = 1
            while x + run < size and style(row_top[x + run], row_bot[x + run]) == st:
                run += 1
            parts.append(f"[{st}]{'▀' * run}[/]")
            x += run
        lines.append("".join(parts))
    return "\n".join(lines)
