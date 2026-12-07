"""Etsy Open API v3 client — live mode.

Straight `httpx` wrapper around the endpoints this app needs:

- OAuth 2.0 PKCE link exchange (`/public/oauth/token`)
- `GET /users/me` (which shop am I)
- `POST /shops/{shop_id}/listings` (create draft listing)
- `POST /shops/{shop_id}/listings/{id}/images` (upload preview)
- `POST /shops/{shop_id}/listings/{id}/publish` (make it live)
- `GET /shops/{shop_id}/listings` (list + stats)

Every call is retry-once on 429/5xx with backoff (Etsy rate limits at
10/sec for writes). Auth uses ``x-api-key`` + ``Authorization: Bearer``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

import httpx

from .config import settings

log = logging.getLogger(__name__)


class EtsyAuthError(RuntimeError):
    pass


class EtsyClient:
    """Live Etsy Open API v3 client (needs real credentials)."""

    def __init__(self, api_base: Optional[str] = None):
        self.api_base = (api_base or settings.etsy_api_base).rstrip("/")
        self.keystring = settings.etsy_keystring
        self.shared_secret = settings.etsy_shared_secret
        self.shop_id = settings.etsy_shop_id
        self._tokens = self._load_tokens()
        self._client = httpx.Client(
            base_url=self.api_base,
            headers={"x-api-key": self.keystring, "Accept": "application/json"},
            timeout=30,
        )

    # ------------------------------------------------------------------ auth

    def _load_tokens(self) -> dict:
        if settings.etsy_token_file and Path(settings.etsy_token_file).exists():
            return json.loads(Path(settings.etsy_token_file).read_text())
        return {}

    def _save_tokens(self) -> None:
        if settings.etsy_token_file:
            Path(settings.etsy_token_file).write_text(json.dumps(self._tokens, indent=2))

    @staticmethod
    def pkce_pair() -> tuple[str, str]:
        verifier = secrets.token_urlsafe(64)[:128]
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        ).rstrip(b"=").decode()
        return verifier, challenge

    def authorize_url(self, state: str, challenge: str) -> str:
        q = urlencode({
            "response_type": "code",
            "client_id": self.keystring,
            "redirect_uri": settings.etsy_redirect_uri,
            "scope": "shops_r shops_w listings_r listings_w",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        })
        return f"https://www.etsy.com/oauth/connect?{q}"

    def exchange_code(self, code: str, verifier: str) -> dict:
        r = httpx.post(
            "https://api.etsy.com/v3/public/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": self.keystring,
                "redirect_uri": settings.etsy_redirect_uri,
                "code": code,
                "code_verifier": verifier,
            },
        )
        if r.status_code != 200:
            raise EtsyAuthError(f"token exchange failed: {r.text[:200]}")
        self._tokens = r.json()
        self._tokens["fetched_at"] = time.time()
        self._save_tokens()
        return self._tokens

    def _access_token(self) -> str:
        if not self._tokens:
            raise EtsyAuthError("no OAuth tokens; run /etsy/login first")
        # refresh if older than 1h (Etsy access tokens last 3600s)
        if time.time() - self._tokens.get("fetched_at", 0) > 3000:
            self._refresh()
        return self._tokens["access_token"]

    def _refresh(self) -> None:
        r = httpx.post(
            "https://api.etsy.com/v3/public/oauth/token",
            data={
                "grant_type": "refresh_token",
                "client_id": self.keystring,
                "refresh_token": self._tokens.get("refresh_token", ""),
            },
        )
        if r.status_code != 200:
            raise EtsyAuthError(f"refresh failed: {r.text[:200]}")
        self._tokens = r.json()
        self._tokens["fetched_at"] = time.time()
        self._save_tokens()

    # ------------------------------------------------------------------ calls

    def _call(self, method: str, path: str, *, json_body=None, data=None,
              files=None, params=None, retry: int = 1):
        headers = {"Authorization": f"Bearer {self._access_token()}"}
        for attempt in range(retry + 1):
            try:
                r = self._client.request(
                    method, path, headers=headers, json=json_body, data=data,
                    files=files, params=params,
                )
                if r.status_code in (429, 500, 502, 503) and attempt < retry:
                    time.sleep(1.5 ** attempt)
                    continue
                return r
            except httpx.TransportError:
                if attempt < retry:
                    time.sleep(1)
                    continue
                raise
        raise RuntimeError("unreachable")

    def get_me(self) -> dict:
        return self._call("GET", "/users/me").json()

    def get_shop_id(self) -> int:
        me = self.get_me()
        shop_id = me.get("shop_id")
        if not shop_id:
            raise EtsyAuthError("user has no shop (Etsy seller account required)")
        return int(shop_id)

    # ------------------------------------------------------------------ listings

    def create_draft_listing(self, shop_id: int, listing: dict) -> dict:
        """Create a draft listing. `listing` follows ListingCreateInput:
        quantity, title, description, price, who_made, when_made,
        taxonomy_id, type=pattern (digital), tags, is_supply..."""
        body = {
            "quantity": 999,
            "title": listing["title"][:140],
            "description": listing["description"],
            "price": round(float(listing["price"]), 2),
            "who_made": "i_did",
            "when_made": "made_to_order",
            "taxonomy_id": int(listing.get("taxonomy_id", 0)) or None,
            "type": "pattern",          # digital/download
            "tags": [t[:20] for t in listing.get("tags", [])][:13],
            "is_supply": False,
            "is_personalizable": False,
        }
        body.pop("taxonomy_id") if body["taxonomy_id"] is None else None
        r = self._call("POST", f"/shops/{shop_id}/listings", json_body=body)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"create listing failed {r.status_code}: {r.text[:300]}")
        return r.json()

    def upload_image(self, shop_id: int, listing_id: int, image_path: Path,
                     rank: int = 1) -> dict:
        with open(image_path, "rb") as fh:
            r = self._call(
                "POST", f"/shops/{shop_id}/listings/{listing_id}/images",
                data={"rank": str(rank)},
                files={"image": (image_path.name, fh, "image/png")},
            )
        if r.status_code not in (200, 201):
            raise RuntimeError(f"upload image failed {r.status_code}: {r.text[:200]}")
        return r.json()

    def publish_listing(self, shop_id: int, listing_id: int) -> dict:
        r = self._call("POST", f"/shops/{shop_id}/listings/{listing_id}/publish")
        if r.status_code != 200:
            raise RuntimeError(f"publish failed {r.status_code}: {r.text[:200]}")
        return r.json()

    def get_listings(self, shop_id: int, limit: int = 100, state: Optional[str] = None) -> dict:
        params = {"limit": limit}
        if state:
            params["state"] = state
        return self._call("GET", f"/shops/{shop_id}/listings", params=params).json()
