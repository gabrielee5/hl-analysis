// REST + WebSocket access to the hlflow backend.

export type Interval = "1m" | "5m" | "15m" | "1h";
export const INTERVAL_MS: Record<Interval, number> = { "1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000 };
// How much history to load per timeframe.
export const RANGE_HOURS: Record<Interval, number> = { "1m": 6, "5m": 24, "15m": 72, "1h": 24 * 7 };

export interface Candle { t: number; o: number; h: number; l: number; c: number; v: number; n: number }

export type MarkerKind = "LIQUIDATION" | "STOP_LOSS" | "TAKE_PROFIT" | "LARGE_OPEN";
export interface Marker {
  ts: number;
  kind: MarkerKind;
  side: "B" | "A";
  address: string;
  liq_method: string | null;
  order_type: string | null;
  usd: number;
  px: number;
  px_min: number;
  px_max: number;
  n: number;
  trigger_px: number | null;
  mark_px: number | null;
  counterparty: string | null;
  closed_pnl: number | null;
}

export type Metrics = Record<string, number | null>;
export interface Agg { t: number; regime: string; metrics: Metrics; reasons: Record<string, unknown> & { text?: string } }

export interface Status {
  mode: string;
  source: { name: string; coverage: string; description: string; connected: boolean; reconnects: number; enrich_queue: number; enrich_min_notional_usd?: number; replay_done?: boolean | null };
  coins: string[];
  intervals: Interval[];
  ui: { large_open_usd: number; default_hours: number };
  regime: Record<string, number>;
  data_end_ms: Record<string, number | null> | null;
  gaps: { start_ms: number; end_ms: number; reason: string }[];
  server_time_ms: number;
}

// Raw event row as pushed over /ws.
export interface EventRow {
  ts: number; coin: string; px: number; sz: number; notional_usd: number; side: "B" | "A";
  address: string; event_type: string; is_aggressor: boolean; liq_method: string | null;
  order_type: string | null; trigger_px: number | null; mark_px: number | null; counterparty: string | null;
  open_sz: number; close_sz: number; closed_pnl: number | null;
}

async function get<T>(path: string, params: Record<string, string | number | undefined>): Promise<T> {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined) q.set(k, String(v));
  const r = await fetch(`${path}?${q}`);
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
  return r.json() as Promise<T>;
}

export interface CtxPoint { t: number; open_interest: number; oi_usd: number; funding: number; mark_px: number; oracle_px: number; premium: number | null }
export interface FundingPoint { t: number; funding: number; premium: number | null }

export type TapeKind = "LIQUIDATION" | "STOP_LOSS" | "TAKE_PROFIT" | "OPEN" | "CLOSE" | "FLIP" | "ADL";
export interface TapeRow extends Omit<Marker, "kind"> { kind: TapeKind }

export interface Explain {
  regime: string | null;
  plain?: string;
  text: string;
  start_ms?: number;
  end_ms?: number;
  direction?: "up" | "down";
  breakdown: Partial<Record<"open" | "close" | "tp" | "stop" | "liq" | "unclassified", number>>;
  classified_usd?: number;
  direction_usd?: number;
  opposite_usd?: number;
  reasons: Record<string, unknown>;
  metrics?: Metrics;
}

export const api = {
  status: () => get<Status>("/api/status", {}),
  candles: (coin: string, interval: Interval, start: number, end?: number) => get<Candle[]>("/api/candles", { coin, interval, start, end }),
  aggregates: (coin: string, interval: Interval, start: number, end?: number) => get<Agg[]>("/api/aggregates", { coin, interval, start, end }),
  markers: (coin: string, start: number, end: number | undefined, large_open_usd: number) =>
    get<Marker[]>("/api/markers", { coin, start, end, large_open_usd }),
  ctx: (coin: string, interval: Interval, start: number, end?: number) => get<CtxPoint[]>("/api/ctx", { coin, start, end, step: interval }),
  funding: (coin: string, start: number, end?: number) => get<FundingPoint[]>("/api/funding", { coin, start, end }),
  explain: (coin: string, start: number, end: number) => get<Explain>("/api/explain", { coin, start, end }),
  tape: (coin: string, min_usd: number, types: string[], end?: number) =>
    get<TapeRow[]>("/api/tape", { coin, min_usd, types: types.join(","), end, limit: 300 }),
};

export type LiveMsg =
  | { type: "events"; data: EventRow[] }
  | { type: "candles"; data: { coin: string; interval: string; t: number; o: number; h: number; l: number; c: number; v: number; n: number }[] }
  | { type: "aggregates"; coin: string; data: { interval: string; t: number; regime: string; metrics: Metrics; reasons: Agg["reasons"] }[] }
  | { type: "ctx"; data: { ts: number; coin: string; open_interest: number; funding: number; mark_px: number; oracle_px: number }[] }
  | { type: "gap"; data: unknown };

/** Reconnecting WebSocket to /ws. */
export function connectLive(onMsg: (m: LiveMsg) => void, onState: (up: boolean) => void): void {
  let delay = 1000;
  const open = () => {
    const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    ws.onopen = () => { delay = 1000; onState(true); };
    ws.onmessage = (e) => onMsg(JSON.parse(e.data) as LiveMsg);
    ws.onclose = () => { onState(false); setTimeout(open, delay); delay = Math.min(delay * 2, 30_000); };
  };
  open();
}

/** Group raw rows into chart markers, the same way /api/markers does. */
export function rowsToMarkers(rows: EventRow[], coin: string, largeOpenUsd: number): Marker[] {
  const groups = new Map<string, { m: Marker; pxsz: number; sz: number }>();
  for (const r of rows) {
    if (r.coin !== coin || !r.is_aggressor) continue;
    let kind: MarkerKind | null = null;
    let usd = r.notional_usd;
    if (r.event_type === "LIQUIDATION" || r.event_type === "STOP_LOSS" || r.event_type === "TAKE_PROFIT") kind = r.event_type;
    else if ((r.event_type === "OPEN" || r.event_type === "FLIP") && r.open_sz > 0) {
      kind = "LARGE_OPEN";
      usd = (r.notional_usd * r.open_sz) / (r.open_sz + r.close_sz);
    }
    if (!kind) continue;
    const key = `${r.ts}|${kind}|${r.side}|${r.address}|${r.liq_method}`;
    const g = groups.get(key);
    if (g) {
      g.m.usd += usd; g.m.n += 1; g.pxsz += r.px * r.sz; g.sz += r.sz;
      g.m.px = g.pxsz / g.sz; g.m.px_min = Math.min(g.m.px_min, r.px); g.m.px_max = Math.max(g.m.px_max, r.px);
    } else {
      groups.set(key, {
        pxsz: r.px * r.sz, sz: r.sz,
        m: { ts: r.ts, kind, side: r.side, address: r.address, liq_method: r.liq_method, order_type: r.order_type, usd, px: r.px,
             px_min: r.px, px_max: r.px, n: 1, trigger_px: r.trigger_px, mark_px: r.mark_px, counterparty: r.counterparty, closed_pnl: r.closed_pnl },
      });
    }
  }
  return [...groups.values()].map((g) => g.m).filter((m) => m.kind !== "LARGE_OPEN" || m.usd >= largeOpenUsd);
}

export const markerKey = (m: Marker) => `${m.ts}|${m.kind}|${m.side}|${m.address}|${m.liq_method}`;

/** Group raw rows into tape rows (classified aggressive orders), like /api/tape. */
export function rowsToTape(rows: EventRow[], coin: string): TapeRow[] {
  const kinds = new Set(["LIQUIDATION", "STOP_LOSS", "TAKE_PROFIT", "OPEN", "CLOSE", "FLIP", "ADL"]);
  const groups = new Map<string, { m: TapeRow; pxsz: number; sz: number }>();
  for (const r of rows) {
    if (r.coin !== coin || !r.is_aggressor || !kinds.has(r.event_type)) continue;
    const key = `${r.ts}|${r.event_type}|${r.side}|${r.address}|${r.liq_method}`;
    const g = groups.get(key);
    if (g) {
      g.m.usd += r.notional_usd; g.m.n += 1; g.pxsz += r.px * r.sz; g.sz += r.sz; g.m.px = g.pxsz / g.sz;
      g.m.px_min = Math.min(g.m.px_min, r.px); g.m.px_max = Math.max(g.m.px_max, r.px);
      g.m.closed_pnl = (g.m.closed_pnl ?? 0) + (r.closed_pnl ?? 0);
    } else {
      groups.set(key, { pxsz: r.px * r.sz, sz: r.sz, m: {
        ts: r.ts, kind: r.event_type as TapeKind, side: r.side, address: r.address, liq_method: r.liq_method,
        order_type: r.order_type, usd: r.notional_usd, px: r.px, px_min: r.px, px_max: r.px, n: 1, trigger_px: r.trigger_px,
        mark_px: r.mark_px, counterparty: r.counterparty, closed_pnl: r.closed_pnl } });
    }
  }
  return [...groups.values()].map((g) => g.m);
}

export const tapeKey = (m: TapeRow) => `${m.ts}|${m.kind}|${m.side}|${m.address}|${m.liq_method}`;
