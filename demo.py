"""End-to-end demo — one command, zero credentials.

Runs the FULL pipeline in sandbox mode exactly like the scheduled
service would:

    create brief -> generate 3 planners -> build PDFs -> validate ->
    render previews -> review gate -> approve -> Etsy draft listings +
    preview images -> publish live -> simulate a month of sales ->
    print the profitability report

Output artifacts land in ./output, state in ./data/etsyforge.sqlite.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import pipeline, scheduler, store          # noqa: E402
from app.config import settings                     # noqa: E402
from app.models import ProductKind, PublishMode     # noqa: E402


def main() -> int:
    store.reset_all()
    print(f"etsy-forge demo — Etsy mode: {settings.etsy_mode}\n")

    # 1 — the "brief" the client's Etsy expert would define once
    batch = pipeline.create_batch(
        label="December minimal planners #1",
        kind=ProductKind.PLANNER,
        theme="minimal botanic",
        quantity=3,
        price_usd=2.99,
        publish_mode=PublishMode.LIVE,
    )
    print(f"[1] batch #{batch.id} created: {batch.label} "
          f"({batch.kind.value}/{batch.theme} x{batch.quantity})")

    # 2 — generate, validate, render previews
    items = pipeline.run_generation(batch)
    for it in items:
        print(f"[2] {it.status.value:>18}  {it.name[:44]:<46} pages={it.pages}")
    failed = [i for i in items if i.status.value in ("failed", "validation_failed")]
    if failed:
        print("    failed items:", [(i.name, i.error) for i in failed])

    # 3 — human review gate (Etsy policy: human approves before listing)
    pending = [i for i in items if i.status.value == "validated"]
    for it in pending[:2]:                       # approve all but one, to show rejection too
        pipeline.review_item(it.id, approve=True, reviewer="demo-operator")
    if len(pending) > 2:
        pipeline.review_item(pending[2].id, approve=False, reviewer="demo-operator")
    print(f"[3] review gate: {len(pending)-1 if len(pending)>2 else len(pending)} approved, "
          f"{'1 rejected' if len(pending)>2 else '0 rejected'}")

    # 4 — publish approved products to Etsy (draft + images + live)
    result = pipeline.publish_batch(batch)
    print(f"[4] etsy publish: listed={result['listed']} live={result['live']} "
          f"failed={result['failed']}")

    # 5 — simulate marketplace activity + profitability report
    api = pipeline.etsy_api()
    shop_id = api.get_shop_id()
    api.simulate_sales(shop_id, days=30)
    report = scheduler.profit_report()
    t = report["totals"]
    print(f"[5] analytics: {t['listings']} listings, {t['sales']} sales, "
          f"revenue ${t['revenue']}, fees ${t['fees']}, "
          f"profit ${t['profit']} ({t['margin']}% margin)")

    # 6 — audit trail proof
    events = store.list_audit(8)
    print(f"[6] audit trail — last {len(events)} events:")
    for e in events:
        print(f"      {e.created_at:%Y-%m-%d %H:%M}  {e.actor:<15} {e.action:<20} {e.detail[:60]}")

    print("\nArtifacts:")
    print(f"  PDFs:     {settings.output_dir}/batch_{batch.id}/")
    print(f"  previews: {settings.output_dir}/batch_{batch.id}/item_*_previews/")
    print(f"  database: {settings.db_path}")
    print("\nDashboard:  uvicorn app.api:app --reload  ->  http://localhost:8000")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
