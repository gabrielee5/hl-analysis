"""FastAPI: REST for history, one WebSocket for live pushes."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .aggregate import FlowBucket
from .config import INTERVAL_MS
from .regime import explain_range


def _range(start: int | None, end: int | None, default_hours: float = 6) -> tuple[int, int]:
    end = end or int(time.time() * 1000) + 60_000
    start = start or end - int(default_hours * 3_600_000)
    return start, end


def create_app(state: Any) -> FastAPI:
    """`state` has .cfg, .storage, .pipeline, .source, .mode (set by app.py)."""
    app = FastAPI(title="Hyperliquid Flow Dashboard")
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    def data_end(coin: str) -> int | None:
        # in replay mode "now" is the end of the recording
        if state.mode == "replay":
            _, mx = state.storage.time_range(coin)
            return mx + 60_000 if mx else None
        return None

    @app.get("/api/status")
    def status() -> dict:
        return {
            "mode": state.mode,
            "source": state.source.status(),
            "coins": state.cfg.coins,
            "intervals": state.cfg.aggregation.intervals,
            "ui": state.cfg.ui.model_dump(),
            "regime": state.cfg.regime.model_dump(),
            "data_end_ms": {c: data_end(c) for c in state.cfg.coins} if state.mode == "replay" else None,
            "storage": state.storage.counts(),
            "pipeline": dict(state.pipeline.stats),
            "gaps": state.storage.gaps(),
            "server_time_ms": int(time.time() * 1000),
        }

    @app.get("/api/candles")
    def candles(coin: str, interval: str = "1m", start: int | None = None, end: int | None = None) -> list[dict]:
        s, e = _range(start, end or data_end(coin))
        return state.storage.candles(coin, INTERVAL_MS[interval], s, e)

    @app.get("/api/aggregates")
    def aggregates(coin: str, interval: str = "1m", start: int | None = None, end: int | None = None) -> list[dict]:
        s, e = _range(start, end or data_end(coin))
        return state.storage.aggregates(coin, interval, s, e)

    @app.get("/api/events")
    def events(
        coin: str, start: int | None = None, end: int | None = None, min_usd: float = 0,
        types: str | None = None, aggressor_only: bool = False, limit: int = Query(2000, le=20000),
    ) -> list[dict]:
        s, e = _range(start, end or data_end(coin))
        tl = [t for t in types.split(",") if t] if types else None
        return state.storage.query_events(coin, s, e, min_usd, tl, aggressor_only, limit)

    @app.get("/api/markers")
    def markers(coin: str, start: int | None = None, end: int | None = None, large_open_usd: float | None = None) -> list[dict]:
        s, e = _range(start, end or data_end(coin))
        thr = state.cfg.ui.large_open_usd if large_open_usd is None else large_open_usd
        return state.storage.markers(coin, s, e, thr)

    @app.get("/api/ctx")
    def ctx(coin: str, start: int | None = None, end: int | None = None, step: str = "1m") -> list[dict]:
        s, e = _range(start, end or data_end(coin))
        return state.storage.ctx_series(coin, s, e, INTERVAL_MS[step])

    @app.get("/api/funding")
    def funding(coin: str, start: int | None = None, end: int | None = None) -> list[dict]:
        s, e = _range(start, end or data_end(coin), 72)
        return state.storage.funding_series(coin, s, e)

    @app.get("/api/explain")
    def explain_endpoint(coin: str, start: int, end: int) -> dict:
        """'Why did price move?' for [start, end), from stored 1m buckets."""
        s0 = start // 60_000 * 60_000
        rows = state.storage.aggregates(coin, "1m", s0, end)
        lb = state.cfg.regime.swing_lookback_buckets
        hist = [FlowBucket.from_metrics(r["metrics"]) for r in state.storage.aggregates(coin, "1m", s0 - lb * 60_000, s0)]
        prev_close = hist[-1].px_close if hist and hist[-1].start_ms == s0 - 60_000 else None
        return explain_range([FlowBucket.from_metrics(r["metrics"]) for r in rows], state.cfg.regime, prev_close, hist)

    @app.get("/api/tape")
    def tape(coin: str, start: int | None = None, end: int | None = None, min_usd: float = 0,
             types: str | None = None, limit: int = Query(300, le=5000)) -> list[dict]:
        s, e = _range(start, end or data_end(coin), 24)
        tl = [t for t in types.split(",") if t] if types else None
        return state.storage.tape(coin, s, e, min_usd, tl, limit)

    @app.websocket("/ws")
    async def ws(sock: WebSocket) -> None:
        await sock.accept()
        q = state.pipeline.bus.subscribe()
        try:
            while True:
                msg = await q.get()
                await sock.send_json(msg)
        except (WebSocketDisconnect, asyncio.CancelledError, RuntimeError):
            pass
        finally:
            state.pipeline.bus.unsubscribe(q)

    dist = Path(__file__).resolve().parents[2] / "web" / "dist"
    if dist.exists():
        app.mount("/", StaticFiles(directory=dist, html=True), name="web")

    return app
