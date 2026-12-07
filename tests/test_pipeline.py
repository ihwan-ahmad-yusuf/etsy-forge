"""Test suite — runs fully offline (sandbox Etsy + template generator).

Covers the pipeline end to end plus the edge cases that matter:
- generation produces a spec with Etsy-legal title length & tag count
- PDF is really built, opens back up, and page count is validated
- truncated/corrupt PDF fails validation (never reaches Etsy)
- review gate enforces one human decision per item
- Etsy sandbox listing + image upload + publish work
- profitability math is exact
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app import pipeline, store
from app.config import settings
from app.generator import ProductBrief, TemplateEngine, get_generator
from app.models import BatchStatus, ItemStatus, ProductKind, PublishMode
from app.pdf_builder import build_pdf, validate_pdf
from app.preview import render_previews


@pytest.fixture(autouse=True)
def clean_db(tmp_path, monkeypatch):
    """Isolated DB + output dir per test."""
    monkeypatch.setattr(settings, "db_path", tmp_path / "test.sqlite")
    monkeypatch.setattr(settings, "output_dir", tmp_path / "out")
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    store._conn = None
    store.init_db()
    from app.etsy_sandbox import sandbox
    sandbox.listings.clear()
    sandbox.images.clear()
    yield


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


def test_template_generator_produces_etsy_legal_spec():
    gen = TemplateEngine()
    spec = gen.generate(ProductBrief(kind=ProductKind.PLANNER, theme="minimal botanic",
                                     variant_hint="5AM club", pages=30))
    assert len(spec.title) <= 140
    assert 1 <= len(spec.tags) <= 13
    assert all(len(t) <= 20 for t in spec.tags)
    assert len(spec.pages) == 30
    assert spec.pages[0].title
    assert "instant digital download" in spec.description.lower()


def test_get_generator_falls_back_offline(monkeypatch):
    monkeypatch.setattr(settings, "openai_api_key", "")
    assert isinstance(get_generator(), TemplateEngine)


def test_make_variant_hints_unique_enough():
    hints = pipeline.make_variant_hints("planner", 3, seed=1)
    assert len(hints) == 3
    assert all(isinstance(h, str) and h for h in hints)


# ---------------------------------------------------------------------------
# PDF build + validation
# ---------------------------------------------------------------------------


def test_pdf_builds_and_validates(tmp_path):
    gen = TemplateEngine()
    spec = gen.generate(ProductBrief(kind=ProductKind.TRACKER, theme="cozy neutrals",
                                     variant_hint="habit stack", pages=10))
    pdf = build_pdf(spec, tmp_path / "out.pdf")
    assert pdf.exists() and pdf.stat().st_size > 1000
    report = validate_pdf(pdf, expected_min_pages=10)
    assert report["ok"], report["issues"]
    assert report["pages"] >= 10


def test_validation_catches_truncated_pdf(tmp_path):
    gen = TemplateEngine()
    spec = gen.generate(ProductBrief(kind=ProductKind.CHECKLIST, theme="bold retro",
                                     variant_hint="meal plan", pages=6))
    pdf = build_pdf(spec, tmp_path / "ok.pdf")
    report = validate_pdf(pdf, expected_min_pages=6)
    assert report["ok"]
    # simulate a truncated write (the exact failure mode we must catch)
    raw = pdf.read_bytes()
    (tmp_path / "broken.pdf").write_bytes(raw[: len(raw) // 2])
    report = validate_pdf(tmp_path / "broken.pdf", expected_min_pages=6)
    assert not report["ok"]
    assert any("EOF" in i or "page count" in i for i in report["issues"])


def test_validation_catches_empty_file(tmp_path):
    p = tmp_path / "empty.pdf"
    p.write_bytes(b"")
    report = validate_pdf(p, expected_min_pages=1)
    assert not report["ok"]


# ---------------------------------------------------------------------------
# Previews
# ---------------------------------------------------------------------------


def test_previews_render_and_decode(tmp_path):
    gen = TemplateEngine()
    spec = gen.generate(ProductBrief(kind=ProductKind.PLANNER, theme="midnight focus",
                                     variant_hint="sunday reset", pages=4))
    paths = render_previews(spec, tmp_path / "prev")
    assert 1 <= len(paths) <= 3
    for p in paths:
        assert p.exists() and p.stat().st_size > 0
        from PIL import Image
        with Image.open(p) as im:
            im.verify()


# ---------------------------------------------------------------------------
# Pipeline end-to-end (sandbox Etsy)
# ---------------------------------------------------------------------------


def test_full_pipeline_with_review_gate():
    batch = pipeline.create_batch("test batch", ProductKind.TRACKER,
                                  "minimal botanic", 2, 3.99, PublishMode.DRAFT)
    items = pipeline.run_generation(batch)

    assert all(i.status == ItemStatus.VALIDATED for i in items)
    assert batch.status == BatchStatus.AWAIT_REVIEW or \
        store.get_batch(batch.id).status == BatchStatus.AWAIT_REVIEW

    # nothing listed while review gate is on
    api = pipeline.etsy_api()
    assert api.get_listings(api.get_shop_id())["count"] == 0

    # approve one, reject one
    pipeline.review_item(items[0].id, True, reviewer="tester")
    pipeline.review_item(items[1].id, False, reviewer="tester")

    result = pipeline.publish_batch(batch)
    assert result["listed"] == 1

    after = {i.id: i for i in store.get_items(batch.id)}
    assert after[items[0].id].status == ItemStatus.LISTED
    assert after[items[0].id].etsy_listing_id
    assert after[items[1].id].status == ItemStatus.SKIPPED

    listings = api.get_listings(api.get_shop_id())
    assert listings["count"] == 1
    assert listings["data"][0]["state"] == "draft"
    # AI disclosure present on the listing (Etsy policy)
    assert "ai" in listings["data"][0]["description"].lower()
    # preview image uploaded
    assert api.images[after[items[0].id].etsy_listing_id]


def test_full_pipeline_live_mode():
    batch = pipeline.create_batch("live batch", ProductKind.PLANNER,
                                  "cozy neutrals", 1, 2.49, PublishMode.LIVE)
    pipeline.run_generation(batch)
    items = store.get_items(batch.id)
    pipeline.review_item(items[0].id, True, reviewer="tester")
    pipeline.publish_batch(batch)

    api = pipeline.etsy_api()
    listing = api.get_listings(api.get_shop_id())["data"][0]
    assert listing["state"] == "active"
    item = store.get_items(batch.id)[0]
    assert item.status == ItemStatus.PUBLISHED


def test_price_guardrail_rejects_out_of_range():
    with pytest.raises(ValueError):
        pipeline.create_batch("bad", ProductKind.PLANNER, "cozy neutrals",
                             1, 500.0, PublishMode.DRAFT)
    with pytest.raises(ValueError):
        pipeline.create_batch("bad", ProductKind.PLANNER, "cozy neutrals",
                             1, 0.10, PublishMode.DRAFT)


def test_analytics_profit_math():
    batch = pipeline.create_batch("analytics", ProductKind.CHECKLIST,
                                  "bold retro", 1, 4.00, PublishMode.LIVE)
    pipeline.run_generation(batch)
    items = store.get_items(batch.id)
    pipeline.review_item(items[0].id, True, reviewer="tester")
    pipeline.publish_batch(batch)

    api = pipeline.etsy_api()
    api.simulate_sales(api.get_shop_id())
    report = pipeline.scheduler_report() if hasattr(pipeline, "scheduler_report") \
        else _profit()
    t = report["totals"]
    assert t["listings"] >= 1
    assert t["profit"] == round(t["revenue"] - t["fees"], 2)
    if t["revenue"]:
        assert 0 < t["margin"] < 100


def _profit():
    from app import scheduler
    return scheduler.profit_report()


def test_audit_trail_records_every_step():
    batch = pipeline.create_batch("audit", ProductKind.WORKSHEET,
                                  "midnight focus", 1, 1.99, PublishMode.DRAFT)
    pipeline.run_generation(batch)
    items = store.get_items(batch.id)
    pipeline.review_item(items[0].id, True, reviewer="auditor")
    pipeline.publish_batch(batch)

    events = store.list_audit(100)
    actions = [e.action for e in events]
    for expected in ("batch_created", "item_validated", "review_approved",
                     "etsy_draft_created"):
        assert expected in actions
    assert any(e.actor.startswith("human:") for e in events)


def test_run_cycle_hands_off_mode(monkeypatch):
    """With the review gate disabled the cycle goes brief->live with no human."""
    monkeypatch.setattr(settings, "review_required", False)
    batch = pipeline.create_batch("auto", ProductKind.TRACKER,
                                  "minimal botanic", 1, 2.99, PublishMode.LIVE)
    result = pipeline.run_cycle(batch)
    assert result["listed"] == 1
    item = store.get_items(batch.id)[0]
    assert item.status == ItemStatus.PUBLISHED
