import "./style.css";
import {
  CandlestickSeries, ColorType, CrosshairMode, createChart,
  type IChartApi, type ISeriesApi, type MouseEventParams, type Time, type UTCTimestamp,
} from "lightweight-charts";
import {
  api, connectLive, INTERVAL_MS, markerKey, RANGE_HOURS, rowsToMarkers,
  type Agg, type Interval, type LiveMsg, type Marker, type MarkerKind, type Status,
} from "./api";
import { EventMarkers, liqRadius } from "./markers";
import { FlowSeries, flowFromMetrics, SEGMENT_LABEL, SEGMENTS, segColors, type FlowData } from "./flow";
import { applyCssVars, fmtPct, fmtPx, fmtTime, fmtUsd, shortAddr, THEMES, type ThemeName } from "./theme";

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;

// ---------------------------------------------------------------- state
const state = {
  coin: localStorage.getItem("coin") ?? "BTC",
  interval: (localStorage.getItem("interval") as Interval) ?? "1m",
  theme: (localStorage.getItem("theme") as ThemeName) ?? "dark",
  openMin: 250_000,
  status: null as Status | null,
  markers: new Map<string, Marker>(),
  bars: [] as { time: UTCTimestamp; open: number; high: number; low: number; close: number }[],
  flow: new Map<number, FlowData>(), // bucket ms -> data
  aggs: new Map<number, Agg>(),
  live: false,
  loadSeq: 0,
};

// ---------------------------------------------------------------- chart
const theme = () => THEMES[state.theme];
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
  wickUpColor: theme().candleUp, wickDownColor: theme().candleDown, priceLineVisible: true, lastValueVisible: true,
  priceFormat: { type: "custom", formatter: (p: number) => fmtPx(p), minMove: 0.00001 },
});
const markers = new EventMarkers(theme());
candles.attachPrimitive(markers);

const flowPane = chart.addPane();
flowPane.setStretchFactor(0.35);
chart.panes()[0].setStretchFactor(1);
const flow = chart.addCustomSeries(new FlowSeries(), {
  segColors: segColors(theme()), surface: theme().surface,
  priceFormat: { type: "custom", formatter: (v: number) => fmtUsd(v), minMove: 1 },
  lastValueVisible: false, priceLineVisible: false,
}, 1);

function placePaneLabels(): void {
  const h0 = chart.paneSize(0).height;
  $("lblPrice").style.top = "6px";
  $("lblFlow").style.top = `${h0 + 6}px`;
}
chart.subscribeCrosshairMove(onHover);
new ResizeObserver(placePaneLabels).observe($("chart"));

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
  flow.applyOptions({ segColors: segColors(t), surface: t.surface });
  markers.theme = t;
  markers.update();
  renderLegend();
}

// ---------------------------------------------------------------- legend
function svg(inner: string, w = 26, h = 22): string {
  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true">${inner}</svg>`;
}
function renderLegend(): void {
  const t = theme();
  const ring = `stroke="${t.surface}" stroke-width="2"`;
  const chevron = (down: boolean) => down ? `<path d="M8 9 L13 13 L18 9" fill="none" stroke="${t.surface}" stroke-width="2"/>` :
                                            `<path d="M8 13 L13 9 L18 13" fill="none" stroke="${t.surface}" stroke-width="2"/>`;
  const rows = [
    [svg(`<circle cx="13" cy="11" r="8" fill="${t.liqLong}" fill-opacity=".55" ${ring}/><circle cx="13" cy="11" r="7" fill="none" stroke="${t.liqLong}" stroke-width="1.5"/>${chevron(true)}`),
      "Long liquidated", "Forced sell. Circle area grows with notional."],
    [svg(`<circle cx="13" cy="11" r="8" fill="${t.liqShort}" fill-opacity=".55" ${ring}/><circle cx="13" cy="11" r="7" fill="none" stroke="${t.liqShort}" stroke-width="1.5"/>${chevron(false)}`),
      "Short liquidated", "Forced buy."],
    [svg(`<circle cx="13" cy="11" r="6" fill="${t.liqLong}" fill-opacity=".55"/><circle cx="13" cy="11" r="9.5" fill="none" stroke="${t.liqLong}" stroke-width="1.5" stroke-dasharray="3 3"/>`),
      "Backstop liquidation", "Dashed ring: HLP took over the position (no market fill)."],
    [svg(`<path d="M6 7 L20 7 L13 17 Z" fill="${t.stop}" ${ring}/>`), "Stop on a long", "▼ triggered stop-loss selling."],
    [svg(`<path d="M6 15 L20 15 L13 5 Z" fill="${t.stop}" ${ring}/>`), "Stop on a short", "▲ triggered stop-loss buying."],
    [svg(`<path d="M13 4 L20 11 L13 18 L6 11 Z" fill="${t.tp}" ${ring}/>`), "Take-profit", "Triggered TP order filled."],
    [svg(`<path d="M13 19 L13 5 M9 10 L13 5 L17 10" fill="none" stroke="${t.open}" stroke-width="2" stroke-linecap="round"/>`),
      "Large new long", `Aggressive open ≥ ${fmtUsd(state.openMin)}. ↓ = new short.`],
  ];
  const flowRows = SEGMENTS.map((s, i) => [
    svg(`<rect x="7" y="5" width="12" height="12" rx="2" fill="${segColors(t)[i]}"/>`),
    SEGMENT_LABEL[s],
    {
      open: "New positions (foundation).", close: "Voluntary closes.", tp: "Take-profit fills.",
      stop: "Stop fills (forced).", liq: "Liquidations (forced).", unclassified: "Public trades not yet classified.",
    }[s],
  ]);
  const html = (rs: string[][]) => rs.map(([icon, name, desc]) => `<div class="row">${icon}<div>${name}<small>${desc}</small></div></div>`).join("");
  $("legend").innerHTML =
    `<h3>Price pane</h3>${html(rows)}<p class="note">Candles are grey so the events stand out. Markers sit at the fill price, inside the bar at the time they happened.</p>` +
    `<h3>Flow pane</h3>${html(flowRows)}<p class="note">Stacks of aggressive (taker) volume per bar. Buys above zero, sells below. The forced share (stops + liqs) shows how mechanical a move was.</p>`;
}

// ---------------------------------------------------------------- data loading
function rangeFor(): { start: number; end: number | undefined } {
  const endData = state.status?.data_end_ms?.[state.coin] ?? undefined;
  const end = endData ?? Date.now() + 60_000;
  return { start: end - RANGE_HOURS[state.interval] * 3_600_000, end: endData ?? undefined };
}

async function load(): Promise<void> {
  const seq = ++state.loadSeq;
  const { start, end } = rangeFor();
  const [cs, aggs, mks] = await Promise.all([
    api.candles(state.coin, state.interval, start, end),
    api.aggregates(state.coin, state.interval, start, end),
    api.markers(state.coin, start, end, Math.min(state.openMin, 100_000)),
  ]);
  if (seq !== state.loadSeq) return; // a newer load started
  state.bars = cs.map((c) => ({ time: (c.t / 1000) as UTCTimestamp, open: c.o, high: c.h, low: c.l, close: c.c }));
  candles.setData(state.bars);
  state.flow.clear(); state.aggs.clear();
  for (const a of aggs) { state.flow.set(a.t, flowFromMetrics(a.t, a.metrics)); state.aggs.set(a.t, a); }
  setFlowData();
  state.markers.clear();
  for (const m of mks) state.markers.set(markerKey(m), m);
  pushMarkers();
  markers.intervalMs = INTERVAL_MS[state.interval];
  $("empty").hidden = cs.length > 0;
  $("empty").textContent = "No data yet for this coin. The backend fills it as trades arrive.";
  focusView();
  requestAnimationFrame(placePaneLabels);
  updateBadge();
}

/** Show the bars that have flow data (plus some context), not the whole candle history. */
function focusView(): void {
  const n = state.bars.length;
  if (!n) return;
  const firstFlow = Math.min(...state.flow.keys());
  const idx = Number.isFinite(firstFlow) ? state.bars.findIndex((b) => b.time * 1000 >= firstFlow) : -1;
  let from = idx >= 0 ? Math.min(idx - 20, n - 90) : n - 120;
  from = Math.max(0, from, n - 400);
  chart.timeScale().setVisibleLogicalRange({ from, to: n + 4 });
}

function setFlowData(): void {
  flow.setData([...state.flow.entries()].sort((a, b) => a[0] - b[0]).map(([, d]) => d));
}

function pushMarkers(): void {
  markers.markers = [...state.markers.values()].filter((m) => m.kind !== "LARGE_OPEN" || m.usd >= state.openMin);
  markers.update();
}

// ---------------------------------------------------------------- live updates
function onLive(msg: LiveMsg): void {
  if (state.status?.mode === "replay") return; // replay data is static once loaded
  const iv = INTERVAL_MS[state.interval];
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
      state.flow.set(a.t, flowFromMetrics(a.t, a.metrics));
      state.aggs.set(a.t, { t: a.t, regime: a.regime, metrics: a.metrics, reasons: a.reasons });
      changed = true;
    }
    if (changed) { setFlowData(); updateBadge(); }
  } else if (msg.type === "events") {
    const ms = rowsToMarkers(msg.data, state.coin, Math.min(state.openMin, 100_000));
    if (ms.length) {
      // enrichment sends every fill of one taker order in one batch, so the group is complete
      for (const m of ms) state.markers.set(markerKey(m), m);
      pushMarkers();
    }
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
  $("source").title = `${s.source.description}${partial ? `\nOnly trades ≥ ${fmtUsd(s.source.enrich_min_notional_usd)} are classified; smaller ones show as "Unclassified".` : ""}`;
  $("coverageNote").textContent = partial
    ? `Partial coverage: the public feed does not say who opened, closed or was liquidated. ` +
      `Trades ≥ ${fmtUsd(s.source.enrich_min_notional_usd)} are looked up one by one; the rest is grey in the flow pane. ` +
      `Small liquidations and stops are missing. Flow data exists only since the backend started.`
    : "Full coverage: every fill is classified.";
}

async function refreshStatus(): Promise<void> {
  try { state.status = await api.status(); updateBadge(); } catch { /* backend down: badge stays */ }
}

// ---------------------------------------------------------------- tooltip
function onHover(p: MouseEventParams<Time>): void {
  const tip = $("tooltip");
  if (!p.point || p.time === undefined) { tip.hidden = true; return; }
  let html = "";
  if (p.paneIndex === 0 || p.paneIndex === undefined) {
    const hit = markers.hit(p.point.x, p.point.y);
    if (hit) html = markerHtml(hit.m);
  }
  if (!html) html = barHtml(p);
  if (!html) { tip.hidden = true; return; }
  tip.innerHTML = html;
  tip.hidden = false;
  const paneTop = p.paneIndex === 1 ? chart.paneSize(0).height + 1 : 0;
  const box = $("chart").getBoundingClientRect();
  const w = tip.offsetWidth, h = tip.offsetHeight;
  let x = p.point.x + 16, y = p.point.y + paneTop + 16;
  if (x + w > box.width - 70) x = p.point.x - w - 16;
  if (y + h > box.height) y = Math.max(0, box.height - h - 4);
  tip.style.left = `${x}px`; tip.style.top = `${y}px`;
}

const KIND_NAME: Record<MarkerKind, string> = { LIQUIDATION: "Liquidation", STOP_LOSS: "Stop-loss", TAKE_PROFIT: "Take-profit", LARGE_OPEN: "Large open" };

function markerHtml(m: Marker): string {
  const buy = m.side === "B";
  const what = m.kind === "LIQUIDATION" ? (buy ? "Short liquidated (forced buy)" : "Long liquidated (forced sell)")
    : m.kind === "STOP_LOSS" ? (buy ? "Stop on a short (buy)" : "Stop on a long (sell)")
    : m.kind === "TAKE_PROFIT" ? (buy ? "TP on a short (buy)" : "TP on a long (sell)")
    : (buy ? "New long (aggressive buy)" : "New short (aggressive sell)");
  const rows: [string, string][] = [
    ["Notional", fmtUsd(m.usd)],
    ["Price", m.px_min !== m.px_max ? `${fmtPx(m.px)} avg (${fmtPx(m.px_min)}–${fmtPx(m.px_max)})` : fmtPx(m.px)],
    ["Fills", String(m.n)],
    ["Time", fmtTime(m.ts)],
    ["Account", shortAddr(m.address)],
  ];
  if (m.kind === "LIQUIDATION") {
    rows.splice(1, 0, ["Method", m.liq_method === "backstop" ? "backstop (HLP took it over)" : "market (sold into the book)"]);
    if (m.mark_px) rows.push(["Mark price", fmtPx(m.mark_px)]);
    if (m.counterparty) rows.push([m.liq_method === "backstop" ? "Liquidator" : "Counterparty", shortAddr(m.counterparty)]);
  }
  if (m.order_type && m.kind !== "LIQUIDATION") rows.push(["Order type", m.order_type]);
  if (m.trigger_px) rows.push(["Trigger price", fmtPx(m.trigger_px)]);
  if (m.closed_pnl) rows.push(["Realised PnL", fmtUsd(m.closed_pnl)]);
  return `<div class="h">${KIND_NAME[m.kind]}</div><div class="sub">${what}</div><table>${rows
    .map(([k, v]) => `<tr><td class="l">${k}</td><td class="r">${v}</td></tr>`).join("")}</table>`;
}

function barHtml(p: MouseEventParams<Time>): string {
  const tms = (p.time as number) * 1000;
  const c = p.seriesData.get(candles) as { open: number; high: number; low: number; close: number } | undefined;
  const fd = state.flow.get(tms);
  const t = theme();
  let html = `<div class="h">${new Date(tms).toISOString().slice(0, 16).replace("T", " ")} UTC · ${state.interval}</div>`;
  if (c) {
    const ch = c.close / c.open - 1;
    html += `<div class="sub">O ${fmtPx(c.open)} H ${fmtPx(c.high)} L ${fmtPx(c.low)} C ${fmtPx(c.close)} (${fmtPct(ch)})</div>`;
  }
  if (!fd) return html + `<div class="sub">No flow data for this bar.</div>`;
  const m = fd.metrics;
  const cols = segColors(t);
  const row = (i: number) => `<tr><td class="l"><span class="sw" style="background:${cols[i]}"></span>${SEGMENT_LABEL[SEGMENTS[i]]}</td>` +
    `<td class="r">${fmtUsd(fd.pos[i])}</td><td class="r">${fmtUsd(fd.neg[i])}</td></tr>`;
  html += `<table><tr><td class="l"></td><td class="r sub">Buys</td><td class="r sub">Sells</td></tr>${SEGMENTS.map((_, i) => row(i)).join("")}` +
    `<tr><td class="l">Total taker</td><td class="r">${fmtUsd(Number(m.aggr_buy_usd))}</td><td class="r">${fmtUsd(Number(m.aggr_sell_usd))}</td></tr></table>`;
  const n = (k: string) => Number(m[k] ?? 0);
  const liqs = n("n_liq_long") + n("n_liq_short");
  html += `<div class="sub" style="margin-top:4px">Net ${fmtUsd(n("cvd_delta"))} · organic ${fmtUsd(n("organic_cvd_delta"))} · ` +
    `${liqs} liqs · ${n("n_stops")} stops · ${(n("coverage") * 100).toFixed(0)}% classified</div>`;
  return html;
}

// ---------------------------------------------------------------- controls
function buildControls(s: Status): void {
  const coinSel = $<HTMLSelectElement>("coin");
  coinSel.innerHTML = s.coins.map((c) => `<option ${c === state.coin ? "selected" : ""}>${c}</option>`).join("");
  if (!s.coins.includes(state.coin)) state.coin = s.coins[0];
  coinSel.onchange = () => { state.coin = coinSel.value; localStorage.setItem("coin", state.coin); load(); };

  const tf = $("tf");
  const intervals = s.intervals.filter((i): i is Interval => i in INTERVAL_MS);
  tf.innerHTML = intervals.map((i) => `<button role="radio" aria-checked="${i === state.interval}" data-iv="${i}">${i}</button>`).join("");
  tf.onclick = (e) => {
    const b = (e.target as HTMLElement).closest("button");
    if (!b) return;
    state.interval = b.dataset.iv as Interval;
    localStorage.setItem("interval", state.interval);
    tf.querySelectorAll("button").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
    load();
  };

  document.querySelectorAll<HTMLInputElement>(".toggles input[type=checkbox]").forEach((cb) => {
    cb.onchange = () => { markers.visible[cb.dataset.kind as MarkerKind] = cb.checked; markers.update(); };
  });
  const om = $<HTMLSelectElement>("openMin");
  state.openMin = Number(om.value);
  om.onchange = async () => {
    const was = state.openMin;
    state.openMin = Number(om.value);
    renderLegend();
    if (state.openMin < was && state.openMin < 100_000) await load(); else pushMarkers();
  };
  $("theme").onclick = () => {
    state.theme = state.theme === "dark" ? "light" : "dark";
    localStorage.setItem("theme", state.theme);
    applyTheme();
    updateBadge();
  };
}

// ---------------------------------------------------------------- boot
async function boot(): Promise<void> {
  applyTheme();
  state.status = await api.status();
  state.openMin = state.status.ui.large_open_usd;
  const om = $<HTMLSelectElement>("openMin");
  if ([...om.options].some((o) => Number(o.value) === state.openMin)) om.value = String(state.openMin);
  buildControls(state.status);
  renderLegend();
  await load();
  connectLive(onLive, (up) => { state.live = up; updateBadge(); });
  setInterval(refreshStatus, 10_000);
}

boot().catch((e) => {
  $("empty").hidden = false;
  $("empty").textContent = `Cannot reach the backend: ${e}. Start it with "make dev".`;
});

// exported for debugging in the console
Object.assign(window, { hlflow: { chart, state, markers, liqRadius } });
