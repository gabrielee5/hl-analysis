"""Pipeline: the Sink every DataSource writes into.

- Buffers rows and flushes them to DuckDB every flush_s.
- Marks 1m buckets dirty when events/ctx arrive (enrichment can touch old
  buckets), recomputes dirty 1m buckets from storage, then the parent
  5m/15m/1h buckets by combining 1m buckets, then regime labels.
- Pushes new events, candles and aggregates to WebSocket subscribers.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from typing import Any

from .aggregate import FlowBucket, build_bucket, combine
from .config import INTERVAL_MS, Config
from .models import AssetCtx, Candle, FundingPoint, Gap, NormalizedEvent
from .regime import label
from .storage import Storage

log = logging.getLogger(__name__)
M1 = 60_000


class Broadcaster:
    def __init__(self) -> None:
        self.subscribers: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    def publish(self, msg: dict[str, Any]) -> None:
        for q in list(self.subscribers):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass  # slow client: drop


class Pipeline:
    def __init__(self, cfg: Config, storage: Storage, flush_s: float = 0.5):
        self.cfg = cfg
        self.st = storage
        self.flush_s = flush_s
        self.bus = Broadcaster()
        self._ev: list[NormalizedEvent] = []
        self._ctx: list[AssetCtx] = []
        self._candles: dict[tuple, Candle] = {}
        self._dirty: dict[str, set[int]] = defaultdict(set)  # coin -> 1m bucket starts
        self._last_ctx: dict[str, AssetCtx] = {}
        self.stats: dict[str, int] = defaultdict(int)

    # -- Sink --------------------------------------------------------------------
    def events(self, evs: list[NormalizedEvent]) -> None:
        self._ev.extend(evs)
        for e in evs:
            self._dirty[e.coin].add(e.ts // M1 * M1)

    def ctx(self, c: AssetCtx) -> None:
        self._ctx.append(c)
        self._last_ctx[c.coin] = c
        self._dirty[c.coin].add(c.ts // M1 * M1)

    def candles(self, cs: list[Candle]) -> None:
        for c in cs:
            self._candles[(c.coin, c.interval, c.t)] = c

    def funding(self, fs: list[FundingPoint]) -> None:
        self.st.upsert_funding(fs)

    def gap(self, g: Gap) -> None:
        self.st.insert_gap(g)
        self.bus.publish({"type": "gap", "data": g.model_dump()})

    # -- loops -------------------------------------------------------------------
    def flush(self) -> None:
        if self._ev:
            evs, self._ev = self._ev, []
            self.st.upsert_events(evs)
            self.stats["events_written"] += len(evs)
            self.bus.publish({"type": "events", "data": [e.model_dump(mode="json") for e in evs if e.enriched or e.notional_usd >= 10_000]})
        if self._ctx:
            cs, self._ctx = self._ctx, []
            self.st.insert_ctx(cs)
            self.bus.publish({"type": "ctx", "data": [c.model_dump() for c in cs[-len(self.cfg.coins):]]})
        if self._candles:
            cs2 = list(self._candles.values())
            self._candles = {}
            self.st.upsert_candles(cs2)
            self.bus.publish({"type": "candles", "data": [c.model_dump() for c in cs2[-50:]]})

    async def run(self) -> None:
        last_recompute = 0.0
        while True:
            await asyncio.sleep(self.flush_s)
            try:
                self.flush()
                if time.monotonic() - last_recompute >= self.cfg.aggregation.recompute_every_s:
                    self.recompute()
                    last_recompute = time.monotonic()
            except Exception:
                log.exception("pipeline tick failed")

    # -- aggregation ---------------------------------------------------------------
    def recompute(self) -> None:
        dirty, self._dirty = self._dirty, defaultdict(set)
        for coin, starts in dirty.items():
            if not starts:
                continue
            self._recompute_coin(coin, sorted(starts))

    def _recompute_coin(self, coin: str, starts_1m: list[int]) -> None:
        rows = []
        by_interval: dict[str, list[FlowBucket]] = {}
        # 1m buckets from events
        new_1m: dict[int, FlowBucket] = {}
        for s in starts_1m:
            evs = self.st.events_between(coin, s, s + M1)
            first, last, prem = self.st.ctx_window(coin, s, s + M1)
            new_1m[s] = build_bucket(coin, "1m", s, evs, first, last, prem)
        by_interval["1m"] = list(new_1m.values())
        # parents (combine stored 1m with the fresh ones; fresh ones win)
        for iv in self.cfg.aggregation.intervals:
            if iv == "1m":
                continue
            ims = INTERVAL_MS[iv]
            parents = sorted({s // ims * ims for s in starts_1m})
            out = []
            for p in parents:
                stored = {r["t"]: FlowBucket.from_metrics(r["metrics"]) for r in self.st.aggregates(coin, "1m", p, p + ims)}
                stored.update({s: b for s, b in new_1m.items() if p <= s < p + ims})
                if stored:
                    out.append(combine(list(stored.values()), iv, p))
            by_interval[iv] = out

        lb = self.cfg.regime.swing_lookback_buckets
        for iv, buckets in by_interval.items():
            if not buckets:
                continue
            ims = INTERVAL_MS[iv]
            buckets.sort(key=lambda x: x.start_ms)
            known = {
                r["t"]: FlowBucket.from_metrics(r["metrics"])
                for r in self.st.aggregates(coin, iv, buckets[0].start_ms - lb * ims, buckets[-1].start_ms)
            }
            known.update({b.start_ms: b for b in buckets})
            iv_rows = []
            for b in buckets:
                hist = [known[t] for t in sorted(known) if b.start_ms - lb * ims <= t < b.start_ms]
                prev = known.get(b.start_ms - ims)
                lab, reasons = label(b, hist, self.cfg.regime, prev.px_close if prev else None)
                iv_rows.append((coin, iv, b.start_ms, lab, b.to_metrics(), reasons))
            self.st.upsert_aggregates(iv_rows)
            rows += iv_rows
        self.stats["buckets_recomputed"] += len(rows)
        self.bus.publish(
            {"type": "aggregates", "coin": coin,
             "data": [{"interval": r[1], "t": r[2], "regime": r[3], "metrics": r[4], "reasons": r[5]} for r in rows]}
        )
