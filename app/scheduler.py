"""Scheduler + analytics.

``start_scheduler`` installs an APScheduler job that runs
``pipeline.run_cycle`` every ``settings.scheduler_interval_minutes`` —
this is the "small cloud service runs on a schedule" promise. In dev it
simply runs in a thread next to the API server.

``profit_report`` joins Etsy listing stats with our cost model to give
the profitability view the client asked for.
"""
from __future__ import annotations

import logging
from typing import Optional

from apscheduler.schedulers.background import BackgroundScheduler

from . import pipeline, store
from .config import settings

log = logging.getLogger(__name__)

_scheduler: Optional[BackgroundScheduler] = None

# Very simple cost model (USD per listing per month) — honest defaults,
# tweakable in one place.
COST_PER_LISTING_MONTH = 0.20          # Etsy listing fee amortized
TRANSACTION_FEE_RATE = 0.065           # Etsy transaction fee
PAYMENT_FEE_RATE = 0.03                # + payment processing


def start_scheduler() -> BackgroundScheduler:
    global _scheduler
    if _scheduler is not None:
        return _scheduler
    sched = BackgroundScheduler(daemon=True)
    sched.add_job(
        lambda: _safe_cycle(),
        "interval",
        minutes=settings.scheduler_interval_minutes,
        id="pipeline-cycle",
        max_instances=1,
        coalesce=True,
    )
    sched.start()
    _scheduler = sched
    log.info("scheduler started: every %s min", settings.scheduler_interval_minutes)
    return sched


def _safe_cycle() -> None:
    try:
        result = pipeline.run_cycle()
        log.info("cycle done: %s", result)
    except Exception:  # noqa: BLE001 — scheduler must never die
        log.exception("cycle failed")


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None


# ---------------------------------------------------------------------------
# Analytics / profitability
# ---------------------------------------------------------------------------


def profit_report() -> dict:
    """Etsy stats joined with fees/costs -> profitability view."""
    api = pipeline.etsy_api()
    shop_id = api.get_shop_id()
    listings = api.get_listings(shop_id, limit=100).get("data", [])

    rows = []
    total_revenue = total_fees = total_sales = 0.0
    for l in listings:
        price = float(l.get("price", 0) or 0)
        revenue = l.get("revenue", 0.0) or 0.0
        sold = l.get("sold", 0) or 0
        fees = round(revenue * (TRANSACTION_FEE_RATE + PAYMENT_FEE_RATE), 2)
        rows.append({
            "listing_id": l["listing_id"],
            "title": l["title"][:60],
            "state": l.get("state", "?"),
            "price": price,
            "views": l.get("views", 0),
            "favorites": l.get("num_favorers", 0),
            "sold": sold,
            "revenue": round(revenue, 2),
            "fees": fees,
            "profit": round(revenue - fees, 2),
        })
        total_revenue += revenue
        total_fees += fees
        total_sales += sold

    return {
        "listings": rows,
        "totals": {
            "listings": len(rows),
            "sales": int(total_sales),
            "revenue": round(total_revenue, 2),
            "fees": round(total_fees, 2),
            "profit": round(total_revenue - total_fees, 2),
            "margin": round((total_revenue - total_fees) / total_revenue * 100, 1)
            if total_revenue else 0.0,
        },
    }
