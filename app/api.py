"""FastAPI application — the operator dashboard.

Routes
------
/                    dashboard: batches, items, quick stats
/batches/new         create a batch (the "brief" form)
/batch/{id}          batch detail: items + review gate actions
/analytics           sales/cost/profitability view
/etsy/login          OAuth PKCE start (live mode only)
/etsy/callback       OAuth redirect target
/api/...             JSON variants of the pages (used by tests)
/metrics             machine-readable summary
"""
from __future__ import annotations

import secrets
from pathlib import Path

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import pipeline, scheduler, store
from .config import settings
from .models import BatchStatus, ItemStatus, ProductKind, PublishMode
from .etsy_client import EtsyClient, EtsyAuthError

app = FastAPI(title="etsy-forge", version="1.0.0")

templates = JinJa2 = None  # set in _init_templates()


def _init_templates():
    global templates
    from fastapi.templating import Jinja2Templates as T
    templates = T(directory=str(Path(__file__).parent / "templates"))


_init_templates()

_pkce_state: dict[str, str] = {}  # state -> verifier (live OAuth)


@app.on_event("startup")
def _startup() -> None:
    store.init_db()
    scheduler.start_scheduler()


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    batches = store.list_batches()
    stats = _quick_stats()
    return templates.TemplateResponse(request, "dashboard.html", {
        "batches": batches, "stats": stats, "mode": settings.etsy_mode,
    })


@app.get("/batches/new", response_class=HTMLResponse)
def batch_new_form(request: Request):
    return templates.TemplateResponse(request, "batch_new.html", {
        "kinds": [k.value for k in ProductKind],
        "themes": ["minimal botanic", "cozy neutrals", "bold retro", "midnight focus"],
        "modes": [m.value for m in PublishMode],
    })


@app.post("/batches/new")
def batch_create(label: str = Form(...), kind: str = Form(...),
                 theme: str = Form(...), quantity: int = Form(...),
                 price_usd: float = Form(...), publish_mode: str = Form("draft")):
    batch = pipeline.create_batch(
        label=label, kind=ProductKind(kind), theme=theme,
        quantity=quantity, price_usd=price_usd,
        publish_mode=PublishMode(publish_mode),
    )
    # fire the generation immediately — the user just asked for it
    pipeline.run_generation(batch)
    return RedirectResponse(f"/batch/{batch.id}", status_code=303)


@app.get("/batch/{batch_id}", response_class=HTMLResponse)
def batch_detail(request: Request, batch_id: int):
    batch = store.get_batch(batch_id)
    if not batch:
        return RedirectResponse("/", status_code=303)
    items = store.get_items(batch_id)
    review = pipeline.batch_review_status(batch_id)
    return templates.TemplateResponse(request, "batch_detail.html", {
        "batch": batch, "items": items, "review": review,
    })


@app.post("/batch/{batch_id}/publish")
def batch_publish(batch_id: int):
    batch = store.get_batch(batch_id)
    if not batch:
        return RedirectResponse("/", status_code=303)
    pipeline.publish_batch(batch)
    return RedirectResponse(f"/batch/{batch_id}", status_code=303)


@app.post("/item/{item_id}/review")
def item_review(item_id: int, approve: bool = Form(...)):
    pipeline.review_item(item_id, approve)
    item = store.get_item(item_id)
    return RedirectResponse(f"/batch/{item.batch_id}", status_code=303)


@app.get("/analytics", response_class=HTMLResponse)
def analytics(request: Request):
    report = scheduler.profit_report()
    return templates.TemplateResponse(request, "analytics.html", {
        "report": report,
    })


@app.get("/audit", response_class=HTMLResponse)
def audit_page(request: Request):
    events = store.list_audit(200)
    return templates.TemplateResponse(request, "audit.html", {"events": events})

@app.get("/batch/{batch_id}/preview/{item_id}")
def batch_item_preview(batch_id: int, item_id: int):
    """Serve the rendered preview image for one product."""
    from fastapi.responses import FileResponse
    item = store.get_item(item_id)
    if not item or item.batch_id != batch_id or not item.preview_path:
        return JSONResponse({"error": "no preview"}, status_code=404)
    path = Path(item.preview_path)
    if not path.exists():
        return JSONResponse({"error": "preview file missing"}, status_code=404)
    return FileResponse(path, media_type="image/png")

# ---------------------------------------------------------------------------
# Etsy OAuth (live mode)
# ---------------------------------------------------------------------------


@app.get("/etsy/login")
def etsy_login():
    if settings.etsy_mode != "live":
        return JSONResponse({"error": "not in live mode; set ETSY_MODE=live"})
    client = EtsyClient()
    verifier, challenge = EtsyClient.pkce_pair()
    state = secrets.token_urlsafe(16)
    _pkce_state[state] = verifier
    url = client.authorize_url(state, challenge)
    return RedirectResponse(url, status_code=302)


@app.get("/etsy/callback")
def etsy_callback(code: str = "", state: str = "", error: str = ""):
    if error:
        return JSONResponse({"error": error})
    verifier = _pkce_state.pop(state, None)
    if verifier is None:
        return JSONResponse({"error": "unknown state (session expired?)"})
    client = EtsyClient()
    tokens = client.exchange_code(code, verifier)
    return JSONResponse({"ok": True, "scope": tokens.get("scope", "")})


# ---------------------------------------------------------------------------
# JSON API (used by tests + external cron)
# ---------------------------------------------------------------------------


@app.get("/api/batches")
def api_batches():
    return {"batches": [b.model_dump() for b in store.list_batches()]}


@app.post("/api/run-cycle")
def api_run_cycle():
    return pipeline.run_cycle()


@app.get("/metrics")
def metrics():
    return _quick_stats()


def _quick_stats() -> dict:
    batches = store.list_batches()
    items = [i for b in batches for i in store.get_items(b.id)]
    return {
        "batches": len(batches),
        "products": len(items),
        "validated": sum(1 for i in items if i.status == ItemStatus.VALIDATED),
        "listed": sum(1 for i in items if i.status == ItemStatus.LISTED),
        "published": sum(1 for i in items if i.status == ItemStatus.PUBLISHED),
        "failed": sum(1 for i in items if i.status in
                     (ItemStatus.FAILED, ItemStatus.VALIDATION_FAILED)),
        "awaiting_review": sum(
            1 for b in batches if b.status == BatchStatus.AWAIT_REVIEW),
        "etsy_mode": settings.etsy_mode,
    }
