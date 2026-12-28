"""captcha_solver.py — solver captcha kustom Makanan Sehat UNDIP.

Pakai: from captcha_solver import CaptchaSolver; CaptchaSolver().solve(img_bytes)
Dependensi: ddddocr (opsional fallback OpenCV: cv2 + numpy, sudah ikut ddddocr).

Konsep captcha (hasil analisis 24–28 Des 2026):
- `GET /makanansehat/pendaftaran/captcha_image?t=<ms>` -> JPEG 150x50, 5 karakter
  alfanumerik campuran huruf besar/kecil + angka, font acak, warna acak,
  background acak (gelap/terang), noise 2–5 garis kurva tipis.
- Kode disimpan di sesi server (`form_app_session`) dan diganti tiap request gambar.
- `POST .../ajax_/validate_captcha {captcha_input, ci_csrf_token:''}` -> JSON
  `{"status":"ok","payload":{"validated":true,...}}` atau
  `{"status":"error","message":"Captcha tidak cocok..."}` / expired.
- Perbandingan kode case-insensitive (kode lowercase yang dikirim tetap valid).
- Validasi tidak butuh Turnstile; flag `validated` di sesi sekali pakai oleh `/save`.
- Validasi tetap berlaku minimal ~30 detik dan melewati GET halaman (uji 28 Des 09:13).

Solver:
- ddddocr (ONNX CNN klasifikasi, ~13 ms/gambar) sebagai mesin utama.
- Fallback preprocessing OpenCV (Otsu/median/open) kalau output mentah bukan
  5 karakter alfanumerik.
- Verifikasi kebenaran pakai oracle server: `validate_captcha`; bila salah,
  ambil gambar baru dan ulangi (rata-rata <2 percobaan, ~0.45 dtk/percobaan).
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path


def _load_ddddocr():
    """Muat ddddocr dari site-packages; PYLIBS_DIR opsional untuk venv terpisah."""
    pylibs = os.environ.get("PYLIBS_DIR")
    if pylibs and Path(pylibs).is_dir() and pylibs not in sys.path:
        sys.path.insert(0, pylibs)
    try:
        import ddddocr  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "ddddocr belum terpasang; jalankan: pip install -r requirements.txt"
        ) from exc
    return ddddocr


def _clean_alnum(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", text or "")


class CaptchaSolver:
    """Solver berbasis ddddocr + variasi preprocessing."""

    def __init__(self, enable_variants: bool = True):
        ddddocr = _load_ddddocr()
        self.ocr = ddddocr.DdddOcr(show_ad=False)
        self.enable_variants = enable_variants
        self._cv2 = None
        self._np = None
        if enable_variants:
            try:
                import cv2  # type: ignore
                import numpy as np  # type: ignore
                self._cv2, self._np = cv2, np
            except ImportError:
                self.enable_variants = False

    @staticmethod
    def _plausible(guess: str) -> bool:
        return bool(re.fullmatch(r"[A-Za-z0-9]{5}", guess or ""))

    def _raw(self, img_bytes: bytes) -> str:
        try:
            return self.ocr.classification(img_bytes) or ""
        except Exception:
            return ""

    def _variants(self, img_bytes: bytes) -> list[str]:
        """Beberapa preprocessing klasik untuk gambar yang gagal di raw."""
        if not (self.enable_variants and self._cv2 is not None):
            return []
        cv2, np = self._cv2, self._np
        arr = np.frombuffer(img_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            return []
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        if g.mean() < 110:
            g = 255 - g
        outs: list[str] = []
        try:
            _, th = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            med = cv2.medianBlur(th, 3)
            big = cv2.resize(med, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
            ok, buf = cv2.imencode(".png", big)
            if ok:
                outs.append(self._raw(buf.tobytes()))
            inv = cv2.bitwise_not(th)
            k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2, 2))
            op = cv2.bitwise_not(cv2.morphologyEx(inv, cv2.MORPH_OPEN, k))
            big2 = cv2.resize(op, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
            ok, buf = cv2.imencode(".png", big2)
            if ok:
                outs.append(self._raw(buf.tobytes()))
        except Exception:
            pass
        return outs

    def candidates(self, img_bytes: bytes, limit: int = 3) -> list[str]:
        """Kandidat kode berurutan (paling mungkin dulu), unik & 5 alfanumerik."""
        out: list[str] = []
        raw = self._raw(img_bytes)
        cleaned = _clean_alnum(raw)
        if self._plausible(cleaned):
            out.append(cleaned)
        elif self._plausible(raw):
            out.append(raw)
        if len(out) < limit and len(out) == 0:
            for v in self._variants(img_bytes):
                c = _clean_alnum(v)
                if self._plausible(c) and c not in out:
                    out.append(c)
                if len(out) >= limit:
                    break
        return out

    def solve(self, img_bytes: bytes) -> str:
        c = self.candidates(img_bytes, limit=1)
        return c[0] if c else ""
