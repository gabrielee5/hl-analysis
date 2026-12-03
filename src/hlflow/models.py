"""Normalized event model. Every DataSource adapter emits NormalizedEvent rows.

One fill = one row per side (taker and maker). See docs/API_NOTES.md for the
raw payloads behind each field.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class EventType(StrEnum):
    LIQUIDATION = "LIQUIDATION"  # this side is liquidation.liquidatedUser
    BACKSTOP = "BACKSTOP"  # HLP/liquidator absorbing a backstop liquidation
    ADL = "ADL"  # auto-deleveraged counterparty (dir string unconfirmed)
    STOP_LOSS = "STOP_LOSS"  # fill of a Stop*/Trailing Stop* trigger order
    TAKE_PROFIT = "TAKE_PROFIT"  # fill of a Take Profit* trigger order
    OPEN = "OPEN"
    CLOSE = "CLOSE"
    FLIP = "FLIP"  # one fill closes a position and opens the opposite one
    SPOT = "SPOT"
    UNCLASSIFIED = "UNCLASSIFIED"  # public trade, not enriched (no dir)
    OTHER = "OTHER"  # e.g. "Net Child Vaults", unknown dir


class TriggerType(StrEnum):
    STOP = "STOP"
    TAKE_PROFIT = "TAKE_PROFIT"


class PosSide(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"


class CoinScope(StrEnum):
    MAIN = "main"  # main-dex perps: BTC, ETH, ...
    HIP3 = "hip3"  # builder-deployed dex perps: "xyz:XYZ100"
    SPOT = "spot"  # "@107", "PURR/USDC"


class TriggerInfo(BaseModel):
    """What we know about the order behind a fill, joined on (address, oid)."""

    model_config = ConfigDict(frozen=True)

    oid: int
    order_type: str  # "Stop Market", "Take Profit Limit", ...
    is_position_tpsl: bool = False
    reduce_only: bool = False
    trigger_px: float | None = None  # only known from the pre-trigger "open" row
    trigger_condition: str | None = None
    side: str | None = None  # order side "B"/"A"


class NormalizedEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    # --- spec fields ---
    ts: int  # ms since epoch, UTC
    coin: str
    px: float
    sz: float
    notional_usd: float  # px * sz (quote is USDC on the main dex)
    side: str  # this address's side: "B" buy / "A" sell
    is_taker: bool  # raw `crossed`; for public trades, derived from trade side
    address: str
    dir: str | None
    start_position: float | None
    closed_pnl: float | None
    tid: int
    oid: int | None
    event_type: EventType
    liq_method: str | None = None  # "market" | "backstop" when a liquidation is involved
    trigger_type: TriggerType | None = None

    # --- extra fields the aggregator needs ---
    hash: str | None = None
    is_aggressor: bool  # the side that caused the trade (liquidated user in a backstop)
    open_sz: float = 0.0  # part of sz that opened/grew a position
    close_sz: float = 0.0  # part of sz that reduced a position
    open_pos_side: PosSide | None = None  # side of the position being opened
    close_pos_side: PosSide | None = None  # side of the position being closed
    liquidated_user: str | None = None
    is_liq_counterparty: bool = False  # other side of a liquidation fill
    counterparty: str | None = None  # other address, when known
    mark_px: float | None = None  # from liquidation.markPx
    trigger_px: float | None = None
    order_type: str | None = None
    enriched: bool = True  # False = public trade without dir/liquidation info
    source: str = "unknown"

    @property
    def signed_sz(self) -> float:
        return self.sz if self.side == "B" else -self.sz

    @property
    def dedup_key(self) -> tuple[str, int, str]:
        return (self.coin, self.tid, self.address)


class AssetCtx(BaseModel):
    """One activeAssetCtx sample. open_interest is in coin units."""

    model_config = ConfigDict(frozen=True)

    ts: int
    coin: str
    open_interest: float
    oi_usd: float
    funding: float
    mark_px: float
    oracle_px: float
    mid_px: float | None = None
    premium: float | None = None  # as reported by the API

    @staticmethod
    def from_ws(ts: int, coin: str, ctx: dict) -> AssetCtx:
        mark = float(ctx["markPx"])
        oi = float(ctx["openInterest"])
        return AssetCtx(
            ts=ts,
            coin=coin,
            open_interest=oi,
            oi_usd=oi * mark,
            funding=float(ctx["funding"]),
            mark_px=mark,
            oracle_px=float(ctx["oraclePx"]),
            mid_px=float(ctx["midPx"]) if ctx.get("midPx") else None,
            premium=float(ctx["premium"]) if ctx.get("premium") is not None else None,
        )


class Candle(BaseModel):
    model_config = ConfigDict(frozen=True)

    coin: str
    interval: str
    t: int  # open time ms
    o: float
    h: float
    l: float
    c: float
    v: float
    n: int

    @staticmethod
    def from_api(d: dict) -> Candle:
        return Candle(
            coin=d["s"], interval=d["i"], t=int(d["t"]), o=float(d["o"]), h=float(d["h"]),
            l=float(d["l"]), c=float(d["c"]), v=float(d["v"]), n=int(d["n"]),
        )


class FundingPoint(BaseModel):
    model_config = ConfigDict(frozen=True)

    ts: int
    coin: str
    funding: float
    premium: float | None = None


class Gap(BaseModel):
    """A period where the source was not receiving data."""

    model_config = ConfigDict(frozen=True)

    source: str
    start_ms: int
    end_ms: int
    reason: str
    backfilled: str = ""  # what could be backfilled, e.g. "candles"
