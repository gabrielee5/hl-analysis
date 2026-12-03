"""Record real Hyperliquid payloads into fixtures/ for docs, tests and replay.

Usage:
    uv run python -m hlflow.tools.record_fixtures --seconds 180 --coins BTC ETH SOL HYPE

Writes:
    fixtures/ws/public_<utc>.jsonl      one line per WS message: {"recv_ms", "msg"}
    fixtures/info/*.json                info responses used to verify field semantics
    fixtures/info/verification.json     summary of what the recording proved
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

import websockets

from ..hl_info import MAINNET_WS, InfoClient

ROOT = Path(__file__).resolve().parents[3]
FIX = ROOT / "fixtures"


def taker_of(trade: dict) -> str:
    buyer, seller = trade["users"]
    return buyer if trade["side"] == "B" else seller


async def record_ws(coins: list[str], seconds: int, out: Path) -> list[dict]:
    subs = []
    for c in coins:
        subs += [
            {"type": "trades", "coin": c},
            {"type": "activeAssetCtx", "coin": c},
            {"type": "candle", "coin": c, "interval": "1m"},
            {"type": "l2Book", "coin": c},
        ]
    trades: list[dict] = []
    deadline = time.time() + seconds
    with out.open("w") as f:
        async with websockets.connect(MAINNET_WS, max_size=None, ping_interval=None) as ws:
            for s in subs:
                await ws.send(json.dumps({"method": "subscribe", "subscription": s}))
            last_ping = time.time()
            while time.time() < deadline:
                if time.time() - last_ping > 30:
                    await ws.send(json.dumps({"method": "ping"}))
                    last_ping = time.time()
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=5)
                except TimeoutError:
                    continue
                msg = json.loads(raw)
                f.write(json.dumps({"recv_ms": int(time.time() * 1000), "msg": msg}) + "\n")
                if msg.get("channel") == "trades":
                    trades.extend(msg["data"])
    return trades


async def verify(trades: list[dict], n_takers: int) -> dict:
    info = InfoClient()
    infodir = FIX / "info"
    infodir.mkdir(parents=True, exist_ok=True)
    report: dict = {"n_trades": len(trades)}

    meta = await info.meta_and_ctxs()
    (infodir / "metaAndAssetCtxs.json").write_text(json.dumps(meta, indent=1))
    now = int(time.time() * 1000)
    candles = await info.candle_snapshot("BTC", "1m", now - 3 * 3600_000, now)
    (infodir / "candleSnapshot_BTC_1m.json").write_text(json.dumps(candles, indent=1))

    # Largest trades by notional -> their takers.
    trades = sorted(trades, key=lambda t: float(t["px"]) * float(t["sz"]), reverse=True)
    seen: set[str] = set()
    picked = []
    for t in trades:
        tk = taker_of(t)
        if tk not in seen:
            seen.add(tk)
            picked.append(t)
        if len(picked) >= n_takers:
            break

    taker_checks = []
    dirs: collections.Counter = collections.Counter()
    order_types: collections.Counter = collections.Counter()
    trigger_conds: collections.Counter = collections.Counter()
    statuses: collections.Counter = collections.Counter()
    trigger_joins = []
    user_fills_dump, hist_dump = {}, {}

    for t in picked:
        tk = taker_of(t)
        maker = t["users"][1] if t["side"] == "B" else t["users"][0]
        fills = await info.user_fills_by_time(tk, t["time"] - 1, t["time"] + 1)
        mfills = await info.user_fills_by_time(maker, t["time"] - 1, t["time"] + 1)
        mine = [x for x in fills if x["tid"] == t["tid"] and x["coin"] == t["coin"]]
        theirs = [x for x in mfills if x["tid"] == t["tid"] and x["coin"] == t["coin"]]
        taker_checks.append(
            {
                "trade": t,
                "taker_fill": mine[0] if mine else None,
                "maker_fill": theirs[0] if theirs else None,
                "taker_crossed": mine[0]["crossed"] if mine else None,
                "maker_crossed": theirs[0]["crossed"] if theirs else None,
            }
        )
        # Full history for value enumeration + oid->trigger join.
        uf = await info.user_fills(tk)
        ho = await info.historical_orders(tk)
        user_fills_dump[tk], hist_dump[tk] = uf, ho
        for x in uf:
            dirs[x["dir"]] += 1
        by_oid = {}
        for h in ho:
            o = h["order"]
            order_types[o["orderType"]] += 1
            trigger_conds[re.sub(r"[0-9.]+", "<px>", o["triggerCondition"])] += 1
            statuses[h["status"]] += 1
            by_oid[o["oid"]] = h
        for x in uf:
            h = by_oid.get(x["oid"])
            if h and h["order"]["isTrigger"]:
                trigger_joins.append({"fill": x, "order": h})

    # orderStatus for a few joined trigger fills (weight 2 each): does it still say isTrigger?
    status_checks = []
    for j in trigger_joins[:5]:
        tk = next(u for u, fl in user_fills_dump.items() if j["fill"] in fl)
        st = await info.order_status(tk, j["fill"]["oid"])
        status_checks.append({"user": tk, "oid": j["fill"]["oid"], "orderStatus": st})

    (infodir / "taker_checks.json").write_text(json.dumps(taker_checks, indent=1))
    (infodir / "trigger_joins.json").write_text(json.dumps(trigger_joins[:50], indent=1))
    (infodir / "orderStatus_trigger.json").write_text(json.dumps(status_checks, indent=1))
    (infodir / "userFills_takers.json").write_text(json.dumps(user_fills_dump))
    (infodir / "historicalOrders_takers.json").write_text(json.dumps(hist_dump))

    ok = [c for c in taker_checks if c["taker_crossed"] is not None]
    report.update(
        {
            "takers_checked": len(ok),
            "taker_rule_holds": sum(1 for c in ok if c["taker_crossed"] is True),
            "maker_rule_holds": sum(1 for c in taker_checks if c["maker_crossed"] is False),
            "dir_values": dict(dirs),
            "orderType_values": dict(order_types),
            "triggerCondition_shapes": dict(trigger_conds),
            "status_values": dict(statuses),
            "trigger_fill_joins": len(trigger_joins),
        }
    )
    await info.aclose()
    return report


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=180)
    ap.add_argument("--coins", nargs="+", default=["BTC", "ETH", "SOL", "HYPE"])
    ap.add_argument("--takers", type=int, default=12)
    a = ap.parse_args()
    (FIX / "ws").mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = FIX / "ws" / f"public_{stamp}.jsonl"
    trades = await record_ws(a.coins, a.seconds, out)
    print(f"recorded {len(trades)} trades -> {out}")
    report = await verify(trades, a.takers)
    (FIX / "info" / "verification.json").write_text(json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
