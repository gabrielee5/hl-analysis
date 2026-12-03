"""DuckDB storage: normalized events, market context, candles, aggregates, gaps.

All times are UTC epoch milliseconds. One connection, used from the event
loop thread only.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import duckdb

from .models import AssetCtx, Candle, FundingPoint, Gap, NormalizedEvent

EVENT_COLS = [
    "ts", "coin", "px", "sz", "notional_usd", "side", "is_taker", "address", "dir", "start_position",
    "closed_pnl", "tid", "oid", "event_type", "liq_method", "trigger_type", "hash", "is_aggressor",
    "open_sz", "close_sz", "open_pos_side", "close_pos_side", "liquidated_user", "is_liq_counterparty",
    "counterparty", "mark_px", "trigger_px", "order_type", "enriched", "source",
]

EVENT_TYPES = [
    "BIGINT", "VARCHAR", "DOUBLE", "DOUBLE", "DOUBLE", "VARCHAR", "BOOLEAN", "VARCHAR", "VARCHAR", "DOUBLE",
    "DOUBLE", "BIGINT", "BIGINT", "VARCHAR", "VARCHAR", "VARCHAR", "VARCHAR", "BOOLEAN",
    "DOUBLE", "DOUBLE", "VARCHAR", "VARCHAR", "VARCHAR", "BOOLEAN",
    "VARCHAR", "DOUBLE", "DOUBLE", "VARCHAR", "BOOLEAN", "VARCHAR",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    ts BIGINT, coin VARCHAR, px DOUBLE, sz DOUBLE, notional_usd DOUBLE, side VARCHAR,
    is_taker BOOLEAN, address VARCHAR, dir VARCHAR, start_position DOUBLE, closed_pnl DOUBLE,
    tid BIGINT, oid BIGINT, event_type VARCHAR, liq_method VARCHAR, trigger_type VARCHAR,
    hash VARCHAR, is_aggressor BOOLEAN, open_sz DOUBLE, close_sz DOUBLE, open_pos_side VARCHAR,
    close_pos_side VARCHAR, liquidated_user VARCHAR, is_liq_counterparty BOOLEAN,
    counterparty VARCHAR, mark_px DOUBLE, trigger_px DOUBLE, order_type VARCHAR,
    enriched BOOLEAN, source VARCHAR,
    PRIMARY KEY (coin, tid, address)
);
CREATE INDEX IF NOT EXISTS events_coin_ts ON events (coin, ts);
CREATE TABLE IF NOT EXISTS asset_ctx (
    ts BIGINT, coin VARCHAR, open_interest DOUBLE, oi_usd DOUBLE, funding DOUBLE,
    mark_px DOUBLE, oracle_px DOUBLE, mid_px DOUBLE, premium DOUBLE,
    PRIMARY KEY (coin, ts)
);
CREATE TABLE IF NOT EXISTS candles (
    coin VARCHAR, interval VARCHAR, t BIGINT, o DOUBLE, h DOUBLE, l DOUBLE, c DOUBLE, v DOUBLE, n BIGINT,
    PRIMARY KEY (coin, interval, t)
);
CREATE TABLE IF NOT EXISTS funding (
    coin VARCHAR, ts BIGINT, funding DOUBLE, premium DOUBLE, PRIMARY KEY (coin, ts)
);
CREATE TABLE IF NOT EXISTS aggregates (
    coin VARCHAR, interval VARCHAR, bucket_ms BIGINT, regime VARCHAR, metrics VARCHAR, reasons VARCHAR,
    PRIMARY KEY (coin, interval, bucket_ms)
);
CREATE TABLE IF NOT EXISTS gaps (
    source VARCHAR, start_ms BIGINT, end_ms BIGINT, reason VARCHAR, backfilled VARCHAR
);
"""


def _val(v: Any) -> Any:
    return v.value if hasattr(v, "value") else v


class Storage:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(path))
        self.con.execute(SCHEMA)
        self._local = threading.local()

    def _rc(self) -> duckdb.DuckDBPyConnection:
        """Per-thread cursor for reads: API handlers run in a thread pool and a
        DuckDB connection refuses concurrent calls."""
        c = getattr(self._local, "cur", None)
        if c is None:
            c = self._local.cur = self.con.cursor()
        return c

    def close(self) -> None:
        self.con.close()

    def _bulk(self, verb: str, table: str, cols: list[str], types: list[str], rows: list[tuple], tail: str = "") -> None:
        """Insert many rows in one statement: each column is one list parameter,
        unnested side by side. ~100x faster than executemany in DuckDB."""
        columns = [list(c) for c in zip(*rows, strict=True)]
        sel = ", ".join(f"unnest(?::{t}[]) AS {c}" for c, t in zip(cols, types, strict=True))
        self.con.execute(f"{verb} INTO {table} ({', '.join(cols)}) SELECT {sel} {tail}", columns)

    # -- writes ------------------------------------------------------------------
    def upsert_events(self, evs: list[NormalizedEvent]) -> None:
        """Insert events. An enriched row replaces an unenriched one with the
        same (coin, tid, address); an unenriched row never replaces an
        enriched one."""
        if not evs:
            return
        # collapse duplicates inside the batch, preferring enriched rows
        best: dict[tuple, NormalizedEvent] = {}
        for e in evs:
            k = e.dedup_key
            prev = best.get(k)
            if prev is None or e.enriched or not prev.enriched:
                best[k] = e
        rows = [tuple(_val(getattr(e, c)) for c in EVENT_COLS) for e in best.values()]
        updates = ", ".join(f"{c} = excluded.{c}" for c in EVENT_COLS if c not in ("coin", "tid", "address"))
        self._bulk(
            "INSERT", "events", EVENT_COLS, EVENT_TYPES, rows,
            f"ON CONFLICT (coin, tid, address) DO UPDATE SET {updates} WHERE excluded.enriched OR NOT events.enriched",
        )

    def insert_ctx(self, cs: list[AssetCtx]) -> None:
        if cs:
            self._bulk(
                "INSERT OR REPLACE", "asset_ctx",
                ["ts", "coin", "open_interest", "oi_usd", "funding", "mark_px", "oracle_px", "mid_px", "premium"],
                ["BIGINT", "VARCHAR"] + ["DOUBLE"] * 7,
                [(c.ts, c.coin, c.open_interest, c.oi_usd, c.funding, c.mark_px, c.oracle_px, c.mid_px, c.premium) for c in cs],
            )

    def upsert_candles(self, cs: list[Candle]) -> None:
        if cs:
            self._bulk(
                "INSERT OR REPLACE", "candles", ["coin", "interval", "t", "o", "h", "l", "c", "v", "n"],
                ["VARCHAR", "VARCHAR", "BIGINT"] + ["DOUBLE"] * 5 + ["BIGINT"],
                [(c.coin, c.interval, c.t, c.o, c.h, c.l, c.c, c.v, c.n) for c in cs],
            )

    def upsert_funding(self, fs: list[FundingPoint]) -> None:
        if fs:
            self.con.executemany("INSERT OR REPLACE INTO funding VALUES (?,?,?,?)", [(f.coin, f.ts, f.funding, f.premium) for f in fs])

    def insert_gap(self, g: Gap) -> None:
        self.con.execute("INSERT INTO gaps VALUES (?,?,?,?,?)", (g.source, g.start_ms, g.end_ms, g.reason, g.backfilled))

    def upsert_aggregates(self, rows: list[tuple[str, str, int, str, dict, dict]]) -> None:
        if rows:
            self._bulk(
                "INSERT OR REPLACE", "aggregates", ["coin", "interval", "bucket_ms", "regime", "metrics", "reasons"],
                ["VARCHAR", "VARCHAR", "BIGINT", "VARCHAR", "VARCHAR", "VARCHAR"],
                [(c, i, b, r, json.dumps(m), json.dumps(rs)) for c, i, b, r, m, rs in rows],
            )

    # -- reads -------------------------------------------------------------------
    def events_between(self, coin: str, start_ms: int, end_ms: int) -> list[NormalizedEvent]:
        cur = self._rc().execute(
            f"SELECT {', '.join(EVENT_COLS)} FROM events WHERE coin = ? AND ts >= ? AND ts < ? ORDER BY ts",
            (coin, start_ms, end_ms),
        )
        return [NormalizedEvent.model_construct(**dict(zip(EVENT_COLS, r, strict=True))) for r in cur.fetchall()]

    def query_events(
        self, coin: str, start_ms: int, end_ms: int, min_usd: float = 0, types: list[str] | None = None,
        aggressor_only: bool = False, limit: int = 2000,
    ) -> list[dict]:
        q = f"SELECT {', '.join(EVENT_COLS)} FROM events WHERE coin = ? AND ts >= ? AND ts < ? AND notional_usd >= ?"
        args: list[Any] = [coin, start_ms, end_ms, min_usd]
        if types:
            q += f" AND event_type IN ({', '.join('?' for _ in types)})"
            args += types
        if aggressor_only:
            q += " AND is_aggressor"
        q += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        return [dict(zip(EVENT_COLS, r, strict=True)) for r in self._rc().execute(q, args).fetchall()]

    def markers(self, coin: str, start_ms: int, end_ms: int, large_open_usd: float, limit: int = 5000) -> list[dict]:
        """Chart markers, one per taker order: all fills of one aggressor at one
        millisecond are grouped. Liquidations, stops, take-profits, and large opens."""
        q = """
        WITH forced AS (
            SELECT ts, event_type AS kind, side, address, liq_method, any_value(order_type) AS order_type,
                   sum(notional_usd) AS usd, sum(px * sz) / sum(sz) AS px, min(px) AS px_min, max(px) AS px_max,
                   count(*) AS n, max(trigger_px) AS trigger_px, max(mark_px) AS mark_px,
                   any_value(counterparty) AS counterparty, sum(closed_pnl) AS closed_pnl
            FROM events
            WHERE coin = ? AND ts >= ? AND ts < ? AND is_aggressor
              AND event_type IN ('LIQUIDATION', 'STOP_LOSS', 'TAKE_PROFIT')
            GROUP BY ts, event_type, side, address, liq_method
        ), opens AS (
            SELECT ts, 'LARGE_OPEN' AS kind, side, address, NULL AS liq_method, NULL AS order_type,
                   sum(notional_usd * open_sz / nullif(open_sz + close_sz, 0)) AS usd,
                   sum(px * sz) / sum(sz) AS px, min(px) AS px_min, max(px) AS px_max, count(*) AS n,
                   NULL AS trigger_px, NULL AS mark_px, any_value(counterparty) AS counterparty, NULL AS closed_pnl
            FROM events
            WHERE coin = ? AND ts >= ? AND ts < ? AND is_aggressor AND open_sz > 0
              AND event_type IN ('OPEN', 'FLIP')
            GROUP BY ts, side, address
            HAVING sum(notional_usd * open_sz / nullif(open_sz + close_sz, 0)) >= ?
        )
        SELECT * FROM (SELECT * FROM forced UNION ALL SELECT * FROM opens) ORDER BY ts DESC LIMIT ?
        """
        cur = self._rc().execute(q, (coin, start_ms, end_ms, coin, start_ms, end_ms, large_open_usd, limit))
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r, strict=True)) for r in cur.fetchall()][::-1]

    TAPE_TYPES = ("LIQUIDATION", "STOP_LOSS", "TAKE_PROFIT", "OPEN", "CLOSE", "FLIP", "ADL")

    def tape(self, coin: str, start_ms: int, end_ms: int, min_usd: float = 0, types: list[str] | None = None,
             limit: int = 300) -> list[dict]:
        """Classified aggressive events for the tape, one row per taker order
        (fills of one address at one millisecond are grouped)."""
        tl = [t for t in (types or self.TAPE_TYPES) if t in self.TAPE_TYPES] or list(self.TAPE_TYPES)
        q = f"""
            SELECT ts, event_type AS kind, side, address, liq_method, any_value(order_type) AS order_type,
                   sum(notional_usd) AS usd, sum(px * sz) / sum(sz) AS px, min(px) AS px_min, max(px) AS px_max,
                   count(*) AS n, max(trigger_px) AS trigger_px, max(mark_px) AS mark_px,
                   any_value(counterparty) AS counterparty, sum(closed_pnl) AS closed_pnl
            FROM events
            WHERE coin = ? AND ts >= ? AND ts < ? AND is_aggressor AND enriched
              AND event_type IN ({", ".join("?" for _ in tl)})
            GROUP BY ts, event_type, side, address, liq_method
            HAVING sum(notional_usd) >= ?
            ORDER BY ts DESC LIMIT ?
        """
        cur = self._rc().execute(q, (coin, start_ms, end_ms, *tl, min_usd, limit))
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]

    def ctx_window(self, coin: str, start_ms: int, end_ms: int) -> tuple[AssetCtx | None, AssetCtx | None, list[float]]:
        """(sample at or before start, last sample before end, premiums inside)."""
        cols = "ts, coin, open_interest, oi_usd, funding, mark_px, oracle_px, mid_px, premium"
        names = cols.split(", ")
        before = self._rc().execute(
            f"SELECT {cols} FROM asset_ctx WHERE coin=? AND ts < ? ORDER BY ts DESC LIMIT 1", (coin, start_ms)
        ).fetchone()
        inside = self._rc().execute(
            f"SELECT {cols} FROM asset_ctx WHERE coin=? AND ts >= ? AND ts < ? ORDER BY ts", (coin, start_ms, end_ms)
        ).fetchall()
        first = before or (inside[0] if inside else None)
        last = inside[-1] if inside else None
        prem = [(r[5] - r[6]) / r[6] for r in inside if r[6]]
        mk = lambda r: AssetCtx.model_construct(**dict(zip(names, r, strict=True))) if r else None
        return mk(first), mk(last), prem

    def ctx_series(self, coin: str, start_ms: int, end_ms: int, step_ms: int = 60_000) -> list[dict]:
        """Last ctx sample per step bucket."""
        rows = self._rc().execute(
            """SELECT (ts // ?) * ? AS b, arg_max(open_interest, ts), arg_max(oi_usd, ts), arg_max(funding, ts),
                      arg_max(mark_px, ts), arg_max(oracle_px, ts), arg_max(premium, ts)
               FROM asset_ctx WHERE coin=? AND ts>=? AND ts<? GROUP BY b ORDER BY b""",
            (step_ms, step_ms, coin, start_ms, end_ms),
        ).fetchall()
        keys = ["t", "open_interest", "oi_usd", "funding", "mark_px", "oracle_px", "premium"]
        return [dict(zip(keys, r, strict=True)) for r in rows]

    def candles(self, coin: str, interval_ms: int, start_ms: int, end_ms: int) -> list[dict]:
        """Candles at any interval, built from stored 1m candles."""
        rows = self._rc().execute(
            """SELECT (t // ?) * ? AS b, arg_min(o, t), max(h), min(l), arg_max(c, t), sum(v), sum(n)
               FROM candles WHERE coin=? AND interval='1m' AND t>=? AND t<? GROUP BY b ORDER BY b""",
            (interval_ms, interval_ms, coin, start_ms, end_ms),
        ).fetchall()
        return [dict(zip(["t", "o", "h", "l", "c", "v", "n"], r, strict=True)) for r in rows]

    def funding_series(self, coin: str, start_ms: int, end_ms: int) -> list[dict]:
        rows = self._rc().execute(
            "SELECT ts, funding, premium FROM funding WHERE coin=? AND ts>=? AND ts<? ORDER BY ts", (coin, start_ms, end_ms)
        ).fetchall()
        return [{"t": r[0], "funding": r[1], "premium": r[2]} for r in rows]

    def aggregates(self, coin: str, interval: str, start_ms: int, end_ms: int) -> list[dict]:
        rows = self._rc().execute(
            "SELECT bucket_ms, regime, metrics, reasons FROM aggregates WHERE coin=? AND interval=? AND bucket_ms>=? AND bucket_ms<? ORDER BY bucket_ms",
            (coin, interval, start_ms, end_ms),
        ).fetchall()
        return [{"t": r[0], "regime": r[1], "metrics": json.loads(r[2]), "reasons": json.loads(r[3])} for r in rows]

    def gaps(self, since_ms: int = 0) -> list[dict]:
        rows = self._rc().execute("SELECT * FROM gaps WHERE end_ms >= ? ORDER BY start_ms", (since_ms,)).fetchall()
        return [dict(zip(["source", "start_ms", "end_ms", "reason", "backfilled"], r, strict=True)) for r in rows]

    def time_range(self, coin: str) -> tuple[int | None, int | None]:
        r = self._rc().execute("SELECT min(ts), max(ts) FROM events WHERE coin=?", (coin,)).fetchone()
        return r[0], r[1]

    def counts(self) -> dict[str, int]:
        out = {}
        for t in ("events", "asset_ctx", "candles", "aggregates", "funding", "gaps"):
            out[t] = self._rc().execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        out["enriched_events"] = self._rc().execute("SELECT count(*) FROM events WHERE enriched").fetchone()[0]
        by_type = self._rc().execute("SELECT event_type, count(*) FROM events GROUP BY 1").fetchall()
        out["by_type"] = {k: v for k, v in by_type}
        return out


