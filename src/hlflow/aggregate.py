"""Bucket aggregation. Pure functions: events + market context -> FlowBucket.

Volumes are USD notional. "Taker" volume means aggressor volume: the side that
caused the trade (in a backstop that is the liquidated user, not HLP).

Taker keys, by the position they act on:
    open_long / open_short       new positions (buy opens long, sell opens short)
    close_long / close_short     voluntary closes (sell closes long, buy closes short)
    liq_long / liq_short         liquidations (long liq = forced sell)
    stop_long / stop_short       triggered stops (stop on a long = forced sell)
    tp_long / tp_short           triggered take-profits
    unclassified_buy / _sell     public trades not enriched
    other_buy / other_sell       ADL, unknown dirs
Flips are split: the closing part goes to close_*, the rest to open_*.
Stops/TPs/liqs are reduce-only in practice; their side decides long/short.
Maker (passive) volume uses the same keys with an "m_" prefix, plus
m_backstop (HLP absorbing) and m_adl.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any

from .models import AssetCtx, EventType, NormalizedEvent, PosSide

TAKER_KEYS = [
    "open_long", "open_short", "close_long", "close_short", "liq_long", "liq_short",
    "stop_long", "stop_short", "tp_long", "tp_short", "unclassified_buy", "unclassified_sell",
    "other_buy", "other_sell",
]
MAKER_KEYS = ["m_" + k for k in TAKER_KEYS] + ["m_backstop", "m_adl"]


@dataclass
class FlowBucket:
    coin: str
    interval: str
    start_ms: int
    # price from trades
    px_open: float | None = None
    px_high: float | None = None
    px_low: float | None = None
    px_close: float | None = None
    n_trades: int = 0
    # taker / maker volumes
    vol: dict[str, float] = field(default_factory=lambda: dict.fromkeys(TAKER_KEYS + MAKER_KEYS, 0.0))
    aggr_buy_usd: float = 0.0
    aggr_sell_usd: float = 0.0
    enriched_aggr_usd: float = 0.0
    n_liq_long: int = 0
    n_liq_short: int = 0
    n_liq_backstop: int = 0
    n_stops: int = 0
    max_liq_usd: float = 0.0
    # market context
    oi_open: float | None = None  # coin units
    oi_close: float | None = None
    oi_usd_close: float | None = None
    funding: float | None = None
    premium_sum: float = 0.0
    premium_n: int = 0
    mark_close: float | None = None
    oracle_close: float | None = None

    # -- derived ---------------------------------------------------------------
    @property
    def aggr_usd(self) -> float:
        return self.aggr_buy_usd + self.aggr_sell_usd

    @property
    def forced_buy_usd(self) -> float:
        return self.vol["liq_short"] + self.vol["stop_short"]

    @property
    def forced_sell_usd(self) -> float:
        return self.vol["liq_long"] + self.vol["stop_long"]

    @property
    def cvd_delta(self) -> float:
        return self.aggr_buy_usd - self.aggr_sell_usd

    @property
    def organic_cvd_delta(self) -> float:
        """Net taker flow without liquidations and stops."""
        return self.cvd_delta - (self.forced_buy_usd - self.forced_sell_usd)

    @property
    def coverage(self) -> float:
        return self.enriched_aggr_usd / self.aggr_usd if self.aggr_usd > 0 else 0.0

    @property
    def ret(self) -> float | None:
        if self.px_open and self.px_close:
            return self.px_close / self.px_open - 1
        return None

    @property
    def d_oi(self) -> float | None:
        if self.oi_open is not None and self.oi_close is not None:
            return self.oi_close - self.oi_open
        return None

    @property
    def d_oi_pct(self) -> float | None:
        if self.oi_open and self.oi_close is not None:
            return self.oi_close / self.oi_open - 1
        return None

    @property
    def premium(self) -> float | None:
        return self.premium_sum / self.premium_n if self.premium_n else None

    def to_metrics(self) -> dict[str, Any]:
        d = asdict(self)
        vol = d.pop("vol")
        d.update(vol)
        for p in ("aggr_usd", "forced_buy_usd", "forced_sell_usd", "cvd_delta", "organic_cvd_delta",
                  "coverage", "ret", "d_oi", "d_oi_pct", "premium"):
            d[p] = getattr(self, p)
        return d

    @staticmethod
    def from_metrics(m: dict[str, Any]) -> FlowBucket:
        names = {f.name for f in fields(FlowBucket)} - {"vol"}
        b = FlowBucket(**{k: m[k] for k in names if k in m})
        for k in TAKER_KEYS + MAKER_KEYS:
            b.vol[k] = m.get(k, 0.0)
        return b


def _split_usd(e: NormalizedEvent) -> tuple[float, float]:
    """(open_usd, close_usd) of an event, by size fraction."""
    tot = e.open_sz + e.close_sz
    if tot <= 0:
        return 0.0, 0.0
    return e.notional_usd * e.open_sz / tot, e.notional_usd * e.close_sz / tot


def add_event(b: FlowBucket, e: NormalizedEvent) -> None:
    px = e.px
    if e.is_aggressor:
        # price/trade count from exactly one row per trade: the aggressor row
        if b.px_open is None:
            b.px_open = px
        b.px_close = px
        b.px_high = px if b.px_high is None else max(b.px_high, px)
        b.px_low = px if b.px_low is None else min(b.px_low, px)
        b.n_trades += 1

    buy = e.side == "B"
    et = EventType(e.event_type)
    p = "" if e.is_aggressor else "m_"
    usd = e.notional_usd
    v = b.vol

    if e.is_aggressor:
        if buy:
            b.aggr_buy_usd += usd
        else:
            b.aggr_sell_usd += usd
        if e.enriched:
            b.enriched_aggr_usd += usd

    if et is EventType.LIQUIDATION:
        v[p + ("liq_short" if buy else "liq_long")] += usd
        if buy:
            b.n_liq_short += 1
        else:
            b.n_liq_long += 1
        if e.liq_method == "backstop":
            b.n_liq_backstop += 1
        b.max_liq_usd = max(b.max_liq_usd, usd)
    elif et is EventType.BACKSTOP:
        v["m_backstop"] += usd
    elif et is EventType.ADL:
        v["m_adl"] += usd  # ADL counterparties are never the aggressor
    elif et is EventType.STOP_LOSS:
        v[p + ("stop_short" if buy else "stop_long")] += usd
        if e.is_aggressor:
            b.n_stops += 1
    elif et is EventType.TAKE_PROFIT:
        v[p + ("tp_short" if buy else "tp_long")] += usd
    elif et in (EventType.OPEN, EventType.CLOSE, EventType.FLIP):
        o_usd, c_usd = _split_usd(e)
        if o_usd:
            v[p + ("open_long" if PosSide(e.open_pos_side) is PosSide.LONG else "open_short")] += o_usd
        if c_usd:
            v[p + ("close_long" if PosSide(e.close_pos_side) is PosSide.LONG else "close_short")] += c_usd
    elif et is EventType.UNCLASSIFIED:
        v[p + ("unclassified_buy" if buy else "unclassified_sell")] += usd
    elif et is EventType.SPOT:
        pass
    else:
        v[p + ("other_buy" if buy else "other_sell")] += usd


def apply_ctx(b: FlowBucket, first: AssetCtx | None, last: AssetCtx | None, premiums: list[float]) -> None:
    if first is not None:
        b.oi_open = first.open_interest
    if last is not None:
        b.oi_close = last.open_interest
        b.oi_usd_close = last.oi_usd
        b.funding = last.funding
        b.mark_close = last.mark_px
        b.oracle_close = last.oracle_px
    elif first is not None:
        b.oi_close = first.open_interest
        b.oi_usd_close = first.oi_usd
        b.funding = first.funding
    b.premium_sum = sum(premiums)
    b.premium_n = len(premiums)


def build_bucket(coin: str, interval: str, start_ms: int, events: list[NormalizedEvent],
                 ctx_first: AssetCtx | None = None, ctx_last: AssetCtx | None = None,
                 premiums: list[float] | None = None) -> FlowBucket:
    b = FlowBucket(coin=coin, interval=interval, start_ms=start_ms)
    for e in sorted(events, key=lambda x: x.ts):
        add_event(b, e)
    apply_ctx(b, ctx_first, ctx_last, premiums or [])
    return b


def combine(buckets: list[FlowBucket], interval: str, start_ms: int) -> FlowBucket:
    """Merge consecutive buckets (e.g. five 1m buckets into one 5m bucket)."""
    bs = sorted(buckets, key=lambda x: x.start_ms)
    out = FlowBucket(coin=bs[0].coin if bs else "", interval=interval, start_ms=start_ms)
    for b in bs:
        if b.px_open is not None and out.px_open is None:
            out.px_open = b.px_open
        if b.px_close is not None:
            out.px_close = b.px_close
        if b.px_high is not None:
            out.px_high = b.px_high if out.px_high is None else max(out.px_high, b.px_high)
        if b.px_low is not None:
            out.px_low = b.px_low if out.px_low is None else min(out.px_low, b.px_low)
        out.n_trades += b.n_trades
        for k in out.vol:
            out.vol[k] += b.vol.get(k, 0.0)
        for k in ("aggr_buy_usd", "aggr_sell_usd", "enriched_aggr_usd", "premium_sum"):
            setattr(out, k, getattr(out, k) + getattr(b, k))
        for k in ("n_liq_long", "n_liq_short", "n_liq_backstop", "n_stops", "premium_n"):
            setattr(out, k, getattr(out, k) + getattr(b, k))
        out.max_liq_usd = max(out.max_liq_usd, b.max_liq_usd)
        if b.oi_open is not None and out.oi_open is None:
            out.oi_open = b.oi_open
        for k in ("oi_close", "oi_usd_close", "funding", "mark_close", "oracle_close"):
            if getattr(b, k) is not None:
                setattr(out, k, getattr(b, k))
    return out
