"""Config: config.yaml for settings, .env for secrets."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[2]


class StorageCfg(BaseModel):
    path: str = "data/hlflow.duckdb"


class BackfillCfg(BaseModel):
    candle_hours: int = 24
    funding_hours: int = 72


class PublicCfg(BaseModel):
    enrich_min_notional_usd: float = 50_000
    enrich_makers: bool = False
    max_queue: int = 5000
    weight_budget_fraction: float = 0.8
    hlp_liquidators: list[str] = Field(default_factory=list)


class WsCfg(BaseModel):
    ping_interval_s: float = 20
    stale_after_s: float = 30
    backoff_initial_s: float = 1
    backoff_max_s: float = 60


class AggCfg(BaseModel):
    intervals: list[str] = Field(default_factory=lambda: ["1m", "5m", "15m", "1h"])
    recompute_window_min: int = 30
    recompute_every_s: float = 5


class RegimeCfg(BaseModel):
    quiet_max_abs_ret: float = 0.0005
    quiet_min_aggr_usd: float = 250_000
    oi_move_min_pct: float = 0.001
    forced_share_min: float = 0.35
    forced_share_low: float = 0.15
    open_share_min: float = 0.5
    stop_run_share_min: float = 0.3
    stop_run_min_usd: float = 100_000
    swing_lookback_buckets: int = 30
    round_number_tol: float = 0.001
    min_coverage: float = 0.3


class UiCfg(BaseModel):
    large_open_usd: float = 250_000  # taker opens at or above this get an arrow marker
    default_hours: float = 6


class ApiCfg(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000


class Config(BaseModel):
    source: str = "public"
    coins: list[str] = Field(default_factory=lambda: ["BTC", "ETH", "SOL", "HYPE"])
    include_hip3: bool = False
    include_spot: bool = False
    storage: StorageCfg = StorageCfg()
    backfill: BackfillCfg = BackfillCfg()
    public: PublicCfg = PublicCfg()
    ws: WsCfg = WsCfg()
    aggregation: AggCfg = AggCfg()
    regime: RegimeCfg = RegimeCfg()
    api: ApiCfg = ApiCfg()
    ui: UiCfg = UiCfg()
    provider_api_key: str | None = None
    provider_name: str | None = None


def load_config(path: str | Path | None = None) -> Config:
    load_dotenv(ROOT / ".env")
    p = Path(path) if path else ROOT / "config.yaml"
    data = yaml.safe_load(p.read_text()) if p.exists() else {}
    cfg = Config.model_validate(data or {})
    cfg.provider_api_key = os.getenv("HL_PROVIDER_API_KEY") or None
    cfg.provider_name = os.getenv("HL_PROVIDER") or None
    return cfg


INTERVAL_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}
