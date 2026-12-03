"""Bucket aggregator, regime rules, storage precedence, offline replay."""

import asyncio
from pathlib import Path

import pytest

from hlflow.aggregate import FlowBucket, build_bucket, combine
from hlflow.config import Config, RegimeCfg
from hlflow.models import AssetCtx, EventType, NormalizedEvent, PosSide
from hlflow.regime import label, near_round_number, round_step
from hlflow.storage import Storage

ROOT = Path(__file__).resolve().parents[1]
T0 = 1_796_304_300_000


def ev(side, usd, et=EventType.OPEN, aggressor=True, px=100.0, ts=T0, tid=None, addr="0xa", enriched=True,
       open_side=None, close_side=None, open_frac=1.0, liq_method=None):
    sz = usd / px
    if et in (EventType.OPEN, EventType.CLOSE, EventType.FLIP):
        default_open = PosSide.LONG if side == "B" else PosSide.SHORT
        default_close = PosSide.SHORT if side == "B" else PosSide.LONG
        if et is EventType.OPEN:
            open_sz, close_sz = sz, 0.0
        elif et is EventType.CLOSE:
            open_sz, close_sz = 0.0, sz
        else:
            open_sz, close_sz = sz * open_frac, sz * (1 - open_frac)
        os_ = open_side or (default_open if open_sz else None)
        cs_ = close_side or (default_close if close_sz else None)
    else:
        open_sz = close_sz = 0.0
        os_ = cs_ = None
    ev.n = getattr(ev, "n", 0) + 1
    return NormalizedEvent(
        ts=ts, coin="BTC", px=px, sz=sz, notional_usd=usd, side=side, is_taker=aggressor, address=addr,
        dir=None, start_position=None, closed_pnl=None, tid=tid or ev.n, oid=None, event_type=et,
        is_aggressor=aggressor, open_sz=open_sz, close_sz=close_sz, open_pos_side=os_, close_pos_side=cs_,
        enriched=enriched, liq_method=liq_method,
    )


def ctx(oi, ts=T0, mark=100.0, oracle=100.0):
    return AssetCtx(ts=ts, coin="BTC", open_interest=oi, oi_usd=oi * mark, funding=0.0001, mark_px=mark, oracle_px=oracle)


# --- aggregator ----------------------------------------------------------------------


def test_taker_and_maker_split_by_type_and_direction():
    evs = [
        ev("B", 1000, EventType.OPEN),
        ev("A", 400, EventType.OPEN, aggressor=False),  # maker opening short
        ev("A", 300, EventType.CLOSE),  # taker closing long
        ev("A", 200, EventType.LIQUIDATION, liq_method="market"),  # long liquidated
        ev("B", 150, EventType.LIQUIDATION, liq_method="backstop"),  # short liquidated
        ev("B", 150, EventType.BACKSTOP, aggressor=False),  # HLP absorbing
        ev("A", 100, EventType.STOP_LOSS),  # stop on a long
        ev("B", 80, EventType.TAKE_PROFIT),  # TP on a short
        ev("B", 50, EventType.UNCLASSIFIED, enriched=False),
    ]
    b = build_bucket("BTC", "1m", T0, evs)
    v = b.vol
    assert v["open_long"] == 1000 and v["m_open_short"] == 400
    assert v["close_long"] == 300
    assert v["liq_long"] == 200 and v["liq_short"] == 150
    assert v["m_backstop"] == 150
    assert v["stop_long"] == 100 and v["tp_short"] == 80
    assert v["unclassified_buy"] == 50
    assert b.aggr_buy_usd == 1000 + 150 + 80 + 50
    assert b.aggr_sell_usd == 300 + 200 + 100
    assert b.forced_buy_usd == 150 and b.forced_sell_usd == 300
    assert b.cvd_delta == pytest.approx(1280 - 600)
    assert b.organic_cvd_delta == pytest.approx((1280 - 150) - (600 - 300))
    assert b.coverage == pytest.approx((1880 - 50) / 1880)
    assert b.n_liq_long == 1 and b.n_liq_short == 1 and b.n_liq_backstop == 1 and b.n_stops == 1


def test_flip_split_into_close_and_open():
    b = build_bucket("BTC", "1m", T0, [ev("A", 1000, EventType.FLIP, open_frac=0.25)])
    assert b.vol["close_long"] == pytest.approx(750)
    assert b.vol["open_short"] == pytest.approx(250)


def test_price_counts_one_row_per_trade():
    evs = [ev("B", 100, px=100, ts=T0, tid=1), ev("A", 100, aggressor=False, px=100, ts=T0, tid=1, addr="0xb"),
           ev("A", 100, px=99, ts=T0 + 1, tid=2), ev("B", 100, px=101, ts=T0 + 2, tid=3)]
    b = build_bucket("BTC", "1m", T0, evs)
    assert (b.px_open, b.px_high, b.px_low, b.px_close, b.n_trades) == (100, 101, 99, 101, 3)


def test_oi_from_ctx():
    b = build_bucket("BTC", "1m", T0, [], ctx(1000), ctx(960, ts=T0 + 59_000), [0.001, 0.003])
    assert b.d_oi == -40 and b.d_oi_pct == pytest.approx(-0.04)
    assert b.premium == pytest.approx(0.002)


def test_combine_is_additive():
    b1 = build_bucket("BTC", "1m", T0, [ev("B", 100, px=100)], ctx(1000), ctx(1010))
    b2 = build_bucket("BTC", "1m", T0 + 60_000, [ev("A", 50, EventType.LIQUIDATION, px=98, ts=T0 + 60_000)], ctx(1010), ctx(990))
    c = combine([b2, b1], "5m", T0)
    assert c.vol["open_long"] == 100 and c.vol["liq_long"] == 50
    assert c.oi_open == 1000 and c.oi_close == 990
    assert c.px_open == 100 and c.px_close == 98 and c.px_low == 98
    assert c.n_liq_long == 1


def test_metrics_roundtrip():
    b = build_bucket("BTC", "1m", T0, [ev("B", 100), ev("A", 30, EventType.STOP_LOSS)], ctx(10), ctx(11))
    b2 = FlowBucket.from_metrics(b.to_metrics())
    assert b2.vol == b.vol and b2.oi_close == 11 and b2.aggr_usd == b.aggr_usd


# --- regime rules ------------------------------------------------------------------------

CFG = RegimeCfg(quiet_min_aggr_usd=1000, stop_run_min_usd=100)


def bucket(evs, oi0, oi1, px0=100.0, px1=101.0):
    # first event sets the open price, last sets the close
    evs = [ev("B", 1, EventType.UNCLASSIFIED, px=px0, ts=T0, enriched=False), *evs,
           ev("B", 1, EventType.UNCLASSIFIED, px=px1, ts=T0 + 59_000, enriched=False)]
    return build_bucket("BTC", "1m", T0, evs, ctx(oi0), ctx(oi1, ts=T0 + 59_000))


def test_short_squeeze():
    b = bucket([ev("B", 4000, EventType.LIQUIDATION, ts=T0 + 1), ev("B", 2000, EventType.STOP_LOSS, ts=T0 + 2),
                ev("B", 4000, EventType.CLOSE, ts=T0 + 3)], 1000, 960, 100, 102)
    lab, r = label(b, [], CFG)
    assert lab == "SHORT_SQUEEZE"
    assert r["forced_share"] == pytest.approx(0.6, abs=0.01)
    assert "short squeeze" in r["text"] and "OI −4.0%" in r["text"]


def test_long_cascade():
    b = bucket([ev("A", 5000, EventType.LIQUIDATION, ts=T0 + 1), ev("A", 1000, EventType.OPEN, ts=T0 + 2)], 1000, 950, 100, 97)
    assert label(b, [], CFG)[0] == "LONG_CASCADE"


def test_new_longs():
    b = bucket([ev("B", 8000, EventType.OPEN, ts=T0 + 1), ev("B", 1000, EventType.CLOSE, ts=T0 + 2)], 1000, 1030, 100, 101)
    lab, r = label(b, [], CFG)
    assert lab == "NEW_LONGS" and r["open_share"] > 0.8


def test_new_shorts():
    b = bucket([ev("A", 8000, EventType.OPEN, ts=T0 + 1)], 1000, 1030, 100, 99)
    assert label(b, [], CFG)[0] == "NEW_SHORTS"


def test_price_up_with_oi_up_but_forced_is_not_new_longs():
    b = bucket([ev("B", 5000, EventType.OPEN, ts=T0 + 1), ev("B", 3000, EventType.LIQUIDATION, ts=T0 + 2)], 1000, 1030, 100, 101)
    assert label(b, [], CFG)[0] == "MIXED"


def test_stop_run_at_swing_high():
    hist = [build_bucket("BTC", "1m", T0 - 60_000 * i, [ev("B", 10, EventType.OPEN, px=100.4, ts=T0 - 60_000 * i)]) for i in range(1, 6)]
    b = bucket([ev("B", 3000, EventType.STOP_LOSS, px=100.6, ts=T0 + 1), ev("B", 2000, EventType.OPEN, ts=T0 + 2)], 1000, 1001, 100.2, 100.5)
    lab, r = label(b, hist, CFG)
    assert lab == "STOP_RUN" and r["new_swing_high"]


def test_quiet():
    b = bucket([ev("B", 100, EventType.OPEN, ts=T0 + 1)], 1000, 1000, 100, 100.001)
    assert label(b, [], CFG)[0] == "QUIET"


def test_low_coverage_flagged():
    b = bucket([ev("B", 100, EventType.OPEN, ts=T0 + 1), ev("B", 9000, EventType.UNCLASSIFIED, enriched=False, ts=T0 + 2)],
               1000, 1030, 100, 101)
    _lab, r = label(b, [], CFG)
    assert r["low_confidence"] and "low confidence" in r["text"]


def test_round_numbers():
    assert round_step(52109) == 1000 and round_step(1527) == 100 and round_step(31.2) == 1
    assert near_round_number(51990, 52010, 0.001) == 52000
    assert near_round_number(51100, 51300, 0.0001) is None


# --- storage precedence ----------------------------------------------------------------


def test_unenriched_row_never_overwrites_enriched():
    st = Storage(":memory:")
    full = ev("B", 100, EventType.OPEN, tid=42)
    pub = ev("B", 100, EventType.UNCLASSIFIED, tid=42, enriched=False)
    st.upsert_events([full])
    st.upsert_events([pub])
    assert st.events_between("BTC", T0, T0 + 1)[0].event_type == "OPEN"
    # and within one batch, in either order
    st2 = Storage(":memory:")
    st2.upsert_events([full, pub])
    assert st2.events_between("BTC", T0, T0 + 1)[0].event_type == "OPEN"
    st3 = Storage(":memory:")
    st3.upsert_events([pub])
    st3.upsert_events([full])
    assert st3.events_between("BTC", T0, T0 + 1)[0].enriched


# --- offline replay through the whole pipeline -----------------------------------------


def test_replay_pipeline_end_to_end():
    from hlflow.pipeline import Pipeline
    from hlflow.sources.public import PublicSource
    from hlflow.sources.transport import ReplayInfoClient, ReplayWs

    ws_file = next((ROOT / "fixtures" / "ws").glob("public_*.jsonl"))
    cfg = Config()
    st = Storage(":memory:")
    pipe = Pipeline(cfg, st)
    src = PublicSource(cfg, ReplayInfoClient(None, ROOT / "fixtures" / "info"), ReplayWs(ws_file), cfg.coins)

    async def go():
        task = asyncio.create_task(src.run(pipe))
        while not (src.ws.done and not src._pending):
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.1)
        task.cancel()
        pipe.flush()
        pipe.recompute()

    asyncio.run(go())
    counts = st.counts()
    assert counts["events"] >= 2 * src.stats["trades"]
    assert counts["enriched_events"] > 0
    assert counts["asset_ctx"] > 0
    aggs = st.aggregates("BTC", "1m", 0, 1 << 62)
    assert aggs and all(a["regime"] for a in aggs)
    assert st.aggregates("BTC", "5m", 0, 1 << 62)


def test_concurrent_reads_from_threads():
    """API handlers run in a thread pool; reads must not share one DuckDB call."""
    from concurrent.futures import ThreadPoolExecutor

    st = Storage(":memory:")
    st.upsert_events([ev("B", 100, EventType.OPEN, tid=i + 1, ts=T0 + i) for i in range(500)])

    def read(_):
        return len(st.query_events("BTC", 0, 1 << 62, limit=1000)) + len(st.markers("BTC", 0, 1 << 62, 50))

    with ThreadPoolExecutor(8) as ex:
        assert set(ex.map(read, range(64))) == {1000}


def test_explain_range_breakdown_matches_text():
    from hlflow.regime import explain_range

    b1 = bucket([ev("B", 3000, EventType.LIQUIDATION, ts=T0 + 1), ev("B", 1000, EventType.STOP_LOSS, ts=T0 + 2),
                 ev("B", 1000, EventType.OPEN, ts=T0 + 3)], 1000, 980, 100, 101)
    b2 = build_bucket("BTC", "1m", T0 + 60_000, [ev("B", 1000, EventType.CLOSE, px=102, ts=T0 + 60_001)], ctx(980), ctx(960))
    r = explain_range([b2, b1], CFG)
    assert r["regime"] == "SHORT_SQUEEZE" and r["direction"] == "up"
    bd = r["breakdown"]
    assert bd["liq"] == 3000 and bd["stop"] == 1000 and bd["open"] == 1000 and bd["close"] == pytest.approx(1000)
    assert r["classified_usd"] == pytest.approx(6000)
    assert r["reasons"]["forced_share"] == pytest.approx(4000 / 6000)
    assert "67% of aggressive buying was forced" in r["text"] and "in 2m" in r["text"]


def test_tape_groups_fills_of_one_order():
    st = Storage(":memory:")
    st.upsert_events([ev("A", 100, EventType.LIQUIDATION, tid=1, ts=T0, addr="0xl"),
                      ev("A", 300, EventType.LIQUIDATION, tid=2, ts=T0, addr="0xl"),
                      ev("B", 50, EventType.OPEN, tid=3, ts=T0 + 5, addr="0xo"),
                      ev("B", 999, EventType.UNCLASSIFIED, tid=4, ts=T0 + 6, enriched=False)])
    rows = st.tape("BTC", 0, 1 << 62)
    assert [(r["kind"], r["usd"], r["n"]) for r in rows] == [("OPEN", 50, 1), ("LIQUIDATION", 400, 2)]
    assert [r["kind"] for r in st.tape("BTC", 0, 1 << 62, min_usd=60)] == ["LIQUIDATION"]
    assert st.tape("BTC", 0, 1 << 62, types=["OPEN"])[0]["kind"] == "OPEN"
