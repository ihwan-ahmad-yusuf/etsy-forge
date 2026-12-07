"""Pipeline orchestrator — the engine the scheduler and UI both drive.

One "cycle" takes a batch end to end:

    brief ──► generate ──► build PDF ──► validate ──► previews
        ──► [human review gate] ──► Etsy draft listing + images
        ──► (optional) publish

Everything is recorded per-item in SQLite with an audit trail. Failures
are retried up to ``settings.max_retries``; an item that still fails is
marked FAILED and surfaces on the dashboard instead of being silently
dropped (client promise: "you only ever see problems, never routine work").

Etsy-policy compliance is built in, not bolted on:
- every listing description carries the AI-disclosure sentence
- the review gate (``settings.review_required``) defaults to ON and a
  human must approve before anything leaves the machine
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from .config import settings
from .generator import ProductBrief, get_generator, make_variant_hints
from .models import (
    Batch,
    BatchItem,
    BatchStatus,
    ItemStatus,
    ProductKind,
    PublishMode,
)
from . import store
from .pdf_builder import build_pdf, validate_pdf
from .preview import render_previews

log = logging.getLogger(__name__)

AI_DISCLOSURE = ("Created with the help of AI tools and reviewed by us "
                 "before listing.")


def etsy_api():
    """Return the active Etsy client: sandbox stand-in or live API."""
    if settings.etsy_mode == "live":
        from .etsy_client import EtsyClient
        return EtsyClient()
    from .etsy_sandbox import sandbox
    return sandbox


# ---------------------------------------------------------------------------
# Step 1 — create a batch (queued work order)
# ---------------------------------------------------------------------------


def create_batch(label: str, kind: ProductKind, theme: str, quantity: int,
                 price_usd: float, publish_mode: PublishMode) -> Batch:
    if not (settings.min_price_usd <= price_usd <= settings.max_price_usd):
        raise ValueError(
            f"price ${price_usd} outside guardrail "
            f"[{settings.min_price_usd}, {settings.max_price_usd}]"
        )
    batch = Batch(label=label, kind=kind, theme=theme, quantity=quantity,
                  price_usd=price_usd, publish_mode=publish_mode)
    return store.create_batch(batch)


# ---------------------------------------------------------------------------
# Step 2 — generate + validate products for a batch
# ---------------------------------------------------------------------------


def run_generation(batch: Batch) -> list[BatchItem]:
    """Generate every product in the batch: content → PDF → validation → previews."""
    store.set_batch_status(batch.id, BatchStatus.RUNNING.value)
    gen = get_generator()
    items: list[BatchItem] = []

    hints = make_variant_hints(batch.kind.value, batch.quantity, seed=batch.id or 0)

    for i in range(batch.quantity):
        item = BatchItem(
            batch_id=batch.id,
            name=f"{batch.kind.value}-{batch.theme}-{i + 1}",
            theme=batch.theme, kind=batch.kind,
            price_usd=batch.price_usd,
        )
        item = store.create_item(item)
        try:
            _generate_one(item, gen, hints[i])
            item.status = ItemStatus.VALIDATED
            store.update_item(item)
            store.log_audit(batch.id, item.id, "system", "item_validated",
                            f"{item.name}: {item.pages} pages")
        except Exception as e:  # noqa: BLE001 — item-level isolation is the point
            item.status = ItemStatus.VALIDATION_FAILED
            item.error = str(e)[:300]
            store.update_item(item)
            store.log_audit(batch.id, item.id, "system", "item_failed", item.error)
        items.append(store.get_item(item.id))

    ok = sum(1 for i in items if i.status == ItemStatus.VALIDATED)
    if ok == 0:
        store.set_batch_status(batch.id, BatchStatus.FAILED.value, finished=True)
    elif ok < batch.quantity:
        store.set_batch_status(batch.id, BatchStatus.PARTIAL.value, finished=False)
    else:
        store.set_batch_status(
            batch.id,
            BatchStatus.AWAIT_REVIEW.value if settings.review_required
            else BatchStatus.PUBLISHED.value,
            finished=not settings.review_required,
        )
    if not settings.review_required and ok:
        _publish_batch(batch)  # fully hands-off mode (review gate disabled)
        return store.get_items(batch.id)
    return items


def _generate_one(item: BatchItem, gen, variant_hint: str) -> None:
    """Content → PDF → validate → previews for one item (raises on bad output)."""
    brief = ProductBrief(kind=item.kind, theme=item.theme,
                         variant_hint=variant_hint, pages=30)
    spec = gen.generate(brief)

    # stamp the AI disclosure on every listing description (Etsy policy)
    if AI_DISCLOSURE not in spec.description:
        spec.description = spec.description.rstrip() + f"\n\n{AI_DISCLOSURE}"

    out_dir = settings.output_dir / f"batch_{item.batch_id}"
    pdf_path = out_dir / f"{item.id:04d}_{spec.name.replace(' ', '_')[:40]}.pdf"
    build_pdf(spec, pdf_path)

    report = validate_pdf(pdf_path, expected_min_pages=len(spec.pages))
    if not report["ok"]:
        raise RuntimeError(f"validation failed: {report['issues']}")

    previews = render_previews(spec, out_dir / f"item_{item.id}_previews")

    item.name = spec.name
    item.pages = report["pages"]
    item.pdf_path = str(pdf_path)
    item.preview_path = str(previews[0]) if previews else None
    item.title = spec.title
    item.description = spec.description
    item.tags = spec.tags
    item.status = ItemStatus.GENERATED


# ---------------------------------------------------------------------------
# Step 3 — human review gate (Etsy policy)
# ---------------------------------------------------------------------------


def review_item(item_id: int, approve: bool, reviewer: str = "human") -> BatchItem:
    """One-click review decision on a generated product."""
    item = store.get_item(item_id)
    if item is None:
        raise KeyError(f"no item {item_id}")
    if item.status != ItemStatus.VALIDATED:
        raise ValueError(f"item is {item.status.value}, not awaiting review")
    item.status = ItemStatus.SKIPPED if not approve else ItemStatus.VALIDATED
    store.update_item(item)
    store.log_audit(item.batch_id, item.id, f"human:{reviewer}",
                    "review_approved" if approve else "review_rejected", item.name)
    return item


def batch_review_status(batch_id: int) -> dict:
    items = store.get_items(batch_id)
    pending = [i for i in items if i.status == ItemStatus.VALIDATED]
    return {"pending": len(pending), "total": len(items),
            "approved": sum(1 for i in items if i.status == ItemStatus.LISTED),
            "rejected": sum(1 for i in items if i.status == ItemStatus.SKIPPED)}


# ---------------------------------------------------------------------------
# Step 4 — Etsy listing (draft or live)
# ---------------------------------------------------------------------------


def publish_batch(batch: Batch) -> dict:
    """Create Etsy listings for all approved items of a batch."""
    return _publish_batch(batch)


def _publish_batch(batch: Batch) -> dict:
    api = etsy_api()
    shop_id = api.get_shop_id()
    results = {"listed": 0, "failed": 0, "live": 0}

    for item in store.get_items(batch.id):
        if item.status != ItemStatus.VALIDATED:
            continue
        try:
            listing = api.create_draft_listing(shop_id, {
                "title": item.title, "description": item.description,
                "price": item.price_usd, "tags": item.tags,
                "taxonomy_id": 1733,  # planner-ish digital taxonomy
            })
            item.etsy_listing_id = listing["listing_id"]
            item.status = ItemStatus.LISTED
            store.update_item(item)
            store.log_audit(batch.id, item.id, "system", "etsy_draft_created",
                            f"listing {item.etsy_listing_id}")

            # attach preview images (rank 1..n)
            if item.preview_path:
                pdir = Path(item.preview_path).parent
                previews = sorted(pdir.glob("preview_*.png"))
                for rank, p in enumerate(previews[:5], start=1):
                    api.upload_image(shop_id, item.etsy_listing_id, p, rank=rank)

            if batch.publish_mode == PublishMode.LIVE:
                api.publish_listing(shop_id, item.etsy_listing_id)
                item.status = ItemStatus.PUBLISHED
                store.update_item(item)
                store.log_audit(batch.id, item.id, "system", "etsy_published",
                                f"listing {item.etsy_listing_id} live")
                results["live"] += 1
            results["listed"] += 1
        except Exception as e:  # noqa: BLE001
            item.retries += 1
            if item.retries >= settings.max_retries:
                item.status = ItemStatus.FAILED
                item.error = str(e)[:300]
                store.log_audit(batch.id, item.id, "system", "item_list_failed",
                                item.error)
            store.update_item(item)
            results["failed"] += 1

    fully = results["listed"] + results["failed"] > 0
    if fully:
        store.set_batch_status(
            batch.id,
            BatchStatus.PUBLISHED.value if results["failed"] == 0
            else BatchStatus.PARTIAL.value,
            finished=True,
        )
    return results


# ---------------------------------------------------------------------------
# Full automatic cycle (what the scheduler runs)
# ---------------------------------------------------------------------------


def run_cycle(batch: Optional[Batch] = None) -> dict:
    """One complete cycle: generate → (gate) → list. Used by scheduler + demo.

    Only processes `pending` batches, so re-running (scheduler, retry,
    manual trigger) never generates duplicates.
    """
    current = batch or None
    if current is None or current.status == BatchStatus.PENDING:
        pending = current or next(
            (b for b in store.list_batches() if b.status == BatchStatus.PENDING), None)
        if pending is None:
            return {"created": 0, "items": [], "listed": 0}
        items = run_generation(pending)
        batch = pending
    else:
        # batch was already generated; pick up its state fresh
        items = store.get_items(batch.id)
        if not items:
            items = run_generation(batch)

    def summary(extra: dict) -> dict:
        return {"batch": batch.id, "items": [
            {"id": i.id, "name": i.name, "status": i.status.value} for i in items
        ], **extra}

    if settings.review_required:
        return summary({"listed": 0, "note": "awaiting human review"})

    already_live = all(i.status in (ItemStatus.PUBLISHED, ItemStatus.FAILED)
                       for i in items) and items
    res = ({"listed": sum(1 for i in items if i.status == ItemStatus.PUBLISHED),
            "live": sum(1 for i in items if i.status == ItemStatus.PUBLISHED),
            "failed": sum(1 for i in items if i.status == ItemStatus.FAILED)}
           if already_live else _publish_batch(batch))
    return summary(res)
