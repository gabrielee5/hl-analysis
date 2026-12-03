// Event markers drawn on the price pane as a series primitive.
//
//   Liquidation  circle, area ∝ notional. Red = long liquidated (forced sell),
//                green = short liquidated (forced buy). A chevron inside repeats
//                the direction (red/green alone fails colour-blind checks).
//                Backstop liquidations get a dashed outer ring.
//   Stop-loss    triangle: ▼ stop on a long (forced sell), ▲ stop on a short.
//   Take-profit  diamond.
//   Large open   small arrow: ↑ new long, ↓ new short.
// Every mark has a 2px surface-coloured ring so overlapping marks stay legible.
// x = the bar the event falls in, offset by its time inside the bar.

import type {
  IChartApi, ISeriesApi, ISeriesPrimitive, IPrimitivePaneRenderer, IPrimitivePaneView,
  SeriesAttachedParameter, SeriesType, Time, UTCTimestamp,
} from "lightweight-charts";
import type { CanvasRenderingTarget2D } from "fancy-canvas";
import type { Marker, MarkerKind } from "./api";
import type { Theme } from "./theme";

export interface Placed { x: number; y: number; r: number; m: Marker }

export function liqRadius(usd: number): number {
  return Math.min(26, Math.max(5, 5 * Math.sqrt(usd / 25_000)));
}
function triSize(usd: number): number {
  return Math.min(12, Math.max(6, 6 * Math.sqrt(usd / 50_000)));
}

export class EventMarkers implements ISeriesPrimitive<Time> {
  private chart: IChartApi | null = null;
  private series: ISeriesApi<SeriesType> | null = null;
  private requestUpdate: (() => void) | null = null;
  markers: Marker[] = [];
  visible: Record<MarkerKind, boolean> = { LIQUIDATION: true, STOP_LOSS: true, TAKE_PROFIT: true, LARGE_OPEN: true };
  intervalMs = 60_000;
  theme: Theme;
  placed: Placed[] = [];
  private view: IPrimitivePaneView;

  constructor(theme: Theme) {
    this.theme = theme;
    const renderer: IPrimitivePaneRenderer = { draw: (t) => this.draw(t) };
    this.view = { renderer: () => renderer, zOrder: () => "top" };
  }

  attached(p: SeriesAttachedParameter<Time>): void {
    this.chart = p.chart as IChartApi;
    this.series = p.series as ISeriesApi<SeriesType>;
    this.requestUpdate = p.requestUpdate;
  }
  detached(): void { this.chart = null; this.series = null; this.requestUpdate = null; }
  paneViews(): readonly IPrimitivePaneView[] { return [this.view]; }
  updateAllViews(): void {}
  update(): void { this.requestUpdate?.(); }

  /** Nearest marker under the cursor, if any. */
  hit(x: number, y: number): Placed | null {
    let best: Placed | null = null;
    let bestD = Infinity;
    for (const p of this.placed) {
      const d = Math.hypot(p.x - x, p.y - y);
      if (d <= p.r + 4 && d < bestD) { best = p; bestD = d; }
    }
    return best;
  }

  private xFor(ts: number): number | null {
    const ts0 = this.chart!.timeScale();
    const barMs = Math.floor(ts / this.intervalMs) * this.intervalMs;
    const x = ts0.timeToCoordinate((barMs / 1000) as UTCTimestamp);
    if (x === null) return null;
    const logical = ts0.coordinateToLogical(x);
    const next = logical === null ? null : ts0.logicalToCoordinate((logical + 1) as never);
    const spacing = next === null ? 6 : next - x;
    const frac = (ts - barMs) / this.intervalMs; // 0..1 inside the bar
    return x + (frac - 0.5) * spacing * 0.8;
  }

  private draw(target: CanvasRenderingTarget2D): void {
    if (!this.chart || !this.series) return;
    const placed: Placed[] = [];
    // big first, so small marks stay on top
    const ms = this.markers.filter((m) => this.visible[m.kind]).sort((a, b) => b.usd - a.usd);
    target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
      for (const m of ms) {
        const x = this.xFor(m.ts);
        const y = this.series!.priceToCoordinate(m.px);
        if (x === null || y === null || x < -30 || x > mediaSize.width + 30) continue;
        placed.push({ x, y, r: this.drawOne(ctx, m, x, y), m });
      }
    });
    this.placed = placed;
  }

  private drawOne(ctx: CanvasRenderingContext2D, m: Marker, x: number, y: number): number {
    const t = this.theme;
    const sell = m.side === "A";
    ctx.lineJoin = "round";
    switch (m.kind) {
      case "LIQUIDATION": {
        const r = liqRadius(m.usd);
        const color = sell ? t.liqLong : t.liqShort;
        ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2);
        ctx.globalAlpha = 0.55; ctx.fillStyle = color; ctx.fill(); ctx.globalAlpha = 1;
        ctx.lineWidth = 2; ctx.strokeStyle = t.surface; ctx.stroke();
        ctx.beginPath(); ctx.arc(x, y, r - 1, 0, Math.PI * 2);
        ctx.lineWidth = 1.5; ctx.strokeStyle = color; ctx.stroke();
        if (m.liq_method === "backstop") {
          ctx.beginPath(); ctx.arc(x, y, r + 4, 0, Math.PI * 2);
          ctx.setLineDash([3, 3]); ctx.lineWidth = 1.5; ctx.strokeStyle = color; ctx.stroke(); ctx.setLineDash([]);
        }
        if (r >= 7) { // direction chevron
          const c = Math.min(r * 0.45, 7);
          ctx.beginPath();
          const d = sell ? 1 : -1;
          ctx.moveTo(x - c, y - (d * c) / 2); ctx.lineTo(x, y + (d * c) / 2); ctx.lineTo(x + c, y - (d * c) / 2);
          ctx.lineWidth = 2; ctx.strokeStyle = t.surface; ctx.stroke();
        }
        return r + (m.liq_method === "backstop" ? 4 : 0);
      }
      case "STOP_LOSS": {
        const s = triSize(m.usd);
        const d = sell ? 1 : -1; // ▼ for a stop on a long (sell)
        ctx.beginPath();
        ctx.moveTo(x - s, y - d * s * 0.7); ctx.lineTo(x + s, y - d * s * 0.7); ctx.lineTo(x, y + d * s * 0.9); ctx.closePath();
        this.fillRing(ctx, t.stop);
        return s;
      }
      case "TAKE_PROFIT": {
        const s = Math.min(9, Math.max(5, triSize(m.usd) * 0.8));
        ctx.beginPath();
        ctx.moveTo(x, y - s); ctx.lineTo(x + s, y); ctx.lineTo(x, y + s); ctx.lineTo(x - s, y); ctx.closePath();
        this.fillRing(ctx, t.tp);
        return s;
      }
      case "LARGE_OPEN": {
        const d = sell ? 1 : -1; // ↑ new long, ↓ new short; arrow sits beside the price
        const tip = y + d * 2, tail = y + d * 16;
        ctx.beginPath(); ctx.moveTo(x, tail); ctx.lineTo(x, tip);
        ctx.moveTo(x - 4, tip + d * 5); ctx.lineTo(x, tip); ctx.lineTo(x + 4, tip + d * 5);
        ctx.lineCap = "round";
        ctx.lineWidth = 4; ctx.strokeStyle = t.surface; ctx.stroke();
        ctx.lineWidth = 2; ctx.strokeStyle = t.open; ctx.stroke();
        ctx.lineCap = "butt";
        return 8;
      }
    }
  }

  private fillRing(ctx: CanvasRenderingContext2D, color: string): void {
    ctx.lineWidth = 2; ctx.strokeStyle = this.theme.surface; ctx.stroke();
    ctx.fillStyle = color; ctx.fill();
  }
}
