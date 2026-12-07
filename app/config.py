"""App-wide configuration (12-factor: everything from env, safe defaults)."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- runtime mode -------------------------------------------------
    # "sandbox"  -> no Etsy credentials needed; an in-memory Etsy stand-in
    #               records listings so the whole pipeline is demoable.
    # "live"     -> talks to the real Etsy Open API v3 with OAuth2 tokens.
    etsy_mode: str = "sandbox"

    app_name: str = "etsy-forge"
    data_dir: Path = BASE_DIR / "data"
    output_dir: Path = BASE_DIR / "output"
    db_path: Path = BASE_DIR / "data" / "etsyforge.sqlite"

    # --- Etsy Open API v3 ---------------------------------------------
    etsy_api_base: str = "https://openapi.etsy.com/v3/application"
    etsy_keystring: str = ""
    etsy_shared_secret: str = ""
    etsy_redirect_uri: str = "http://localhost:8000/etsy/callback"
    etsy_shop_id: str = ""
    # Path to a JSON file holding {access_token, refresh_token, expires_at}
    etsy_token_file: Optional[str] = None

    # --- OpenAI (content generation) ----------------------------------
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"

    # --- automation -----------------------------------------------------
    scheduler_interval_minutes: int = 60
    max_retries: int = 3
    review_required: bool = True      # Etsy policy: human gate ON by default

    # --- pricing guardrails ----------------------------------------------
    min_price_usd: float = 0.99
    max_price_usd: float = 49.0


settings = Settings()
for _d in (settings.data_dir, settings.output_dir):
    _d.mkdir(parents=True, exist_ok=True)
