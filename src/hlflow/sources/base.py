"""DataSource interface. Every adapter pushes normalized items into a Sink."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Protocol

from ..models import AssetCtx, Candle, FundingPoint, Gap, NormalizedEvent


class Sink(Protocol):
    def events(self, evs: list[NormalizedEvent]) -> None: ...
    def ctx(self, c: AssetCtx) -> None: ...
    def candles(self, cs: list[Candle]) -> None: ...
    def funding(self, fs: list[FundingPoint]) -> None: ...
    def gap(self, g: Gap) -> None: ...


class DataSource(ABC):
    name: str = "base"
    # "full": every fill carries dir + liquidation info.
    # "partial": only some trades are classified (public fallback).
    coverage: str = "full"
    description: str = ""

    @abstractmethod
    async def run(self, sink: Sink) -> None:
        """Run until cancelled: backfill first, then stream live."""

    def status(self) -> dict[str, Any]:
        return {"name": self.name, "coverage": self.coverage, "description": self.description}
