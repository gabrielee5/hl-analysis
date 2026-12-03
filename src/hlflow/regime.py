"""Rule-based regime labels per bucket. Every label comes with the numbers
behind it and a plain-language sentence.

Rules, checked in this order (thresholds in config.yaml → regime):
  QUIET          |return| small AND aggressive volume small.
  SHORT_SQUEEZE  price up, OI down, forced buying (short liqs + short stops)
                 >= forced_share_min of classified aggressive buying.
  LONG_CASCADE   mirror image.
  STOP_RUN       stops >= stop_run_min_usd and >= stop_run_share_min of
                 classified aggressive volume, at a new swing high/low or
                 within round_number_tol of a round number.
  NEW_LONGS      price up, OI up, taker opens >= open_share_min of classified
                 buying, forced share < forced_share_low.
  NEW_SHORTS     mirror image.
  MIXED          anything else.
Shares use classified (enriched) volume only. When coverage is below
min_coverage the label is kept but flagged low_confidence.
"""

from __future__ import annotations

import math
from typing import Any

from .aggregate import FlowBucket
from .config import RegimeCfg

LABELS = ["QUIET", "SHORT_SQUEEZE", "LONG_CASCADE", "STOP_RUN", "NEW_LONGS", "NEW_SHORTS", "MIXED"]


def round_step(px: float) -> float:
    """Round-number grid: one digit below the leading digit (52 000 -> 1000)."""
    return 10 ** (math.floor(math.log10(px)) - 1) if px > 0 else 1.0


def near_round_number(lo: float, hi: float, tol: float) -> float | None:
    """A round number inside [lo, hi] or within tol (relative) of its edges."""
    step = round_step(hi)
    for x in (lo, hi):
        r = round(x / step) * step
        if abs(x - r) / x <= tol:
            return r
    k = math.ceil(lo / step) * step
    return k if k <= hi else None


def _share(x: float, tot: float) -> float:
    return x / tot if tot > 0 else 0.0


def features(b: FlowBucket, history: list[FlowBucket], cfg: RegimeCfg, prev_close: float | None = None) -> dict[str, Any]:
    v = b.vol
    open_px = prev_close or b.px_open
    ret = (b.px_close / open_px - 1) if (open_px and b.px_close) else 0.0
    up = ret >= 0
    buy_cls = b.aggr_buy_usd - v["unclassified_buy"]
    sell_cls = b.aggr_sell_usd - v["unclassified_sell"]
    dir_cls = buy_cls if up else sell_cls
    forced_dir = b.forced_buy_usd if up else b.forced_sell_usd
    liq_dir = v["liq_short"] if up else v["liq_long"]
    stop_dir = v["stop_short"] if up else v["stop_long"]
    open_dir = v["open_long"] if up else v["open_short"]
    stops = v["stop_long"] + v["stop_short"]
    hist = [h for h in history[-cfg.swing_lookback_buckets:] if h.px_high is not None]
    swing_hi = max((h.px_high for h in hist), default=None)
    swing_lo = min((h.px_low for h in hist), default=None)
    new_high = bool(swing_hi and b.px_high and b.px_high > swing_hi)
    new_low = bool(swing_lo and b.px_low and b.px_low < swing_lo)
    rn = near_round_number(b.px_low, b.px_high, cfg.round_number_tol) if b.px_low and b.px_high else None
    return {
        "ret": ret,
        "up": up,
        "d_oi_pct": b.d_oi_pct,
        "aggr_usd": b.aggr_usd,
        "classified_dir_usd": dir_cls,
        "forced_share": _share(forced_dir, dir_cls),
        "liq_share": _share(liq_dir, dir_cls),
        "stop_share_dir": _share(stop_dir, dir_cls),
        "open_share": _share(open_dir, dir_cls),
        "stops_usd": stops,
        "stop_share": _share(stops, buy_cls + sell_cls),
        "coverage": b.coverage,
        "new_swing_high": new_high,
        "new_swing_low": new_low,
        "round_number": rn,
    }


def label(b: FlowBucket, history: list[FlowBucket], cfg: RegimeCfg, prev_close: float | None = None) -> tuple[str, dict[str, Any]]:
    f = features(b, history, cfg, prev_close)
    doi = f["d_oi_pct"]
    oi_down = doi is not None and doi <= -cfg.oi_move_min_pct
    oi_up = doi is not None and doi >= cfg.oi_move_min_pct
    checks: list[str] = []

    if abs(f["ret"]) < cfg.quiet_max_abs_ret and f["aggr_usd"] < cfg.quiet_min_aggr_usd:
        lab = "QUIET"
        checks.append("small move and small aggressive volume")
    elif f["up"] and oi_down and f["forced_share"] >= cfg.forced_share_min:
        lab = "SHORT_SQUEEZE"
        checks.append("price up, OI down, forced buying dominates")
    elif not f["up"] and oi_down and f["forced_share"] >= cfg.forced_share_min:
        lab = "LONG_CASCADE"
        checks.append("price down, OI down, forced selling dominates")
    elif (
        f["stops_usd"] >= cfg.stop_run_min_usd
        and f["stop_share"] >= cfg.stop_run_share_min
        and (f["new_swing_high"] or f["new_swing_low"] or f["round_number"] is not None)
    ):
        lab = "STOP_RUN"
        where = "new swing high" if f["new_swing_high"] else "new swing low" if f["new_swing_low"] else f"round number {f['round_number']:g}"
        checks.append(f"burst of triggered stops at {where}")
    elif f["up"] and oi_up and f["open_share"] >= cfg.open_share_min and f["forced_share"] < cfg.forced_share_low:
        lab = "NEW_LONGS"
        checks.append("price up with OI up, driven by new long opens")
    elif not f["up"] and oi_up and f["open_share"] >= cfg.open_share_min and f["forced_share"] < cfg.forced_share_low:
        lab = "NEW_SHORTS"
        checks.append("price down with OI up, driven by new short opens")
    else:
        lab = "MIXED"
        if f["classified_dir_usd"] <= 0:
            checks.append("no classified volume in the move direction")
        if doi is None:
            checks.append("no OI data")
    f["low_confidence"] = f["coverage"] < cfg.min_coverage and lab not in ("QUIET",)
    f["checks"] = checks
    f["text"] = explain(b, f, lab)
    return lab, f


PLAIN = {
    "QUIET": "quiet",
    "SHORT_SQUEEZE": "short squeeze, low foundation",
    "LONG_CASCADE": "long liquidation cascade, low foundation",
    "STOP_RUN": "stop run",
    "NEW_LONGS": "new longs, move has foundation",
    "NEW_SHORTS": "new shorts, move has foundation",
    "MIXED": "mixed flow",
}


def _pct(x: float | None, signed: bool = True) -> str:
    if x is None:
        return "n/a"
    if signed:
        s = f"{x * 100:+.2f}%" if abs(x) < 0.01 else f"{x * 100:+.1f}%"
    else:
        s = f"{x * 100:.0f}%"
    return s.replace("-", "−")


def _dur(ms: int) -> str:
    m = ms // 60_000
    return f"{m}m" if m < 120 else f"{m / 60:.1f}h"


def explain(b: FlowBucket, f: dict[str, Any], lab: str, duration_ms: int | None = None) -> str:
    """e.g. '+1.8% in 12m: 61% of aggressive buying was forced (short liqs 38%,
    stops 23%), OI −4.1% → short squeeze, low foundation.'"""
    from .config import INTERVAL_MS

    dur = _dur(duration_ms or INTERVAL_MS.get(b.interval, 60_000))
    side = "buying" if f["up"] else "selling"
    liq_name = "short liqs" if f["up"] else "long liqs"
    parts = [f"{_pct(f['ret'])} in {dur}"]
    if f["classified_dir_usd"] > 0:
        parts.append(
            f": {_pct(f['forced_share'], False)} of aggressive {side} was forced "
            f"({liq_name} {_pct(f['liq_share'], False)}, stops {_pct(f['stop_share_dir'], False)}), "
            f"opens {_pct(f['open_share'], False)}"
        )
    else:
        parts.append(": no classified aggressive volume")
    parts.append(f", OI {_pct(f['d_oi_pct'])} → {PLAIN[lab]}")
    s = "".join(parts) + "."
    if f.get("low_confidence"):
        s += f" (low confidence: {_pct(f['coverage'], False)} of taker volume classified)"
    return s


def breakdown(b: FlowBucket, up: bool) -> dict[str, float]:
    """Aggressive volume in the move direction, by event type (USD)."""
    v = b.vol
    if up:
        return {"open": v["open_long"], "close": v["close_short"], "tp": v["tp_short"], "stop": v["stop_short"],
                "liq": v["liq_short"], "unclassified": v["unclassified_buy"] + v["other_buy"]}
    return {"open": v["open_short"], "close": v["close_long"], "tp": v["tp_long"], "stop": v["stop_long"],
            "liq": v["liq_long"], "unclassified": v["unclassified_sell"] + v["other_sell"]}


def explain_range(buckets: list[FlowBucket], cfg: RegimeCfg, prev_close: float | None = None,
                  history: list[FlowBucket] | None = None) -> dict[str, Any]:
    """'Why did price move?' for consecutive 1m buckets. The panel's numbers and
    its sentence come from the same features, so they always agree."""
    from .aggregate import combine

    if not buckets:
        return {"regime": None, "text": "No flow data in this range.", "reasons": {}, "breakdown": {}}
    bs = sorted(buckets, key=lambda x: x.start_ms)
    b = combine(bs, "range", bs[0].start_ms)
    lab, f = label(b, history or [], cfg, prev_close)
    dur = bs[-1].start_ms + 60_000 - bs[0].start_ms
    f["text"] = explain(b, f, lab, duration_ms=dur)
    bd = breakdown(b, f["up"])
    classified = sum(v for k, v in bd.items() if k != "unclassified")
    return {
        "regime": lab,
        "plain": PLAIN[lab],
        "text": f["text"],
        "reasons": f,
        "start_ms": bs[0].start_ms,
        "end_ms": bs[-1].start_ms + 60_000,
        "direction": "up" if f["up"] else "down",
        "breakdown": bd,
        "classified_usd": classified,
        "direction_usd": b.aggr_buy_usd if f["up"] else b.aggr_sell_usd,
        "opposite_usd": b.aggr_sell_usd if f["up"] else b.aggr_buy_usd,
        "metrics": b.to_metrics(),
    }
