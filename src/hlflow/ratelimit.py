"""Weight-based token bucket shared by every info-endpoint call.

Hyperliquid allows 1200 weight per minute per IP for REST. Each info request
has a base weight plus extra weight per N items returned (see
docs/API_NOTES.md). We charge the base weight before the call and the extra
weight after we see the response size.
"""

from __future__ import annotations

import asyncio
import time

# Base weights from the docs (rate-limits-and-user-limits page).
BASE_WEIGHT: dict[str, int] = {
    "l2Book": 2,
    "allMids": 2,
    "clearinghouseState": 2,
    "orderStatus": 2,
    "spotClearinghouseState": 2,
    "exchangeStatus": 2,
    "userRole": 60,
}
DEFAULT_WEIGHT = 20

# Extra weight: +1 per `per` items returned.
EXTRA_PER_ITEMS: dict[str, int] = {
    "recentTrades": 20,
    "historicalOrders": 20,
    "userFills": 20,
    "userFillsByTime": 20,
    "fundingHistory": 20,
    "userFunding": 20,
    "candleSnapshot": 60,
}


def base_weight(req_type: str) -> int:
    return BASE_WEIGHT.get(req_type, DEFAULT_WEIGHT)


def extra_weight(req_type: str, n_items: int) -> int:
    per = EXTRA_PER_ITEMS.get(req_type)
    return n_items // per if per else 0


class WeightLimiter:
    """Token bucket: `capacity` weight, refilled linearly over `period` seconds.

    `budget_fraction` keeps headroom for other tools sharing the same IP.
    """

    def __init__(self, per_minute: int = 1200, budget_fraction: float = 0.8, period: float = 60.0):
        self.capacity = per_minute * budget_fraction
        self.rate = self.capacity / period
        self.tokens = self.capacity
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    def _refill(self) -> None:
        now = time.monotonic()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now

    async def acquire(self, weight: float) -> None:
        async with self._lock:
            while True:
                self._refill()
                if self.tokens >= weight:
                    self.tokens -= weight
                    return
                await asyncio.sleep((weight - self.tokens) / self.rate)

    def charge(self, weight: float) -> None:
        """Charge weight after the fact (may push the bucket negative)."""
        self._refill()
        self.tokens -= weight
