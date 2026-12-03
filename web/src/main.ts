import "./style.css";
import {
  CandlestickSeries, ColorType, CrosshairMode, createChart,
  type IChartApi, type ISeriesApi, type MouseEventParams, type Time, type UTCTimestamp,
} from "lightweight-charts";
import {
  api, connectLive, INTERVAL_MS, markerKey, RANGE_HOURS, rowsToMarkers, rowsToTape,
  type Agg, type CtxPoint, type FundingPoint, type Interval, type LiveMsg, type Marker, type MarkerKind, type Status, type TapeRow,
} from "./api";
import { EventMarkers } from "./markers";
import { flowFromMetrics, SEGMENT_LABEL, SEGMENTS, segColors } from "./flow";
import { emptyPaneData, PANE_IDS, PANE_LABEL, Panes, type PaneId } from "./panes";
import { RegimeShading } from "./shading";
import { renderWhy, Tape, TAPE_FILTERS, type RegimeThresholds } from "./side";
import {
  applyCssVars, fmtPct, fmtPx, fmtTime, fmtUsd, REGIME_DESC, REGIME_LABEL, REGIMES, regimeColor, shortAddr, THEMES, type ThemeName,
} from "./theme";

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;
const ls = (k: string, d: string) => localStorage.getItem(k) ?? d;

// ---------------------------------------------------------------- state
type Selection = { mode: "last"; minutes: number } | { mode: "range"; from: number; to: number; anchor: number };
const state = {
  coin: ls("coin", "BTC"),
  interval: ls("interval", "1m") as Interval,
  theme: ls("theme", "dark") as ThemeName,
  openMin: 250_000,
  status: null as Status | null,
  markers: new Map<string, Marker>(),
  bars: [] as { time: UTCTimestamp; open: number; high: number; low: number; close: number }[],
  aggs: new Map<number, Agg>(),
  ctx: [] as CtxPoint[],
  fundingHist: [] as FundingPoint[],
  sel: { mode: "last", minutes: 15 } as Selection,
  tapeMin: 100_000,
  tapeKinds: new Set<string>(Object.values(TAPE_FILTERS).flat()),
  live: false,
  loadSeq: 0,
};
const theme = () => THEMES[state.theme];
const ivMs = () => INTERVAL_MS[state.interval];

// ---------------------------------------------------------------- chart
const chart: IChartApi = createChart($("chart"), {
  autoSize: true,
  layout: { background: { type: ColorType.Solid, color: theme().surface }, textColor: theme().text2, fontSize: 11,
            panes: { separatorColor: theme().border, enableResize: true } },
  grid: { vertLines: { color: theme().grid }, horzLines: { color: theme().grid } },
  crosshair: { mode: CrosshairMode.Normal },
  timeScale: { timeVisible: true, secondsVisible: false, borderColor: theme().border, rightOffset: 4 },
  rightPriceScale: { borderColor: theme().border },
});
const candles: ISeriesApi<"Candlestick"> = chart.addSeries(CandlestickSeries, {
  upColor: "transparent", downColor: theme().candleDown, borderUpColor: theme().candleUp, borderDownColor: theme().candleDown,
  wickUpColor: theme().candleUp, wickDownColor: theme().candleDown,
  priceFormat: { type: "custom", formatter: (p: number) => fmtPx(p), minMove: 0.00001 },
});
const shading = new RegimeShading(theme());
candles.attachPrimitive(shading);
const markers = new EventMarkers(theme());
candles.attachPrimitive(markers);

const savedPanes = JSON.parse(ls("panes", "{}")) as Partial<Record<PaneId, boolean>>;
const panes = new Panes(chart, theme(), savedPanes);
panes.rebuild();

chart.subscribeCrosshairMove(onHover);
chart.subscribeClick(onClick);
// lightweight-charts' click sourceEvent does not always carry modifier keys: record them ourselves
let shiftDown = false;
$("chart").addEventListener("pointerdown", (e) => { shiftDown = e.shiftKey || shiftHeld; }, { capture: true });
let shiftHeld = false;
window.addEventListener("keydown", (e) => { if (e.key === "Shift") shiftHeld = true; });
window.addEventListener("keyup", (e) => { if (e.key === "Shift") shiftHeld = false; });
window.addEventListener("blur", () => { shiftHeld = false; });
new ResizeObserver(() => placePaneLabels()).observe($("chart"));

/** Top y of each pane inside the chart container. */
function paneTops(): number[] {
  const tops: number[] = [];
  let y = 0;
  chart.panes().forEach((_, i) => { tops.push(y); y += chart.paneSize(i).height + 1; });
  return tops;
}
function placePaneLabels(): void {
  const tops = paneTops();
  const names = ["Price · markers · regime shading", ...panes.order().map((p) => PANE_LABEL[p])];
  $("paneLabels").innerHTML = names.map((n, i) => `<div class="paneLabel" style="top:${(tops[i] ?? 0) + 6}px">${n}</div>`).join("");
}

// ---------------------------------------------------------------- theme
function applyTheme(): void {
  const t = theme();
  document.documentElement.dataset.theme = state.theme;
  applyCssVars(t);
  chart.applyOptions({
    layout: { background: { type: ColorType.Solid, color: t.surface }, textColor: t.text2, panes: { separatorColor: t.border } },
    grid: { vertLines: { color: t.grid }, horzLines: { color: t.grid } },
    timeScale: { borderColor: t.border }, rightPriceScale: { borderColor: t.border },
  });
  candles.applyOptions({ downColor: t.candleDown, borderUpColor: t.candleUp, borderDownColor: t.candleDown,
                         wickUpColor: t.candleUp, wickDownColor: t.candleDown });
  panes.applyTheme(t);
  markers.theme = t; markers.update();
  shading.theme = t; shading.update();
  tape.theme = t; tape.render();
  renderLegend();
  refreshWhy();
}

// ---------------------------------------------------------------- legend
function svg(inner: string, w = 26, h = 22): string {
  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true">${inner}</svg>`;
}
function renderLegend(): void {
  const t = theme();
  const ring = `stroke="${t.surface}" stroke-width="2"`;
  const chevron = (down: boolean) => `<path d="${down ? "M8 9 L13 13 L18 9" : "M8 13 L13 9 L18 13"}" fill="none" stroke="${t.surface}" stroke-width="2"/>`;
  const rows: string[][] = [
    [svg(`<circle cx="13" cy="11" r="8" fill="${t.liqLong}" fill-opacity=".55" ${ring}/><circle cx="13" cy="11" r="7" fill="none" stroke="${t.liqLong}" stroke-width="1.5"/>${chevron(true)}`),
      "Long liquidated", "Forced sell. Circle area grows with notional."],
    [svg(`<circle cx="13" cy="11" r="8" fill="${t.liqShort}" fill-opacity=".55" ${ring}/><circle cx="13" cy="11" r="7" fill="none" stroke="${t.liqShort}" stroke-width="1.5"/>${chevron(false)}`),
      "Short liquidated", "Forced buy."],
    [svg(`<circle cx="13" cy="11" r="6" fill="${t.liqLong}" fill-opacity=".55"/><circle cx="13" cy="11" r="9.5" fill="none" stroke="${t.liqLong}" stroke-width="1.5" stroke-dasharray="3 3"/>`),
      "Backstop liquidation", "Dashed ring: HLP took over the position."],
    [svg(`<path d="M6 7 L20 7 L13 17 Z" fill="${t.stop}" ${ring}/>`), "Stop on a long", "▼ triggered stop-loss selling."],
    [svg(`<path d="M6 15 L20 15 L13 5 Z" fill="${t.stop}" ${ring}/>`), "Stop on a short", "▲ triggered stop-loss buying."],
    [svg(`<path d="M13 4 L20 11 L13 18 L6 11 Z" fill="${t.tp}" ${ring}/>`), "Take-profit", "Triggered TP order filled."],
    [svg(`<path d="M13 19 L13 5 M9 10 L13 5 L17 10" fill="none" stroke="${t.open}" stroke-width="2" stroke-linecap="round"/>`),
      "Large new long", `Aggressive open ≥ ${fmtUsd(state.openMin)}. ↓ = new short.`],
  ];
  const regimeRows = REGIMES.filter((r) => regimeColor(t, r)).map((r) => [
    svg(`<rect x="3" y="3" width="20" height="16" rx="2" fill="${regimeColor(t, r)}" fill-opacity="${Math.min(1, t.shadeAlpha * 3)}"/>`),
    REGIME_LABEL[r], REGIME_DESC[r],
  ]);
  const flowDesc: Record<string, string> = {
    open: "New positions (foundation).", close: "Voluntary closes.", tp: "Take-profit fills.",
    stop: "Stop fills (forced).", liq: "Liquidations (forced).", unclassified: "Public trades not classified.",
  };
  const flowRows = SEGMENTS.map((s, i) => [svg(`<rect x="7" y="5" width="12" height="12" rx="2" fill="${segColors(t)[i]}"/>`), SEGMENT_LABEL[s], flowDesc[s]]);
  const line = (c: string) => svg(`<path d="M3 11 H23" stroke="${c}" stroke-width="2"/>`);
  const otherRows = [
    [line(t.neutralLine), "Open interest", "Coin units. ΔOI bars: blue = OI up, red = OI down."],
    [line(t.neutralLine), "Funding 8h / Total CVD", "Neutral line: the headline measure."],
    [line(t.derived), "Premium / Organic CVD", "Orange line: mark−oracle premium; CVD without liqs and stops."],
  ];
  const html = (rs: string[][]) => rs.map(([icon, name, desc]) => `<div class="row">${icon}<div>${name}<small>${desc}</small></div></div>`).join("");
  $("legend").innerHTML =
    `<h3>Price pane</h3>${html(rows)}<h3>Regime shading</h3>${html(regimeRows)}<p class="note">Fainter shading = low confidence (little volume classified). Mixed and quiet bars are not shaded.</p>` +
    `<h3>Flow pane</h3>${html(flowRows)}<h3>Lower panes</h3>${html(otherRows)}` +
    `<p class="note">If organic CVD diverges from total CVD, forced flow is driving the move.</p>`;
}

// ---------------------------------------------------------------- data
function rangeFor(): { start: number; end: number | undefined } {
  const endData = state.status?.data_end_ms?.[state.coin] ?? undefined;
  const end = endData ?? Date.now() + 60_000;
  return { start: end - RANGE_HOURS[state.interval] * 3_600_000, end: endData ?? undefined };
}

async function load(): Promise<void> {
  const seq = ++state.loadSeq;
  const { start, end } = rangeFor();
  const [cs, aggs, mks, ctx, fh] = await Promise.all([
    api.candles(state.coin, state.interval, start, end),
    api.aggregates(state.coin, state.interval, start, end),
    api.markers(state.coin, start, end, Math.min(state.openMin, 100_000)),
    api.ctx(state.coin, state.interval, start, end),
    api.funding(state.coin, start, end),
  ]);
  if (seq !== state.loadSeq) return;
  state.bars = cs.map((c) => ({ time: (c.t / 1000) as UTCTimestamp, open: c.o, high: c.h, low: c.l, close: c.c }));
  candles.setData(state.bars);
  state.aggs = new Map(aggs.map((a) => [a.t, a]));
  state.ctx = ctx;
  state.fundingHist = fh;
  state.markers = new Map(mks.map((m) => [markerKey(m), m]));
  markers.intervalMs = shading.intervalMs = ivMs();
  panes.oiUnit = `(${state.coin})`;
  panes.rebuild();
  recompute();
  pushMarkers();
  $("empty").hidden = cs.length > 0;
  $("empty").textContent = "No data yet for this coin. The backend fills it as trades arrive.";
  focusView();
  requestAnimationFrame(placePaneLabels);
  updateBadge();
  refreshWhy();
  loadTape();
}

/** Derive every pane's series from aggregates / ctx / funding, aligned to candle times. */
function recompute(): void {
  const barTimes = new Set(state.bars.map((b) => b.time as number));
  const iv = ivMs();
  const at = (ms: number) => Math.floor(ms / iv) * iv / 1000;
  const aggs = [...state.aggs.values()].sort((a, b) => a.t - b.t).filter((a) => barTimes.has(a.t / 1000));
  const d = emptyPaneData();
  let cvd = 0, org = 0;
  for (const a of aggs) {
    const m = a.metrics, time = (a.t / 1000) as Time;
    d.flow.push(flowFromMetrics(a.t, m));
    if (m.d_oi != null) d.doi.push({ time, value: Number(m.d_oi) });
    if (m.premium != null) d.premium.push({ time, value: Number(m.premium) * 100 });
    cvd += Number(m.cvd_delta ?? 0); org += Number(m.organic_cvd_delta ?? 0);
    d.cvd.push({ time, value: cvd }); d.organic.push({ time, value: org });
  }
  for (const c of state.ctx) if (barTimes.has(c.t / 1000)) d.oi.push({ time: (c.t / 1000) as Time, value: c.open_interest });
  // funding: settled hourly history, then live predicted funding from ctx (later wins); 8h-equivalent, in %
  const fund = new Map<number, number>();
  for (const f of state.fundingHist) fund.set(at(f.t), f.funding * 8 * 100);
  for (const c of state.ctx) fund.set(at(c.t), c.funding * 8 * 100);
  d.funding = [...fund.entries()].filter(([t]) => barTimes.has(t)).sort((a, b) => a[0] - b[0]).map(([t, v]) => ({ time: t as Time, value: v }));
  panes.data = d;
  panes.apply();
  shading.bands = aggs.map((a) => ({ t: a.t, regime: a.regime, lowConfidence: Boolean(a.reasons?.low_confidence) }));
  shading.update();
}

function focusView(): void {
  const n = state.bars.length;
  if (!n) return;
  const first = Math.min(...state.aggs.keys());
  const idx = Number.isFinite(first) ? state.bars.findIndex((b) => b.time * 1000 >= first) : -1;
  let from = idx >= 0 ? Math.min(idx - 20, n - 90) : n - 120;
  from = Math.max(0, from, n - 400);
  chart.timeScale().setVisibleLogicalRange({ from, to: n + 4 });
}

function pushMarkers(): void {
  markers.markers = [...state.markers.values()].filter((m) => m.kind !== "LARGE_OPEN" || m.usd >= state.openMin);
  markers.update();
}

// ---------------------------------------------------------------- why panel + selection
function selRange(): { from: number; to: number } | null {
  const iv = ivMs();
  if (state.sel.mode === "range") return { from: state.sel.from, to: state.sel.to };
  const last = state.bars[state.bars.length - 1];
  if (!last) return null;
  const to = last.time * 1000;
  const n = Math.max(1, Math.round((state.sel.minutes * 60_000) / iv));
  return { from: to - (n - 1) * iv, to };
}

let whyTimer = 0;
function refreshWhy(): void {
  clearTimeout(whyTimer);
  whyTimer = window.setTimeout(async () => {
    const r = selRange();
    shading.selection = r; shading.update();
    if (!r) { renderWhy($("why"), { regime: null, text: "No bars loaded.", breakdown: {}, reasons: {} }, theme(), null, ""); return; }
    const fmt = (ms: number) => new Date(ms).toISOString().slice(11, 16);
    const bars = Math.round((r.to - r.from) / ivMs()) + 1;
    const label = state.sel.mode === "last"
      ? `Latest ${state.sel.minutes >= 60 ? `${state.sel.minutes / 60}h` : `${state.sel.minutes}m`} · ${fmt(r.from)}–${fmt(r.to + ivMs())} UTC`
      : `Selected ${bars} bar${bars > 1 ? "s" : ""} · ${fmt(r.from)}–${fmt(r.to + ivMs())} UTC`;
    try {
      const e = await api.explain(state.coin, r.from, r.to + ivMs());
      renderWhy($("why"), e, theme(), (state.status?.regime as unknown as RegimeThresholds | undefined) ?? null, label);
    } catch (err) {
      $("why").innerHTML = `<p class="note">Cannot load explanation: ${err}</p>`;
    }
  }, 150);
}

function onClick(p: MouseEventParams<Time>): void {
  if (p.time === undefined) return;
  const t = (p.time as number) * 1000;
  const shift = shiftDown || Boolean(p.sourceEvent?.shiftKey);
  if (shift && state.sel.mode === "range") {
    const a = state.sel.anchor;
    state.sel = { mode: "range", from: Math.min(a, t), to: Math.max(a, t), anchor: a };
  } else {
    state.sel = { mode: "range", from: t, to: t, anchor: t };
  }
  setWhyButtons(null);
  refreshWhy();
}

function setWhyButtons(minutes: number | null): void {
  $("whyRange").querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", String(Number(b.dataset.min) === minutes)));
}

// ---------------------------------------------------------------- tape
const tape = new Tape($("tape"), theme(), (m: TapeRow) => {
  const t = Math.floor(m.ts / ivMs()) * ivMs();
  state.sel = { mode: "range", from: t, to: t, anchor: t };
  setWhyButtons(null);
  refreshWhy();
  const idx = state.bars.findIndex((b) => b.time * 1000 === t);
  if (idx >= 0) {
    const r = chart.timeScale().getVisibleLogicalRange();
    const half = r ? (r.to - r.from) / 2 : 60;
    chart.timeScale().setVisibleLogicalRange({ from: idx - half, to: idx + half });
  }
});

async function loadTape(): Promise<void> {
  const coin = state.coin;
  try {
    const rows = await api.tape(coin, state.tapeMin, [...state.tapeKinds], state.status?.data_end_ms?.[coin] ?? undefined);
    if (coin === state.coin) tape.set(rows);
  } catch { /* backend down */ }
}

function buildTapeControls(): void {
  $("tapeFilters").innerHTML = Object.keys(TAPE_FILTERS)
    .map((k) => `<label class="chip"><input type="checkbox" data-f="${k}" checked /> ${k}</label>`).join("");
  $("tapeFilters").onchange = () => {
    state.tapeKinds = new Set(
      [...$("tapeFilters").querySelectorAll<HTMLInputElement>("input:checked")].flatMap((i) => TAPE_FILTERS[i.dataset.f!]),
    );
    loadTape();
  };
  const sel = $<HTMLSelectElement>("tapeMin");
  state.tapeMin = Number(sel.value);
  sel.onchange = () => { state.tapeMin = Number(sel.value); loadTape(); };
}

// ---------------------------------------------------------------- live updates
function onLive(msg: LiveMsg): void {
  if (state.status?.mode === "replay") return;
  const iv = ivMs();
  if (msg.type === "candles") {
    for (const c of msg.data) {
      if (c.coin !== state.coin || c.interval !== "1m") continue;
      const bt = Math.floor(c.t / iv) * iv;
      const last = state.bars[state.bars.length - 1];
      if (last && last.time * 1000 === bt) {
        last.high = Math.max(last.high, c.h); last.low = Math.min(last.low, c.l); last.close = c.c;
        candles.update({ ...last });
      } else if (!last || last.time * 1000 < bt) {
        const b = { time: (bt / 1000) as UTCTimestamp, open: c.o, high: c.h, low: c.l, close: c.c };
        state.bars.push(b);
        candles.update(b);
      }
    }
  } else if (msg.type === "aggregates" && msg.coin === state.coin) {
    let changed = false;
    for (const a of msg.data) {
      if (a.interval !== state.interval) continue;
      state.aggs.set(a.t, { t: a.t, regime: a.regime, metrics: a.metrics, reasons: a.reasons });
      changed = true;
    }
    if (changed) {
      recompute();
      updateBadge();
      if (state.sel.mode === "last") refreshWhy();
    }
  } else if (msg.type === "ctx") {
    for (const c of msg.data) {
      if (c.coin !== state.coin) continue;
      const bt = Math.floor(c.ts / iv) * iv;
      if (state.bars.length && state.bars[state.bars.length - 1].time * 1000 === bt) {
        panes.updateOi({ time: (bt / 1000) as Time, value: c.open_interest });
      }
    }
  } else if (msg.type === "events") {
    const ms = rowsToMarkers(msg.data, state.coin, Math.min(state.openMin, 100_000));
    if (ms.length) {
      // enrichment sends every fill of one taker order in one batch, so the group is complete
      for (const m of ms) state.markers.set(markerKey(m), m);
      pushMarkers();
    }
    tape.add(rowsToTape(msg.data, state.coin), state.tapeMin, state.tapeKinds);
  }
}

// ---------------------------------------------------------------- badge
function updateBadge(): void {
  const s = state.status;
  if (!s) return;
  let tot = 0, cls = 0;
  for (const a of state.aggs.values()) { tot += Number(a.metrics.aggr_usd ?? 0); cls += Number(a.metrics.enriched_aggr_usd ?? 0); }
  const cov = tot > 0 ? cls / tot : 0;
  const partial = s.source.coverage === "partial";
  const up = s.mode === "replay" ? true : s.source.connected && state.live;
  const t = theme();
  const color = !up ? t.liq : partial ? t.tp : t.close;
  const mode = s.mode === "replay" ? "REPLAY" : s.source.name.toUpperCase();
  $("source").innerHTML = `<span class="dot" style="background:${color}"></span><b>${mode}</b> · ${partial ? "partial" : "full"} coverage` +
    (partial ? ` · ${(cov * 100).toFixed(0)}% of taker $ classified` : "") + (up ? "" : " · disconnected");
  $("source").title = `${s.source.description}${partial ? `\nOnly trades ≥ ${fmtUsd(s.source.enrich_min_notional_usd)} are classified; smaller ones show as "Unclassified".` : ""}` +
    `\nClassification queue: ${s.source.enrich_queue}`;
  $("coverageNote").textContent = partial
    ? `Partial coverage: the public feed does not say who opened, closed or was liquidated. ` +
      `Trades ≥ ${fmtUsd(s.source.enrich_min_notional_usd)} are looked up one by one; the rest is grey in the flow pane. ` +
      `Small liquidations and stops are missing. Flow, OI and CVD exist only since the backend started.`
    : "Full coverage: every fill is classified.";
}

async function refreshStatus(): Promise<void> {
  try { state.status = await api.status(); updateBadge(); } catch { /* backend down: badge stays */ }
}

async function refreshCtx(): Promise<void> {
  if (state.status?.mode === "replay") return;
  const { start, end } = rangeFor();
  try {
    const [ctx, fh] = await Promise.all([api.ctx(state.coin, state.interval, start, end), api.funding(state.coin, start, end)]);
    state.ctx = ctx; state.fundingHist = fh;
    recompute();
  } catch { /* keep old */ }
}

// ---------------------------------------------------------------- tooltip
function onHover(p: MouseEventParams<Time>): void {
  const tip = $("tooltip");
  if (!p.point || p.time === undefined) { tip.hidden = true; return; }
  const pane = panes.at(p.paneIndex);
  let html = "";
  if (pane === "price") {
    const hit = markers.hit(p.point.x, p.point.y);
    html = hit ? markerHtml(hit.m) : priceHtml(p);
  } else html = paneHtml(pane, p);
  if (!html) { tip.hidden = true; return; }
  tip.innerHTML = html;
  tip.hidden = false;
  const top = paneTops()[p.paneIndex ?? 0] ?? 0;
  const box = $("chart").getBoundingClientRect();
  const w = tip.offsetWidth, h = tip.offsetHeight;
  let x = p.point.x + 16, y = p.point.y + top + 16;
  if (x + w > box.width - 70) x = p.point.x - w - 16;
  if (y + h > box.height) y = Math.max(0, box.height - h - 4);
  tip.style.left = `${x}px`; tip.style.top = `${y}px`;
}

const KIND_NAME: Record<MarkerKind, string> = { LIQUIDATION: "Liquidation", STOP_LOSS: "Stop-loss", TAKE_PROFIT: "Take-profit", LARGE_OPEN: "Large open" };
const tr = (k: string, v: string) => `<tr><td class="l">${k}</td><td class="r">${v}</td></tr>`;

function markerHtml(m: Marker): string {
  const buy = m.side === "B";
  const what = m.kind === "LIQUIDATION" ? (buy ? "Short liquidated (forced buy)" : "Long liquidated (forced sell)")
    : m.kind === "STOP_LOSS" ? (buy ? "Stop on a short (buy)" : "Stop on a long (sell)")
    : m.kind === "TAKE_PROFIT" ? (buy ? "TP on a short (buy)" : "TP on a long (sell)")
    : (buy ? "New long (aggressive buy)" : "New short (aggressive sell)");
  const rows: [string, string][] = [
    ["Notional", fmtUsd(m.usd)],
    ["Price", m.px_min !== m.px_max ? `${fmtPx(m.px)} avg (${fmtPx(m.px_min)}–${fmtPx(m.px_max)})` : fmtPx(m.px)],
    ["Fills", String(m.n)], ["Time", fmtTime(m.ts)], ["Account", shortAddr(m.address)],
  ];
  if (m.kind === "LIQUIDATION") {
    rows.splice(1, 0, ["Method", m.liq_method === "backstop" ? "backstop (HLP took it over)" : "market (sold into the book)"]);
    if (m.mark_px) rows.push(["Mark price", fmtPx(m.mark_px)]);
    if (m.counterparty) rows.push([m.liq_method === "backstop" ? "Liquidator" : "Counterparty", shortAddr(m.counterparty)]);
  }
  if (m.order_type && m.kind !== "LIQUIDATION") rows.push(["Order type", m.order_type]);
  if (m.trigger_px) rows.push(["Trigger price", fmtPx(m.trigger_px)]);
  if (m.closed_pnl) rows.push(["Realised PnL", fmtUsd(m.closed_pnl)]);
  return `<div class="h">${KIND_NAME[m.kind]}</div><div class="sub">${what}</div><table>${rows.map(([k, v]) => tr(k, v)).join("")}</table>`;
}

function head(tms: number): string {
  return `<div class="h">${new Date(tms).toISOString().slice(0, 16).replace("T", " ")} UTC · ${state.interval}</div>`;
}

function priceHtml(p: MouseEventParams<Time>): string {
  const tms = (p.time as number) * 1000;
  const c = p.seriesData.get(candles) as { open: number; high: number; low: number; close: number } | undefined;
  let html = head(tms);
  if (c) html += `<div class="sub">O ${fmtPx(c.open)} H ${fmtPx(c.high)} L ${fmtPx(c.low)} C ${fmtPx(c.close)} (${fmtPct(c.close / c.open - 1)})</div>`;
  const a = state.aggs.get(tms);
  if (a) {
    const col = regimeColor(theme(), a.regime);
    html += `<div style="margin-top:6px"><span class="sw" style="background:${col ?? theme().unclassified}"></span><b>${REGIME_LABEL[a.regime] ?? a.regime}</b></div>` +
      `<div class="sub">${a.reasons?.text ?? ""}</div><div class="sub" style="margin-top:4px">Click to explain this bar.</div>`;
  }
  return html;
}

function paneHtml(pane: PaneId, p: MouseEventParams<Time>): string {
  const tms = (p.time as number) * 1000;
  const a = state.aggs.get(tms);
  const m = a?.metrics;
  const n = (k: string) => Number(m?.[k] ?? 0);
  let html = head(tms);
  if (pane === "flow") {
    if (!m) return html + `<div class="sub">No flow data for this bar.</div>`;
    const fd = flowFromMetrics(tms, m);
    const cols = segColors(theme());
    html += `<table><tr><td class="l"></td><td class="r sub">Buys</td><td class="r sub">Sells</td></tr>` +
      SEGMENTS.map((s, i) => `<tr><td class="l"><span class="sw" style="background:${cols[i]}"></span>${SEGMENT_LABEL[s]}</td>` +
        `<td class="r">${fmtUsd(fd.pos[i])}</td><td class="r">${fmtUsd(fd.neg[i])}</td></tr>`).join("") +
      `<tr><td class="l">Total taker</td><td class="r">${fmtUsd(n("aggr_buy_usd"))}</td><td class="r">${fmtUsd(n("aggr_sell_usd"))}</td></tr></table>` +
      `<div class="sub" style="margin-top:4px">${n("n_liq_long") + n("n_liq_short")} liqs · ${n("n_stops")} stops · ${(n("coverage") * 100).toFixed(0)}% classified</div>`;
    return html;
  }
  const find = <T extends { time: Time }>(arr: T[]) => arr.find((x) => (x.time as number) * 1000 === tms);
  const d = panes.data;
  const rows: [string, string][] = [];
  const num = (v: number) => Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: 2 });
  if (pane === "oi" || pane === "doi") {
    const oi = find(d.oi), doi = find(d.doi);
    rows.push(["Open interest", oi ? `${num(oi.value)} ${state.coin}` : "–"]);
    rows.push(["ΔOI", doi ? `${doi.value >= 0 ? "+" : "−"}${num(doi.value)} ${state.coin}` : "–"]);
    if (m) { rows.push(["ΔOI %", fmtPct(m.d_oi_pct as number | null)]); if (m.oi_usd_close != null) rows.push(["OI notional", fmtUsd(n("oi_usd_close"))]); }
  } else if (pane === "funding") {
    const f = find(d.funding), pr = find(d.premium);
    rows.push(["Funding (8h eq.)", f ? `${f.value.toFixed(4)}%` : "–"], ["Funding (1h)", f ? `${(f.value / 8).toFixed(5)}%` : "–"]);
    rows.push(["Mark premium", pr ? `${pr.value.toFixed(4)}%` : "–"]);
  } else if (pane === "cvd") {
    const c = find(d.cvd), o = find(d.organic);
    rows.push(["Total CVD", c ? fmtUsd(c.value) : "–"], ["Organic CVD", o ? fmtUsd(o.value) : "–"]);
    if (m) rows.push(["Bar net taker", fmtUsd(n("cvd_delta"))], ["Bar organic", fmtUsd(n("organic_cvd_delta"))]);
    const t0 = d.cvd[0]?.time as number | undefined;
    if (t0) rows.push(["", `<span class="sub">cumulative from ${new Date(t0 * 1000).toISOString().slice(11, 16)} UTC</span>`]);
  }
  return html + `<table>${rows.map(([k, v]) => tr(k, v)).join("")}</table>`;
}

// ---------------------------------------------------------------- controls
function buildControls(s: Status): void {
  const coinSel = $<HTMLSelectElement>("coin");
  if (!s.coins.includes(state.coin)) state.coin = s.coins[0];
  coinSel.innerHTML = s.coins.map((c) => `<option ${c === state.coin ? "selected" : ""}>${c}</option>`).join("");
  coinSel.onchange = () => { state.coin = coinSel.value; localStorage.setItem("coin", state.coin); load(); };

  const tf = $("tf");
  const intervals = s.intervals.filter((i): i is Interval => i in INTERVAL_MS);
  if (!intervals.includes(state.interval)) state.interval = "1m";
  tf.innerHTML = intervals.map((i) => `<button role="radio" aria-checked="${i === state.interval}" data-iv="${i}">${i}</button>`).join("");
  tf.onclick = (e) => {
    const b = (e.target as HTMLElement).closest("button");
    if (!b) return;
    state.interval = b.dataset.iv as Interval;
    localStorage.setItem("interval", state.interval);
    tf.querySelectorAll("button").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
    if (state.sel.mode === "range") { state.sel = { mode: "last", minutes: 15 }; setWhyButtons(15); }
    load();
  };

  document.querySelectorAll<HTMLInputElement>("input[data-kind]").forEach((cb) => {
    cb.onchange = () => { markers.visible[cb.dataset.kind as MarkerKind] = cb.checked; markers.update(); };
  });
  $<HTMLInputElement>("shadeToggle").onchange = (e) => { shading.enabled = (e.target as HTMLInputElement).checked; shading.update(); };
  const om = $<HTMLSelectElement>("openMin");
  om.onchange = async () => {
    const was = state.openMin;
    state.openMin = Number(om.value);
    renderLegend();
    if (state.openMin < was && state.openMin < 100_000) await load(); else pushMarkers();
  };

  const short: Record<PaneId, string> = { flow: "Flow", oi: "OI", doi: "ΔOI", funding: "Funding", cvd: "CVD" };
  $("paneToggles").insertAdjacentHTML("beforeend", PANE_IDS.map((p) =>
    `<label class="chip" title="${PANE_LABEL[p]}"><input type="checkbox" data-pane="${p}" ${panes.enabled[p] ? "checked" : ""}/> ${short[p]}</label>`).join(""));
  $("paneToggles").onchange = (e) => {
    const cb = e.target as HTMLInputElement;
    panes.enabled[cb.dataset.pane as PaneId] = cb.checked;
    localStorage.setItem("panes", JSON.stringify(panes.enabled));
    panes.rebuild();
    requestAnimationFrame(placePaneLabels);
  };

  $("whyRange").onclick = (e) => {
    const b = (e.target as HTMLElement).closest("button");
    if (!b) return;
    const minutes = Number(b.dataset.min);
    state.sel = { mode: "last", minutes };
    setWhyButtons(minutes);
    refreshWhy();
  };
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { state.sel = { mode: "last", minutes: 15 }; setWhyButtons(15); refreshWhy(); }
  });
  $("theme").onclick = () => {
    state.theme = state.theme === "dark" ? "light" : "dark";
    localStorage.setItem("theme", state.theme);
    applyTheme();
    updateBadge();
  };
  buildTapeControls();
}

// ---------------------------------------------------------------- boot
async function boot(): Promise<void> {
  applyCssVars(theme());
  state.status = await api.status();
  state.openMin = state.status.ui.large_open_usd;
  const om = $<HTMLSelectElement>("openMin");
  if ([...om.options].some((o) => Number(o.value) === state.openMin)) om.value = String(state.openMin);
  buildControls(state.status);
  applyTheme();
  await load();
  connectLive(onLive, (up) => { state.live = up; updateBadge(); });
  setInterval(refreshStatus, 10_000);
  setInterval(refreshCtx, 60_000);
}

boot().catch((e) => {
  $("empty").hidden = false;
  $("empty").textContent = `Cannot reach the backend: ${e}. Start it with "make dev".`;
});

Object.assign(window, { hlflow: { chart, state, markers, panes, shading } });
