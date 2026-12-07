"""Domain models for etsy-forge."""
from __future__ import annotations

import enum
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ProductKind(str, enum.Enum):
    """Supported digital product families (all PDF downloads)."""

    PLANNER = "planner"        # dated/undated daily & weekly planners
    TRACKER = "tracker"         # habit, budget, fitness trackers
    WORKSHEET = "worksheet"     # educational worksheets
    CHECKLIST = "checklist"     # meal plans, cleaning, packing lists


class BatchStatus(str, enum.Enum):
    PENDING = "pending"        # queued, not yet generated
    RUNNING = "running"        # generating products right now
    AWAIT_REVIEW = "await_review"  # generated + validated, waiting human gate
    PUBLISHED = "published"    # Etsy listings created
    PARTIAL = "partial"        # some items failed after retries
    FAILED = "failed"
    CANCELLED = "cancelled"


class ItemStatus(str, enum.Enum):
    PENDING = "pending"
    GENERATING = "generating"
    GENERATED = "generated"          # PDF built
    VALIDATED = "validated"          # passed PDF QA + preview rendered
    VALIDATION_FAILED = "validation_failed"
    LISTED = "listed"                # Etsy draft listing created
    PUBLISHED = "published"          # made live on Etsy
    FAILED = "failed"                 # exhausted retries
    SKIPPED = "skipped"               # human rejected in review gate


class PublishMode(str, enum.Enum):
    DRAFT = "draft"        # create Etsy draft listing only
    LIVE = "live"          # create draft + publish immediately


class BatchItem(BaseModel):
    """One generated product inside a batch (the future Etsy listing)."""

    id: Optional[int] = None
    batch_id: int
    name: str                       # "Minimal Habit Tracker – 30 Pages"
    theme: str                      # "minimal botanic"
    kind: ProductKind
    pages: int = 0
    pdf_path: Optional[str] = None
    preview_path: Optional[str] = None
    title: Optional[str] = None     # Etsy listing title (<=140 chars)
    description: Optional[str] = None
    tags: list[str] = Field(default_factory=list)   # <=13 Etsy tags
    price_usd: float = 0.0
    status: ItemStatus = ItemStatus.PENDING
    etsy_listing_id: Optional[int] = None
    error: Optional[str] = None
    retries: int = 0
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Batch(BaseModel):
    """A run of the pipeline: brief -> products -> review -> Etsy."""

    id: Optional[int] = None
    label: str                       # "March minimal planners #1"
    kind: ProductKind
    theme: str
    quantity: int = Field(ge=1, le=50)
    price_usd: float = 1.99
    publish_mode: PublishMode = PublishMode.DRAFT
    status: BatchStatus = BatchStatus.PENDING
    created_at: datetime = Field(default_factory=utcnow)
    finished_at: Optional[datetime] = None


class ReviewDecision(str, enum.Enum):
    APPROVE = "approve"
    REJECT = "reject"


class AuditEvent(BaseModel):
    """Immutable trail of every decision the system (or human) makes."""

    id: Optional[int] = None
    batch_id: int
    item_id: Optional[int] = None
    actor: str                      # "system" | "human:<name>"
    action: str                      # "batch_created", "item_validated", "review_approved", "etsy_draft_created", ...
    detail: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class ListingStats(BaseModel):
    listing_id: int
    title: str
    price_usd: float
    state: str                      # active | draft | sold_out ...
    views: int = 0
    favorites: int = 0
    sales: int = 0
    revenue_usd: float = 0.0


class ProductBrief(BaseModel):
    """What the AI generator needs to build one product."""

    kind: ProductKind
    theme: str
    variant_hint: str = ""          # e.g. "5AM club", "zero-waste kitchen"
    pages: int = 30
