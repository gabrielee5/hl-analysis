"""Turn raw Hyperliquid fills / trades into NormalizedEvent rows.

Priority (see docs/API_NOTES.md for evidence):
    SPOT > LIQUIDATION > BACKSTOP > ADL > STOP_LOSS/TAKE_PROFIT > OPEN/CLOSE/FLIP > OTHER

Position sizes (open_sz / close_sz) come from `startPosition` and `side`, not
from `dir`: in backstop liquidations HLP's `dir` says "Liquidated … Long" while
HLP is buying, so `dir` is wrong for that side.
"""

from __future__ import annotations

import logging
from typing import Any

from .models import CoinScope, EventType, NormalizedEvent, PosSide, TriggerInfo, TriggerType

log = logging.getLogger(__name__)
_unknown_dirs: set[str] = set()

STOP_ORDER_TYPES = {"Stop Market", "Stop Limit", "Trailing Stop Market", "Trailing Stop Limit"}
TP_ORDER_TYPES = {"Take Profit Market", "Take Profit Limit"}
SPOT_DIRS = {"Buy", "Sell"}
EPS = 1e-12


def coin_scope(coin: str) -> CoinScope:
    if coin.startswith("@") or "/" in coin:
        return CoinScope.SPOT
    if ":" in coin:
        return CoinScope.HIP3
    return CoinScope.MAIN


def trigger_type_of(t: TriggerInfo | None, fill_side: str | None = None) -> TriggerType | None:
    """Stop vs take-profit for the order behind a fill.

    Primary signal is `orderType`: it survives triggering, while `isTrigger`
    and `triggerPx` are reset (API_NOTES §5). Fallback for unknown order types
    with a trigger condition: a sell that fires on "Price below" protects a
    long (stop); on "Price above" it takes profit. Mirror for buys.
    """
    if t is None:
        return None
    ot = t.order_type
    if ot in STOP_ORDER_TYPES or ot.startswith(("Stop", "Trailing Stop")):
        return TriggerType.STOP
    if ot in TP_ORDER_TYPES or ot.startswith("Take Profit"):
        return TriggerType.TAKE_PROFIT
    cond = (t.trigger_condition or "").lower()
    side = t.side or fill_side
    if t.is_position_tpsl and side and ("below" in cond or "above" in cond):
        below = "below" in cond
        if side == "A":
            return TriggerType.STOP if below else TriggerType.TAKE_PROFIT
        return TriggerType.STOP if not below else TriggerType.TAKE_PROFIT
    return None


def trigger_from_order(order: dict[str, Any]) -> TriggerInfo:
    """Build TriggerInfo from an order object (historicalOrders/orderStatus/node/provider)."""
    tpx = float(order.get("triggerPx") or 0) or None
    return TriggerInfo(
        oid=int(order["oid"]),
        order_type=order.get("orderType", ""),
        is_position_tpsl=bool(order.get("isPositionTpsl")),
        reduce_only=bool(order.get("reduceOnly")),
        trigger_px=tpx,
        trigger_condition=order.get("triggerCondition"),
        side=order.get("side"),
    )


def merge_order_rows(rows: list[dict[str, Any]]) -> TriggerInfo | None:
    """One oid can have several historicalOrders rows (open, then filled).

    Keep the order type from any row and the original trigger price from the
    pre-trigger row (isTrigger true).
    """
    if not rows:
        return None
    orders = [r.get("order", r) for r in rows]
    base = trigger_from_order(orders[0])
    pre = next((o for o in orders if o.get("isTrigger")), None)
    if pre is not None:
        p = trigger_from_order(pre)
        base = base.model_copy(update={"trigger_px": p.trigger_px, "trigger_condition": p.trigger_condition})
    return base


def split_position_change(start: float, side: str, sz: float) -> tuple[float, float, PosSide | None, PosSide | None]:
    """Return (open_sz, close_sz, open_pos_side, close_pos_side)."""
    delta = sz if side == "B" else -sz
    if abs(start) > EPS and (start > 0) != (delta > 0):
        close_sz = min(abs(delta), abs(start))
        close_side = PosSide.LONG if start > 0 else PosSide.SHORT
    else:
        close_sz, close_side = 0.0, None
    open_sz = abs(delta) - close_sz
    if open_sz <= EPS:
        open_sz, open_side = 0.0, None
    else:
        open_side = PosSide.LONG if delta > 0 else PosSide.SHORT
    return open_sz, close_sz, open_side, close_side


def _event_type_from_dir(d: str) -> EventType:
    if d in ("Open Long", "Open Short"):
        return EventType.OPEN
    if d in ("Close Long", "Close Short"):
        return EventType.CLOSE
    if d in ("Long > Short", "Short > Long"):
        return EventType.FLIP
    if d in SPOT_DIRS:
        return EventType.SPOT
    if d not in _unknown_dirs:
        _unknown_dirs.add(d)
        log.warning("unknown fill dir %r", d)
    return EventType.OTHER


def classify_fill(
    address: str,
    fill: dict[str, Any],
    trigger: TriggerInfo | None = None,
    counterparty: str | None = None,
    source: str = "unknown",
) -> NormalizedEvent:
    """Classify one side of a fill.

    `trigger` must be the order joined on (address, fill.oid). In backstop
    liquidations both sides share one oid, so never join on oid alone.
    """
    address = address.lower()
    coin = fill["coin"]
    px, sz = float(fill["px"]), float(fill["sz"])
    side = fill["side"]
    d = fill.get("dir")
    start = float(fill["startPosition"]) if fill.get("startPosition") is not None else 0.0
    crossed = bool(fill.get("crossed"))
    liq = fill.get("liquidation") or None
    liq_user = (liq.get("liquidatedUser") or "").lower() if liq else None
    liq_method = liq.get("method") if liq else None

    open_sz, close_sz, open_ps, close_ps = split_position_change(start, side, sz)
    trig_type = trigger_type_of(trigger, side) if trigger and trigger.oid == fill.get("oid") else None
    is_liq_self = bool(liq) and liq_user == address
    is_liq_cp = bool(liq) and not is_liq_self

    scope = coin_scope(coin)
    if scope is CoinScope.SPOT or d in SPOT_DIRS:
        et = EventType.SPOT
    elif is_liq_self:
        et = EventType.LIQUIDATION
    elif is_liq_cp and (liq_method == "backstop" or (d or "").startswith("Liquidated")):
        et = EventType.BACKSTOP
    elif d and "deleverag" in d.lower():
        et = EventType.ADL
    elif trig_type is TriggerType.STOP:
        et = EventType.STOP_LOSS
    elif trig_type is TriggerType.TAKE_PROFIT:
        et = EventType.TAKE_PROFIT
    elif d is None:
        et = EventType.UNCLASSIFIED
    else:
        et = _event_type_from_dir(d)

    # Who caused the trade? Normally the taker. In a backstop the liquidated
    # user is crossed=false and HLP is crossed=true, but the forced flow is
    # the liquidated user's.
    if et is EventType.LIQUIDATION:
        aggressor = True
    elif et is EventType.BACKSTOP or et is EventType.ADL:
        aggressor = False
    else:
        aggressor = crossed

    return NormalizedEvent(
        ts=int(fill["time"]),
        coin=coin,
        px=px,
        sz=sz,
        notional_usd=px * sz,
        side=side,
        is_taker=crossed,
        address=address,
        dir=d,
        start_position=start if fill.get("startPosition") is not None else None,
        closed_pnl=float(fill["closedPnl"]) if fill.get("closedPnl") is not None else None,
        tid=int(fill["tid"]),
        oid=int(fill["oid"]) if fill.get("oid") is not None else None,
        event_type=et,
        liq_method=liq_method,
        trigger_type=trig_type,
        hash=fill.get("hash"),
        is_aggressor=aggressor,
        open_sz=open_sz,
        close_sz=close_sz,
        open_pos_side=open_ps,
        close_pos_side=close_ps,
        liquidated_user=liq_user,
        is_liq_counterparty=is_liq_cp,
        counterparty=counterparty.lower() if counterparty else None,
        mark_px=float(liq["markPx"]) if liq and liq.get("markPx") else None,
        trigger_px=trigger.trigger_px if trig_type else None,
        order_type=trigger.order_type if trigger else None,
        enriched=True,
        source=source,
    )


def classify_public_trade(trade: dict[str, Any], source: str = "public") -> list[NormalizedEvent]:
    """Two UNCLASSIFIED rows (taker, maker) from a public WS trade.

    Public trades have no dir/startPosition/liquidation, so nothing beyond
    taker/maker can be inferred. Note: an HLP liquidator account on one side
    is NOT proof of a liquidation (it mostly unwinds absorbed positions with
    ordinary fills); use it only to prioritise enrichment.
    """
    buyer, seller = (u.lower() for u in trade["users"])
    taker_side = trade["side"]
    px, sz = float(trade["px"]), float(trade["sz"])
    return [
        NormalizedEvent(
            ts=int(trade["time"]),
            coin=trade["coin"],
            px=px,
            sz=sz,
            notional_usd=px * sz,
            side=side,
            is_taker=side == taker_side,
            address=addr,
            dir=None,
            start_position=None,
            closed_pnl=None,
            tid=int(trade["tid"]),
            oid=None,
            event_type=EventType.UNCLASSIFIED,
            hash=trade.get("hash"),
            is_aggressor=side == taker_side,
            counterparty=other,
            enriched=False,
            source=source,
        )
        for addr, side, other in ((buyer, "B", seller), (seller, "A", buyer))
    ]


def taker_address(trade: dict[str, Any]) -> str:
    """users = [buyer, seller]; the taker is users[0] on side B, users[1] on side A."""
    return trade["users"][0] if trade["side"] == "B" else trade["users"][1]


def liquidated_counterparty_event(fill: dict[str, Any], counterparty: str, source: str = "public") -> NormalizedEvent | None:
    """Build the liquidated side's row from the *other* side's fill.

    In a backstop, PublicSource enriches the taker (HLP), but the forced flow is
    the maker's. Both fills carry the same liquidation object, so when
    liquidatedUser == counterparty we can emit the liquidated row without
    another API call. Position size before the fill is unknown; a liquidation
    only reduces, so the whole size counts as closing.
    """
    liq = fill.get("liquidation") or {}
    cp = counterparty.lower()
    if (liq.get("liquidatedUser") or "").lower() != cp:
        return None
    side = "A" if fill["side"] == "B" else "B"
    px, sz = float(fill["px"]), float(fill["sz"])
    return NormalizedEvent(
        ts=int(fill["time"]),
        coin=fill["coin"],
        px=px,
        sz=sz,
        notional_usd=px * sz,
        side=side,
        is_taker=not bool(fill.get("crossed")),
        address=cp,
        dir=fill.get("dir") if (fill.get("dir") or "").startswith("Liquidated") else None,
        start_position=None,
        closed_pnl=None,
        tid=int(fill["tid"]),
        oid=None,
        event_type=EventType.LIQUIDATION,
        liq_method=liq.get("method"),
        hash=fill.get("hash"),
        is_aggressor=True,
        close_sz=sz,
        close_pos_side=PosSide.LONG if side == "A" else PosSide.SHORT,
        liquidated_user=cp,
        mark_px=float(liq["markPx"]) if liq.get("markPx") else None,
        enriched=True,
        source=source,
    )
