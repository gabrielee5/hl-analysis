"""Async client for the public Hyperliquid info endpoint.

All calls go through one shared WeightLimiter. Retries on 429/5xx with
exponential backoff.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from .ratelimit import WeightLimiter, base_weight, extra_weight

log = logging.getLogger(__name__)

MAINNET_INFO = "https://api.hyperliquid.xyz/info"
MAINNET_WS = "wss://api.hyperliquid.xyz/ws"


class InfoClient:
    def __init__(
        self,
        url: str = MAINNET_INFO,
        limiter: WeightLimiter | None = None,
        client: httpx.AsyncClient | None = None,
        max_retries: int = 5,
    ):
        self.url = url
        self.limiter = limiter or WeightLimiter()
        self._client = client or httpx.AsyncClient(timeout=30)
        self.max_retries = max_retries

    async def aclose(self) -> None:
        await self._client.aclose()

    async def post(self, body: dict[str, Any]) -> Any:
        req_type = body["type"]
        await self.limiter.acquire(base_weight(req_type))
        delay = 1.0
        for attempt in range(self.max_retries):
            try:
                r = await self._client.post(self.url, json=body)
            except httpx.TransportError as e:
                log.warning("info %s transport error %s (attempt %d)", req_type, e, attempt)
            else:
                if r.status_code == 200:
                    data = r.json()
                    if isinstance(data, list):
                        self.limiter.charge(extra_weight(req_type, len(data)))
                    return data
                if r.status_code not in (429, 500, 502, 503, 504):
                    r.raise_for_status()
                log.warning("info %s HTTP %d (attempt %d)", req_type, r.status_code, attempt)
                if r.status_code == 429:
                    # Drain the bucket so other callers back off too.
                    self.limiter.charge(self.limiter.capacity)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
        raise RuntimeError(f"info {req_type} failed after {self.max_retries} attempts")

    # Convenience wrappers -------------------------------------------------
    async def meta_and_ctxs(self) -> Any:
        return await self.post({"type": "metaAndAssetCtxs"})

    async def user_fills(self, user: str) -> list[dict]:
        return await self.post({"type": "userFills", "user": user})

    async def user_fills_by_time(self, user: str, start_ms: int, end_ms: int | None = None) -> list[dict]:
        body: dict[str, Any] = {"type": "userFillsByTime", "user": user, "startTime": start_ms}
        if end_ms is not None:
            body["endTime"] = end_ms
        return await self.post(body)

    async def historical_orders(self, user: str) -> list[dict]:
        return await self.post({"type": "historicalOrders", "user": user})

    async def order_status(self, user: str, oid: int) -> dict:
        return await self.post({"type": "orderStatus", "user": user, "oid": oid})

    async def candle_snapshot(self, coin: str, interval: str, start_ms: int, end_ms: int) -> list[dict]:
        return await self.post(
            {
                "type": "candleSnapshot",
                "req": {"coin": coin, "interval": interval, "startTime": start_ms, "endTime": end_ms},
            }
        )

    async def funding_history(self, coin: str, start_ms: int) -> list[dict]:
        return await self.post({"type": "fundingHistory", "coin": coin, "startTime": start_ms})
