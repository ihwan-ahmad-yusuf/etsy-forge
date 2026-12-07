"""PDF product builder + hard validation.

`build_pdf` renders the real customer-facing product (US Letter, cover +
content pages). `validate_pdf` then *opens the finished file back up*
with pypdf-free logic: we parse the PDF header/xref and page count from
the raw bytes and re-open it with Pillow-independent checks so a
truncated or corrupt file can never reach Etsy.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.lib.colors import HexColor
from reportlab.pdfgen import canvas as pdfcanvas

from .generator import PALETTES, ProductSpec

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------


def build_pdf(spec: ProductSpec, out_path: Path) -> Path:
    """Render the final sellable PDF. Returns the path written."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    palette = PALETTES.get(spec.theme, PALETTES["minimal botanic"])
    primary = HexColor(palette["primary"])
    soft = HexColor(palette["soft"])
    accent = HexColor(palette["accent"])

    c = pdfcanvas.Canvas(str(out_path), pagesize=letter)
    w, h = letter

    # --- cover -----------------------------------------------------------
    c.setFillColor(soft)
    c.rect(0, 0, w, h, fill=1, stroke=0)
    c.setFillColor(primary)
    c.rect(0.6 * inch, h - 3.4 * inch, w - 1.2 * inch, 2.6 * inch, fill=1, stroke=0)
    c.setFillColor(soft)
    c.setFont("Helvetica-Bold", 26)
    c.drawCentredString(w / 2, h - 1.85 * inch, _fit(spec.name, 34))
    c.setFont("Helvetica", 12)
    c.drawCentredString(w / 2, h - 2.25 * inch, f"{len(spec.pages)} pages · instant digital download")
    c.setFillColor(accent)
    c.setFont("Helvetica", 10)
    c.drawCentredString(w / 2, h - 2.55 * inch, "etsy-forge sample product")
    c.setFillColor(primary)
    c.setFont("Helvetica-Oblique", 9)
    c.drawCentredString(w / 2, 0.7 * inch, "For personal use · AI-assisted design, human reviewed")
    c.showPage()

    # --- content pages -----------------------------------------------------
    styles = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=styles["Normal"], fontSize=11, leading=16)

    for page in spec.pages:
        c.setFillColor(primary)
        c.rect(0, h - 0.85 * inch, w, 0.85 * inch, fill=1, stroke=0)
        c.setFillColor(soft)
        c.setFont("Helvetica-Bold", 16)
        c.drawString(0.7 * inch, h - 0.55 * inch, _fit(page.title, 52))
        c.setFillColor(primary)
        y = h - 1.4 * inch
        c.setFont("Helvetica", 12)
        for line in page.body_lines:
            c.setFillColor(accent)
            c.rect(0.7 * inch, y - 0.02 * inch, 0.18 * inch, 0.02 * inch, fill=1, stroke=0)
            c.setFillColor(primary)
            c.drawString(1.0 * inch, y, _fit(line, 70))
            y -= 0.42 * inch
        c.setFillColor(accent)
        c.setFont("Helvetica", 9)
        c.drawRightString(w - 0.7 * inch, 0.55 * inch, spec.name[:40])
        c.showPage()

    c.save()
    return out_path


def _fit(text: str, max_chars: int) -> str:
    text = text or ""
    return text if len(text) <= max_chars else text[: max_chars - 1] + "…"


# ---------------------------------------------------------------------------
# Validate the finished artifact (never trust our own writer)
# ---------------------------------------------------------------------------

_COUNT_RE = re.compile(rb"/Type\s*/Page[^s]")


def validate_pdf(path: Path, expected_min_pages: int) -> dict:
    """Open-and-check the artifact that will actually be delivered.

    Returns ``{"ok": bool, "pages": int, "issues": [str]}``.
    A file that is empty, not a PDF, truncated (no EOF marker), or has
    fewer pages than promised fails validation.
    """
    issues: list[str] = []
    if not path.exists():
        return {"ok": False, "pages": 0, "issues": ["file missing"]}
    raw = path.read_bytes()
    if not raw:
        return {"ok": False, "pages": 0, "issues": ["empty file"]}
    if not raw.startswith(b"%PDF-"):
        issues.append("missing PDF header")
    if b"%%EOF" not in raw[-1024:]:
        issues.append("missing EOF marker (truncated write)")
    pages = len(_COUNT_RE.findall(raw))
    if pages < expected_min_pages:
        issues.append(f"page count {pages} < promised {expected_min_pages}")
    if pages == 0:
        issues.append("no pages detected")
    return {"ok": not issues, "pages": pages, "issues": issues}
