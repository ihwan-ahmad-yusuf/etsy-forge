"""Preview image renderer.

Renders the cover + first content pages of the finished PDF into PNG
previews — exactly the images a buyer sees on Etsy. We draw them with
Pillow *from the same ProductSpec*, then re-open each saved PNG to
prove it decodes cleanly before it can be attached to a listing.
"""
from __future__ import annotations

import logging
from pathlib import Path

from PIL import Image, ImageDraw

from .generator import PALETTES, ProductSpec

log = logging.getLogger(__name__)

PREVIEW_SIZE = (1000, 1300)  # ~Etsy listing image ratio


def render_previews(spec: ProductSpec, out_dir: Path, max_previews: int = 3) -> list[Path]:
    """Render up to `max_previews` preview images. Returns saved paths."""
    out_dir.mkdir(parents=True, exist_ok=True)
    palette = PALETTES.get(spec.theme, PALETTES["minimal botanic"])
    primary = _rgb(palette["primary"])
    soft = _rgb(palette["soft"])
    accent = _rgb(palette["accent"])

    paths: list[Path] = []

    # Preview 1: cover mock
    img = Image.new("RGB", PREVIEW_SIZE, soft)
    d = ImageDraw.Draw(img)
    d.rectangle([60, 60, 940, 1240], fill="white")
    d.rectangle([140, 200, 860, 420], fill=primary)
    d.text((150, 250), spec.name[:38], fill="white")
    d.text((150, 470), f"{len(spec.pages)} pages", fill=primary)
    d.text((150, 520), f"theme: {spec.theme}", fill=accent)
    d.text((150, 560), "instant digital download", fill=accent)
    p = out_dir / "preview_cover.png"
    img.save(p)

    # Previews 2..n: first content pages
    for i, page in enumerate(spec.pages[: max_previews - 1], start=2):
        img = Image.new("RGB", PREVIEW_SIZE, "white")
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, 1000, 90], fill=primary)
        d.text((40, 30), page.title[:44], fill="white")
        y = 160
        for line in page.body_lines[:12]:
            d.rectangle([40, y + 6, 56, y + 10], fill=accent)
            d.text((80, y), line[:60], fill=primary)
            y += 46
        p = out_dir / f"preview_page{i}.png"
        img.save(p)

    for p in list((out_dir).glob("preview_*.png")):
        paths.append(p)
    # keep deterministic order
    paths = sorted(paths)[:max_previews]

    # verify every preview actually decodes (same trust-nothing rule)
    for p in paths:
        with Image.open(p) as probe:
            probe.verify()
    return paths


def _rgb(hexcolor: str):
    hexcolor = hexcolor.lstrip("#")
    return tuple(int(hexcolor[i : i + 2], 16) for i in (0, 2, 4))
