# etsy-forge

**AI-assisted pipeline that creates and lists digital products on Etsy** — generate
printable PDFs in batches, validate every file, render listing previews, get a human
review gate, then publish to Etsy via the official Open API v3, with a
sales/cost/profitability dashboard and an append-only audit trail.

Built as a working sample of a client brief: *"Build an AI app that creates and lists
digital products on Etsy."*

| Dashboard | Batch detail |
| --- | --- |
| ![Dashboard](docs/screenshots/dashboard.png) | ![Batch detail](docs/screenshots/batch_detail.png) |

| Analytics | Audit trail |
| --- | --- |
| ![Analytics](docs/screenshots/analytics.png) | ![Audit trail](docs/screenshots/audit.png) |

## What it does

```
brief ──► generate ──► build PDF ──► validate ──► previews ──► [human review]
                                                                    │
        analytics ◄── Etsy listings (draft or live) ◄───────────────┘
```

- **Batch generation** — one brief (product kind, theme, quantity, price, publish
  mode) produces N distinct products. Content comes from OpenAI when
  `OPENAI_API_KEY` is set, from a deterministic offline template engine otherwise
  (same data structures, so the pipeline never knows the difference).
- **Real PDF products** — 30+ page planners/trackers/worksheets/checklists rendered
  with ReportLab (US Letter, themed palettes, cover + content pages).
- **Validation, not trust** — every finished file is re-opened and checked: PDF
  header, EOF marker (catches truncated writes), page count vs. promised pages.
  A corrupt file can never reach Etsy.
- **Listing previews** — Pillow renders the cover + first pages into Etsy-ratio
  PNGs; each preview is re-opened and verified to decode before upload.
- **Human review gate** — Etsy holds the *seller* responsible for listing accuracy
  and requires honest AI disclosure. Every item waits for a one-click
  approve/reject, and every listing description carries the AI-disclosure line.
- **Etsy Open API v3 client** — OAuth 2.0 (PKCE), create draft listing, upload
  images, publish, fetch listings. `ETSY_MODE=live` talks to the real API;
  `ETSY_MODE=sandbox` (default) uses an in-memory stand-in with Etsy's quirks
  (13-tag cap, 140-char titles, draft→active states) so the whole system runs
  with zero credentials.
- **Scheduled automation** — APScheduler picks up `pending` batches and runs the
  cycle on an interval; idempotent, so re-runs never duplicate products.
- **Profitability view** — revenue, Etsy fees (6.5% transaction + ~3% payment),
  profit and margin per listing and in total.
- **Audit trail** — every system action and human decision recorded, immutable.

## Quick start

```bash
pip install -r requirements.txt

# one-command demo, zero credentials:
python demo.py
```

The demo creates a batch of 3 planners, generates + validates the PDFs, walks the
review gate (2 approved, 1 rejected), publishes live listings, simulates a month of
marketplace activity, and prints the profitability report.

```bash
# operator dashboard:
uvicorn app.api:app --reload     # → http://localhost:8000
```

Run the test suite:

```bash
pytest                # 13 tests, fully offline, ~4s
```

## Going live with a real Etsy shop

1. Create an app at https://www.etsy.com/developers → get **keystring** +
   **shared secret**.
2. Fill `.env` (see `.env.example`):

   ```
   ETSY_MODE=live
   ETSY_KEYSTRING=your_keystring
   ETSY_SHARED_SECRET=your_secret
   ETSY_TOKEN_FILE=tokens.json
   ```

3. Start the server, open `http://localhost:8000/etsy/login` — OAuth PKCE round-trip
   stores the tokens; refresh is automatic.
4. Set `OPENAI_API_KEY` if you want LLM-authored listing copy (optional — the
   offline template engine works without it).

## Project layout

```
app/
  api.py           FastAPI dashboard + JSON API + OAuth routes
  models.py        domain models (Batch, BatchItem, enums)
  config.py        pydantic-settings, 12-factor
  generator.py     OpenAI engine + offline template engine
  pdf_builder.py   ReportLab product builder + PDF validator
  preview.py       Pillow preview renderer (verified decodes)
  pipeline.py      orchestrator: generate → validate → review → publish
  etsy_client.py   live Etsy Open API v3 (httpx, PKCE, retry/backoff)
  etsy_sandbox.py  in-memory Etsy stand-in for credential-free runs
  scheduler.py     APScheduler cycle + profitability report
  store.py         SQLite persistence + audit trail
  templates/       server-rendered UI (no JS toolchain)
tests/             13 offline tests covering the whole pipeline
demo.py            end-to-end demo in one command
```

## Design notes

- **No silent failures.** Item-level errors are isolated, retried, and surfaced on
  the dashboard and audit trail — you see problems, never routine work.
- **The review gate is a feature, not friction.** It's what keeps an automated
  Etsy listing pipeline inside Etsy's seller-responsibility and AI-disclosure
  rules. Disable it (`REVIEW_REQUIRED=false`) for fully hands-off mode — the
  pipeline supports both.
- **Sandbox mirrors the real API surface.** Swapping `ETSY_MODE` changes one
  dependency-injection point; pipeline code is identical.

## Sample artifacts

Run `python demo.py` and check `output/`:

- `batch_N/0001_*.pdf` — the actual sellable 31-page products
- `batch_N/item_X_previews/preview_*.png` — the listing images
- `data/etsyforge.sqlite` — batches, items, audit trail

## License

MIT
