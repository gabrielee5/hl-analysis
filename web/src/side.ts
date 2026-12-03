// Side panel: "Why did price move?" box and the live event tape.

import { tapeKey, type Explain, type TapeKind, type TapeRow } from "./api";
import { SEGMENT_LABEL } from "./flow";
import {
  explorerUrl, fmtPct, fmtPx, fmtUsd, REGIME_DESC, REGIME_LABEL, regimeColor, shortAddr, type Theme,
} from "./theme";

const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);

// ------------------------------------------------------------------ Why panel

export interface RegimeThresholds {
  forced_share_min: number; forced_share_low: number; open_share_min: number; oi_move_min_pct: number;
  stop_run_share_min: number; stop_run_min_usd: number; min_coverage: number;
}

export function renderWhy(el: HTMLElement, e: Explain | null, t: Theme, th: RegimeThresholds | null, label: string): void {
  if (!e) { el.innerHTML = `<p class="note">Loading…</p>`; return; }
  if (!e.regime) { el.innerHTML = `<div class="why-range">${esc(label)}</div><p class="note">${esc(e.text)}</p>`; return; }
  const r = e.reasons as Record<string, number | boolean | string[] | null>;
  const color = regimeColor(t, e.regime) ?? t.text2;
  const up = e.direction === "up";
  const side = up ? "buying" : "selling";
  const bd = e.breakdown;
  const cls = e.classified_usd ?? 0;
  const keys = ["open", "close", "tp", "stop", "liq"] as const;
  const cols: Record<string, string> = { open: t.open, close: t.close, tp: t.tp, stop: t.stop, liq: t.liq };
  const names: Record<string, string> = {
    open: up ? "Opens (new longs)" : "Opens (new shorts)",
    close: up ? "Closes (shorts covering)" : "Closes (longs exiting)",
    tp: SEGMENT_LABEL.tp, stop: up ? "Stops on shorts" : "Stops on longs",
    liq: up ? "Short liquidations" : "Long liquidations",
  };
  const bar = cls > 0
    ? keys.map((k) => { const w = ((bd[k] ?? 0) / cls) * 100; return w > 0 ? `<span style="width:${w}%;background:${cols[k]}" title="${names[k]} ${w.toFixed(0)}%"></span>` : ""; }).join("")
    : "";
  const rows = keys.map((k) => {
    const v = bd[k] ?? 0;
    return `<tr><td><span class="sw" style="background:${cols[k]}"></span>${names[k]}</td><td class="r">${fmtUsd(v)}</td>` +
      `<td class="r">${cls > 0 ? `${((v / cls) * 100).toFixed(0)}%` : "–"}</td></tr>`;
  }).join("");
  const uncl = bd.unclassified ?? 0;
  const dirUsd = e.direction_usd ?? 0;
  const forced = Number(r.forced_share ?? 0), opens = Number(r.open_share ?? 0), doi = r.d_oi_pct as number | null;
  const check = (ok: boolean, txt: string) => `<li class="${ok ? "ok" : "no"}">${ok ? "✓" : "✗"} ${txt}</li>`;
  const checks = th ? [
    check(forced >= th.forced_share_min, `forced share ${(forced * 100).toFixed(0)}% ≥ ${(th.forced_share_min * 100).toFixed(0)}% (squeeze/cascade)`),
    check(forced < th.forced_share_low, `forced share < ${(th.forced_share_low * 100).toFixed(0)}% (new positioning)`),
    check(opens >= th.open_share_min, `opens ${(opens * 100).toFixed(0)}% ≥ ${(th.open_share_min * 100).toFixed(0)}% (new positioning)`),
    check(doi != null && doi <= -th.oi_move_min_pct, `OI falling ≤ −${(th.oi_move_min_pct * 100).toFixed(2)}%`),
    check(doi != null && doi >= th.oi_move_min_pct, `OI rising ≥ +${(th.oi_move_min_pct * 100).toFixed(2)}%`),
    check(Number(r.stop_share ?? 0) >= th.stop_run_share_min && Number(r.stops_usd ?? 0) >= th.stop_run_min_usd,
      `stops ${(Number(r.stop_share ?? 0) * 100).toFixed(0)}% of volume, ${fmtUsd(Number(r.stops_usd ?? 0))} (stop run)`),
    check(Boolean(r.new_swing_high || r.new_swing_low || r.round_number != null),
      r.new_swing_high ? "new swing high" : r.new_swing_low ? "new swing low" : r.round_number != null ? `round number ${fmtPx(Number(r.round_number))}` : "at swing high/low or round number"),
  ].join("") : "";
  el.innerHTML = `
    <div class="why-range">${esc(label)}</div>
    <div class="why-head"><span class="regime-chip" style="--c:${color}">${esc(REGIME_LABEL[e.regime] ?? e.regime)}</span>
      <span class="sub">${esc(e.plain ?? "")}</span></div>
    <p class="why-text">${esc(e.text)}</p>
    ${r.low_confidence ? `<p class="warn">⚠ Low confidence: only ${fmtPct(Number(r.coverage), 0).replace("+", "")} of taker volume is classified.</p>` : ""}
    <div class="why-sub">Aggressive ${side}: ${fmtUsd(dirUsd)} · classified ${fmtUsd(cls)}</div>
    <div class="why-bar" role="img" aria-label="Share of classified aggressive ${side} by type">${bar}</div>
    <table class="why-tab"><tr><td></td><td class="r sub">USD</td><td class="r sub">share</td></tr>${rows}</table>
    <p class="note">${uncl > 0 ? `Unclassified ${side}: ${fmtUsd(uncl)} (${dirUsd > 0 ? ((uncl / dirUsd) * 100).toFixed(0) : 0}%), not in the shares above. ` : ""}` +
    `Opposite side: ${fmtUsd(e.opposite_usd ?? 0)}. ΔOI ${fmtPct(doi)}.</p>
    <details class="why-rules"><summary>Why this label</summary>
      <p class="note">${esc(REGIME_DESC[e.regime] ?? "")}</p><ul>${checks}</ul></details>`;
}

// ------------------------------------------------------------------ Tape

export const TAPE_FILTERS: Record<string, TapeKind[]> = {
  Liqs: ["LIQUIDATION", "ADL"], Stops: ["STOP_LOSS"], TPs: ["TAKE_PROFIT"], Opens: ["OPEN", "FLIP"], Closes: ["CLOSE"],
};

function what(m: TapeRow): string {
  const buy = m.side === "B";
  switch (m.kind) {
    case "LIQUIDATION": return `${buy ? "Short" : "Long"} liquidated${m.liq_method === "backstop" ? " · backstop" : ""}`;
    case "STOP_LOSS": return `Stop on ${buy ? "short" : "long"}`;
    case "TAKE_PROFIT": return `TP on ${buy ? "short" : "long"}`;
    case "OPEN": return `Open ${buy ? "long" : "short"}`;
    case "CLOSE": return `Close ${buy ? "short" : "long"}`;
    case "FLIP": return `Flip to ${buy ? "long" : "short"}`;
    case "ADL": return "Auto-deleveraged";
  }
}

function icon(m: TapeRow, t: Theme): string {
  const sell = m.side === "A";
  const s = (inner: string) => `<svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">${inner}</svg>`;
  switch (m.kind) {
    case "LIQUIDATION": return s(`<circle cx="7" cy="7" r="5.5" fill="${sell ? t.liqLong : t.liqShort}" fill-opacity=".7"/>`);
    case "STOP_LOSS": return s(sell ? `<path d="M2 3 H12 L7 11 Z" fill="${t.stop}"/>` : `<path d="M2 11 H12 L7 3 Z" fill="${t.stop}"/>`);
    case "TAKE_PROFIT": return s(`<path d="M7 1.5 L12.5 7 L7 12.5 L1.5 7 Z" fill="${t.tp}"/>`);
    case "OPEN": case "FLIP": return s(sell ? `<path d="M7 2 V12 M3.5 8.5 L7 12 L10.5 8.5" stroke="${t.open}" stroke-width="2" fill="none" stroke-linecap="round"/>`
                                            : `<path d="M7 12 V2 M3.5 5.5 L7 2 L10.5 5.5" stroke="${t.open}" stroke-width="2" fill="none" stroke-linecap="round"/>`);
    case "CLOSE": return s(`<rect x="2.5" y="2.5" width="9" height="9" rx="2" fill="${t.close}"/>`);
    case "ADL": return s(`<rect x="2.5" y="2.5" width="9" height="9" rx="2" fill="none" stroke="${t.text2}" stroke-width="1.5"/>`);
  }
}

export class Tape {
  rows = new Map<string, TapeRow>();
  private el: HTMLElement;
  private onPick: (m: TapeRow) => void;
  theme: Theme;
  max = 300;

  constructor(el: HTMLElement, theme: Theme, onPick: (m: TapeRow) => void) {
    this.el = el;
    this.theme = theme;
    this.onPick = onPick;
    el.addEventListener("click", (e) => {
      if ((e.target as HTMLElement).closest("a")) return; // address link opens the explorer
      const li = (e.target as HTMLElement).closest<HTMLElement>("li[data-k]");
      const m = li && this.rows.get(li.dataset.k!);
      if (m) this.onPick(m);
    });
  }

  set(rows: TapeRow[]): void {
    this.rows.clear();
    for (const r of rows) this.rows.set(tapeKey(r), r);
    this.render();
  }

  add(rows: TapeRow[], minUsd: number, kinds: Set<string>): void {
    let n = 0;
    for (const r of rows) if (r.usd >= minUsd && kinds.has(r.kind)) { this.rows.set(tapeKey(r), r); n++; }
    if (n) this.render();
  }

  render(): void {
    const t = this.theme;
    const list = [...this.rows.values()].sort((a, b) => b.ts - a.ts).slice(0, this.max);
    if (!list.length) { this.el.innerHTML = `<li class="note">No classified events yet for these filters.</li>`; return; }
    this.el.innerHTML = list.map((m) => `
      <li data-k="${esc(tapeKey(m))}" title="${esc(`${what(m)} · ${m.n} fill${m.n > 1 ? "s" : ""}${m.order_type ? ` · ${m.order_type}` : ""}${m.trigger_px ? ` · trigger ${fmtPx(m.trigger_px)}` : ""}${m.closed_pnl ? ` · PnL ${fmtUsd(m.closed_pnl)}` : ""} — click to explain this bar`)}">
        <span class="tt">${new Date(m.ts).toISOString().slice(11, 19)}</span>
        ${icon(m, t)}
        <span class="what">${what(m)}</span>
        <span class="usd">${fmtUsd(m.usd)}</span>
        <span class="px">${fmtPx(m.px)}</span>
        <a href="${explorerUrl(m.address)}" target="_blank" rel="noopener" title="Open ${esc(m.address)} in the Hyperliquid explorer">${shortAddr(m.address)}</a>
      </li>`).join("");
  }
}

