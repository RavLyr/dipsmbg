#!/usr/bin/env python3
"""qr_utils.py — parse tiket dari halaman riwayat + gambar QR (PNG & Rich markup).

Payload QR ada di `<div class="qr-container" data-id="...">` pada halaman
`/makanansehat/pendaftaran/riwayat`. Nilai `data-id` bersifat pribadi
(setara tiket): jangan pernah dicetak ke log atau disimpan di result JSON;
hanya dirender ke PNG/QR layar.
"""
from __future__ import annotations

import os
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


def save_qr_png(qr_data: str, path: str | os.PathLike, scale: int = 10, border: int = 4) -> Path:
    """Simpan QR sebagai PNG (mode 600). Return path."""
    import segno

    p = Path(path)
    parent_existed = p.parent.exists()
    p.parent.mkdir(parents=True, exist_ok=True)
    if not parent_existed:
        try:
            os.chmod(p.parent, 0o700)
        except OSError:
            pass
    qr = segno.make(qr_data, error="m")
    qr.save(str(p), scale=scale, border=border)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p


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
