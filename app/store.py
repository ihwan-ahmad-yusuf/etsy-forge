"""SQLite persistence.

Small, dependency-light storage layer. Two tables (`batches`, `items`)
plus an immutable audit trail (`audit`). Everything else (tokens,
settings) lives in env/files. Uses plain ``sqlite3`` so the project
stays zero-config: the DB file is created on first run.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Optional

from .config import settings
from .models import AuditEvent, Batch, BatchItem, ItemStatus, utcnow

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    kind TEXT NOT NULL,
    theme TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    price_usd REAL NOT NULL,
    publish_mode TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES batches(id),
    name TEXT NOT NULL,
    theme TEXT NOT NULL,
    kind TEXT NOT NULL,
    pages INTEGER NOT NULL DEFAULT 0,
    pdf_path TEXT,
    preview_path TEXT,
    title TEXT,
    description TEXT,
    tags TEXT,
    price_usd REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    etsy_listing_id INTEGER,
    error TEXT,
    retries INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL,
    item_id INTEGER,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def _connect() -> sqlite3.Connection:
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


_conn: Optional[sqlite3.Connection] = None


def init_db() -> None:
    global _conn
    if _conn is None:
        _conn = _connect()
        _conn.executescript(SCHEMA)
        _conn.commit()


def db() -> sqlite3.Connection:
    if _conn is None:
        init_db()
    assert _conn is not None
    return _conn


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------


def create_batch(batch: Batch) -> Batch:
    with _lock, db() as c:
        cur = c.execute(
            "INSERT INTO batches (label,kind,theme,quantity,price_usd,publish_mode,status,created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (batch.label, batch.kind.value, batch.theme, batch.quantity,
             batch.price_usd, batch.publish_mode.value, batch.status.value,
             batch.created_at.isoformat()),
        )
        batch.id = cur.lastrowid
        log_audit(batch.id, None, "system", "batch_created",
                  f"{batch.kind.value}/{batch.theme} x{batch.quantity} as {batch.publish_mode.value}")
    return batch


def set_batch_status(batch_id: int, status: str, finished: bool = False) -> None:
    with _lock, db() as c:
        c.execute("UPDATE batches SET status=?, finished_at=? WHERE id=?",
                  (status, utcnow().isoformat() if finished else None, batch_id))


def get_batch(batch_id: int) -> Optional[Batch]:
    row = db().execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    if not row:
        return None
    return _row_to_batch(row)


def list_batches() -> list[Batch]:
    rows = db().execute("SELECT * FROM batches ORDER BY id DESC").fetchall()
    return [_row_to_batch(r) for r in rows]


def _row_to_batch(r) -> Batch:
    return Batch(
        id=r["id"], label=r["label"], kind=r["kind"], theme=r["theme"],
        quantity=r["quantity"], price_usd=r["price_usd"],
        publish_mode=r["publish_mode"], status=r["status"],
        created_at=r["created_at"], finished_at=r["finished_at"],
    )


# ---------------------------------------------------------------------------
# Items
# ---------------------------------------------------------------------------


def create_item(item: BatchItem) -> BatchItem:
    with _lock, db() as c:
        cur = c.execute(
            "INSERT INTO items (batch_id,name,theme,kind,pages,pdf_path,preview_path,"
            "title,description,tags,price_usd,status,error,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (item.batch_id, item.name, item.theme, item.kind.value, item.pages,
             item.pdf_path, item.preview_path, item.title, item.description,
             json.dumps(item.tags), item.price_usd, item.status.value,
             item.error, item.created_at.isoformat(), item.updated_at.isoformat()),
        )
        item.id = cur.lastrowid
    return item


def update_item(item: BatchItem) -> None:
    with _lock, db() as c:
        c.execute(
            "UPDATE items SET name=?,pages=?,pdf_path=?,preview_path=?,title=?,description=?,"
            "tags=?,price_usd=?,status=?,etsy_listing_id=?,error=?,retries=?,updated_at=? "
            "WHERE id=?",
            (item.name, item.pages, item.pdf_path, item.preview_path, item.title,
             item.description, json.dumps(item.tags), item.price_usd, item.status.value,
             item.etsy_listing_id, item.error, item.retries,
             utcnow().isoformat(), item.id),
        )


def get_item(item_id: int) -> Optional[BatchItem]:
    row = db().execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    return _row_to_item(row) if row else None


def get_items(batch_id: int) -> list[BatchItem]:
    rows = db().execute("SELECT * FROM items WHERE batch_id=? ORDER BY id",
                        (batch_id,)).fetchall()
    return [_row_to_item(r) for r in rows]


def items_by_status(status: ItemStatus) -> list[BatchItem]:
    rows = db().execute("SELECT * FROM items WHERE status=?", (status.value,)).fetchall()
    return [_row_to_item(r) for r in rows]


def _row_to_item(r) -> BatchItem:
    return BatchItem(
        id=r["id"], batch_id=r["batch_id"], name=r["name"], theme=r["theme"],
        kind=r["kind"], pages=r["pages"], pdf_path=r["pdf_path"],
        preview_path=r["preview_path"], title=r["title"],
        description=r["description"], tags=json.loads(r["tags"] or "[]"),
        price_usd=r["price_usd"], status=ItemStatus(r["status"]),
        etsy_listing_id=r["etsy_listing_id"], error=r["error"],
        retries=r["retries"], created_at=r["created_at"], updated_at=r["updated_at"],
    )


# ---------------------------------------------------------------------------
# Audit trail (append-only)
# ---------------------------------------------------------------------------


def log_audit(batch_id: int, item_id: Optional[int], actor: str, action: str,
              detail: str = "") -> None:
    ev = AuditEvent(batch_id=batch_id, item_id=item_id, actor=actor, action=action,
                    detail=detail)
    with _lock, db() as c:
        c.execute(
            "INSERT INTO audit (batch_id,item_id,actor,action,detail,created_at) "
            "VALUES (?,?,?,?,?,?)",
            (ev.batch_id, ev.item_id, ev.actor, ev.action, ev.detail,
             ev.created_at.isoformat()),
        )


def list_audit(limit: int = 100) -> list[AuditEvent]:
    rows = db().execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [AuditEvent(id=r["id"], batch_id=r["batch_id"], item_id=r["item_id"],
                       actor=r["actor"], action=r["action"], detail=r["detail"],
                       created_at=r["created_at"]) for r in rows]


def reset_all() -> None:
    """Used by tests/demo script to start clean."""
    with _lock, db() as c:
        c.executescript("DELETE FROM audit; DELETE FROM items; DELETE FROM batches;")
