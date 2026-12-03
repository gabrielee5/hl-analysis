"""PublicSource: public WS trades + activeAssetCtx + candle, no API key.

Every trade becomes two UNCLASSIFIED rows (taker, maker). Trades at or above a
notional threshold are enriched: one userFillsByTime call for the taker at the
trade's millisecond (covers every fill of that taker order), plus one
orderStatus call per taker oid to join trigger orders. Coverage is partial.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import logging
import time
from collections import OrderedDict, defaultdict
from typing import Any

from ..classify import (
    classify_fill,
    classify_public_trade,
    coin_scope,
    liquidated_counterparty_event,
    taker_address,
    trigger_from_order,
)
from ..config import Config
from ..models import AssetCtx, Candle, CoinScope, FundingPoint, Gap, NormalizedEvent, TriggerInfo
from .base import DataSource, Sink
from .transport import LiveWs, ReplayWs, WsItem

log = logging.getLogger(__name__)


class LRU(OrderedDict):
    def __init__(self, maxsize: int):
        super().__init__()
        self.maxsize = maxsize

    def put(self, k, v):
        self[k] = v
        self.move_to_end(k)
        if len(self) > self.maxsize:
            self.popitem(last=False)


class PublicSource(DataSource):
    name = "public"
    coverage = "partial"
    description = (
        "Public WS trades + activeAssetCtx + candles. Only trades above the notional "
        "threshold are classified (open/close/liquidation/stop) via per-user info calls."
    )

    def __init__(self, cfg: Config, info: Any, ws: LiveWs | ReplayWs, coins: list[str], workers: int = 2):
        self.cfg = cfg
        self.pcfg = cfg.public
        self.info = info
        self.ws = ws
        self.coins = coins
        self.workers = workers
        self.hlp = frozenset(a.lower() for a in self.pcfg.hlp_liquidators)
        self._heap: list[tuple[float, int, tuple[str, int]]] = []
        self._pending: dict[tuple[str, int], dict[int, dict]] = {}  # (taker, time) -> {tid: trade}
        self._seq = itertools.count()
        self._wake = asyncio.Event()
        self._order_cache: LRU = LRU(50_000)  # (user, oid) -> TriggerInfo | None
        self._done_keys: LRU = LRU(100_000)
        self.stats = defaultdict(int)
        self._disconnected_at: int | None = None
        self._last_trade_ms: dict[str, int] = {}

    # -- DataSource -------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        return {
            **super().status(),
            "connected": self.ws.connected,
            "reconnects": self.ws.reconnects,
            "last_msg_ms": self.ws.last_msg_ms,
            "enrich_queue": len(self._pending),
            "enrich_min_notional_usd": self.pcfg.enrich_min_notional_usd,
            "replay_done": getattr(self.ws, "done", None),
            **dict(self.stats),
        }

    async def run(self, sink: Sink) -> None:
        self.sink = sink
        workers = [asyncio.create_task(self._enrich_worker()) for _ in range(self.workers)]
        try:
            if isinstance(self.ws, LiveWs):
                await self._backfill(sink)
            async for item in self.ws:
                self._handle(item, sink)
            # replay finished: let the queue drain, then idle
            while self._pending:
                await asyncio.sleep(0.2)
            log.info("replay finished: %s", dict(self.stats))
            await asyncio.Event().wait()
        finally:
            for w in workers:
                w.cancel()

    # -- backfill ---------------------------------------------------------------
    async def _backfill(self, sink: Sink, start_ms: int | None = None, end_ms: int | None = None) -> None:
        now = int(time.time() * 1000)
        end_ms = end_ms or now
        start_ms = start_ms or now - self.cfg.backfill.candle_hours * 3_600_000
        for coin in self.coins:
            try:
                rows = await self.info.candle_snapshot(coin, "1m", start_ms, end_ms)
                sink.candles([Candle.from_api(r) for r in rows])
                self.stats["backfill_candles"] += len(rows)
            except Exception as e:  # noqa: BLE001
                log.warning("candle backfill %s failed: %s", coin, e)
        if start_ms == now - self.cfg.backfill.candle_hours * 3_600_000:  # startup only
            fstart = now - self.cfg.backfill.funding_hours * 3_600_000
            for coin in self.coins:
                try:
                    rows = await self.info.funding_history(coin, fstart)
                    sink.funding(
                        [FundingPoint(ts=r["time"], coin=coin, funding=float(r["fundingRate"]), premium=float(r["premium"])) for r in rows]
                    )
                except Exception as e:  # noqa: BLE001
                    log.warning("funding backfill %s failed: %s", coin, e)

    # -- WS handling ------------------------------------------------------------
    def _handle(self, item: WsItem, sink: Sink) -> None:
        if item.kind == "disconnected":
            self._disconnected_at = max(self._last_trade_ms.values(), default=item.recv_ms)
            return
        if item.kind == "connected":
            if self._disconnected_at is not None:
                gap = Gap(source=self.name, start_ms=self._disconnected_at, end_ms=item.recv_ms, reason="ws reconnect", backfilled="candles")
                sink.gap(gap)
                asyncio.create_task(self._backfill(sink, gap.start_ms - 60_000, gap.end_ms))
                self._disconnected_at = None
            return
        msg = item.msg or {}
        ch = msg.get("channel")
        data = msg.get("data")
        if ch == "trades":
            self._on_trades(data, sink)
        elif ch == "activeAssetCtx":
            ts = item.recv_ms
            sink.ctx(AssetCtx.from_ws(ts, data["coin"], data["ctx"]))
        elif ch == "candle":
            sink.candles([Candle.from_api(data)])

    def _on_trades(self, trades: list[dict], sink: Sink) -> None:
        rows: list[NormalizedEvent] = []
        for t in trades:
            if coin_scope(t["coin"]) is not CoinScope.MAIN:
                continue
            self.stats["trades"] += 1
            self._last_trade_ms[t["coin"]] = t["time"]
            rows.extend(classify_public_trade(t))
            notional = float(t["px"]) * float(t["sz"])
            hlp = any(u.lower() in self.hlp for u in t["users"])
            if notional >= self.pcfg.enrich_min_notional_usd or hlp:
                self._enqueue(t, notional + (1e12 if hlp else 0))
        if rows:
            sink.events(rows)

    def _enqueue(self, t: dict, priority: float) -> None:
        key = (taker_address(t).lower(), int(t["time"]))
        if key in self._done_keys:
            return
        bucket = self._pending.get(key)
        if bucket is None:
            bucket = self._pending[key] = {}
            heapq.heappush(self._heap, (-priority, next(self._seq), key))
        bucket[int(t["tid"])] = t
        self.stats["enrich_enqueued"] += 1
        if len(self._pending) > self.pcfg.max_queue:
            # drop the lowest-priority keys
            keep = heapq.nsmallest(self.pcfg.max_queue, self._heap)
            dropped = {k for _, _, k in self._heap} - {k for _, _, k in keep}
            for k in dropped:
                self._pending.pop(k, None)
            self._heap = keep
            heapq.heapify(self._heap)
            self.stats["enrich_dropped"] += len(dropped)
        self._wake.set()

    # -- enrichment -------------------------------------------------------------
    async def _enrich_worker(self) -> None:
        while True:
            if not self._heap:
                self._wake.clear()
                await self._wake.wait()
                continue
            _, _, key = heapq.heappop(self._heap)
            trades = self._pending.pop(key, None)
            if trades is None:
                continue
            try:
                await self._enrich(key, trades)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.stats["enrich_errors"] += 1
                log.warning("enrich %s failed: %s", key, e)

    async def _trigger_for(self, user: str, oid: int) -> TriggerInfo | None:
        k = (user, oid)
        if k in self._order_cache:
            return self._order_cache[k]
        st = await self.info.order_status(user, oid)
        self.stats["order_status_calls"] += 1
        trig = None
        if isinstance(st, dict) and st.get("status") == "order":
            trig = trigger_from_order(st["order"]["order"])
        self._order_cache.put(k, trig)
        return trig

    async def _enrich(self, key: tuple[str, int], trades: dict[int, dict]) -> None:
        taker, ts = key
        fills = await self.info.user_fills_by_time(taker, ts, ts)
        self.stats["user_fills_calls"] += 1
        self._done_keys.put(key, True)
        by_tid = {(f["coin"], int(f["tid"])): f for f in fills}
        some_trade = next(iter(trades.values()))
        out: list[NormalizedEvent] = []
        for f in by_tid.values():
            if coin_scope(f["coin"]) is not CoinScope.MAIN or f["coin"] not in self.coins:
                continue
            trig = None
            if f.get("crossed") and not f.get("liquidation") and f.get("oid") is not None:
                trig = await self._trigger_for(taker, int(f["oid"]))
            t = trades.get(int(f["tid"]))
            maker = None
            if t is not None:
                maker = (t["users"][1] if t["side"] == "B" else t["users"][0]).lower()
            ev = classify_fill(taker, f, trigger=trig, counterparty=maker, source="public+enriched")
            out.append(ev)
            if maker:
                liq_row = liquidated_counterparty_event(f, maker, source="public+enriched")
                if liq_row:
                    out.append(liq_row)
        if self.pcfg.enrich_makers:
            for t in trades.values():
                maker = (t["users"][1] if t["side"] == "B" else t["users"][0]).lower()
                mf = await self.info.user_fills_by_time(maker, ts, ts)
                for f in mf:
                    if int(f["tid"]) == int(t["tid"]) and f["coin"] == t["coin"]:
                        out.append(classify_fill(maker, f, counterparty=taker, source="public+enriched"))
        if out:
            self.stats["enriched_rows"] += len(out)
            self.sink.events(out)
        elif some_trade:
            self.stats["enrich_misses"] += 1
