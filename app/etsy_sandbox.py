"""Sandbox Etsy stand-in.

A drop-in replacement for ``EtsyClient`` used when ``ETSY_MODE=sandbox``
(default). It implements the exact same call surface as the live client
but records listings in an in-memory store, so the whole pipeline —
generation, validation, review gate, listing, publishing, stats — is
fully demoable with zero Etsy credentials and zero network access.

Behavior intentionally mirrors Etsy's real quirks:
- listing ids are large positive ints
- tags are capped at 13, title at 140 chars
- "publishing" a draft flips state to ``active``
- each listing gets views/favorites/sales counters for the analytics page
"""
from __future__ import annotations

import itertools
import random
import threading
import time
from pathlib import Path
from typing import Optional

_ids = itertools.count(910_000_001)
_lock = threading.Lock()


class SandboxEtsy:
    """In-memory Etsy Open API stand-in (same surface as EtsyClient)."""

    def __init__(self) -> None:
        self.listings: dict[int, dict] = {}
        self.images: dict[int, list[dict]] = {}
        self.rng = random.Random(7)
        self.connected = False

    # -- auth stand-in -----------------------------------------------------
    def get_me(self) -> dict:
        self.connected = True
        return {"user_id": 501_234_567, "shop_id": 880_077, "login_name": "SandboxShop"}

    def get_shop_id(self) -> int:
        return self.get_me()["shop_id"]

    # -- listings ------------------------------------------------------------
    def create_draft_listing(self, shop_id: int, listing: dict) -> dict:
        title = listing["title"][:140]
        if not title:
            raise ValueError("title required")
        tags = [t[:20] for t in listing.get("tags", [])][:13]
        with _lock:
            lid = next(_ids)
            now = int(time.time())
            self.listings[lid] = {
                "listing_id": lid,
                "shop_id": shop_id,
                "title": title,
                "description": listing["description"],
                "price": f"{float(listing['price']):.2f}",
                "quantity": 999,
                "state": "draft",
                "tags": tags,
                "created_timestamp": now,
                "updated_timestamp": now,
                "user_id": 501_234_567,
                "views": 0,
                "num_favorers": 0,
                "sold": 0,
                "revenue": 0.0,
            }
            self.images[lid] = []
        return self.listings[lid]

    def upload_image(self, shop_id: int, listing_id: int, image_path: Path,
                     rank: int = 1) -> dict:
        if listing_id not in self.listings:
            raise RuntimeError(f"listing {listing_id} not found")
        with _lock:
            self.images[listing_id].append({
                "listing_image_id": 1000 + rank,
                "rank": rank,
                "filename": Path(image_path).name,
            })
        return self.images[listing_id][-1]

    def publish_listing(self, shop_id: int, listing_id: int) -> dict:
        if listing_id not in self.listings:
            raise RuntimeError(f"listing {listing_id} not found")
        with _lock:
            self.listings[listing_id]["state"] = "active"
            # seed believable early stats so analytics has data to show
            self.listings[listing_id]["views"] = self.rng.randint(3, 40)
        return self.listings[listing_id]

    def get_listings(self, shop_id: int, limit: int = 100,
                     state: Optional[str] = None) -> dict:
        rows = [l for l in self.listings.values()
                if l["shop_id"] == shop_id and (state is None or l["state"] == state)]
        rows.sort(key=lambda l: l["created_timestamp"], reverse=True)
        return {"count": len(rows), "data": rows[:limit]}

    # -- demo-only: simulate marketplace activity ----------------------------
    def simulate_sales(self, shop_id: int, days: int = 30) -> None:
        """Random sales/views so the profitability dashboard has history."""
        for lid, l in self.listings.items():
            if l["shop_id"] != shop_id or l["state"] != "active":
                continue
            sales = self.rng.randint(0, 9)
            l["sold"] = sales
            l["views"] += self.rng.randint(10, 300)
            l["num_favorers"] = self.rng.randint(0, 25)
            l["revenue"] = round(sales * float(l["price"]), 2)


# One shared instance for the process (the API layer and scheduler both use it)
sandbox = SandboxEtsy()
