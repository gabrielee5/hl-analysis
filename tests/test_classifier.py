"""Classifier tests. Real-world cases come from tests/fixtures/classifier_cases.json,
which was extracted from live mainnet responses (see docs/API_NOTES.md)."""

import json
from pathlib import Path

import pytest

from hlflow.classify import (
    classify_fill,
    classify_public_trade,
    coin_scope,
    merge_order_rows,
    split_position_change,
    taker_address,
    trigger_from_order,
    trigger_type_of,
)
from hlflow.models import CoinScope, EventType, PosSide, TriggerInfo, TriggerType

CASES = json.loads((Path(__file__).parent / "fixtures" / "classifier_cases.json").read_text())


def pair(name):
    addr, fill = CASES[name]
    return addr, fill


# --- plain open / close / flip -------------------------------------------------


def test_open_long_taker():
    ev = classify_fill(*pair("open_long"))
    assert ev.event_type is EventType.OPEN
    assert ev.is_taker and ev.is_aggressor
    assert ev.open_pos_side is PosSide.LONG and ev.close_sz == 0
    assert ev.open_sz == pytest.approx(ev.sz)
    assert ev.notional_usd == pytest.approx(ev.px * ev.sz)


def test_open_short_maker_is_passive():
    ev = classify_fill(*pair("open_short_maker"))
    assert ev.event_type is EventType.OPEN
    assert not ev.is_taker and not ev.is_aggressor
    assert ev.open_pos_side is PosSide.SHORT


def test_partial_close_long():
    addr, fill = pair("partial_close_long")
    ev = classify_fill(addr, fill)
    assert ev.event_type is EventType.CLOSE
    assert ev.close_pos_side is PosSide.LONG
    assert ev.close_sz == pytest.approx(float(fill["sz"]))
    assert ev.close_sz < ev.start_position  # position remains open
    assert ev.open_sz == 0


def test_full_close_short():
    ev = classify_fill(*pair("full_close_short"))
    assert ev.event_type is EventType.CLOSE
    assert ev.close_pos_side is PosSide.SHORT
    assert ev.close_sz == pytest.approx(-ev.start_position)
    assert ev.open_sz == 0


@pytest.mark.parametrize(
    "name,closed,opened", [("flip_long_to_short", PosSide.LONG, PosSide.SHORT), ("flip_short_to_long", PosSide.SHORT, PosSide.LONG)]
)
def test_flip_splits_into_close_and_open(name, closed, opened):
    ev = classify_fill(*pair(name))
    assert ev.event_type is EventType.FLIP
    assert ev.close_pos_side is closed and ev.open_pos_side is opened
    assert ev.close_sz == pytest.approx(abs(ev.start_position))
    assert ev.open_sz + ev.close_sz == pytest.approx(ev.sz)
    assert ev.open_sz > 0


def test_split_position_change_math():
    assert split_position_change(0.0, "B", 2.0) == (2.0, 0.0, PosSide.LONG, None)
    assert split_position_change(5.0, "A", 2.0) == (0.0, 2.0, None, PosSide.LONG)
    assert split_position_change(1.0, "A", 3.0) == (2.0, 1.0, PosSide.SHORT, PosSide.LONG)
    assert split_position_change(-1.0, "B", 1.0) == (0.0, 1.0, None, PosSide.SHORT)
    assert split_position_change(-1.0, "A", 1.0) == (1.0, 0.0, PosSide.SHORT, None)


def test_spot_fill():
    ev = classify_fill(*pair("spot_buy"))
    assert ev.event_type is EventType.SPOT


# --- liquidations ---------------------------------------------------------------


def test_backstop_liquidated_user_is_forced_aggressor():
    addr, fill = pair("backstop_liquidated_side")
    ev = classify_fill(addr, fill, counterparty=CASES["backstop_liquidator_side"][0])
    assert ev.event_type is EventType.LIQUIDATION
    assert ev.liq_method == "backstop"
    assert ev.is_taker is False  # raw crossed=false in a backstop
    assert ev.is_aggressor is True  # but the forced flow is theirs
    assert ev.close_pos_side is PosSide.LONG and ev.side == "A"
    assert ev.counterparty == CASES["backstop_liquidator_side"][0]
    assert ev.mark_px == float(fill["liquidation"]["markPx"])


def test_backstop_hlp_side_is_backstop_not_liquidation():
    addr, fill = pair("backstop_liquidator_side")
    assert fill["dir"].startswith("Liquidated")  # dir is misleading for HLP
    ev = classify_fill(addr, fill)
    assert ev.event_type is EventType.BACKSTOP
    assert ev.is_liq_counterparty
    assert ev.is_taker is True and ev.is_aggressor is False
    # HLP is buying into its existing long: an open, from startPosition/side.
    assert ev.open_pos_side is PosSide.LONG and ev.close_sz == 0


def test_market_liquidated_user():
    addr, fill = pair("market_liq_liquidated_side")
    assert fill["dir"] == "Close Long"  # market liqs keep a normal dir
    ev = classify_fill(addr, fill)
    assert ev.event_type is EventType.LIQUIDATION
    assert ev.liq_method == "market"
    assert ev.is_taker and ev.is_aggressor
    assert ev.close_pos_side is PosSide.LONG


def test_market_liq_counterparty_keeps_its_own_type():
    addr, fill = pair("market_liq_counterparty_side")
    ev = classify_fill(addr, fill)
    assert ev.event_type is EventType.OPEN  # passive MM opening a long
    assert ev.is_liq_counterparty and ev.liq_method == "market"
    assert ev.liquidated_user == fill["liquidation"]["liquidatedUser"].lower()
    assert not ev.is_aggressor


def test_liquidation_beats_trigger():
    addr, fill = pair("market_liq_liquidated_side")
    trig = TriggerInfo(oid=fill["oid"], order_type="Stop Market")
    assert classify_fill(addr, fill, trigger=trig).event_type is EventType.LIQUIDATION


def test_address_case_insensitive_liquidation_match():
    addr, fill = pair("market_liq_liquidated_side")
    assert classify_fill(addr.upper().replace("0X", "0x"), fill).event_type is EventType.LIQUIDATION


# --- trigger orders: oid join ----------------------------------------------------


def test_stop_fill_joins_on_oid_with_trigger_px_from_open_row():
    c = CASES["stop_market_fill"]
    trig = merge_order_rows(c["orders"])
    ev = classify_fill(c["user"], c["fill"], trigger=trig)
    assert ev.event_type is EventType.STOP_LOSS
    assert ev.trigger_type is TriggerType.STOP
    assert ev.order_type == "Stop Market"
    assert ev.trigger_px and ev.trigger_px > 0
    assert ev.is_taker


def test_take_profit_fill():
    c = CASES["take_profit_fill"]
    ev = classify_fill(c["user"], c["fill"], trigger=merge_order_rows(c["orders"]))
    assert ev.event_type is EventType.TAKE_PROFIT
    assert ev.trigger_type is TriggerType.TAKE_PROFIT


def test_order_status_after_fill_still_identifies_stop():
    """After triggering: isTrigger=false, triggerPx=0, triggerCondition='Triggered'."""
    o = CASES["stop_market_orderStatus_after_fill"]["orderStatus"]["order"]["order"]
    assert o["isTrigger"] is False and o["triggerCondition"] == "Triggered"
    t = trigger_from_order(o)
    assert trigger_type_of(t) is TriggerType.STOP
    assert t.trigger_px is None


def test_trigger_with_other_oid_is_ignored():
    addr, fill = pair("open_long")
    trig = TriggerInfo(oid=fill["oid"] + 1, order_type="Stop Market")
    assert classify_fill(addr, fill, trigger=trig).event_type is EventType.OPEN


def test_plain_limit_order_join_is_not_a_trigger():
    addr, fill = pair("open_long")
    trig = TriggerInfo(oid=fill["oid"], order_type="Limit")
    ev = classify_fill(addr, fill, trigger=trig)
    assert ev.event_type is EventType.OPEN and ev.trigger_type is None


@pytest.mark.parametrize(
    "otype,expected",
    [
        ("Stop Market", TriggerType.STOP),
        ("Stop Limit", TriggerType.STOP),
        ("Trailing Stop Market", TriggerType.STOP),
        ("Take Profit Market", TriggerType.TAKE_PROFIT),
        ("Take Profit Limit", TriggerType.TAKE_PROFIT),
        ("Market", None),
        ("Limit", None),
    ],
)
def test_trigger_type_by_order_type(otype, expected):
    assert trigger_type_of(TriggerInfo(oid=1, order_type=otype)) is expected


@pytest.mark.parametrize(
    "side,cond,expected",
    [
        ("A", "Price below 100", TriggerType.STOP),  # protects a long
        ("A", "Price above 100", TriggerType.TAKE_PROFIT),
        ("B", "Price above 100", TriggerType.STOP),  # protects a short
        ("B", "Price below 100", TriggerType.TAKE_PROFIT),
    ],
)
def test_trigger_fallback_on_position_tpsl_condition(side, cond, expected):
    t = TriggerInfo(oid=1, order_type="Unknown Kind", is_position_tpsl=True, trigger_condition=cond, side=side)
    assert trigger_type_of(t) is expected


# --- other dirs, scope, ADL -------------------------------------------------------


def _synthetic(dir_, **kw):
    f = {
        "coin": "BTC", "px": "100", "sz": "1", "side": "A", "time": 1, "startPosition": "-2",
        "dir": dir_, "closedPnl": "0", "hash": "0x0", "oid": 7, "crossed": False, "fee": "0", "tid": 9,
    }
    f.update(kw)
    return f


def test_adl_dir_matched_defensively():
    ev = classify_fill("0xabc", _synthetic("Auto-Deleveraging"))
    assert ev.event_type is EventType.ADL and not ev.is_aggressor


def test_unknown_dir_is_other():
    assert classify_fill("0xabc", _synthetic("Net Child Vaults")).event_type is EventType.OTHER


@pytest.mark.parametrize(
    "coin,scope", [("BTC", CoinScope.MAIN), ("kPEPE", CoinScope.MAIN), ("xyz:XYZ100", CoinScope.HIP3), ("@107", CoinScope.SPOT), ("PURR/USDC", CoinScope.SPOT)]
)
def test_coin_scope(coin, scope):
    assert coin_scope(coin) is scope


# --- public trades -------------------------------------------------------------


def test_public_trade_taker_rule_matches_real_fills():
    c = CASES["public_trade_with_both_fills"]
    t = c["trade"]
    rows = classify_public_trade(t)
    taker = next(r for r in rows if r.is_taker)
    maker = next(r for r in rows if not r.is_taker)
    assert taker.address == taker_address(t).lower()
    assert c["taker_fill"]["crossed"] is True and c["maker_fill"]["crossed"] is False
    assert taker.side == t["side"] and c["taker_fill"]["side"] == t["side"]
    assert maker.side == c["maker_fill"]["side"]
    assert all(r.event_type is EventType.UNCLASSIFIED and not r.enriched for r in rows)
    assert taker.counterparty == maker.address


def test_public_trade_and_enriched_fill_share_dedup_key():
    c = CASES["public_trade_with_both_fills"]
    t = c["trade"]
    taker_pub = next(r for r in classify_public_trade(t) if r.is_taker)
    taker_full = classify_fill(taker_address(t), c["taker_fill"])
    assert taker_pub.dedup_key == taker_full.dedup_key
