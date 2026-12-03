"""WS transport (live with reconnect, or replay from a recording) and the
record/replay info clients."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import websockets

from ..config import WsCfg
from ..hl_info import InfoClient

log = logging.getLogger(__name__)


@dataclass
class WsItem:
    kind: str  # "msg" | "connected" | "disconnected"
    recv_ms: int
    msg: dict | None = None


class Recorder:
    """Appends raw WS messages and info request/response pairs to a folder."""

    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self._ws = (folder / "ws.jsonl").open("a")
        self._info = (folder / "info.jsonl").open("a")

    def ws(self, recv_ms: int, msg: dict) -> None:
        self._ws.write(json.dumps({"recv_ms": recv_ms, "msg": msg}) + "\n")

    def info(self, req: dict, resp: Any) -> None:
        self._info.write(json.dumps({"req": req, "resp": resp}) + "\n")

    def flush(self) -> None:
        self._ws.flush()
        self._info.flush()


class LiveWs:
    """Hyperliquid WS with ping heartbeat, stale detection and backoff reconnect."""

    def __init__(self, url: str, subscriptions: list[dict], cfg: WsCfg, recorder: Recorder | None = None):
        self.url = url
        self.subs = subscriptions
        self.cfg = cfg
        self.recorder = recorder
        self.connected = False
        self.reconnects = 0
        self.last_msg_ms = 0

    async def __aiter__(self) -> AsyncIterator[WsItem]:
        backoff = self.cfg.backoff_initial_s
        while True:
            try:
                async with websockets.connect(self.url, max_size=None, ping_interval=None, open_timeout=15) as ws:
                    for s in self.subs:
                        await ws.send(json.dumps({"method": "subscribe", "subscription": s}))
                    self.connected = True
                    backoff = self.cfg.backoff_initial_s
                    yield WsItem("connected", _now())
                    last_ping = time.monotonic()
                    last_rx = time.monotonic()
                    while True:
                        if time.monotonic() - last_ping > self.cfg.ping_interval_s:
                            await ws.send(json.dumps({"method": "ping"}))
                            last_ping = time.monotonic()
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=2)
                        except TimeoutError:
                            if time.monotonic() - last_rx > self.cfg.stale_after_s:
                                raise ConnectionError("stale: no messages") from None
                            continue
                        last_rx = time.monotonic()
                        now = _now()
                        self.last_msg_ms = now
                        msg = json.loads(raw)
                        if self.recorder:
                            self.recorder.ws(now, msg)
                        yield WsItem("msg", now, msg)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - any failure means reconnect
                log.warning("ws error: %s; reconnecting in %.1fs", e, backoff)
            if self.connected:
                self.connected = False
                self.reconnects += 1
                yield WsItem("disconnected", _now())
            await asyncio.sleep(backoff * (0.8 + 0.4 * random.random()))
            backoff = min(backoff * 2, self.cfg.backoff_max_s)


class ReplayWs:
    """Replays a recorded ws.jsonl. speed=0 means as fast as possible."""

    def __init__(self, path: Path, speed: float = 0.0):
        self.path = path
        self.speed = speed
        self.connected = True
        self.reconnects = 0
        self.last_msg_ms = 0
        self.done = False

    async def __aiter__(self) -> AsyncIterator[WsItem]:
        first_rx = None
        t0 = time.monotonic()
        yield WsItem("connected", 0)
        with self.path.open() as f:
            for i, line in enumerate(f):
                r = json.loads(line)
                rx = r["recv_ms"]
                if first_rx is None:
                    first_rx = rx
                if self.speed > 0:
                    wait = (rx - first_rx) / 1000 / self.speed - (time.monotonic() - t0)
                    if wait > 0:
                        await asyncio.sleep(wait)
                elif i % 200 == 0:
                    await asyncio.sleep(0)  # let other tasks run
                self.last_msg_ms = rx
                yield WsItem("msg", rx, r["msg"])
        self.done = True


def _now() -> int:
    return int(time.time() * 1000)


class RecordingInfoClient(InfoClient):
    def __init__(self, recorder: Recorder, **kw):
        super().__init__(**kw)
        self.recorder = recorder

    async def post(self, body: dict[str, Any]) -> Any:
        resp = await super().post(body)
        self.recorder.info(body, resp)
        return resp


class ReplayInfoClient:
    """Answers info calls offline.

    1. Exact matches from a recorded info.jsonl.
    2. Fallback index built from fixture dumps (userFills / historicalOrders
       files in fixtures/info): userFillsByTime is filtered by user and time,
       orderStatus is looked up by (user, oid).
    Unknown requests return an empty answer, so enrichment just stays partial.
    """

    def __init__(self, info_jsonl: Path | None = None, dump_dir: Path | None = None):
        self.exact: dict[str, Any] = {}
        self.fills: dict[str, list[dict]] = defaultdict(list)
        self.orders: dict[tuple[str, int], list[dict]] = defaultdict(list)
        self.candles: dict[tuple[str, str], list[dict]] = defaultdict(list)
        self.calls = 0
        if info_jsonl and info_jsonl.exists():
            for line in info_jsonl.open():
                r = json.loads(line)
                self.exact[_key(r["req"])] = r["resp"]
        if dump_dir and dump_dir.exists():
            self._load_dumps(dump_dir)

    def _load_dumps(self, d: Path) -> None:
        for p in d.glob("candleSnapshot*.json"):
            for c in json.loads(p.read_text()):
                self.candles[(c["s"], c["i"])].append(c)
        for p in d.glob("userFills*.json"):
            data = json.loads(p.read_text())
            if isinstance(data, dict):  # {user: [fills]}
                for u, fl in data.items():
                    self.fills[u.lower()].extend(fl)
        for p in d.glob("historicalOrders*.json"):
            data = json.loads(p.read_text())
            if isinstance(data, dict):
                for u, rows in data.items():
                    for r in rows:
                        self.orders[(u.lower(), int(r["order"]["oid"]))].append(r)

    async def post(self, body: dict[str, Any]) -> Any:
        self.calls += 1
        k = _key(body)
        if k in self.exact:
            return self.exact[k]
        t = body["type"]
        if t == "userFillsByTime":
            u = body["user"].lower()
            lo, hi = body["startTime"], body.get("endTime", 1 << 62)
            return [f for f in self.fills.get(u, []) if lo <= f["time"] <= hi]
        if t == "candleSnapshot":
            r = body["req"]
            rows = self.candles.get((r["coin"], r["interval"]), [])
            return [c for c in rows if r["startTime"] <= c["t"] <= r["endTime"]]
        if t == "orderStatus":
            rows = self.orders.get((body["user"].lower(), int(body["oid"])))
            if not rows:
                return {"status": "unknownOid"}
            return {"status": "order", "order": rows[-1]}
        return []

    # same convenience API as InfoClient
    async def user_fills_by_time(self, user, start_ms, end_ms=None):
        b = {"type": "userFillsByTime", "user": user, "startTime": start_ms}
        if end_ms is not None:
            b["endTime"] = end_ms
        return await self.post(b)

    async def order_status(self, user, oid):
        return await self.post({"type": "orderStatus", "user": user, "oid": oid})

    async def candle_snapshot(self, coin, interval, start_ms, end_ms):
        return await self.post({"type": "candleSnapshot", "req": {"coin": coin, "interval": interval, "startTime": start_ms, "endTime": end_ms}})

    async def funding_history(self, coin, start_ms):
        return await self.post({"type": "fundingHistory", "coin": coin, "startTime": start_ms})

    async def aclose(self):
        pass


def _key(body: dict) -> str:
    return json.dumps(body, sort_keys=True)
