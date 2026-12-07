"""Content generation.

Two interchangeable engines:

- ``OpenAIGenerator``  – real LLM authoring via the OpenAI API (used when
  ``OPENAI_API_KEY`` is set). Only a tiny share of the job posting is
  generative: page copy, listing title/description/tags.
- ``TemplateEngine``   – deterministic, offline fallback that produces the
  same data structures. Keeps the pipeline runnable and testable without
  an API key (and is what the demo uses).

Both return the same ``ProductSpec`` so the rest of the pipeline never
knows which brain produced the words.
"""
from __future__ import annotations

import json
import logging
import random
import re
from typing import Optional

import httpx

from .config import settings
from .models import ProductBrief

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Deterministic theme furniture (shared by both engines)
# ---------------------------------------------------------------------------

PALETTES = {
    "minimal botanic": {"primary": "#2F5233", "soft": "#E8F0E5", "accent": "#B7C4B1"},
    "cozy neutrals": {"primary": "#7A5C3E", "soft": "#F3ECE4", "accent": "#D9C7AE"},
    "bold retro": {"primary": "#D95D39", "soft": "#FFF1E6", "accent": "#F2A65A"},
    "midnight focus": {"primary": "#2C3E50", "soft": "#EAEFF5", "accent": "#7FB3D5"},
}

VARIANT_IDEAS = {
    "planner": [
        "5AM club morning routine", "Sunday reset weekly flow", "90-day goal sprint",
        "gentle productivity for students", "work-from-home daily rhythm",
    ],
    "tracker": [
        "30-day habit stack", "zero-based budget month", "run 5K in 8 weeks",
        "hydration & self-care", "freelance income tracker",
    ],
    "worksheet": [
        "multiplication drills grade 3", "sight words for early readers",
        "planet research report", " handwriting practice with tracing",
    ],
    "checklist": [
        "weekly meal plan + grocery", "spring deep-clean room by room",
        "carry-on packing for 10 days", "new-hire first 30 days",
    ],
}

PAGE_TEMPLATES = {
    "planner": [
        "Daily Overview", "Top 3 Priorities", "Hourly Schedule", "Notes & Ideas",
        "Weekly Reflection", "Goal Check-In",
    ],
    "tracker": [
        "Habit Grid", "Monthly Summary", "Milestone Log", "Progress Notes",
    ],
    "worksheet": [
        "Practice Set A", "Practice Set B", "Challenge Page", "Answer Key",
    ],
    "checklist": [
        "Master Checklist", "Weekly Planner", "Notes",
    ],
}


def make_variant_hints(kind: str, count: int, seed: int = 0) -> list[str]:
    """Deterministic distinct variant ideas for one batch."""
    pool = VARIANT_IDEAS.get(kind, VARIANT_IDEAS["planner"])[:]
    rng = random.Random(seed)
    out: list[str] = []
    while len(out) < count:
        out.append(pool[len(out) % len(pool)])
        if len(pool) < count:  # allow repeats only if we must
            pool = rng.sample(pool, len(pool)) if len(pool) >= 2 else pool
    return out[:count]


# ---------------------------------------------------------------------------
# The shared output of generation
# ---------------------------------------------------------------------------

class PageSpec:
    def __init__(self, title: str, body_lines: list[str]):
        self.title = title
        self.body_lines = body_lines


class ProductSpec:
    """Everything needed to render one product + its Etsy listing."""

    def __init__(
        self,
        name: str,
        theme: str,
        kind: str,
        pages: list[PageSpec],
        title: str,
        description: str,
        tags: list[str],
    ):
        self.name = name
        self.theme = theme
        self.kind = kind
        self.pages = pages
        self.title = title
        self.description = description
        self.tags = tags


class OpenAIGenerator:
    """[OI] authoring via the OpenAI API, JSON-mode, with schema guardrails."""

    PROMPT = """You are a digital product designer for an Etsy printables shop.
Design a PDF product and its Etsy listing.

Product kind: {kind}
Theme: {theme}
Variant angle: {variant}
Target page count: about {pages} pages.

Return STRICT JSON only:
{{
  "name": "short product name",
  "pages": [{{"title": "page title", "lines": ["3-6 short lines"]}}],
  "title": "Etsy listing title, max 140 chars",
  "description": "Etsy description, 3 short paragraphs, plain text",
  "tags": ["exactly 13 lowercase etsy search tags, each <= 20 chars"]
}}"""

    def __init__(self, model: Optional[str] = None):
        self.model = model or settings.openai_model

    def generate(self, brief: ProductBrief) -> ProductSpec:
        payload = {
            "model": self.model,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "user", "content": self.PROMPT.format(
                    kind=brief.kind.value, theme=brief.theme,
                    variant=brief.variant_hint or "fresh take", pages=brief.pages,
                )}
            ],
        }
        headers = {"Authorization": f"Bearer {settings.openai_api_key}"}
        resp = httpx.post(
            "https://api.openai.com/v1/chat/completions",
            json=payload, headers=headers, timeout=60,
        )
        resp.raise_for_status()
        data = json.loads(resp.json()["choices"][0]["message"]["content"])
        return self._to_spec(brief, data)

    def _to_spec(self, brief: ProductBrief, data: dict) -> ProductSpec:
        pages = [PageSpec(p["title"], list(p["lines"])) for p in data["pages"]]
        tags = [t.lower()[:20] for t in data.get("tags", [])][:13]
        return ProductSpec(
            name=data["name"][:80],
            theme=brief.theme,
            kind=brief.kind.value,
            pages=pages,
            title=data["title"][:140],
            description=data["description"],
            tags=tags,
        )


class TemplateEngine:
    """Offline deterministic generator (used by tests/demo/no-key runs)."""

    def generate(self, brief: ProductBrief) -> ProductSpec:
        rng = random.Random(f"{brief.kind}|{brief.theme}|{brief.variant_hint}")
        palette = PALETTES.get(brief.theme, PALETTES["minimal botanic"])
        template = PAGE_TEMPLATES.get(brief.kind.value, PAGE_TEMPLATES["planner"])
        pages: list[PageSpec] = []
        while len(pages) < brief.pages:
            for tmpl in template:
                if len(pages) >= brief.pages:
                    break
                pages.append(self._page(tmpl, brief, rng, palette))
        variant = brief.variant_hint or "classic"
        name = f"{variant.title()} {brief.kind.value.title()} – {brief.pages} Pages"
        title = self._etsy_title(brief, variant)
        description = self._etsy_description(brief, variant)
        tags = self._etsy_tags(brief, variant)
        return ProductSpec(name, brief.theme, brief.kind.value, pages,
                           title, description, tags)

    # -- page composition -------------------------------------------------

    def _page(self, tmpl: str, brief: ProductBrief, rng: random.Random, palette: dict) -> PageSpec:
        kind = brief.kind.value
        lines = {
            "planner": [f"Date: ____ / ____ / ______", "Focus for today:",
                        "1. ______________________", "2. ______________________",
                        "3. ______________________", "Evening notes:"],
            "tracker": ["Mon  Tue  Wed  Thu  Fri  Sat  Sun",
                        "[ ]  [ ]  [ ]  [ ]  [ ]  [ ]  [ ]",
                        "Streak this month: ____",
                        "Why this habit matters:", "____________________"],
            "worksheet": ["Name: ______________  Date: ______",
                          "1. _________________________",
                          "2. _________________________",
                          "3. _________________________",
                          "Score: ____ / 10"],
            "checklist": [f"{brief.theme.title()} essentials:",
                          "[ ] item one   [ ] item two",
                          "[ ] item three [ ] item four",
                          "Notes:"],
        }[kind]
        title = f"{tmpl} · {brief.variant_hint.title() or 'Classic'}" if rng.random() < 0.5 else tmpl
        return PageSpec(title, lines)

    # -- Etsy listing copy -------------------------------------------------

    def _etsy_title(self, brief: ProductBrief, variant: str) -> str:
        base = f"{variant.title()} {brief.kind.value.title()} Printable | {brief.pages} Page PDF Download | {brief.theme.title()} Planner Pages"
        return base[:140]

    def _etsy_description(self, brief: ProductBrief, variant: str) -> str:
        return (
            f"Instant digital download – no physical item will be shipped.\n\n"
            f"A {brief.pages}-page printable {brief.kind.value} with a {brief.theme} look, "
            f"designed around the \"{variant}\" angle. Print at home or use on a tablet.\n\n"
            f"WHAT YOU GET\n- 1 PDF, {brief.pages} pages, US Letter & A4 friendly\n"
            f"- Clean {brief.theme} layout\n\n"
            f"HOW IT WORKS\n1. Purchase -> 2. Instant download from Etsy -> 3. Print or annotate.\n\n"
            f"Note: this item was created with the help of AI tools and reviewed by us before listing."
        )

    def _etsy_tags(self, brief: ProductBrief, variant: str) -> list[str]:
        words = [brief.kind.value, "printable", "planner pages", "digital download",
                 brief.theme.replace(" ", ""), variant.replace(" ", ""),
                 "pdf planner", "instant download", "habit tracker",
                 "study planner", "budget printable", "self care printable"]
        return [w[:20] for w in words][:13]


def get_generator() -> object:
    """[OI] if key present, otherwise offline template engine."""
    if settings.openai_api_key:
        return OpenAIGenerator()
    return TemplateEngine()
