"""Entry point.

    uv run python -m hlflow                         # live, source from config.yaml
    uv run python -m hlflow --record                # live + save raw payloads to fixtures/rec_<utc>/
    uv run python -m hlflow --replay fixtures/ws/public_20261203T132526Z.jsonl
    uv run python -m hlflow --replay fixtures/rec_<utc>/ --replay-speed 10
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import uvicorn

from .config import ROOT, Config, load_config
from .hl_info import MAINNET_WS, InfoClient
from .pipeline import Pipeline
from .ratelimit import WeightLimiter
from .sources.base import DataSource
from .sources.public import PublicSource
from .sources.transport import LiveWs, Recorder, RecordingInfoClient, ReplayInfoClient, ReplayWs
from .storage import Storage

log = logging.getLogger("hlflow")


@dataclass
class State:
    cfg: Config
    storage: Storage
    pipeline: Pipeline
    source: DataSource
    mode: str


def public_subscriptions(coins: list[str]) -> list[dict]:
    subs = []
    for c in coins:
        subs += [
            {"type": "trades", "coin": c},
            {"type": "activeAssetCtx", "coin": c},
            {"type": "candle", "coin": c, "interval": "1m"},
        ]
    return subs


def build(args: argparse.Namespace) -> State:
    cfg = load_config(args.config)
    if args.coins:
        cfg.coins = args.coins
    mode = "replay" if args.replay else cfg.source

    if mode == "replay":
        rp = Path(args.replay)
        ws_file = rp / "ws.jsonl" if rp.is_dir() else rp
        info_file = rp / "info.jsonl" if rp.is_dir() else None
        db_path = args.db or str(ROOT / "data" / f"replay_{ws_file.stem}.duckdb")
        Path(db_path).unlink(missing_ok=True)  # replay always starts clean
        info: Any = ReplayInfoClient(info_file, ROOT / "fixtures" / "info")
        ws: Any = ReplayWs(ws_file, speed=args.replay_speed)
        source: DataSource = PublicSource(cfg, info, ws, cfg.coins)
    elif mode == "public":
        db_path = args.db or str(ROOT / cfg.storage.path)
        limiter = WeightLimiter(budget_fraction=cfg.public.weight_budget_fraction)
        recorder = None
        if args.record:
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            recorder = Recorder(ROOT / "fixtures" / f"rec_{stamp}")
            info = RecordingInfoClient(recorder, limiter=limiter)
            log.info("recording raw payloads to %s", recorder.folder)
        else:
            info = InfoClient(limiter=limiter)
        ws = LiveWs(MAINNET_WS, public_subscriptions(cfg.coins), cfg.ws, recorder)
        source = PublicSource(cfg, info, ws, cfg.coins)
        source.recorder = recorder  # type: ignore[attr-defined]
    else:
        raise SystemExit(
            f"source '{mode}' is not built yet. Available now: public, replay. "
            "ProviderSource needs a provider choice + key (see README / docs/API_NOTES.md §8)."
        )
    storage = Storage(db_path)
    return State(cfg, storage, Pipeline(cfg, storage), source, mode)


def make_app(state: State):
    from .api import create_app

    app = create_app(state)

    @app.on_event("startup")
    async def _start() -> None:
        app.state.tasks = [
            asyncio.create_task(state.source.run(state.pipeline), name="source"),
            asyncio.create_task(state.pipeline.run(), name="pipeline"),
        ]
        rec = getattr(state.source, "recorder", None)
        if rec:
            async def _flush_rec() -> None:
                while True:
                    await asyncio.sleep(2)
                    rec.flush()
            app.state.tasks.append(asyncio.create_task(_flush_rec()))

    @app.on_event("shutdown")
    async def _stop() -> None:
        for t in app.state.tasks:
            t.cancel()
        for t in app.state.tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        state.pipeline.flush()
        state.storage.close()

    return app


def main() -> None:
    ap = argparse.ArgumentParser(prog="hlflow")
    ap.add_argument("--config", default=None)
    ap.add_argument("--coins", nargs="+", default=None)
    ap.add_argument("--record", action="store_true", help="save raw WS + info payloads to fixtures/rec_<utc>/")
    ap.add_argument("--replay", default=None, help="ws.jsonl file or a fixtures/rec_* folder")
    ap.add_argument("--replay-speed", type=float, default=0.0, help="0 = as fast as possible, 1 = real time")
    ap.add_argument("--db", default=None)
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    state = build(args)
    app = make_app(state)
    uvicorn.run(app, host=args.host or state.cfg.api.host, port=args.port or state.cfg.api.port, log_level="warning")


if __name__ == "__main__":
    main()
